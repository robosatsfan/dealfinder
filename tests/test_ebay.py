from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.sources.base import SearchQuery
from app.sources.ebay import EbaySource, build_filters, parse_items
from app.runtime import runtime

FIXTURES = Path(__file__).parent / "fixtures"


def payload() -> dict:
    return json.loads((FIXTURES / "ebay_search.json").read_text(encoding="utf-8"))


def test_build_filters():
    filters = build_filters(SearchQuery(query="x", condition="new", min_price=100, max_price=500))
    assert "buyingOptions:{FIXED_PRICE|AUCTION}" in filters
    assert "conditionIds:{1000|1500}" in filters
    assert "price:[100..500]" in filters
    assert "priceCurrency:EUR" in filters

    used = build_filters(SearchQuery(query="x", condition="used", max_price=300))
    assert "conditionIds:{3000|4000|5000|6000|7000}" in used
    assert "price:[..300]" in used


def test_parse_items_maps_fields_and_skips_junk():
    listings = parse_items(payload())
    assert len(listings) == 2
    by_id = {x.external_id: x for x in listings}

    fixed = by_id["111111111111"]
    assert fixed.price == 450.0
    assert fixed.shipping_price == 5.99
    assert fixed.condition == "new"
    assert fixed.location == "10115 Berlin DE"
    assert fixed.seller.id == "techdealer_de"
    assert fixed.seller.rating_avg == 99.5
    assert fixed.seller.rating_count == 1204
    assert len(fixed.images) == 2
    assert fixed.extra["rest_item_id"] == "v1|111111111111|0"
    assert fixed.extra["location_country"] == "DE"
    assert fixed.extra["auction"] is False

    auction = by_id["222222222222"]
    assert auction.price == 300.0
    assert auction.extra["auction"] is True
    assert auction.condition == "used"
    assert auction.extra["feedback_percent"] == 90.0
    assert auction.extra["location_country"] == "PL"


async def test_source_search_passes_filters(monkeypatch):
    runtime.update_settings(ebay_app_id="app", ebay_cert_id="cert")
    captured = {}

    async def fake_browse(settings, **kwargs):
        captured.update(kwargs)
        return payload()

    monkeypatch.setattr("app.sources.ebay.browse_search", fake_browse)
    source = EbaySource()
    listings = await source.search(SearchQuery(query="rtx 4070", max_price=500, condition="new", limit=20))
    assert len(listings) == 2
    assert captured["q"] == "rtx 4070"
    assert captured["limit"] == 20
    assert captured["sort"] == "newlyListed"
    assert "conditionIds:{1000|1500}" in captured["filters"]


async def test_source_requires_keys(monkeypatch):
    runtime.update_settings(ebay_app_id="", ebay_cert_id="")
    source = EbaySource()
    with pytest.raises(Exception) as excinfo:
        await source.search(SearchQuery(query="rtx 4070"))
    assert "App ID" in str(excinfo.value)


async def test_fetch_details_strips_html(monkeypatch):
    runtime.update_settings(ebay_app_id="app", ebay_cert_id="cert")
    listings = parse_items(payload())
    listing = listings[0]

    async def fake_item(settings, item_id):
        assert item_id == "v1|111111111111|0"
        return {
            "description": "<p>Sehr guter Zustand.</p><p>Rechnung dabei.</p>",
            "additionalImages": [{"imageUrl": "https://i.ebayimg.com/images/g/zzz/s-l500.jpg"}],
        }

    monkeypatch.setattr("app.sources.ebay.get_item", fake_item)
    detailed = await EbaySource().fetch_details(listing)
    assert "Sehr guter Zustand." in detailed.description
    assert "Rechnung dabei." in detailed.description
    assert len(detailed.images) == 3
    assert detailed.extra["details_fetched"] is True
