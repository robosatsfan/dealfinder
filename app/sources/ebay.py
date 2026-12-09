"""eBay Browse API client.

Milestone 4 uses it as the most reliable “new price” reference: official API,
client-credentials OAuth, new-condition fixed-price offers in Germany. The full
eBay source (search → listings) is added in milestone 5 and reuses this client.

Keys come from the settings page (free developer.ebay.com app).
"""

from __future__ import annotations

import base64
import logging
import statistics
import time
from dataclasses import dataclass

import httpx

from app.db.models import Setting
from app.pipeline.normalize import matches_product
from app.sources.base import Listing, Seller, Source, SourceError

log = logging.getLogger(__name__)

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
SCOPE = "https://api.ebay.com/oauth/api_scope"
MARKETPLACE = "EBAY_DE"
MIN_SAMPLES = 2

_token_cache: dict[str, tuple[str, float]] = {}


@dataclass
class EbayOffer:
    item_id: str
    title: str
    price: float
    url: str
    condition: str = ""


def configured(settings: Setting) -> bool:
    return bool(settings.ebay_app_id and settings.ebay_cert_id)


def _cache_key(settings: Setting) -> str:
    return f"{settings.ebay_app_id}:{settings.ebay_cert_id[-6:]}"


async def get_token(settings: Setting) -> str:
    key = _cache_key(settings)
    cached = _token_cache.get(key)
    if cached and cached[1] > time.time() + 60:
        return cached[0]

    auth = base64.b64encode(
        f"{settings.ebay_app_id}:{settings.ebay_cert_id}".encode("utf-8")
    ).decode("ascii")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                TOKEN_URL,
                headers={
                    "Authorization": f"Basic {auth}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={"grant_type": "client_credentials", "scope": SCOPE},
            )
    except httpx.HTTPError as exc:
        raise SourceError(f"eBay: network error during login ({exc.__class__.__name__})") from exc

    if response.status_code in (400, 401):
        raise SourceError("eBay rejected the API keys — check App ID and Cert ID")
    if response.status_code == 429:
        raise SourceError("eBay login rate limit reached")
    if response.status_code != 200:
        raise SourceError(f"eBay login failed with HTTP {response.status_code}")

    data = response.json()
    token = str(data.get("access_token") or "")
    if not token:
        raise SourceError("eBay login returned no access token")
    _token_cache[key] = (token, time.time() + int(data.get("expires_in", 7200)) - 300)
    return token


async def browse_search(
    settings: Setting,
    *,
    q: str,
    limit: int = 50,
    filters: str = "",
    sort: str = "",
) -> dict:
    params = {"q": q, "limit": str(limit)}
    if filters:
        params["filter"] = filters
    if sort:
        params["sort"] = sort

    headers = {
        "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE,
        "Accept-Language": "de-DE",
    }

    for attempt in (1, 2):
        token = await get_token(settings)
        headers["Authorization"] = f"Bearer {token}"
        try:
            async with httpx.AsyncClient(timeout=25) as client:
                response = await client.get(SEARCH_URL, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"eBay: network error ({exc.__class__.__name__})") from exc

        if response.status_code == 200:
            return response.json()
        if response.status_code == 401 and attempt == 1:
            _token_cache.pop(_cache_key(settings), None)
            continue
        if response.status_code == 429:
            raise SourceError("eBay Browse API call limit reached for now")
        if response.status_code in (400, 403):
            raise SourceError(f"eBay rejected the request (HTTP {response.status_code})")
        raise SourceError(f"eBay answered HTTP {response.status_code}")

    raise SourceError("eBay authentication failed twice")


def parse_offers(payload: dict) -> list[EbayOffer]:
    offers: list[EbayOffer] = []
    for item in payload.get("itemSummaries") or []:
        price = item.get("price") or {}
        try:
            value = float(price.get("value"))
        except (TypeError, ValueError):
            continue
        item_id = str(item.get("legacyItemId") or item.get("itemId") or "")
        title = str(item.get("title") or "").strip()
        url = str(item.get("itemWebUrl") or "")
        if not title or not url:
            continue
        offers.append(
            EbayOffer(
                item_id=item_id,
                title=title,
                price=value,
                url=url,
                condition=str(item.get("condition") or ""),
            )
        )
    return offers


def reference_from_offers(offers: list[EbayOffer], query: str) -> tuple[float, str, int] | None:
    relevant = [o for o in offers if matches_product(o.title, query)]
    if len(relevant) < MIN_SAMPLES:
        return None
    prices = sorted(o.price for o in relevant)
    index = int((len(prices) - 1) * 0.25)
    return round(prices[index], 2), relevant[0].title[:200], len(prices)


async def reference_prices(settings: Setting, query: str) -> tuple[float, str, int] | None:
    filters = ",".join(
        [
            "conditionIds:{1000}",
            "priceCurrency:EUR",
            "itemLocationCountry:DE",
            "buyingOptions:{FIXED_PRICE}",
        ]
    )
    payload = await browse_search(settings, q=query, limit=50, filters=filters, sort="price")
    offers = parse_offers(payload)
    result = reference_from_offers(offers, query)
    if result is None:
        log.info("eBay: no relevant new offers for %r (%d parsed)", query, len(offers))
    return result


