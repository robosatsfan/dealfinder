"""Engine, sessions and migration entry point.

WAL mode keeps the web UI readable while the scheduler is writing. Foreign keys
are enforced (SQLite has them off by default).
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import get_settings
from app.db.models import Setting

log = logging.getLogger(__name__)

_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is not None:
        return _engine
    settings = get_settings()
    settings.ensure_dirs()
    _engine = create_engine(
        settings.db_url,
        echo=False,
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(_engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - driver hook
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    return _engine


def reset_engine_for_tests() -> None:
    """Drop the cached engine so a new data dir is picked up."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def init_db() -> None:
    """Create the data dir, run migrations, ensure the settings row exists."""
    settings = get_settings()
    settings.ensure_dirs()
    run_migrations()
    with session_scope() as session:
        if session.get(Setting, 1) is None:
            session.add(Setting(id=1))


def run_migrations() -> None:
    """Run Alembic without depending on alembic.ini.

    When installed with pip the package lives in site-packages and the project
    root (and its alembic.ini) is not next to it. The migration directory is
    shipped as package data, so configure Alembic entirely in code; the CLI
    still uses alembic.ini when run from a checkout.
    """
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", get_settings().db_url)
    command.upgrade(cfg, "head")


def backup_db(target: Path | None = None) -> Path:
    """Consistent copy of the SQLite database (safe while WAL is active)."""
    settings = get_settings()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = target or settings.data_dir / "backups" / f"dealfinder-{stamp}.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    src = get_engine().raw_connection()
    try:
        dst = sqlite3.connect(target)
        try:
            with dst:
                src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return target


@contextmanager
def session_scope() -> Iterator[Session]:
    session = Session(get_engine(), expire_on_commit=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


def get_setting(session: Session | None = None) -> Setting:
    if session is not None:
        setting = session.get(Setting, 1)
        if setting is None:
            setting = Setting(id=1)
            session.add(setting)
            session.commit()
            session.refresh(setting)
        return setting
    with session_scope() as own:
        setting = own.get(Setting, 1)
        if setting is None:
            setting = Setting(id=1)
            own.add(setting)
            own.commit()
            own.refresh(setting)
        return setting


def prune_logs(keep_days: int = 14) -> int:
    from sqlmodel import delete

    from app.db.models import LogEntry

    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    with session_scope() as session:
        result = session.execute(delete(LogEntry).where(LogEntry.ts < cutoff))
        return result.rowcount or 0
