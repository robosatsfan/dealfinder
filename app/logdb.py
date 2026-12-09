"""Log to the app log and to the database, where the Logs page reads it."""

from __future__ import annotations

import logging
import traceback

from app.db.models import LogEntry
from app.db.session import session_scope

_console = logging.getLogger("dealfinder.event")


def log_event(level: str, source: str, message: str, session=None) -> None:
    """Write to the app log and the Logs page.

    When `session` is given the row is added to that session instead of opening
    a new one: SQLite has a single writer, so a nested transaction while the
    pipeline holds the write lock would deadlock until the busy timeout.
    """
    level = level.upper()
    message = (message or "")[:4000]
    _console.log(getattr(logging, level, logging.INFO), "[%s] %s", source, message)
    entry = LogEntry(level=level, source=source[:40], message=message)
    try:
        if session is not None:
            session.add(entry)
            return
        with session_scope() as own:
            own.add(entry)
    except Exception:  # logging must never take the pipeline down
        _console.exception("Could not write log entry")


def log_exception(source: str, message: str, exc: BaseException, session=None) -> None:
    detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    log_event("ERROR", source, f"{message}: {detail}", session=session)
