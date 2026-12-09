"""Web layer."""

from fastapi import APIRouter

from app.web.routes import (
    dashboard,
    finds,
    history,
    logs,
    searches,
    settings,
    stats,
    tuning,
)

api = APIRouter()
api.include_router(dashboard.router)
api.include_router(searches.router)
api.include_router(finds.router)
api.include_router(history.router)
api.include_router(stats.router)
api.include_router(tuning.router)
api.include_router(settings.router)
api.include_router(logs.router)
