"""FastAPI backend server and REST API for the self-hosted HMT Watch Tracker."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import (
    APP_NAME,
    APP_VERSION,
    CATALOG_SOURCES,
    DB_PATH,
    POPULAR_WATCH_PRESETS,
    STATIC_DIR,
)
from .db import Database, utc_now_iso
from .engine import TrackerEngine
from .models import (
    CatalogScanRequest,
    ChannelCreate,
    ChannelUpdate,
    ProxyBulkCreate,
    ProxyCreate,
    ProxyUpdate,
    SettingsUpdate,
    TelegramChatIdRequest,
    WatchCreate,
    WatchImportPayload,
    WatchUpdate,
)
from .notifier import Notifier, mask_channel_dict
from .proxy_pool import (
    ProxyPool,
    derive_proxy_label,
    mask_proxy_dict,
    normalize_proxy_url,
)
from .scraper import HMTScraper, extract_product_id_from_url, validate_hmt_url


def _derive_name_from_url(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1].split("?")[0]
    if slug.startswith("product-"):
        parts = slug.split("-")
        if len(parts) >= 3 and parts[1].isdigit():
            return " ".join(p.upper() if p.lower() in ("hmt", "ss", "ls", "b1", "hq", "add") else p.capitalize() for p in parts[2:])
    return slug.replace("-", " ").replace("_", " ").title() or "HMT Watch"


def create_app(db_path: Path = DB_PATH, start_engine: bool = True) -> FastAPI:
    db = Database(db_path=db_path)
    db.seed_defaults_if_empty()
    proxy_pool = ProxyPool(db)
    scraper = HMTScraper()
    notifier = Notifier(db)
    engine = TrackerEngine(db, proxy_pool, scraper, notifier)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_engine:
            engine.start()
        try:
            yield
        finally:
            await engine.stop()
            db.close()

    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
    app.state.db = db
    app.state.proxy_pool = proxy_pool
    app.state.scraper = scraper
    app.state.notifier = notifier
    app.state.engine = engine

    # ---- Health & Dashboard summary ----

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "app": APP_NAME, "version": APP_VERSION, "time": utc_now_iso()}

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        return {
            "app": APP_NAME,
            "version": APP_VERSION,
            "summary": db.get_summary(),
            "engine": engine.get_status(),
            "settings": db.get_settings(),
        }

    # ---- Watches ----

    @app.get("/api/watches")
    async def list_watches() -> dict[str, Any]:
        return {"watches": db.list_watches(include_history=True, history_limit=16)}

    @app.post("/api/watches", status_code=201)
    async def create_watch(payload: WatchCreate) -> dict[str, Any]:
        try:
            url = validate_hmt_url(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        product_id = extract_product_id_from_url(url)
        existing = db.get_watch_by_url_or_product_id(url, product_id)
        if existing:
            raise HTTPException(status_code=409, detail=f"Watch already tracked as '{existing['name']}'.")

        name = (payload.name or "").strip() or _derive_name_from_url(url)
        watch = db.create_watch(
            url=url,
            name=name,
            product_id=product_id,
            priority=payload.priority,
            target_price=payload.target_price,
            check_interval_sec=payload.check_interval_sec,
            proxy_id=payload.proxy_id,
            notes=payload.notes,
            enabled=payload.enabled,
        )
        db.add_event("watch_added", f"Added: {watch['name']}", f"Tracking {url}", severity="info", watch_id=watch["id"])
        check_result = None
        if payload.check_immediately:
            check_result = await engine.check_watch(watch["id"])
            watch = db.get_watch(watch["id"]) or watch
        engine.wake()
        return {"watch": watch, "check_result": check_result}

    @app.patch("/api/watches/{watch_id}")
    async def update_watch(watch_id: int, payload: WatchUpdate) -> dict[str, Any]:
        existing = db.get_watch(watch_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Watch not found")

        fields: dict[str, Any] = {}
        if payload.name is not None:
            fields["name"] = payload.name.strip()
        if payload.url is not None:
            try:
                fields["url"] = validate_hmt_url(payload.url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            pid = extract_product_id_from_url(fields["url"])
            if pid:
                fields["product_id"] = pid
        if payload.priority is not None:
            fields["priority"] = payload.priority
        if payload.clear_target_price:
            fields["target_price"] = None
        elif payload.target_price is not None:
            fields["target_price"] = payload.target_price
        if payload.clear_interval:
            fields["check_interval_sec"] = None
        elif payload.check_interval_sec is not None:
            fields["check_interval_sec"] = payload.check_interval_sec
        if payload.clear_proxy_id:
            fields["proxy_id"] = None
        elif payload.proxy_id is not None:
            fields["proxy_id"] = payload.proxy_id
        if payload.notes is not None:
            fields["notes"] = payload.notes
        if payload.enabled is not None:
            fields["enabled"] = payload.enabled

        updated = db.update_watch(watch_id, fields)
        engine.wake()
        return {"watch": updated}

    @app.delete("/api/watches/{watch_id}")
    async def delete_watch(watch_id: int) -> dict[str, Any]:
        existing = db.get_watch(watch_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Watch not found")
        db.delete_watch(watch_id)
        db.add_event("watch_removed", f"Removed: {existing['name']}", f"Stopped tracking {existing['url']}", severity="info")
        return {"ok": True}

    @app.post("/api/watches/{watch_id}/check")
    async def check_single_watch(watch_id: int) -> dict[str, Any]:
        existing = db.get_watch(watch_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Watch not found")
        return await engine.check_watch(watch_id)

    @app.get("/api/watches/{watch_id}/history")
    async def watch_history(watch_id: int, limit: int = Query(default=60, ge=1, le=250)) -> dict[str, Any]:
        existing = db.get_watch(watch_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Watch not found")
        return {"watch": existing, "history": db.get_watch_history(watch_id, limit=limit)}

    @app.post("/api/watches/check-all")
    async def check_all_watches() -> dict[str, Any]:
        results = await engine.check_all_now()
        ok_count = sum(1 for r in results if r.get("ok"))
        fail_count = len(results) - ok_count
        return {"total": len(results), "ok": ok_count, "failed": fail_count, "results": results}

    @app.get("/api/watches/export")
    async def export_watches() -> JSONResponse:
        watches = db.list_watches(include_history=False)
        exported = [
            {
                "url": w["url"],
                "name": w["name"],
                "priority": w["priority"],
                "target_price": w["target_price"],
                "check_interval_sec": w["check_interval_sec"],
                "notes": w["notes"],
                "enabled": w["enabled"],
            }
            for w in watches
        ]
        return JSONResponse(
            content={"app": APP_NAME, "exported_at": utc_now_iso(), "watches": exported},
            headers={"Content-Disposition": 'attachment; filename="hmt-watchlist.json"'},
        )

    @app.post("/api/watches/import")
    async def import_watches(payload: WatchImportPayload) -> dict[str, Any]:
        added = 0
        skipped = 0
        errors: list[str] = []
        for item in payload.watches:
            try:
                url = validate_hmt_url(item.url)
                pid = extract_product_id_from_url(url)
                if db.get_watch_by_url_or_product_id(url, pid):
                    skipped += 1
                    continue
                db.create_watch(
                    url=url,
                    name=(item.name or "").strip() or _derive_name_from_url(url),
                    product_id=pid,
                    priority=item.priority,
                    target_price=item.target_price,
                    check_interval_sec=item.check_interval_sec,
                    notes=item.notes,
                    enabled=item.enabled,
                )
                added += 1
            except Exception as exc:
                errors.append(f"{item.url}: {exc}")
        if added:
            db.add_event("import", f"Imported {added} watch(es)", f"Skipped {skipped} duplicates.", severity="info")
        return {"added": added, "skipped": skipped, "errors": errors}

    # ---- Catalog & Presets ----

    @app.get("/api/catalog/presets")
    async def get_presets() -> dict[str, Any]:
        tracked = db.list_watches(include_history=False)
        tracked_pids = {w["product_id"] for w in tracked if w.get("product_id")}
        tracked_urls = {w["url"] for w in tracked}
        presets = []
        for p in POPULAR_WATCH_PRESETS:
            item = dict(p)
            item["already_tracked"] = p["product_id"] in tracked_pids or p["url"] in tracked_urls
            presets.append(item)
        return {"presets": presets, "sources": CATALOG_SOURCES}

    @app.post("/api/catalog/scan")
    async def scan_catalog(payload: CatalogScanRequest) -> dict[str, Any]:
        try:
            url = validate_hmt_url(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        route = proxy_pool.select_route()
        timeout_sec = float(db.get_setting("request_timeout_sec", "20") or 20)
        rotate_ua = db.get_setting("rotate_user_agent", "true").lower() == "true"
        result = await scraper.scan_catalog(
            url=url, limit=payload.limit, proxy_url=route.proxy_url, timeout_sec=timeout_sec, rotate_ua=rotate_ua
        )
        tracked = db.list_watches(include_history=False)
        tracked_pids = {w["product_id"] for w in tracked if w.get("product_id")}
        tracked_urls = {w["url"] for w in tracked}
        items = []
        for item in result.items:
            items.append(
                {
                    "product_id": item.product_id,
                    "name": item.name,
                    "url": item.url,
                    "price": item.price,
                    "status": item.status,
                    "image_url": item.image_url,
                    "already_tracked": (item.product_id in tracked_pids if item.product_id else False)
                    or item.url in tracked_urls,
                }
            )
        return {
            "source_url": result.source_url,
            "route": route.label,
            "http_status": result.http_status,
            "latency_ms": result.latency_ms,
            "error": result.error,
            "items": items,
        }

    # ---- Proxies & IP ----

    @app.get("/api/proxies")
    async def list_proxies() -> dict[str, Any]:
        proxies = [mask_proxy_dict(p) for p in db.list_proxies()]
        return {
            "mode": db.get_setting("proxy_mode", "direct"),
            "direct_ip": proxy_pool.get_cached_direct_ip(),
            "proxies": proxies,
        }

    @app.post("/api/proxies", status_code=201)
    async def create_proxy(payload: ProxyCreate) -> dict[str, Any]:
        try:
            normalized = normalize_proxy_url(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        label = (payload.label or "").strip() or derive_proxy_label(normalized)
        try:
            created = db.create_proxy(url=normalized, label=label, enabled=payload.enabled)
        except Exception:
            raise HTTPException(status_code=409, detail="That proxy URL is already added.")
        return {"proxy": mask_proxy_dict(created)}

    @app.post("/api/proxies/bulk")
    async def bulk_create_proxies(payload: ProxyBulkCreate) -> dict[str, Any]:
        added = 0
        skipped = 0
        errors: list[str] = []
        for raw_line in payload.raw_text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                normalized = normalize_proxy_url(line)
                label = derive_proxy_label(normalized)
                db.create_proxy(url=normalized, label=label, enabled=True)
                added += 1
            except ValueError as exc:
                errors.append(f"{line}: {exc}")
            except Exception:
                skipped += 1
        return {"added": added, "skipped": skipped, "errors": errors}

    @app.patch("/api/proxies/{proxy_id}")
    async def update_proxy(proxy_id: int, payload: ProxyUpdate) -> dict[str, Any]:
        existing = db.get_proxy(proxy_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Proxy not found")
        fields: dict[str, Any] = {}
        if payload.label is not None:
            fields["label"] = payload.label.strip()
        if payload.enabled is not None:
            fields["enabled"] = payload.enabled
        if payload.url is not None:
            try:
                fields["url"] = normalize_proxy_url(payload.url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        return {"proxy": mask_proxy_dict(db.update_proxy(proxy_id, fields))}

    @app.delete("/api/proxies/{proxy_id}")
    async def delete_proxy(proxy_id: int) -> dict[str, Any]:
        if not db.delete_proxy(proxy_id):
            raise HTTPException(status_code=404, detail="Proxy not found")
        return {"ok": True}

    @app.post("/api/proxies/{proxy_id}/test")
    async def test_proxy(proxy_id: int) -> dict[str, Any]:
        existing = db.get_proxy(proxy_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Proxy not found")
        return await proxy_pool.test_proxy(proxy_id)

    @app.post("/api/proxies/test-direct")
    async def test_direct_ip() -> dict[str, Any]:
        result = await proxy_pool.probe_ip(proxy_url=None)
        if result.get("ip"):
            engine.last_exit_ip = str(result["ip"])
        return result

    @app.post("/api/proxies/test-all")
    async def test_all_proxies() -> dict[str, Any]:
        proxies = db.list_proxies()
        tasks = [proxy_pool.test_proxy(p["id"]) for p in proxies]
        results = await asyncio.gather(*tasks) if tasks else []
        healthy = sum(1 for r in results if r.get("ok"))
        return {"total": len(results), "healthy": healthy, "results": results}

    # ---- Notification Channels ----

    @app.get("/api/channels")
    async def list_channels() -> dict[str, Any]:
        return {"channels": [mask_channel_dict(c) for c in db.list_channels()]}

    @app.post("/api/channels", status_code=201)
    async def create_channel(payload: ChannelCreate) -> dict[str, Any]:
        channel = db.create_channel(
            name=payload.name.strip(),
            channel_type=payload.type,
            config={k: str(v).strip() for k, v in payload.config.items()},
            enabled=payload.enabled,
        )
        db.add_event("system", f"Channel added: {channel['name']}", f"Configured {channel['type']} notifications.", severity="info")
        return {"channel": mask_channel_dict(channel)}

    @app.patch("/api/channels/{channel_id}")
    async def update_channel(channel_id: int, payload: ChannelUpdate) -> dict[str, Any]:
        existing = db.get_channel(channel_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Channel not found")
        merged_cfg = None
        if payload.config is not None:
            merged_cfg = dict(existing["config"])
            for k, v in payload.config.items():
                val = str(v).strip()
                # Preserve existing secret if masked value or blank was submitted
                if "••••" in val or (k in ("bot_token", "auth_header", "token") and val == ""):
                    continue
                merged_cfg[k] = val
        updated = db.update_channel(
            channel_id=channel_id,
            name=payload.name.strip() if payload.name else None,
            config=merged_cfg,
            enabled=payload.enabled,
        )
        return {"channel": mask_channel_dict(updated)}

    @app.delete("/api/channels/{channel_id}")
    async def delete_channel(channel_id: int) -> dict[str, Any]:
        if not db.delete_channel(channel_id):
            raise HTTPException(status_code=404, detail="Channel not found")
        return {"ok": True}

    @app.post("/api/channels/{channel_id}/test")
    async def test_channel(channel_id: int) -> dict[str, Any]:
        existing = db.get_channel(channel_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Channel not found")
        ok, err = await notifier.send_to_channel(
            existing,
            event_type="test",
            title="Test Alert — HMT Watch Tracker",
            message="Notifications are working! You will get an instant alert here whenever a tracked HMT watch comes back in stock.",
            url="https://www.hmtwatches.in/",
            severity="success",
        )
        return {"ok": ok, "error": err, "channel": mask_channel_dict(db.get_channel(channel_id))}

    @app.post("/api/channels/telegram/chat-ids")
    async def lookup_telegram_chat_ids(payload: TelegramChatIdRequest) -> dict[str, Any]:
        return await notifier.fetch_telegram_chat_ids(payload.bot_token)

    @app.post("/api/alerts/simulate")
    async def simulate_restock(watch_id: Optional[int] = Query(default=None), send_channels: bool = Query(default=False)) -> dict[str, Any]:
        watch = db.get_watch(watch_id) if watch_id else None
        if not watch:
            all_w = db.list_watches(include_history=False)
            watch = all_w[0] if all_w else None
        name = watch["name"] if watch else "HMT Kohinoor Quartz B1 Maroon"
        url = watch["url"] if watch else "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
        price = f"₹{int(watch['price']):,}" if watch and watch.get("price") else "₹2,899"
        title = f"[TEST] IN STOCK: {name}"
        message = f"Simulated restock alert for {name} ({price}). This test confirms your alert pipeline is working."
        event = db.add_event(
            "restock",
            title,
            message,
            severity="success",
            watch_id=watch["id"] if watch else None,
            meta={"simulated": True},
        )
        delivery = None
        if send_channels:
            delivery = await notifier.broadcast(
                "restock", title, message, url=url, severity="success", bypass_quiet_hours=True
            )
        return {"ok": True, "event": event, "delivery": delivery}

    # ---- Events & Settings ----

    @app.get("/api/events")
    async def list_events(
        limit: int = Query(default=80, ge=1, le=500),
        event_type: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        return {"events": db.list_events(limit=limit, event_type=event_type)}

    @app.delete("/api/events")
    async def clear_events() -> dict[str, Any]:
        deleted = db.clear_events()
        return {"ok": True, "deleted": deleted}

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return {"settings": db.get_settings(), "engine": engine.get_status()}

    @app.patch("/api/settings")
    async def patch_settings(payload: SettingsUpdate) -> dict[str, Any]:
        updated = db.update_settings(payload.settings)
        engine.wake()
        return {"settings": updated, "engine": engine.get_status()}

    @app.post("/api/engine/clear-cooldown")
    async def clear_cooldown() -> dict[str, Any]:
        engine.clear_cooldown()
        db.add_event("system", "Cooldown cleared", "Manual resume cleared the rate-limit cooldown timer.", severity="info")
        return {"ok": True, "engine": engine.get_status()}

    # ---- Static Dashboard ----

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    return app


app = create_app()
