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
    "{user} clean shot. +4 locked — isi level pe tikna hai.",
    "Sharp, {user}. +4 aa gaye, par ek sahi se rank nahi banti — agla bhi nikal.",
    "{user} concept clear lag raha hai. +4 pocket me.",
    "Solid accuracy {user} (+4). Baaki log abhi options hi padh rahe hain.",
    "{user} ne bina fumble kiye +4 utha liya. Respect.",
    "Not bad {user}, +4 mil gaye. Speed aur badha ab.",
    "{user} — crisp. +4 added, momentum todna mat.",
    "Ye hui na baat {user}. +4 straight, aaj revision kaam aa raha hai.",
    "{user} +4. Exam hall me bhi yahi composure chahiye.",
    "Seedha target pe, {user} (+4). Silly mistake zero.",
    "{user} +4 secured. Option elimination sharp lag raha hai.",
    "Controlled play, {user}. +4. Next wala trap hoga, dhyan se.",
    "{user} ne time bhi bachaya aur +4 bhi nikala.",
    "Good catch {user} (+4). NCERT ki line yaad hai matlab.",
    "{user} +4. Slow clap band, ab consistent rehna hai.",
    "Ek aur +4, {user}. Consistency hi AIR banati hai.",
    "{user} — zero hesitation, +4 confirm.",
    "Sahi pakda {user} (+4). Is chapter pe grip strong hai.",
    "{user} +4. Competition se ek step aage.",
    "Clean execution {user} (+4). Overconfident mat hona bas.",
    "{user} +4. Yahi rhythm mock test me chahiye.",
    "Sorted, {user} (+4). Agla bhi aise hi crack kar.",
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
    "{user} -1. Jaldi baazi ka tax kat gaya.",
    "Classic NTA trap aur {user} phas gaya (-1).",
    "{user} -1. Option A aur C me confuse hua tha na? Revise kar.",
    "Negative marking dost nahi hai {user} (-1). Chhodna bhi ek skill hai.",
    "{user} -1. Pen utha ke solve karta toh sahi hota.",
    "Fumble ho gaya {user} (-1). Ab is topic ko bookmark kar le.",
    "{user} -1 — concept aata hai par apply karna bhool gaya.",
    "Ouch {user}, -1. Aise hi silly errors dream college door kar dete hain.",
    "{user} -1. 'Almost sahi tha' exam me zero marks deta hai.",
    "Galat track pe nikal gaya {user} (-1). Doubt ho toh poll pe reply karke puch.",
    "{user} -1. Ego side me rakh, 10 second explanation dekh le.",
    "Miss, {user} (-1). Speed ke chakkar me accuracy mat gira.",
    "{user} -1. Koi na, abhi galti pakadna exam hall se better hai.",
    "{user} -1. Ek line NCERT ki miss kar di tune.",
]

KAI_WRONG_STREAK_POOL = [
    "{user} lagatar {ws} galat (-1). Ruk ja 2 minute, pani pi aur NCERT dekh le pehle.",
    "{user} {ws} back-to-back misses (-1). Negative marking ka world record banana hai kya?",
    "Seriously {user}? Lagatar {ws} galat (-1). Ego side rakh aur basics revise kar.",
    "{user} {ws} in a row wrong. Tilt mode off kar, warna confidence aur girega.",
    "Break le {user} — {ws} galat lagatar. Doubt bhej, main 2 line me clear kar deta hoon.",
    "{user} {ws} straight misses. Aaj concept thoda shaky hai, notes khol le.",
    "Hold on {user} ({ws} wrong). Tukke maarna band kar aur pehle sawaal dobara padh.",
    "{user} {ws} misses. Koi shame nahi hai — par mistake notebook me likh le abhi.",
    "{user} lagatar {ws} negative. Main exam hall me bachane nahi aaunga — abhi fix kar.",
    "{user} {ws} wrong back-to-back. Chal reply me 'samjha de' bol, clear karte hain.",
]

KAI_COMBO_POOL = {
    3: "{user} — 3 in a row (+4). Form pakad liya hai, ab rukna mat.",
    5: "{user} 5x streak (+4). Pure GC ko peeche chhod raha hai tu.",
    7: "{user} 7x unbroken (+4). Serious AIR energy dikh rahi hai.",
    10: "{user} 10x streak (+4). Yeh hai actual topper mentality.",
}


def mention_html(user_id: int, full_name: str) -> str:
    safe_name = esc((full_name or "Aspirant")[:28])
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

    # Strict Mood-Aware Sticker / GIF (14% normal rate; always fires on 3+ streak / 2+ wrong streak; 50s GC cooldown)
    if media_enabled:
        is_milestone = (is_correct and combo >= 3) or ((not is_correct) and wrong_streak >= 2)
        if is_milestone or random.random() < 0.14:
            if is_correct:
                mood = "hype" if combo >= 3 else ("shocked" if random.random() < 0.25 else "hype")
            else:
                mood = "shocked" if wrong_streak >= 4 else "roast"
            sent_stk = await send_mood_sticker(
                bot=bot,
                chat_id=chat_id,
                mood=mood,
                force=bool(combo in (3, 5, 7, 10)),
                cooldown_sec=50,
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

    # Smart fallback: match exact emoji inside sticker set, NEVER echo the exact same sticker back
    if not chosen and fallback_set_name and match_emoji:
        try:
            sset = await bot.get_sticker_set(name=fallback_set_name)
            matching = [
                st.file_id for st in sset.stickers
                if st.emoji == match_emoji and (not exclude_file_unique_id or st.file_unique_id != exclude_file_unique_id)
            ]
            if matching:
                chosen = _pick_non_repeating_sticker(chat_id, matching)
        except TelegramError:
            pass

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
