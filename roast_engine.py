"""KAI Dynamic Poll Reaction Engine: Fresh Natural Hinglish (+4/-1) + Context Stickers/GIFs + Auto-Clean."""

from __future__ import annotations

import asyncio
import random
from collections import deque

from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

from ai_engine import generate_dynamic_poll_reaction
from database import db
from ui_helpers import esc

# Non-repeating recent-memory queues per chat so static fallbacks never repeat back-to-back
_RECENT_BY_CHAT: dict[int, deque[str]] = {}

KAI_CORRECT_POOL = [
    "{user} clean shot. +4 locked — isi level pe tikna hai.",
    "Sharp, {user}. +4 aa gaye, par ek sahi se rank nahi banti — agla bhi nikal.",
    "{user} concept clear lag raha hai. +4 pocket me.",
    "Solid accuracy {user} (+4). Baaki log abhi options hi padh rahe hain.",
    "{user} ne bina fumble kiye +4 utha liya. Respect.",
    "Not bad {user}, +4 mil gaye. Speed aur badha ab.",
    "{user} — crisp. +4 added, momentum todna mat.",
    "Ye hui na baat {user}. +4 straight, ego justified hai aaj.",
]

KAI_WRONG_POOL = [
    "{user} -1. Guess maar ke AIIMS/IIT nahi milta, NCERT khol.",
    "Ye kya mark kar diya {user}? -1 gaya — concept hila hua hai tera.",
    "{user} -1. Overconfidence me galat tick kiya na? Reality check le le.",
    "Bhai {user}, -1. Exam me aise hi rank 10,000 neeche girti hai.",
    "{user} -1 — question dhyan se padh leta toh free ke 4 marks the.",
    "Tukka fail ho gaya {user} (-1). Agle me dimaag laga, luck nahi.",
    "{user} -1. Itna basic miss karega toh cutoff kaise clear hogi?",
    "Galat, {user} (-1). Excuse mat banana, upar 💡 explanation padh.",
]

KAI_WRONG_STREAK_POOL = [
    "{user} lagatar {ws} galat (-1). Ruk ja 2 minute, pani pi aur NCERT dekh le pehle.",
    "{user} {ws} back-to-back misses (-1). Negative marking ka world record banana hai kya?",
    "Seriously {user}? Lagatar {ws} galat (-1). Ego side rakh aur basics revise kar.",
]

KAI_COMBO_POOL = {
    3: "{user} — 3 in a row (+4). Form pakad liya hai, ab rukna mat. 🔥",
    5: "{user} 5x streak (+4). Pure GC ko peeche chhod raha hai tu. ⚡",
    10: "{user} 10x unbroken streak (+4). Yeh hai actual topper mentality. 👑",
}


def mention_html(user_id: int, full_name: str) -> str:
    safe_name = esc((full_name or "Aspirant")[:28])
    return f'<a href="tg://user?id={user_id}">{safe_name}</a>'


def _pick_non_repeating(chat_id: int, pool: list[str]) -> str:
    recent = _RECENT_BY_CHAT.setdefault(chat_id, deque(maxlen=6))
    candidates = [p for p in pool if p not in recent] or pool
    chosen = random.choice(candidates)
    recent.append(chosen)
    return chosen


def build_fallback_reaction(
    chat_id: int,
    user_id: int,
    full_name: str,
    is_correct: bool,
    combo: int = 0,
    wrong_streak: int = 0,
) -> str:
    user_link = mention_html(user_id, full_name)
    if is_correct and combo in KAI_COMBO_POOL:
        return KAI_COMBO_POOL[combo].format(user=user_link)
    if not is_correct and wrong_streak >= 2:
        tpl = _pick_non_repeating(chat_id, KAI_WRONG_STREAK_POOL)
        return tpl.format(user=user_link, ws=wrong_streak)
    tpl = _pick_non_repeating(chat_id, KAI_CORRECT_POOL if is_correct else KAI_WRONG_POOL)
    return tpl.format(user=user_link)


async def send_gc_reaction(
    bot: Bot,
    chat_id: int,
    user_id: int,
    full_name: str,
    is_correct: bool,
    subject: str = "NEET",
    chapter: str = "NCERT",
    combo: int = 0,
    wrong_streak: int = 0,
    media_enabled: bool = True,
    auto_delete_sec: int = 90,
) -> None:
    """Send fresh KAI natural Hinglish poll reaction + optional Sticker/GIF with auto-clean."""
    user_link = mention_html(user_id, full_name)
    text = None

    # Use live AI for dynamic, non-repeated reactions when API key is configured
    ai_line = await generate_dynamic_poll_reaction(
        full_name=full_name,
        is_correct=is_correct,
        subject=subject,
        chapter=chapter,
        combo=combo,
        wrong_streak=wrong_streak,
    )
    if ai_line:
        safe_ai = esc(ai_line).replace("{USER}", user_link)
        if user_link not in safe_ai:
            safe_ai = f"{user_link} {safe_ai}"
        text = safe_ai
    else:
        text = build_fallback_reaction(chat_id, user_id, full_name, is_correct, combo, wrong_streak)

    sent_ids: list[int] = []
    try:
        msg = await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        sent_ids.append(msg.message_id)
    except TelegramError:
        return

    # Context-aware Sticker / GIF reaction on streaks or 2+ wrong answers (or 35% of votes)
    if media_enabled and (combo >= 3 or wrong_streak >= 2 or random.random() < 0.35):
        sticker_pool = db.get_media_pool("stickers_right" if is_correct else "stickers_wrong")
        gif_pool = db.get_media_pool("gifs_right" if is_correct else "gifs_wrong")
        try:
            if sticker_pool:
                s_msg = await bot.send_sticker(chat_id=chat_id, sticker=random.choice(sticker_pool))
                sent_ids.append(s_msg.message_id)
            elif gif_pool:
                g_msg = await bot.send_animation(chat_id=chat_id, animation=random.choice(gif_pool))
                sent_ids.append(g_msg.message_id)
        except TelegramError:
            pass

    if auto_delete_sec and auto_delete_sec > 0 and sent_ids:
        async def _clean() -> None:
            await asyncio.sleep(auto_delete_sec)
            for mid in sent_ids:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=mid)
                except TelegramError:
                    pass

        asyncio.create_task(_clean())
