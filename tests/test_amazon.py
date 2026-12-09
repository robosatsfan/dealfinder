from __future__ import annotations

from pathlib import Path

from app.pipeline.normalize import matches_product
from app.sources.amazon import (
    build_search_url,
    parse_search_page,
    reference_from_offers,
)

FIXTURE = Path(__file__).parent / "fixtures" / "amazon_search.html"


def load() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_build_search_url():
    url = build_search_url("rtx 4070 super")
    assert url.startswith("https://www.amazon.de/s?k=rtx+4070+super")
    assert "language=de_DE" in url


def test_parse_offers():
    offers = parse_search_page(load())
    assert len(offers) == 5
    # Every offer has a real price and an amazon.de product URL.
    assert all(o.asin for o in offers)
    assert all(o.price > 0 for o in offers)
    assert [o.price for o in offers] == [1498.0, 2080.0, 1499.99, 1796.41, 2124.67]
    assert all(o.url.startswith("https://www.amazon.de/") for o in offers)
    assert all("/dp/" in o.url for o in offers)
    assert not any(o.sponsored for o in offers)


def test_reference_filters_same_model():
    offers = parse_search_page(load())
    assert reference_from_offers(offers, "rtx 4070 super") == (
        2080.0,
        offers[1].title,
        2,
    )
    assert reference_from_offers(offers, "rtx 4070") == (1498.0, offers[0].title, 2)
    assert reference_from_offers(offers, "thinkpad t480") is None


def test_matches_product_rejects_other_models():
    assert matches_product("ASUS Dual RTX 4070 SUPER OC 12GB", "rtx 4070 super")
    assert not matches_product("Zotac RTX 4070 Ti Super 16GB", "rtx 4070 super")
    assert not matches_product("Gigabyte RTX 4070 Windforce", "rtx 4070 super")
    assert matches_product("Gigabyte RTX 4070 Windforce 12GB", "rtx 4070")
    assert matches_product("Lenovo ThinkPad T480 i5-8350U", "thinkpad t480")
    assert not matches_product("Lenovo ThinkPad T480s i5-8350U", "thinkpad t480")
