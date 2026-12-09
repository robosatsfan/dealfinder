from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.db.models import PriceHistory, ReferenceCache, SourceHealth
from app.pipeline.reference_price import (
    cache_key,
    price_medians,
    record_price,
    resolve_reference,
)
from app.runtime import runtime
from app.sources.base import SourceError


def result():
    return SimpleNamespace(reference_memo={}, reference_lookups=0)


def add_prices(session, prices, condition=None, product_key="rtx 4070"):
    now = datetime.now(timezone.utc)
    for index, price in enumerate(prices):
        session.add(
            PriceHistory(
                product_key=product_key,
                source="kleinanzeigen",
                condition=condition,
                price=price,
                observed_at=now - timedelta(hours=index),
            )
        )
    session.commit()


def enable_providers(**kw):
    runtime.update_settings(
        reference_lookup_enabled=True,
        ebay_app_id="app-id",
        ebay_cert_id="cert-id",
        **kw,
    )


def test_medians_need_four_samples(session):
    add_prices(session, [100, 200, 300], condition="used")
    ctx = price_medians(session, "rtx 4070")
    assert ctx.reference is None and ctx.source == "none"

    add_prices(session, [400], condition="used")
    ctx = price_medians(session, "rtx 4070")
    assert ctx.reference == 250.0
    assert ctx.median == 250.0
    assert ctx.source == "median_used"


def test_new_median_wins_over_used(session):
    add_prices(session, [600, 620, 640, 660], condition="new")
    add_prices(session, [300, 320, 340, 360], condition="used")
    ctx = price_medians(session, "rtx 4070")
    # The used median is the market reference; the new median is the ceiling.
    assert ctx.reference == 330.0
    assert ctx.median == 330.0
    assert ctx.median_new == 630.0
    assert ctx.new_price == 630.0
    assert ctx.source == "median_used"


def test_record_price_keeps_condition(session):
    record_price(session, "rtx 4070", 500, "kleinanzeigen", condition="new")
    session.commit()
    row = session.exec(select(PriceHistory)).one()
    assert row.condition == "new" and row.price == 500


async def test_lookup_disabled_uses_median(session):
    runtime.update_settings(reference_lookup_enabled=False, ebay_app_id="", ebay_cert_id="")
    add_prices(session, [100, 200, 300, 400], condition="used")
    ctx = await resolve_reference(
        session, search_text="rtx 4070", product_key="rtx 4070", current_price=150, result=result()
    )
    assert ctx.source == "median_used"
    assert ctx.reference == 250.0


async def test_reference_cache_hit(session, monkeypatch):
    runtime.update_settings(reference_lookup_enabled=True)
    key = cache_key("rtx 4070")
    session.add(
        ReferenceCache(
            key=key,
            price=480.0,
            source="ebay",
            product_name="RTX 4070",
            samples=12,
            fetched_at=datetime.now(timezone.utc),
        )
    )
    session.commit()

    async def boom(*args, **kwargs):
        raise AssertionError("provider must not be called on a cache hit")

    monkeypatch.setattr("app.sources.ebay.reference_prices", boom)
    monkeypatch.setattr("app.sources.amazon.reference_prices", boom)
    ctx = await resolve_reference(
        session, search_text="rtx 4070", product_key="rtx 4070", current_price=400, result=result()
    )
    assert ctx.reference == 480.0 and ctx.source == "ebay"


async def test_ebay_chain_and_cache_write(session, monkeypatch):
    enable_providers()

    async def ebay(setting, query):
        assert setting.ebay_app_id == "app-id"
        return 550.0, "RTX 4070 new", 9

    async def amazon(query):
        raise AssertionError("Amazon must not be called when eBay works")

    monkeypatch.setattr("app.sources.ebay.reference_prices", ebay)
    monkeypatch.setattr("app.sources.amazon.reference_prices", amazon)

    res = result()
    ctx = await resolve_reference(session, search_text='rtx 4070', product_key='rtx 4070', current_price=400, result=res)
    assert ctx.reference == 550.0 and ctx.source == "ebay" and ctx.new_price == 550.0
    assert res.reference_lookups == 1

    session.expire_all()
    cached = session.get(ReferenceCache, cache_key("rtx 4070"))
    assert cached is not None
    assert cached.price == 550.0 and cached.samples == 9
    assert session.get(SourceHealth, "ebay-ref").consecutive_failures == 0


async def test_falls_back_to_amazon_and_cools_down_ebay(session, monkeypatch):
    enable_providers()

    async def ebay(setting, query):
        raise SourceError("eBay rejected the API keys — check App ID and Cert ID")

    async def amazon(query):
        return 460.0, "RTX 4070", 7

    monkeypatch.setattr("app.sources.ebay.reference_prices", ebay)
    monkeypatch.setattr("app.sources.amazon.reference_prices", amazon)

    ctx = await resolve_reference(session, search_text='rtx 4070', product_key='rtx 4070', current_price=400, result=result())
    assert ctx.source == "amazon" and ctx.reference == 460.0

    health = session.get(SourceHealth, "ebay-ref")
    assert health is not None and health.blocked_until is not None
    assert "keys" in (health.last_error or "")

    # Next run: eBay is on cooldown and must not even be attempted.
    async def must_not_call(setting, query):
        raise AssertionError("eBay should be cooling down")

    monkeypatch.setattr("app.sources.ebay.reference_prices", must_not_call)
    ctx2 = await resolve_reference(session, search_text='rtx 4070', product_key='rtx 4070', current_price=400, result=result())
    assert ctx2.source == "amazon"


async def test_lookup_budget_per_run(session, monkeypatch):
    enable_providers()

    calls = {"n": 0}

    async def ebay(setting, query):
        calls["n"] += 1
        return 500.0, "x", 4

    monkeypatch.setattr("app.sources.ebay.reference_prices", ebay)
    res = result()
    res.reference_lookups = 3
    ctx = await resolve_reference(session, search_text='other query', product_key='rtx 4070', current_price=400, result=res)
    assert ctx.source == "none"
    assert calls["n"] == 0


async def test_provider_without_matches_moves_on(session, monkeypatch):
    enable_providers()

    async def ebay(setting, query):
        return None  # provider works, but nothing relevant

    async def amazon(query):
        return 470.0, "RTX 4070", 5

    monkeypatch.setattr("app.sources.ebay.reference_prices", ebay)
    monkeypatch.setattr("app.sources.amazon.reference_prices", amazon)
    ctx = await resolve_reference(session, search_text='rtx 4070', product_key='rtx 4070', current_price=400, result=result())
    assert ctx.source == "amazon"

