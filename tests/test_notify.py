from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest
from sqlmodel import select
from telegram import Bot, LinkPreviewOptions
from telegram.constants import ParseMode

from app.db.models import Evaluation, Listing as ListingRow, PendingAlert, Search
from app.notify.digest import flush_pending
from app.notify.telegram import TelegramService, alert_kind, build_alert
from app.pipeline.runner import RunResult, _send_or_hold
from app.runtime import runtime


class FakeTelegram:
    def __init__(self):
        self.running = True
        self.sent: list[str] = []

    async def send(self, text, keyboard=None, photo_url=None, chat_id=None):
        self.sent.append(text)
        return True

    async def send_alert(self, listing, evaluation, search, photo=True):
        text, keyboard = build_alert(listing, evaluation, search)
        self.sent.append(text)
        return True


@pytest.fixture
def rows(session):
    search = Search(name="S", query="rtx 4070", sources=["kleinanzeigen"], max_price=450,
                    min_deal_score=60, max_scam_risk=50)
    session.add(search)
    session.commit()
    session.refresh(search)

    listing = ListingRow(
        search_id=search.id,
        source="kleinanzeigen",
        external_id="123",
        url="https://www.kleinanzeigen.de/s-anzeige/x/123",
        title="RTX 4070 <script>alert(1)</script>",
        price=300,
        shipping_price=5.49,
        location="10115 Berlin",
        status="notified",
        reason="price ok",
        images=["https://img/1.jpg"],
        seller={"id": "42", "name": "Anna"},
        extra={},
    )
    session.add(listing)
    session.commit()
    session.refresh(listing)

    evaluation = Evaluation(
        listing_id=listing.id,
        search_id=search.id,
        rule_scam_score=20,
        rule_reasons=["+20: seller account created recently"],
        ai_deal_score=77,
        ai_scam_risk=15,
        ai_reasoning="Good price for the model.",
        reference_price=520,
    )
    session.add(evaluation)
    session.commit()
    session.refresh(evaluation)
    return search, listing, evaluation


def test_alert_contains_price_scores_and_escapes_html(rows):
    search, listing, evaluation = rows
    text, keyboard = build_alert(listing, evaluation, search)
    assert "RTX 4070 &lt;script&gt;" in text
    assert "<script>" not in text
    assert "305,49 €" in text
    assert "Deal <b>77</b>/100" in text
    assert "−" in text and "520 €" in text  # reference comparison
    assert "Good price" in text

    buttons = [b.text for row in keyboard.inline_keyboard for b in row]
    assert any("Interested" in b for b in buttons)
    assert any("Ignore" in b for b in buttons)
    assert any("Scam" in b for b in buttons)
    assert any("Pause" in b for b in buttons)
    assert any("24h" in b for b in buttons)
    datas = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert f"act:int:{listing.id}" in datas
    assert "act:mute:1" in datas
    assert f"act:pause:{search.id}" in datas


def test_alert_kind():
    assert alert_kind(ListingRow(source="mydealz", external_id="1", url="u", title="t")) == "shop"
    assert alert_kind(ListingRow(source="kleinanzeigen", external_id="1", url="u", title="t")) == "market"


def _service_with_bot(bot: Bot) -> TelegramService:
    service = TelegramService()
    service.application = SimpleNamespace(bot=bot)  # type: ignore[assignment]
    service._chat_id = "4242"
    return service


