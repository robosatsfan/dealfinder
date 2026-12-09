"""Log to the app log and to the database, where the Logs page reads it."""

from __future__ import annotations

import logging
import traceback
from collections import deque

from app.db.models import LogEntry
from app.db.session import session_scope

_console = logging.getLogger("dealfinder.event")

# Log rows queued while a search run holds SQLite's write lock. They are
# written by flush_pending_logs() once the run's session has closed.
_pending_logs: deque[LogEntry] = deque(maxlen=500)


def log_event(level: str, source: str, message: str, session=None) -> None:
    """Write to the app log and the Logs page.

    When `session` is given the row is added to that session instead of opening
    a new one: SQLite has a single writer, so a nested transaction while the
    pipeline holds the write lock would deadlock until the busy timeout.

    Without a session, rows are queued while a search run is active and written
    by flush_pending_logs() after the run releases the lock.
    """
    level = level.upper()
    message = (message or "")[:4000]
    _console.log(getattr(logging, level, logging.INFO), "[%s] %s", source, message)
    entry = LogEntry(level=level, source=source[:40], message=message)
    try:
        if session is not None:
            session.add(entry)
            return
        from app.runtime import runtime

        if runtime.run_locks:
            _pending_logs.append(entry)
            return
        with session_scope() as own:
            own.add(entry)
    except Exception:  # logging must never take the pipeline down
        _console.exception("Could not write log entry")


def flush_pending_logs() -> None:
    """Persist log rows queued during a run. Never raises."""
    if not _pending_logs:
        return
    pending = list(_pending_logs)
    _pending_logs.clear()
    try:
        with session_scope() as own:
            own.add_all(pending)
    except Exception:
        _console.exception("Could not flush deferred log entries")
        for entry in reversed(pending):
            _pending_logs.appendleft(entry)


def log_exception(source: str, message: str, exc: BaseException, session=None) -> None:
    detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    log_event("ERROR", source, f"{message}: {detail}", session=session)
