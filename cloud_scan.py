"""Zero-device cloud runner for GitHub Actions (and headless cron).

Reuses tracker.scraper and tracker.notifier so anti-rate-limit protections
(Quick View false-positive guard, Retry-After cooldown, challenge detection,
sticky User-Agent, keep-alive session, and listing-first mode) stay identical
between local and cloud runs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from tracker.config import HMT_BASE_URL
from tracker.engine import IST, is_in_active_hours
from tracker.notifier import Notifier, now_ist_str
from tracker.proxy_pool import normalize_proxy_url
from tracker.scraper import (
    CatalogItem,
    HMTScraper,
    extract_product_id_from_url,
    validate_hmt_url,
)

DEFAULT_WATCHLIST_PATH = Path("watchlist.json")
DEFAULT_STATE_PATH = Path(".state/state.json")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso_ts(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def load_watchlist(path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("watches"), list):
        raise ValueError(f"{path} must be a JSON object with a 'watches' list.")
    return data


def load_state(path: Path = DEFAULT_STATE_PATH) -> dict[str, Any]:
    if not path.exists():
        return {
            "version": 1,
            "initialized": False,
            "last_run_at": None,
            "cooldown_until": None,
            "cooldown_reason": None,
            "cooldown_alert_sent": False,
            "watches": {},
        }
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Corrupt state file at {path}")
    raw.setdefault("watches", {})
    return raw


def save_state(state: dict[str, Any], path: Path = DEFAULT_STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def channels_from_env() -> list[dict[str, Any]]:
    """Build notification channels from GitHub Actions Secrets / env vars."""
    channels: list[dict[str, Any]] = []

    tg_token = (
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        or os.environ.get("TELEGRAM_TOKEN", "").strip()
    )
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        channels.append(
            {
                "name": "Telegram",
                "type": "telegram",
                "config": {"bot_token": tg_token, "chat_id": tg_chat},
            }
        )

    discord_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if discord_url:
        channels.append(
            {
                "name": "Discord",
                "type": "discord",
                "config": {"webhook_url": discord_url},
            }
        )

    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    if ntfy_topic:
        cfg = {
            "server": os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh",
            "topic": ntfy_topic,
        }
        ntfy_token = os.environ.get("NTFY_TOKEN", "").strip()
        if ntfy_token:
            cfg["token"] = ntfy_token
        channels.append({"name": "ntfy", "type": "ntfy", "config": cfg})

    webhook_url = os.environ.get("GENERIC_WEBHOOK_URL", "").strip()
    if webhook_url:
        cfg = {"webhook_url": webhook_url}
        auth = os.environ.get("GENERIC_WEBHOOK_AUTH", "").strip()
        if auth:
            cfg["auth_header"] = auth
        channels.append({"name": "Webhook", "type": "webhook", "config": cfg})

    return channels


async def dispatch_alert(
    notifier: Notifier,
    channels: list[dict[str, Any]],
    event_type: str,
    title: str,
    message: str,
    url: Optional[str] = None,
    severity: str = "info",
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    if dry_run:
        return [{"channel": ch["name"], "ok": True, "skipped": "dry-run"} for ch in channels]
    results: list[dict[str, Any]] = []
    for ch in channels:
        ctype = ch["type"]
        cfg = ch["config"]
        if ctype == "telegram":
            ok, err = await notifier.send_telegram(cfg, title, message, url)
        elif ctype == "discord":
            ok, err = await notifier.send_discord(cfg, title, message, url, severity)
        elif ctype == "ntfy":
            ok, err = await notifier.send_ntfy(cfg, title, message, url, severity)
        elif ctype == "webhook":
            ok, err = await notifier.send_webhook(cfg, event_type, title, message, url)
        else:
            ok, err = False, f"Unsupported channel type: {ctype}"
        results.append({"channel": ch["name"], "type": ctype, "ok": ok, "error": err})
    return results


def _watch_key(entry: dict[str, Any]) -> str:
    pid = extract_product_id_from_url(entry["url"])
    return f"pid:{pid}" if pid else f"url:{entry['url'].rstrip('/')}"


def _active_hours_settings(config: dict[str, Any]) -> dict[str, str]:
    ah = config.get("active_hours_ist") or {}
    return {
        "active_hours_enabled": "true" if ah.get("enabled", True) else "false",
        "active_hours_start": str(ah.get("start", "09:00")),
        "active_hours_end": str(ah.get("end", "22:00")),
    }


def build_summary_markdown(
    mode: str,
    rows: list[dict[str, Any]],
    alerts: list[str],
    requests_made: int,
    requests_saved: int,
    note: Optional[str] = None,
) -> str:
    lines = [
        f"## HMT Watch Tracker (`{mode}`)",
        f"- **Checked at:** {now_ist_str()}",
        f"- **HTTP requests made:** {requests_made} | **Saved (listing-first):** {requests_saved}",
    ]
    if note:
        lines.append(f"- **Note:** {note}")
    lines.append("")
    if alerts:
        lines.append("### Alerts Triggered")
        for a in alerts:
            lines.append(f"- {a}")
        lines.append("")
    if rows:
        lines.append("| Watch | Status | Qty | Price | Source | Note |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for r in rows:
            price = f"₹{int(r['price']):,}" if r.get("price") else "—"
            qty = str(r["available_qty"]) if r.get("available_qty") is not None else "—"
            safe_name = str(r["name"]).replace("|", "/")
            safe_note = str(r.get("note") or "").replace("|", "/")
            lines.append(f"| {safe_name} | `{r['status']}` | {qty} | {price} | {r.get('source', 'detail')} | {safe_note} |")
    return "\n".join(lines) + "\n"


def _write_step_summary(md: str) -> None:
    print(md)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")


class _NullDB:
    """Notifier doesn't touch DB when using direct send_* methods."""


