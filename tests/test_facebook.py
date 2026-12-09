"""Offline tests for the Facebook Marketplace source.

Fixtures are sanitised copies of the live page structure captured on 2026-12-09:
seller names, ids and photo URLs are dummy values, the shape is unchanged.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.runtime import runtime
from app.sources import get_source
from app.sources.base import Listing, SearchQuery, Seller, SourceError
from app.sources.facebook import (
    FacebookSource,
    _LayoutChanged,
    _safe_url,
    build_search_url,
    detect_wall,
    parse_detail_page,
    parse_search_page,
)
from app.sources.facebook_apify import (
    _consume_run,
    fetch_dataset,
    parse_items,
)
from app.sources.geo import (
    _CityCandidate,
    _pick_candidate,
    city_page_for_plz,
    flush_geo_cache,
    lookup_plz,
)
from app.sources.http import Blocked
from app.pipeline.scam_rules import ScamContext, evaluate

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def blocked() -> Blocked:
    return Blocked("blocked", datetime.now(timezone.utc) + timedelta(hours=1), 403)


# --------------------------------------------------------------------------
# search parsing
# --------------------------------------------------------------------------

def test_parse_search_page_fields_and_skips():
    listings = parse_search_page(load("facebook_search.html"))
    by_id = {item.external_id: item for item in listings}

    # The busiest feed_units wins; sold/pending/hidden/duplicate/off-site are gone.
    assert set(by_id) == {"900000000000001", "900000000000005"}

    first = by_id["900000000000001"]
    assert first.source == "facebook"
    assert first.price == 320.0
    assert first.currency == "EUR"
    assert first.title == "iPhone 14 Pro Max 128 GB"
    assert first.url == "https://www.facebook.com/marketplace/item/900000000000001/"
    assert first.location == "Berlin"
    assert first.image_url == "https://scontent.example/fb/900000000000001.jpg"
    assert first.posted_at is not None and first.posted_at.tzinfo is not None
    assert first.extra["shipping_available"] is False
    assert first.extra["pickup_only"] is True
    assert "iPhone 14 Pro Max" in first.extra["card_text"]
    assert first.seller is not None and first.seller.id
    assert first.seller.name is None

    second = by_id["900000000000005"]
    assert second.price == 250.0
    assert second.extra["shipping_available"] is True
    assert second.extra["pickup_only"] is False

    assert "Alice Example Seller" not in repr(listings)
    assert "Carol Shipping Seller" not in repr(listings)
    assert "evil.example" not in repr(listings)


def test_parse_search_page_ignores_offsite_links():
    assert _safe_url("https://evil.example/marketplace/item/1") is None
    assert _safe_url("https://www.facebook.com/marketplace/item/1") is not None
    listings = parse_search_page(load("facebook_search.html"))
    assert all("evil.example" not in item.url for item in listings)


# --------------------------------------------------------------------------
# detail parsing
# --------------------------------------------------------------------------

def test_parse_detail_page_fields():
    detail = parse_detail_page(load("facebook_detail.html"))
    assert detail["title"] == "iPhone 14 Pro Max 128 GB"
    assert detail["price"] == 320.0
    assert detail["currency"] == "EUR"
    assert detail["condition"] == "used"
    assert detail["shipping_price"] == 4.99
    assert detail["shipping_available"] is True
    assert detail["pickup_only"] is False
    assert detail["location"] == "Berlin, BE"
    assert detail["description"].startswith("Sehr guter Zustand.")
    assert len(detail["images"]) == 3
    assert detail["posted_at"] is not None
    seller = detail["seller"]
    assert seller is not None
    assert seller.id and seller.name is None
    assert seller.since == "2020-09-13"
    assert seller.rating_count == 12
    assert seller.rating_avg == 4.8
    assert seller.is_private is True


def test_detail_private_ratings_become_none():
    detail = parse_detail_page(load("facebook_detail_private.html"))
    assert detail["seller"] is not None
    assert detail["seller"].rating_count is None
    assert detail["seller"].rating_avg is None


def test_detail_never_contains_seller_name():
    detail = parse_detail_page(load("facebook_detail.html"))
    assert "Bob Private Seller" not in repr(detail)


def test_detail_og_fallback():
    detail = parse_detail_page(load("facebook_detail_og.html"))
    assert detail["title"] == "OG fallback iPhone 13"
    assert detail["description"] == "Beschreibung aus OpenGraph."
    assert detail["image_url"] == "https://scontent.example/fb/og.jpg"


async def test_detail_error_route_raises_source_error(monkeypatch):
    class FakeHTTP:
        async def get(self, *args, **kwargs):
            return "<html><body>CometErrorRoute</body></html>", "https://www.facebook.com/marketplace/item/1/"

    monkeypatch.setattr("app.sources.facebook.get_http", lambda: FakeHTTP())
    listing = Listing(
        source="facebook",
        external_id="1",
        url="https://www.facebook.com/marketplace/item/1/",
        title="x",
    )
    with pytest.raises(SourceError):
        await FacebookSource().fetch_details(listing)


# --------------------------------------------------------------------------
# walls and URLs
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "name",
    ["facebook_login_wall.html", "facebook_checkpoint.html", "facebook_consent.html"],
)
def test_walls_are_detected(name):
    assert detect_wall(load(name)) is not None


def test_wall_detected_from_final_url():
    assert detect_wall("<html></html>", "https://www.facebook.com/login/?next=x") is not None
    assert detect_wall("<html></html>", "https://www.facebook.com/checkpoint/1/") is not None
    assert detect_wall("<html></html>", "https://www.facebook.com/consent/?next=x") is not None


def test_build_search_url():
    url = build_search_url(
        SearchQuery(query="iphone", min_price=100, max_price=450.5, radius_km=999),
        "111175118906315",
    )
    assert url.startswith("https://www.facebook.com/marketplace/111175118906315/search/?")
    assert "query=iphone" in url
    assert "minPrice=100" in url
    assert "maxPrice=450.5" in url
    assert "radius=500" in url
    assert "sortBy=creation_time_descend" in url
    assert "exact=false" in url
    assert "locale=de_DE" in url

    tiny = build_search_url(SearchQuery(query="x", radius_km=1), "berlin")
    assert "radius=1" in tiny

    no_radius = build_search_url(SearchQuery(query="x"), "berlin")
    assert "radius=" not in no_radius


# --------------------------------------------------------------------------
# geo / PLZ
# --------------------------------------------------------------------------

def test_lookup_plz():
    place = lookup_plz("10115")
    assert place is not None
    assert place.place == "Berlin"
    assert 52 < place.lat < 53
    assert 13 < place.lng < 14
    assert lookup_plz("") is None

    # The PLZ from the bug report is present in the bundled extract.
    mainaschaff = lookup_plz("63814")
    assert mainaschaff is not None
    assert mainaschaff.place == "Mainaschaff"


def test_plz_data_is_tracked_in_git():
    """The PLZ extract must be committed, not just present in the working tree."""
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists():
        pytest.skip("not a git checkout")

    import subprocess

    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "app/data/plz_de.csv.gz"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, "app/data/plz_de.csv.gz is not tracked by git"


def test_nearest_city_page_and_50km_cutoff():
    near = _CityCandidate("near", 52.52, 13.40, "Berlin", "Stadt")
    far = _CityCandidate("far", 48.13, 11.57, "München", "Stadt")
    assert _pick_candidate([far, near], 52.53, 13.38).page_id == "near"
    assert _pick_candidate([far], 52.53, 13.38) is None


async def test_geo_cache_hit(monkeypatch):
    calls = []

    async def fake_candidates(place):
        calls.append(place)
        return [
            _CityCandidate("111175118906315", 52.518391, 13.401251, "Berlin", "Stadt"),
            _CityCandidate("other", 48.13, 11.57, "München", "Stadt"),
        ]

    monkeypatch.setattr("app.sources.geo.fetch_city_candidates", fake_candidates)
    first = await city_page_for_plz("10115")
    second = await city_page_for_plz("10115")
    assert first.page_id == "111175118906315"
    assert first.from_cache is False
    assert second.from_cache is True
    assert calls == ["Berlin"]

    flush_geo_cache()
    from app.db.models import GeoCache
    from app.db.session import session_scope

    with session_scope() as session:
        row = session.get(GeoCache, "fb-city:10115")
        assert row is not None and row.page_id == "111175118906315"


async def test_geo_fallback_slug_when_lookup_fails(monkeypatch):
    async def broken(place):
        raise ValueError("graphql broke")

    monkeypatch.setattr("app.sources.geo.fetch_city_candidates", broken)
    target = await city_page_for_plz("10115")
    assert target.page_id == "berlin"
    assert target.label == "Berlin"


async def test_geo_missing_data_falls_back_to_facebook_plz(monkeypatch):
    """An install without app/data must still resolve valid German PLZs."""
    async def fake_candidates(query):
        assert query == "63814"
        return [
            _CityCandidate(
                "63814-page", 49.9817, 9.09, "63814 Mainaschaff", "Mainaschaff · 10 Personen"
            )
        ]

    monkeypatch.setattr("app.sources.geo.lookup_plz", lambda value: None)
    monkeypatch.setattr("app.sources.geo.fetch_city_candidates", fake_candidates)
    target = await city_page_for_plz("63814")
    assert target.page_id == "63814-page"
    assert "63814" in target.label


async def test_geo_unknown_plz_raises_source_error(monkeypatch):
    async def none(query):
        return []

    monkeypatch.setattr("app.sources.geo.lookup_plz", lambda value: None)
    monkeypatch.setattr("app.sources.geo.fetch_city_candidates", none)
    with pytest.raises(SourceError) as excinfo:
        await city_page_for_plz("99999")
    assert "could not resolve" in str(excinfo.value)


async def test_run_search_caches_geo_without_locking_the_db(monkeypatch):
    """Regression: the city lookup must not write from a second connection
    while the run session holds SQLite's write lock (database is locked)."""
    from app.db.models import GeoCache, Search
    from app.db.session import session_scope
    from app.pipeline.runner import run_search

    runtime.update_settings(fb_mode="http", fb_default_plz="63814")

    async def fake_candidates(place):
        assert place == "63814"
        return [
            _CityCandidate(
                "107924305897642", 49.97746, 9.08538, "Mainaschaff", "Mainaschaff · 10 Personen"
            )
        ]

    monkeypatch.setattr("app.sources.geo.fetch_city_candidates", fake_candidates)
    # Serve 63814 from the Facebook fallback, like an install without the data.
    monkeypatch.setattr("app.sources.geo.lookup_plz", lambda value: None)

    class FailingHTTP:
        async def get(self, *args, **kwargs):
            raise SourceError("offline in test")

    monkeypatch.setattr("app.sources.facebook.get_http", lambda: FailingHTTP())

    class FirstSource:
        """Returns one listing so the run session flushes and takes the write
        lock before the Facebook source resolves its city page."""

        async def search(self, query):
            return [
                Listing(
                    source="kleinanzeigen",
                    external_id="k1",
                    url="https://example.com/k1",
                    title="junk iPhone",
                    price=10.0,
                )
            ]

    real_get_source = get_source

    def fake_get_source(source_id):
        return FirstSource() if source_id == "kleinanzeigen" else real_get_source(source_id)

    monkeypatch.setattr("app.pipeline.runner.get_source", fake_get_source)

    with session_scope() as session:
        search = Search(
            name="FB 63814",
            sources=["kleinanzeigen", "facebook"],
            query="iphone",
            exclude_keywords="junk",
        )
        session.add(search)
        session.flush()
        search_id = search.id

    result = await run_search(search_id, notify=True)

    assert not any("database is locked" in error for error in result.errors), result.errors
    with session_scope() as session:
        row = session.get(GeoCache, "fb-city:63814")
        assert row is not None and row.page_id == "107924305897642"


