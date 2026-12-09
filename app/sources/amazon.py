"""Amazon.de search parsing, used only for a best-effort “new price” reference.

One request per search query per week (cached), no product pages, no login.
Amazon may serve a captcha or a consent page; that is treated as a normal
provider failure and the pipeline falls back to eBay or the price median.

The fixture in tests/fixtures/amazon_search.html is a real page saved on
2026-12-09.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urljoin

from selectolax.lexbor import LexborHTMLParser

from app.pipeline.normalize import fold, matches_product, tokens
from app.sources.base import SourceError
from app.sources.http import FetchError, get_http

log = logging.getLogger(__name__)

BASE = "https://www.amazon.de"
ALLOWED_HOSTS = ("www.amazon.de", "amazon.de")
MIN_SAMPLES = 2


@dataclass
class AmazonOffer:
    asin: str
    title: str
    price: float
    url: str
    sponsored: bool = False


def build_search_url(query: str) -> str:
    return f"{BASE}/s?k={quote_plus(query)}&language=de_DE"


def _price(node) -> float | None:
    whole = node.css_first("span.a-price-whole")
    fraction = node.css_first("span.a-price-fraction")
    if whole is not None:
        raw_whole = "".join(ch for ch in whole.text() if ch.isdigit())
        raw_fraction = "".join(ch for ch in (fraction.text() if fraction else "") if ch.isdigit())
        if raw_whole:
            try:
                return float(int(raw_whole)) + (int(raw_fraction or 0) / 100)
            except ValueError:
                return None
    offscreen = node.css_first("span.a-offscreen")
    if offscreen is not None:
        from app.sources.parsing import parse_price

        return parse_price(offscreen.text())
    return None


def parse_search_page(html: str) -> list[AmazonOffer]:
    tree = LexborHTMLParser(html)
    offers: list[AmazonOffer] = []
    for node in tree.css('div[data-component-type="s-search-result"]'):
        title_node = node.css_first("h2")
        if title_node is None:
            continue
        title = " ".join(title_node.text().split())
        if not title:
            continue
        price = _price(node)
        if not price:
            continue
        href = ""
        for link in node.css("a[href]"):
            value = link.attributes.get("href") or ""
            if "/dp/" in value:
                href = value
                break
        if not href:
            continue
        url = urljoin(BASE + "/", href.split("?")[0])
        if "amazon.de" not in url:
            continue
        sponsored = "Gesponsert" in node.text() or "Sponsored" in node.text()
        offers.append(
            AmazonOffer(
                asin=node.attributes.get("data-asin") or "",
                title=title,
                price=price,
                url=url,
                sponsored=sponsored,
            )
        )
    return offers


def reference_from_offers(offers: list[AmazonOffer], query: str) -> tuple[float, str, int] | None:
    """Low-ish quartile of matching new offers: “you can get it new for about …”."""
    relevant = [o for o in offers if matches_product(o.title, query)]
    if len(relevant) < MIN_SAMPLES:
        return None
    prices = sorted(o.price for o in relevant)
    index = int((len(prices) - 1) * 0.25)
    price = prices[index]
    return round(price, 2), relevant[0].title[:200], len(prices)


def _looks_blocked(html: str) -> bool:
    lowered = html.lower()
    return (
        "captcha" in lowered
        or "geben sie die zeichen" in lowered
        or "automated access" in lowered
        or "zugriff verweigert" in lowered
    ) and "s-search-result" not in lowered


async def fetch_offers(query: str) -> list[AmazonOffer]:
    url = build_search_url(query)
    try:
        html = await get_http().get(url, allowed_hosts=ALLOWED_HOSTS, expect="text/html")
    except FetchError as exc:
        raise SourceError(f"Amazon: {exc}") from exc
    if _looks_blocked(html):
        raise SourceError("Amazon served a captcha/consent page")
    offers = parse_search_page(html)
    if not offers:
        raise SourceError("Amazon returned no parseable results")
    return offers


async def reference_prices(query: str) -> tuple[float, str, int] | None:
    offers = await fetch_offers(query)
    result = reference_from_offers(offers, query)
    if result is None:
        log.info("Amazon: no relevant offers for %r (%d parsed)", query, len(offers))
    return result
