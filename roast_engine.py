"""KAI Dynamic Poll Reaction Engine: Expanded Non-Repeating Hinglish Pools + Human Typing Delay + Stickers."""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque

from telegram import Bot
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError

from ai_engine import generate_dynamic_poll_reaction
from database import db
from ui_helpers import md_to_tg_html, esc

# Non-repeating recent-memory queues per chat (window 16 so zero back-to-back repeats)
_RECENT_BY_CHAT: dict[int, deque[str]] = {}
_STICKER_LAST_SENT: dict[int, float] = {}
_RECENT_STICKERS_BY_CHAT: dict[int, deque[str]] = {}

KAI_CORRECT_POOL = [
    "{user} clean shot. +1 locked — isi level pe tikna hai.",
    "Sharp, {user}. +1 mil gaya, par ek sahi se rank nahi banti — agla bhi nikalo.",
    "{user} concept solid lag raha hai. +1 pocket me.",
    "Solid accuracy {user} (+1). Baaki log abhi options hi padh rahe hain.",
    "{user} ne bina fumble kiye +1 utha liya. Respect.",
    "Nice one {user}, +1 done. Ab speed aur sharpen karo.",
    "{user} — crisp. +1 added, momentum tootne mat dena.",
    "Ye hui na baat {user}. +1 straight, revision kaam aa rahi hai.",
    "{user} +1. Exam hall me bhi yahi composure chahiye.",
    "Seedha target pe, {user} (+1). Silly mistake zero.",
    "{user} +1 secured. Option elimination kaafi sharp hai.",
    "Controlled play, {user}. +1. Agla wala trap hoga, dhyan rakhna.",
    "{user} ne time bhi bachaya aur +1 bhi nikala.",
    "Good catch {user} (+1). NCERT ki exact line yaad hai.",
    "{user} +1. Consistent rehna hi asli game hai.",
    "Ek aur +1, {user}. Consistency hi AIR banati hai.",
    "{user} — zero hesitation, +1 confirm.",
    "Sahi pakda {user} (+1). Is chapter pe grip strong hai.",
    "{user} +1. Competition se ek step aage.",
    "Clean execution {user} (+1). Overconfident mat hona bas.",
    "{user} +1. Yahi rhythm mock test me bhi chahiye.",
    "Sorted, {user} (+1). Agla bhi aise hi crack karo.",
]

KAI_WRONG_POOL = [
    "{user} -1. Guess maar ke AIIMS/IIT nahi milta, ek baar NCERT kholo.",
    "Ye kya mark kar diya {user}? -1 gaya — concept thoda hila hua hai.",
    "{user} -1. Jaldi me galat tick ho gaya na? Chhota sa reality check.",
    "{user}, -1. Exam me aise hi rank 10,000 neeche girti hai.",
    "{user} -1 — question dhyan se padh lete toh free ka +1 tha.",
    "Tukka fail ho gaya {user} (-1). Agle me logic lagao, luck nahi.",
    "{user} -1. Itna basic miss hoga toh cutoff kaise clear hogi?",
    "Galat, {user} (-1). Upar 💡 explanation dekho, turant clear hoga.",
    "{user} -1. Jaldi baazi ka tax kat gaya.",
    "Classic NTA trap aur {user} phas gaye (-1).",
    "{user} -1. Options me confusion ho gaya na? Ek baar revise kar lo.",
    "Negative marking dost nahi hai {user} (-1). Skip karna bhi ek skill hai.",
    "{user} -1. Pen utha ke rough solve kar lete toh sahi hota.",
    "Fumble ho gaya {user} (-1). Is topic ko note karke rakh lo.",
    "{user} -1 — concept aata hai par apply karne me slip ho gaya.",
    "Ouch {user}, -1. Aise hi silly errors dream college door kar dete hain.",
    "{user} -1. 'Almost sahi tha' exam me zero marks deta hai.",
    "Galat track pe nikal gaye {user} (-1). Doubt ho toh poll pe reply karke pucho.",
    "{user} -1. 10 second ruk ke upar explanation dekh lo, agla sahi hoga.",
    "Miss, {user} (-1). Speed ke chakkar me accuracy mat girao.",
    "{user} -1. Koi na, abhi galti pakadna exam hall se better hai.",
    "{user} -1. Ek chhoti si NCERT line miss ho gayi.",
]

KAI_WRONG_STREAK_POOL = [
    "{user} lagatar {ws} galat (-1). 2 minute ruk jao, paani piyo aur concept revise karo.",
    "{user} {ws} back-to-back misses (-1). Negative marking ko rokna padega.",
    "{user}, lagatar {ws} galat (-1). Thoda slow down karo aur basics dekh lo.",
    "{user} {ws} in a row wrong. Jaldi baazi band karo, accuracy pe focus rakho.",
    "Break lo {user} — {ws} galat lagatar. Doubt bhejo, 2 line me clear kar deta hoon.",
    "{user} {ws} straight misses. Aaj ye topic thoda shaky hai, notes khol lo.",
    "Hold on {user} ({ws} wrong). Tukke band karo aur sawaal dobara dhyan se padho.",
    "{user} {ws} misses. Koi baat nahi — bas mistake notebook me note kar lo abhi.",
    "{user} lagatar {ws} negative. Exam hall se pehle abhi fix kar lo isko.",
    "{user} {ws} wrong back-to-back. Poll pe reply karke 'samjha de' bolo, clear karte hain.",
]