async def run_cloud(
    mode: str,
    watchlist_path: Path = DEFAULT_WATCHLIST_PATH,
    state_path: Path = DEFAULT_STATE_PATH,
    is_scheduled: bool = False,
    loop_interval_sec: float = 0.0,
    loop_duration_sec: float = 0.0,
    max_passes: Optional[int] = None,
    scraper: Optional[HMTScraper] = None,
    notifier: Optional[Notifier] = None,
) -> int:
    channels = channels_from_env()
    owned_scraper = scraper is None
    scraper = scraper or HMTScraper()
    notifier = notifier or Notifier(_NullDB())  # type: ignore[arg-type]

    try:
        if mode == "find-chat-id":
            tg_token = (
                os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
                or os.environ.get("TELEGRAM_TOKEN", "").strip()
            )
            if not tg_token:
                _write_step_summary(
                    "## Find Telegram Chat ID\n- Missing `TELEGRAM_BOT_TOKEN` (or `TELEGRAM_TOKEN`) secret."
                )
                return 1
            res = await notifier.fetch_telegram_chat_ids(tg_token)
            if not res.get("ok"):
                _write_step_summary(f"## Find Telegram Chat ID\n- Failed: {res.get('error')}")
                return 1
            chats = res.get("chats") or []
            if not chats:
                _write_step_summary(
                    "## Find Telegram Chat ID\n"
                    "- No messages found yet. Open your bot in Telegram, tap **Start**, send `hi`, and re-run `find-chat-id`."
                )
                return 1
            lines = ["## Found Telegram Chat ID(s)", ""]
            for c in chats:
                lines.append(f"- **Chat ID:** `{c['chat_id']}` ({c['type']} — {c['label']})")
            lines.append("\nCopy the numeric Chat ID above into repository secret **`TELEGRAM_CHAT_ID`**.")
            _write_step_summary("\n".join(lines) + "\n")
            return 0

        if mode == "test-notification":
            if not channels:
                _write_step_summary(
                    "## HMT Watch Tracker (`test-notification`)\n"
                    "- No notification secrets configured. Add `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, "
                    "`DISCORD_WEBHOOK_URL`, `NTFY_TOPIC`, or `GENERIC_WEBHOOK_URL` in repository Secrets."
                )
                return 1
            results = await dispatch_alert(
                notifier,
                channels,
                event_type="test",
                title="Test Alert — HMT Watch Tracker (Cloud)",
                message="Zero-device GitHub Actions notifications are working! You'll get pinged here on restocks.",
                url=HMT_BASE_URL + "/",
                severity="success",
            )
            failed = [r for r in results if not r["ok"]]
            md_lines = ["## HMT Watch Tracker (`test-notification`)", ""]
            for r in results:
                icon = "OK" if r["ok"] else f"FAILED ({r.get('error')})"
                md_lines.append(f"- **{r['channel']}:** {icon}")
            _write_step_summary("\n".join(md_lines) + "\n")
            return 1 if failed else 0

        config = load_watchlist(watchlist_path)
        state = load_state(state_path)
        dry_run = mode == "dry-run"

        # 1. Active-hours gate (scheduled runs only; manual runs always execute)
        if is_scheduled and not is_in_active_hours(_active_hours_settings(config)):
            ah = config.get("active_hours_ist") or {}
            _write_step_summary(
                build_summary_markdown(
                    mode,
                    [],
                    [],
                    requests_made=0,
                    requests_saved=0,
                    note=f"Outside IST active hours ({ah.get('start', '09:00')}–{ah.get('end', '22:00')}). Skipped cleanly.",
                )
            )
            return 0

        # 2. Persistent circuit-breaker cooldown check
        cooldown_until_ts = _parse_iso_ts(state.get("cooldown_until"))
        if cooldown_until_ts and time.time() < cooldown_until_ts:
            mins_left = max(1, round((cooldown_until_ts - time.time()) / 60))
            _write_step_summary(
                build_summary_markdown(
                    mode,
                    [],
                    [],
                    requests_made=0,
                    requests_saved=0,
                    note=f"Rate-limit cooldown active ({mins_left} min remaining). Reason: {state.get('cooldown_reason')}",
                )
            )
            return 0
        if cooldown_until_ts and time.time() >= cooldown_until_ts:
            state["cooldown_until"] = None
            state["cooldown_reason"] = None
            state["cooldown_alert_sent"] = False

        proxy_raw = os.environ.get("HMT_PROXY_URL", "").strip()
        proxy_url = normalize_proxy_url(proxy_raw) if proxy_raw else None

        active_watches = []
        for raw in config.get("watches", []):
            if not raw.get("enabled", True):
                continue
            url = validate_hmt_url(raw["url"])
            active_watches.append({**raw, "url": url})

        if not active_watches:
            _write_step_summary(build_summary_markdown(mode, [], [], 0, 0, note="No enabled watches in watchlist.json."))
            return 0

        listing_first = bool(config.get("listing_first", True))
        listing_url = validate_hmt_url(config.get("listing_url") or f"{HMT_BASE_URL}/hmt_premium_watches")
        min_delay_sec = max(0.0, float(config.get("min_delay_sec", 1.0)))
        cooldown_min = max(5, min(240, int(config.get("cooldown_minutes", 30))))
        notify_coming_soon = bool(config.get("notify_on_coming_soon", False))
        notify_price_drop = bool(config.get("notify_on_price_drop", True))

        requests_made = 0
        requests_saved = 0
        rows: list[dict[str, Any]] = []
        alerts_triggered: list[str] = []
        alert_failures = 0
        watches_state: dict[str, Any] = state["watches"]
        passes_completed = 0
        rate_limited_hit = False
        stop_note: Optional[str] = None
        started_monotonic = time.monotonic()
        is_loop = (not dry_run) and (loop_interval_sec > 0 or loop_duration_sec > 0 or (max_passes is not None and max_passes > 1))

        async def trip_cooldown(reason: str, retry_after_sec: Optional[int]) -> None:
            nonlocal alert_failures, rate_limited_hit
            rate_limited_hit = True
            wait_sec = retry_after_sec if retry_after_sec is not None else cooldown_min * 60
            state["cooldown_until"] = datetime.fromtimestamp(time.time() + wait_sec, tz=timezone.utc).isoformat(timespec="seconds")
            state["cooldown_reason"] = reason
            if not state.get("cooldown_alert_sent"):
                state["cooldown_alert_sent"] = True
                mins = max(1, round(wait_sec / 60))
                title = f"HMT Tracker cooldown ({mins} min)"
                msg = f"{reason} Cloud checks paused for {mins} min to protect the IP."
                alerts_triggered.append(title)
                if channels:
                    res = await dispatch_alert(notifier, channels, "error", title, msg, severity="warning", dry_run=dry_run)
                    alert_failures += sum(1 for r in res if not r["ok"])

        while True:
            pass_rows: list[dict[str, Any]] = []
            # 3. Listing-first pass (optional, 1 request to check many watches)
            to_confirm: list[dict[str, Any]] = []
            if listing_first and len(active_watches) >= 2:
                scan = await scraper.scan_catalog(url=listing_url, limit=120, proxy_url=proxy_url, rotate_ua=True)
                requests_made += 1
                if scan.rate_limited:
                    await trip_cooldown(scan.error or f"HTTP {scan.http_status}", scan.retry_after_sec)
                    stop_note = scan.error
                    if not dry_run:
                        state["last_run_at"] = _utc_now_iso()
                        save_state(state, state_path)
                    break

                by_pid: dict[str, CatalogItem] = {}
                by_url: dict[str, CatalogItem] = {}
                for item in scan.items:
                    if item.product_id:
                        by_pid[item.product_id] = item
                    by_url[item.url.rstrip("/")] = item

                now_iso = _utc_now_iso()
                for entry in active_watches:
                    key = _watch_key(entry)
                    prev = watches_state.get(key) or {}
                    pid = extract_product_id_from_url(entry["url"])
                    match = (by_pid.get(pid) if pid else None) or by_url.get(entry["url"].rstrip("/"))

                    if (
                        match is not None
                        and match.status == "out_of_stock"
                        and prev.get("last_confirmed_status") == "out_of_stock"
                        and (match.price is None or prev.get("price") is None or match.price == prev.get("price"))
                    ):
                        requests_saved += 1
                        prev["last_checked_at"] = now_iso
                        prev["name"] = prev.get("name") or entry.get("name") or match.name
                        watches_state[key] = prev
                        pass_rows.append(
                            {
                                "name": prev["name"],
                                "status": "out_of_stock",
                                "price": prev.get("price") or match.price,
                                "source": "listing",
                                "note": "Unchanged — skipped detail page",
                            }
                        )
                    else:
                        to_confirm.append(entry)
            else:
                to_confirm = list(active_watches)

            # 4. Confirm individual product pages
            for idx, entry in enumerate(to_confirm):
                parsed = await scraper.fetch_watch(entry["url"], proxy_url=proxy_url, rotate_ua=True)
                requests_made += 1

                if parsed.rate_limited:
                    await trip_cooldown(parsed.error or f"HTTP {parsed.http_status}", parsed.retry_after_sec)
                    stop_note = parsed.error
                    pass_rows.append({"name": entry.get("name") or entry["url"], "status": "unknown", "price": None, "source": "detail", "note": parsed.error})
                    break

                key = _watch_key(entry)
                prev = dict(watches_state.get(key) or {})
                prev_status = prev.get("last_confirmed_status")
                prev_price = prev.get("price")
                name = entry.get("name") or parsed.name or prev.get("name") or entry["url"]
                now_iso = _utc_now_iso()

                if parsed.error:
                    pass_rows.append({"name": name, "status": prev_status or "unknown", "price": prev_price, "source": "detail", "note": parsed.error})
                    continue

                # Clear cooldown alert flag once healthy traffic resumes
                state["cooldown_alert_sent"] = False

                prev["name"] = name
                prev["url"] = entry["url"]
                prev["last_checked_at"] = now_iso
                if parsed.available_qty is not None:
                    prev["available_qty"] = parsed.available_qty
                if parsed.max_order_qty is not None:
                    prev["max_order_qty"] = parsed.max_order_qty
                price_dropped = False
                if parsed.price is not None:
                    if prev_price is not None and parsed.price < float(prev_price):
                        price_dropped = True
                    prev["price"] = parsed.price

                note = parsed.reason
                price_text = f"₹{int(parsed.price):,}" if parsed.price else "MRP N/A"
                qty_text = ""
                if parsed.available_qty is not None:
                    qty_text = f" Stock left: {parsed.available_qty}"
                    if parsed.max_order_qty is not None:
                        qty_text += f" (max {parsed.max_order_qty}/order)"
                    qty_text += "."

                if parsed.status in ("in_stock", "out_of_stock", "coming_soon"):
                    prev["last_confirmed_status"] = parsed.status
                    if parsed.status == "in_stock" and prev_status != "in_stock":
                        title = f"IN STOCK: {name}"
                        msg = f"{name} is now available to buy!{qty_text} Price: {price_text}. ({parsed.reason})"
                        alerts_triggered.append(title)
                        if channels:
                            res = await dispatch_alert(notifier, channels, "restock", title, msg, url=entry["url"], severity="success", dry_run=dry_run)
                            alert_failures += sum(1 for r in res if not r["ok"])
                    elif parsed.status == "coming_soon" and prev_status != "coming_soon" and notify_coming_soon:
                        title = f"Coming Soon: {name}"
                        msg = f"{name} switched to Coming Soon. Price: {price_text}."
                        alerts_triggered.append(title)
                        if channels:
                            res = await dispatch_alert(notifier, channels, "coming_soon", title, msg, url=entry["url"], severity="warning", dry_run=dry_run)
                            alert_failures += sum(1 for r in res if not r["ok"])

                if price_dropped and notify_price_drop:
                    target = entry.get("target_price")
                    if target is None or (parsed.price is not None and parsed.price <= float(target)):
                        title = f"Price Drop: {name}"
                        msg = f"Dropped from ₹{int(float(prev_price)):,} to {price_text}."
                        alerts_triggered.append(title)
                        if channels:
                            res = await dispatch_alert(notifier, channels, "price_drop", title, msg, url=entry["url"], severity="warning", dry_run=dry_run)
                            alert_failures += sum(1 for r in res if not r["ok"])

                watches_state[key] = prev
                pass_rows.append(
                    {
                        "name": name,
                        "status": parsed.status,
                        "available_qty": parsed.available_qty,
                        "price": parsed.price,
                        "source": "detail",
                        "note": note,
                    }
                )

                if idx < len(to_confirm) - 1 and min_delay_sec > 0:
                    await asyncio.sleep(min_delay_sec)

            rows = pass_rows
            passes_completed += 1
            state["initialized"] = True
            state["last_run_at"] = _utc_now_iso()
            if not dry_run:
                save_state(state, state_path)

            if rate_limited_hit or not is_loop:
                break
            if max_passes is not None and passes_completed >= max_passes:
                break
            if is_scheduled and not is_in_active_hours(_active_hours_settings(config)):
                stop_note = "Reached end of IST active hours window."
                break

            base_wait = max(0.0, float(loop_interval_sec))
            jitter = base_wait * 0.2
            sleep_sec = max(0.0, base_wait + random.uniform(-jitter, jitter))
            if loop_duration_sec > 0:
                elapsed = time.monotonic() - started_monotonic
                remaining = loop_duration_sec - elapsed
                # Avoid starting a pass if we don't have time left
                if remaining <= max(sleep_sec, 10.0):
                    break
            if sleep_sec > 0:
                await asyncio.sleep(sleep_sec)

        note_parts: list[str] = []
        if is_loop:
            note_parts.append(f"Loop mode: completed {passes_completed} pass(es).")
        if stop_note:
            note_parts.append(stop_note)
        if dry_run:
            note_parts.append("Dry run — state not saved, alerts not sent.")
        elif not channels:
            note_parts.append("No notification secrets set yet (alerts logged to summary only).")
        note_text = " ".join(note_parts) if note_parts else None
        _write_step_summary(build_summary_markdown(mode, rows, alerts_triggered, requests_made, requests_saved, note=note_text))
        return 1 if alert_failures > 0 else 0
    finally:
        if owned_scraper:
            await scraper.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-device HMT Watch Tracker runner")
    parser.add_argument("mode", nargs="?", default="scan", choices=["scan", "dry-run", "test-notification", "find-chat-id"])
    parser.add_argument("--watchlist", type=Path, default=DEFAULT_WATCHLIST_PATH)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    parser.add_argument("--scheduled", action="store_true", help="Respect active_hours_ist gate")
    parser.add_argument("--interval", type=float, default=0.0, help="Seconds between passes in loop mode (0 = single pass)")
    parser.add_argument("--duration", type=float, default=0.0, help="Max loop duration in seconds (0 = unlimited when --interval > 0)")
    args = parser.parse_args(argv)
    return asyncio.run(
        run_cloud(
            mode=args.mode,
            watchlist_path=args.watchlist,
            state_path=args.state,
            is_scheduled=args.scheduled,
            loop_interval_sec=args.interval,
            loop_duration_sec=args.duration,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
