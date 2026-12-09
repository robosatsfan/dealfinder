from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, delete, select, update

from app.db.models import Evaluation, Listing, PendingAlert, Search, utcnow
from app.db.session import get_session
from app.sources import KNOWN_SOURCES
from app.web.routes.helpers import app_url, apply_search_form
from app.web.templating import render

log = logging.getLogger(__name__)
router = APIRouter(prefix="/searches")


def _go(url: str, message: str = "") -> RedirectResponse:
    if message:
        url += ("&" if "?" in url else "?") + "msg=" + quote(message)
    return RedirectResponse(app_url(url), status_code=303)


def _get(session: Session, search_id: int) -> Search:
    search = session.get(Search, search_id)
    if search is None:
        raise HTTPException(404, "Search not found")
    return search


@router.get("")
def list_searches(request: Request, session: Session = Depends(get_session), msg: str = ""):
    searches = session.exec(select(Search).order_by(Search.enabled.desc(), Search.name)).all()
    counts = {}
    for sid in [s.id for s in searches if s.id]:
        counts[sid] = session.exec(
            select(Listing.id).where(Listing.search_id == sid)
        ).all()
    return render(
        request,
        "searches.html",
        {
            "searches": searches,
            "counts": {k: len(v) for k, v in counts.items()},
            "message": msg or None,
            "sources": KNOWN_SOURCES,
        },
    )


@router.get("/new")
def new_search(request: Request):
    return render(
        request,
        "search_form.html",
        {"search": None, "sources": KNOWN_SOURCES, "title": "New search"},
    )


@router.post("")
async def create_search(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    search = apply_search_form(Search(), form)
    session.add(search)
    session.commit()
    session.refresh(search)
    _reschedule()
    return _go("/searches", f"Search “{search.name}” created.")


@router.get("/{search_id}/edit")
def edit_search(search_id: int, request: Request, session: Session = Depends(get_session)):
    search = _get(session, search_id)
    return render(
        request,
        "search_form.html",
        {"search": search, "sources": KNOWN_SOURCES, "title": f"Edit “{search.name}”"},
    )


@router.post("/{search_id}")
async def update_search(search_id: int, request: Request, session: Session = Depends(get_session)):
    search = _get(session, search_id)
    form = await request.form()
    apply_search_form(search, form)
    search.updated_at = utcnow()
    session.add(search)
    session.commit()
    _reschedule()
    return _go("/searches", f"Search “{search.name}” saved.")


@router.post("/{search_id}/toggle")
def toggle_search(search_id: int, request: Request, session: Session = Depends(get_session)):
    search = _get(session, search_id)
    search.enabled = not search.enabled
    session.add(search)
    session.commit()
    _reschedule()
    if request.headers.get("HX-Request"):
        return render(request, "partials/search_row.html", {"search": search})
    return _go("/searches", f"Search {'enabled' if search.enabled else 'paused'}.")


@router.post("/{search_id}/duplicate")
def duplicate_search(search_id: int, session: Session = Depends(get_session)):
    search = _get(session, search_id)
    copy = Search(**search.model_dump(exclude={"id", "created_at", "updated_at", "last_run_at",
                                              "last_status", "last_error", "last_run_found", "last_run_new"}))
    copy.name = f"{search.name} (copy)"
    copy.enabled = False
    session.add(copy)
    session.commit()
    _reschedule()
    return _go("/searches", "Search duplicated (paused).")


@router.post("/{search_id}/delete")
def delete_search(search_id: int, session: Session = Depends(get_session)):
    search = _get(session, search_id)
    session.execute(update(Listing).where(Listing.search_id == search_id).values(search_id=None))
    session.execute(update(Evaluation).where(Evaluation.search_id == search_id).values(search_id=None))
    session.execute(delete(PendingAlert).where(PendingAlert.search_id == search_id))
    session.delete(search)
    session.commit()
    _reschedule()
    return _go("/searches", "Search deleted. Its finds are kept.")


def _reschedule() -> None:
    from app.runtime import runtime

    if runtime.scheduler is not None:
        try:
            runtime.scheduler.sync_searches()
        except Exception:
            log.exception("Could not reschedule searches")


@router.post("/{search_id}/run")
async def run_search_now(search_id: int, request: Request, session: Session = Depends(get_session)):
    """Dry run: fetches and evaluates, but persists nothing and sends nothing."""
    from app.pipeline.runner import run_search

    _get(session, search_id)
    result = await run_search(search_id, notify=False, trigger="manual")
    return render(request, "partials/run_result.html", {"result": result})
