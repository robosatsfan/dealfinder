from __future__ import annotations

from datetime import datetime, timezone

from app.pipeline.normalize import (
    description_hash,
    fold,
    keyword_present,
    product_key,
    tokens,
)
from app.sources.parsing import (
    parse_condition,
    parse_german_date,
    parse_price,
    parse_shipping_price,
    parse_since_date,
    short_location,
)


def test_parse_price_german_formats():
    assert parse_price("1.150 € VB") == 1150.0
    assert parse_price("1.234,56 €") == 1234.56
    assert parse_price("80 €") == 80.0
    assert parse_price("12,50 €") == 12.5
    assert parse_price("€ 1.200") == 1200.0
    assert parse_price("Zu verschenken") == 0.0
    assert parse_price("VB") is None
    assert parse_price("") is None
    assert parse_price(None) is None


def test_parse_shipping_price():
    assert parse_shipping_price("+ Versand ab 2,49 €") == 2.49
    assert parse_shipping_price("Versand 4,99 EUR") == 4.99
    assert parse_shipping_price("Nur Abholung") is None


def test_parse_german_date():
    ref = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    today = parse_german_date("Heute, 08:34", now=ref)
    assert today is not None and today.hour == 7  # 08:34 Berlin == 07:34 UTC
    yesterday = parse_german_date("Gestern, 14:00", now=ref)
    assert yesterday is not None and yesterday.day == 8
    fixed = parse_german_date("09.12.2026")
    from app.util import as_local

    assert fixed is not None and as_local(fixed).date().isoformat() == "2026-12-09"
    assert parse_german_date("") is None


def test_parse_since_date():
    assert parse_since_date("Aktiv seit 03.06.2025") == "2025-06-03"
    assert parse_since_date("nonsense") is None


def test_condition_and_location():
    assert parse_condition("Neu") == "new"
    assert parse_condition("Gebraucht") == "used"
    assert parse_condition("Neuwertig") == "used"
    assert parse_condition("") is None
    assert short_location("50389 Nordrhein-Westfalen - Wesseling") == "50389 Wesseling"
    assert short_location("Berlin") == "Berlin"


def test_fold_and_tokens():
    assert fold("GeForce RTX 4070 – Neu & ungeöffnet!") == "geforce rtx 4070 neu ungeoeffnet"
    assert tokens("ÄÖÜ ß") == ["aeoeue", "ss"]


def test_product_key_drops_noise():
    key = product_key("Gigabyte GeForce RTX 4070 Windforce OC 12G – Neu & ungeöffnet")
    assert key == "gigabyte geforce rtx 4070 windforce oc"
    assert product_key("neu") is None


def test_description_hash_ignores_short_text():
    assert description_hash("kurz") is None
    long_text = "Ich verkaufe eine Grafikkarte. " * 10
    assert description_hash(long_text) == description_hash(long_text + "  \n")
    assert description_hash(long_text) != description_hash(long_text + " Defekt.")


def test_keyword_present_word_boundaries():
    text = fold("Gaming PC mit RTX 4070, aktiv genutzt")
    assert keyword_present(text, ["4070"]) == "4070"
    assert keyword_present(text, ["ti"]) is None  # must not match "aktiv"
    assert keyword_present(text, ["aktiv"]) == "aktiv"
