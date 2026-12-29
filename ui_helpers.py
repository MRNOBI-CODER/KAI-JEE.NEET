"""UI helpers, minimal small-caps aesthetic, Markdown->HTML cleaner & Bot API 9.4 colored buttons."""

from __future__ import annotations

import html
import re
from telegram import InlineKeyboardButton, WebAppInfo

_SMALL_CAPS_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ",
)
_BOLD_SERIF_CAPS = dict(
    zip(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙",
    )
)

_SUP_MAP = str.maketrans("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ")
_SUB_MAP = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")

_LATEX_SYMBOLS = {
    r"\rightarrow": "→",
    r"\to": "→",
    r"\leftarrow": "←",
    r"\leftrightarrow": "↔",
    r"\Rightarrow": "⇒",
    r"\times": "×",
    r"\cdot": "·",
    r"\pm": "±",
    r"\mp": "∓",
    r"\leq": "≤",
    r"\le": "≤",
    r"\geq": "≥",
    r"\ge": "≥",
    r"\neq": "≠",
    r"\ne": "≠",
    r"\approx": "≈",
    r"\infty": "∞",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\Delta": "Δ",
    r"\theta": "θ",
    r"\lambda": "λ",
    r"\mu": "μ",
    r"\pi": "π",
    r"\sigma": "σ",
    r"\omega": "ω",
    r"\Omega": "Ω",
    r"\deg": "°",
    r"\circ": "°",
    r"\sqrt": "√",
    r"\sum": "Σ",
    r"\int": "∫",
    r"\partial": "∂",
    r"\propto": "∝",
}


def sc(text: str) -> str:
    """Convert text to EGO signature mixed font: Bold Serif first letter + Small-Caps rest."""
    s = str(text or "")
    out: list[str] = []
    new_word = True
    for ch in s:
        if ch.isascii() and ch.isalpha():
            if new_word:
                out.append(_BOLD_SERIF_CAPS.get(ch.upper(), ch))
                new_word = False
            else:
                out.append(ch.translate(_SMALL_CAPS_MAP))
        else:
            out.append(ch)
            new_word = not (ch.isalnum() or ch == "'")
    return "".join(out)


def esc(text: str) -> str:
    return html.escape(str(text or ""))


def _clean_latex_expr(expr: str) -> str:
    s = expr.strip()
    for k, v in _LATEX_SYMBOLS.items():
        s = s.replace(k, v)
    # \frac{a}{b} -> (a/b)
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1/\2)", s)
    # \text{...} -> ...
    s = re.sub(r"\\(?:text|mathrm|mathbf)\{([^{}]+)\}", r"\1", s)
    # Superscripts x^{2} or x^2
    s = re.sub(r"\^\{([0-9+\-=()n]+)\}", lambda m: m.group(1).translate(_SUP_MAP), s)
    s = re.sub(r"\^([0-9n])", lambda m: m.group(1).translate(_SUP_MAP), s)
    # Subscripts H_{2} or H_2
    s = re.sub(r"_\{([0-9+\-=()]+)\}", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = re.sub(r"_([0-9])", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    return s


def md_to_tg_html(text: str) -> str:
    """
    Convert AI Markdown + basic LaTeX into crisp Telegram-safe HTML with ZERO raw ** or $ symbols.
    """
    raw = str(text or "").replace("\r\n", "\n")

    # 1) Protect fenced code blocks ```...```
    code_blocks: list[str] = []

    def _stash_block(m: re.Match) -> str:
        inner = m.group(1).strip("\n")
        code_blocks.append(f"<pre>{html.escape(inner)}</pre>")
        return f"\x00CB{len(code_blocks) - 1}\x00"

    raw = re.sub(r"```(?:[a-zA-Z0-9_+-]+)?\n?(.*?)```", _stash_block, raw, flags=re.S)

    # 2) Protect inline code `...`
    inline_codes: list[str] = []

    def _stash_inline(m: re.Match) -> str:
        inline_codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00IC{len(inline_codes) - 1}\x00"

    raw = re.sub(r"`([^`\n]+)`", _stash_inline, raw)

    # 3) Clean LaTeX math delimiters $$...$$ and $...$ before escaping
    raw = re.sub(r"\$\$(.+?)\$\$", lambda m: _clean_latex_expr(m.group(1)), raw, flags=re.S)
    raw = re.sub(r"\$([^$\n]+)\$", lambda m: _clean_latex_expr(m.group(1)), raw)

    # 4) Escape HTML entities safely
    s = html.escape(raw)

    # 5) Markdown headings (# Title -> bold)
    s = re.sub(r"(?m)^#{1,4}\s+(.+)$", r"<b>\1</b>", s)

    # 6) Bullet markers (* item or - item -> • item)
    s = re.sub(r"(?m)^[\-\*]\s+", "• ", s)

    # 7) Bold **text** and __text__
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s, flags=re.S)
    s = re.sub(r"__(.+?)__", r"<b>\1</b>", s, flags=re.S)

    # 8) Italic *text* (only non-space bounded so math/stray stars never break)
    s = re.sub(r"(?<!\w)\*([^\s\*][^\*\n]*?[^\s\*]|[^\s\*])\*(?!\w)", r"<i>\1</i>", s)

    # 9) Clean any stray standalone ** or __ left over
    s = s.replace("**", "").replace("__", "")

    # 10) Restore code blocks & inline code
    for idx, block in enumerate(code_blocks):
        s = s.replace(f"\x00CB{idx}\x00", block)
    for idx, ic in enumerate(inline_codes):
        s = s.replace(f"\x00IC{idx}\x00", ic)

    return s.strip()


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


async def safe_edit_msg(msg, text: str, **kwargs) -> None:
    """Edit text OR photo/video/document caption seamlessly; never crash with BadRequest."""
    from telegram.error import BadRequest

    has_media = bool(
        getattr(msg, "photo", None)
        or getattr(msg, "video", None)
        or getattr(msg, "document", None)
        or getattr(msg, "animation", None)
    )
    try:
        if has_media:
            cap_kwargs = {k: v for k, v in kwargs.items() if k != "disable_web_page_preview"}
            await msg.edit_caption(caption=text[:1020], **cap_kwargs)
        else:
            await msg.edit_text(text, **kwargs)
    except BadRequest as exc:
        low = str(exc).lower()
        if "message is not modified" in low:
            return
        if "there is no text in the message to edit" in low:
            cap_kwargs = {k: v for k, v in kwargs.items() if k != "disable_web_page_preview"}
            try:
                await msg.edit_caption(caption=text[:1020], **cap_kwargs)
                return
            except Exception:
                pass
        try:
            await msg.reply_text(text, **kwargs)
        except Exception:
            pass
