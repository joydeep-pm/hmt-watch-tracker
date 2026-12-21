"""End-to-end API tests including simulated restock alert transitions."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from tracker.app import create_app
from tracker.scraper import ParsedWatch


def test_api_crud_and_restock_transition(tmp_path: Path):
    app = create_app(db_path=tmp_path / "api_test.db", start_engine=False)
    client = TestClient(app)

    # Health & seeded starter watches
    assert client.get("/api/health").json()["ok"] is True
    initial = client.get("/api/watches").json()["watches"]
    assert len(initial) == 5

    # Add custom watch
    resp = client.post(
        "/api/watches",
        json={
            "url": "https://www.hmtwatches.in/product-500-hmt-janata-white",
            "name": "HMT Janata White",
            "priority": "high",
            "target_price": 4500,
        },
    )
    assert resp.status_code == 201
    wid = resp.json()["watch"]["id"]

    # Duplicate rejected
    dup = client.post(
        "/api/watches",
        json={"url": "https://www.hmtwatches.in/product-500-hmt-janata-white"},
    )
    assert dup.status_code == 409

    # Simulate out_of_stock -> in_stock transition directly via engine
    engine = app.state.engine
    db = app.state.db
    watch = db.get_watch(wid)
    assert watch is not None

    asyncio.run(
        engine._apply_check_result(
            watch=watch,
            parsed=ParsedWatch(
                url=watch["url"],
                product_id="500",
                name="HMT Janata White",
                status="out_of_stock",
                price=4999.0,
                reason="Explicit Out Of Stock indicator found",
                http_status=200,
                latency_ms=150,
            ),
            route_label="Direct (Local IP)",
            exit_ip="127.0.0.1",
            settings=db.get_settings(),
        )
    )
    watch = db.get_watch(wid)
    assert watch["status"] == "out_of_stock"
    assert watch["restock_count"] == 0

    # Transient unknown reading must preserve last confirmed out_of_stock status
    asyncio.run(
        engine._apply_check_result(
            watch=watch,
            parsed=ParsedWatch(url=watch["url"], status="unknown", error="HTTP 429"),
            route_label="Direct (Local IP)",
            exit_ip="127.0.0.1",
            settings=db.get_settings(),
        )
    )
    watch = db.get_watch(wid)
    assert watch["status"] == "out_of_stock"
    assert watch["consecutive_errors"] == 1

    # Now watch comes back in stock with price drop!
    asyncio.run(
        engine._apply_check_result(
            watch=watch,
            parsed=ParsedWatch(
                url=watch["url"],
                product_id="500",
                name="HMT Janata White",
                status="in_stock",
                price=4499.0,
                reason="Active purchase button detected (add to cart)",
                http_status=200,
                latency_ms=110,
            ),
            route_label="Direct (Local IP)",
            exit_ip="127.0.0.1",
            settings=db.get_settings(),
        )
    )
    watch = db.get_watch(wid)
    assert watch["status"] == "in_stock"
    assert watch["restock_count"] == 1
    assert watch["consecutive_errors"] == 0

    events = client.get("/api/events?event_type=restock").json()["events"]
    assert any("HMT Janata White" in e["title"] for e in events)

    price_events = client.get("/api/events?event_type=price_drop").json()["events"]
    assert any("HMT Janata White" in e["title"] for e in price_events)

    # Proxy bulk import & masking
    bulk = client.post(
        "/api/proxies/bulk",
        json={"raw_text": "198.51.100.5:8080:bob:supersecret\nsocks5://127.0.0.1:9050"},
    )
    assert bulk.status_code == 200
    assert bulk.json()["added"] == 2
    proxies = client.get("/api/proxies").json()["proxies"]
    assert all("supersecret" not in p["masked_url"] for p in proxies)

    # Notification channel secret masking
    ch = client.post(
        "/api/channels",
        json={
            "name": "My Telegram",
            "type": "telegram",
            "config": {"bot_token": "123456789:ABCDEFGHJKLMNPQRSTUV", "chat_id": "42"},
        },
    )
    assert ch.status_code == 201
    assert "ABCDEFGHJKLMNPQRSTUV" not in ch.json()["channel"]["config"]["bot_token"]

    # Simulate alert button API
    sim = client.post("/api/alerts/simulate?send_channels=false")
    assert sim.status_code == 200
    assert sim.json()["ok"] is True

    # Delete watch
    assert client.delete(f"/api/watches/{wid}").status_code == 200
    db.close()
