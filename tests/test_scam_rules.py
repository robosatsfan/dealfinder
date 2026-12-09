from __future__ import annotations

from datetime import date, timedelta

from app.pipeline.scam_rules import ScamContext, evaluate
from app.sources.base import Listing, Seller


def make_listing(**kw) -> Listing:
    defaults = dict(
        source="kleinanzeigen",
        external_id="1",
        url="https://example.org/1",
        title="NVIDIA GeForce RTX 4070",
        price=400.0,
        description="Neuwertige Karte, Rechnung vorhanden.",
        images=["a", "b", "c"],
        seller=Seller(id="1", name="Anna", since=(date.today() - timedelta(days=800)).isoformat()),
    )
    defaults.update(kw)
    return Listing(**defaults)


def keys(assessment) -> set[str]:
    return set(assessment.triggered)


def test_clean_listing_scores_zero():
    assessment = evaluate(make_listing(), ScamContext(median_price=500))
    assert assessment.score == 0
    assert assessment.reasons == []


def test_price_way_below_reference():
    assessment = evaluate(make_listing(price=150), ScamContext(median_price=500))
    assert "price_way_below_reference" in keys(assessment)
    assert assessment.score == 55


def test_price_somewhat_below_reference():
    assessment = evaluate(make_listing(price=250), ScamContext(median_price=500))
    assert "price_far_below_reference" in keys(assessment)
    assert assessment.score == 35


def test_new_seller_and_no_ratings():
    listing = make_listing(seller=Seller(id="1", name="Neu", since=date.today().isoformat(), rating_count=0))
    assessment = evaluate(listing, ScamContext())
    assert {"seller_new_account", "seller_no_ratings"} <= keys(assessment)


def test_payment_scam_text():
    listing = make_listing(description="Bitte nur per PayPal Freunde zahlen, sonst Überweisung.")
    assessment = evaluate(listing, ScamContext())
    assert "payment_paypal_friends" in keys(assessment)
    assert any("PayPal" in r for r in assessment.reasons)


def test_whatsapp_and_abroad_story():
    listing = make_listing(description="Bin gerade im Ausland, bitte WhatsApp: +49 151 2345678")
    assessment = evaluate(listing, ScamContext())
    assert {"contact_whatsapp", "story_abroad", "contact_phone"} <= keys(assessment)


def test_western_union_is_strong():
    assessment = evaluate(make_listing(description="Zahlung nur per Western Union"), ScamContext())
    assert assessment.score >= 45
    assert "western_union" in keys(assessment)


def test_flagged_seller_is_hard():
    assessment = evaluate(make_listing(), ScamContext(seller_flagged=True))
    assert assessment.hard
    assert assessment.score >= 80


def test_safe_payment_reduces_payment_score():
    listing = make_listing(description="PayPal Freunde gewünscht")
    without = evaluate(listing, ScamContext(safe_payment=False))
    with_safe = evaluate(listing, ScamContext(safe_payment=True))
    assert with_safe.score < without.score
    assert any("Sicher bezahlen" in r for r in with_safe.reasons)


def test_duplicate_description():
    assessment = evaluate(make_listing(), ScamContext(duplicate_description=True))
    assert "duplicate_description" in keys(assessment)


def test_ebay_low_feedback_and_foreign_location():
    assessment = evaluate(
        make_listing(source="ebay"),
        ScamContext(ebay_feedback_percent=90.0, ebay_location_country="PL"),
    )
    assert {"ebay_low_feedback", "ebay_foreign_location"} <= keys(assessment)


def test_weights_are_configurable():
    assessment = evaluate(make_listing(description="Kontakt: a@b.de"), ScamContext(), weights={"contact_email": 50})
    assert assessment.score == 50


def test_score_is_capped():
    listing = make_listing(
        price=10,
        description="PayPal Freunde, nur Überweisung, WhatsApp, im Ausland, Spedition, Western Union",
        images=[],
        seller=Seller(id="1", name="x", since=date.today().isoformat(), rating_count=0),
    )
    assessment = evaluate(listing, ScamContext(median_price=2000, duplicate_description=True, seller_flagged=True))
    assert assessment.score == 100
    assert len(assessment.reasons) <= 6


def test_new_price_ceiling_is_conservative():
    # A used card at 50 % of the new price is normal, not a scam.
    normal = evaluate(make_listing(price=500), ScamContext(new_price=1000))
    assert normal.score == 0
    # 10 % of the new price, with no market median, is suspicious.
    weird = evaluate(make_listing(price=100), ScamContext(new_price=1000))
    assert "price_way_below_reference" in keys(weird)


def test_used_median_beats_new_price():
    assessment = evaluate(make_listing(price=200), ScamContext(median_price=600, new_price=2000))
    assert "price_way_below_reference" in keys(assessment)
    assert "used-market median" in " ".join(assessment.reasons)


def test_shop_deals_skip_classified_rules():
    deal = evaluate(
        make_listing(source="mydealz", price=99, images=[], description="nur PayPal Freunde, WhatsApp"),
        ScamContext(new_price=1000, median_price=900),
    )
    assert deal.score == 0
