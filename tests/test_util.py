from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db.models import Search, Setting, mask_secret
from app.runtime import runtime
from app.util import format_money, human_ago, parse_duration


def test_parse_duration():
    assert parse_duration("1h") == timedelta(hours=1)
    assert parse_duration("8 h") == timedelta(hours=8)
    assert parse_duration("90m") == timedelta(minutes=90)
    assert parse_duration("2d") == timedelta(days=2)
    assert parse_duration("") is None
    assert parse_duration("abc") is None
    assert parse_duration("0h") is None
    assert parse_duration("5") is None
    assert parse_duration("-2h") is None


def test_money_format():
    assert format_money(1234.5) == "1.235 €"
    assert format_money(80.0) == "80 €"
    assert format_money(12.5) == "12,50 €"
    assert format_money(None) == "—"


def test_human_ago():
    now = datetime.now(timezone.utc)
    assert human_ago(None) == "never"
    assert human_ago(now) == "0s ago"
    assert human_ago(now - timedelta(minutes=5)).endswith("min ago")
    assert human_ago(now - timedelta(days=3)).endswith("d ago")


def test_mask_secret():
    assert mask_secret("") == ""
    assert mask_secret("short") == "•••••"
    assert mask_secret("123456:ABC-DEF") == "1234…-DEF"


def test_quiet_hours_overnight(client):
    runtime.update_settings(quiet_start="23:00", quiet_end="07:00")
    night = datetime(2026, 1, 1, 1, 30, tzinfo=timezone.utc).astimezone(runtime_setting_tz())
    noon = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).astimezone(runtime_setting_tz())
    assert runtime.in_quiet_hours(night) is True
    assert runtime.in_quiet_hours(noon) is False
    assert runtime.quiet_ends_at(night) is not None


def test_quiet_hours_same_day(client):
    runtime.update_settings(quiet_start="12:00", quiet_end="14:00")
    inside = datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc).astimezone(runtime_setting_tz())
    outside = datetime(2026, 1, 1, 15, 0, tzinfo=timezone.utc).astimezone(runtime_setting_tz())
    assert runtime.in_quiet_hours(inside) is True
    assert runtime.in_quiet_hours(outside) is False


def test_quiet_hours_disabled(client):
    runtime.update_settings(quiet_start=None, quiet_end=None)
    assert runtime.in_quiet_hours(datetime.now(timezone.utc)) is False


def test_mute_gate(client):
    assert runtime.is_muted() is False
    runtime.update_settings(muted_until=datetime.now(timezone.utc) + timedelta(hours=1))
    assert runtime.is_muted() is True
    suppressed, reason = runtime.notifications_suppressed()
    assert suppressed is True
    assert reason == "mute"
    runtime.update_settings(muted_until=datetime.now(timezone.utc) - timedelta(minutes=1))
    assert runtime.is_muted() is False


def runtime_setting_tz():
    from app.util import tz

    return tz()
