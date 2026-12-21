"""Tests for anti-rate-limit protections: Retry-After, challenge detection, sticky UA, active hours, circuit breaker, and listing-first mode."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from tracker.app import create_app
from tracker.engine import IST, is_in_active_hours
from tracker.scraper import (
    CatalogItem,
    CatalogScanResult,
    HMTScraper,
    ParsedWatch,
    is_challenge_response,
    parse_retry_after,
    sticky_user_agent,
)


def test_parse_retry_after_and_challenge_detection():
    assert parse_retry_after("120") == 120
    assert parse_retry_after("5") == 30  # clamped minimum
    assert parse_retry_after("999999") == 14400  # clamped maximum
    assert parse_retry_after(None) is None
    assert parse_retry_after("not-a-date") is None

    assert is_challenge_response(403, "<html><div class='cf-turnstile'>Verify you are human</div></html>") is True
    assert is_challenge_response(200, "<html>cf-turnstile</html>") is False
    assert is_challenge_response(403, "<html>Access denied</html>") is False


def test_sticky_user_agent_and_keepalive_reuse():
    ua1_a = sticky_user_agent("http://proxy1:8080", rotate_per_route=True)
    ua1_b = sticky_user_agent("http://proxy1:8080", rotate_per_route=True)
    assert ua1_a == ua1_b  # consistent per route

    ua_fixed = sticky_user_agent("http://proxy99:8080", rotate_per_route=False)
    assert "Chrome" in ua_fixed

    scraper = HMTScraper()
    c1 = scraper._get_client(None, rotate_ua=True)
    c2 = scraper._get_client(None, rotate_ua=True)
    assert c1 is c2  # reuses persistent keep-alive client
    asyncio.run(scraper.close())


def test_active_hours_ist():
    settings = {"active_hours_enabled": "true", "active_hours_start": "09:00", "active_hours_end": "22:00"}
    # 10:30 IST -> active
    assert is_in_active_hours(settings, datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)) is True
    # 03:00 IST -> inactive
    assert is_in_active_hours(settings, datetime(2026, 12, 20, 21, 30, tzinfo=timezone.utc)) is False
    # Disabled -> always active
    assert is_in_active_hours({"active_hours_enabled": "false"}, datetime(2026, 12, 20, 21, 30, tzinfo=timezone.utc)) is True
    # Overnight window 22:00 -> 06:00 IST
    night = {"active_hours_enabled": "true", "active_hours_start": "22:00", "active_hours_end": "06:00"}
    assert is_in_active_hours(night, datetime(2026, 12, 21, 23, 0, tzinfo=IST)) is True
    assert is_in_active_hours(night, datetime(2026, 12, 21, 14, 0, tzinfo=IST)) is False


def test_circuit_breaker_cooldown_and_reset(tmp_path: Path):
    app = create_app(db_path=tmp_path / "cb.db", start_engine=False)
    client = TestClient(app)
    engine = app.state.engine
    db = app.state.db
    watch = db.list_watches(include_history=False)[0]

    async def fake_rate_limited(url, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
        return ParsedWatch(
            url=url,
            status="unknown",
            http_status=429,
            latency_ms=80,
            error="Rate-limited (HTTP 429)",
            rate_limited=True,
            retry_after_sec=600,
        )

    engine.scraper.fetch_watch = fake_rate_limited
    res = asyncio.run(engine.check_watch(watch["id"]))
    assert res["ok"] is False
    assert res["rate_limited"] is True
    assert engine.is_in_cooldown() is True
    assert client.get("/api/overview").json()["engine"]["in_cooldown"] is True

    # Manual clear cooldown endpoint
    cleared = client.post("/api/engine/clear-cooldown")
    assert cleared.status_code == 200
    assert cleared.json()["engine"]["in_cooldown"] is False
    db.close()


def test_listing_first_mode_saves_requests(tmp_path: Path):
    app = create_app(db_path=tmp_path / "lf.db", start_engine=False)
    engine = app.state.engine
    db = app.state.db

    watches = db.list_watches(include_history=False)[:2]
    w_oos, w_restock = watches[0], watches[1]
    db.update_watch(w_oos["id"], {"status": "out_of_stock", "last_confirmed_status": "out_of_stock", "price": 2899.0})
    db.update_watch(w_restock["id"], {"status": "out_of_stock", "last_confirmed_status": "out_of_stock", "price": 11199.0})
    w_oos = db.get_watch(w_oos["id"])
    w_restock = db.get_watch(w_restock["id"])

    async def fake_scan(url, limit=120, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
        return CatalogScanResult(
            source_url=url,
            http_status=200,
            latency_ms=95,
            items=[
                CatalogItem(product_id=w_oos["product_id"], name=w_oos["name"], url=w_oos["url"], price=2899.0, status="out_of_stock"),
                CatalogItem(product_id=w_restock["product_id"], name=w_restock["name"], url=w_restock["url"], price=11199.0, status="in_stock"),
            ],
        )

    confirmed_urls: list[str] = []

    async def fake_fetch(url, proxy_url=None, timeout_sec=20.0, rotate_ua=True):
        confirmed_urls.append(url)
        return ParsedWatch(
            url=url,
            product_id=w_restock["product_id"],
            name=w_restock["name"],
            status="in_stock",
            price=11199.0,
            reason="Active purchase button detected (add to cart)",
            http_status=200,
            latency_ms=110,
        )

    engine.scraper.scan_catalog = fake_scan
    engine.scraper.fetch_watch = fake_fetch

    result = asyncio.run(engine._run_listing_first_cycle([w_oos, w_restock], db.get_settings(), 50))
    assert result["ok"] is True
    assert result["saved"] == 1  # w_oos skipped detail page!
    assert result["confirmed"] == 1  # only w_restock fetched detail page!
    assert confirmed_urls == [w_restock["url"]]
    assert db.get_watch(w_restock["id"])["status"] == "in_stock"
    db.close()
