"""UI helpers, minimal small-caps aesthetic, progress bars & Bot API 9.4 colored buttons."""

from __future__ import annotations

import html
from telegram import InlineKeyboardButton, WebAppInfo

_SMALL_CAPS_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ",
)


def sc(text: str) -> str:
    """Convert ASCII letters to crisp minimal small-caps for KAI UI headers & buttons."""
    return str(text or "").translate(_SMALL_CAPS_MAP)


def esc(text: str) -> str:
    return html.escape(str(text or ""))


def progress_bar(current: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "▱" * width
    filled = max(0, min(width, round((current / total) * width)))
    return "▰" * filled + "▱" * (width - filled)


def accuracy_pct(correct: int, total: int) -> float:
    return round((correct / total) * 100, 1) if total > 0 else 0.0


def styled_btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    web_app: WebAppInfo | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    """
    Create an InlineKeyboardButton with Bot API 9.4 style ('primary' | 'success' | 'danger')
    with safe fallback for older PTB builds.
    """
    kwargs: dict = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if web_app is not None:
        kwargs["web_app"] = web_app
    if style:
        try:
            return InlineKeyboardButton(**kwargs, api_kwargs={"style": style})
        except TypeError:
            pass
    return InlineKeyboardButton(**kwargs)


def truncate_poll_text(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
