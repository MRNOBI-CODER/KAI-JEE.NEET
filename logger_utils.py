"""Central Logger Group Dispatcher for KAI — sends live startup, user, group, mock & error logs."""

from __future__ import annotations

import logging
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

from database import db
from ui_helpers import esc

logger = logging.getLogger("kai-logger")


async def send_log(bot: Bot, title: str, body: str) -> None:
    """Send a clean HTML log card to LOGGER_GROUP_ID (if configured in .env or /owner)."""
    log_id = db.get_logger_id()
    if not log_id:
        return
    text = f"<b>[KAI LOG] {esc(title)}</b>\n──────────────────────\n{body}"
    try:
        await bot.send_message(
            chat_id=log_id,
            text=text[:3900],
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except TelegramError as exc:
        logger.warning("Logger send failed to %s: %s", log_id, exc)
