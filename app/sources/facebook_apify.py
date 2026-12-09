"""Optional paid fallback for Facebook Marketplace via Apify.

Used only when the user configured an Apify token and either chose ``apify``
mode or the logged-out HTTP route was blocked. The actor's input mapping lives
in ``actor_input`` so another actor can be substituted later without touching
the parser.

Actor: apify/facebook-marketplace-scraper. Its current input schema is
``startUrls`` (array of {url}), ``resultsLimit`` (integer) and
``includeListingDetails`` (boolean). It is paid per dataset item; see README.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlmodel import select

from app.db.models import ApifyUsage, Setting
from app.db.session import session_scope
from app.sources.base import Listing, SearchQuery, Seller, SourceError
from app.sources.facebook import BASE, _safe_url, build_search_url
from app.sources.parsing import parse_condition, parse_price
from app.util import hash_seller_id, now_local

log = logging.getLogger(__name__)

API_ROOT = "https://api.apify.com/v2/acts"
DEFAULT_ACTOR = "apify/facebook-marketplace-scraper"
TIMEOUT_SECONDS = 120


def _token(settings: Setting) -> str:
    return (settings.apify_token or "").strip()


def _actor(settings: Setting) -> str:
    return (settings.apify_actor or DEFAULT_ACTOR).strip() or DEFAULT_ACTOR


def actor_input(settings: Setting, search_url: str) -> dict:
    """Map DealFinder's search to the actor's documented input schema."""
    limit = max(1, min(100, int(settings.apify_max_items_per_run or 24)))
    return {
        "startUrls": [{"url": search_url}],
        "resultsLimit": limit,
        "includeListingDetails": True,
    }


_pending_runs: dict[str, int] = {}


def _consume_run(settings: Setting) -> None:
    """Reserve one Apify run for today.

    The counter is kept in memory and flushed by flush_apify_usage() after the
    search run releases SQLite's write lock (see geo._pending for why).
    """
    cap = max(0, int(settings.apify_max_runs_per_day or 48))
    day = now_local().date().isoformat()
    with session_scope() as session:
        row = session.exec(select(ApifyUsage).where(ApifyUsage.day == day)).first()
        used = (row.runs if row is not None else 0) + _pending_runs.get(day, 0)
    if cap and used >= cap:
        raise SourceError("Apify daily cap reached")
    _pending_runs[day] = _pending_runs.get(day, 0) + 1


def flush_apify_usage() -> None:
    """Persist reserved Apify runs. Never raises."""
    if not _pending_runs:
        return
    pending = dict(_pending_runs)
    try:
        with session_scope() as session:
            for day, count in pending.items():
                row = session.exec(select(ApifyUsage).where(ApifyUsage.day == day)).first()
                if row is None:
                    row = ApifyUsage(day=day, runs=0)
                row.runs = (row.runs or 0) + count
                session.add(row)
    except Exception:
        log.warning("Could not persist Apify usage", exc_info=True)
        return
    # Drop only what was written; a concurrent run may have reserved more.
    for day, count in pending.items():
        remaining = _pending_runs.get(day, 0) - count
        if remaining > 0:
            _pending_runs[day] = remaining
        else:
            _pending_runs.pop(day, None)


async def fetch_dataset(settings: Setting, search_url: str) -> list[dict]:
    token = _token(settings)
    if not token:
        raise SourceError("Facebook: add an Apify token in Settings first")
    _consume_run(settings)

    actor = _actor(settings).replace("/", "~")
    url = f"{API_ROOT}/{actor}/run-sync-get-dataset-items"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS + 10) as client:
            response = await client.post(
                url,
                params={"token": token, "timeout": str(TIMEOUT_SECONDS)},
                json=actor_input(settings, search_url),
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise SourceError(f"Apify: network error ({exc.__class__.__name__})") from exc

    if response.status_code in (401, 403):
        raise SourceError("Apify rejected the token")
    if response.status_code == 429:
        raise SourceError("Apify rate limit reached")
    if response.status_code == 400:
        raise SourceError("Apify rejected the actor input")
    if response.status_code >= 500:
        raise SourceError(f"Apify answered HTTP {response.status_code}")
    if response.status_code != 200:
        raise SourceError(f"Apify answered HTTP {response.status_code}")

    try:
        payload = response.json()
    except ValueError as exc:
        raise SourceError("Apify returned non-JSON output") from exc
    if isinstance(payload, dict):
        payload = payload.get("data") or payload.get("items") or []
    if not isinstance(payload, list):
        raise SourceError("Apify returned an unexpected output shape")
    return [item for item in payload if isinstance(item, dict)]


def _amount(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("amount")
    if value is None:
        return None
    try:
        return round(float(str(value).replace(",", ".")), 2)
    except ValueError:
        return None


def _timestamp(value: Any) -> datetime | None:
    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return None
    if stamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(stamp, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _price(item: dict) -> float | None:
    for key in ("listing_price", "price", "sale_price"):
        value = item.get(key)
        if isinstance(value, dict):
            amount = _amount(value)
            if amount is not None:
                return amount
        elif isinstance(value, (int, float)):
            return round(float(value), 2)
        elif isinstance(value, str) and value.strip():
            parsed = parse_price(value)
            if parsed is not None:
                return parsed
    return None


def _image_urls(item: dict) -> list[str]:
    images: list[str] = []
    photo = item.get("primary_listing_photo") or item.get("image")
    if isinstance(photo, dict):
        uri = str((photo.get("image") or {}).get("uri") or photo.get("uri") or "").strip()
        if uri:
            images.append(uri)
    elif isinstance(photo, str) and photo.strip():
        images.append(photo.strip())
    for extra in item.get("listing_photos") or item.get("images") or []:
        if isinstance(extra, dict):
            uri = str((extra.get("image") or {}).get("uri") or extra.get("uri") or "").strip()
        else:
            uri = str(extra or "").strip()
        if uri and uri not in images:
            images.append(uri)
    return images[:10]


def _seller(item: dict) -> Seller | None:
    block = item.get("marketplace_listing_seller") or item.get("seller") or {}
    if not isinstance(block, dict):
        return None
    raw_id = str(
        block.get("id")
        or block.get("user_id")
        or item.get("seller_id")
        or item.get("sellerId")
        or ""
    ).strip()
    seller_id = hash_seller_id("facebook", raw_id) if raw_id else None
    if not seller_id:
        return None

    stats = block.get("marketplace_ratings_stats_by_role_v2") or {}
    private = bool(stats.get("seller_ratings_are_private"))
    rating_count: int | None = None
    rating_avg: float | None = None
    if not private and isinstance(stats, dict):
        seller_stats = stats.get("seller_stats") or {}
        count = seller_stats.get("five_star_total_rating_count_by_role")
        average = seller_stats.get("five_star_ratings_average")
        try:
            rating_count = int(count) if count is not None else None
        except (TypeError, ValueError):
            rating_count = None
        try:
            rating_avg = round(float(average), 2) if average is not None else None
        except (TypeError, ValueError):
            rating_avg = None

    joined = _timestamp(block.get("join_time") or item.get("join_time"))
    return Seller(
        id=seller_id,
        name=None,
        since=joined.date().isoformat() if joined else None,
        rating_count=rating_count,
        rating_avg=rating_avg,
        is_private=True,
    )


def _condition(item: dict) -> str | None:
    attributes = item.get("attribute_data")
    if isinstance(attributes, list):
        for attribute in attributes:
            if not isinstance(attribute, dict):
                continue
            name = str(attribute.get("attribute_name") or "").lower()
            if name in ("zustand", "condition"):
                return parse_condition(str(attribute.get("label") or attribute.get("value") or ""))
    return parse_condition(str(item.get("condition") or ""))


def _listing(item: dict) -> Listing | None:
    if item.get("is_sold") or item.get("is_pending") or item.get("is_hidden"):
        return None
    external_id = str(item.get("id") or item.get("listingId") or "").strip()
    url = _safe_url(str(item.get("listingUrl") or item.get("url") or ""))
    if not external_id and url:
        parts = [p for p in url.split("/") if p]
        if "item" in parts:
            index = parts.index("item")
            if index + 1 < len(parts):
                external_id = parts[index + 1]
    if not external_id:
        return None
    if not url:
        url = _safe_url(f"{BASE}/marketplace/item/{external_id}/")
    if not url:
        return None
    title = str(
        item.get("marketplace_listing_title")
        or item.get("title")
        or item.get("name")
        or ""
    ).strip()
    if not title:
        return None

    price = _price(item)
    price_block = item.get("listing_price") or {}
    currency = str(
        (price_block.get("currency") if isinstance(price_block, dict) else "")
        or item.get("currency")
        or "EUR"
    )
    images = _image_urls(item)
    location_block = item.get("location")
    if isinstance(location_block, dict):
        location = str((location_block.get("reverse_geocode") or {}).get("city") or "").strip()
    else:
        location = str(location_block or item.get("location_text") or "").strip()

    delivery = item.get("delivery_types") or item.get("deliveryTypes") or []
    types = [str(x) for x in delivery] if isinstance(delivery, list) else []
    shipping = "SHIPPING" in types or bool(item.get("is_shipping_offered"))
    pickup_only = types == ["IN_PERSON"]

    redacted = item.get("redacted_description")
    description = str(
        item.get("description")
        or (redacted.get("text") if isinstance(redacted, dict) else "")
        or ""
    ).strip()
    seller = _seller(item)
    card_text = " ".join(
        str(x)
        for x in (
            title,
            (price_block or {}).get("formatted_amount") if isinstance(price_block, dict) else None,
            location,
        )
        if x
    )
    details = bool(description or (seller and (seller.since or seller.rating_count is not None)))
    return Listing(
        source="facebook",
        external_id=external_id,
        url=url,
        title=title[:200],
        price=price,
        currency=currency or "EUR",
        location=location or None,
        condition=_condition(item),
        description=description[:4000] or None,
        image_url=images[0] if images else None,
        images=images,
        seller=seller,
        posted_at=_timestamp(item.get("creation_time") or item.get("listingCreationTime")),
        extra={
            "shipping_available": shipping,
            "pickup_only": pickup_only,
            "card_text": card_text[:1200],
            "details_fetched": details,
            "apify": True,
        },
    )


def parse_items(items: list[dict]) -> list[Listing]:
    listings: list[Listing] = []
    seen: set[str] = set()
    for item in items:
        listing = _listing(item)
        if listing is None or listing.external_id in seen:
            continue
        seen.add(listing.external_id)
        listings.append(listing)
        if len(listings) >= 40:
            break
    return listings


async def search(query: SearchQuery, plz: str) -> list[Listing]:
    from app.runtime import runtime
    from app.sources.geo import city_page_for_plz

    settings = runtime.settings
    if not _token(settings):
        raise SourceError("Facebook: add an Apify token in Settings first")
    target = await city_page_for_plz(plz)
    url = build_search_url(query, target.page_id)
    items = await fetch_dataset(settings, url)
    listings = parse_items(items)
    log.info("Facebook (Apify): %s listings for %r", len(listings), query.query)
    return listings
