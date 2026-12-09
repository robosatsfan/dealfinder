"""Application-wide helpers that are not tied to one subsystem."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import get_settings

log = logging.getLogger("dealfinder")


def tz() -> ZoneInfo:
    try:
        return ZoneInfo(get_settings().timezone)
    except Exception:  # pragma: no cover - bad tz name falls back to UTC
        return ZoneInfo("UTC")


def now_local() -> datetime:
    return datetime.now(tz())


def as_local(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz())


def human_ago(value: datetime | None) -> str:
    """'3 min ago', '2 h ago', ... for the dashboard and logs."""
    if value is None:
        return "never"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - value
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return "just now"
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 90 * 60:
        return f"{seconds // 60} min ago"
    if seconds < 36 * 3600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


def hash_seller_id(source: str, raw_id: str | None) -> str | None:
    """Pseudonymise an external seller id with an install-specific salt.

    Facebook seller ids are not public handles we may store verbatim; the hash
    is enough to block a seller and to spot the same seller across listings.
    """
    raw_id = (raw_id or "").strip()
    if not raw_id:
        return None
    from app.runtime import runtime

    salt = (runtime.settings.seller_hash_salt or "").strip()
    if not salt:
        salt = secrets.token_hex(32)
        runtime.update_settings(seller_hash_salt=salt)
    digest = hashlib.sha256(f"{source}:{raw_id}:{salt}".encode("utf-8")).hexdigest()
    return digest


def parse_duration(text: str) -> timedelta | None:
    """'1h', '8 h', '90m', '2d' -> timedelta. Used by /mute and the UI."""
    text = (text or "").strip().lower().replace(" ", "")
    if not text:
        return None
    unit = text[-1]
    number = text[:-1] or "0"
    try:
        value = float(number)
    except ValueError:
        return None
    if value <= 0:
        return None
    if unit == "m":
        return timedelta(minutes=value)
    if unit == "h":
        return timedelta(hours=value)
    if unit == "d":
        return timedelta(days=value)
    return None


def format_money(value: float | None, currency: str = "EUR") -> str:
    if value is None:
        return "—"
    symbol = "€" if currency == "EUR" else currency
    if abs(value) >= 1000:
        rounded = int(value + 0.5) if value >= 0 else -int(-value + 0.5)
        return f"{rounded:,} {symbol}".replace(",", ".")
    if value == int(value):
        return f"{int(value)} {symbol}"
    return f"{value:.2f} {symbol}".replace(".", ",")


async def to_thread(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)
