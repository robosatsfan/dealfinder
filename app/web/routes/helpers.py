"""Shared helpers for the web routes."""

from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from app.db.models import Evaluation, Search
from app.sources.base import SearchQuery


def latest_evaluations(session: Session, listing_ids: list[int]) -> dict[int, Evaluation]:
    if not listing_ids:
        return {}
    rows = session.exec(
        select(Evaluation)
        .where(Evaluation.listing_id.in_(listing_ids))
        .order_by(Evaluation.id.desc())
    ).all()
    out: dict[int, Evaluation] = {}
    for row in rows:
        if row.listing_id not in out:
            out[row.listing_id] = row
    return out


def search_query_from(search: Search) -> SearchQuery:
    return SearchQuery(
        query=search.query,
        min_price=search.min_price,
        max_price=search.max_price,
        plz=search.plz,
        radius_km=search.radius_km,
        condition=search.condition,
        shipping_ok=search.shipping_ok,
        pickup_ok=search.pickup_ok,
        include_keywords=search.include_list,
        exclude_keywords=search.exclude_list,
    )


def app_url(path: str) -> str:
    """Absolute path including the reverse-proxy prefix."""
    from app.config import get_settings

    prefix = get_settings().root_path.rstrip("/")
    return prefix + (path if path.startswith("/") else "/" + path)


def _str(form, key: str, default: str = "") -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else default


def _float(form, key: str) -> float | None:
    raw = _str(form, key).replace(",", ".")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _int(form, key: str, default: int) -> int:
    raw = _str(form, key)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _bool(form, key: str) -> bool:
    return form.get(key) in ("on", "true", "1", "yes")


def apply_search_form(search: Search, form) -> Search:
    """Populate a Search from an HTML form (create or update)."""
    search.name = _str(form, "name") or _str(form, "query") or "Untitled search"
    search.query = _str(form, "query")
    sources = [s for s in form.getlist("sources") if isinstance(s, str)]
    search.sources = sources or ["kleinanzeigen"]
    search.include_keywords = _str(form, "include_keywords")
    search.exclude_keywords = _str(form, "exclude_keywords")
    search.min_price = _float(form, "min_price")
    search.max_price = _float(form, "max_price")
    search.plz = _str(form, "plz") or None
    radius = _int(form, "radius_km", 0)
    search.radius_km = radius or None
    condition = _str(form, "condition", "any")
    search.condition = condition if condition in ("new", "used", "any") else "any"
    search.shipping_ok = _bool(form, "shipping_ok")
    search.pickup_ok = _bool(form, "pickup_ok")
    interval = _int(form, "interval_minutes", 15)
    search.interval_minutes = max(5, interval)
    mode = _str(form, "mode", "price_limit")
    search.mode = mode if mode in ("price_limit", "ai", "both") else "price_limit"
    search.min_deal_score = min(100, max(0, _int(form, "min_deal_score", 60)))
    search.max_scam_risk = min(100, max(0, _int(form, "max_scam_risk", 50)))
    search.ai_hint = _str(form, "ai_hint")
    search.enabled = _bool(form, "enabled")
    return search


def form_values(form) -> dict[str, Any]:
    """Echo a submitted form back into the template on validation errors."""
    return {key: form.get(key) for key in form.keys()}
