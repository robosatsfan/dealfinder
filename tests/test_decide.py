from __future__ import annotations

from app.db.models import Search
from app.pipeline.decide import AiVerdict, decide
from app.pipeline.scam_rules import ScamAssessment
from app.sources.base import Listing


def listing(price=400.0) -> Listing:
    return Listing(source="kleinanzeigen", external_id="1", url="u", title="RTX 4070", price=price)


def search(mode: str, **kw) -> Search:
    defaults = dict(name="t", query="rtx", sources=["kleinanzeigen"], mode=mode,
                    max_price=450, min_deal_score=60, max_scam_risk=50)
    defaults.update(kw)
    return Search(**defaults)


def harmless(score: int = 0) -> ScamAssessment:
    return ScamAssessment(score=score, reasons=[])


def test_price_limit_mode():
    d = decide(search("price_limit"), listing(400), harmless())
    assert d.notify and d.category == "price"
    d = decide(search("price_limit"), listing(500), harmless())
    assert not d.notify and d.status == "filtered"


def test_scam_threshold_blocks():
    d = decide(search("price_limit"), listing(100), harmless(60))
    assert not d.notify and d.status == "scam"


def test_hard_scam_cutoff_blocks_even_with_high_limit():
    d = decide(search("price_limit", max_scam_risk=100), listing(100), harmless(85))
    assert not d.notify and d.status == "scam"


def test_ai_mode_uses_deal_score():
    ai = AiVerdict(matches_request=True, deal_score=75, scam_risk=20)
    d = decide(search("ai"), listing(900), harmless(), ai)
    assert d.notify and d.category == "ai"
    ai_low = AiVerdict(matches_request=True, deal_score=40, scam_risk=20)
    assert not decide(search("ai"), listing(900), harmless(), ai_low).notify


def test_ai_mode_respects_ai_scam_risk():
    ai = AiVerdict(matches_request=True, deal_score=90, scam_risk=70)
    assert not decide(search("ai"), listing(400), harmless(), ai).notify


def test_ai_mode_falls_back_to_price_when_ai_missing():
    d = decide(search("ai"), listing(300), harmless(), None)
    assert d.notify and d.category == "price"
    assert "AI unavailable" in d.reason


def test_both_requires_price_and_ai():
    ai = AiVerdict(matches_request=True, deal_score=85, scam_risk=10)
    assert decide(search("both"), listing(400), harmless(), ai).notify
    assert not decide(search("both"), listing(700), harmless(), ai).notify  # price above limit


def test_both_falls_back_to_price_without_ai():
    assert decide(search("both"), listing(400), harmless(), None).notify
    assert not decide(search("both"), listing(700), harmless(), None).notify


def test_no_max_price_means_no_price_gate():
    assert decide(search("price_limit", max_price=None), listing(10_000), harmless()).notify


def test_missing_price_in_price_mode_does_not_notify():
    d = decide(search("price_limit"), Listing(source="x", external_id="1", url="u", title="t", price=None), harmless())
    assert not d.notify and "no price" in d.reason
