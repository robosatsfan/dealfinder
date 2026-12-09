"""Heuristic scam scoring.

Every triggered rule adds points from the (editable) weight table and leaves a
reason the user sees in Telegram and in the web UI. Nothing here is a verdict:
the score is compared against the per-search `max_scam_risk`, with an absolute
cut-off at HARD_SCAM_SCORE for the obvious cases.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.db.models import DEFAULT_SCAM_WEIGHTS, SAFE_PAYMENT_RELIEF
from app.sources.base import Listing
from app.sources.parsing import parse_since_date

HARD_SCAM_SCORE = 80

RULE_LABELS = {
    "price_far_below_reference": "Price < 55 % of reference",
    "price_way_below_reference": "Price < 40 % of reference",
    "seller_new_account": "Seller account is new",
    "seller_no_ratings": "Seller has no ratings",
    "seller_single_listing": "Seller has a single listing",
    "payment_paypal_friends": "“PayPal Freunde” in text",
    "payment_bank_only": "Bank transfer only",
    "contact_whatsapp": "WhatsApp contact",
    "contact_email": "E-mail contact",
    "contact_phone": "Phone number in text",
    "story_abroad": "“I am abroad” story",
    "story_shipping_agent": "Shipping agent / Spedition story",
    "western_union": "Western Union / gift card",
    "shipping_only_low_price": "Shipping only at a low price",
    "single_or_stock_image": "Single or stock image",
    "duplicate_description": "Same description under another seller",
    "ebay_foreign_location": "eBay item located abroad",
    "ebay_low_feedback": "eBay seller feedback < 95 %",
    "seller_flagged": "Seller previously flagged",
}

PAYMENT_PATTERNS = {
    "payment_paypal_friends": re.compile(
        r"paypal\s*(?:freunde|friends)|freunde\s*(?:und|&)\s*familie|family\s*(?:and|&)\s*friends",
        re.IGNORECASE,
    ),
    "payment_bank_only": re.compile(
        r"nur\s+(?:per\s+|via\s+)?(?:ueberweisung|überweisung|vorkasse|banktransfer)"
        r"|ausschliesslich\s+(?:ueberweisung|vorkasse)"
        r"|only\s+(?:bank\s*transfer|wire\s*transfer)",
        re.IGNORECASE,
    ),
    "western_union": re.compile(
        r"western\s*union|moneygram|paysafecard|steam\s*(?:card|guthaben)"
        r"|amazon\s*(?:gutschein|gift\s*card)|itunes\s*card|bitcoin|krypto|usdt",
        re.IGNORECASE,
    ),
}

CONTACT_PATTERNS = {
    "contact_whatsapp": re.compile(r"whats\s?app", re.IGNORECASE),
    "contact_email": re.compile(r"[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}"),
    "contact_phone": re.compile(
        r"(?:tel(?:efon)?\.?\s*[:+]?\s*)?(?:\+49|0049|0)\s?1[5-7]\d(?:[\s/.-]?\d){6,9}"
    ),
}

STORY_PATTERNS = {
    "story_abroad": re.compile(
        r"(?:bin|befinde\s+mich|ich\s+bin)\s+(?:gerade\s+)?(?:im|in\s+im)\s+ausland"
        r"|im\s+ausland|from\s+abroad|currently\s+abroad",
        re.IGNORECASE,
    ),
    "story_shipping_agent": re.compile(
        r"spedition|spediteur|shipping\s+agent|abholung\s+durch\s+(?:eine\s+)?spedition",
        re.IGNORECASE,
    ),
}


@dataclass
class ScamContext:
    # Market median from comparable listings (strong signal when present).
    median_price: float | None = None
    # External new price (eBay/Amazon) — only an implausibly low fraction of
    # this is suspicious, because used goods legitimately sell for 40-70 %.
    new_price: float | None = None
    seller_flagged: bool = False
    duplicate_description: bool = False
    safe_payment: bool = False
    listing_count: int | None = None
    ebay_feedback_percent: float | None = None
    ebay_feedback_score: int | None = None
    ebay_location_country: str | None = None


@dataclass
class ScamAssessment:
    score: int = 0
    reasons: list[str] = field(default_factory=list)
    triggered: list[str] = field(default_factory=list)

    @property
    def hard(self) -> bool:
        return self.score >= HARD_SCAM_SCORE


def _seller_since(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(parse_since_date(value) or value)
    except ValueError:
        return None


def _money(value: float | None) -> str:
    if value is None:
        return "?"
    return f"{value:,.0f} €".replace(",", ".")


def evaluate(
    listing: Listing,
    ctx: ScamContext,
    weights: dict[str, int] | None = None,
) -> ScamAssessment:
    table = {**DEFAULT_SCAM_WEIGHTS, **(weights or {})}
    assessment = ScamAssessment()

    def add(key: str, reason: str) -> None:
        points = int(table.get(key, 0))
        if points <= 0:
            return
        assessment.score += points
        assessment.triggered.append(key)
        assessment.reasons.append(f"+{points}: {reason}")

    text = " ".join(
        x for x in (listing.title, listing.description, str(listing.extra.get("card_text") or "")) if x
    )

    if ctx.seller_flagged:
        add("seller_flagged", "seller was previously flagged as a scammer")

    # Shop deals (mydealz, product watches) are not classifieds: the scam
    # surface is the shop, not the private seller. Price anomalies are the
    # point of a deal, so none of the classified heuristics apply.
    if listing.source in ("mydealz", "shop", "geizhals") or listing.extra.get("shop_deal"):
        assessment.reasons = assessment.reasons[:6]
        return assessment

    # -- price anomaly --------------------------------------------------
    if listing.price is not None and listing.price <= 5 and (ctx.median_price or ctx.new_price or 0) > 100:
        reference = ctx.median_price or ctx.new_price
        add("price_way_below_reference", f"price {_money(listing.price)} vs reference {_money(reference)}")
    elif listing.price is not None and ctx.median_price and ctx.median_price >= 40:
        ratio = listing.price / ctx.median_price
        if ratio < 0.40:
            add("price_way_below_reference", f"only {ratio:.0%} of the used-market median {_money(ctx.median_price)}")
        elif ratio < 0.55:
            add("price_far_below_reference", f"only {ratio:.0%} of the used-market median {_money(ctx.median_price)}")
    elif listing.price is not None and ctx.new_price and ctx.new_price >= 100:
        # No used median yet: be conservative with the new-price ceiling.
        ratio = listing.price / ctx.new_price
        if ratio < 0.25:
            add("price_way_below_reference", f"only {ratio:.0%} of the new price {_money(ctx.new_price)}")

    # -- seller ---------------------------------------------------------
    seller = listing.seller
    since = _seller_since(seller.since) if seller else None
    if since and (date.today() - since) < timedelta(days=60):
        add("seller_new_account", f"seller account created {since.isoformat()}")

    if seller and seller.rating_count == 0:
        add("seller_no_ratings", "seller has no ratings")

    count = ctx.listing_count
    if count is None and listing.extra.get("seller_listing_count") is not None:
        try:
            count = int(listing.extra["seller_listing_count"])
        except (TypeError, ValueError):
            count = None
    if count == 1 and since and (date.today() - since) < timedelta(days=120):
        add("seller_single_listing", "new seller with a single active listing")

    # -- payment / contact / story text ---------------------------------
    for key, pattern in PAYMENT_PATTERNS.items():
        if pattern.search(text):
            add(key, {
                "payment_paypal_friends": "asks for PayPal “friends & family”",
                "payment_bank_only": "asks for bank transfer / prepayment only",
                "western_union": "asks for an untraceable payment method",
            }[key])
    for key, pattern in CONTACT_PATTERNS.items():
        if pattern.search(text):
            add(key, {
                "contact_whatsapp": "wants to move the deal to WhatsApp",
                "contact_email": "includes an e-mail address",
                "contact_phone": "includes a phone number",
            }[key])
    for key, pattern in STORY_PATTERNS.items():
        if pattern.search(text):
            add(key, {
                "story_abroad": "claims to be abroad",
                "story_shipping_agent": "mentions a shipping agent / Spedition",
            }[key])

    # -- shipping / images / duplication -------------------------------
    shipping = bool(listing.extra.get("shipping_available")) or bool(listing.shipping_price)
    pickup_only = bool(listing.extra.get("pickup_only"))
    market = ctx.median_price or ctx.new_price
    if shipping and not pickup_only and market and listing.price is not None:
        if listing.price / market < 0.5:
            add("shipping_only_low_price", "shipping only, at a very low price")

    image_count = len(listing.images or [])
    if image_count <= 1:
        add("single_or_stock_image", "only one (or no) photo")

    if ctx.duplicate_description:
        add("duplicate_description", "same description text as another seller’s ad")

    # -- eBay specifics -------------------------------------------------
    if ctx.ebay_feedback_percent is not None and ctx.ebay_feedback_percent < 95:
        add("ebay_low_feedback", f"eBay feedback {ctx.ebay_feedback_percent:.1f} %")
    elif ctx.ebay_feedback_score is not None and ctx.ebay_feedback_score < 10:
        add("ebay_low_feedback", f"eBay seller has only {ctx.ebay_feedback_score} ratings")
    if ctx.ebay_location_country and ctx.ebay_location_country.upper() not in ("DE", "DEU", "GERMANY"):
        add("ebay_foreign_location", f"item located in {ctx.ebay_location_country}")

    # -- safe payment relief --------------------------------------------
    if ctx.safe_payment and assessment.score:
        relief = sum(SAFE_PAYMENT_RELIEF.get(key, 0) for key in assessment.triggered)
        if relief:
            assessment.score = max(0, assessment.score - relief)
            assessment.reasons.append(f"−{relief}: “Sicher bezahlen” is available")

    assessment.score = max(0, min(100, assessment.score))
    # Keep the most informative reasons first (highest weight already first-ish).
    assessment.reasons = assessment.reasons[:6]
    return assessment
