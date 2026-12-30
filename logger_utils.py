"""Central Logger Group & Owner Error Dispatcher for KAI."""

from __future__ import annotations

import logging
import time
import traceback
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

import config
from database import db
from ui_helpers import esc, sc

logger = logging.getLogger("kai-logger")

_ERROR_COOLDOWN: dict[str, float] = {}


async def send_log(bot: Bot, title: str, body: str) -> bool:
    """Send a clean OLIVIA-style HTML log card to LOGGER_GROUP_ID."""
    log_id = db.get_logger_id()
    if not log_id:
        return False
    log_pic = db.get_setting("logger_pic", "")
    text = (
        f"<b>{sc('KAI Log')} · {esc(title)}</b>\n"
        f"──────────────────────\n"
        f"{body}"
    )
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


async def send_error_log(
    bot: Bot,
    where: str,
    exc: BaseException,
    *,
    chat_id: int | None = None,
    user_id: int | None = None,
    cooldown_sec: int = 45,
) -> bool:
    """
    Send any runtime error cleanly to LOGGER_GROUP_ID (and fallback to Owner DM if Logger is unset/fails).
    Rate-limited per (where, error_type) so it never floods.
    """
    err_type = type(exc).__name__
    err_str = str(exc)
    # Never spam Logger group with normal Telegram long-polling reconnect noise
    if err_type in ("NetworkError", "TimedOut") or any(
        tok in err_str
        for tok in (
            "httpx.ReadError",
            "httpx.RemoteProtocolError",
            "httpx.ConnectError",
            "httpx.ReadTimeout",
            "Query is too old",
            "Message is not modified",
            "Timed out",
        )
    ):
        logger.debug("Suppressed transient error alert (%s): %s", err_type, err_str[:120])
        return False
    dedup_key = f"{where}:{err_type}"
    now = time.monotonic()
    if now - _ERROR_COOLDOWN.get(dedup_key, 0.0) < cooldown_sec:
        return False
    _ERROR_COOLDOWN[dedup_key] = now

    tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    short_tb = "".join(tb_lines[-4:])[-900:].strip()
    meta_parts = []
    if chat_id is not None:
        meta_parts.append(f"Chat: <code>{chat_id}</code>")
    if user_id is not None:
        meta_parts.append(f"User: <code>{user_id}</code>")
    meta_line = f"{' · '.join(meta_parts)}\n" if meta_parts else ""

    text = (
        f"<b>{sc('KAI Error Alert')}</b>\n"
        f"──────────────────────\n"
        f"<b>Where:</b> <code>{esc(where)}</code>\n"
        f"<b>Error:</b> <code>{esc(err_type)}: {esc(str(exc)[:220])}</code>\n"
        f"{meta_line}"
        f"──────────────────────\n"
        f"<pre>{esc(short_tb)}</pre>"
    )

    sent = False
    log_id = db.get_logger_id()
    if log_id:
        try:
            await bot.send_message(
                chat_id=log_id,
                text=text[:3900],
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            sent = True
        except TelegramError:
            pass

    if not sent:
        for oid in sorted(config.OWNER_IDS):
            try:
                await bot.send_message(
                    chat_id=oid,
                    text=text[:3900],
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                sent = True
            except TelegramError:
                continue
    return sent
