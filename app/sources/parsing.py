"""Price, date and location parsing helpers shared by the sources.

Written against the German formats the marketplaces actually use:
"1.150 € VB", "1.234,56 €", "Zu verschenken", "Heute, 08:34", "Gestern, 14:00".
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

MONEY_RE = re.compile(r"(?:(?:€|EUR)\s*)?([\d.,]+)\s*(?:€|EUR)")
MONEY_RE_BEFORE = re.compile(r"(?:€|EUR)\s*([\d.,]+)")
FREE_WORDS = ("zu verschenken", "verschenken", "gratis", "kostenlos")


def _to_float(raw: str) -> float | None:
    raw = raw.strip().strip(".")
    if not raw:
        return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", raw):
        raw = raw.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", raw):
        raw = raw.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        raw = raw.replace(".", "")
    elif re.fullmatch(r"\d+\.\d{1,2}", raw):
        pass
    elif re.fullmatch(r"\d+", raw):
        pass
    else:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if value <= 0 or value > 10_000_000:
        return None
    return round(value, 2)


def parse_price(text: str | None) -> float | None:
    if not text:
        return None
    lowered = text.lower()
    if any(word in lowered for word in FREE_WORDS):
        return 0.0
    match = MONEY_RE.search(text) or MONEY_RE_BEFORE.search(text)
    if not match:
        return None
    return _to_float(match.group(1))


def parse_shipping_price(text: str | None) -> float | None:
    if not text:
        return None
    # "Versand ab 2,49 €" / "+ Versand 4,99 €"
    match = re.search(r"[Vv]ersand(?:\s+ab)?\s*([\d.,]+)\s*(?:€|EUR)", text)
    if match:
        return _to_float(match.group(1))
    return None


def parse_int(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r"\d+", text.replace(".", ""))
    return int(match.group(0)) if match else None


def parse_german_date(text: str | None, *, now: datetime | None = None) -> datetime | None:
    """Parse the card/date formats used on German marketplaces into UTC."""
    if not text:
        return None
    from app.util import tz

    local_tz = tz()
    now_local = (now or datetime.now(timezone.utc)).astimezone(local_tz)
    value = text.strip()
    lowered = value.lower()

    def at_time(day: datetime) -> datetime:
        match = re.search(r"(\d{1,2}):(\d{2})", value)
        if match:
            return day.replace(hour=int(match.group(1)), minute=int(match.group(2)), second=0, microsecond=0)
        return day.replace(hour=0, minute=0, second=0, microsecond=0)

    if lowered.startswith("heute"):
        return at_time(now_local).astimezone(timezone.utc)
    if lowered.startswith("gestern"):
        return at_time(now_local - timedelta(days=1)).astimezone(timezone.utc)

    match = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", value)
    if match:
        day, month, year = (int(x) for x in match.groups())
        if year < 100:
            year += 2000
        try:
            parsed = datetime(year, month, day, tzinfo=local_tz)
        except ValueError:
            return None
        return at_time(parsed).astimezone(timezone.utc)

    match = re.search(r"(\d{1,2})\.(\d{1,2})\.", value)
    if match:
        day, month = (int(x) for x in match.groups())
        try:
            parsed = datetime(now_local.year, month, day, tzinfo=local_tz)
        except ValueError:
            return None
        if parsed > now_local + timedelta(days=2):
            parsed = parsed.replace(year=now_local.year - 1)
        return at_time(parsed).astimezone(timezone.utc)

    return None


def parse_since_date(text: str | None) -> str | None:
    """'Aktiv seit 03.06.2025' -> '2025-06-03'."""
    if not text:
        return None
    match = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", text)
    if not match:
        return None
    day, month, year = (int(x) for x in match.groups())
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def short_location(text: str | None) -> str | None:
    """'50389 Nordrhein-Westfalen - Wesseling' -> '50389 Wesseling'."""
    if not text:
        return None
    value = " ".join(text.split())
    match = re.match(r"^(\d{5})\s+.*-\s*(.+)$", value)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return value[:80]


def parse_condition(text: str | None) -> str | None:
    if not text:
        return None
    value = text.lower()
    # schema.org itemCondition URLs and English API values
    if "usedcondition" in value or "refurbishedcondition" in value or "damagedcondition" in value:
        return "used"
    if "newcondition" in value or value in ("new", "brand new", "brand-new"):
        return "new"
    if "neu" in value and "wie neu" not in value and "neuwertig" not in value:
        return "new"
    if any(word in value for word in ("gebraucht", "benutzt", "wie neu", "neuwertig", "defekt", "beschädigt")):
        return "used"
    # English Marketplace labels: "Used - like new", "Used - good", ...
    if re.search(r"\bused\b", value) and "unused" not in value:
        return "used"
    return None
