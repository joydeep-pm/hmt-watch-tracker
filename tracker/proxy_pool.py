"""Proxy normalization, masking, rotation strategies, and IP health checks."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote, urlparse, urlunparse

import httpx

from .db import Database

ALLOWED_SCHEMES = {"http", "https", "socks5", "socks5h", "socks4"}


def normalize_proxy_url(raw: str) -> str:
    """Normalize proxy strings including host:port and host:port:user:pass."""
    text = raw.strip()
    if not text:
        raise ValueError("Proxy URL cannot be empty")

    if "://" not in text:
        parts = text.split(":")
        if len(parts) == 4:
            host, port, user, password = parts
            if not port.isdigit():
                raise ValueError(f"Invalid port in proxy: {text}")
            text = f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
        elif len(parts) == 2:
            host, port = parts
            if not port.isdigit():
                raise ValueError(f"Invalid port in proxy: {text}")
            text = f"http://{host}:{port}"
        else:
            text = f"http://{text}"

    parsed = urlparse(text)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError(f"Unsupported proxy scheme '{parsed.scheme}'. Use http, https, socks5, or socks4.")
    if not parsed.hostname or not parsed.port:
        raise ValueError(f"Proxy must include hostname and port: {raw}")

    return urlunparse(parsed._replace(scheme=parsed.scheme.lower()))


def mask_proxy_url(url: str) -> str:
    """Redact credentials when exposing proxy URLs to the dashboard UI."""
    try:
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            auth = f"{parsed.username or ''}:***@"
            hostport = f"{parsed.hostname}:{parsed.port}" if parsed.port else (parsed.hostname or "")
            return f"{parsed.scheme}://{auth}{hostport}"
        return url
    except Exception:
        return url


def derive_proxy_label(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme.upper()} {parsed.hostname}:{parsed.port}"


@dataclass(frozen=True)
class SelectedRoute:
    proxy_id: Optional[int]
    label: str
    proxy_url: Optional[str]


class ProxyPool:
    """Selects direct local IP or configured proxies based on rotation mode."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._rr_index = 0
        self._cached_direct_ip: Optional[str] = None
        self._cached_direct_ip_at: float = 0.0

    def select_route(self, proxy_id_override: Optional[int] = None) -> SelectedRoute:
        if proxy_id_override is not None:
            proxy = self.db.get_proxy(proxy_id_override)
            if proxy and proxy["enabled"]:
                return SelectedRoute(
                    proxy_id=proxy["id"],
                    label=proxy["label"],
                    proxy_url=proxy["url"],
                )

        mode = self.db.get_setting("proxy_mode", "direct")
        if mode == "direct":
            return SelectedRoute(proxy_id=None, label="Direct (Local IP)", proxy_url=None)

        enabled_proxies = [p for p in self.db.list_proxies() if p["enabled"]]
        if not enabled_proxies:
            return SelectedRoute(proxy_id=None, label="Direct (No proxies enabled)", proxy_url=None)

        if mode == "random":
            chosen = random.choice(enabled_proxies)
        elif mode == "failover":
            healthy = [p for p in enabled_proxies if p["status"] == "healthy"]
            untested = [p for p in enabled_proxies if p["status"] == "untested"]
            pool = healthy or untested or enabled_proxies
            pool.sort(key=lambda p: (p["fail_count"], p["last_latency_ms"] or 99999))
            chosen = pool[0]
        else:  # round_robin
            with self._lock:
                chosen = enabled_proxies[self._rr_index % len(enabled_proxies)]
                self._rr_index = (self._rr_index + 1) % max(len(enabled_proxies), 1)

        return SelectedRoute(
            proxy_id=chosen["id"],
            label=chosen["label"],
            proxy_url=chosen["url"],
        )

    def get_cached_direct_ip(self) -> Optional[str]:
        return self._cached_direct_ip

    async def probe_ip(self, proxy_url: Optional[str] = None, timeout_sec: float = 12.0) -> dict[str, object]:
        """Measure latency and discover external exit IP for direct mode or a proxy."""
        endpoints = [
            "https://api.ipify.org?format=json",
            "https://httpbin.org/ip",
        ]
        started = time.perf_counter()
        last_error = "Unable to reach IP check endpoint"
        for endpoint in endpoints:
            try:
                async with httpx.AsyncClient(
                    proxy=proxy_url,
                    timeout=timeout_sec,
                    follow_redirects=True,
                ) as client:
                    resp = await client.get(endpoint)
                    resp.raise_for_status()
                    data = resp.json()
                    ip = str(data.get("ip") or data.get("origin") or "").split(",")[0].strip()
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    if proxy_url is None and ip:
                        self._cached_direct_ip = ip
                        self._cached_direct_ip_at = time.time()
                    return {"ok": True, "ip": ip or "unknown", "latency_ms": latency_ms, "error": None}
            except Exception as exc:
                last_error = str(exc)
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "ip": None, "latency_ms": latency_ms, "error": last_error}

    async def test_proxy(self, proxy_id: int, timeout_sec: float = 12.0) -> dict[str, object]:
        proxy = self.db.get_proxy(proxy_id)
        if not proxy:
            return {"ok": False, "error": "Proxy not found"}
        result = await self.probe_ip(proxy_url=proxy["url"], timeout_sec=timeout_sec)
        self.db.record_proxy_result(
            proxy_id=proxy_id,
            ok=bool(result["ok"]),
            latency_ms=result.get("latency_ms"),  # type: ignore[arg-type]
            exit_ip=result.get("ip"),  # type: ignore[arg-type]
            error=result.get("error"),  # type: ignore[arg-type]
        )
        result["proxy"] = mask_proxy_dict(self.db.get_proxy(proxy_id))
        return result


def mask_proxy_dict(proxy: Optional[dict]) -> Optional[dict]:
    if not proxy:
        return None
    out = dict(proxy)
    out["masked_url"] = mask_proxy_url(out["url"])
    out.pop("url", None)
    return out
