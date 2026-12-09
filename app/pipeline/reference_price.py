"""Reference prices.

Milestone 3 uses the rolling median of prices we have seen for the same product
key. Milestone 4 adds the Geizhals lookup for a “new” reference price; this
module keeps the interface so the pipeline does not change.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db.models import PriceHistory


@dataclass
class PriceContext:
    reference: float | None = None
    median: float | None = None
    samples: int = 0
    source: str = "median"


def record_price(session: Session, product_key: str | None, price: float | None, source: str) -> None:
    if not product_key or price is None or price <= 0:
        return
    session.add(
        PriceHistory(
            product_key=product_key,
            source=source,
            price=round(price, 2),
            observed_at=datetime.now(timezone.utc),
        )
    )


def _median(session: Session, product_key: str, days: int, exclude_price: float | None) -> tuple[float | None, int]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = session.exec(
        select(PriceHistory.price).where(
            PriceHistory.product_key == product_key,
            PriceHistory.observed_at >= since,
        )
    ).all()
    prices = sorted(float(p) for p in rows if p and p > 0)
    if exclude_price is not None and len(prices) > 1:
        # Drop one occurrence of the listing's own price so a single ad cannot
        # pull its own reference down.
        try:
            prices.remove(min(prices, key=lambda p: abs(p - exclude_price)))
        except ValueError:
            pass
    if len(prices) < 4:
        return None, len(prices)

    # Trim the extreme 10 % on each side when we have enough samples.
    if len(prices) >= 10:
        cut = max(1, len(prices) // 10)
        prices = prices[cut:-cut]
    return round(statistics.median(prices), 2), len(prices)


def price_context(
    session: Session,
    product_key: str | None,
    *,
    current_price: float | None = None,
    days: int = 120,
) -> PriceContext:
    if not product_key:
        return PriceContext()
    median, samples = _median(session, product_key, days, current_price)
    if median is None:
        return PriceContext(samples=samples)
    return PriceContext(reference=median, median=median, samples=samples, source="median")
