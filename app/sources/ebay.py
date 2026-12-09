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
from app.sources.base import SourceError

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


class EbaySource:
    """Full eBay search source (milestone 5). Reference lookup is above."""

    name = "ebay"
    label = "eBay.de (API)"

    async def search(self, query):
        from app.sources.base import SourceError

        raise SourceError("The eBay source arrives in milestone 5; the API client already works for reference prices.")
