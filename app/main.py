"""FastAPI entry point.

One process: web UI, scheduler and the Telegram bot share the event loop. The
lifespan starts the DB migration, the scheduler and the Telegram polling, and
shuts them down again; tests and CLI commands run with background tasks off.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import configure_logging, get_settings
from app.db.session import init_db
from app.runtime import runtime

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "web" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings)
    init_db()
    runtime.refresh_settings()
    log.info("DealFinder starting (data=%s, background=%s)", settings.data_dir, settings.background_tasks)

    if settings.background_tasks:
        from app.notify.telegram import get_telegram
        from app.scheduler import Scheduler

        scheduler = Scheduler()
        scheduler.start()
        runtime.scheduler = scheduler

        telegram = get_telegram()
        await telegram.start()

        # Give the bot a moment to be reachable, but never block startup.
        runtime.started = True
        yield

        log.info("DealFinder stopping")
        await telegram.stop()
        scheduler.shutdown()
        runtime.scheduler = None
        if runtime.http is not None:
            await runtime.http.aclose()
            runtime.http = None
        runtime.started = False
    else:
        yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="DealFinder",
        version="0.1.0",
        root_path=settings.root_path,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )

    from app.web import api

    app.include_router(api)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return JSONResponse({"status": "ok", "started": runtime.started})

    return app


app = create_app()


def main() -> None:
    """`python -m app` / `dealfinder` console script."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        access_log=False,
    )
