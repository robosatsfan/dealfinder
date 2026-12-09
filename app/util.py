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

# Salt generated during a search run is kept here until the run releases
# SQLite's write lock (see flush_seller_salt).
_pending_salt: str | None = None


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


def ensure_seller_hash_salt() -> str:
    """Create and persist the install-specific seller hash salt if missing.

    Call this outside a search run: writing settings opens a second SQLite
    connection, which cannot commit while the run holds the write lock.
    """
    global _pending_salt
    from app.runtime import runtime

    salt = (runtime.settings.seller_hash_salt or "").strip()
    if salt:
        return salt
    if not _pending_salt:
        _pending_salt = secrets.token_hex(32)
    salt = _pending_salt
    if runtime.run_locks:
        # Another run is active; queue it for the flush after that run.
        return salt
    try:
        runtime.update_settings(seller_hash_salt=salt)
    except Exception:
        log.warning("Could not persist seller hash salt yet; will retry after the run", exc_info=True)
        return salt
    _pending_salt = None
    return salt


def flush_seller_salt() -> None:
    """Persist a salt generated during a run. Never raises."""
    global _pending_salt
    if not _pending_salt:
        return
    from app.db.models import utcnow
    from app.db.session import get_setting, session_scope
    from app.runtime import runtime

    salt = _pending_salt
    try:
        with session_scope() as session:
            row = get_setting(session)
            current = (row.seller_hash_salt or "").strip()
            if current:
                # Another run persisted one first; keep hashes consistent.
                salt = current
            else:
                row.seller_hash_salt = salt
                row.updated_at = utcnow()
                session.add(row)
        runtime.settings.seller_hash_salt = salt
        _pending_salt = None
    except Exception:
        log.warning("Could not persist seller hash salt", exc_info=True)


def hash_seller_id(source: str, raw_id: str | None) -> str | None:
    """Pseudonymise an external seller id with an install-specific salt.

    Facebook seller ids are not public handles we may store verbatim; the hash
    is enough to block a seller and to spot the same seller across listings.
    Never writes to the database: this runs while a search holds the write lock.
    """
    global _pending_salt
    raw_id = (raw_id or "").strip()
    if not raw_id:
        return None
    from app.runtime import runtime

    salt = (runtime.settings.seller_hash_salt or "").strip()
    if not salt:
        salt = _pending_salt or secrets.token_hex(32)
        _pending_salt = salt
        # In-memory only; run_search() persists it once the run has finished.
        runtime.settings.seller_hash_salt = salt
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
