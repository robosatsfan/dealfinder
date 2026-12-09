from __future__ import annotations

from app.db.models import Setting
from app.runtime import runtime


def test_pages_render(client):
    for url in ["/", "/searches", "/searches/new", "/finds", "/stats", "/settings", "/logs", "/healthz"]:
        response = client.get(url)
        assert response.status_code == 200, url


def test_create_and_edit_search(client, session):
    response = client.post(
        "/searches",
        data={
            "name": "RTX 4070",
            "query": "rtx 4070",
            "sources": ["kleinanzeigen"],
            "enabled": "on",
            "min_price": "200",
            "max_price": "450",
            "interval_minutes": "2",  # clamped to 5
            "mode": "both",
            "condition": "used",
            "shipping_ok": "on",
            "pickup_ok": "on",
            "min_deal_score": "70",
            "max_scam_risk": "40",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    from sqlmodel import select

    from app.db.models import Search

    search = session.exec(select(Search)).one()
    assert search.name == "RTX 4070"
    assert search.interval_minutes == 5
    assert search.mode == "both"
    assert search.max_price == 450
    assert search.enabled is True

    page = client.get(f"/searches/{search.id}/edit")
    assert page.status_code == 200
    assert "rtx 4070" in page.text


def test_search_requires_query_and_defaults_name(client, session):
    client.post(
        "/searches",
        data={"name": "", "query": "thinkpad", "sources": ["kleinanzeigen"], "enabled": "on"},
        follow_redirects=False,
    )
    from sqlmodel import select

    from app.db.models import Search

    search = session.exec(select(Search)).one()
    assert search.name == "thinkpad"
    assert search.sources == ["kleinanzeigen"]
    assert search.interval_minutes == 15


def test_settings_secret_is_not_wiped_by_blank_field(client, session):
    client.post(
        "/settings",
        data={
            "telegram_enabled": "on",
            "telegram_token": "123456:ABCDEF-secret",
            "telegram_chat_id": "42",
            "notify_enabled": "on",
            "quiet_mode": "drop",
        },
    )
    row = session.get(Setting, 1)
    assert row.telegram_token == "123456:ABCDEF-secret"

    # Saving without the token field keeps the old value.
    client.post(
        "/settings",
        data={"telegram_enabled": "on", "telegram_token": "", "telegram_chat_id": "42",
              "notify_enabled": "on", "quiet_mode": "drop"},
    )
    session.expire_all()
    row = session.get(Setting, 1)
    assert row.telegram_token == "123456:ABCDEF-secret"
    assert row.telegram_chat_id == "42"


def test_settings_escapes_secret_in_ui(client):
    client.post(
        "/settings",
        data={"telegram_enabled": "on", "telegram_token": "123456:ABCDEF-secret",
              "telegram_chat_id": "42", "notify_enabled": "on", "quiet_mode": "drop"},
    )
    page = client.get("/settings")
    assert "ABCDEF-secret" not in page.text
    assert "1234…cret" in page.text


def test_weights_are_saved(client, session):
    from app.db.models import DEFAULT_SCAM_WEIGHTS

    client.post(
        "/settings",
        data={"notify_enabled": "on", "quiet_mode": "drop",
              "weight_seller_flagged": "80", "weight_contact_email": "12"},
    )
    session.expire_all()
    row = session.get(Setting, 1)
    assert row.scam_weights["seller_flagged"] == 80
    assert row.scam_weights["contact_email"] == 12
    # Unmentioned keys keep their defaults.
    assert row.scam_weights["western_union"] == DEFAULT_SCAM_WEIGHTS["western_union"]


def test_ai_connection_endpoint(client, monkeypatch):
    async def fake_test(setting):
        return True, "Model answered correctly."

    monkeypatch.setattr("app.pipeline.ai_judge.test_connection", fake_test)
    response = client.post("/settings/ai/test")
    assert response.status_code == 200
    assert "Model answered correctly" in response.text


def test_tuning_and_history_pages(client, session):
    from datetime import datetime, timedelta, timezone

    from app.db.models import Evaluation, Listing, PriceHistory, Search

    search = Search(name="S", query="rtx 4070", sources=["kleinanzeigen"])
    session.add(search)
    session.commit()
    session.refresh(search)

    listing = Listing(
        search_id=search.id, source="kleinanzeigen", external_id="hist-1",
        url="https://example.org/1", title="RTX 4070 Super", price=400,
        product_key="rtx 4070 super", status="notified",
    )
    session.add(listing)
    session.commit()
    session.refresh(listing)

    now = datetime.now(timezone.utc)
    for index, price in enumerate([520, 500, 480, 460]):
        session.add(PriceHistory(product_key="rtx 4070 super", source="kleinanzeigen",
                                 condition="used", price=price,
                                 observed_at=now - timedelta(days=4 - index)))
    session.add(Evaluation(listing_id=listing.id, search_id=search.id, rule_scam_score=10,
                           rule_reasons=[], rule_keys=["contact_phone"],
                           decision="price", user_feedback="scam"))
    session.commit()

    page = client.get(f"/history?listing={listing.id}")
    assert page.status_code == 200
    assert "<svg" in page.text
    assert "RTX 4070 Super" in page.text

    page = client.get("/tuning")
    assert page.status_code == 200
    assert "contact_phone" in page.text
    assert "reviewed" in page.text
