"""Tests for proxy normalization, masking, and rotation strategies."""

from pathlib import Path

from tracker.db import Database
from tracker.proxy_pool import ProxyPool, mask_proxy_url, normalize_proxy_url


def test_normalize_proxy_formats():
    assert normalize_proxy_url("1.2.3.4:8080") == "http://1.2.3.4:8080"
    assert normalize_proxy_url("1.2.3.4:8080:alice:p@ss") == "http://alice:p%40ss@1.2.3.4:8080"
    assert normalize_proxy_url("SOCKS5://127.0.0.1:9050") == "socks5://127.0.0.1:9050"
    assert mask_proxy_url("http://alice:secret@1.2.3.4:8080") == "http://alice:***@1.2.3.4:8080"


def test_proxy_rotation_modes(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    pool = ProxyPool(db)

    p1 = db.create_proxy("http://10.0.0.1:8080", "P1", enabled=True)
    p2 = db.create_proxy("http://10.0.0.2:8080", "P2", enabled=True)
    db.record_proxy_result(p1["id"], ok=False, error="timeout")
    db.record_proxy_result(p2["id"], ok=True, latency_ms=120, exit_ip="203.0.113.2")

    # Direct mode
    db.update_settings({"proxy_mode": "direct"})
    assert pool.select_route().proxy_url is None

    # Round-robin
    db.update_settings({"proxy_mode": "round_robin"})
    r1 = pool.select_route()
    r2 = pool.select_route()
    assert {r1.label, r2.label} == {"P1", "P2"}

    # Failover picks healthy lowest-latency proxy (P2)
    db.update_settings({"proxy_mode": "failover"})
    assert pool.select_route().label == "P2"

    # Per-watch override takes precedence even in direct mode
    db.update_settings({"proxy_mode": "direct"})
    assert pool.select_route(proxy_id_override=p1["id"]).label == "P1"
    db.close()
