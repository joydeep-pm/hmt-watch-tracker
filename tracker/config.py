"""Configuration constants, paths, and curated HMT watch presets."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HMT_TRACKER_DATA_DIR", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "tracker.db"
STATIC_DIR = BASE_DIR / "static"

APP_NAME = "HMT Watch Tracker"
APP_VERSION = "1.0.0"
DEFAULT_HOST = os.environ.get("HMT_TRACKER_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("HMT_TRACKER_PORT", "8765"))

HMT_BASE_URL = "https://www.hmtwatches.in"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
]

DEFAULT_SETTINGS: dict[str, str] = {
    "poll_enabled": "true",
    "poll_interval_sec": "180",
    "jitter_pct": "20",
    "request_timeout_sec": "20",
    "max_retries": "2",
    "min_delay_ms": "750",
    "rotate_user_agent": "true",
    "proxy_mode": "direct",  # direct | round_robin | random | failover
    "notify_on_restock": "true",
    "notify_on_coming_soon": "false",
    "notify_on_price_drop": "true",
    "notify_on_error_streak": "true",
    "error_streak_threshold": "5",
    "sound_alert": "true",
    "desktop_notify": "true",
    "quiet_hours_enabled": "false",
    "quiet_hours_start": "23:00",
    "quiet_hours_end": "08:00",
    "active_hours_enabled": "false",
    "active_hours_start": "09:00",
    "active_hours_end": "22:00",
    "cooldown_minutes": "30",
    "listing_first_mode": "false",
    "catalog_auto_scan": "false",
    "catalog_scan_url": f"{HMT_BASE_URL}/hmt_premium_watches",
}

# Verified canonical product pages from hmtwatches.in for one-click tracking
POPULAR_WATCH_PRESETS: list[dict[str, str]] = [
    {
        "product_id": "1098",
        "name": "HMT Kohinoor Quartz B1 Maroon",
        "url": f"{HMT_BASE_URL}/product-1098-hmt-kohinoor-quartz-b1-maroon",
        "collection": "Kohinoor",
        "movement": "Quartz",
        "dial_color": "Maroon",
        "price": "2899",
        "priority": "high",
    },
    {
        "product_id": "986",
        "name": "HMT Kohinoor Automatic Maroon",
        "url": f"{HMT_BASE_URL}/product-986-hmt-kohinoor-automatic-maroon",
        "collection": "Kohinoor",
        "movement": "Automatic",
        "dial_color": "Maroon",
        "price": "11199",
        "priority": "high",
    },
    {
        "product_id": "1223",
        "name": "HMT Men's Tareeq Automatic SS White",
        "url": f"{HMT_BASE_URL}/product-1223-hmt-mens-tareeq-automatic-ss-white",
        "collection": "Tareeq",
        "movement": "Automatic",
        "dial_color": "White",
        "price": "11599",
        "priority": "high",
    },
    {
        "product_id": "686",
        "name": "HMT Tareeq Quartz Turquoise Blue",
        "url": f"{HMT_BASE_URL}/product-686-hmt-tareeq-quartz-turquoise-blue",
        "collection": "Tareeq",
        "movement": "Quartz",
        "dial_color": "Turquoise Blue",
        "price": "2499",
        "priority": "high",
    },
    {
        "product_id": "687",
        "name": "HMT Tareeq Quartz Sunray Blue",
        "url": f"{HMT_BASE_URL}/product-687-hmt-tareeq-quartz-sunray-blue",
        "collection": "Tareeq",
        "movement": "Quartz",
        "dial_color": "Sunray Blue",
        "price": "2499",
        "priority": "high",
    },
]

CATALOG_SOURCES: list[dict[str, str]] = [
    {"id": "premium", "label": "Premium Watches", "url": f"{HMT_BASE_URL}/hmt_premium_watches"},
    {"id": "mens", "label": "Men's Collection", "url": f"{HMT_BASE_URL}/mens"},
    {"id": "womens", "label": "Women's Collection", "url": f"{HMT_BASE_URL}/womens"},
    {"id": "all", "label": "All Watches", "url": f"{HMT_BASE_URL}/watches"},
    {"id": "newly_listed", "label": "Newly Listed", "url": f"{HMT_BASE_URL}/shop_type?type=shop_type&id=9"},
]
