"""Tests for zero-device cloud_scan.py runner."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cloud_scan import channels_from_env, load_state, run_cloud, save_state
from tracker.scraper import CatalogItem, CatalogScanResult, ParsedWatch


class FakeScraper:
    def __init__(self, scan_result=None, watch_results=None):
        self.scan_result = scan_result
        self.watch_results = watch_results or {}
        self.fetched_urls = []
        self.scanned_urls = []

    async def scan_catalog(self, url, limit=120, proxy_url=None, timeout_sec=25.0, rotate_ua=True):
        self.scanned_urls.append(url)
        return self.scan_result

    async def fetch_watch(self, url, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
        self.fetched_urls.append(url)
        return self.watch_results[url]

    async def close(self):
        return None


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def send_telegram(self, cfg, title, message, url=None):
        self.sent.append(("telegram", title, message, url))
        return True, None

    async def send_ntfy(self, cfg, title, message, url=None, severity="info"):
        self.sent.append(("ntfy", title, message, url))
        return True, None

    async def send_discord(self, cfg, title, message, url=None, severity="info"):
        self.sent.append(("discord", title, message, url))
        return True, None

    async def send_webhook(self, cfg, event_type, title, message, url=None, meta=None):
        self.sent.append(("webhook", title, message, url))
        return True, None


def _write_watchlist(path: Path, watches: list[dict], **extra) -> Path:
    cfg = {
        "listing_first": True,
        "listing_url": "https://www.hmtwatches.in/hmt_premium_watches",
        "active_hours_ist": {"enabled": False, "start": "09:00", "end": "22:00"},
        "min_delay_sec": 0.0,
        "cooldown_minutes": 30,
        "watches": watches,
        **extra,
    }
    p = path / "watchlist.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def test_channels_from_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    monkeypatch.setenv("NTFY_TOPIC", "my-hmt-topic")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("GENERIC_WEBHOOK_URL", raising=False)

    chs = channels_from_env()
    assert [c["type"] for c in chs] == ["telegram", "ntfy"]


def test_cloud_listing_first_and_restock_alert(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("GENERIC_WEBHOOK_URL", raising=False)

    w1_url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    w2_url = "https://www.hmtwatches.in/product-986-hmt-kohinoor-automatic-maroon"
    wl = _write_watchlist(
        tmp_path,
        [
            {"url": w1_url, "name": "HMT Kohinoor Quartz B1 Maroon", "enabled": True},
            {"url": w2_url, "name": "HMT Kohinoor Automatic Maroon", "enabled": True},
        ],
    )
    state_path = tmp_path / "state.json"

    # Seed previous confirmed out_of_stock state
    save_state(
        {
            "version": 1,
            "initialized": True,
            "watches": {
                "pid:1098": {"last_confirmed_status": "out_of_stock", "price": 2899.0},
                "pid:986": {"last_confirmed_status": "out_of_stock", "price": 11199.0},
            },
        },
        state_path,
    )

    scraper = FakeScraper(
        scan_result=CatalogScanResult(
            source_url="https://www.hmtwatches.in/hmt_premium_watches",
            http_status=200,
            latency_ms=100,
            items=[
                CatalogItem("1098", "HMT Kohinoor Quartz B1 Maroon", w1_url, 2899.0, "out_of_stock"),
                CatalogItem("986", "HMT Kohinoor Automatic Maroon", w2_url, 11199.0, "in_stock"),
            ],
        ),
        watch_results={
            w2_url: ParsedWatch(
                url=w2_url,
                product_id="986",
                name="HMT Kohinoor Automatic Maroon",
                status="in_stock",
                price=11199.0,
                available_qty=7,
                max_order_qty=1,
                reason="Active purchase button detected (add to cart)",
                http_status=200,
                latency_ms=90,
            )
        },
    )
    notifier = FakeNotifier()

    rc = asyncio.run(run_cloud("scan", watchlist_path=wl, state_path=state_path, scraper=scraper, notifier=notifier))
    assert rc == 0
    assert scraper.fetched_urls == [w2_url]  # skipped unchanged OOS w1
    assert len(notifier.sent) == 1
    assert "IN STOCK: HMT Kohinoor Automatic Maroon" in notifier.sent[0][1]
    assert "Stock left: 7 (max 1/order)." in notifier.sent[0][2]

    saved = load_state(state_path)
    assert saved["watches"]["pid:986"]["last_confirmed_status"] == "in_stock"
    assert saved["watches"]["pid:986"]["available_qty"] == 7
    assert saved["watches"]["pid:986"]["max_order_qty"] == 1


def test_cloud_cooldown_persists_across_runs(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    w1_url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    wl = _write_watchlist(tmp_path, [{"url": w1_url, "name": "Kohinoor", "enabled": True}], listing_first=False)
    state_path = tmp_path / "state.json"

    # Run 1 hits 429 and sets cooldown
    scraper1 = FakeScraper(
        watch_results={
            w1_url: ParsedWatch(
                url=w1_url,
                status="unknown",
                http_status=429,
                error="Rate-limited (HTTP 429)",
                rate_limited=True,
                retry_after_sec=600,
            )
        }
    )
    notifier = FakeNotifier()
    rc1 = asyncio.run(run_cloud("scan", watchlist_path=wl, state_path=state_path, scraper=scraper1, notifier=notifier))
    assert rc1 == 0
    assert len(notifier.sent) == 1
    assert "cooldown" in notifier.sent[0][1].lower()
    assert load_state(state_path)["cooldown_until"] is not None

    # Run 2 respects persisted cooldown and makes 0 HTTP requests
    scraper2 = FakeScraper()
    rc2 = asyncio.run(run_cloud("scan", watchlist_path=wl, state_path=state_path, scraper=scraper2, notifier=notifier))
    assert rc2 == 0
    assert scraper2.fetched_urls == []
    assert scraper2.scanned_urls == []


def test_cloud_dry_run_does_not_write_state(tmp_path: Path):
    w1_url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    wl = _write_watchlist(tmp_path, [{"url": w1_url, "name": "Kohinoor", "enabled": True}], listing_first=False)
    state_path = tmp_path / "state.json"

    scraper = FakeScraper(
        watch_results={
            w1_url: ParsedWatch(url=w1_url, product_id="1098", name="Kohinoor", status="out_of_stock", price=2899.0, http_status=200)
        }
    )
    rc = asyncio.run(run_cloud("dry-run", watchlist_path=wl, state_path=state_path, scraper=scraper, notifier=FakeNotifier()))
    assert rc == 0
    assert not state_path.exists()


def test_cloud_loop_mode_alerts_on_second_pass(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("GENERIC_WEBHOOK_URL", raising=False)

    w1_url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    wl = _write_watchlist(tmp_path, [{"url": w1_url, "name": "Kohinoor", "enabled": True}], listing_first=False, min_delay_sec=0.0)
    state_path = tmp_path / "state.json"

    class FlippingScraper:
        def __init__(self):
            self.calls = 0

        async def fetch_watch(self, url, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
            self.calls += 1
            if self.calls == 1:
                return ParsedWatch(url=url, product_id="1098", name="Kohinoor", status="out_of_stock", price=2899.0, http_status=200)
            return ParsedWatch(url=url, product_id="1098", name="Kohinoor", status="in_stock", price=2899.0, http_status=200, reason="Active Add To Cart")

        async def close(self):
            return None

    scraper = FlippingScraper()
    notifier = FakeNotifier()
    rc = asyncio.run(
        run_cloud(
            "scan",
            watchlist_path=wl,
            state_path=state_path,
            loop_interval_sec=0.01,
            max_passes=2,
            scraper=scraper,
            notifier=notifier,
        )
    )
    assert rc == 0
    assert scraper.calls == 2
    assert len(notifier.sent) == 1
    assert "IN STOCK: Kohinoor" in notifier.sent[0][1]
    assert load_state(state_path)["watches"]["pid:1098"]["last_confirmed_status"] == "in_stock"


def test_cloud_loop_mode_stops_immediately_on_rate_limit(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    w1_url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    wl = _write_watchlist(tmp_path, [{"url": w1_url, "name": "Kohinoor", "enabled": True}], listing_first=False, min_delay_sec=0.0)
    state_path = tmp_path / "state.json"

    class LimitedScraper:
        def __init__(self):
            self.calls = 0

        async def fetch_watch(self, url, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
            self.calls += 1
            return ParsedWatch(url=url, status="unknown", http_status=429, rate_limited=True, retry_after_sec=600, error="HTTP 429")

        async def close(self):
            return None

    scraper = LimitedScraper()
    rc = asyncio.run(
        run_cloud(
            "scan",
            watchlist_path=wl,
            state_path=state_path,
            loop_interval_sec=0.01,
            max_passes=5,
            scraper=scraper,
            notifier=FakeNotifier(),
        )
    )
    assert rc == 0
    assert scraper.calls == 1  # exited loop immediately instead of retrying 5 passes
    assert load_state(state_path)["cooldown_until"] is not None

