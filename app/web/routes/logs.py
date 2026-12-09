from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session, select

from app.db.models import LogEntry
from app.db.session import get_session
from app.web.templating import render

router = APIRouter(prefix="/logs")

LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


@router.get("")
def logs(request: Request, session: Session = Depends(get_session), level: str = "", limit: int = 300):
    stmt = select(LogEntry)
    if level and level in LEVELS:
        stmt = stmt.where(LogEntry.level == level)
    rows = session.exec(stmt.order_by(LogEntry.ts.desc()).limit(min(limit, 2000))).all()
    return render(
        request,
        "logs.html",
        {"rows": rows, "levels": LEVELS, "level": level, "limit": limit},
    )
