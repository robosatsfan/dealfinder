"""Fixture-based parser tests for Kleinanzeigen.

The fixtures are real pages saved on 2026-12-09. If the site changes its markup
these tests fail first, which is the point.
"""

from __future__ import annotations

from pathlib import Path

from app.sources.base import SearchQuery
from app.sources.kleinanzeigen import (
    build_search_url,
    parse_detail_page,
    parse_search_page,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_build_search_url_defaults():
    url = build_search_url(SearchQuery(query="rtx 4070"))
    assert url.startswith("https://www.kleinanzeigen.de/s-suchanfrage.html?")
    assert "keywords=rtx+4070" in url
    assert "sortingField=SORTING_DATE" in url
    assert "locationStr" not in url


def test_build_search_url_with_location_and_price():
    url = build_search_url(
        SearchQuery(query="thinkpad", plz="10115", radius_km=20, min_price=100, max_price=450.5)
    )
    assert "locationStr=10115" in url
    assert "radius=20" in url
    assert "minPrice=100" in url
    assert "maxPrice=450.5" in url


def test_parse_search_page_fields():
    listings = parse_search_page(load("kleinanzeigen_search.html"))
    assert len(listings) == 3
    by_id = {x.external_id: x for x in listings}

    first = by_id["3581499410"]
    assert first.source == "kleinanzeigen"
    assert first.price == 1150.0
    assert first.title.startswith("Gigabyte GeForce RTX 4070")
    assert first.url.startswith("https://www.kleinanzeigen.de/s-anzeige/")
    assert first.location == "50389 Wesseling"
    assert first.seller is None  # private seller is only known from the detail page
    assert first.images and first.images[0].startswith("https://img.kleinanzeigen.de/")
    assert first.extra["shipping_available"] is True
    # "Heute, 08:34" in Berlin == 07:34 UTC
    assert first.posted_at is not None and first.posted_at.hour == 7

    pro = by_id["3593749441"]
    assert pro.seller is not None
    assert pro.seller.is_private is False
    assert "Kaya" in (pro.seller.name or "")

    third = by_id["3579908678"]
    assert third.price == 1425.0
    assert third.location == "82281 Egenhofen"
    # The struck-through old price must not win over the actual price.
    assert third.price != 1500.0


def test_parse_search_page_ignores_offsite_links():
    html = """
    <html><body>
      <article data-adid="1" data-href="https://evil.example/s-anzeige/x/1">
        <h3><a>Evil</a></h3><p class="text-title3">10 €</p>
      </article>
      <article data-adid="2" data-href="/s-anzeige/ok/2">
        <h3><a>Fine</a></h3><p class="text-title3">20 €</p>
      </article>
    </body></html>
    """
    listings = parse_search_page(html)
    assert [x.external_id for x in listings] == ["2"]


def test_parse_detail_page():
    detail = parse_detail_page(load("kleinanzeigen_detail.html"))
    assert detail["title"].startswith("Gigabyte GeForce RTX 4070")
    assert detail["price"] == 1150.0
    assert detail["shipping_price"] == 2.49
    assert detail["condition"] == "new"
    assert detail["location"] == "50389 Wesseling"
    assert detail["ad_id"] == "3581499410"
    assert len(detail["images"]) >= 2
    assert detail["seller"] is not None
    assert detail["seller"].id == "151947356"
    assert detail["seller"].name == "NK"
    assert detail["seller"].is_private is True
    assert detail["seller"].since == "2025-06-03"
    assert detail["description"].startswith("Ich verkaufe hier eine Gigabyte")
    assert " \n" not in detail["description"]
