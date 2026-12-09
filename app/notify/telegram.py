"""Telegram: alerts with inline buttons, commands and a test message.

One `TelegramService` owns the python-telegram-bot Application. It is started in
the FastAPI lifespan and reconfigured when the token changes in the settings UI.
If the token is empty or invalid the rest of the app keeps working.
"""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import Conflict, InvalidToken, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from app.db.models import Listing, Search, Setting
from app.db.session import session_scope
from app.runtime import runtime
from app.util import format_money, parse_duration

log = logging.getLogger(__name__)

MUTE_CHOICES = (1, 8, 24)


# --------------------------------------------------------------------------
# formatting
# --------------------------------------------------------------------------

def _esc(text: Any, limit: int | None = None) -> str:
    value = html.escape(str(text or ""))
    if limit and len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value


def _score_line(deal: int | None, scam: int | None) -> str:
    parts = []
    if deal is not None:
        parts.append(f"Deal <b>{deal}</b>/100")
    if scam is not None:
        parts.append(f"Scam risk <b>{scam}</b>/100")
    return " · ".join(parts)


REFERENCE_LABELS = {
    "ebay": "eBay new",
    "amazon": "Amazon new",
    "median_new": "new median",
    "median_used": "used median",
    "median": "market median",
}


def _relative(price: float | None, reference: float | None, source: str | None = None) -> str | None:
    if not price or not reference or reference <= 0:
        return None
    pct = (price - reference) / reference * 100
    if pct > -1:
        return None
    label = REFERENCE_LABELS.get(source or "", "reference")
    return f"−{abs(pct):.0f} % vs. {label} {format_money(reference)}"


def alert_kind(listing: Listing) -> str:
    return "shop" if listing.source in ("mydealz", "geizhals", "shop") else "market"


