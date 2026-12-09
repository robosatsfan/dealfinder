"""Generic “watch a product URL” source.

The query field of a shop search holds one or more product URLs (whitespace or
comma separated). Each page is parsed for JSON-LD Product/Offer data first, then
OpenGraph/product meta, then microdata. Amazon.de has none of those, so it gets
a best-effort set of selectors (title, core price, landing image).

One request per URL per run; URLs are capped and private hosts are refused.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
from urllib.parse import urlparse

from selectolax.lexbor import LexborHTMLParser

from app.sources.base import Listing, SearchQuery, Seller, Source, SourceError
from app.sources.http import FetchError, get_http
from app.sources.parsing import parse_condition, parse_price

log = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s,;]+")
MAX_URLS = 5
AMAZON_HOSTS = ("www.amazon.de", "amazon.de")


def extract_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in URL_RE.findall(text or ""):
        url = match.rstrip(").,;\"'")
        if _public_host(url) and url not in urls:
            urls.append(url)
        if len(urls) >= MAX_URLS:
            break
    return urls


def _public_host(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.hostname or ""
    if not host or host in ("localhost", "0.0.0.0") or host.endswith(".local"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
    )


def _meta(tree: LexborHTMLParser, *names: str) -> str:
    for name in names:
        for attr in ("property", "name", "itemprop"):
            node = tree.css_first(f'meta[{attr}="{name}"]')
            if node is not None:
                value = (node.attributes.get("content") or "").strip()
                if value:
                    return value
    return ""


def _json_ld_nodes(tree: LexborHTMLParser) -> list[dict]:
    found: list[dict] = []

    def walk(value):
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            found.append(value)
            graph = value.get("@graph")
            if graph is not None:
                walk(graph)

    for script in tree.css('script[type="application/ld+json"]'):
        try:
            walk(json.loads(script.text()))
        except (ValueError, TypeError):
            continue
    return found


def _types(node: dict) -> str:
    value = node.get("@type")
    if isinstance(value, list):
        return " ".join(str(x) for x in value).lower()
    return str(value or "").lower()


def _product_node(tree: LexborHTMLParser) -> dict | None:
    for node in _json_ld_nodes(tree):
        if "product" in _types(node):
            return node
    return None


def _amount(value) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        amount = float(text.replace(".", "", text.count(".") > 1).replace(",", "."))
        return round(amount, 2) if amount > 0 else None
    except ValueError:
        return parse_price(text if "€" in text else f"{text} €")


def _offer_price(offers) -> tuple[float | None, str]:
    if isinstance(offers, list):
        prices = []
        for offer in offers:
            price, currency = _offer_price(offer)
            if price:
                prices.append((price, currency))
        return prices[0] if prices else (None, "EUR")
    if not isinstance(offers, dict):
        return None, "EUR"
    currency = str(offers.get("priceCurrency") or "EUR")
    for key in ("price", "lowPrice", "highPrice"):
        value = offers.get(key)
        if value is not None:
            price = _amount(value)
            if price is not None:
                return price, currency
    for key in ("priceSpecification", "offers"):
        nested = offers.get(key)
        if nested:
            price, nested_currency = _offer_price(nested)
            if price:
                return price, nested_currency or currency
    return None, currency


def _image(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for entry in value:
            out.extend(_image(entry))
        return out
    if isinstance(value, dict):
        url = value.get("url") or value.get("contentUrl")
        return [url] if url else []
    return []


def _amazon(tree: LexborHTMLParser) -> dict:
    title = tree.css_first("#productTitle")
    price_node = tree.css_first("#corePrice_feature_div .a-price .a-offscreen") or tree.css_first(
        "#corePrice_feature_div"
    )
    image = tree.css_first("#landingImage") or tree.css_first("img#landingImage")
    availability = tree.css_first("#availability")
    data = {
        "title": " ".join(title.text().split()) if title is not None else "",
        "price": _amount(price_node.text() if price_node is not None else ""),
        "images": [],
        "availability": " ".join(availability.text().split()) if availability is not None else None,
    }
    if image is not None:
        src = image.attributes.get("data-old-hires") or image.attributes.get("src") or ""
        if src:
            data["images"] = [src]
    return data


def parse_product(html: str, url: str) -> dict | None:
    tree = LexborHTMLParser(html)
    host = (urlparse(url).hostname or "").lower()

    product = _product_node(tree) or {}
    price = None
    currency = "EUR"
    if product:
        price, currency = _offer_price(product.get("offers"))
    if price is None:
        meta_price = _meta(tree, "product:price:amount", "og:price:amount")
        if meta_price:
            price = _amount(meta_price)
        currency = _meta(tree, "product:price:currency", "og:price:currency") or currency
    if price is None:
        node = tree.css_first('[itemprop="price"]')
        if node is not None:
            raw = node.attributes.get("content") or node.text()
            price = _amount(raw)

    amazon = {}
    if host in AMAZON_HOSTS:
        amazon = _amazon(tree)
        price = price if price is not None else amazon.get("price")

    title = (
        str(product.get("name") or "").strip()
        or _meta(tree, "og:title")
        or amazon.get("title")
        or (tree.css_first("title").text() if tree.css_first("title") else "")
    )
    if not title or price is None:
        return None

    description = str(product.get("description") or "").strip() or _meta(tree, "og:description", "description")
    images = _image(product.get("image")) or ([_meta(tree, "og:image")] if _meta(tree, "og:image") else [])
    if not images and amazon.get("images"):
        images = amazon["images"]

    condition = parse_condition(str(product.get("itemCondition") or ""))
    offer = product.get("offers") if isinstance(product.get("offers"), dict) else {}
    seller_name = ""
    if isinstance(offer, dict):
        seller = offer.get("seller")
        if isinstance(seller, dict):
            seller_name = str(seller.get("name") or "")
    brand = product.get("brand")
    if isinstance(brand, dict):
        brand = brand.get("name")
    merchant = seller_name or str(brand or "") or ("Amazon" if host in AMAZON_HOSTS else "")

    external = str(product.get("sku") or product.get("gtin13") or product.get("mpn") or "")
    if not external:
        external = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

    return {
        "external_id": external,
        "title": " ".join(title.split())[:200],
        "price": price,
        "currency": currency or "EUR",
        "description": description[:4000] or None,
        "images": [i for i in images if i][:8],
        "image_url": (images[0] if images else None),
        "condition": condition,
        "merchant": merchant,
        "availability": amazon.get("availability"),
    }


class GenericShopSource(Source):
    name = "shop"
    label = "Shop product URL"

    async def search(self, query: SearchQuery) -> list[Listing]:
        urls = extract_urls(query.query)
        if not urls:
            raise SourceError("Shop source: put one or more product URLs into the search query field")

        listings: list[Listing] = []
        errors: list[str] = []
        for url in urls:
            host = (urlparse(url).hostname or "").lower()
            allowed = tuple({host, host.removeprefix("www.") if host.startswith("www.") else "www." + host})
            try:
                html = await get_http().get(url, allowed_hosts=allowed, expect="text/html")
            except FetchError as exc:
                errors.append(f"{host}: {exc}")
                continue
            data = parse_product(html, url)
            if not data:
                errors.append(f"{host}: no product price found")
                continue
            listings.append(
                Listing(
                    source="shop",
                    external_id=data["external_id"],
                    url=url,
                    title=data["title"],
                    price=data["price"],
                    currency=data["currency"],
                    shipping_price=None,
                    condition=data["condition"],
                    description=data["description"],
                    image_url=data["image_url"],
                    images=data["images"],
                    seller=Seller(name=data["merchant"] or None, is_private=False),
                    extra={
                        "shop_url": url,
                        "merchant": data["merchant"],
                        "availability": data["availability"],
                        "shop_deal": True,
                        "shipping_available": True,
                    },
                )
            )

        if not listings:
            raise SourceError("Shop source: " + "; ".join(errors or ["nothing parsed"]))
        if errors:
            log.warning("Shop source partial failure: %s", "; ".join(errors))
        return listings
