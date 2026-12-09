from __future__ import annotations

from pathlib import Path

import pytest

from app.sources.base import SearchQuery
from app.sources.shop_generic import GenericShopSource, extract_urls, parse_product

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_extract_urls():
    text = "https://shop.example/product/1, https://shop.example/product/2). https://shop.example/product/1"
    assert extract_urls(text) == [
        "https://shop.example/product/1",
        "https://shop.example/product/2",
    ]
    assert extract_urls("no url here") == []
    # Private/loopback targets are refused (SSRF guard).
    assert extract_urls("http://127.0.0.1:8000/admin") == []
    assert extract_urls("http://192.168.1.1/router") == []
    assert extract_urls("http://localhost/x") == []


def test_parse_json_ld_product():
    data = parse_product(load("shop_product.html"), "https://example-shop.de/wh1000xm5")
    assert data is not None
    assert data["title"] == "Sony WH-1000XM5 Kopfhörer"
    assert data["price"] == 329.0
    assert data["currency"] == "EUR"
    assert data["condition"] == "new"
    assert data["merchant"] == "Example Shop"
    assert len(data["images"]) == 2
    assert data["external_id"] == "WH1000XM5B"


def test_parse_open_graph_fallback():
    data = parse_product(load("shop_product_og.html"), "https://example-shop.de/powercore")
    assert data is not None
    assert data["title"] == "Anker PowerCore 20000"
    assert data["price"] == 39.99
    assert data["image_url"] == "https://cdn.example-shop.de/img/powercore.jpg"
    assert data["description"].startswith("Powerbank")


def test_parse_amazon_product():
    data = parse_product(
        load("amazon_product.html"),
        "https://www.amazon.de/dp/B0BZDYZ4V5",
    )
    assert data is not None
    assert data["title"].startswith("GIGABYTE GeForce RTX 4070")
    assert data["price"] == 1796.41
    assert data["image_url"].startswith("https://m.media-amazon.com/")
    assert data["availability"] == "Nur noch 4 auf Lager"


def test_no_price_returns_none():
    assert parse_product("<html><body><h1>Nichts</h1></body></html>", "https://example.org/x") is None


async def test_source_reports_missing_urls():
    with pytest.raises(Exception) as excinfo:
        await GenericShopSource().search(SearchQuery(query="rtx 4070"))
    assert "product URLs" in str(excinfo.value)
