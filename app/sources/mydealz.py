"""mydealz.de source: the public RSS feed, filtered locally.

The search page renders its results client-side, but the RSS feed is plain XML
with a `pepper:merchant` tag that already carries merchant and price. We filter
the feed by the search query in the pipeline, because the feed itself takes no
query parameter.

Deals are shop offers (new), so the seller is the merchant and the scam surface
is much smaller than on classifieds.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree

from selectolax.lexbor import LexborHTMLParser

from app.pipeline.normalize import fold, tokens
from app.sources.base import Listing, SearchQuery, Seller, Source, SourceError
from app.sources.http import FetchError, get_http
from app.sources.parsing import parse_price

log = logging.getLogger(__name__)

FEED_URL = "https://www.mydealz.de/rss/new"
ALLOWED_HOSTS = ("www.mydealz.de", "mydealz.de")
NS = {
    "media": "http://search.yahoo.com/mrss/",
    "pepper": "http://www.pepper.com/rss",
    "content": "http://purl.org/rss/1.0/modules/content/",
}
STOPWORDS = {"der", "die", "das", "und", "oder", "mit", "fuer", "fur", "the", "and", "for"}


def _clean_html(value: str | None) -> str:
    if not value:
        return ""
    tree = LexborHTMLParser(value)
    return " ".join(tree.text(separator=" ", strip=True).split())


def _matches_query(text: str, query: str) -> bool:
    query_tokens = [t for t in tokens(query) if len(t) > 1 and t not in STOPWORDS]
    if not query_tokens:
        return True
    haystack = tokens(text)
    joined = " ".join(haystack)
    for token in query_tokens:
        if any(ch.isdigit() for ch in token):
            if token not in joined:
                return False
    words = [t for t in query_tokens if not any(ch.isdigit() for ch in t)]
    if words:
        hits = sum(1 for word in words if word in haystack)
        return hits >= max(1, len(words) // 2)
    return True


def _price_from_item(item, description: str) -> float | None:
    merchant = item.find("pepper:merchant", NS)
    if merchant is not None:
        raw = merchant.attrib.get("price") or merchant.attrib.get("price_old")
        if raw:
            price = parse_price(raw.replace("€", " €"))
            if price is not None:
                return price
    match = re.search(r"<strong>\s*([\d.,]+)\s*€", description or "")
    if match:
        return parse_price(match.group(1) + " €")
    return None


def _merchant(item) -> str:
    node = item.find("pepper:merchant", NS)
    return (node.attrib.get("name") or "").strip() if node is not None else ""


def _pubdate(item) -> datetime | None:
    node = item.find("pubDate")
    if node is None or not node.text:
        return None
    try:
        parsed = parsedate_to_datetime(node.text.strip())
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _external_id(link: str) -> str:
    match = re.search(r"-(\d{4,})$", link.rstrip("/"))
    if match:
        return match.group(1)
    return hashlib.sha1(link.encode("utf-8")).hexdigest()[:16]


def parse_feed(xml_text: str, query: str = "", limit: int = 40) -> list[Listing]:
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        raise SourceError(f"mydealz: invalid RSS ({exc})") from exc

    listings: list[Listing] = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        title = (item.findtext("title") or "").strip()
        if not link or not title:
            continue
        description_raw = item.findtext("description") or ""
        description = _clean_html(description_raw)
        if query and not _matches_query(f"{title} {description}", query):
            continue
        price = _price_from_item(item, description_raw)
        if price is None:
            continue

        image = ""
        media = item.find("media:content", NS)
        if media is not None:
            image = media.attrib.get("url") or ""
        if not image:
            thumb = item.find("media:thumbnail", NS)
            if thumb is not None:
                image = thumb.attrib.get("url") or ""

        merchant = _merchant(item)
        listings.append(
            Listing(
                source="mydealz",
                external_id=_external_id(link),
                url=link,
                title=title[:200],
                price=price,
                currency="EUR",
                location=None,
                condition="new",
                description=description[:4000] or None,
                image_url=image or None,
                images=[image] if image else [],
                seller=Seller(name=merchant or None, is_private=False),
                posted_at=_pubdate(item),
                extra={
                    "merchant": merchant,
                    "shop_deal": True,
                    "shipping_available": True,
                    "card_text": description[:1200],
                },
            )
        )
        if len(listings) >= limit:
            break
    return listings


class MydealzSource(Source):
    name = "mydealz"
    label = "mydealz.de"

    async def search(self, query: SearchQuery) -> list[Listing]:
        try:
            xml_text = await get_http().get(FEED_URL, allowed_hosts=ALLOWED_HOSTS, expect="xml")
        except FetchError as exc:
            raise SourceError(f"mydealz: {exc}") from exc
        listings = parse_feed(xml_text, query=query.query, limit=query.limit)
        log.info("mydealz: %s matching deals for %r", len(listings), query.query)
        return listings
