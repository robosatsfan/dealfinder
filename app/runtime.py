"""Runtime singletons and the cached settings row.

The settings row is read often (every notification, every AI call) and written
rarely, so it is cached in memory. `update_settings()` is the only writer and
refreshes the cache in the same transaction.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db.models import Setting, utcnow
from app.db.session import get_setting, session_scope

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self) -> None:
        self._settings: Setting | None = None
        self.telegram = None  # set in app.notify.telegram
        self.scheduler = None
        self.http = None
        self.started = False
        self.run_locks: dict[int, Any] = {}

    # -- settings ---------------------------------------------------------
    @property
    def settings(self) -> Setting:
        if self._settings is None:
            self.refresh_settings()
        assert self._settings is not None
        return self._settings

    def refresh_settings(self) -> Setting:
        with session_scope() as session:
            row = get_setting(session)
            # Detach a copy-ish snapshot: the session closes on exit, and with
            # expire_on_commit=False the loaded attributes stay usable.
            session.expunge(row)
        self._settings = row
        return row

    def update_settings(self, **changes: Any) -> Setting:
        with session_scope() as session:
            row = get_setting(session)
            for key, value in changes.items():
                if not hasattr(row, key):
                    raise AttributeError(f"unknown setting {key!r}")
                setattr(row, key, value)
            row.updated_at = utcnow()
            session.add(row)
            session.commit()
            session.refresh(row)
            session.expunge(row)
        self._settings = row
        return row

    # -- notification state ----------------------------------------------
    def muted_until(self) -> datetime | None:
        value = self.settings.muted_until
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value

    def is_muted(self, now: datetime | None = None) -> bool:
        until = self.muted_until()
        if until is None:
            return False
        now = now or datetime.now(timezone.utc)
        return until > now

    def in_quiet_hours(self, now: datetime | None = None) -> bool:
        from app.util import now_local

        start, end = self.settings.quiet_start, self.settings.quiet_end
        if not start or not end:
            return False
        current = now or now_local()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        local = current.astimezone(now_local().tzinfo)
        minutes = local.hour * 60 + local.minute
        try:
            sh, sm = (int(x) for x in start.split(":"))
            eh, em = (int(x) for x in end.split(":"))
        except (ValueError, AttributeError):
            return False
        start_m, end_m = sh * 60 + sm, eh * 60 + em
        if start_m == end_m:
            return False
        if start_m < end_m:
            return start_m <= minutes < end_m
        return minutes >= start_m or minutes < end_m

    def quiet_ends_at(self, now: datetime | None = None) -> datetime | None:
        from app.util import now_local, tz

        if not self.in_quiet_hours(now):
            return None
        local = (now or now_local()).astimezone(tz())
        eh, em = (int(x) for x in (self.settings.quiet_end or "07:00").split(":"))
        candidate = local.replace(hour=eh, minute=em, second=0, microsecond=0)
        if candidate <= local:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)

    # -- decision gates ---------------------------------------------------
    def notifications_suppressed(self) -> tuple[bool, str]:
        """Return (suppressed, reason) for a notification about to be sent."""
        if self.settings.paused:
            return True, "paused"
        if not self.settings.notify_enabled:
            return True, "notifications off"
        if self.is_muted():
            return True, "mute"
        if self.in_quiet_hours():
            return True, "quiet"
        return False, ""


runtime = Runtime()
