"""Database models.

One SQLite file holds everything. The schema is intentionally boring: a handful
of tables, JSON columns for the flexible bits (seller info, rule reasons, lists)
and UTC timestamps everywhere.

Status values used by the pipeline:

    new       fetched, not yet evaluated
    notified  passed the decision step and was sent to Telegram
    ignored   the user pressed "Ignore"
    scam      dropped by scam rules or marked by the user
    filtered  dropped by hard filters (keywords, price, blocked seller, ...)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, Column, Index, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _text_column() -> Column:
    return Column(Text)


class Search(SQLModel, table=True):
    __tablename__ = "searches"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    enabled: bool = Field(default=True)

    sources: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    query: str = Field(default="")
    include_keywords: str = Field(default="")  # comma separated, any-of
    exclude_keywords: str = Field(default="")  # comma separated, none-of

    min_price: Optional[float] = None
    max_price: Optional[float] = None
    plz: Optional[str] = None
    radius_km: Optional[int] = None
    condition: str = Field(default="any")  # new | used | any
    shipping_ok: bool = Field(default=True)
    pickup_ok: bool = Field(default=True)

    interval_minutes: int = Field(default=15)
    mode: str = Field(default="price_limit")  # price_limit | ai | both
    min_deal_score: int = Field(default=60)
    max_scam_risk: int = Field(default=50)
    ai_hint: str = Field(default="", sa_column=_text_column())

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    # runtime bookkeeping, shown on the dashboard
    last_run_at: Optional[datetime] = None
    last_status: Optional[str] = None  # ok | error | blocked
    last_error: Optional[str] = Field(default=None, sa_column=_text_column())
    last_run_found: int = Field(default=0)
    last_run_new: int = Field(default=0)

    @property
    def source_list(self) -> list[str]:
        return list(self.sources or [])

    @property
    def include_list(self) -> list[str]:
        return [s.strip() for s in (self.include_keywords or "").split(",") if s.strip()]

    @property
    def exclude_list(self) -> list[str]:
        return [s.strip() for s in (self.exclude_keywords or "").split(",") if s.strip()]


class Listing(SQLModel, table=True):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_listings_source_external"),
        Index("ix_listings_status_first_seen", "status", "first_seen"),
        Index("ix_listings_search", "search_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    search_id: Optional[int] = Field(default=None, foreign_key="searches.id")
    source: str = Field(index=True)
    external_id: str = Field(index=True)
    url: str = Field(sa_column=_text_column())
    title: str = Field(default="", sa_column=_text_column())

    price: Optional[float] = None
    shipping_price: Optional[float] = None
    currency: str = Field(default="EUR")
    location: Optional[str] = None
    condition: Optional[str] = None

    description: Optional[str] = Field(default=None, sa_column=_text_column())
    description_hash: Optional[str] = Field(default=None, index=True)
    product_key: Optional[str] = Field(default=None, index=True)

    image_url: Optional[str] = Field(default=None, sa_column=_text_column())
    images: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    seller: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    extra: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))

    posted_at: Optional[datetime] = None
    first_seen: datetime = Field(default_factory=utcnow)
    last_seen: datetime = Field(default_factory=utcnow)

    status: str = Field(default="new", index=True)
    reason: Optional[str] = Field(default=None, sa_column=_text_column())

    @property
    def total_price(self) -> Optional[float]:
        if self.price is None:
            return None
        return round(self.price + (self.shipping_price or 0), 2)

    @property
    def seller_name(self) -> str:
        return str((self.seller or {}).get("name") or "")

    @property
    def images_or_placeholder(self) -> list[str]:
        return list(self.images or ([self.image_url] if self.image_url else []))


class Evaluation(SQLModel, table=True):
    __tablename__ = "evaluations"

    id: Optional[int] = Field(default=None, primary_key=True)
    listing_id: int = Field(foreign_key="listings.id", index=True)
    search_id: Optional[int] = Field(default=None, foreign_key="searches.id", index=True)

    rule_scam_score: int = Field(default=0)
    rule_reasons: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    rule_keys: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=True))

    ai_deal_score: Optional[int] = None
    ai_scam_risk: Optional[int] = None
    ai_reasoning: Optional[str] = Field(default=None, sa_column=_text_column())
    ai_model: Optional[str] = None
    ai_tokens: Optional[int] = None
    ai_cost: Optional[float] = None

    reference_price: Optional[float] = None
    reference_source: Optional[str] = None  # ebay | amazon | median_new | median_used
    median_price: Optional[float] = None
    decision: Optional[str] = None  # notify | skip | scam | price_only | ai_only
    user_feedback: Optional[str] = None  # scam | ok | interested (from Telegram or UI)
    reason: Optional[str] = Field(default=None, sa_column=_text_column())
    created_at: datetime = Field(default_factory=utcnow)


class PriceHistory(SQLModel, table=True):
    __tablename__ = "price_history"

    id: Optional[int] = Field(default=None, primary_key=True)
    product_key: str = Field(index=True)
    source: str = Field(default="")
    condition: Optional[str] = None
    price: float
    observed_at: datetime = Field(default_factory=utcnow, index=True)


class SellerFlag(SQLModel, table=True):
    __tablename__ = "seller_flags"
    __table_args__ = (UniqueConstraint("source", "seller_id", name="uq_seller_flags"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str
    seller_id: str
    seller_name: str = Field(default="")
    reason: str = Field(default="")
    active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class Setting(SQLModel, table=True):
    """Single row, id == 1."""

    __tablename__ = "settings"

    id: Optional[int] = Field(default=1, primary_key=True)

    # Telegram
    telegram_enabled: bool = Field(default=False)
    telegram_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")

    # AI
    ai_enabled: bool = Field(default=False)
    ai_base_url: str = Field(default="")
    ai_api_key: str = Field(default="")
    ai_model: str = Field(default="")
    ai_daily_budget: float = Field(default=0.0)  # USD/day, 0 = unlimited
    ai_max_calls_per_day: int = Field(default=200)
    ai_input_usd_per_mtok: float = Field(default=0.0)  # for budget accounting
    ai_output_usd_per_mtok: float = Field(default=0.0)

    # Reference new price: eBay API if keys are set, else Amazon, else medians.
    reference_lookup_enabled: bool = Field(default=True)

    # eBay
    ebay_app_id: str = Field(default="")
    ebay_cert_id: str = Field(default="")

    # Facebook Marketplace (logged-out HTTP, optional Apify fallback)
    fb_default_plz: str = Field(default="")
    fb_mode: str = Field(default="auto")  # auto | http | apify
    apify_token: str = Field(default="")
    apify_actor: str = Field(default="apify/facebook-marketplace-scraper")
    apify_max_items_per_run: int = Field(default=24)
    apify_max_runs_per_day: int = Field(default=48)
    # Salt for pseudonymising seller IDs (Facebook has no public seller handle
    # that we may keep verbatim). Generated on first use.
    seller_hash_salt: str = Field(default="")

    # Notifications
    notify_enabled: bool = Field(default=True)
    paused: bool = Field(default=False)
    muted_until: Optional[datetime] = None
    quiet_start: Optional[str] = None  # "23:00"
    quiet_end: Optional[str] = None  # "07:00"
    quiet_mode: str = Field(default="drop")  # drop | digest

    # Scam rule weights: name -> points
    scam_weights: dict[str, int] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )

    updated_at: datetime = Field(default_factory=utcnow)

    def masked_token(self) -> str:
        return mask_secret(self.telegram_token)

    def masked_ai_key(self) -> str:
        return mask_secret(self.ai_api_key)

    def masked_apify_token(self) -> str:
        return mask_secret(self.apify_token)


def mask_secret(value: str | None) -> str:
    """Show only a hint of a secret in the UI."""
    if not value:
        return ""
    if len(value) <= 8:
        return "•" * len(value)
    return f"{value[:4]}…{value[-4:]}"


class AiUsage(SQLModel, table=True):
    __tablename__ = "ai_usage"
    __table_args__ = (UniqueConstraint("day", name="uq_ai_usage_day"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    day: str = Field(index=True)  # YYYY-MM-DD, local date
    calls: int = Field(default=0)
    tokens: int = Field(default=0)
    cost: float = Field(default=0.0)


class SourceHealth(SQLModel, table=True):
    __tablename__ = "source_health"

    source: str = Field(primary_key=True)
    last_run_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_error: Optional[str] = Field(default=None, sa_column=_text_column())
    consecutive_failures: int = Field(default=0)
    blocked_until: Optional[datetime] = None
    blocked_reason: Optional[str] = Field(default=None, sa_column=_text_column())
    last_found: int = Field(default=0)


class LogEntry(SQLModel, table=True):
    __tablename__ = "log_entries"

    id: Optional[int] = Field(default=None, primary_key=True)
    ts: datetime = Field(default_factory=utcnow, index=True)
    level: str = Field(default="INFO", index=True)
    source: str = Field(default="app")
    message: str = Field(sa_column=_text_column())


class PendingAlert(SQLModel, table=True):
    """Alerts held back by mute or quiet hours, for the digest."""

    __tablename__ = "pending_alerts"

    id: Optional[int] = Field(default=None, primary_key=True)
    listing_id: int = Field(foreign_key="listings.id")
    search_id: Optional[int] = Field(default=None, foreign_key="searches.id")
    evaluation_id: Optional[int] = Field(default=None, foreign_key="evaluations.id")
    created_at: datetime = Field(default_factory=utcnow)
    hold_reason: str = Field(default="quiet")  # quiet | mute


class AiCache(SQLModel, table=True):
    """One AI verdict per (listing, search intent, model). Survives dry runs."""

    __tablename__ = "ai_cache"

    id: Optional[int] = Field(default=None, primary_key=True)
    cache_key: str = Field(index=True, unique=True)
    model: str = Field(default="")
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow, index=True)


class ReferenceCache(SQLModel, table=True):
    """External reference price per search query, refreshed weekly."""

    __tablename__ = "reference_cache"

    key: str = Field(primary_key=True)
    price: float
    source: str = Field(default="")
    product_name: str = Field(default="")
    url: str = Field(default="", sa_column=_text_column())
    samples: int = Field(default=0)
    fetched_at: datetime = Field(default_factory=utcnow, index=True)


class GeoCache(SQLModel, table=True):
    """PLZ -> Facebook Marketplace city page, refreshed every 90 days."""

    __tablename__ = "geo_cache"

    key: str = Field(primary_key=True)  # e.g. "fb-city:10115"
    page_id: str = Field(default="")
    lat: float = Field(default=0.0)
    lng: float = Field(default=0.0)
    label: str = Field(default="")
    fetched_at: datetime = Field(default_factory=utcnow, index=True)


class ApifyUsage(SQLModel, table=True):
    """One row per local day; guards the optional paid fallback."""

    __tablename__ = "apify_usage"
    __table_args__ = (UniqueConstraint("day", name="uq_apify_usage_day"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    day: str = Field(index=True)  # YYYY-MM-DD, local date
    runs: int = Field(default=0)


DEFAULT_SCAM_WEIGHTS: dict[str, int] = {
    "price_far_below_reference": 35,  # < 55 % of reference new price
    "price_way_below_reference": 55,  # < 40 %
    "seller_new_account": 20,
    "seller_no_ratings": 10,
    "seller_single_listing": 10,
    "payment_paypal_friends": 30,
    "payment_bank_only": 15,
    "contact_whatsapp": 20,
    "contact_email": 15,
    "contact_phone": 10,
    "story_abroad": 35,
    "story_shipping_agent": 25,
    "western_union": 45,
    "shipping_only_low_price": 15,
    "single_or_stock_image": 8,
    "duplicate_description": 20,
    "ebay_foreign_location": 15,
    "ebay_low_feedback": 25,
    "seller_flagged": 100,
}

# Rules whose points are lowered (never below zero) by "Sicher bezahlen".
SAFE_PAYMENT_RELIEF = {
    "payment_paypal_friends": 30,
    "payment_bank_only": 15,
    "western_union": 10,
}


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
