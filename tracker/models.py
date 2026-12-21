"""Pydantic request and response schemas for the REST API."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

StockStatus = Literal["in_stock", "out_of_stock", "coming_soon", "unknown"]
Priority = Literal["high", "normal", "low"]
ProxyMode = Literal["direct", "round_robin", "random", "failover"]
ChannelType = Literal["telegram", "discord", "ntfy", "webhook"]


class WatchCreate(BaseModel):
    url: str = Field(..., min_length=10, max_length=2048)
    name: Optional[str] = Field(None, max_length=200)
    priority: Priority = "normal"
    target_price: Optional[float] = Field(None, ge=0)
    check_interval_sec: Optional[int] = Field(None, ge=15, le=86400)
    proxy_id: Optional[int] = None
    notes: Optional[str] = Field(None, max_length=500)
    enabled: bool = True
    check_immediately: bool = False


class WatchUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    url: Optional[str] = Field(None, min_length=10, max_length=2048)
    priority: Optional[Priority] = None
    target_price: Optional[float] = Field(None, ge=0)
    check_interval_sec: Optional[int] = Field(None, ge=15, le=86400)
    proxy_id: Optional[int] = None
    notes: Optional[str] = Field(None, max_length=500)
    enabled: Optional[bool] = None
    clear_target_price: bool = False
    clear_proxy_id: bool = False
    clear_interval: bool = False


class ProxyCreate(BaseModel):
    url: str = Field(..., min_length=5, max_length=512)
    label: Optional[str] = Field(None, max_length=100)
    enabled: bool = True


class ProxyBulkCreate(BaseModel):
    raw_text: str = Field(..., min_length=3, max_length=50000)


class ProxyUpdate(BaseModel):
    label: Optional[str] = Field(None, max_length=100)
    enabled: Optional[bool] = None
    url: Optional[str] = Field(None, min_length=5, max_length=512)


class ChannelCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    type: ChannelType
    config: dict[str, str]
    enabled: bool = True


class ChannelUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    config: Optional[dict[str, str]] = None
    enabled: Optional[bool] = None


class SettingsUpdate(BaseModel):
    settings: dict[str, str]


class CatalogScanRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=1024)
    limit: int = Field(default=40, ge=1, le=200)


class TelegramChatIdRequest(BaseModel):
    bot_token: str = Field(..., min_length=10, max_length=200)


class WatchImportPayload(BaseModel):
    watches: list[WatchCreate]
