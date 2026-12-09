"""SQLite locking regressions: no second-connection writes during a run.

A search run keeps SQLite's write lock for its whole lifetime. Anything inside
the run that opens another write connection blocks the event loop until the busy
timeout and then fails with "database is locked".
"""

from __future__ import annotations

import pytest
from sqlmodel import select

from app.db.models import LogEntry, Search, Setting
from app.db.session import session_scope
from app.pipeline.runner import run_search
from app.runtime import runtime
from app.sources.base import Listing


class LockTakingSource:
    """First source: a filtered listing makes the run take the write lock."""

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


class FacebookSource:
    """Second source: hashes a seller id (and optionally logs) mid-run."""

    def __init__(self, hashes: list[str], log: bool = False) -> None:
        self.hashes = hashes
        self.log = log

    async def search(self, query):
        from app.logdb import log_event
        from app.util import hash_seller_id

        self.hashes.append(hash_seller_id("facebook", "seller-42"))
        if self.log:
            log_event("INFO", "facebook", "deferred during run")
        return []


def _patch_sources(monkeypatch, facebook: FacebookSource):
    lock = LockTakingSource()
    monkeypatch.setattr(
        "app.pipeline.runner.get_source",
        lambda source_id: lock if source_id == "kleinanzeigen" else facebook,
    )


def _create_search() -> int:
    with session_scope() as session:
        search = Search(
            name="lock test",
            sources=["kleinanzeigen", "facebook"],
            query="iphone",
            exclude_keywords="junk",
        )
        session.add(search)
        session.flush()
        return search.id


def test_ensure_seller_hash_salt_fills_once():
    from app.util import ensure_seller_hash_salt

    assert not runtime.settings.seller_hash_salt
    first = ensure_seller_hash_salt()
    assert len(first) == 64
    assert runtime.settings.seller_hash_salt == first
    assert ensure_seller_hash_salt() == first
    with session_scope() as session:
        assert session.get(Setting, 1).seller_hash_salt == first


async def test_salt_created_during_run_does_not_lock_db(monkeypatch):
    """Regression for the v0.1.7 Pi error: UPDATE settings ... database is locked."""
    # Pretend the startup salt is missing, so it must be created mid-run.
    monkeypatch.setattr("app.util.ensure_seller_hash_salt", lambda: "")
    hashes: list[str] = []
    _patch_sources(monkeypatch, FacebookSource(hashes))
    search_id = _create_search()

    result = await run_search(search_id, notify=True)
    assert not any("database is locked" in error for error in result.errors), result.errors
    assert len(hashes) == 1 and hashes[0]

    with session_scope() as session:
        stored = session.get(Setting, 1).seller_hash_salt
    assert stored and len(stored) == 64

    # The persisted salt is reused, so the same seller keeps the same hash.
    result = await run_search(search_id, notify=True)
    assert not any("database is locked" in error for error in result.errors), result.errors
    assert hashes == [hashes[0], hashes[0]]


def test_log_event_queues_while_run_lock_active(monkeypatch):
    from app import logdb

    runtime.run_locks[999] = True
    try:
        with monkeypatch.context() as patch:
            def boom():
                raise AssertionError("opened a DB session during a run")

            patch.setattr(logdb, "session_scope", boom)
            logdb.log_event("INFO", "test", "queued during run")
        assert len(logdb._pending_logs) == 1
    finally:
        runtime.run_locks.pop(999, None)

    logdb.flush_pending_logs()
    with session_scope() as session:
        entry = session.exec(
            select(LogEntry).where(LogEntry.message == "queued during run")
        ).one()
    assert entry.source == "test"


async def test_log_event_without_session_during_run_is_flushed(monkeypatch):
    hashes: list[str] = []
    _patch_sources(monkeypatch, FacebookSource(hashes, log=True))
    search_id = _create_search()

    result = await run_search(search_id, notify=True)
    assert not any("database is locked" in error for error in result.errors), result.errors

    with session_scope() as session:
        entry = session.exec(
            select(LogEntry).where(LogEntry.message == "deferred during run")
        ).one()
    assert entry.source == "facebook"
