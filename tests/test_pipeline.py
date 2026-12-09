"""End-to-end pipeline tests with a fake source.

No network. The fake source returns fixed listings; the pipeline runs for real
against the test SQLite database.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import select

from app.db.models import Evaluation, Listing as ListingRow, Search, SellerFlag
from app.pipeline.runner import run_search
from app.sources.base import Listing, SearchQuery, Seller, Source


class FakeSource(Source):
    name = "kleinanzeigen"
    label = "Fake"

    def __init__(self, listings: list[Listing]):
        self.items = listings
        self.details_calls = 0

    async def search(self, query: SearchQuery) -> list[Listing]:
        return list(self.items)

    async def fetch_details(self, listing: Listing) -> Listing:
        self.details_calls += 1
        listing.description = (listing.description or "") + " Details vom Server."
        listing.extra["details_fetched"] = True
        return listing


def raw_listing(external_id: str, price: float, **kw) -> Listing:
    defaults = dict(
        source="kleinanzeigen",
        external_id=external_id,
        url=f"https://www.kleinanzeigen.de/s-anzeige/x/{external_id}",
        title="NVIDIA GeForce RTX 4070 Super 12GB",
        price=price,
        location="10115 Berlin",
        images=["https://img/1.jpg", "https://img/2.jpg"],
        seller=Seller(id="seller-1", name="Anna", since="2020-01-01"),
        extra={"shipping_available": True, "pickup_only": False},
    )
    defaults.update(kw)
    return Listing(**defaults)


@pytest.fixture
def search_row(session):
    row = Search(
        name="RTX test",
        query="rtx 4070",
        sources=["kleinanzeigen"],
        enabled=True,
        max_price=450,
        mode="price_limit",
        interval_minutes=15,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _patch_source(monkeypatch, source: FakeSource):
    import app.pipeline.runner as runner

    monkeypatch.setattr(runner, "get_source", lambda _name: source)


async def test_full_run_persists_evaluations(session, search_row, monkeypatch):
    fake = FakeSource([raw_listing("111", 300.0), raw_listing("222", 900.0)])
    _patch_source(monkeypatch, fake)

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.found == 2
    assert result.new == 2
    assert result.matched == 1
    assert not result.errors

    rows = session.exec(select(ListingRow).order_by(ListingRow.external_id)).all()
    assert [r.external_id for r in rows] == ["111", "222"]
    matched = next(r for r in rows if r.external_id == "111")
    assert matched.status == "new"  # Telegram is off in tests, so not "notified"
    assert "Telegram is off" in (matched.reason or "")
    above = next(r for r in rows if r.external_id == "222")
    assert above.status == "filtered"

    # Only candidates that survived the cheap filters get an evaluation row.
    evals = session.exec(select(Evaluation)).all()
    assert len(evals) == 1
    assert evals[0].listing_id == matched.id
    assert evals[0].decision == "price"

    # Search bookkeeping was updated.
    session.refresh(search_row)
    assert search_row.last_status == "ok"
    assert search_row.last_run_found == 2


async def test_details_are_fetched_for_survivors_only(session, search_row, monkeypatch):
    fake = FakeSource([raw_listing("111", 300.0), raw_listing("222", 900.0)])
    _patch_source(monkeypatch, fake)

    await run_search(search_row.id, notify=True, trigger="test")
    # 222 is above the price limit and filtered before the detail page.
    assert fake.details_calls == 1


async def test_dry_run_does_not_persist(session, search_row, monkeypatch):
    fake = FakeSource([raw_listing("111", 300.0)])
    _patch_source(monkeypatch, fake)

    result = await run_search(search_row.id, notify=False, trigger="test")
    assert result.dry_run is True
    assert result.matched == 1
    assert result.items and result.items[0]["notify"] is True

    assert session.exec(select(ListingRow)).all() == []
    assert session.exec(select(Evaluation)).all() == []


async def test_second_run_skips_seen_listings(session, search_row, monkeypatch):
    fake = FakeSource([raw_listing("111", 300.0)])
    _patch_source(monkeypatch, fake)

    first = await run_search(search_row.id, notify=True, trigger="test")
    second = await run_search(search_row.id, notify=True, trigger="test")
    assert first.new == 1
    assert second.new == 0
    assert len(session.exec(select(ListingRow)).all()) == 1


async def test_scam_listing_is_not_notified(session, search_row, monkeypatch):
    bad = raw_listing(
        "666",
        40.0,
        description="Nur PayPal Freunde. Bin im Ausland, Abholung per Spedition. Western Union.",
        images=["only.jpg"],
        seller=Seller(id="bad", name="Bad", since="2026-12-01", rating_count=0),
    )
    _patch_source(monkeypatch, FakeSource([bad]))

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.matched == 0
    row = session.exec(select(ListingRow)).one()
    assert row.status == "scam"
    assert "scam" in (row.reason or "").lower()
    evaluation = session.exec(select(Evaluation)).one()
    assert "western_union" in evaluation.rule_keys
    assert evaluation.rule_scam_score >= 80


async def test_blocked_seller_filtered_before_details(session, search_row, monkeypatch):
    session.add(SellerFlag(source="kleinanzeigen", seller_id="seller-1", seller_name="Anna", reason="test"))
    session.commit()
    fake = FakeSource([raw_listing("111", 300.0)])
    _patch_source(monkeypatch, fake)

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.new == 1
    assert result.matched == 0
    row = session.exec(select(ListingRow)).one()
    assert row.status == "filtered"
    assert "blocked" in (row.reason or "")
    assert fake.details_calls == 0


async def test_facebook_query_mismatch_is_filtered_before_details(session, search_row, monkeypatch):
    search_row.sources = ["facebook"]
    search_row.query = "RTX 3090"
    session.add(search_row)
    session.commit()

    fake = FakeSource(
        [raw_listing("fb1", 1200.0, source="facebook", title="PNY GeForce RTX 5080 OC")]
    )
    _patch_source(monkeypatch, fake)

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.new == 1
    assert result.matched == 0
    assert fake.details_calls == 0
    row = session.exec(select(ListingRow)).one()
    assert row.status == "filtered"
    assert "not matching" in (row.reason or "")


async def test_source_error_is_recorded(session, search_row, monkeypatch):
    class BrokenSource(Source):
        name = "kleinanzeigen"
        label = "Broken"

        async def search(self, query):
            raise RuntimeError("boom")

    _patch_source(monkeypatch, BrokenSource())

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.errors
    session.refresh(search_row)
    assert search_row.last_status == "error"
    assert "boom" in (search_row.last_error or "")


async def test_ai_mode_uses_ai_verdict(session, search_row, monkeypatch):
    from app.pipeline.decide import AiVerdict
    from app.runtime import runtime

    runtime.update_settings(ai_enabled=True, ai_api_key="sk-x", ai_model="test-model",
                            reference_lookup_enabled=False)
    search_row.mode = "ai"
    session.add(search_row)
    session.commit()

    async def fake_judge(session_, search_, raw, prices_, assessment_, result_):
        return AiVerdict(matches_request=True, deal_score=88, scam_risk=5,
                         reasoning="Guter Deal.", model="test-model", tokens=120, cost=0.001)

    monkeypatch.setattr("app.pipeline.ai_judge.judge", fake_judge)
    _patch_source(monkeypatch, FakeSource([raw_listing("111", 400.0)]))

    result = await run_search(search_row.id, notify=True, trigger="test")
    assert result.matched == 1
    assert result.ai_calls == 0  # fake judge does not record usage

    evaluation = session.exec(select(Evaluation)).one()
    assert evaluation.ai_deal_score == 88
    assert evaluation.ai_model == "test-model"
    assert evaluation.ai_reasoning == "Guter Deal."
