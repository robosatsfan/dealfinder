from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.db.session import get_session
from app.pipeline.tuning import build_report
from app.runtime import runtime
from app.web.templating import render

router = APIRouter()


@router.get("/tuning")
def tuning(request: Request, session: Session = Depends(get_session), days: int = 90):
    days = max(7, min(365, days))
    report = build_report(session, runtime.settings.scam_weights, days=days)
    return render(request, "tuning.html", {"report": report, "days": days})
