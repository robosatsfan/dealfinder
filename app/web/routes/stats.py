from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.db.session import get_session
from app.web.stats import build_stats
from app.web.templating import render

router = APIRouter()


@router.get("/stats")
def statistics(
    request: Request,
    session: Session = Depends(get_session),
    days: int = 30,
    search_id: int | None = None,
):
    days = max(7, min(730, days))
    report = build_stats(session, days=days, search_id=search_id)
    return render(
        request,
        "stats.html",
        {
            "report": report,
            "days": days,
            "search_id": report.scope_search_id,
            "periods": [7, 30, 90, 180, 365],
        },
    )
