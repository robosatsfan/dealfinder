"""Market statistics for the Statistics page.

The numbers are deliberately simple and explainable:

* **Offers** — stored listings that are real sale offers.
* **Wanted ads** — Kleinanzeigen “Suche …” ads. They are not deals; they are a
  free, local demand signal. The demand index is wanted ads per 100 offers.
* **Prices** — only real offers with a positive price are used. A listing is
  counted for the search that first saw it (the pipeline stores it once).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db.models import Listing, Search
from app.pipeline.filters import WANTED_IN_DESCRIPTION_RE, WANTED_RE
from app.pipeline.normalize import fold
from app.util import as_local
from app.web.charts import Chart, GroupedBarChart, grouped_bar_chart, line_chart

# Only marketplaces that publish buyer-side wanted ads can measure demand.
DEMAND_SOURCES = {"kleinanzeigen"}


# ---------------------------------------------------------------------------
# stats primitives
# ---------------------------------------------------------------------------


def is_wanted_ad(listing: Listing) -> bool:
    """Identify buyer-side “Suche …” ads, including older rows.

    The pipeline stores them with reason “wanted ad, not an offer”. The title
    fallback keeps the page correct for rows created before that reason was
    added.
    """
    reason = (listing.reason or "").lower()
    if "wanted ad" in reason:
        return True
    if WANTED_RE.search(fold(listing.title)):
        return True
    description = fold((listing.description or "")[:120])
    return bool(description and WANTED_IN_DESCRIPTION_RE.search(description))


@dataclass
class PriceStats:
    count: int = 0
    minimum: float | None = None
    p25: float | None = None
    median: float | None = None
    p75: float | None = None
    maximum: float | None = None
    mean: float | None = None

    @property
    def has_data(self) -> bool:
        return self.count > 0

    @property
    def spread(self) -> str:
        if self.count == 0:
            return "—"
        if self.count == 1:
            assert self.median is not None
            return f"{self.median:g} €"
        assert self.p25 is not None and self.p75 is not None
        return f"{self.p25:g} – {self.p75:g} €"


def _quantile(sorted_values: list[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = position - lower
    value = sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction
    return round(value, 2)


def price_stats(prices: list[float]) -> PriceStats:
    values = sorted(float(price) for price in prices if price and price > 0)
    if not values:
        return PriceStats()
    return PriceStats(
        count=len(values),
        minimum=round(values[0], 2),
        p25=_quantile(values, 0.25),
        median=round(statistics.median(values), 2),
        p75=_quantile(values, 0.75),
        maximum=round(values[-1], 2),
        mean=round(statistics.fmean(values), 2),
    )


@dataclass
class RangeBar:
    """Ready-to-render positions in percent of the global price scale."""

    left: float
    width: float
    iqr_left: float
    iqr_width: float
    median_left: float


@dataclass
class SearchStats:
    search_id: int | None
    name: str
    query: str = ""
    enabled: bool = True
    last_run_at: datetime | None = None

    offers: int = 0
    wanted: int = 0
    demand_offers: int = 0
    deals: int = 0
    scam: int = 0
    filtered: int = 0
    last_seen: datetime | None = None
    prices: PriceStats = field(default_factory=PriceStats)

    offer_pct: float = 0.0
    wanted_pct: float = 0.0
    range_bar: RangeBar | None = None

    @property
    def total_seen(self) -> int:
        return self.offers + self.wanted

    @property
    def demand_per_100(self) -> int | None:
        if self.demand_offers <= 0:
            return None
        return round(self.wanted / self.demand_offers * 100)

    @property
    def demand_label(self) -> str:
        if self.total_seen == 0:
            return "no data"
        if self.demand_offers == 0:
            return "demand only" if self.wanted else "not measured"
        ratio = self.wanted / self.demand_offers
        if ratio >= 0.75:
            return "high demand"
        if ratio >= 0.30:
            return "balanced"
        return "supply-heavy"

    @property
    def demand_class(self) -> str:
        label = self.demand_label
        if label in ("high demand", "demand only"):
            return "warn"
        if label == "balanced":
            return "ok"
        return "muted"


@dataclass
class DayStat:
    start: date
    label: str
    offers: int = 0
    wanted: int = 0
    prices: list[float] = field(default_factory=list)

    @property
    def median_price(self) -> float | None:
        if not self.prices:
            return None
        return round(statistics.median(self.prices), 2)


@dataclass
class StatsReport:
    days: int
    since: datetime
    scope_name: str
    scope_search_id: int | None
    searches: list[Search]
    rows: list[SearchStats]
    prices: PriceStats
    daily: list[DayStat]
    price_chart: Chart | None
    activity_chart: GroupedBarChart | None
    max_activity: int

    @property
    def offers(self) -> int:
        return sum(row.offers for row in self.rows)

    @property
    def wanted(self) -> int:
        return sum(row.wanted for row in self.rows)

    @property
    def demand_offers(self) -> int:
        return sum(row.demand_offers for row in self.rows)

    @property
    def deals(self) -> int:
        return sum(row.deals for row in self.rows)

    @property
    def scam(self) -> int:
        return sum(row.scam for row in self.rows)

    @property
    def filtered(self) -> int:
        return sum(row.filtered for row in self.rows)

    @property
    def offers_per_day(self) -> float:
        return round(self.offers / max(1, self.days), 2)

    @property
    def demand_per_100(self) -> int | None:
        if self.demand_offers <= 0:
            return None
        return round(self.wanted / self.demand_offers * 100)

    @property
    def demand_label(self) -> str:
        if self.offers + self.wanted == 0:
            return "no data"
        if self.demand_offers == 0:
            return "demand only" if self.wanted else "not measured"
        ratio = self.wanted / self.demand_offers
        if ratio >= 0.75:
            return "high demand"
        if ratio >= 0.30:
            return "balanced"
        return "supply-heavy"

    @property
    def has_data(self) -> bool:
        return bool(self.offers or self.wanted)


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------


def _bucket_start(day: date, mode: str) -> date:
    if mode == "week":
        return day - timedelta(days=day.weekday())
    if mode == "month":
        return day.replace(day=1)
    return day


def _bucket_mode(days: int) -> str:
    if days <= 45:
        return "day"
    if days <= 180:
        return "week"
    return "month"


def _next_bucket(start: date, mode: str) -> date:
    if mode == "week":
        return start + timedelta(days=7)
    if mode == "month":
        year = start.year + (1 if start.month == 12 else 0)
        month = 1 if start.month == 12 else start.month + 1
        return start.replace(year=year, month=month, day=1)
    return start + timedelta(days=1)


def _bucket_label(start: date, mode: str) -> str:
    if mode == "week":
        return f"W{start.isocalendar().week:02d}"
    if mode == "month":
        return start.strftime("%m/%Y")
    return start.strftime("%d.%m.")


def _buckets(since: datetime, now: datetime, mode: str) -> dict[date, DayStat]:
    first = _bucket_start(as_local(since).date(), mode)  # type: ignore[union-attr]
    last = _bucket_start(as_local(now).date(), mode)  # type: ignore[union-attr]
    buckets: dict[date, DayStat] = {}
    cursor = first
    guard = 0
    while cursor <= last and guard < 800:
        buckets[cursor] = DayStat(start=cursor, label=_bucket_label(cursor, mode))
        cursor = _next_bucket(cursor, mode)
        guard += 1
    return buckets


def _classify(
    listings: list[Listing],
) -> tuple[list[float], int, int, int, int, int, int, datetime | None]:
    """Return (prices, offers, wanted, demand_offers, deals, scam, filtered, last_seen)."""
    prices: list[float] = []
    offers = wanted = demand_offers = deals = scam = filtered = 0
    last_seen: datetime | None = None
    for listing in listings:
        stamp = listing.first_seen
        if stamp is not None:
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if last_seen is None or stamp > last_seen:
                last_seen = stamp
        if is_wanted_ad(listing):
            wanted += 1
            continue
        offers += 1
        if listing.source in DEMAND_SOURCES:
            demand_offers += 1
        if listing.price is not None and listing.price > 0:
            prices.append(float(listing.price))
        if listing.status == "notified":
            deals += 1
        elif listing.status == "scam":
            scam += 1
        elif listing.status == "filtered":
            filtered += 1
    return prices, offers, wanted, demand_offers, deals, scam, filtered, last_seen


def _range_bar(prices: PriceStats, scale_min: float, scale_max: float) -> RangeBar | None:
    if not prices.has_data:
        return None
    assert prices.minimum is not None and prices.maximum is not None
    assert prices.p25 is not None and prices.p75 is not None and prices.median is not None

    span = scale_max - scale_min
    if span > 0:
        def position(value: float) -> float:
            # Inset the shared scale so the cheapest and most expensive row
            # do not sit on the edges of the track.
            return 5 + (value - scale_min) / span * 90
    else:
        def position(value: float) -> float:
            return 50

    left = position(prices.minimum)
    right = position(prices.maximum)
    return RangeBar(
        left=round(left, 2),
        width=round(max(0.6, right - left), 2),
        iqr_left=round(position(prices.p25), 2),
        iqr_width=round(max(0.6, position(prices.p75) - position(prices.p25)), 2),
        median_left=round(position(prices.median), 2),
    )


def build_stats(
    session: Session,
    *,
    days: int = 30,
    search_id: int | None = None,
    now: datetime | None = None,
) -> StatsReport:
    days = max(1, min(730, days))
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    since = now - timedelta(days=days)

    searches = session.exec(
        select(Search).order_by(Search.enabled.desc(), Search.name)
    ).all()
    selected = next((s for s in searches if s.id == search_id), None)
    if search_id is not None and selected is None:
        search_id = None

    stmt = select(Listing).where(Listing.first_seen >= since)
    if search_id is not None:
        stmt = stmt.where(Listing.search_id == search_id)
    listings = session.exec(stmt).all()

    groups: dict[int | None, list[Listing]] = {}
    for listing in listings:
        groups.setdefault(listing.search_id, []).append(listing)

    rows: list[SearchStats] = []
    for search in searches:
        if search_id is not None and search.id != search_id:
            continue
        items = groups.get(search.id, [])
        prices, offers, wanted, demand_offers, deals, scam, filtered, last_seen = _classify(items)
        rows.append(
            SearchStats(
                search_id=search.id,
                name=search.name,
                query=search.query,
                enabled=search.enabled,
                last_run_at=search.last_run_at,
                offers=offers,
                wanted=wanted,
                demand_offers=demand_offers,
                deals=deals,
                scam=scam,
                filtered=filtered,
                last_seen=last_seen,
                prices=price_stats(prices),
            )
        )

    # Listings kept after their search was deleted still belong in the totals.
    unassigned = groups.get(None, [])
    if search_id is None and unassigned:
        prices, offers, wanted, demand_offers, deals, scam, filtered, last_seen = _classify(unassigned)
        rows.append(
            SearchStats(
                search_id=None,
                name="Unassigned",
                query="search deleted",
                enabled=False,
                offers=offers,
                wanted=wanted,
                demand_offers=demand_offers,
                deals=deals,
                scam=scam,
                filtered=filtered,
                last_seen=last_seen,
                prices=price_stats(prices),
            )
        )

    rows.sort(key=lambda row: (row.total_seen, row.prices.count), reverse=True)

    # Shared scales for the inline bars.
    max_activity = max((max(row.offers, row.wanted) for row in rows), default=0)
    for row in rows:
        if max_activity:
            row.offer_pct = round(row.offers / max_activity * 100, 1)
            row.wanted_pct = round(row.wanted / max_activity * 100, 1)

    live_prices = [
        price
        for row in rows
        for price in ([row.prices.minimum, row.prices.maximum] if row.prices.has_data else [])
        if price is not None
    ]
    scale_min = min(live_prices, default=0)
    scale_max = max(live_prices, default=0)
    for row in rows:
        row.range_bar = _range_bar(row.prices, scale_min, scale_max)

    scoped = [listing for listing in listings]
    all_prices, _, _, _, _, _, _, _ = _classify(scoped)
    overall_prices = price_stats(all_prices)

    # Daily / weekly / monthly activity in the current scope.
    mode = _bucket_mode(days)
    buckets = _buckets(since, now, mode)
    for listing in scoped:
        local_day = as_local(listing.first_seen)
        if local_day is None:
            continue
        key = _bucket_start(local_day.date(), mode)
        bucket = buckets.get(key)
        if bucket is None:
            continue
        if is_wanted_ad(listing):
            bucket.wanted += 1
        else:
            bucket.offers += 1
            if listing.price is not None and listing.price > 0:
                bucket.prices.append(float(listing.price))

    daily = list(buckets.values())
    price_points = [
        (
            datetime.combine(bucket.start, datetime.min.time(), tzinfo=now.tzinfo),
            bucket.median_price,
        )
        for bucket in daily
        if bucket.median_price is not None
    ]
    price_chart = line_chart(price_points, median=overall_prices.median)

    activity_chart = grouped_bar_chart(
        [bucket.label for bucket in daily],
        [
            ("Offers", [bucket.offers for bucket in daily], "var(--pico-primary)"),
            ("Wanted ads", [bucket.wanted for bucket in daily], "#d9a400"),
        ],
    )

    return StatsReport(
        days=days,
        since=since,
        scope_name=selected.name if selected is not None else "All searches",
        scope_search_id=search_id,
        searches=searches,
        rows=rows,
        prices=overall_prices,
        daily=daily,
        price_chart=price_chart,
        activity_chart=activity_chart,
        max_activity=max_activity,
    )