def build_alert(
    listing: Listing,
    evaluation,
    search: Search | None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Return (HTML text, keyboard) for one listing."""
    lines: list[str] = []

    title = _esc(listing.title, 200) or "(no title)"
    lines.append(f"<b>{title}</b>")

    price = listing.total_price
    price_line = f"<b>{format_money(price, listing.currency)}</b>"
    if listing.shipping_price:
        price_line += f" (incl. {format_money(listing.shipping_price)} shipping)"
    if listing.source == "kleinanzeigen":
        price_line += " · Kleinanzeigen"
    elif listing.source == "ebay":
        price_line += " · eBay"
    elif listing.source == "mydealz":
        price_line += " · mydealz"
    elif listing.source == "facebook":
        price_line += " · Facebook"
    elif listing.source:
        price_line += f" · {_esc(listing.source)}"
    lines.append(price_line)

    reference = getattr(evaluation, "reference_price", None) if evaluation else None
    ref_line = _relative(listing.price, reference, getattr(evaluation, "reference_source", None))
    if ref_line:
        lines.append(_esc(ref_line))

    meta = " · ".join(
        x for x in (_esc(listing.location), _esc(listing.condition)) if x
    )
    if meta:
        lines.append(f"<i>{meta}</i>")

    scores = _score_line(
        getattr(evaluation, "ai_deal_score", None),
        getattr(evaluation, "rule_scam_score", None) if evaluation else None,
    )
    if evaluation is not None and evaluation.ai_scam_risk is not None:
        scores = _score_line(evaluation.ai_deal_score, evaluation.ai_scam_risk)
    if scores:
        lines.append(scores)

    if evaluation is not None:
        reasons = list(evaluation.rule_reasons or [])[:3]
        if reasons:
            lines.append("• " + "\n• ".join(_esc(r, 120) for r in reasons))
        if evaluation.ai_reasoning:
            lines.append(f"🤖 <i>{_esc(evaluation.ai_reasoning, 240)}</i>")

    lines.append(f'<a href="{_esc(listing.url, 500)}">Open listing</a>')

    aid = listing.id or 0
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Interested", callback_data=f"act:int:{aid}"),
                InlineKeyboardButton("🙈 Ignore", callback_data=f"act:ign:{aid}"),
            ],
            [
                InlineKeyboardButton("🚩 Scam", callback_data=f"act:scam:{aid}"),
                *(
                    [
                        InlineKeyboardButton(
                            f"⏸ Pause search",
                            callback_data=f"act:pause:{search.id}" if search else "act:noop:0",
                        )
                    ]
                    if search
                    else []
                ),
            ],
            [
                InlineKeyboardButton(f"🔕 {h}h", callback_data=f"act:mute:{h}")
                for h in MUTE_CHOICES
            ],
        ]
    )
    return "\n".join(lines), keyboard


# --------------------------------------------------------------------------
# service
# --------------------------------------------------------------------------

class TelegramService:
    def __init__(self) -> None:
        self.application: Application | None = None
        self._token: str = ""
        self._chat_id: str = ""
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        setting = runtime.settings
        return bool(setting.telegram_enabled and setting.telegram_token and setting.telegram_chat_id)

    @property
    def chat_id(self) -> str:
        return self._chat_id or runtime.settings.telegram_chat_id

    @property
    def running(self) -> bool:
        return self.application is not None

    async def start(self) -> None:
        setting = runtime.settings
        if not setting.telegram_enabled:
            return
        if not setting.telegram_token or not setting.telegram_chat_id:
            log.info("Telegram enabled but token/chat id missing; staying off")
            return
        await self._launch(setting.telegram_token, setting.telegram_chat_id)

    async def reconfigure(self) -> None:
        """Called after the settings page is saved."""
        setting = runtime.settings
        if not (setting.telegram_enabled and setting.telegram_token and setting.telegram_chat_id):
            await self.stop()
            return
        if self.application is not None and setting.telegram_token == self._token and setting.telegram_chat_id == self._chat_id:
            return
        await self.stop()
        await self._launch(setting.telegram_token, setting.telegram_chat_id)

    async def _launch(self, token: str, chat_id: str) -> None:
        from app.config import get_settings

        if not get_settings().background_tasks:
            # Tests and CLI runs must not talk to Telegram.
            return
        async with self._lock:
            if self.application is not None:
                return
            try:
                app = Application.builder().token(token).build()
                self._register_handlers(app)
                await app.initialize()
                await app.start()
                if app.updater is not None:
                    await app.updater.start_polling(
                        drop_pending_updates=True,
                        allowed_updates=["message", "callback_query"],
                    )
                self.application = app
                self._token = token
                self._chat_id = str(chat_id)
                try:
                    await app.bot.set_my_commands(
                        [
                            BotCommand("status", "Show status"),
                            BotCommand("mute", "Mute alerts: /mute 8h"),
                            BotCommand("unmute", "Unmute alerts"),
                            BotCommand("pause", "Pause all alerts"),
                            BotCommand("resume", "Resume alerts"),
                            BotCommand("help", "Show help"),
                        ]
                    )
                except TelegramError:
                    pass
                log.info("Telegram bot polling started")
            except InvalidToken:
                log.error("Telegram token rejected by Telegram")
            except Exception:  # network down, conflict, ...
                log.exception("Telegram bot failed to start")

    async def stop(self) -> None:
        async with self._lock:
            app, self.application = self.application, None
            if app is None:
                return
            try:
                if app.updater is not None and app.updater.running:
                    await app.updater.stop()
                if app.running:
                    await app.stop()
                await app.shutdown()
            except Exception:
                log.exception("Error while stopping Telegram bot")

    # -- sending ----------------------------------------------------------
    async def send(
        self,
        text: str,
        keyboard: InlineKeyboardMarkup | None = None,
        photo_url: str | None = None,
        chat_id: str | None = None,
    ) -> bool:
        app = self.application
        target = chat_id or self.chat_id
        if app is None or not target:
            log.warning("Telegram not running; message dropped")
            return False
        kwargs = dict(
            chat_id=target,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        try:
            if photo_url:
                try:
                    await app.bot.send_photo(photo=photo_url, caption=text[:1024], **kwargs)
                    return True
                except Exception as exc:
                    log.info("send_photo failed (%s); falling back to text", exc)
            if len(text) > 4000:
                text = text[:3990] + "…"
            await app.bot.send_message(
                text=text,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                **kwargs,
            )
            return True
        except TelegramError as exc:
            log.warning("Telegram send failed: %s", exc)
            return False

    async def send_alert(
        self,
        listing: Listing,
        evaluation,
        search: Search | None,
        photo: bool = True,
    ) -> bool:
        text, keyboard = build_alert(listing, evaluation, search)
        image = (
            listing.image_url
            if photo and listing.source in ("kleinanzeigen", "ebay", "facebook")
            else None
        )
        return await self.send(text, keyboard, photo_url=image)

    async def send_test(self) -> tuple[bool, str]:
        setting = runtime.settings
        if not setting.telegram_token:
            return False, "No bot token saved yet."
        if not setting.telegram_chat_id:
            return False, "No chat ID saved yet."
        if self.application is None:
            await self.reconfigure()
        if self.application is None:
            return False, "Could not start the bot — check the token and the server logs."
        ok = await self.send(
            "✅ <b>DealFinder test</b>\nTelegram is configured correctly. "
            "Alerts will arrive in this chat."
        )
        return (True, "Test message sent.") if ok else (False, "Telegram rejected the message — check the chat ID.")

    # -- handlers ---------------------------------------------------------
    def _register_handlers(self, app: Application) -> None:
        from app.notify.commands import (
            cmd_help,
            cmd_mute,
            cmd_pause,
            cmd_resume,
            cmd_status,
            cmd_unmute,
            on_callback,
        )

        app.add_handler(CommandHandler("start", cmd_help))
        app.add_handler(CommandHandler("help", cmd_help))
        app.add_handler(CommandHandler("status", cmd_status))
        app.add_handler(CommandHandler("mute", cmd_mute))
        app.add_handler(CommandHandler("unmute", cmd_unmute))
        app.add_handler(CommandHandler("pause", cmd_pause))
        app.add_handler(CommandHandler("resume", cmd_resume))
        app.add_handler(CallbackQueryHandler(on_callback))


def get_telegram() -> TelegramService:
    if runtime.telegram is None:
        runtime.telegram = TelegramService()
    return runtime.telegram
