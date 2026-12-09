from __future__ import annotations

import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.db.models import AiCache, AiUsage, Search
from app.pipeline.ai_judge import (
    build_messages,
    cache_key_for,
    judge,
    parse_verdict,
    persist_ai_side_effects,
)
from app.pipeline.decide import AiVerdict
from app.pipeline.reference_price import PriceContext
from app.pipeline.scam_rules import ScamAssessment
from app.runtime import runtime
from app.sources.base import Listing, Seller

GOOD_JSON = json.dumps(
    {
        "matches_request": True,
        "product_identified": "RTX 4070 Super 12GB",
        "deal_score": 78,
        "scam_risk": 12,
        "fair_price_estimate": 520.5,
        "reasoning": "Guter Preis für eine Karte mit Rechnung.",
    }
)


def search() -> Search:
    return Search(name="S", query="rtx 4070 super", ai_hint="keine Mining-Karten", max_price=600, mode="ai")


def listing() -> Listing:
    return Listing(
        source="kleinanzeigen",
        external_id="123",
        url="https://example.org/123",
        title="RTX 4070 Super",
        price=400.0,
        shipping_price=5.0,
        description="Neuwertig, Rechnung vorhanden.",
        condition="used",
        images=["a", "b"],
        seller=Seller(id="1", name="Anna", since="2021-01-01"),
        extra={"feedback_percent": 99.0},
    )


def make_result():
    return SimpleNamespace(ai_calls=0, ai_tokens=0, ai_cost=0.0, ai_cache_writes=[])


def configure_ai(**kw):
    defaults = dict(
        ai_enabled=True,
        ai_api_key="sk-test",
        ai_model="test-model",
        ai_base_url="http://localhost/v1",
        ai_daily_budget=0.0,
        ai_max_calls_per_day=100,
        ai_input_usd_per_mtok=1.0,
        ai_output_usd_per_mtok=2.0,
    )
    defaults.update(kw)
    runtime.update_settings(**defaults)


def test_parse_verdict_plain_and_fenced():
    verdict = parse_verdict(GOOD_JSON)
    assert verdict is not None
    assert verdict.deal_score == 78
    assert verdict.scam_risk == 12
    assert verdict.matches_request is True
    assert verdict.fair_price == 520.5
    assert verdict.product_identified == "RTX 4070 Super 12GB"

    fenced = "```json\n" + GOOD_JSON + "\n```"
    assert parse_verdict(fenced).deal_score == 78


def test_parse_verdict_clamps_and_rejects():
    payload = json.loads(GOOD_JSON)
    payload["deal_score"] = 150
    payload["scam_risk"] = -4
    verdict = parse_verdict(json.dumps(payload))
    assert verdict.deal_score == 100
    assert verdict.scam_risk == 0

    assert parse_verdict("not json") is None
    assert parse_verdict("") is None
    assert parse_verdict('{"deal_score": 50}') is None  # scam_risk missing


def test_build_messages_contains_intent_and_rules():
    messages = build_messages(
        search(),
        listing(),
        PriceContext(reference=480, new_price=650, median=480, source="median_used"),
        ScamAssessment(score=20, reasons=["+20: new account"]),
    )
    assert messages[0]["role"] == "system"
    user = json.loads(messages[1]["content"].split("\n", 1)[1])
    assert user["request"]["hint"] == "keine Mining-Karten"
    assert user["listing"]["title"] == "RTX 4070 Super"
    assert user["reference"]["new_price"] == 650
    assert user["reference"]["new_price_source"] == "median_used"
    assert user["reference"]["used_median"] == 480
    assert "new account" in user["heuristic_findings"][0]
    assert user["output_schema"]["deal_score"]


async def test_judge_happy_path_records_usage(session, monkeypatch):
    configure_ai()

    async def fake_complete(setting, messages):
        return GOOD_JSON, 900, 100

    monkeypatch.setattr("app.pipeline.ai_judge._complete", fake_complete)

    result = make_result()
    verdict = await judge(session, search(), listing(), PriceContext(reference=600), ScamAssessment(), result)
    assert verdict is not None
    assert verdict.deal_score == 78
    assert verdict.model == "test-model"
    assert verdict.tokens == 1000
    assert verdict.cost == pytest.approx(900 / 1e6 * 1.0 + 100 / 1e6 * 2.0)
    assert result.ai_calls == 1
    assert result.ai_tokens == 1000
    assert result.ai_cache_writes


async def test_judge_uses_cache_without_calling(session, monkeypatch):
    configure_ai()
    payload = asdict(AiVerdict(matches_request=True, deal_score=55, scam_risk=5, reasoning="cached"))
    key = cache_key_for(search(), listing(), "test-model")
    session.add(AiCache(cache_key=key, model="test-model", payload=payload))
    session.commit()

    async def boom(setting, messages):
        raise AssertionError("should not call the model")

    monkeypatch.setattr("app.pipeline.ai_judge._complete", boom)
    verdict = await judge(session, search(), listing(), PriceContext(), ScamAssessment(), make_result())
    assert verdict is not None and verdict.cached is True
    assert verdict.deal_score == 55


async def test_judge_respects_call_budget(session, monkeypatch):
    configure_ai(ai_max_calls_per_day=0)

    async def boom(setting, messages):
        raise AssertionError("should not call the model")

    monkeypatch.setattr("app.pipeline.ai_judge._complete", boom)
    assert await judge(session, search(), listing(), PriceContext(), ScamAssessment(), make_result()) is None


async def test_judge_handles_api_failure(session, monkeypatch):
    configure_ai()

    async def fail(setting, messages):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("app.pipeline.ai_judge._complete", fail)
    assert await judge(session, search(), listing(), PriceContext(), ScamAssessment(), make_result()) is None


async def test_judge_handles_garbage_output(session, monkeypatch):
    configure_ai()

    async def garbage(setting, messages):
        return "I think this is a good deal!", 10, 5

    monkeypatch.setattr("app.pipeline.ai_judge._complete", garbage)
    assert await judge(session, search(), listing(), PriceContext(), ScamAssessment(), make_result()) is None


def test_persist_side_effects_writes_usage_and_cache(session):
    configure_ai()
    result = make_result()
    result.ai_calls = 2
    result.ai_tokens = 1500
    result.ai_cost = 0.004
    result.ai_cache_writes = [("key-1", "m", {"deal_score": 50})]
    persist_ai_side_effects(result)

    session.expire_all()
    usage = session.exec(select(AiUsage)).one()
    assert usage.calls == 2 and usage.tokens == 1500
    assert session.exec(select(AiCache)).one().cache_key == "key-1"

    # A second flush accumulates rather than replacing.
    persist_ai_side_effects(result)
    session.expire_all()
    usage = session.exec(select(AiUsage)).one()
    assert usage.calls == 4


def test_client_sends_opencode_headers(monkeypatch):
    from app.pipeline import ai_judge

    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("openai.AsyncOpenAI", FakeClient)
    setting = SimpleNamespace(
        ai_api_key="oc_sk_test",
        ai_base_url="https://opencode.ai/inference/go/openai/v1",
        ai_model="deepseek-v4.1-flash",
    )

    ai_judge._client(setting)
    headers = captured["default_headers"]
    assert headers["x-opencode-session"] == "ses_dealfinder"
    assert headers["User-Agent"].startswith("DealFinder/")
    assert captured["base_url"].endswith("/openai/v1")
