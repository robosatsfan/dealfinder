from __future__ import annotations

from uuid import uuid4

from app.db.models import Evaluation, Listing, Search
from app.pipeline.tuning import build_report


def add_eval(session, *, feedback, decision, keys, price=300, search=None):
    search = search or Search(name="t", query="rtx", sources=["kleinanzeigen"])
    session.add(search)
    session.commit()
    session.refresh(search)

    listing = Listing(
        search_id=search.id,
        source="kleinanzeigen",
        external_id=f"x-{uuid4().hex[:10]}",
        url="https://example.org/1",
        title="RTX 4070",
        price=price,
        status="scam" if feedback == "scam" else "notified",
    )
    session.add(listing)
    session.commit()
    session.refresh(listing)

    evaluation = Evaluation(
        listing_id=listing.id,
        search_id=search.id,
        rule_scam_score=40,
        rule_reasons=["+20: test"],
        rule_keys=keys,
        decision=decision,
        user_feedback=feedback,
    )
    session.add(evaluation)
    session.commit()
    return evaluation


def test_no_feedback(session):
    report = build_report(session)
    assert report.reviewed == 0
    assert report.stats == []
    assert report.suggestions == []


def test_suggests_raising_rule_for_missed_scams(session):
    for _ in range(3):
        add_eval(session, feedback="scam", decision="price", keys=["contact_whatsapp", "contact_email"])
    report = build_report(session, weights={"contact_whatsapp": 20})
    assert report.reviewed == 3
    assert report.feedback["scam"] == 3
    assert any("WhatsApp" in s and "raising" in s for s in report.suggestions)
    whatsapp = next(s for s in report.stats if s.key == "contact_whatsapp")
    assert whatsapp.missed_scams == 3
    assert whatsapp.false_positives == 0
    assert whatsapp.weight == 20


def test_suggests_lowering_rule_for_false_positives(session):
    for _ in range(2):
        add_eval(session, feedback="ok", decision="scam", keys=["single_or_stock_image"])
    report = build_report(session)
    assert any("Single or stock image" in s and "lowering" in s for s in report.suggestions)
    stat = next(s for s in report.stats if s.key == "single_or_stock_image")
    assert stat.false_positives == 2


def test_no_suggestion_for_single_occurrence(session):
    add_eval(session, feedback="scam", decision="price", keys=["contact_phone"])
    report = build_report(session)
    assert report.suggestions == []


def test_counts_feedback_kinds(session):
    add_eval(session, feedback="scam", decision="scam", keys=["western_union"])
    add_eval(session, feedback="ok", decision="price", keys=[])
    add_eval(session, feedback="interested", decision="price", keys=["contact_phone"])
    report = build_report(session)
    assert report.feedback == {"scam": 1, "ok": 1, "interested": 1}
