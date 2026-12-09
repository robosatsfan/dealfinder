"""Test bootstrap.

The data dir and background tasks are set before any app module is imported, so
there is one isolated SQLite file for the whole test session.
"""

from __future__ import annotations

import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="dealfinder-tests-")
os.environ["DEALFINDER_DATA_DIR"] = _TMP
os.environ["DEALFINDER_BACKGROUND_TASKS"] = "0"
os.environ["DEALFINDER_LOG_LEVEL"] = "WARNING"

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.models import (  # noqa: E402
    AiCache,
    AiUsage,
    ApifyUsage,
    Evaluation,
    GeoCache,
    Listing,
    LogEntry,
    PendingAlert,
    PriceHistory,
    ReferenceCache,
    Search,
    SellerFlag,
    Setting,
    SourceHealth,
)
from app.db.session import get_engine, init_db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database():
    init_db()
    yield


@pytest.fixture(autouse=True)
def clean_db(_database):
    """Wipe rows between tests; the schema stays."""
    tables = [
        PendingAlert,
        AiCache,
        ReferenceCache,
        GeoCache,
        ApifyUsage,
        Evaluation,
        PriceHistory,
        Listing,
        SellerFlag,
        AiUsage,
        SourceHealth,
        LogEntry,
        Search,
        Setting,
    ]
    engine = get_engine()
    with engine.begin() as conn:
        for model in tables:
            conn.execute(text(f"DELETE FROM {model.__tablename__}"))
        conn.execute(text("INSERT INTO settings (id, telegram_enabled, telegram_token, telegram_chat_id,"
                          " ai_enabled, ai_base_url, ai_api_key, ai_model, ai_daily_budget,"
                          " ai_max_calls_per_day, ai_input_usd_per_mtok, ai_output_usd_per_mtok,"
                          " reference_lookup_enabled,"
                          " ebay_app_id, ebay_cert_id, notify_enabled, paused,"
                          " quiet_mode, scam_weights, updated_at)"
                          " VALUES (1, 0, '', '', 0, '', '', '', 0, 200, 0, 0, 0, '', '', 1, 0, 'drop',"
                          " '{}', '2026-01-01 00:00:00')"))
    from app.runtime import runtime

    runtime._settings = None
    yield


@pytest.fixture(autouse=True)
def clean_source_pending(_database):
    """Drop in-memory cache/Apify counters between tests."""
    from app import logdb, util
    from app.sources import facebook_apify, geo

    geo._pending.clear()
    facebook_apify._pending_runs.clear()
    logdb._pending_logs.clear()
    util._pending_salt = None
    yield
    geo._pending.clear()
    facebook_apify._pending_runs.clear()
    logdb._pending_logs.clear()
    util._pending_salt = None


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def session():
    from app.db.session import session_scope

    with session_scope() as db:
        yield db