# --------------------------------------------------------------------------
# Apify
# --------------------------------------------------------------------------

def test_apify_fixture_mapping():
    items = json.loads(load("facebook_apify.json"))
    listings = parse_items(items)
    by_id = {item.external_id: item for item in listings}
    assert set(by_id) == {"900000000000101", "900000000000102"}

    first = by_id["900000000000101"]
    assert first.price == 310.0
    assert first.title == "iPhone 14 Pro 256 GB"
    assert first.seller is not None and first.seller.since == "2020-09-13"
    assert first.seller.rating_count == 5
    assert first.extra["details_fetched"] is True
    assert "Apify Seller One" not in repr(listings)

    second = by_id["900000000000102"]
    assert second.extra["shipping_available"] is True
    assert len(second.images) == 2


async def test_apify_http_call_mapping(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return json.loads(load("facebook_apify.json"))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return FakeResponse()

    monkeypatch.setattr("app.sources.facebook_apify.httpx.AsyncClient", FakeClient)
    runtime.update_settings(
        apify_token="apify-test-token",
        apify_actor="apify/facebook-marketplace-scraper",
        apify_max_items_per_run=7,
        apify_max_runs_per_day=10,
    )
    items = await fetch_dataset(
        runtime.settings, "https://www.facebook.com/marketplace/111/search/?query=x"
    )
    assert len(items) == 3
    assert "apify~facebook-marketplace-scraper/run-sync-get-dataset-items" in captured["url"]
    assert captured["params"]["token"] == "apify-test-token"
    assert captured["json"]["resultsLimit"] == 7
    assert captured["json"]["includeListingDetails"] is True
    assert captured["json"]["startUrls"][0]["url"].startswith("https://www.facebook.com/marketplace/")


def test_apify_daily_cap():
    runtime.update_settings(apify_token="token", apify_max_runs_per_day=1)
    _consume_run(runtime.settings)
    with pytest.raises(SourceError) as excinfo:
        _consume_run(runtime.settings)
    assert "cap" in str(excinfo.value).lower()


# --------------------------------------------------------------------------
# mode switching
# --------------------------------------------------------------------------

async def test_search_login_wall_raises_two_hour_block(monkeypatch):
    from app.sources.geo import CityTarget

    runtime.update_settings(fb_mode="http", fb_default_plz="10115")

    async def fake_target(plz):
        return CityTarget("111", 52.5, 13.4, "Berlin", "Berlin")

    class FakeHTTP:
        async def get(self, *args, **kwargs):
            return load("facebook_login_wall.html"), "https://www.facebook.com/login/?next=x"

    monkeypatch.setattr("app.sources.geo.city_page_for_plz", fake_target)
    monkeypatch.setattr("app.sources.facebook.get_http", lambda: FakeHTTP())
    started = datetime.now(timezone.utc)
    with pytest.raises(Blocked) as excinfo:
        await FacebookSource().search(SearchQuery(query="x", plz="10115"))
    assert "login wall" in str(excinfo.value).lower()
    assert excinfo.value.until >= started + timedelta(hours=1, minutes=59)


async def test_auto_mode_falls_back_to_apify_when_blocked(monkeypatch):
    runtime.update_settings(fb_mode="auto", apify_token="token")
    calls = []

    async def fake_apify(query, plz):
        calls.append((query.query, plz))
        return [Listing(source="facebook", external_id="1", url="https://www.facebook.com/marketplace/item/1/", title="x")]

    monkeypatch.setattr("app.sources.facebook_apify.search", fake_apify)
    source = FacebookSource()

    async def fake_http(query):
        raise blocked()

    monkeypatch.setattr(source, "_search_http", fake_http)
    listings = await source.search(SearchQuery(query="iphone", plz="10115"))
    assert len(listings) == 1
    assert calls == [("iphone", "10115")]


async def test_auto_mode_falls_back_on_layout_change(monkeypatch):
    runtime.update_settings(fb_mode="auto", apify_token="token")
    calls = []

    async def fake_apify(query, plz):
        calls.append(plz)
        return []

    monkeypatch.setattr("app.sources.facebook_apify.search", fake_apify)
    source = FacebookSource()

    async def fake_http(query):
        raise _LayoutChanged("layout changed")

    monkeypatch.setattr(source, "_search_http", fake_http)
    assert await source.search(SearchQuery(query="x", plz="10115")) == []
    assert calls == ["10115"]


async def test_auto_mode_passes_block_through_without_token(monkeypatch):
    runtime.update_settings(fb_mode="auto", apify_token="")
    source = FacebookSource()

    async def fake_http(query):
        raise blocked()

    monkeypatch.setattr(source, "_search_http", fake_http)
    with pytest.raises(Blocked):
        await source.search(SearchQuery(query="x", plz="10115"))


async def test_http_mode_never_uses_apify(monkeypatch):
    runtime.update_settings(fb_mode="http", apify_token="token")
    called = []

    async def fake_apify(query, plz):
        called.append(True)
        return []

    monkeypatch.setattr("app.sources.facebook_apify.search", fake_apify)
    source = FacebookSource()

    async def fake_http(query):
        raise blocked()

    monkeypatch.setattr(source, "_search_http", fake_http)
    with pytest.raises(Blocked):
        await source.search(SearchQuery(query="x", plz="10115"))
    assert called == []


async def test_facebook_needs_plz(monkeypatch):
    runtime.update_settings(fb_default_plz="", fb_mode="http")
    source = FacebookSource()
    with pytest.raises(SourceError) as excinfo:
        await source.search(SearchQuery(query="x"))
    assert "PLZ" in str(excinfo.value)


def test_source_is_registered():
    assert get_source("facebook").name == "facebook"


# --------------------------------------------------------------------------
# scam rules and UI
# --------------------------------------------------------------------------

def test_new_facebook_seller_triggers_rule_but_private_ratings_do_not():
    listing = Listing(
        source="facebook",
        external_id="1",
        url="https://www.facebook.com/marketplace/item/1/",
        title="iPhone",
        price=300,
        seller=Seller(id="hash", name=None, since=date.today().isoformat(), rating_count=None),
        images=["a", "b"],
    )
    assessment = evaluate(listing, ScamContext())
    assert "seller_new_account" in assessment.triggered
    assert "seller_no_ratings" not in assessment.triggered

    listing.seller.rating_count = 0
    assessment = evaluate(listing, ScamContext())
    assert "seller_no_ratings" in assessment.triggered


def test_settings_page_and_search_form_show_facebook(client):
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "Facebook Marketplace" in settings.text
    assert 'name="fb_default_plz"' in settings.text
    assert 'name="fb_mode"' in settings.text
    assert 'name="apify_token"' in settings.text

    form = client.get("/searches/new")
    assert form.status_code == 200
    assert "Facebook Marketplace" in form.text
    assert 'value="facebook"' in form.text
