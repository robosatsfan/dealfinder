"""Facebook Marketplace source (logged out).

Search and item pages embed their data as JSON in ``<script
type="application/json" data-sjs>`` blocks. We deliberately do not log in, solve
CAPTCHAs or run a browser: a login/checkpoint/consent wall is treated as a
source block and the runner backs off. An optional paid Apify actor is used only
when explicitly configured (see ``facebook_apify.py``).

Parsing approach adapted from jlsookiki/secondhand-mcp (MIT) and
2scraper/facebook-marketplace-scraper (MIT); see NOTICE.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from urllib.parse import urlencode, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.sources.base import Listing, SearchQuery, Seller, Source, SourceError
from app.sources.http import Blocked, get_http
from app.sources.parsing import parse_condition, parse_price
from app.util import hash_seller_id

log = logging.getLogger(__name__)

BASE = "https://www.facebook.com"
ALLOWED_HOSTS = ("www.facebook.com", "facebook.com")
MAX_LISTINGS = 40
MAX_IMAGES = 10
BLOCK_DURATION = timedelta(hours=2)
LOGIN_REASON = "Facebook login wall (logged-out access refused)"
CONSENT_REASON = "Facebook consent wall (logged-out access refused)"

FB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.6",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}


class _LayoutChanged(SourceError):
    """The page loaded but no JSON payload was found."""


def build_search_url(query: SearchQuery, page_id: str) -> str:
    params: list[tuple[str, str]] = []
    if query.query:
        params.append(("query", query.query))
    if query.min_price is not None:
        params.append(("minPrice", f"{query.min_price:g}"))
    if query.max_price is not None:
        params.append(("maxPrice", f"{query.max_price:g}"))
    if query.radius_km:
        params.append(("radius", str(max(1, min(500, int(query.radius_km))))))
    params.extend(
        [
            ("sortBy", "creation_time_descend"),
            ("exact", "false"),
            ("locale", "de_DE"),
        ]
    )
    return f"{BASE}/marketplace/{page_id}/search/?{urlencode(params)}"


def _safe_url(href: str | None) -> str | None:
    if not href:
        return None
    url = urljoin(BASE + "/", href)
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        return None
    return url.split("#", 1)[0]


def _iter_json_blocks(html: str) -> Iterator[dict]:
    """Yield every parseable JSON script block on a Facebook page."""
    tree = HTMLParser(html)
    nodes = tree.css('script[type="application/json"][data-sjs]')
    if not nodes:
        nodes = tree.css('script[type="application/json"]')
    for node in nodes:
        try:
            value = json.loads(node.text())
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            yield value


def _walk_key(value: Any, key: str) -> Iterator[Any]:
    if isinstance(value, dict):
        for name, child in value.items():
            if name == key:
                yield child
            yield from _walk_key(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_key(child, key)


def _feed_units(documents: list[dict]) -> dict | None:
    best: dict | None = None
    best_count = -1
    for document in documents:
        for unit in _walk_key(document, "feed_units"):
            if not isinstance(unit, dict):
                continue
            edges = unit.get("edges")
            if not isinstance(edges, list):
                continue
            count = sum(
                1
                for edge in edges
                if isinstance(edge, dict) and isinstance((edge.get("node") or {}).get("listing"), dict)
            )
            if count > best_count:
                best = unit
                best_count = count
    return best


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


def _amount(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("amount")
    if value is None:
        return None
    try:
        return round(float(str(value).replace(",", ".")), 2)
    except ValueError:
        return None


def _iso_date(value: Any) -> str | None:
    parsed = _timestamp(value)
    return parsed.date().isoformat() if parsed else None


def _delivery(delivery_types: Any) -> tuple[bool, bool]:
    types = [str(x) for x in delivery_types] if isinstance(delivery_types, list) else []
    return "SHIPPING" in types, types == ["IN_PERSON"]


def _search_listing(node: dict) -> Listing | None:
    listing = node.get("listing")
    if not isinstance(listing, dict):
        return None
    typename = str(listing.get("__typename") or node.get("__typename") or "")
    if "NoResults" in typename:
        return None
    if listing.get("is_sold") or listing.get("is_pending") or listing.get("is_hidden"):
        return None
    external_id = str(listing.get("id") or "").strip()
    if not external_id:
        return None
    title = str(listing.get("marketplace_listing_title") or listing.get("custom_title") or "").strip()
    if not title:
        return None
    url = _safe_url(
        str(listing.get("url") or listing.get("listingUrl") or f"{BASE}/marketplace/item/{external_id}/")
    )
    if url is None:
        return None

    price_block = listing.get("listing_price") or {}
    price = _amount(price_block)
    currency = str((price_block or {}).get("currency") or "EUR")
    if price is None:
        price = parse_price(str((price_block or {}).get("formatted_amount") or ""))

    photo = listing.get("primary_listing_photo") or {}
    image = str((photo.get("image") or {}).get("uri") or "").strip()
    reverse = (listing.get("location") or {}).get("reverse_geocode") or {}
    location = str(reverse.get("city") or "").strip() or None
    shipping, pickup_only = _delivery(listing.get("delivery_types"))

    raw_seller = listing.get("marketplace_listing_seller") or {}
    seller_id = hash_seller_id(
        "facebook", str(raw_seller.get("id") or raw_seller.get("user_id") or "")
    )
    seller = Seller(id=seller_id, name=None, is_private=True) if seller_id else None

    card_text = " ".join(
        str(x)
        for x in (title, (price_block or {}).get("formatted_amount"), location)
        if x
    )
    return Listing(
        source="facebook",
        external_id=external_id,
        url=url,
        title=title[:200],
        price=price,
        currency=currency or "EUR",
        location=location,
        image_url=image or None,
        images=[image] if image else [],
        seller=seller,
        posted_at=_timestamp(listing.get("creation_time")),
        extra={
            "shipping_available": shipping,
            "pickup_only": pickup_only,
            "card_text": card_text[:1200],
        },
    )


def parse_search_documents(documents: list[dict]) -> list[Listing]:
    unit = _feed_units(documents)
    if unit is None:
        return []
    listings: list[Listing] = []
    seen: set[str] = set()
    for edge in unit.get("edges") or []:
        node = (edge or {}).get("node") or {}
        listing = _search_listing(node)
        if listing is None or listing.external_id in seen:
            continue
        seen.add(listing.external_id)
        listings.append(listing)
        if len(listings) >= MAX_LISTINGS:
            break
    return listings


def parse_search_page(html: str) -> list[Listing]:
    return parse_search_documents(list(_iter_json_blocks(html)))


def _canonical_path(html: str) -> str:
    tree = HTMLParser(html)
    node = tree.css_first('link[rel="canonical"]')
    if node is None:
        return ""
    href = (node.attributes.get("href") or "").strip()
    if not href:
        return ""
    return urlparse(urljoin(BASE + "/", href)).path.lower()


def _looks_like_login_html(html: str) -> bool:
    lowered = html.lower()
    return (
        'id="login_form"' in lowered
        or 'action="/login' in lowered
        or 'content="https://www.facebook.com/login' in lowered
    )


def _looks_like_consent_html(html: str) -> bool:
    lowered = html.lower()
    return (
        "cookie-policy-manage-dialog" in lowered
        or 'data-testid="consent_dialog"' in lowered
        or 'id="consent_dialog"' in lowered
    )


def detect_wall(html: str, final_url: str = "") -> str | None:
    """Return a reason when Facebook served a wall instead of the page."""
    path = urlparse(final_url or "").path.lower()
    if path.startswith("/login") or path.startswith("/checkpoint"):
        return LOGIN_REASON
    if path.startswith("/consent"):
        return CONSENT_REASON
    canonical = _canonical_path(html)
    if canonical.startswith("/login") or canonical.startswith("/checkpoint"):
        return LOGIN_REASON
    if canonical.startswith("/consent") or _looks_like_consent_html(html):
        return CONSENT_REASON
    if _looks_like_login_html(html):
        return LOGIN_REASON
    return None


def _has_error_route(html: str, final_url: str = "") -> bool:
    path = urlparse(final_url or "").path.lower()
    return "CometErrorRoute" in html or path.startswith("/error")


def _block(reason: str) -> Blocked:
    return Blocked(reason, datetime.now(timezone.utc) + BLOCK_DURATION, 403)


def _detail_target(document: dict) -> dict | None:
    best: dict | None = None
    best_score = -1
    for page in _walk_key(document, "marketplace_product_details_page"):
        if not isinstance(page, dict):
            continue
        target = page.get("target")
        if not isinstance(target, dict):
            continue
        score = len(target)
        if isinstance(target.get("marketplace_listing_seller"), dict):
            score += 20
        if isinstance(target.get("attribute_data"), list):
            score += 10
        if score > best_score:
            best = target
            best_score = score
    return best


def _og_content(tree: HTMLParser, property_name: str) -> str:
    node = tree.css_first(f'meta[property="{property_name}"]')
    if node is None:
        node = tree.css_first(f'meta[name="{property_name}"]')
    return (node.attributes.get("content") or "").strip() if node is not None else ""


def _detail_seller(target: dict) -> Seller | None:
    block = target.get("marketplace_listing_seller")
    if not isinstance(block, dict):
        return None
    raw_id = str(block.get("id") or block.get("user_id") or "").strip()
    seller_id = hash_seller_id("facebook", raw_id) if raw_id else None
    if not seller_id:
        return None

    stats = block.get("marketplace_ratings_stats_by_role_v2") or {}
    private = bool(stats.get("seller_ratings_are_private"))
    rating_count: int | None = None
    rating_avg: float | None = None
    if not private and isinstance(stats, dict):
        seller_stats = stats.get("seller_stats") or {}
        combined = stats.get("seller_buyer_combined") or {}
        count = seller_stats.get("five_star_total_rating_count_by_role")
        average = seller_stats.get("five_star_ratings_average")
        if count is None:
            count = combined.get("five_star_total_rating_count_by_role")
        if average is None:
            average = combined.get("five_star_ratings_average")
        try:
            rating_count = int(count) if count is not None else None
        except (TypeError, ValueError):
            rating_count = None
        try:
            rating_avg = round(float(average), 2) if average is not None else None
        except (TypeError, ValueError):
            rating_avg = None

    return Seller(
        id=seller_id,
        name=None,
        since=_iso_date(block.get("join_time")),
        rating_count=rating_count,
        rating_avg=rating_avg,
        is_private=True,
    )


def _detail_condition(target: dict) -> str | None:
    attributes = target.get("attribute_data")
    if not isinstance(attributes, list):
        return None
    preferred = None
    for attribute in attributes:
        if not isinstance(attribute, dict):
            continue
        name = str(attribute.get("attribute_name") or "").strip().lower()
        label = str(attribute.get("label") or attribute.get("value") or "").strip()
        if name in ("zustand", "condition", "état", "estado"):
            preferred = label
            break
        if preferred is None:
            preferred = label
    return parse_condition(preferred)


def _detail_shipping_price(target: dict) -> float | None:
    raw = target.get("formatted_shipping_price")
    if isinstance(raw, dict):
        value = _amount(raw)
        if value is not None:
            return value
    elif isinstance(raw, (int, float)):
        return round(float(raw), 2)
    elif isinstance(raw, str) and raw.strip():
        value = parse_price(raw)
        if value is not None:
            return value
    return None


def _detail_images(target: dict) -> list[str]:
    images: list[str] = []
    for photo in target.get("listing_photos") or []:
        uri = str(((photo or {}).get("image") or {}).get("uri") or "").strip()
        if uri and uri not in images:
            images.append(uri)
        if len(images) >= MAX_IMAGES:
            break
    return images


def _detail_from_target(target: dict) -> dict:
    description = str((target.get("redacted_description") or {}).get("text") or "").strip()
    price_block = target.get("listing_price") or {}
    price = _amount(price_block)
    if price is None:
        price = parse_price(str((price_block or {}).get("formatted_amount") or ""))
    delivery = target.get("delivery_types")
    shipping, pickup_only = _delivery(delivery)
    images = _detail_images(target)
    location = str(
        (target.get("location_text") or {}).get("text")
        or ((target.get("location") or {}).get("reverse_geocode") or {}).get("city")
        or ""
    ).strip()
    return {
        "title": str(
            target.get("marketplace_listing_title")
            or target.get("base_marketplace_listing_title")
            or ""
        ).strip(),
        "price": price,
        "currency": str((price_block or {}).get("currency") or "EUR"),
        "description": description[:4000] or None,
        "condition": _detail_condition(target),
        "images": images,
        "image_url": images[0] if images else None,
        "shipping_price": _detail_shipping_price(target),
        "shipping_available": shipping or bool(target.get("is_shipping_offered")),
        "pickup_only": pickup_only,
        "location": location or None,
        "posted_at": _timestamp(target.get("creation_time")),
        "seller": _detail_seller(target),
    }


def parse_detail_page(html: str) -> dict:
    documents = list(_iter_json_blocks(html))
    targets: list[dict] = []
    best: dict | None = None
    best_score = -1
    for document in documents:
        target = _detail_target(document)
        if target is None:
            continue
        targets.append(target)
        score = len(target) + (20 if target.get("marketplace_listing_seller") else 0)
        if score > best_score:
            best = target
            best_score = score

    if best is not None:
        detail = _detail_from_target(best)
        # Facebook splits the page: the block with the full description often
        # carries no photos, while a separate block carries the gallery.
        all_images: list[str] = []
        for target in targets:
            for uri in _detail_images(target):
                if uri not in all_images:
                    all_images.append(uri)
        if all_images:
            detail["images"] = all_images[:MAX_IMAGES]
            detail["image_url"] = detail["images"][0]
        tree = HTMLParser(html)
        if not detail.get("title"):
            detail["title"] = _og_content(tree, "og:title")
        if not detail.get("description"):
            detail["description"] = _og_content(tree, "og:description")[:4000] or None
        if not detail.get("image_url"):
            detail["image_url"] = _og_content(tree, "og:image") or None
        return detail

    tree = HTMLParser(html)
    title = _og_content(tree, "og:title")
    description = _og_content(tree, "og:description")
    image = _og_content(tree, "og:image")
    return {
        "title": title,
        "price": None,
        "currency": "EUR",
        "description": description[:4000] or None,
        "condition": None,
        "images": [image] if image else [],
        "image_url": image or None,
        "shipping_price": None,
        "shipping_available": False,
        "pickup_only": False,
        "location": None,
        "posted_at": None,
        "seller": None,
    }


def _wall_or_blocked(html: str, final_url: str) -> None:
    reason = detect_wall(html, final_url)
    if reason:
        raise _block(reason)


class FacebookSource(Source):
    name = "facebook"
    label = "Facebook Marketplace"

    def _mode(self) -> str:
        from app.runtime import runtime

        return (runtime.settings.fb_mode or "auto").strip().lower()

    def _plz(self, query: SearchQuery) -> str | None:
        from app.runtime import runtime

        return (query.plz or runtime.settings.fb_default_plz or "").strip() or None

    async def _search_http(self, query: SearchQuery) -> list[Listing]:
        from app.sources.geo import city_page_for_plz

        plz = self._plz(query)
        if not plz:
            raise SourceError("Facebook needs a PLZ")
        target = await city_page_for_plz(plz)
        url = build_search_url(query, target.page_id)
        html, final_url = await get_http().get(
            url,
            allowed_hosts=ALLOWED_HOSTS,
            headers=FB_HEADERS,
            expect="text/html",
            return_url=True,
        )
        assert isinstance(html, str)
        _wall_or_blocked(html, final_url)
        if _has_error_route(html, final_url):
            raise _block("Facebook returned an error page (logged-out access refused)")
        documents = list(_iter_json_blocks(html))
        if not documents:
            raise _LayoutChanged("Facebook search page had no JSON payload (layout change?)")
        listings = parse_search_documents(documents)
        log.info("Facebook: %s listings for %r (PLZ %s)", len(listings), query.query, plz)
        return listings

    async def _search_apify(self, query: SearchQuery) -> list[Listing]:
        from app.sources.facebook_apify import search

        plz = self._plz(query)
        if not plz:
            raise SourceError("Facebook needs a PLZ")
        return await search(query, plz)

    async def search(self, query: SearchQuery) -> list[Listing]:
        from app.runtime import runtime

        mode = self._mode()
        token = bool((runtime.settings.apify_token or "").strip())
        if mode == "apify":
            return await self._search_apify(query)
        try:
            return await self._search_http(query)
        except Blocked:
            if mode == "auto" and token:
                log.info("FB HTTP blocked → Apify fallback")
                return await self._search_apify(query)
            raise
        except _LayoutChanged as exc:
            if mode == "auto" and token:
                log.info("FB HTTP blocked → Apify fallback (%s)", exc)
                return await self._search_apify(query)
            raise SourceError(str(exc)) from exc

    async def fetch_details(self, listing: Listing) -> Listing:
        from app.runtime import runtime

        if (runtime.settings.fb_mode or "auto").strip().lower() == "apify" and listing.extra.get(
            "details_fetched"
        ):
            return listing
        try:
            html, final_url = await get_http().get(
                listing.url,
                allowed_hosts=ALLOWED_HOSTS,
                headers=FB_HEADERS,
                expect="text/html",
                return_url=True,
            )
        except Blocked:
            raise
        except Exception as exc:
            raise SourceError(f"Facebook detail page failed: {exc}") from exc
        assert isinstance(html, str)
        _wall_or_blocked(html, final_url)
        if _has_error_route(html, final_url):
            raise SourceError("Facebook listing was removed (error route)")

        detail = parse_detail_page(html)
        if not detail.get("title"):
            raise SourceError("Facebook detail page looked empty (layout change or removed listing)")

        return replace(
            listing,
            title=(detail.get("title") or listing.title)[:200],
            price=detail["price"] if detail.get("price") is not None else listing.price,
            currency=detail.get("currency") or listing.currency,
            shipping_price=detail.get("shipping_price"),
            description=detail.get("description") or listing.description,
            condition=detail.get("condition") or listing.condition,
            images=detail.get("images") or listing.images,
            image_url=detail.get("image_url") or listing.image_url,
            location=detail.get("location") or listing.location,
            posted_at=detail.get("posted_at") or listing.posted_at,
            seller=detail.get("seller") or listing.seller,
            extra={
                **listing.extra,
                "details_fetched": True,
                "shipping_available": bool(detail.get("shipping_available")),
                "pickup_only": bool(detail.get("pickup_only")),
            },
        )
