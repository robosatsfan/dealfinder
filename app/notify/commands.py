"""Telegram commands and inline-button handling.

Only the configured chat may use the bot. Anything else gets silence (not even
an error), so a leaked bot name cannot be probed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.ext import ContextTypes

from sqlmodel import select

from app.db.models import Evaluation, Listing, Search, SellerFlag
from app.db.session import session_scope
from app.runtime import runtime
from app.util import human_ago, now_local, parse_duration

log = logging.getLogger(__name__)


def _authorized(update: Update) -> bool:
    chat = update.effective_chat
    expected = str(runtime.settings.telegram_chat_id or "")
    return bool(chat and expected and str(chat.id) == expected)


async def _deny(update: Update) -> None:
    log.warning("Ignoring Telegram message from unauthorized chat %s", getattr(update.effective_chat, "id", "?"))


def _fmt_until(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(now_local().tzinfo).strftime("%d.%m. %H:%M")


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

HELP = (
    "<b>DealFinder</b>\n"
    "/status — state, mute, today's finds\n"
    "/mute 8h — silence alerts (1h, 8h, 24h or any <i>Nh</i>/<i>Nm</i>)\n"
    "/unmute — alerts on again\n"
    "/pause — stop all alerts until /resume\n"
    "/resume — resume alerts\n\n"
    "Searches, sources and keys are configured in the web UI."
)


async def cmd_help(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    if update.effective_message:
        await update.effective_message.reply_text(
            HELP,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )


async def cmd_status(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    from sqlalchemy import func
    from sqlmodel import select

    from app.db.models import LogEntry

    setting = runtime.settings
    with session_scope() as session:
        active = session.exec(select(func.count()).select_from(Search).where(Search.enabled == True)).one()  # noqa: E712
        total = session.exec(select(func.count()).select_from(Search)).one()
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        finds = session.exec(
            select(func.count()).select_from(Listing).where(Listing.first_seen >= since)
        ).one()
        last_error = session.exec(
            select(LogEntry).where(LogEntry.level.in_(["ERROR", "WARNING"])).order_by(LogEntry.ts.desc()).limit(1)
        ).first()

    state = "⏸ paused" if setting.paused else "▶️ running"
    if runtime.is_muted():
        state += f", muted until {_fmt_until(runtime.muted_until())}"
    if runtime.in_quiet_hours():
        state += f", quiet hours until {_fmt_until(runtime.quiet_ends_at())}"

    lines = [
        f"<b>Status</b>: {state}",
        f"Searches: {active} active / {total}",
        f"New listings (24 h): {finds}",
        f"Telegram: {'on' if runtime.telegram and runtime.telegram.running else 'off'}",
        f"AI: {'on · ' + setting.ai_model if setting.ai_enabled and setting.ai_model else 'off'}",
    ]
    if last_error:
        lines.append(f"Last issue: <i>{last_error.message[:200]}</i> ({human_ago(last_error.ts)})")
    if update.effective_message:
        await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_mute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    arg = " ".join(context.args or [])
    delta = parse_duration(arg) if arg else None
    if delta is None and not arg:
        delta = timedelta(hours=8)
    if delta is None:
        reply = "Usage: /mute 1h — or /mute 8h, /mute 24h"
    else:
        until = datetime.now(timezone.utc) + delta
        runtime.update_settings(muted_until=until)
        reply = f"🔕 Muted until {_fmt_until(until)}."
    if update.effective_message:
        await update.effective_message.reply_text(reply)


async def cmd_unmute(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    runtime.update_settings(muted_until=None)
    if update.effective_message:
        await update.effective_message.reply_text("🔔 Alerts are on again.")


async def cmd_pause(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    runtime.update_settings(paused=True)
    if update.effective_message:
        await update.effective_message.reply_text("⏸ All alerts paused. Send /resume to turn them back on.")


async def cmd_resume(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return await _deny(update)
    runtime.update_settings(paused=False, muted_until=None)
    if update.effective_message:
        await update.effective_message.reply_text("▶️ Alerts resumed.")


# --------------------------------------------------------------------------
# inline buttons
# --------------------------------------------------------------------------

async def on_callback(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _authorized(update):
        await query.answer("Not allowed.", show_alert=False)
        return
    try:
        _prefix, action, raw_id = (query.data or "").split(":", 2)
        item_id = int(raw_id)
    except (ValueError, AttributeError):
        await query.answer("Unknown action.")
        return

    if action == "mute":
        hours = item_id
        until = datetime.now(timezone.utc) + timedelta(hours=hours)
        runtime.update_settings(muted_until=until)
        await query.answer(f"Muted for {hours} h", show_alert=False)
        return

    if action == "noop":
        await query.answer()
        return

    if action == "int":
        _set_listing(item_id, status="notified", reason="interested ✅", feedback="interested")
        await query.answer("Saved as interested ✅", show_alert=False)
        return

    if action == "ign":
        _set_listing(item_id, status="ignored", reason="ignored by user")
        await query.answer("Ignored 🙈", show_alert=False)
        await _drop_keyboard(query)
        return

    if action == "scam":
        note = _flag_seller(item_id)
        await query.answer(f"Marked as scam. {note}", show_alert=False)
        await _drop_keyboard(query)
        return

    if action == "pause":
        with session_scope() as session:
            search = session.get(Search, item_id)
            if search is not None:
                search.enabled = False
                session.add(search)
        await query.answer("Search paused. Re-enable it in the web UI.", show_alert=True)
        return

    await query.answer("Unknown action.")


def _set_listing(listing_id: int, status: str, reason: str, feedback: str | None = None) -> None:
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return
        listing.status = status
        listing.reason = reason
        session.add(listing)
        evaluation = session.exec(
            select(Evaluation).where(Evaluation.listing_id == listing_id).order_by(Evaluation.id.desc())
        ).first()
        if evaluation and feedback:
            evaluation.user_feedback = feedback
            session.add(evaluation)


def _flag_seller(listing_id: int) -> str:
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return ""
        listing.status = "scam"
        listing.reason = "marked as scam by user"
        session.add(listing)
        evaluation = session.exec(
            select(Evaluation).where(Evaluation.listing_id == listing_id).order_by(Evaluation.id.desc())
        ).first()
        if evaluation:
            evaluation.user_feedback = "scam"
            session.add(evaluation)

        seller_id = str((listing.seller or {}).get("id") or "")
        if not seller_id or listing.source not in ("kleinanzeigen", "ebay", "facebook"):
            return "No seller id to block."
        existing = session.exec(
            select(SellerFlag).where(
                SellerFlag.source == listing.source, SellerFlag.seller_id == seller_id
            )
        ).first()
        if existing:
            return "Seller was already blocked."
        session.add(
            SellerFlag(
                source=listing.source,
                seller_id=seller_id,
                seller_name=(listing.seller or {}).get("name") or "",
                reason=f"scam listing {listing.external_id}",
            )
        )
        return "Seller blocked."


async def _drop_keyboard(query) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([]))
    except Exception:  # too old to edit, not fatal
        pass
