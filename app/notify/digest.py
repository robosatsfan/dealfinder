"""Digest for alerts held back by mute or quiet hours.

Mute / quiet drops alerts by default; when the setting is `digest` the pipeline
stores them here and a scheduler job sends one summary once the hold is over.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

from sqlmodel import Session, delete, select

from app.db.models import Evaluation, Listing, PendingAlert
from app.db.session import get_engine
from app.runtime import runtime
from app.util import format_money

log = logging.getLogger(__name__)

MAX_ITEMS = 15


def queue_alert(listing_id: int, search_id: int | None, evaluation_id: int | None, hold_reason: str) -> None:
    """Convenience wrapper used by tests / other callers that have no session."""
    with Session(get_engine(), expire_on_commit=False) as session:
        session.add(
            PendingAlert(
                listing_id=listing_id,
                search_id=search_id,
                evaluation_id=evaluation_id,
                hold_reason=hold_reason,
            )
        )
        session.commit()


async def flush_pending() -> int:
    suppressed, why = runtime.notifications_suppressed()
    if suppressed:
        return 0

    telegram = runtime.telegram
    if telegram is None or not telegram.running:
        return 0

    with Session(get_engine(), expire_on_commit=False) as session:
        pending = session.exec(select(PendingAlert).order_by(PendingAlert.created_at)).all()
        if not pending:
            return 0

        lines = [f"🌙 <b>DealFinder digest</b> — {len(pending)} held alert(s)"]
        listings: list[Listing] = []
        for index, alert in enumerate(pending):
            listing = session.get(Listing, alert.listing_id)
            if listing is None:
                session.delete(alert)
                continue
            if index < MAX_ITEMS:
                evaluation = session.get(Evaluation, alert.evaluation_id) if alert.evaluation_id else None
                price = format_money(listing.total_price, listing.currency)
                risk = ""
                if evaluation is not None:
                    risk = f" · 🚩 {evaluation.rule_scam_score}"
                    if evaluation.ai_deal_score is not None:
                        risk += f" · 🎯 {evaluation.ai_deal_score}"
                lines.append(
                    f"• <a href=\"{html.escape(listing.url, quote=True)}\">"
                    f"{html.escape((listing.title or '')[:90])}</a> — <b>{price}</b>{risk}"
                )
            listings.append(listing)

        if len(pending) > MAX_ITEMS:
            lines.append(f"… and {len(pending) - MAX_ITEMS} more in the web UI.")
        lines.append("")
        lines.append(f"<i>Held during: {why or 'quiet hours'}</i>")

        sent = await telegram.send("\n".join(lines))
        if not sent:
            log.warning("Digest send failed; keeping %s pending alerts", len(pending))
            return 0

        for listing in listings:
            listing.status = "notified"
            listing.reason = (listing.reason or "") + "; sent in digest"
            listing.last_seen = datetime.now(timezone.utc)
            session.add(listing)
        session.execute(delete(PendingAlert))
        session.commit()
        return len(listings)
