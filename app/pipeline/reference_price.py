"""Reference prices: external “new price”, then rolling medians.

Chain (decided with the user after Geizhals/idealo turned out to be behind a
Cloudflare challenge): eBay Browse API → Amazon search → median of new/used
Kleinanzeigen prices. Each search query is looked up at most once a week and at
most three lookups happen per run; failures put the provider on a cooldown.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db.models import PriceHistory, ReferenceCache, SourceHealth
from app.logdb import log_event
from app.pipeline.normalize import fold

log = logging.getLogger(__name__)

MAX_LOOKUPS_PER_RUN = 3
CACHE_TTL = timedelta(days=7)
MIN_MEDIAN_SAMPLES = 4
PROVIDER_TIMEOUT = 30

EBAY_PROVIDER = "ebay-ref"
AMAZON_PROVIDER = "amazon-ref"


@dataclass
class PriceContext:
    # `reference` is what the UI shows as "market": used median when we have
    # one, else the external new price.
    reference: float | None = None
    new_price: float | None = None  # external new price (eBay/Amazon) or new median
    median: float | None = None  # used-market median
    median_new: float | None = None
    samples: int = 0
    source: str = "none"  # ebay | amazon | median_new | median_used | median | none


def _trimmed_median(prices: list[float]) -> float | None:
    prices = sorted(p for p in prices if p > 0)
    if len(prices) < MIN_MEDIAN_SAMPLES:
        return None
    if len(prices) >= 10:
        cut = max(1, len(prices) // 10)
        prices = prices[cut:-cut]
    return round(statistics.median(prices), 2)


def record_price(
    session: Session,
    product_key: str | None,
    price: float | None,
    source: str,
    condition: str | None = None,
) -> None:
    if not product_key or price is None or price <= 0:
        return
    session.add(
        PriceHistory(
            product_key=product_key,
            source=source,
            condition=condition,
            price=round(price, 2),
            observed_at=datetime.now(timezone.utc),
        )
    )


def price_medians(
    session: Session,
    product_key: str | None,
    *,
    current_price: float | None = None,
    days: int = 120,
) -> PriceContext:
    if not product_key:
        return PriceContext()
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = session.exec(
        select(PriceHistory.price, PriceHistory.condition).where(
            PriceHistory.product_key == product_key,
            PriceHistory.observed_at >= since,
        )
    ).all()

    prices: list[float] = []
    new_prices: list[float] = []
    used_prices: list[float] = []
    for price, condition in rows:
        if not price or price <= 0:
            continue
        prices.append(float(price))
        if condition == "new":
            new_prices.append(float(price))
        elif condition == "used":
            used_prices.append(float(price))

    # A single ad must not pull its own reference down.
    if current_price is not None and prices:
        try:
            prices.remove(min(prices, key=lambda p: abs(p - current_price)))
            if current_price in new_prices:
                new_prices.remove(current_price)
            if current_price in used_prices:
                used_prices.remove(current_price)
        except ValueError:
            pass

    median_new = _trimmed_median(new_prices)
    median_used = _trimmed_median(used_prices)
    median_all = _trimmed_median(prices)
    reference = median_used or median_new or median_all
    source = "median_used" if median_used else "median_new" if median_new else ("median" if median_all else "none")
    return PriceContext(
        reference=reference,
        new_price=median_new,
        median=median_used,
        median_new=median_new,
        samples=len(prices),
        source=source,
    )


# Backwards-compatible alias used by older code/tests.
def price_context(session: Session, product_key: str | None, *, current_price: float | None = None, days: int = 120) -> PriceContext:
    return price_medians(session, product_key, current_price=current_price, days=days)


# --------------------------------------------------------------------------
# provider cache / cooldowns
# --------------------------------------------------------------------------

def _provider(session: Session, name: str) -> SourceHealth:
    row = session.get(SourceHealth, name)
    if row is None:
        row = SourceHealth(source=name)
        session.add(row)
        session.flush()
    return row


def _provider_ready(session: Session, name: str) -> bool:
    row = session.get(SourceHealth, name)
    if row is None or row.blocked_until is None:
        return True
    blocked = row.blocked_until
    if blocked.tzinfo is None:
        blocked = blocked.replace(tzinfo=timezone.utc)
    return blocked <= datetime.now(timezone.utc)


def _cooldown(message: str) -> timedelta:
    text = message.lower()
    if "keys" in text or "rejected" in text:
        return timedelta(hours=12)
    if "captcha" in text or "consent" in text:
        return timedelta(hours=6)
    if "limit" in text or "rate" in text:
        return timedelta(hours=2)
    return timedelta(minutes=30)


def _provider_failed(session: Session, name: str, message: str) -> None:
    row = _provider(session, name)
    row.last_run_at = datetime.now(timezone.utc)
    row.last_error = message[:1000]
    row.consecutive_failures = (row.consecutive_failures or 0) + 1
    row.blocked_until = datetime.now(timezone.utc) + _cooldown(message)
    row.blocked_reason = message[:300]
    session.add(row)
    log_event("WARNING", name, message, session=session)


def _provider_ok(session: Session, name: str) -> None:
    row = _provider(session, name)
    row.last_run_at = datetime.now(timezone.utc)
    row.last_success_at = datetime.now(timezone.utc)
    row.last_error = None
    row.consecutive_failures = 0
    row.blocked_until = None
    row.blocked_reason = None
    session.add(row)


def cache_key(query: str, product_key: str | None = None) -> str:
    return (fold(query) or fold(product_key or ""))[:120]


def _cached_reference(session: Session, key: str) -> PriceContext | None:
    row = session.get(ReferenceCache, key)
    if row is None:
        return None
    fetched = row.fetched_at
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - fetched > CACHE_TTL:
        return None
    return PriceContext(
        reference=row.price,
        new_price=row.price,
        samples=row.samples,
        source=row.source,
    )


def _store_reference(session: Session, key: str, price: float, source: str, name: str, url: str, samples: int) -> None:
    row = session.get(ReferenceCache, key)
    if row is None:
        row = ReferenceCache(key=key, price=price, source=source, product_name=name, url=url, samples=samples)
    else:
        row.price = price
        row.source = source
        row.product_name = name
        row.url = url
        row.samples = samples
        row.fetched_at = datetime.now(timezone.utc)
    session.add(row)


async def resolve_reference(
    session: Session,
    *,
    search_text: str,
    product_key: str | None,
    current_price: float | None,
    result,
) -> PriceContext:
    """Best available reference for one candidate; cheap on cache hits."""
    from app.runtime import runtime

    setting = runtime.settings
    medians = price_medians(session, product_key, current_price=current_price)
    key = cache_key(search_text, product_key)
    if not key or product_key is None:
        return medians

    if key in result.reference_memo:
        return result.reference_memo[key]

    if not setting.reference_lookup_enabled:
        result.reference_memo[key] = medians
        return medians

    cached = _cached_reference(session, key)
    if cached is not None:
        # Prefer the used median for display/scam scoring, keep the external
        # price as the "new" ceiling.
        cached.median = medians.median
        cached.median_new = medians.median_new
        if medians.median:
            cached.reference = medians.median
            cached.source = "median_used"
        result.reference_memo[key] = cached
        return cached

    if result.reference_lookups >= MAX_LOOKUPS_PER_RUN:
        return medians

    providers = []
    from app.sources.ebay import configured as ebay_configured
    from app.sources.ebay import reference_prices as ebay_reference

    if ebay_configured(setting):
        providers.append(("ebay", EBAY_PROVIDER, lambda: ebay_reference(setting, search_text)))
    from app.sources.amazon import reference_prices as amazon_reference

    providers.append(("amazon", AMAZON_PROVIDER, lambda: amazon_reference(search_text)))

    for label, health_key, call in providers:
        if not _provider_ready(session, health_key):
            continue
        result.reference_lookups += 1
        try:
            outcome = await asyncio.wait_for(call(), timeout=PROVIDER_TIMEOUT)
        except asyncio.TimeoutError:
            _provider_failed(session, health_key, f"{label}: timed out after {PROVIDER_TIMEOUT}s")
            continue
        except Exception as exc:
            _provider_failed(session, health_key, f"{label}: {exc}")
            continue
        if outcome is None:
            _provider_ok(session, health_key)
            continue
        price, name, samples = outcome
        _provider_ok(session, health_key)
        _store_reference(session, key, price, label, name, "", samples)
        context = PriceContext(
            reference=medians.median or price,
            new_price=price,
            median=medians.median,
            median_new=medians.median_new,
            samples=samples,
            source="median_used" if medians.median else label,
        )
        result.reference_memo[key] = context
        log_event(
            "INFO",
            "reference",
            f"{label}: new price {price:.0f} € for {search_text!r} ({samples} offers)",
            session=session,
        )
        return context

    result.reference_memo[key] = medians
    return medians