def median(values: list[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


# --------------------------------------------------------------------------
# source (milestone 5)
# --------------------------------------------------------------------------

CONDITION_IDS_NEW = "1000|1500"
CONDITION_IDS_USED = "3000|4000|5000|6000|7000"


def build_filters(query) -> str:
    filters = ["buyingOptions:{FIXED_PRICE|AUCTION}", "priceCurrency:EUR"]
    if query.condition == "new":
        filters.append(f"conditionIds:{{{CONDITION_IDS_NEW}}}")
    elif query.condition == "used":
        filters.append(f"conditionIds:{{{CONDITION_IDS_USED}}}")
    if query.min_price is not None or query.max_price is not None:
        low = f"{query.min_price:g}" if query.min_price is not None else ""
        high = f"{query.max_price:g}" if query.max_price is not None else ""
        filters.append(f"price:[{low}..{high}]")
    return ",".join(filters)


def _condition(item) -> str | None:
    from app.sources.parsing import parse_condition

    raw = str(item.get("condition") or "")
    mapped = parse_condition(raw)
    if mapped:
        return mapped
    try:
        condition_id = int(item.get("conditionId") or 0)
    except (TypeError, ValueError):
        return None
    if condition_id == 1000:
        return "new"
    if condition_id == 1500:
        return "new"
    if condition_id >= 2000:
        return "used"
    return None


def _money(value) -> float | None:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def parse_items(payload: dict) -> list[Listing]:
    listings: list[Listing] = []
    seen: set[str] = set()
    for item in payload.get("itemSummaries") or []:
        external_id = str(item.get("legacyItemId") or item.get("itemId") or "")
        if not external_id or external_id in seen:
            continue
        seen.add(external_id)
        title = str(item.get("title") or "").strip()
        url = str(item.get("itemWebUrl") or "")
        if not title or not url:
            continue

        auction = "AUCTION" in (item.get("buyingOptions") or [])
        price_block = item.get("currentBidPrice") if auction else item.get("price")
        price = _money((price_block or {}).get("value"))
        if price is None:
            continue
        currency = str((price_block or {}).get("currency") or "EUR")

        shipping_price = None
        shipping_options = item.get("shippingOptions") or []
        if shipping_options:
            shipping = shipping_options[0]
            if shipping.get("shippingCostType") != "CALCULATED":
                shipping_price = _money((shipping.get("shippingCost") or {}).get("value"))

        location = item.get("itemLocation") or {}
        located = " ".join(
            str(x) for x in (location.get("postalCode"), location.get("city"), location.get("country")) if x
        ).strip()
        country = str(location.get("country") or "")

        seller_block = item.get("seller") or {}
        feedback_percent = _money(seller_block.get("feedbackPercentage"))
        try:
            feedback_score = int(seller_block.get("feedbackScore") or 0)
        except (TypeError, ValueError):
            feedback_score = 0
        seller_name = str(seller_block.get("username") or "")

        image = str((item.get("image") or {}).get("imageUrl") or "")
        images = [image] if image else []
        for extra in item.get("additionalImages") or []:
            value = str(extra.get("imageUrl") or "")
            if value and value not in images:
                images.append(value)

        listings.append(
            Listing(
                source="ebay",
                external_id=external_id,
                url=url,
                title=title[:200],
                price=price,
                shipping_price=shipping_price,
                currency=currency,
                location=located or None,
                condition=_condition(item),
                description=None,
                image_url=image or None,
                images=images,
                seller=Seller(
                    id=seller_name or None,
                    name=seller_name or None,
                    rating_count=feedback_score,
                    rating_avg=feedback_percent,
                ),
                posted_at=None,
                extra={
                    "auction": auction,
                    "location_country": country,
                    "feedback_percent": feedback_percent,
                    "feedback_score": feedback_score,
                    "rest_item_id": str(item.get("itemId") or ""),
                    "buying_options": item.get("buyingOptions") or [],
                    "shipping_available": shipping_price is not None,
                    "card_text": title,
                },
            )
        )
    return listings


async def get_item(settings: Setting, item_id: str) -> dict:
    from urllib.parse import quote

    token = await get_token(settings)
    url = f"https://api.ebay.com/buy/browse/v1/item/{quote(item_id, safe='')}"
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE,
        "Accept-Language": "de-DE",
    }
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise SourceError(f"eBay: network error ({exc.__class__.__name__})") from exc
    if response.status_code == 404:
        raise SourceError("eBay: item not found")
    if response.status_code != 200:
        raise SourceError(f"eBay item request failed with HTTP {response.status_code}")
    return response.json()


class EbaySource(Source):
    name = "ebay"
    label = "eBay.de (API)"

    async def search(self, query) -> list[Listing]:
        from app.runtime import runtime

        setting = runtime.settings
        if not configured(setting):
            raise SourceError("eBay: add App ID and Cert ID in Settings first")
        payload = await browse_search(
            setting,
            q=query.query,
            limit=min(50, max(1, query.limit)),
            filters=build_filters(query),
            sort="newlyListed",
        )
        listings = parse_items(payload)
        log.info("eBay: %s listings for %r", len(listings), query.query)
        return listings

    async def fetch_details(self, listing: Listing) -> Listing:
        from dataclasses import replace

        from app.runtime import runtime

        rest_id = listing.extra.get("rest_item_id")
        if not rest_id:
            return listing
        item = await get_item(runtime.settings, str(rest_id))
        description = str(item.get("description") or "")
        if description:
            from selectolax.lexbor import LexborHTMLParser

            description = " ".join(
                LexborHTMLParser(description).text(separator="\n", strip=True).splitlines()
            )
        images = list(listing.images)
        for extra in item.get("additionalImages") or []:
            value = str(extra.get("imageUrl") or "")
            if value and value not in images:
                images.append(value)
        return replace(
            listing,
            description=description[:6000] or listing.description,
            images=images or listing.images,
            image_url=listing.image_url or (images[0] if images else None),
            extra={**listing.extra, "details_fetched": True},
        )
