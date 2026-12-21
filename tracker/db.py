"""Thread-safe SQLite database layer for HMT Watch Tracker."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, POPULAR_WATCH_PRESETS


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """SQLite persistence wrapper with WAL mode and thread synchronization."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS proxies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'untested',
                    last_ip TEXT,
                    last_latency_ms INTEGER,
                    success_count INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    last_tested_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id TEXT,
                    url TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    model_no TEXT,
                    collection TEXT,
                    movement TEXT,
                    dial_color TEXT,
                    case_width TEXT,
                    image_url TEXT,
                    priority TEXT NOT NULL DEFAULT 'normal',
                    status TEXT NOT NULL DEFAULT 'unknown',
                    last_confirmed_status TEXT,
                    price REAL,
                    previous_price REAL,
                    target_price REAL,
                    check_interval_sec INTEGER,
                    proxy_id INTEGER REFERENCES proxies(id) ON DELETE SET NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    notes TEXT,
                    consecutive_errors INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    last_checked_at TEXT,
                    last_restocked_at TEXT,
                    last_status_change_at TEXT,
                    last_latency_ms INTEGER,
                    last_exit_ip TEXT,
                    restock_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS check_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    price REAL,
                    latency_ms INTEGER,
                    proxy_label TEXT,
                    exit_ip TEXT,
                    error TEXT,
                    http_status INTEGER,
                    checked_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_check_history_watch_time
                    ON check_history(watch_id, checked_at DESC);

                CREATE TABLE IF NOT EXISTS channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_sent_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id INTEGER REFERENCES watches(id) ON DELETE SET NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    meta_json TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_created_at
                    ON events(created_at DESC);
                """
            )
            now = utc_now_iso()
            for key, value in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, now),
                )
            self._conn.commit()

    def seed_defaults_if_empty(self) -> int:
        """Seed verified popular HMT watches on very first launch."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM watches").fetchone()
            if row["c"] > 0:
                return 0
            now = utc_now_iso()
            for item in POPULAR_WATCH_PRESETS:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO watches (
                        product_id, url, name, collection, movement, dial_color,
                        priority, status, price, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'unknown', ?, 1, ?, ?)
                    """,
                    (
                        item["product_id"],
                        item["url"],
                        item["name"],
                        item["collection"],
                        item["movement"],
                        item["dial_color"],
                        item["priority"],
                        float(item["price"]),
                        now,
                        now,
                    ),
                )
            self._conn.execute(
                """
                INSERT INTO events (event_type, severity, title, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "system",
                    "info",
                    "Starter watchlist ready",
                    f"Pre-loaded {len(POPULAR_WATCH_PRESETS)} popular HMT watches (Kohinoor & Tareeq). Run Check All or enable background polling to fetch live stock status.",
                    now,
                ),
            )
            self._conn.commit()
            return len(POPULAR_WATCH_PRESETS)

    # ---- Settings ----

    def get_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for r in rows:
                out[r["key"]] = r["value"]
            return out

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if row is not None:
                return row["value"]
            return DEFAULT_SETTINGS.get(key, default)

    def update_settings(self, updates: dict[str, str]) -> dict[str, str]:
        now = utc_now_iso()
        with self._lock:
            for key, value in updates.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                self._conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (key, str(value), now),
                )
            self._conn.commit()
        return self.get_settings()

    # ---- Watches ----

    def list_watches(self, include_history: bool = True, history_limit: int = 16) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT w.*, p.label AS proxy_label
                FROM watches w
                LEFT JOIN proxies p ON w.proxy_id = p.id
                ORDER BY
                    CASE w.status
                        WHEN 'in_stock' THEN 0
                        WHEN 'coming_soon' THEN 1
                        WHEN 'out_of_stock' THEN 2
                        ELSE 3
                    END,
                    CASE w.priority
                        WHEN 'high' THEN 0
                        WHEN 'normal' THEN 1
                        ELSE 2
                    END,
                    w.id ASC
                """
            ).fetchall()
            items = [dict(r) for r in rows]
            if include_history:
                for item in items:
                    item["enabled"] = bool(item["enabled"])
                    hist = self._conn.execute(
                        """
                        SELECT status, price, latency_ms, exit_ip, error, http_status, checked_at
                        FROM check_history
                        WHERE watch_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                        """,
                        (item["id"], history_limit),
                    ).fetchall()
                    item["recent_history"] = list(reversed([dict(h) for h in hist]))
            else:
                for item in items:
                    item["enabled"] = bool(item["enabled"])
            return items

    def get_watch(self, watch_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT w.*, p.label AS proxy_label
                FROM watches w
                LEFT JOIN proxies p ON w.proxy_id = p.id
                WHERE w.id = ?
                """,
                (watch_id,),
            ).fetchone()
            if not row:
                return None
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            return item

    def get_watch_by_url_or_product_id(self, url: str, product_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        with self._lock:
            if product_id:
                row = self._conn.execute(
                    "SELECT * FROM watches WHERE product_id = ?", (product_id,)
                ).fetchone()
                if row:
                    return dict(row)
            row = self._conn.execute("SELECT * FROM watches WHERE url = ?", (url,)).fetchone()
            return dict(row) if row else None

    def create_watch(
        self,
        url: str,
        name: str,
        product_id: Optional[str] = None,
        priority: str = "normal",
        target_price: Optional[float] = None,
        check_interval_sec: Optional[int] = None,
        proxy_id: Optional[int] = None,
        notes: Optional[str] = None,
        enabled: bool = True,
        collection: Optional[str] = None,
        movement: Optional[str] = None,
        dial_color: Optional[str] = None,
        price: Optional[float] = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO watches (
                    product_id, url, name, collection, movement, dial_color,
                    priority, status, price, target_price, check_interval_sec,
                    proxy_id, enabled, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'unknown', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product_id,
                    url,
                    name,
                    collection,
                    movement,
                    dial_color,
                    priority,
                    price,
                    target_price,
                    check_interval_sec,
                    proxy_id,
                    1 if enabled else 0,
                    notes,
                    now,
                    now,
                ),
            )
            watch_id = cur.lastrowid
            self._conn.commit()
        return self.get_watch(watch_id)  # type: ignore[return-value]

    def update_watch(self, watch_id: int, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
        allowed = {
            "product_id",
            "url",
            "name",
            "model_no",
            "collection",
            "movement",
            "dial_color",
            "case_width",
            "image_url",
            "priority",
            "status",
            "last_confirmed_status",
            "price",
            "previous_price",
            "target_price",
            "check_interval_sec",
            "proxy_id",
            "enabled",
            "notes",
            "consecutive_errors",
            "last_error",
            "last_checked_at",
            "last_restocked_at",
            "last_status_change_at",
            "last_latency_ms",
            "last_exit_ip",
            "restock_count",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if "enabled" in filtered and filtered["enabled"] is not None:
            filtered["enabled"] = 1 if filtered["enabled"] else 0
        if not filtered:
            return self.get_watch(watch_id)
        filtered["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in filtered)
        vals = list(filtered.values()) + [watch_id]
        with self._lock:
            self._conn.execute(f"UPDATE watches SET {cols} WHERE id = ?", vals)
            self._conn.commit()
        return self.get_watch(watch_id)

    def delete_watch(self, watch_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM watches WHERE id = ?", (watch_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Check history ----

    def record_check(
        self,
        watch_id: int,
        status: str,
        price: Optional[float],
        latency_ms: Optional[int],
        proxy_label: Optional[str],
        exit_ip: Optional[str],
        error: Optional[str],
        http_status: Optional[int],
        checked_at: Optional[str] = None,
    ) -> None:
        ts = checked_at or utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO check_history (
                    watch_id, status, price, latency_ms, proxy_label, exit_ip, error, http_status, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (watch_id, status, price, latency_ms, proxy_label, exit_ip, error, http_status, ts),
            )
            # Keep history bounded per watch (last 250 entries)
            self._conn.execute(
                """
                DELETE FROM check_history
                WHERE watch_id = ? AND id NOT IN (
                    SELECT id FROM check_history WHERE watch_id = ? ORDER BY id DESC LIMIT 250
                )
                """,
                (watch_id, watch_id),
            )
            self._conn.commit()

    def get_watch_history(self, watch_id: int, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, watch_id, status, price, latency_ms, proxy_label, exit_ip, error, http_status, checked_at
                FROM check_history
                WHERE watch_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (watch_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ---- Proxies ----

    def list_proxies(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM proxies ORDER BY id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(d["enabled"])
                out.append(d)
            return out

    def get_proxy(self, proxy_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM proxies WHERE id = ?", (proxy_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["enabled"] = bool(d["enabled"])
            return d

    def create_proxy(self, url: str, label: str, enabled: bool = True) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO proxies (label, url, enabled, status, created_at)
                VALUES (?, ?, ?, 'untested', ?)
                """,
                (label, url, 1 if enabled else 0, now),
            )
            proxy_id = cur.lastrowid
            self._conn.commit()
        return self.get_proxy(proxy_id)  # type: ignore[return-value]

    def update_proxy(self, proxy_id: int, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
        allowed = {
            "label",
            "url",
            "enabled",
            "status",
            "last_ip",
            "last_latency_ms",
            "success_count",
            "fail_count",
            "last_error",
            "last_tested_at",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if "enabled" in filtered and filtered["enabled"] is not None:
            filtered["enabled"] = 1 if filtered["enabled"] else 0
        if not filtered:
            return self.get_proxy(proxy_id)
        cols = ", ".join(f"{k} = ?" for k in filtered)
        vals = list(filtered.values()) + [proxy_id]
        with self._lock:
            self._conn.execute(f"UPDATE proxies SET {cols} WHERE id = ?", vals)
            self._conn.commit()
        return self.get_proxy(proxy_id)

    def record_proxy_result(
        self,
        proxy_id: int,
        ok: bool,
        latency_ms: Optional[int] = None,
        exit_ip: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            if ok:
                self._conn.execute(
                    """
                    UPDATE proxies
                    SET status = 'healthy',
                        success_count = success_count + 1,
                        last_latency_ms = COALESCE(?, last_latency_ms),
                        last_ip = COALESCE(?, last_ip),
                        last_error = NULL,
                        last_tested_at = ?
                    WHERE id = ?
                    """,
                    (latency_ms, exit_ip, now, proxy_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE proxies
                    SET status = 'error',
                        fail_count = fail_count + 1,
                        last_error = ?,
                        last_tested_at = ?
                    WHERE id = ?
                    """,
                    (error or "Request failed", now, proxy_id),
                )
            self._conn.commit()

    def delete_proxy(self, proxy_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM proxies WHERE id = ?", (proxy_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Channels ----

    def list_channels(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM channels ORDER BY id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(d["enabled"])
                d["config"] = json.loads(d.pop("config_json") or "{}")
                out.append(d)
            return out

    def get_channel(self, channel_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["enabled"] = bool(d["enabled"])
            d["config"] = json.loads(d.pop("config_json") or "{}")
            return d

    def create_channel(
        self, name: str, channel_type: str, config: dict[str, str], enabled: bool = True
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO channels (name, type, config_json, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, channel_type, json.dumps(config), 1 if enabled else 0, now, now),
            )
            channel_id = cur.lastrowid
            self._conn.commit()
        return self.get_channel(channel_id)  # type: ignore[return-value]

    def update_channel(
        self,
        channel_id: int,
        name: Optional[str] = None,
        config: Optional[dict[str, str]] = None,
        enabled: Optional[bool] = None,
        last_sent_at: Optional[str] = None,
        last_error: Optional[str] = None,
        clear_error: bool = False,
    ) -> Optional[dict[str, Any]]:
        fields: dict[str, Any] = {"updated_at": utc_now_iso()}
        if name is not None:
            fields["name"] = name
        if config is not None:
            fields["config_json"] = json.dumps(config)
        if enabled is not None:
            fields["enabled"] = 1 if enabled else 0
        if last_sent_at is not None:
            fields["last_sent_at"] = last_sent_at
        if clear_error:
            fields["last_error"] = None
        elif last_error is not None:
            fields["last_error"] = last_error

        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [channel_id]
        with self._lock:
            self._conn.execute(f"UPDATE channels SET {cols} WHERE id = ?", vals)
            self._conn.commit()
        return self.get_channel(channel_id)

    def delete_channel(self, channel_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Events ----

    def add_event(
        self,
        event_type: str,
        title: str,
        message: str,
        severity: str = "info",
        watch_id: Optional[int] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO events (watch_id, event_type, severity, title, message, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watch_id,
                    event_type,
                    severity,
                    title,
                    message,
                    json.dumps(meta) if meta else None,
                    now,
                ),
            )
            event_id = cur.lastrowid
            # Bound events log to last 500 items
            self._conn.execute(
                """
                DELETE FROM events
                WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 500)
                """
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            out = dict(row)
            out["meta"] = json.loads(out.pop("meta_json") or "null")
            return out

    def list_events(self, limit: int = 100, event_type: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            if event_type and event_type != "all":
                rows = self._conn.execute(
                    """
                    SELECT e.*, w.name AS watch_name, w.url AS watch_url
                    FROM events e
                    LEFT JOIN watches w ON e.watch_id = w.id
                    WHERE e.event_type = ?
                    ORDER BY e.id DESC
                    LIMIT ?
                    """,
                    (event_type, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT e.*, w.name AS watch_name, w.url AS watch_url
                    FROM events e
                    LEFT JOIN watches w ON e.watch_id = w.id
                    ORDER BY e.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["meta"] = json.loads(d.pop("meta_json") or "null")
                out.append(d)
            return out

    def clear_events(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM events")
            self._conn.commit()
            return cur.rowcount

    def get_summary(self) -> dict[str, Any]:
        with self._lock:
            counts = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS active,
                    SUM(CASE WHEN status = 'in_stock' THEN 1 ELSE 0 END) AS in_stock,
                    SUM(CASE WHEN status = 'out_of_stock' THEN 1 ELSE 0 END) AS out_of_stock,
                    SUM(CASE WHEN status = 'coming_soon' THEN 1 ELSE 0 END) AS coming_soon,
                    SUM(CASE WHEN status = 'unknown' THEN 1 ELSE 0 END) AS unknown,
                    SUM(CASE WHEN consecutive_errors > 0 THEN 1 ELSE 0 END) AS errors,
                    SUM(restock_count) AS total_restocks
                FROM watches
                """
            ).fetchone()
            proxies = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled,
                    SUM(CASE WHEN enabled = 1 AND status = 'healthy' THEN 1 ELSE 0 END) AS healthy
                FROM proxies
                """
            ).fetchone()
            channels = self._conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled FROM channels"
            ).fetchone()
            return {
                "watches": {k: int(counts[k] or 0) for k in counts.keys()},
                "proxies": {k: int(proxies[k] or 0) for k in proxies.keys()},
                "channels": {k: int(channels[k] or 0) for k in channels.keys()},
            }