KAI_COMBO_POOL = {
    3: "{user} — 3 in a row (+1). Form pakad liya hai, ab rukna mat.",
    5: "{user} 5x streak (+1). Pure group ko peeche chhod diya.",
    7: "{user} 7x unbroken (+1). Serious AIR energy dikh rahi hai.",
    10: "{user} 10x streak (+1). Yeh hai actual topper mentality.",
}


def mention_html(user_id: int, full_name: str) -> str:
    cleaned = " ".join((full_name or "Aspirant").split()).strip()
    safe_name = esc((cleaned or "Aspirant")[:28])
    return f'<a href="tg://user?id={user_id}">{safe_name}</a>'


def _pick_non_repeating(chat_id: int, pool: list[str]) -> str:
    recent = _RECENT_BY_CHAT.setdefault(chat_id, deque(maxlen=16))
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
    """Send fresh KAI natural Hinglish poll reaction + human typing delay + optional Sticker/GIF."""
    user_link = mention_html(user_id, full_name)

    # Human typing indicator + subtle natural delay (0.5 - 1.4s)
    try:
        await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    except TelegramError:
        pass
    await asyncio.sleep(random.uniform(0.5, 1.4))

    ai_line = await generate_dynamic_poll_reaction(
        full_name=full_name,
        is_correct=is_correct,
        subject=subject,
        chapter=chapter,
        combo=combo,
        wrong_streak=wrong_streak,
    )
    if ai_line:
        safe_ai = md_to_tg_html(ai_line).replace("{USER}", user_link)
        safe_ai = safe_ai.replace("!!.", "!!").replace("!.", "!")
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

    # Rare, Owner-Curated Milestone-Only Sticker / GIF (ZERO random spam; only fires on 5+ streak or 3+ wrong streak)
    if media_enabled:
        is_milestone = (is_correct and combo >= 5) or ((not is_correct) and wrong_streak >= 3)
        if is_milestone:
            mood = "hype" if is_correct else ("shocked" if wrong_streak >= 4 else "roast")
            sent_stk = await send_mood_sticker(
                bot=bot,
                chat_id=chat_id,
                mood=mood,
                force=False,
                cooldown_sec=180,
                auto_delete_sec=auto_delete_sec,
            )
            if not sent_stk and is_milestone:
                gif_pool = db.get_media_pool("gifs_right" if is_correct else "gifs_wrong")
                if gif_pool:
                    try:
                        g_msg = await bot.send_animation(chat_id=chat_id, animation=random.choice(gif_pool))
                        sent_ids.append(g_msg.message_id)
                        _STICKER_LAST_SENT[chat_id] = time.monotonic()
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


def _pick_non_repeating_sticker(chat_id: int, pool: list[str]) -> str | None:
    if not pool:
        return None
    recent = _RECENT_STICKERS_BY_CHAT.setdefault(chat_id, deque(maxlen=8))
    candidates = [s for s in pool if s not in recent] or pool
    chosen = random.choice(candidates)
    recent.append(chosen)
    return chosen


async def send_mood_sticker(
    bot: Bot,
    chat_id: int,
    mood: str,
    reply_to_message_id: int | None = None,
    force: bool = False,
    cooldown_sec: int = 50,
    auto_delete_sec: int = 0,
    fallback_set_name: str | None = None,
    match_emoji: str | None = None,
    exclude_file_unique_id: str | None = None,
) -> bool:
    """
    Send a strictly mood-matched sticker with per-chat cooldown and recent-8 anti-repeat.
    Never sends an unrelated sticker if the mood bucket is empty (unless matching emoji in fallback_set_name).
    """
    m = (mood or "").strip().lower()
    if not m or m == "none":
        return False

    now = time.monotonic()
    if not force and (now - _STICKER_LAST_SENT.get(chat_id, 0.0) < cooldown_sec):
        return False

    pool = list(db.get_mood_stickers(m))
    chosen = _pick_non_repeating_sticker(chat_id, pool)

    # Strictly use Owner-curated mood pools only — NEVER steal or echo random stickers from user packs

    if not chosen:
        return False

    try:
        await bot.send_chat_action(chat_id=chat_id, action=ChatAction.CHOOSE_STICKER)
        await asyncio.sleep(random.uniform(0.7, 1.0))
    except TelegramError:
        pass

    try:
        s_msg = await bot.send_sticker(
            chat_id=chat_id,
            sticker=chosen,
            reply_to_message_id=reply_to_message_id,
        )
        _STICKER_LAST_SENT[chat_id] = now
        if auto_delete_sec and auto_delete_sec > 0:
            async def _del_stk() -> None:
                await asyncio.sleep(auto_delete_sec)
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=s_msg.message_id)
                except TelegramError:
                    pass
            asyncio.create_task(_del_stk())
        return True
    except TelegramError:
        return False
