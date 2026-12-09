"""Bootstrap configuration.

Only things that must exist before the database does live here: where the data
directory is, where to bind, and the URL prefix. Everything else (Telegram, AI,
eBay, rule weights, quiet hours) is stored in the database and edited in the web
UI, so that no secret ever has to be baked into a unit file or repo.
"""

from __future__ import annotations

import logging
import sys
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEALFINDER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Path("./data")
    host: str = "127.0.0.1"
    port: int = 8000
    root_path: str = ""
    log_level: str = "INFO"
    timezone: str = "Europe/Berlin"
    log_to_file: bool = True
    # Tests and one-off CLI commands turn this off.
    background_tasks: bool = True

    @property
    def db_path(self) -> Path:
        return self.data_dir / "dealfinder.db"

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "dealfinder.log"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def configure_logging(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    settings.ensure_dirs()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if settings.log_to_file:
        try:
            handlers.append(logging.FileHandler(settings.log_path, encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
