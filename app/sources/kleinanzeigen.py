"""Kleinanzeigen.de source.

Search results are plain server-rendered HTML: one `<article data-adid=…>` per
listing, with a JSON-LD ImageObject for title, teaser and image. Detail pages are
only fetched for listings that survived the cheap filters.

The parsing approach (article/data-adid, data-href, location icon) follows
Homura3/kleinanzeigen-telegram-bot (MIT), updated for the 2025/26 Tailwind
layout; see NOTICE.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.sources.base import Listing, SearchQuery, Seller, Source, SourceError
from app.sources.http import FetchError, get_http
from app.sources.parsing import (
    parse_condition,
    parse_german_date,
    parse_price,
    parse_shipping_price,
    short_location,
)

log = logging.getLogger(__name__)

BASE = "https://www.kleinanzeigen.de"
ALLOWED_HOSTS = ("www.kleinanzeigen.de", "kleinanzeigen.de")
MAX_LISTINGS = 40

PRICE_CLASS_HINTS = ("text-title3", "ad-price")
SKIP_PRICE_CLASSES = ("line-through", "text-bodyRegular")


def build_search_url(query: SearchQuery) -> str:
    """Canonical search URL. `locationStr` accepts a postal code and resolves
    server-side to a location id (see tests for the observed redirect)."""
    params: list[tuple[str, str]] = []
    if query.query:
        params.append(("keywords", query.query))
    if query.plz:
        params.append(("locationStr", query.plz))
        if query.radius_km:
            params.append(("radius", str(max(0, min(200, query.radius_km)))))
    if query.min_price is not None:
        params.append(("minPrice", f"{query.min_price:g}"))
    if query.max_price is not None:
        params.append(("maxPrice", f"{query.max_price:g}"))
    # Condition is filtered in the pipeline: the HTML URL param for it is not
    # stable and sending a wrong one would silently bias every search.
    params.append(("sortingField", "SORTING_DATE"))
    return f"{BASE}/s-suchanfrage.html?{urlencode(params)}"


def _safe_url(href: str | None) -> str | None:
    if not href:
        return None
    url = urljoin(BASE + "/", href)
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        return None
    return url.split("#", 1)[0]


def _json_ld(article: HTMLParser):
    node = article.css_first('script[type="application/ld+json"]')
    if node is None:
        return {}
    try:
        data = json.loads(node.text())
    except (ValueError, TypeError):
        return {}
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), {})
    return data if isinstance(data, dict) else {}


def _text(node) -> str:
    if node is None:
        return ""
    return " ".join(node.text(separator=" ", strip=True).split())


def _extract_price(article: HTMLParser) -> tuple[float | None, str]:
    # Old layout first: an explicit ad-price element.
    node = article.css_first("p.ad-price") or article.css_first("[class*='ad-price']")
    if node is not None:
        raw = _text(node)
        price = parse_price(raw)
        if price is not None:
            return price, raw

    # New layout: price paragraphs use text-title3; the struck-through old
    # price and the description use other classes.
    for node in article.css("p"):
        classes = node.attributes.get("class") or ""
        if any(skip in classes for skip in SKIP_PRICE_CLASSES):
            continue
        if not any(hint in classes for hint in PRICE_CLASS_HINTS):
            continue
        raw = _text(node)
        price = parse_price(raw)
        if price is not None:
            return price, raw

    # Last resort: first price-looking paragraph, skipping descriptions.
    for node in article.css("p"):
        classes = node.attributes.get("class") or ""
        if "line-through" in classes or "text-bodyRegular" in classes:
            continue
        price = parse_price(_text(node))
        if price is not None:
            return price, _text(node)
    return None, ""


def _extract_location(article: HTMLParser) -> str | None:
    icon = article.css_first('svg[data-title="locationOutline"]')
    if icon is not None and icon.parent is not None:
        value = _text(icon.parent)
        if value:
            return short_location(value)
    match = re.search(r"\b\d{5}\s+[A-ZÄÖÜ][\wÄÖÜäöüß.\- ]{2,50}", article.text(separator=" ", strip=True))
    return short_location(match.group(0)) if match else None


def _extract_posted(article: HTMLParser) -> datetime | None:
    for node in article.css("span, time"):
        value = _text(node)
        if not value or len(value) > 40:
            continue
        if re.search(r"(heute|gestern|\d{1,2}\.\d{1,2}\.)", value, re.IGNORECASE):
            parsed = parse_german_date(value)
            if parsed:
                return parsed
    return None


def parse_search_page(html: str) -> list[Listing]:
    tree = HTMLParser(html)
    listings: list[Listing] = []
    seen: set[str] = set()
    for article in tree.css("article[data-adid]"):
        ad_id = (article.attributes.get("data-adid") or "").strip()
        if not ad_id or ad_id in seen:
            continue
        seen.add(ad_id)
        ld = _json_ld(article)
        href = article.attributes.get("data-href")
        if not href:
            link = article.css_first("a[href*='/s-anzeige/']")
            href = link.attributes.get("href") if link is not None else None
        url = _safe_url(href)
        if url is None:
            continue

        title = str(ld.get("title") or "").strip()
        if not title:
            node = article.css_first("h3 a") or article.css_first("h2 a") or article.css_first("h3") or article.css_first("h2")
            title = _text(node)
        if not title:
            continue

        text = article.text(separator=" ", strip=True)
        price, _raw_price = _extract_price(article)

        image = str(ld.get("contentUrl") or "").strip()
        if not image:
            img = article.css_first("img[src]")
            image = (img.attributes.get("src") or "").strip() if img is not None else ""

        seller = None
        shop = article.css_first("a[href^='/pro/']")
        if shop is not None:
            name = " ".join(
                _text(link) for link in article.css("a[href^='/pro/']") if len(_text(link)) > 3
            ).strip()
            if not name:
                name = (_text(shop.attributes.get("title") or "")).removeprefix("Zum shop ").strip()
            seller = Seller(
                id=(shop.attributes.get("href") or "").strip("/").replace("/", ":"),
                name=name or None,
                is_private=False,
            )

        listings.append(
            Listing(
                source="kleinanzeigen",
                external_id=ad_id,
                url=url,
                title=title[:200],
                price=price,
                location=_extract_location(article),
                description=str(ld.get("description") or "")[:4000] or None,
                image_url=image or None,
                images=[image] if image else [],
                seller=seller,
                posted_at=_extract_posted(article),
                extra={
                    "shipping_available": "Versand möglich" in text,
                    "pickup_only": "Nur Abholung" in text,
                    "card_text": text[:1200],
                },
            )
        )
        if len(listings) >= MAX_LISTINGS:
            break
    return listings


def _detail_seller(tree: HTMLParser) -> Seller | None:
    box = tree.css_first("#viewad-profile-box") or tree.css_first("#viewad-contact")
    if box is None:
        return None
    text = _text(box)
    if not text:
        return None

    seller_id = None
    name = ""
    for link in box.css('a[href*="userId="]'):
        href = link.attributes.get("href") or ""
        query = parse_qs(urlparse(href).query)
        if query.get("userId"):
            seller_id = query["userId"][0]
        label = _text(link)
        # The avatar badge is a single letter; the profile link is the name.
        if label and len(label) > len(name):
            name = label

    since = None
    match = re.search(r"Aktiv seit\s+(\d{1,2}\.\d{1,2}\.\d{2,4})", text)
    if match:
        from app.sources.parsing import parse_since_date

        since = parse_since_date(match.group(1))

    return Seller(
        id=seller_id,
        name=name or None,
        since=since,
        is_private="Privater Nutzer" in text or "privater Nutzer" in text,
        rating_count=None,
        extra={"profile_text": text[:400]},
    )


def parse_detail_page(html: str) -> dict:
    tree = HTMLParser(html)
    title = _text(tree.css_first("#viewad-title"))
    price_text = _text(tree.css_first("#viewad-price"))
    shipping_text = _text(tree.css_first(".boxedarticle--details--shipping"))
    description_node = tree.css_first("#viewad-description-text")
    description = ""
    if description_node is not None:
        description = "\n".join(
            line.strip() for line in description_node.text(separator="\n").splitlines() if line.strip()
        )

    images: list[str] = []
    for img in tree.css("#viewad-lightbox-thumbnail-list img[data-imgsrc]"):
        src = (img.attributes.get("data-imgsrc") or "").strip()
        if src and src not in images:
            images.append(src)
    if not images:
        for img in tree.css("#viewad-images img[src], .galleryimage-element img[src]"):
            src = (img.attributes.get("src") or "").strip()
            if src and src not in images:
                images.append(src)

    condition = None
    for item in tree.css("li.addetailslist--detail"):
        text = _text(item)
        if text.lower().startswith("zustand"):
            value = _text(item.css_first(".addetailslist--detail--value"))
            condition = parse_condition(value or text)

    poster = _extract_posted(tree.css_first("#viewad-extra-info") or tree)
    locality = _text(tree.css_first("#viewad-locality"))
    ad_id = ""
    id_box = tree.css_first("#viewad-ad-id-box")
    if id_box is not None:
        match = re.search(r"\b(\d{6,})\b", _text(id_box))
        ad_id = match.group(1) if match else ""

    return {
        "title": title,
        "price": parse_price(price_text),
        "shipping_price": parse_shipping_price(shipping_text),
        "shipping_text": shipping_text,
        "description": description or None,
        "images": images,
        "image_url": images[0] if images else None,
        "condition": condition,
        "location": short_location(locality),
        "posted_at": poster,
        "seller": _detail_seller(tree),
        "buyer_protection": "Sicher bezahlen" in html or "sicher bezahlen" in html,
        "ad_id": ad_id,
    }


class KleinanzeigenSource(Source):
    name = "kleinanzeigen"
    label = "Kleinanzeigen.de"

    async def search(self, query: SearchQuery) -> list[Listing]:
        url = build_search_url(query)
        html = await get_http().get(url, allowed_hosts=ALLOWED_HOSTS, expect="text/html")
        listings = parse_search_page(html)
        log.info("Kleinanzeigen: %s listings for %r", len(listings), query.query)
        return listings

    async def fetch_details(self, listing: Listing) -> Listing:
        try:
            html = await get_http().get(listing.url, allowed_hosts=ALLOWED_HOSTS, expect="text/html")
        except FetchError as exc:
            raise SourceError(f"Detail page failed: {exc}") from exc
        detail = parse_detail_page(html)
        if not detail.get("title"):
            raise SourceError("Detail page looked empty (layout change or removed listing)")
        seller = detail.get("seller") or listing.seller
        return replace(
            listing,
            title=detail["title"][:200] or listing.title,
            price=detail["price"] if detail["price"] is not None else listing.price,
            shipping_price=detail.get("shipping_price"),
            description=(detail.get("description") or listing.description),
            images=detail.get("images") or listing.images,
            image_url=detail.get("image_url") or listing.image_url,
            condition=detail.get("condition") or listing.condition,
            location=detail.get("location") or listing.location,
            posted_at=detail.get("posted_at") or listing.posted_at,
            seller=seller,
            extra={
                **listing.extra,
                "details_fetched": True,
                "buyer_protection": detail.get("buyer_protection", False),
                "shipping_available": bool(detail.get("shipping_price")) or "Versand" in (detail.get("shipping_text") or ""),
                "shipping_text": detail.get("shipping_text") or "",
            },
        )
