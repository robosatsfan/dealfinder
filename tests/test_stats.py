from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db.models import Listing, Search
from app.web.stats import build_stats, is_wanted_ad, price_stats


def _listing(
    search: Search,
    *,
    external_id: str,
    title: str,
    price: float | None,
    status: str = "new",
    reason: str | None = None,
    first_seen: datetime | None = None,
    source: str = "kleinanzeigen",
) -> Listing:
    return Listing(
        search_id=search.id,
        source=source,
        external_id=external_id,
        url=f"https://example.org/{external_id}",
        title=title,
        price=price,
        status=status,
        reason=reason,
        first_seen=first_seen or datetime.now(timezone.utc),
    )


def test_price_stats_percentiles():
    stats = price_stats([100, 200, 300, 400])
    assert stats.count == 4
    assert stats.minimum == 100
    assert stats.p25 == 175
    assert stats.median == 250
    assert stats.p75 == 325
    assert stats.maximum == 400
    assert price_stats([]).has_data is False


def test_wanted_ad_detection_uses_reason_and_title():
    row = Listing(source="kleinanzeigen", external_id="1", url="x", title="RTX 3090", price=1)
    row.reason = "wanted ad, not an offer"
    assert is_wanted_ad(row)

    row.reason = None
    row.title = "Suche RTX 3090"
    assert is_wanted_ad(row)

    row.title = "Verkaufe RTX 3090"
    assert not is_wanted_ad(row)


def test_build_stats_groups_offers_and_demand(session):
    search = Search(name="RTX 3090", query="rtx 3090", sources=["kleinanzeigen"])
    other = Search(name="PS5", query="ps5", sources=["kleinanzeigen"])
    session.add(search)
    session.add(other)
    session.commit()
    session.refresh(search)
    session.refresh(other)

    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    rows = [
        _listing(search, external_id="a", title="RTX 3090 ASUS", price=500,
                 status="notified", first_seen=now - timedelta(days=1)),
        _listing(search, external_id="b", title="RTX 3090 MSI", price=700,
                 status="filtered", reason="price above limit", first_seen=now - timedelta(days=2)),
        _listing(search, external_id="c", title="RTX 3090 defekt", price=100,
                 status="scam", first_seen=now - timedelta(days=3)),
        _listing(search, external_id="d", title="Suche RTX 3090", price=800,
                 status="filtered", reason="wanted ad, not an offer", first_seen=now - timedelta(days=1)),
        _listing(search, external_id="e", title="Suche RTX 3090", price=1000,
                 status="filtered", first_seen=now - timedelta(days=1)),
        _listing(other, external_id="f", title="PS5", price=300,
                 status="new", first_seen=now - timedelta(days=4)),
    ]
    for row in rows:
        session.add(row)
    session.commit()

    report = build_stats(session, days=30, now=now)
    assert report.offers == 4
    assert report.wanted == 2
    assert report.deals == 1
    assert report.scam == 1
    assert report.filtered == 1
    assert report.demand_per_100 == 50
    assert report.demand_label == "balanced"
    assert report.prices.median == 400
    assert report.price_chart is not None
    assert report.activity_chart is not None
    assert len(report.rows) == 2

    rtx = next(row for row in report.rows if row.name == "RTX 3090")
    assert rtx.offers == 3
    assert rtx.wanted == 2
    assert rtx.deals == 1
    assert rtx.prices.minimum == 100
    assert rtx.prices.maximum == 700
    assert rtx.prices.median == 500
    assert rtx.demand_per_100 == 67
    assert rtx.range_bar is not None

    scoped = build_stats(session, days=30, search_id=search.id, now=now)
    assert scoped.scope_name == "RTX 3090"
    assert len(scoped.rows) == 1
    assert scoped.offers == 3
    assert scoped.wanted == 2
    assert scoped.price_chart is not None


def test_demand_is_not_measured_on_sources_without_wanted_ads(session):
    search = Search(name="eBay only", query="thinkpad", sources=["ebay"])
    session.add(search)
    session.commit()
    session.refresh(search)
    session.add(
        _listing(search, external_id="e1", title="ThinkPad T14", price=500, source="ebay")
    )
    session.commit()

    report = build_stats(session, days=30, search_id=search.id)
    assert report.offers == 1
    assert report.wanted == 0
    assert report.demand_offers == 0
    assert report.demand_per_100 is None
    assert report.demand_label == "not measured"
    assert report.rows[0].demand_label == "not measured"


def test_build_stats_empty(session):
    report = build_stats(session, days=7)
    assert report.rows == []
    assert report.offers == 0
    assert report.wanted == 0
    assert report.has_data is False
    assert report.price_chart is None
    assert report.activity_chart is None
    assert report.demand_label == "no data"


def test_stats_page_renders(client, session):
    search = Search(name="ThinkPad", query="thinkpad", sources=["kleinanzeigen"])
    session.add(search)
    session.commit()
    session.refresh(search)
    session.add(
        _listing(search, external_id="p1", title="ThinkPad T14", price=450, status="notified")
    )
    session.add(
        _listing(
            search,
            external_id="p2",
            title="Suche ThinkPad",
            price=500,
            status="filtered",
            reason="wanted ad, not an offer",
        )
    )
    session.commit()

    page = client.get("/stats")
    assert page.status_code == 200
    assert "Statistics" in page.text
    assert "ThinkPad" in page.text
    assert "Market demand" in page.text
    assert "100 per 100 offers" in page.text

    page = client.get(f"/stats?search_id={search.id}&days=90")
    assert page.status_code == 200
    assert "ThinkPad" in page.text
    assert "Last 90 days" in page.text
