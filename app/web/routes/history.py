from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session, select

from app.db.models import Listing, PriceHistory
from app.db.session import get_session
from app.web.charts import line_chart
from app.web.templating import render

router = APIRouter()


@router.get("/history")
def price_history(
    request: Request,
    session: Session = Depends(get_session),
    key: str = "",
    listing: int | None = None,
    days: int = 180,
):
    days = max(7, min(730, days))
    listing_row = session.get(Listing, listing) if listing else None
    if listing_row is not None and listing_row.product_key:
        key = listing_row.product_key
    key = (key or "").strip()

    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = []
    if key:
        rows = session.exec(
            select(PriceHistory)
            .where(PriceHistory.product_key == key, PriceHistory.observed_at >= since)
            .order_by(PriceHistory.observed_at)
        ).all()

    points = [(row.observed_at, row.price) for row in rows]
    prices = sorted(row.price for row in rows)
    median = round(statistics.median(prices), 2) if len(prices) >= 4 else None
    chart = line_chart(points, median=median)

    related = []
    if key:
        related = session.exec(
            select(Listing).where(Listing.product_key == key).order_by(Listing.first_seen.desc()).limit(8)
        ).all()

    return render(
        request,
        "history.html",
        {
            "key": key,
            "listing": listing_row,
            "chart": chart,
            "median": median,
            "rows": list(reversed(rows))[:60],
            "count": len(rows),
            "days": days,
            "related": related,
        },
    )
