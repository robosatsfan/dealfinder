"""Jinja2 setup shared by all routes."""

from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.util import as_local, format_money, human_ago

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _money(value, currency="EUR"):
    return format_money(value, currency)


def _ago(value):
    return human_ago(value)


def _local(value, fmt="%d.%m. %H:%M"):
    dt = as_local(value)
    return dt.strftime(fmt) if dt else "—"


def _pct(value, reference):
    try:
        if not value or not reference:
            return None
        return round((value - reference) / reference * 100)
    except (TypeError, ZeroDivisionError):
        return None


templates.env.filters["money"] = _money
templates.env.filters["ago"] = _ago
templates.env.filters["localtime"] = _local
templates.env.filters["pct"] = _pct


def base_path() -> str:
    return get_settings().root_path.rstrip("/")


templates.env.globals["base"] = base_path()


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    from app.runtime import runtime

    ctx = {
        "request": request,
        "base": base_path(),
        "settings_row": runtime.settings,
        "muted": runtime.is_muted(),
        "quiet": runtime.in_quiet_hours(),
        "now": as_local(None),
    }
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
