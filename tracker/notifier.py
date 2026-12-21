"""Notification dispatchers for Telegram, Discord, ntfy.sh, and generic webhooks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from .db import Database, utc_now_iso

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist_str() -> str:
    return datetime.now(IST).strftime("%d %b %Y, %I:%M:%S %p IST")


def is_in_quiet_hours(settings: dict[str, str]) -> bool:
    if settings.get("quiet_hours_enabled", "false").lower() != "true":
        return False
    start_str = settings.get("quiet_hours_start", "23:00")
    end_str = settings.get("quiet_hours_end", "08:00")
    try:
        sh, sm = (int(x) for x in start_str.split(":"))
        eh, em = (int(x) for x in end_str.split(":"))
    except ValueError:
        return False
    now_ist = datetime.now(IST)
    cur = now_ist.hour * 60 + now_ist.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def mask_channel_dict(channel: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not channel:
        return None
    out = dict(channel)
    cfg = dict(out.get("config") or {})
    for secret_key in ("bot_token", "auth_header", "token"):
        val = cfg.get(secret_key, "")
        if val:
            if len(val) > 10:
                cfg[secret_key] = val[:4] + "••••" + val[-4:]
            else:
                cfg[secret_key] = "••••••"
    if cfg.get("webhook_url"):
        url = cfg["webhook_url"]
        if len(url) > 36:
            cfg["webhook_url_preview"] = url[:28] + "••••" + url[-6:]
    out["config"] = cfg
    return out


class Notifier:
    """Delivers watch alerts across all enabled notification channels."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def send_telegram(self, config: dict[str, str], title: str, message: str, url: Optional[str] = None) -> tuple[bool, Optional[str]]:
        token = (config.get("bot_token") or "").strip()
        chat_id = (config.get("chat_id") or "").strip()
        if not token or not chat_id:
            return False, "Missing Telegram bot_token or chat_id"

        lines = [title, "", message]
        if url:
            lines.extend(["", f"Link: {url}"])
        lines.append(f"Time: {now_ist_str()}")
        text = "\n".join(lines)[:4000]

        endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(endpoint, json=payload)
                data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                if resp.status_code == 200 and data.get("ok"):
                    return True, None
                return False, data.get("description") or f"HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)

    async def fetch_telegram_chat_ids(self, bot_token: str) -> dict[str, Any]:
        token = bot_token.strip()
        endpoint = f"https://api.telegram.org/bot{token}/getUpdates"
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(endpoint)
                data = resp.json()
                if resp.status_code != 200 or not data.get("ok"):
                    return {"ok": False, "error": data.get("description") or f"HTTP {resp.status_code}", "chats": []}
                seen: dict[str, dict[str, str]] = {}
                for upd in data.get("result", []):
                    msg = upd.get("message") or upd.get("channel_post") or {}
                    chat = msg.get("chat") or {}
                    cid = chat.get("id")
                    if cid is None:
                        continue
                    key = str(cid)
                    seen[key] = {
                        "chat_id": key,
                        "type": str(chat.get("type") or "private"),
                        "label": str(chat.get("title") or chat.get("username") or chat.get("first_name") or key),
                    }
                return {"ok": True, "chats": list(seen.values()), "error": None}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "chats": []}

    async def send_discord(
        self, config: dict[str, str], title: str, message: str, url: Optional[str] = None, severity: str = "info"
    ) -> tuple[bool, Optional[str]]:
        webhook_url = (config.get("webhook_url") or "").strip()
        if not webhook_url:
            return False, "Missing Discord webhook_url"

        color_map = {"success": 0x1B5E43, "warning": 0xB07D2B, "error": 0xB9382C, "info": 0x2F5F8F}
        embed: dict[str, Any] = {
            "title": title[:250],
            "description": message[:3900],
            "color": color_map.get(severity, 0x1B5E43),
            "footer": {"text": f"HMT Watch Tracker • {now_ist_str()}"},
        }
        if url:
            embed["url"] = url
        payload = {"embeds": [embed]}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(webhook_url, json=payload)
                if 200 <= resp.status_code < 300:
                    return True, None
                return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            return False, str(exc)

    async def send_ntfy(
        self, config: dict[str, str], title: str, message: str, url: Optional[str] = None, severity: str = "info"
    ) -> tuple[bool, Optional[str]]:
        server = (config.get("server") or "https://ntfy.sh").strip().rstrip("/")
        topic = (config.get("topic") or "").strip()
        if not topic:
            return False, "Missing ntfy topic"

        priority_map = {"success": "5", "error": "4", "warning": "3", "info": "3"}
        headers: dict[str, str] = {
            "Title": title[:200],
            "Priority": priority_map.get(severity, "3"),
            "Tags": "watch,bell" if severity == "success" else "watch",
        }
        if url:
            headers["Click"] = url
        if config.get("token"):
            headers["Authorization"] = f"Bearer {config['token'].strip()}"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(f"{server}/{topic}", content=message.encode("utf-8"), headers=headers)
                if 200 <= resp.status_code < 300:
                    return True, None
                return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            return False, str(exc)

    async def send_webhook(
        self,
        config: dict[str, str],
        event_type: str,
        title: str,
        message: str,
        url: Optional[str] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> tuple[bool, Optional[str]]:
        webhook_url = (config.get("webhook_url") or "").strip()
        if not webhook_url:
            return False, "Missing webhook_url"

        headers = {"Content-Type": "application/json"}
        if config.get("auth_header"):
            headers["Authorization"] = config["auth_header"].strip()
        payload = {
            "source": "hmt-watch-tracker",
            "event_type": event_type,
            "title": title,
            "message": message,
            "url": url,
            "timestamp_ist": now_ist_str(),
            "meta": meta or {},
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(webhook_url, json=payload, headers=headers)
                if 200 <= resp.status_code < 300:
                    return True, None
                return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            return False, str(exc)

    async def send_to_channel(
        self,
        channel: dict[str, Any],
        event_type: str,
        title: str,
        message: str,
        url: Optional[str] = None,
        severity: str = "info",
        meta: Optional[dict[str, Any]] = None,
    ) -> tuple[bool, Optional[str]]:
        ctype = channel["type"]
        cfg = channel.get("config") or {}
        if ctype == "telegram":
            ok, err = await self.send_telegram(cfg, title, message, url)
        elif ctype == "discord":
            ok, err = await self.send_discord(cfg, title, message, url, severity)
        elif ctype == "ntfy":
            ok, err = await self.send_ntfy(cfg, title, message, url, severity)
        elif ctype == "webhook":
            ok, err = await self.send_webhook(cfg, event_type, title, message, url, meta)
        else:
            ok, err = False, f"Unsupported channel type: {ctype}"

        if ok:
            self.db.update_channel(channel["id"], last_sent_at=utc_now_iso(), clear_error=True)
        else:
            self.db.update_channel(channel["id"], last_error=err or "Delivery failed")
        return ok, err

    async def broadcast(
        self,
        event_type: str,
        title: str,
        message: str,
        url: Optional[str] = None,
        severity: str = "info",
        meta: Optional[dict[str, Any]] = None,
        bypass_quiet_hours: bool = False,
    ) -> dict[str, Any]:
        settings = self.db.get_settings()
        if not bypass_quiet_hours and is_in_quiet_hours(settings):
            return {"sent": 0, "failed": 0, "skipped": True, "reason": "quiet_hours"}

        channels = [c for c in self.db.list_channels() if c["enabled"]]
        sent = 0
        failed = 0
        results = []
        for ch in channels:
            ok, err = await self.send_to_channel(
                ch, event_type=event_type, title=title, message=message, url=url, severity=severity, meta=meta
            )
            if ok:
                sent += 1
            else:
                failed += 1
            results.append({"channel_id": ch["id"], "name": ch["name"], "type": ch["type"], "ok": ok, "error": err})
        return {"sent": sent, "failed": failed, "skipped": False, "results": results}
