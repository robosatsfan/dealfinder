from __future__ import annotations

from pathlib import Path

from app.sources.mydealz import _matches_query, parse_feed

FIXTURE = Path(__file__).parent / "fixtures" / "mydealz_rss.xml"


def load() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parse_feed_maps_fields():
    listings = parse_feed(load())
    assert len(listings) == 3
    first = listings[0]
    assert first.source == "mydealz"
    assert first.title.startswith("schleich FARM WORLD")
    assert first.price == 24.99
    assert first.condition == "new"
    assert first.seller.name == "Amazon"
    assert first.images and first.images[0].startswith("https://static.mydealz.de/")
    assert first.url.startswith("https://www.mydealz.de/deals/")
    assert first.external_id.isdigit()
    assert first.posted_at is not None
    assert first.extra["merchant"] == "Amazon"


def test_parse_feed_filters_by_query():
    assert len(parse_feed(load(), query="schleich holzbauernhof")) == 1
    assert len(parse_feed(load(), query="rtx 4070")) == 0
    assert len(parse_feed(load(), query="")) == 3


def test_matches_query_requires_model_number():
    text = "Grafikkarte ASUS RTX 4070 Super für 599 Euro"
    assert _matches_query(text, "rtx 4070")
    assert not _matches_query(text, "rtx 4080")
    assert _matches_query(text, "grafikkarte")
    assert _matches_query("", "")
