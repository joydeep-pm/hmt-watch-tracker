"""Background polling engine with jitter, retries, proxy failover, and alert triggers."""

from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from typing import Any, Optional

from .db import Database, utc_now_iso
from .notifier import Notifier
from .proxy_pool import ProxyPool
from .scraper import HMTScraper, ParsedWatch


def _parse_iso(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


class TrackerEngine:
    """Schedules and executes periodic watch checks with safe spacing and backoff."""

    def __init__(self, db: Database, proxy_pool: ProxyPool, scraper: HMTScraper, notifier: Notifier) -> None:
        self.db = db
        self.proxy_pool = proxy_pool
        self.scraper = scraper
        self.notifier = notifier

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._check_lock = asyncio.Lock()
        self._wake_event = asyncio.Event()

        self.is_checking = False
        self.current_watch_name: Optional[str] = None
        self.last_cycle_at: Optional[str] = None
        self.next_check_at: Optional[str] = None
        self.last_route_label: str = "Direct (Local IP)"
        self.last_exit_ip: Optional[str] = None

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="hmt-tracker-loop")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def wake(self) -> None:
        self._wake_event.set()

    def get_status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        return {
            "poll_enabled": settings.get("poll_enabled", "true").lower() == "true",
            "proxy_mode": settings.get("proxy_mode", "direct"),
            "is_checking": self.is_checking,
            "current_watch_name": self.current_watch_name,
            "last_cycle_at": self.last_cycle_at,
            "next_check_at": self.next_check_at,
            "last_route_label": self.last_route_label,
            "last_exit_ip": self.last_exit_ip or self.proxy_pool.get_cached_direct_ip(),
        }

    def _next_interval_sec(self, base_sec: int, jitter_pct: int) -> float:
        base = max(15, int(base_sec))
        jitter = max(0, min(50, int(jitter_pct))) / 100.0
        delta = base * jitter
        return max(15.0, base + random.uniform(-delta, delta))

    async def _run_loop(self) -> None:
        # Short initial delay so UI renders immediately on launch
        await asyncio.sleep(2.0)
        while not self._stop_event.is_set():
            settings = self.db.get_settings()
            poll_enabled = settings.get("poll_enabled", "true").lower() == "true"

            if not poll_enabled:
                self.next_check_at = None
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
                continue

            default_interval = int(settings.get("poll_interval_sec", "180") or 180)
            jitter_pct = int(settings.get("jitter_pct", "20") or 20)
            min_delay_ms = max(200, int(settings.get("min_delay_ms", "750") or 750))

            watches = [w for w in self.db.list_watches(include_history=False) if w["enabled"]]
            now_ts = time.time()
            due_watches = []
            soonest_due = now_ts + default_interval

            for w in watches:
                interval = int(w["check_interval_sec"] or default_interval)
                last_ts = _parse_iso(w.get("last_checked_at"))
                if last_ts is None:
                    due_watches.append(w)
                    soonest_due = now_ts
                else:
                    target = last_ts + interval
                    if target <= now_ts:
                        due_watches.append(w)
                    elif target < soonest_due:
                        soonest_due = target

            if due_watches:
                for idx, w in enumerate(due_watches):
                    if self._stop_event.is_set():
                        break
                    # Check if polling was paused mid-cycle
                    if self.db.get_setting("poll_enabled", "true").lower() != "true":
                        break
                    await self.check_watch(w["id"])
                    if idx < len(due_watches) - 1:
                        await asyncio.sleep(min_delay_ms / 1000.0)
                self.last_cycle_at = utc_now_iso()
                wait_sec = self._next_interval_sec(default_interval, jitter_pct)
            else:
                wait_sec = max(5.0, min(60.0, soonest_due - time.time()))

            self.next_check_at = datetime.fromtimestamp(time.time() + wait_sec, tz=timezone.utc).isoformat(timespec="seconds")
            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=wait_sec)
            except asyncio.TimeoutError:
                pass

    async def check_all_now(self) -> list[dict[str, Any]]:
        watches = [w for w in self.db.list_watches(include_history=False) if w["enabled"]]
        if not watches:
            return []
        min_delay_ms = max(200, int(self.db.get_setting("min_delay_ms", "750") or 750))
        results = []
        for idx, w in enumerate(watches):
            res = await self.check_watch(w["id"])
            results.append(res)
            if idx < len(watches) - 1:
                await asyncio.sleep(min_delay_ms / 1000.0)
        self.last_cycle_at = utc_now_iso()
        return results

    async def check_watch(self, watch_id: int) -> dict[str, Any]:
        async with self._check_lock:
            watch = self.db.get_watch(watch_id)
            if not watch:
                return {"ok": False, "error": "Watch not found"}

            settings = self.db.get_settings()
            timeout_sec = float(settings.get("request_timeout_sec", "20") or 20)
            max_retries = max(0, min(5, int(settings.get("max_retries", "2") or 2)))
            rotate_ua = settings.get("rotate_user_agent", "true").lower() == "true"

            self.is_checking = True
            self.current_watch_name = watch["name"]
            try:
                parsed: Optional[ParsedWatch] = None
                used_route = self.proxy_pool.select_route(proxy_id_override=watch.get("proxy_id"))
                for attempt in range(max_retries + 1):
                    if attempt > 0:
                        await asyncio.sleep(min(4.0, 0.8 * (2 ** (attempt - 1))))
                        # On retry without explicit watch proxy override, rotate route
                        if not watch.get("proxy_id"):
                            used_route = self.proxy_pool.select_route()

                    parsed = await self.scraper.fetch_watch(
                        watch["url"],
                        proxy_url=used_route.proxy_url,
                        timeout_sec=timeout_sec,
                        rotate_ua=rotate_ua,
                    )
                    if parsed.error is None:
                        if used_route.proxy_id is not None:
                            self.db.record_proxy_result(used_route.proxy_id, ok=True, latency_ms=parsed.latency_ms)
                        break
                    else:
                        if used_route.proxy_id is not None:
                            self.db.record_proxy_result(
                                used_route.proxy_id,
                                ok=False,
                                latency_ms=parsed.latency_ms,
                                error=parsed.error,
                            )
                        # Stop retrying immediately on rate limits / forbidden
                        if parsed.http_status in (403, 429):
                            break

                assert parsed is not None
                exit_ip = None
                if used_route.proxy_id is not None:
                    p = self.db.get_proxy(used_route.proxy_id)
                    exit_ip = p.get("last_ip") if p else None
                else:
                    exit_ip = self.proxy_pool.get_cached_direct_ip()

                self.last_route_label = used_route.label
                if exit_ip:
                    self.last_exit_ip = exit_ip

                return await self._apply_check_result(
                    watch=watch,
                    parsed=parsed,
                    route_label=used_route.label,
                    exit_ip=exit_ip,
                    settings=settings,
                )
            finally:
                self.is_checking = False
                self.current_watch_name = None

    async def _apply_check_result(
        self,
        watch: dict[str, Any],
        parsed: ParsedWatch,
        route_label: str,
        exit_ip: Optional[str],
        settings: dict[str, str],
    ) -> dict[str, Any]:
        now = utc_now_iso()
        prev_status = watch.get("last_confirmed_status")
        prev_price = watch.get("price")
        consecutive_errors = int(watch.get("consecutive_errors") or 0)

        self.db.record_check(
            watch_id=watch["id"],
            status=parsed.status,
            price=parsed.price,
            latency_ms=parsed.latency_ms,
            proxy_label=route_label,
            exit_ip=exit_ip,
            error=parsed.error,
            http_status=parsed.http_status,
            checked_at=now,
        )

        updates: dict[str, Any] = {
            "last_checked_at": now,
            "last_latency_ms": parsed.latency_ms,
            "last_exit_ip": exit_ip,
        }

        if parsed.error:
            consecutive_errors += 1
            updates["consecutive_errors"] = consecutive_errors
            updates["last_error"] = parsed.error
            self.db.update_watch(watch["id"], updates)

            threshold = int(settings.get("error_streak_threshold", "5") or 5)
            if consecutive_errors == threshold and settings.get("notify_on_error_streak", "true").lower() == "true":
                title = f"Check errors on {watch['name']}"
                msg = f"{consecutive_errors} consecutive failures via {route_label}. Last error: {parsed.error}"
                self.db.add_event("error", title, msg, severity="error", watch_id=watch["id"])
                await self.notifier.broadcast("error", title, msg, url=watch["url"], severity="error")

            return {"ok": False, "watch": self.db.get_watch(watch["id"]), "error": parsed.error, "route": route_label}

        # Healthy fetch
        updates["consecutive_errors"] = 0
        updates["last_error"] = None
        if parsed.product_id and not watch.get("product_id"):
            updates["product_id"] = parsed.product_id
        if parsed.name and (watch["name"].startswith("HMT Watch") or watch["name"] == watch["url"] or not watch["name"]):
            updates["name"] = parsed.name
        elif parsed.name and len(watch["name"]) < 8:
            updates["name"] = parsed.name
        if parsed.model_no:
            updates["model_no"] = parsed.model_no
        if parsed.collection:
            updates["collection"] = parsed.collection
        if parsed.movement:
            updates["movement"] = parsed.movement
        if parsed.dial_color:
            updates["dial_color"] = parsed.dial_color
        if parsed.case_width:
            updates["case_width"] = parsed.case_width
        if parsed.image_url:
            updates["image_url"] = parsed.image_url

        # Price handling
        price_dropped = False
        if parsed.price is not None:
            if prev_price is not None and parsed.price != prev_price:
                updates["previous_price"] = prev_price
                if parsed.price < prev_price:
                    price_dropped = True
            updates["price"] = parsed.price

        # Status transition handling
        triggered_event: Optional[str] = None
        if parsed.status in ("in_stock", "out_of_stock", "coming_soon"):
            updates["status"] = parsed.status
            updates["last_confirmed_status"] = parsed.status
            if prev_status != parsed.status:
                updates["last_status_change_at"] = now
                if parsed.status == "in_stock":
                    updates["last_restocked_at"] = now
                    updates["restock_count"] = int(watch.get("restock_count") or 0) + 1
                    triggered_event = "restock"
                elif parsed.status == "coming_soon":
                    triggered_event = "coming_soon"
                elif prev_status == "in_stock" and parsed.status == "out_of_stock":
                    triggered_event = "sold_out"
        else:
            # Keep last confirmed status visible if present, else unknown
            if not prev_status:
                updates["status"] = "unknown"

        updated_watch = self.db.update_watch(watch["id"], updates)
        watch_name = updated_watch["name"] if updated_watch else watch["name"]
        price_text = f"₹{int(parsed.price):,}" if parsed.price else "MRP N/A"

        # Emit events & alerts
        if triggered_event == "restock" and settings.get("notify_on_restock", "true").lower() == "true":
            title = f"IN STOCK: {watch_name}"
            msg = f"{watch_name} is now available to buy! Price: {price_text}. ({parsed.reason})"
            if prev_status:
                msg += f" Previous status: {prev_status.replace('_', ' ')}."
            self.db.add_event(
                "restock",
                title,
                msg,
                severity="success",
                watch_id=watch["id"],
                meta={"price": parsed.price, "route": route_label, "reason": parsed.reason},
            )
            await self.notifier.broadcast("restock", title, msg, url=watch["url"], severity="success")

        elif triggered_event == "coming_soon":
            title = f"Coming Soon: {watch_name}"
            msg = f"{watch_name} changed to Coming Soon. Price: {price_text}."
            self.db.add_event("coming_soon", title, msg, severity="warning", watch_id=watch["id"])
            if settings.get("notify_on_coming_soon", "false").lower() == "true":
                await self.notifier.broadcast("coming_soon", title, msg, url=watch["url"], severity="warning")

        elif triggered_event == "sold_out":
            title = f"Sold Out: {watch_name}"
            msg = f"{watch_name} is back to Out Of Stock."
            self.db.add_event("sold_out", title, msg, severity="info", watch_id=watch["id"])

        if price_dropped and settings.get("notify_on_price_drop", "true").lower() == "true":
            target = watch.get("target_price")
            if target is None or (parsed.price is not None and parsed.price <= float(target)):
                title = f"Price Drop: {watch_name}"
                msg = f"Dropped from ₹{int(prev_price):,} to {price_text}."
                self.db.add_event("price_drop", title, msg, severity="warning", watch_id=watch["id"])
                await self.notifier.broadcast("price_drop", title, msg, url=watch["url"], severity="warning")

        return {
            "ok": True,
            "watch": updated_watch,
            "parsed_status": parsed.status,
            "reason": parsed.reason,
            "route": route_label,
            "triggered_event": triggered_event,
        }
