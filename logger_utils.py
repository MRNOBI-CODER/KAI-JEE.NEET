"""Central Logger Group Dispatcher for KAI (OLIVIA-style Logger ID + Optional Logger Pic)."""

from __future__ import annotations

import logging
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

from database import db
from ui_helpers import esc

logger = logging.getLogger("kai-logger")


async def send_log(bot: Bot, title: str, body: str) -> bool:
    """Send a clean HTML log card (with optional Logger Pic) to LOGGER_GROUP_ID."""
    log_id = db.get_logger_id()
    if not log_id:
        return False
    log_pic = db.get_setting("logger_pic", "")
    text = f"<b>[KAI LOG] {esc(title)}</b>\n──────────────────────\n{body}"
    try:
        if log_pic:
            await bot.send_photo(
                chat_id=log_id,
                photo=log_pic,
                caption=text[:1000],
                parse_mode=ParseMode.HTML,
            )
        else:
            await bot.send_message(
                chat_id=log_id,
                text=text[:3900],
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        return True
    except TelegramError as exc:
        logger.warning("Logger send failed to %s: %s", log_id, exc)
        return False
