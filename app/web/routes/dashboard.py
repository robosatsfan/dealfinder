from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session, func, select

from app.db.models import AiUsage, Listing, LogEntry, Search, SourceHealth
from app.db.session import get_session
from app.sources import KNOWN_SOURCES, SOURCE_LABELS
from app.util import now_local
from app.web.routes.helpers import latest_evaluations
from app.web.templating import render

log = logging.getLogger(__name__)
router = APIRouter()


@router.get("/")
def dashboard(request: Request, session: Session = Depends(get_session), msg: str = ""):
    since = datetime.now(timezone.utc) - timedelta(hours=24)

    searches = session.exec(select(Search).order_by(Search.name)).all()
    active = sum(1 for s in searches if s.enabled)
    new_24h = session.exec(
        select(func.count()).select_from(Listing).where(Listing.first_seen >= since)
    ).one()
    notified_24h = session.exec(
        select(func.count()).select_from(Listing).where(
            Listing.status == "notified", Listing.first_seen >= since
        )
    ).one()
    total_listings = session.exec(select(func.count()).select_from(Listing)).one()

    day = now_local().strftime("%Y-%m-%d")
    usage = session.exec(select(AiUsage).where(AiUsage.day == day)).first()
    ai_calls = usage.calls if usage else 0
    ai_cost = usage.cost if usage else 0.0

    health = {row.source: row for row in session.exec(select(SourceHealth)).all()}
    configured = sorted({s for search in searches for s in (search.sources or [])})

    recent = session.exec(
        select(Listing).order_by(Listing.first_seen.desc()).limit(12)
    ).all()
    evals = latest_evaluations(session, [x.id for x in recent if x.id])

    errors = session.exec(
        select(LogEntry).where(LogEntry.level.in_(["ERROR", "WARNING"])).order_by(LogEntry.ts.desc()).limit(5)
    ).all()

    return render(
        request,
        "dashboard.html",
        {
            "searches": searches,
            "active_searches": active,
            "new_24h": new_24h,
            "notified_24h": notified_24h,
            "total_listings": total_listings,
            "ai_calls": ai_calls,
            "ai_cost": ai_cost,
            "health": health,
            "configured_sources": configured,
            "sources": KNOWN_SOURCES,
            "source_labels": SOURCE_LABELS,
            "recent": recent,
            "evals": evals,
            "errors": errors,
            "home": True,
            "message": msg or None,
        },
    )
