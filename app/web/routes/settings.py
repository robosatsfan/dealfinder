from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from app.db.models import DEFAULT_SCAM_WEIGHTS, Setting, utcnow
from app.db.session import get_session, get_setting
from app.runtime import runtime
from app.web.routes.helpers import app_url
from app.web.templating import render

log = logging.getLogger(__name__)
router = APIRouter(prefix="/settings")


def _str(form, key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


@router.get("")
def settings_page(request: Request, session: Session = Depends(get_session), msg: str = "", error: str = ""):
    row = get_setting(session)
    weights = {**DEFAULT_SCAM_WEIGHTS, **(row.scam_weights or {})}
    return render(
        request,
        "settings.html",
        {
            "row": row,
            "weights": weights,
            "weight_labels": WEIGHT_LABELS,
            "message": msg or None,
            "error": error or None,
        },
    )


@router.post("")
async def save_settings(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    row = get_setting(session)

    row.telegram_enabled = form.get("telegram_enabled") == "on"
    token = _str(form, "telegram_token")
    if token and not token.startswith("•"):
        row.telegram_token = token
    row.telegram_chat_id = _str(form, "telegram_chat_id")

    row.ai_enabled = form.get("ai_enabled") == "on"
    row.ai_base_url = _str(form, "ai_base_url")
    key = _str(form, "ai_api_key")
    if key and not key.startswith("•"):
        row.ai_api_key = key
    row.ai_model = _str(form, "ai_model")
    try:
        row.ai_daily_budget = max(0.0, float(_str(form, "ai_daily_budget").replace(",", ".") or 0))
    except ValueError:
        pass
    try:
        row.ai_max_calls_per_day = max(0, int(_str(form, "ai_max_calls_per_day") or 0))
    except ValueError:
        pass
    try:
        row.ai_input_usd_per_mtok = max(0.0, float(_str(form, "ai_input_usd_per_mtok").replace(",", ".") or 0))
        row.ai_output_usd_per_mtok = max(0.0, float(_str(form, "ai_output_usd_per_mtok").replace(",", ".") or 0))
    except ValueError:
        pass
    row.reference_lookup_enabled = form.get("reference_lookup_enabled") == "on"

    row.ebay_app_id = _str(form, "ebay_app_id")
    cert = _str(form, "ebay_cert_id")
    if cert and not cert.startswith("•"):
        row.ebay_cert_id = cert

    row.notify_enabled = form.get("notify_enabled") == "on"
    row.paused = form.get("paused") == "on"
    row.quiet_start = _str(form, "quiet_start") or None
    row.quiet_end = _str(form, "quiet_end") or None
    row.quiet_mode = _str(form, "quiet_mode") or "drop"

    weights = {}
    for key_name in DEFAULT_SCAM_WEIGHTS:
        raw = _str(form, f"weight_{key_name}")
        if raw:
            try:
                weights[key_name] = max(0, min(100, int(raw)))
            except ValueError:
                pass
    row.scam_weights = {**DEFAULT_SCAM_WEIGHTS, **weights}
    row.updated_at = utcnow()
    session.add(row)
    session.commit()

    runtime.refresh_settings()
    tg = runtime.telegram
    if tg is not None:
        try:
            await tg.reconfigure()
        except Exception:
            log.exception("Could not reconfigure Telegram")

    return RedirectResponse(app_url("/settings?msg=" + quote("Settings saved.")), status_code=303)


@router.post("/ai/test")
async def test_ai(request: Request, session: Session = Depends(get_session)):
    from app.pipeline.ai_judge import test_connection

    ok, message = await test_connection(get_setting(session))
    return render(request, "partials/test_result.html", {"ok": ok, "result": message})


@router.post("/telegram/test")
async def test_telegram(request: Request):
    from app.notify.telegram import get_telegram

    ok, message = await get_telegram().send_test()
    return render(
        request,
        "partials/test_result.html",
        {"ok": ok, "result": message},
    )


@router.post("/mute")
async def mute_from_ui(request: Request):
    from datetime import datetime, timedelta, timezone

    form = await request.form()
    raw = str(form.get("minutes") or "60")
    try:
        minutes = int(raw)
    except ValueError:
        minutes = 60
    if minutes <= 0:
        runtime.update_settings(muted_until=None)
        msg = "Unmuted."
    else:
        runtime.update_settings(muted_until=datetime.now(timezone.utc) + timedelta(minutes=minutes))
        msg = f"Muted for {minutes} minutes."
    return RedirectResponse(app_url("/?msg=" + quote(msg)), status_code=303)


WEIGHT_LABELS = {
    "price_far_below_reference": "Price < 55 % of reference",
    "price_way_below_reference": "Price < 40 % of reference",
    "seller_new_account": "Seller account is new",
    "seller_no_ratings": "Seller has no ratings",
    "seller_single_listing": "Seller has a single listing",
    "payment_paypal_friends": "“PayPal Freunde” in text",
    "payment_bank_only": "Bank transfer only",
    "contact_whatsapp": "WhatsApp contact",
    "contact_email": "E-mail contact",
    "contact_phone": "Phone number in text",
    "story_abroad": "“I am abroad” story",
    "story_shipping_agent": "Shipping agent / Spedition story",
    "western_union": "Western Union / gift card",
    "shipping_only_low_price": "Shipping only at a low price",
    "single_or_stock_image": "Single or stock image",
    "duplicate_description": "Same description under another seller",
    "ebay_foreign_location": "eBay item located abroad",
    "ebay_low_feedback": "eBay seller feedback < 95 %",
    "seller_flagged": "Seller previously flagged",
}
