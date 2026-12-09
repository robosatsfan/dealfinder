"""The notification decision.

Rules first (scam score), then the mode gate:

  price_limit  notify when the item price is at or below max_price
  ai           notify when the AI deal score reaches min_deal_score
  both         both gates must pass (AI judgement *and* a price at or below
               the limit); if the AI is unavailable it falls back to price_limit

A missing max_price means “no price gate” in price_limit mode; in ai/both mode
the AI score still decides.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.db.models import Search
from app.pipeline.scam_rules import HARD_SCAM_SCORE, ScamAssessment
from app.sources.base import Listing


@dataclass
class AiVerdict:
    matches_request: bool | None = None
    deal_score: int | None = None
    scam_risk: int | None = None
    reasoning: str | None = None
    fair_price: float | None = None
    product_identified: str | None = None
    # bookkeeping, filled by the judge
    tokens: int | None = None
    cost: float | None = None
    model: str | None = None
    cached: bool = False


@dataclass
class Decision:
    notify: bool
    status: str
    reason: str
    category: str  # price | ai | both | scam | filtered


def decide(
    search: Search,
    listing: Listing,
    assessment: ScamAssessment,
    ai: AiVerdict | None = None,
) -> Decision:
    if assessment.score >= HARD_SCAM_SCORE:
        return Decision(
            notify=False,
            status="scam",
            reason=f"scam score {assessment.score} (hard cut-off {HARD_SCAM_SCORE})",
            category="scam",
        )
    if assessment.score > search.max_scam_risk:
        return Decision(
            notify=False,
            status="scam",
            reason=f"scam score {assessment.score} above limit {search.max_scam_risk}",
            category="scam",
        )

    price_ok = True
    price_reason = "no price limit"
    if search.max_price is not None:
        if listing.price is None:
            price_ok = False
            price_reason = "no price shown"
        elif listing.price <= search.max_price:
            price_reason = f"{listing.price:.0f} € ≤ {search.max_price:.0f} €"
        else:
            price_ok = False
            price_reason = f"{listing.price:.0f} € > {search.max_price:.0f} €"

    ai_ok = False
    ai_reason = "AI not used"
    if ai is not None and ai.deal_score is not None:
        risk_ok = ai.scam_risk is None or ai.scam_risk <= search.max_scam_risk
        matches = ai.matches_request is not False
        ai_ok = ai.deal_score >= search.min_deal_score and risk_ok and matches
        bits = [f"deal {ai.deal_score} vs min {search.min_deal_score}"]
        if ai.scam_risk is not None:
            bits.append(f"AI scam {ai.scam_risk}")
        if ai.matches_request is False:
            bits.append("AI says it does not match")
        ai_reason = ", ".join(bits)

    mode = search.mode if search.mode in ("price_limit", "ai", "both") else "price_limit"

    if mode == "price_limit":
        notify, reason, category = price_ok, price_reason, "price"
    elif mode == "ai":
        if ai is not None and ai.deal_score is not None:
            notify, reason, category = ai_ok, ai_reason, "ai"
        else:
            # Plan: fall back to price + rules when the AI fails.
            notify, reason, category = price_ok, f"AI unavailable; {price_reason}", "price"
    else:
        if ai is not None and ai.deal_score is not None:
            notify = price_ok and ai_ok
            reason = f"{price_reason}; {ai_reason}"
            category = "both"
        else:
            notify, reason, category = price_ok, f"AI unavailable; {price_reason}", "price"

    return Decision(
        notify=notify,
        status="notified" if notify else "filtered",
        reason=reason,
        category=category,
    )
