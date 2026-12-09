from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.db.models import Evaluation, Listing, Search, SellerFlag, utcnow
from app.db.session import get_session
from app.web.routes.helpers import app_url, latest_evaluations
from app.web.templating import render

log = logging.getLogger(__name__)
router = APIRouter(prefix="/finds")

STATUSES = ["new", "notified", "ignored", "scam", "filtered"]


@router.get("")
def list_finds(
    request: Request,
    session: Session = Depends(get_session),
    status: str = "",
    source: str = "",
    search_id: int | None = None,
    q: str = "",
    msg: str = "",
    page: int = 1,
):
    page = max(1, page)
    per_page = 50
    stmt = select(Listing)
    if status:
        stmt = stmt.where(Listing.status == status)
    if source:
        stmt = stmt.where(Listing.source == source)
    if search_id:
        stmt = stmt.where(Listing.search_id == search_id)
    if q:
        needle = f"%{q}%"
        stmt = stmt.where(Listing.title.ilike(needle))  # type: ignore[attr-defined]
    stmt = stmt.order_by(Listing.first_seen.desc()).offset((page - 1) * per_page).limit(per_page)
    listings = session.exec(stmt).all()

    evals = latest_evaluations(session, [x.id for x in listings if x.id])
    searches = {s.id: s for s in session.exec(select(Search)).all()}
    sources = [r for r in session.exec(select(Listing.source).distinct()).all()]

    return render(
        request,
        "finds.html",
        {
            "listings": listings,
            "evals": evals,
            "searches": searches,
            "sources": sorted(set(sources)),
            "statuses": STATUSES,
            "status": status,
            "source": source,
            "search_id": search_id,
            "q": q,
            "page": page,
            "has_next": len(listings) == per_page,
            "message": msg or None,
        },
    )


def _feedback(session: Session, listing: Listing, verdict: str) -> None:
    evaluation = session.exec(
        select(Evaluation).where(Evaluation.listing_id == listing.id).order_by(Evaluation.id.desc())
    ).first()
    if evaluation is not None:
        evaluation.user_feedback = verdict
        session.add(evaluation)
    if verdict == "scam":
        listing.status = "scam"
        listing.reason = "marked as scam in web UI"
        seller_id = str((listing.seller or {}).get("id") or "")
        if seller_id and listing.source in ("kleinanzeigen", "ebay"):
            exists = session.exec(
                select(SellerFlag).where(
                    SellerFlag.source == listing.source, SellerFlag.seller_id == seller_id
                )
            ).first()
            if not exists:
                session.add(
                    SellerFlag(
                        source=listing.source,
                        seller_id=seller_id,
                        seller_name=(listing.seller or {}).get("name") or "",
                        reason=f"scam listing {listing.external_id}",
                    )
                )
    elif verdict == "ok":
        listing.status = "notified"
        listing.reason = "confirmed fine by user"
    session.add(listing)


@router.post("/{listing_id}/scam")
def mark_scam(listing_id: int, request: Request, session: Session = Depends(get_session)):
    listing = session.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(404)
    _feedback(session, listing, "scam")
    session.commit()
    if request.headers.get("HX-Request"):
        return render(request, "partials/find_row.html", {"listing": listing, "message": None})
    return RedirectResponse(app_url("/finds?msg=" + quote("Marked as scam, seller blocked.")), status_code=303)


@router.post("/{listing_id}/ok")
def mark_ok(listing_id: int, request: Request, session: Session = Depends(get_session)):
    listing = session.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(404)
    _feedback(session, listing, "ok")
    session.commit()
    if request.headers.get("HX-Request"):
        return render(request, "partials/find_row.html", {"listing": listing, "message": None})
    return RedirectResponse(app_url("/finds?msg=" + quote("Marked as not a scam.")), status_code=303)


@router.post("/{listing_id}/ignore")
def ignore(listing_id: int, session: Session = Depends(get_session)):
    listing = session.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(404)
    listing.status = "ignored"
    listing.reason = "ignored in web UI"
    listing.last_seen = utcnow()
    session.add(listing)
    session.commit()
    return RedirectResponse(app_url("/finds?msg=" + quote("Ignored.")), status_code=303)
