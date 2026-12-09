from __future__ import annotations

from app.db.models import Search
from app.pipeline.filters import hard_filter
from app.sources.base import Listing, Seller


def make_search(**kw) -> Search:
    defaults = dict(name="t", query="rtx", sources=["kleinanzeigen"], max_price=None)
    defaults.update(kw)
    return Search(**defaults)


def make_listing(**kw) -> Listing:
    defaults = dict(
        source="kleinanzeigen",
        external_id="1",
        url="https://www.kleinanzeigen.de/s-anzeige/x/1",
        title="NVIDIA GeForce RTX 4070 Super",
        price=400.0,
        condition="used",
        extra={"shipping_available": True, "pickup_only": False},
    )
    defaults.update(kw)
    return Listing(**defaults)


def test_exclude_keyword_drops():
    search = make_search(exclude_keywords="defekt, mining")
    reason = hard_filter(make_listing(title="RTX 4070 Super defekt"), search)
    assert reason and "excluded keyword" in reason


def test_include_keyword_requires_a_match():
    search = make_search(include_keywords="super, ti")
    assert hard_filter(make_listing(title="RTX 4070 Super"), search) is None
    assert hard_filter(make_listing(title="RTX 4070"), search) == "missing required keyword"


def test_price_limits():
    search = make_search(max_price=450, min_price=200)
    assert hard_filter(make_listing(price=450), search) is None
    assert hard_filter(make_listing(price=451), search)
    assert hard_filter(make_listing(price=150), search)
    assert hard_filter(make_listing(price=None), search) == "no price shown"


def test_condition_filter():
    search = make_search(condition="new")
    assert hard_filter(make_listing(condition="used"), search)
    assert hard_filter(make_listing(condition="new"), search) is None
    # Unknown condition is not dropped.
    assert hard_filter(make_listing(condition=None), search) is None


def test_shipping_and_pickup_flags():
    listing = make_listing(extra={"shipping_available": True, "pickup_only": True})
    assert hard_filter(listing, make_search(shipping_ok=False, pickup_ok=True)) is None
    assert hard_filter(listing, make_search(shipping_ok=False, pickup_ok=False)) == "shipping and pickup both disabled"

    ship_only = make_listing(extra={"shipping_available": True, "pickup_only": False})
    assert hard_filter(ship_only, make_search(shipping_ok=False, pickup_ok=True))


def test_blocked_seller():
    listing = make_listing(seller=Seller(id="42", name="Bad"))
    blocked = {("kleinanzeigen", "42")}
    assert hard_filter(listing, make_search(), blocked) == "seller is blocked"


def test_wanted_ads_are_filtered():
    assert hard_filter(make_listing(title="Suche RTX 4070 Ti Super"), make_search())
    assert hard_filter(make_listing(title="GESUCHT: Grafikkarte"), make_search())
    # A normal offer that merely mentions looking in the description stays.
    assert hard_filter(
        make_listing(title="RTX 4070 Super", description="Ich verkaufe meine Karte."),
        make_search(),
    ) is None


def test_facebook_relevance_filter_drops_other_models():
    search = make_search(query="RTX 3090")
    titles = [
        "Gaming-PC – RTX 5060 | Ryzen 7 5700X | 16 GB RAM | 1 TB NVMe SSD",
        "GAMING PC MIT I9-11900k UND RTX 3080",
        "PC Gaming Komplett-Set mit RTX 5060, 240Hz Monitor & Logitech Peripheri",
        "Gaming PC Intel Octa Core i9-9900 8x 3,1GHz 32GB Ram RTX 4060",
        "PNY GeForce RTX 5080 OC",
    ]
    for title in titles:
        reason = hard_filter(make_listing(source="facebook", title=title, price=1200), search)
        assert reason and "not matching" in reason, title


def test_facebook_relevance_filter_keeps_matching_titles():
    search = make_search(query="RTX 3090")
    titles = [
        "Gaming PC mit RTX 3090",
        "ASUS TUF RTX 3090 24GB",
        "RTX 3090 Ti",
        "rtx3090",
    ]
    for title in titles:
        assert hard_filter(make_listing(source="facebook", title=title, price=1200), search) is None, title


def test_facebook_relevance_requires_searched_variant():
    search = make_search(query="RTX 3090 Ti")
    assert hard_filter(make_listing(source="facebook", title="RTX 3090 24GB"), search)
    assert hard_filter(make_listing(source="facebook", title="RTX 3090 Ti 24GB"), search) is None


def test_relevance_filter_is_facebook_only():
    search = make_search(query="RTX 3090")
    listing = make_listing(source="kleinanzeigen", title="PNY GeForce RTX 5080 OC", price=1200)
    assert hard_filter(listing, search) is None