async def test_send_without_photo_uses_message_link_preview_options():
    bot = create_autospec(Bot, instance=True)
    service = _service_with_bot(bot)

    assert await service.send("hello") is True

    bot.send_message.assert_awaited_once_with(
        chat_id="4242",
        text="hello",
        parse_mode=ParseMode.HTML,
        reply_markup=None,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    bot.send_photo.assert_not_called()


async def test_send_with_photo_uses_photo_arguments_only():
    bot = create_autospec(Bot, instance=True)
    service = _service_with_bot(bot)

    assert await service.send("caption", photo_url="https://img/x.jpg") is True

    bot.send_photo.assert_awaited_once_with(
        chat_id="4242",
        photo="https://img/x.jpg",
        caption="caption",
        parse_mode=ParseMode.HTML,
        reply_markup=None,
    )
    bot.send_message.assert_not_called()


async def test_send_falls_back_to_text_when_photo_fails():
    bot = create_autospec(Bot, instance=True)
    bot.send_photo.side_effect = RuntimeError("photo rejected")
    service = _service_with_bot(bot)

    assert await service.send("caption", photo_url="https://img/x.jpg") is True

    bot.send_photo.assert_awaited_once()
    bot.send_message.assert_awaited_once_with(
        chat_id="4242",
        text="caption",
        parse_mode=ParseMode.HTML,
        reply_markup=None,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def test_throwing_send_alert_leaves_listing_new(session, rows):
    search, listing, evaluation = rows
    runtime.update_settings(
        telegram_enabled=True,
        telegram_token="123:abc",
        telegram_chat_id="42",
        notify_enabled=True,
        paused=False,
        muted_until=None,
        quiet_start=None,
        quiet_end=None,
    )

    class ThrowingTelegram:
        running = True

        async def send_alert(self, listing, evaluation, search, photo=True):
            raise RuntimeError("telegram exploded")

    runtime.telegram = ThrowingTelegram()
    listing.status = "new"
    listing.reason = "price ok"
    session.add(listing)
    session.commit()

    result = RunResult(search_id=search.id)
    assert await _send_or_hold(session, search, listing, evaluation, result) is False
    assert result.notified == 0

    session.commit()
    session.refresh(listing)
    assert listing.status == "new"
    assert "Telegram send failed" in (listing.reason or "")


def test_quiet_hours_digest_holds_then_flushes(session, rows, monkeypatch):
    search, listing, evaluation = rows
    now = datetime.now(timezone.utc)
    start = (now - timedelta(hours=2)).strftime("%H:%M")
    end = (now + timedelta(hours=2)).strftime("%H:%M")
    runtime.update_settings(
        telegram_enabled=True,
        telegram_token="123:abc",
        telegram_chat_id="42",
        notify_enabled=True,
        paused=False,
        muted_until=None,
        quiet_start=start,
        quiet_end=end,
        quiet_mode="digest",
    )
    fake = FakeTelegram()
    runtime.telegram = fake
    assert runtime.in_quiet_hours() is True

    result = RunResult(search_id=search.id, search_name=search.name)
    import asyncio

    asyncio.get_event_loop_policy()
    asyncio.run(_send_or_hold(session, search, listing, evaluation, result))
    session.commit()

    pending = session.exec(select(PendingAlert)).all()
    assert len(pending) == 1
    session.refresh(listing)
    assert listing.status == "new"
    assert "held for digest" in listing.reason
    assert result.notified == 0

    # Quiet hours are over -> one digest, listing marked notified, queue empty.
    runtime.update_settings(quiet_start=None, quiet_end=None, telegram_enabled=True)
    sent = asyncio.run(flush_pending())
    assert sent == 1
    assert len(fake.sent) == 1
    assert "digest" in fake.sent[0].lower()
    assert "RTX 4070" in fake.sent[0]

    session.expire_all()
    assert session.exec(select(PendingAlert)).all() == []
    refreshed = session.get(ListingRow, listing.id)
    assert refreshed.status == "notified"


def test_drop_mode_does_not_queue(session, rows):
    search, listing, evaluation = rows
    now = datetime.now(timezone.utc)
    start = (now - timedelta(hours=2)).strftime("%H:%M")
    end = (now + timedelta(hours=2)).strftime("%H:%M")
    runtime.update_settings(
        telegram_enabled=True,
        telegram_token="123:abc",
        telegram_chat_id="42",
        notify_enabled=True,
        paused=False,
        muted_until=None,
        quiet_start=start,
        quiet_end=end,
        quiet_mode="drop",
    )
    runtime.telegram = FakeTelegram()

    import asyncio

    asyncio.run(_send_or_hold(session, search, listing, evaluation, RunResult(search_id=1)))
    session.commit()
    assert session.exec(select(PendingAlert)).all() == []
    session.refresh(listing)
    assert listing.status == "filtered"
    assert "dropped" in listing.reason


def test_mute_queues_and_respects_pause(session, rows):
    search, listing, evaluation = rows
    runtime.update_settings(
        telegram_enabled=True,
        telegram_token="123:abc",
        telegram_chat_id="42",
        notify_enabled=True,
        paused=False,
        muted_until=datetime.now(timezone.utc) + timedelta(hours=1),
        quiet_start=None,
        quiet_end=None,
        quiet_mode="digest",
    )
    runtime.telegram = FakeTelegram()

    import asyncio

    asyncio.run(_send_or_hold(session, search, listing, evaluation, RunResult(search_id=1)))
    session.commit()
    pending = session.exec(select(PendingAlert)).all()
    assert len(pending) == 1 and pending[0].hold_reason == "mute"
