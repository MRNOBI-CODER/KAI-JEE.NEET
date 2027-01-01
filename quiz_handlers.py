"""KAI Core Handlers — Clean Professional English UI + Real Human Hinglish KAI Companion."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any

from telegram import InlineKeyboardMarkup, Poll, Update, WebAppInfo
from telegram.constants import ChatAction, ChatMemberStatus, ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

import config
from ai_engine import (
    analyze_web_link,
    analyze_youtube_lecture,
    solve_pdf_doubt,
    solve_text_file_doubt,
    diagnose_performance,
    generate_ai_questions,
    generate_dm_start_warning,
    generate_formula_sheet,
    generate_revision_capsule,
    generate_study_timetable,
    generate_group_entry_declaration,
    kai_natural_chat,
    solve_doubt,
    solve_photo_doubt,
    solve_video_doubt,
    solve_voice_doubt,
)
from multimodal import extract_first_url, extract_youtube_id, fetch_url_context, fetch_youtube_context
from auto_quiz import send_quiz_poll_to_chat
from database import db
from owner_panel import handle_owner_input
from pdf_report import generate_pdf_report
from question_engine import engine, normalize_subject
from roast_engine import send_gc_reaction
from intent_router import detect_concept_misconception, detect_intent, extract_mood_tag
from roast_engine import send_mood_sticker
from sticker_brain import extract_sticker_pack_name, import_sticker_pack, pick_smart_sticker
from logger_utils import send_log
from humanizer import chunk_casual_reply, compute_typing_delay
from reality_engine import get_exam_countdowns
from ui_helpers import safe_edit_msg, accuracy_pct, esc, md_to_tg_html, progress_bar, sc, styled_btn, truncate_poll_text

logger = logging.getLogger(__name__)

ACTIVE_MOCKS: dict[int, dict[str, Any]] = {}
USER_COMBOS: dict[tuple[int, int], int] = {}
USER_WRONG_STREAK: dict[tuple[int, int], int] = {}
BOT_START_TS = time.time()
_YT_QUIZ_CACHE: dict[str, dict[str, Any]] = {}
LAST_KAI_INTERACTION: dict[tuple[int, int], float] = {}


def _normalize_fsub_target(raw: str) -> tuple[str | int | None, str]:
    """Normalize force-sub channel identifier (@username, t.me/username, or -100... ID) and return (chat_id, join_url)."""
    val = (raw or "").strip()
    if not val:
        return None, config.SUPPORT_CHANNEL
    low = val.lower()
    if low.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        slug = val.split("t.me/", 1)[1].strip().strip("/").split("?")[0]
        if slug.startswith("+") or slug.startswith("joinchat/"):
            return None, val if val.startswith("http") else f"https://{val}"
        return f"@{slug}", f"https://t.me/{slug}"
    if val.lstrip("-").isdigit():
        return int(val), config.SUPPORT_CHANNEL
    uname = val if val.startswith("@") else f"@{val}"
    return uname, f"https://t.me/{uname.lstrip('@')}"


async def _is_user_joined_fsub(bot, fsub_raw: str, user_id: int) -> bool:
    """Return True if user is a member, OR if force-sub cannot be verified (e.g., bot not admin in channel)."""
    target, _ = _normalize_fsub_target(fsub_raw)
    if target is None:
        return True
    try:
        member = await bot.get_chat_member(chat_id=target, user_id=user_id)
        status = member.status
        if status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            return True
        if status == ChatMemberStatus.RESTRICTED and getattr(member, "is_member", False):
            return True
        return False
    except TelegramError as exc:
        # Fail-open if bot isn't admin in the channel or member list is inaccessible so joined users are never locked out
        logger.warning("Force-sub check skipped for %s (ensure bot is admin in channel): %s", fsub_raw, exc)
        return True
    except Exception as exc:
        logger.warning("Force-sub unexpected error for %s: %s", fsub_raw, exc)
        return True


async def _check_access(update: Update, context: ContextTypes.DEFAULT_TYPE, enforce_gc: bool = False) -> bool:
    user = update.effective_user
    msg = update.effective_message
    if not user:
        return True

    is_privileged = db.is_sudo(user.id) or (user.id in config.OWNER_IDS) or (user.id in config.ALIZA_USER_IDS)
    if db.is_maintenance() and not is_privileged:
        if msg:
            await msg.reply_text("System maintenance is currently active. Please try again shortly.")
        return False

    fsub_channels = db.get_force_sub_list()
    is_private = update.effective_chat and update.effective_chat.type == ChatType.PRIVATE
    if fsub_channels and not is_privileged and (is_private or enforce_gc):
        statuses = await asyncio.gather(
            *(_is_user_joined_fsub(context.bot, ch, user.id) for ch in fsub_channels)
        )
        missing: list[tuple[str, str]] = []
        for ch, ok_joined in zip(fsub_channels, statuses):
            if not ok_joined:
                target, join_url = _normalize_fsub_target(ch)
                label = str(target) if isinstance(target, str) else "Official Channel"
                missing.append((label, join_url))
        if missing:
            if len(missing) == 1:
                join_btns = [[styled_btn(sc("Join Channel"), url=missing[0][1], style="primary")]]
            elif len(missing) == 2:
                join_btns = [[
                    styled_btn(sc("Join Channel 1"), url=missing[0][1], style="primary"),
                    styled_btn(sc("Join Channel 2"), url=missing[1][1], style="primary"),
                ]]
            else:
                join_btns = [
                    [styled_btn(sc(f"Join Channel {idx}"), url=j_url, style="primary")]
                    for idx, (_, j_url) in enumerate(missing, 1)
                ]
            rows = join_btns + [[styled_btn(sc("Verify Membership"), callback_data="act:verify_fsub", style="success")]]
            kb = InlineKeyboardMarkup(rows)
            plural = "Channels" if len(missing) > 1 else "Channel"
            if msg:
                await msg.reply_text(
                    f"<b>{sc('Access Required')}</b>\n\n"
                    f"{sc(f'Join Our Official {plural} Below To Unlock KAI Quiz Engines, Daily Standings & Diagnostic Reports.')}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
            return False
    return True


async def _send_action(bot, chat_id: int, action: str = ChatAction.TYPING) -> None:
    try:
        await bot.send_chat_action(chat_id=chat_id, action=action)
    except Exception:
        pass


def _home_text(user_row: dict[str, Any]) -> str:
    qc = engine.get_counts()
    stream = user_row.get("stream", "NEET")
    xp = int(user_row.get("xp", 0))
    streak = int(user_row.get("streak_days", 1))
    uid = user_row.get("user_id")
    raw_name = " ".join((user_row.get("full_name") or "Student").split()).strip() or "Student"
    name_html = f'<a href="tg://user?id={uid}">{esc(raw_name)}</a>' if uid else esc(raw_name)
    return (
        f"<b>{sc(db.get_bot_name())}</b> · <code>{sc('NEET & JEE Companion')}</code>\n"
        f"──────────────────────\n"
        f"<b>{sc('Aspirant')}:</b> {name_html}\n"
        f"<b>{sc('Track')}:</b> <code>{stream}</code> · <b>{sc('Streak')}:</b> <code>{streak}d</code>\n"
        f"<b>{sc('Tier')}:</b> {esc(config.get_rank(xp))} (<code>{xp} XP</code>)\n"
        f"──────────────────────\n"
        f"<b>{sc('Question Bank')}:</b> <code>{qc['Total']} MCQs</code> + Auto-Fresh\n"
        f"Bio <code>{qc['Biology']}</code> · Chem <code>{qc['Chemistry']}</code> · Phy <code>{qc['Physics']}</code> · Maths <code>{qc['Mathematics']}</code>\n\n"
        f"<i>Send any doubt, photo, PDF, or link — or use /refer to challenge friends.</i>"
    )


def _home_keyboard(stream: str = "NEET") -> InlineKeyboardMarkup:
    rows = [
        [
            styled_btn(sc("Instant Poll"), callback_data="act:quick_poll", style="primary"),
            styled_btn(sc("NTA Mock Test"), callback_data="act:mock_menu", style="success"),
        ],
        [
            styled_btn(sc("NEET Track"), callback_data="act:poll_neet"),
            styled_btn(sc("JEE Track"), callback_data="act:poll_jee"),
        ],
        [
            styled_btn(sc("Chapter Drill"), callback_data="act:chapters"),
            styled_btn(sc("PYQ Archive"), callback_data="act:pyq_poll"),
        ],
        [
            styled_btn(sc("Leaderboards"), callback_data="act:leaderboard"),
            styled_btn(sc("Daily Top 50"), callback_data="act:dailytop"),
        ],
        [
            styled_btn(sc(f"Track: {stream}"), callback_data="act:switch_stream"),
            styled_btn(sc("Profile"), callback_data="act:profile"),
        ],
    ]
    if config.WEBAPP_URL:
        rows.append([styled_btn(sc("Open CBT Web Portal"), web_app=WebAppInfo(url=config.WEBAPP_URL), style="primary")])
    rows.append(
        [
            styled_btn(sc("Invite Squad"), callback_data="act:refer", style="success"),
            styled_btn(sc("Commands"), callback_data="act:help"),
        ]
    )
    rows.append(
        [
            styled_btn(f"✦ {sc('Developer')} ✦", url="https://t.me/EGOxCORE", style="primary"),
        ]
    )
    return InlineKeyboardMarkup(rows)


# ---------- Sleek Admin-Only GC Setup Panel (MY_CHAT_MEMBER + /settings) ----------
def _gc_setup_text(cfg: dict[str, Any]) -> str:
    mode = cfg.get("stream", "BOTH")
    mode_label = "NEET Only" if mode == "NEET" else ("JEE Only" if mode == "JEE" else "Both (NEET + JEE)")
    auto_state = "ON" if cfg.get("auto_enabled") else "OFF"
    react_state = "ON" if cfg.get("reactions_enabled", 1) else "OFF"
    media_state = "ON" if cfg.get("media_reactions_enabled", 1) else "OFF"
    chat_state = "ON" if cfg.get("natural_chat_enabled", 1) else "OFF"
    timer_lbl = "Open" if int(cfg.get("poll_timer") or 0) <= 0 else f"{cfg.get('poll_timer')}s"
    return (
        f"<b>{sc('KAI • Group Control Panel')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('Exam Mode')}:</b> <code>{mode_label}</code>\n"
        f"<b>{sc('Auto Quiz')}:</b> <code>{auto_state}</code> ({cfg.get('subject', 'ALL')} · {cfg.get('interval_minutes', 60)}m · {timer_lbl})\n"
        f"<b>{sc('Core Engine')}:</b> <code>Poll Reactions · Stickers/GIFs · GC Doubts</code> <i>(Always ON)</i>\n\n"
        f"<i>Admins can configure exam mode, auto-poll schedule &amp; timer below.</i>"
    )


def _gc_setup_keyboard(cfg: dict[str, Any]) -> InlineKeyboardMarkup:
    mode = cfg.get("stream", "BOTH")
    auto_on = bool(cfg.get("auto_enabled"))
    react_on = bool(cfg.get("reactions_enabled", 1))
    media_on = bool(cfg.get("media_reactions_enabled", 1))
    chat_on = bool(cfg.get("natural_chat_enabled", 1))
    interval = int(cfg.get("interval_minutes") or 15)
    subj = cfg.get("subject") or "ALL"

    return InlineKeyboardMarkup(
        [
            [
                styled_btn("🧬 NEET Only", callback_data="gcset:mode:NEET", style="success" if mode == "NEET" else None),
                styled_btn("⚙️ JEE Only", callback_data="gcset:mode:JEE", style="primary" if mode == "JEE" else None),
                styled_btn("🔥 Both", callback_data="gcset:mode:BOTH", style="primary" if mode == "BOTH" else None),
            ],
            [
                styled_btn(
                    sc(f"Auto Polls: {'ON' if auto_on else 'OFF'}"),
                    callback_data="gcset:toggle:auto",
                    style="success" if auto_on else "danger",
                ),
                styled_btn(sc(f"Interval: {interval}m"), callback_data="gcset:cycle:interval"),
            ],
            [
                styled_btn(sc(f"Subject: {subj}"), callback_data="gcset:cycle:subject"),
            ],
            [
                styled_btn(
                    sc(f"Timer: {'OFF (Open)' if int(cfg.get('poll_timer') or 0) <= 0 else str(cfg.get('poll_timer')) + 's'}"),
                    callback_data="gcset:cycle:timer",
                    style="danger" if int(cfg.get("poll_timer") or 0) <= 0 else "primary",
                ),
            ],
            [styled_btn(sc("Send Test Poll Now"), callback_data="gcset:testpoll", style="primary")],
        ]
    )


async def _is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return False
    if chat.type == ChatType.PRIVATE or db.is_sudo(user.id):
        return True
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except TelegramError:
        return False


async def bot_added_to_group_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Automatically post the Admin-Only Interactive Setup Card when KAI is added to any GC."""
    my_member = update.my_chat_member
    if not my_member or not my_member.chat:
        return
    chat = my_member.chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    old_status = my_member.old_chat_member.status
    new_status = my_member.new_chat_member.status
    if old_status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED) and new_status in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
    ):
        cfg = db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
        actor = my_member.from_user
        by_str = f"{esc(actor.full_name)} (<code>{actor.id}</code>)" if actor else "Unknown"
        asyncio.create_task(
            send_log(
                context.bot,
                "BOT ADDED TO GROUP",
                f"• <b>Group:</b> {esc(chat.title or str(chat.id))}\n"
                f"• <b>Chat ID:</b> <code>{chat.id}</code>\n"
                f"• <b>Added By:</b> {by_str}",
            )
        )
        declaration = await generate_group_entry_declaration(chat.title or "this group")
        combined = f"{esc(declaration)}\n\n{_gc_setup_text(cfg)}"
        welcome_media = db.get_welcome_media()
        try:
            if welcome_media:
                sent_msg = await context.bot.send_photo(
                    chat_id=chat.id,
                    photo=welcome_media,
                    caption=combined[:1020],
                    parse_mode=ParseMode.HTML,
                    reply_markup=_gc_setup_keyboard(cfg),
                )
            else:
                sent_msg = await context.bot.send_message(
                    chat_id=chat.id,
                    text=combined,
                    parse_mode=ParseMode.HTML,
                    reply_markup=_gc_setup_keyboard(cfg),
                )
            try:
                await context.bot.pin_chat_message(
                    chat_id=chat.id,
                    message_id=sent_msg.message_id,
                    disable_notification=True,
                )
            except TelegramError:
                pass  # Pin skipped gracefully if KAI isn't admin with pin rights yet
        except TelegramError:
            pass
    elif old_status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR) and new_status in (
        ChatMemberStatus.LEFT,
        ChatMemberStatus.BANNED,
    ):
        db.configure_auto_quiz(chat.id, enabled=False)
        actor = my_member.from_user
        by_str = f"{esc(actor.full_name)} (<code>{actor.id}</code>)" if actor else "Unknown"
        action_word = "KICKED / BANNED" if new_status == ChatMemberStatus.BANNED else "REMOVED / LEFT"
        asyncio.create_task(
            send_log(
                context.bot,
                f"BOT {action_word}",
                f"• <b>Group:</b> {esc(chat.title or str(chat.id))}\n"
                f"• <b>Chat ID:</b> <code>{chat.id}</code>\n"
                f"• <b>By:</b> {by_str}",
            )
        )


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or chat.type == ChatType.PRIVATE:
        await update.effective_message.reply_text("Use /settings inside a Group Chat to configure KAI.")
        return
    if not await _is_group_admin(update, context):
        await update.effective_message.reply_text("Admin privileges required to modify group configuration.")
        return
    cfg = db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
    await update.effective_message.reply_text(
        _gc_setup_text(cfg),
        parse_mode=ParseMode.HTML,
        reply_markup=_gc_setup_keyboard(cfg),
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return
    # Optional Owner-set Start Sticker intro animation (like DUKEY: plays ~1.8s then vanishes cleanly)
    start_st = db.get_setting("start_sticker", "")
    if start_st and update.effective_message:
        try:
            st_msg = await update.effective_message.reply_sticker(sticker=start_st)
            await asyncio.sleep(1.8)
            try:
                await st_msg.delete()
            except TelegramError:
                pass
        except TelegramError:
            pass
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    ref_welcome_note = ""
    if chat.type == ChatType.PRIVATE and context.args:
        arg0 = str(context.args[0]).strip()
        if arg0.startswith("ref_") and arg0[4:].isdigit():
            ref_uid = int(arg0[4:])
            res = db.record_referral(user.id, ref_uid)
            if res:
                user_row = db.get_user(user.id) or user_row
                ref_welcome_note = "\n\n<i>Welcome to KAI Arena — ab pehla poll solve karke apni rank khud kama!</i>"
                try:
                    m_line = (
                        f"\n<b>Squad Tier Unlocked:</b> <code>{res['milestone_title']}</code>"
                        if res.get("milestone_title")
                        else ""
                    )
                    await context.bot.send_message(
                        chat_id=ref_uid,
                        text=(
                            f"<b>{sc('KAI • New Squad Recruit')}</b>\n"
                            f"──────────────────────\n"
                            f'<a href="tg://user?id={user.id}">{esc(user.full_name)}</a> ne tumhare invite link se KAI join kiya!\n'
                            f"<b>Total Refers:</b> <code>{res['new_count']}</code>"
                            f"{m_line}"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except TelegramError:
                    pass
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
    else:
        uname = f"@{user.username}" if user.username else "No Username"
        asyncio.create_task(
            send_log(
                context.bot,
                "USER STARTED BOT",
                f"• <b>User:</b> {esc(user.full_name)} ({esc(uname)})\n"
                f"• <b>User ID:</b> <code>{user.id}</code>\n"
                f"• <b>Track:</b> {user_row.get('stream', 'NEET')}",
            )
        )

    text = _home_text(user_row) + ref_welcome_note
    kb = _home_keyboard(user_row.get("stream", "NEET"))
    start_media = db.get_start_media()
    sent_home = False
    if start_media:
        try:
            await update.effective_message.reply_photo(
                photo=start_media, caption=text, parse_mode=ParseMode.HTML, reply_markup=kb
            )
            sent_home = True
        except TelegramError:
            pass
    if not sent_home:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    # Fresh, unique every time Egoist KAI warning in DM (non-blocking)
    if chat.type == ChatType.PRIVATE:
        async def _send_ego_warning() -> None:
            try:
                warn_txt = await asyncio.wait_for(
                    generate_dm_start_warning(user.full_name or "Aspirant", user_row.get("stream", "NEET")),
                    timeout=8.0,
                )
                if warn_txt:
                    await update.effective_message.reply_text(md_to_tg_html(warn_txt[:900]), parse_mode=ParseMode.HTML)
            except Exception:
                pass
        asyncio.create_task(_send_ego_warning())


async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    t0 = time.perf_counter()
    msg = await update.effective_message.reply_text(f"<code>{sc('Checking latency...')}</code>", parse_mode=ParseMode.HTML)
    ms = round((time.perf_counter() - t0) * 1000)
    up_min = int((time.time() - BOT_START_TS) // 60)
    qc = engine.get_counts()
    text = (
        f"<b>{sc('KAI • System Status')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('Latency')}:</b> <code>{ms} ms</code>\n"
        f"<b>{sc('Uptime')}:</b> <code>{up_min} min</code>\n"
        f"<b>{sc('Question Bank')}:</b> <code>{qc['Total']} MCQs</code>\n"
        f"<b>{sc('Sticker Bank')}:</b> <code>{len(db.get_sticker_bank())} curated</code>"
    )
    ping_media = db.get_ping_media()
    if ping_media:
        try:
            await msg.delete()
            await update.effective_message.reply_photo(photo=ping_media, caption=text, parse_mode=ParseMode.HTML)
            return
        except TelegramError:
            pass
    await msg.edit_text(text, parse_mode=ParseMode.HTML)


def _help_panel(tab: str = "quiz") -> tuple[str, InlineKeyboardMarkup]:
    tabs = {
        "quiz": (
            f"<b>{sc('KAI • Command Center')}</b>  ·  <code>{sc('Quiz & Mocks')}</code>\n"
            f"──────────────────────\n"
            "• <code>/quiz [chapter]</code> — Instant smart poll\n"
            "• <code>/neet</code> · <code>/jee</code> — Track-specific polls\n"
            "• <code>/pyq</code> — Real NTA previous year MCQs\n"
            "• <code>/mock [subject] [count]</code> — Timed NTA (+4/-1)\n"
            "• <code>/chapter</code> — Subject &amp; chapter drills\n"
            "• <code>/genquiz &lt;subject&gt; &lt;topic&gt;</code> — Fresh AI polls\n"
            "• <code>/report</code> · <code>/bookmarks</code> — PDF report &amp; saved Qs"
        ),
        "ai": (
            f"<b>{sc('KAI • Command Center')}</b>  ·  <code>{sc('AI & Doubts')}</code>\n"
            f"──────────────────────\n"
            "• <code>/ask &lt;doubt&gt;</code> — Step-by-step + exam trick\n"
            "• <code>/yt &lt;url&gt;</code> — Lecture brief + 3-poll quiz\n"
            "• <b>Photo / Screenshot</b> — Instant question solver\n"
            "• <b>PDF / Notes (18 MB)</b> — Full chapter &amp; PYQ reader\n"
            "• <b>Voice / Video / TXT</b> — Direct multimodal doubts\n"
            "• <b>Reply to any Poll</b> — Ask <i>'samjha de'</i> in GC"
        ),
        "tools": (
            f"<b>{sc('KAI • Command Center')}</b>  ·  <code>{sc('Exam Tools')}</code>\n"
            f"──────────────────────\n"
            "• <code>/exams</code> — Live NEET &amp; JEE countdown radar\n"
            "• <code>/formula &lt;topic&gt;</code> — Formula &amp; NCERT trap sheet\n"
            "• <code>/revision [chapter]</code> — 5-min weak-topic sniper\n"
            "• <code>/timetable [hrs] [NEET|JEE]</code> — Daily study plan\n"
            "• <code>/ping</code> — Live latency &amp; bank status"
        ),
        "group": (
            f"<b>{sc('KAI • Command Center')}</b>  ·  <code>{sc('Group & Rank')}</code>\n"
            f"──────────────────────\n"
            "• <code>/settings</code> — Group exam mode, interval &amp; timer\n"
            "• <code>/autoquiz</code> · <code>/stopquiz</code> — Auto-poll controls\n"
            "• <code>/leaderboard</code> — Group NTA standings\n"
            "• <code>/dailytop</code> — Universal Daily Top 50\n"
            "• <code>/profile</code> — Live PFP card, accuracy &amp; rank\n"
            "• <code>/refer</code> — Invite friends &amp; unlock squad badges"
        ),
    }
    active = tab if tab in tabs else "quiz"
    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Quiz & Mocks"), callback_data="help:quiz", style="primary" if active == "quiz" else None),
                styled_btn(sc("AI & Doubts"), callback_data="help:ai", style="primary" if active == "ai" else None),
            ],
            [
                styled_btn(sc("Exam Tools"), callback_data="help:tools", style="primary" if active == "tools" else None),
                styled_btn(sc("Group & Rank"), callback_data="help:group", style="primary" if active == "group" else None),
            ],
            [
                styled_btn(sc("Invite Squad"), callback_data="act:refer", style="success"),
                styled_btn(sc("Back to Hub"), callback_data="menu:home"),
            ],
        ]
    )
    return tabs[active], kb


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = _help_panel("quiz")
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def exams_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show live NEET UG & JEE Main/Advanced countdowns + KAI's sharp Egoist strategy note."""
    if not await _check_access(update, context):
        return
    items = get_exam_countdowns()
    lines = [
        f"• <b>{esc(str(it['name']))}:</b> <code>{it['days_left']}d left</code> <i>(~{esc(str(it['date_str']))})</i>"
        for it in items
    ]
    out = (
        f"<b>{sc('KAI • Live Exam Radar')}</b>\n"
        f"──────────────────────\n"
        + "\n".join(lines)
        + "\n\n<i>Har din kam ho raha hai 💀 Excuse chhodo, weak chapter khatam karo.</i>"
    )
    await update.effective_message.reply_text(out, parse_mode=ParseMode.HTML)




async def formula_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Instant Formula & NCERT Trap Cheat Sheet for any NEET/JEE chapter."""
    if not await _check_access(update, context):
        return
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return
    topic = " ".join(context.args).strip() if context.args else ""
    if not topic:
        await msg.reply_text("Usage: <code>/formula Ray Optics</code> ya <code>/formula Thermodynamics</code>", parse_mode=ParseMode.HTML)
        return
    u = db.upsert_user(user.id, user.username or "", user.full_name)
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    sheet = await generate_formula_sheet(topic, stream=u.get("stream", "NEET/JEE"))
    out = (
        f"<b>{sc('Formula & Trap Sheet')}</b> · <code>{esc(topic[:40])}</code>\n"
        f"──────────────────────\n"
        f"{md_to_tg_html(sheet[:3400])}"
    )
    await msg.reply_text(out, parse_mode=ParseMode.HTML)


async def timetable_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Personalized NEET/JEE daily timetable anchored to the student's weak chapters."""
    if not await _check_access(update, context):
        return
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return
    u = db.upsert_user(user.id, user.username or "", user.full_name)
    hours = 8
    stream = u.get("stream", "NEET")
    for a in (context.args or []):
        if a.isdigit():
            hours = max(3, min(16, int(a)))
        elif a.upper() in ("NEET", "JEE"):
            stream = a.upper()
    mem = db.get_student_memory_context(user.id)
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    plan = await generate_study_timetable(hours, stream, mem.get("weak_chapters") or [])
    out = (
        f"<b>{sc('KAI • Battle Timetable')}</b> · <code>{hours}h {stream}</code>\n"
        f"──────────────────────\n"
        f"{md_to_tg_html(plan[:3400])}"
    )
    await msg.reply_text(out, parse_mode=ParseMode.HTML)


async def revision_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """5-Minute Rapid Revision Sniper targeting the student's #1 weak chapter."""
    if not await _check_access(update, context):
        return
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return
    u = db.upsert_user(user.id, user.username or "", user.full_name)
    mem = db.get_student_memory_context(user.id)
    custom = " ".join(context.args).strip() if context.args else ""
    weak = mem.get("weak_chapters") or []
    target_ch = custom or (weak[0] if weak else ("Cell Cycle and Cell Division" if u.get("stream") == "NEET" else "Kinematics"))
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    capsule = await generate_revision_capsule(target_ch, stream=u.get("stream", "NEET/JEE"))
    ckey = f"rev{abs(hash(target_ch)) % 10**7}"
    _YT_QUIZ_CACHE[ckey] = {"title": target_ch, "stream": u.get("stream", "NEET")}
    kb = InlineKeyboardMarkup(
        [[styled_btn(sc("Drill This Chapter (3 Polls)"), callback_data=f"ytquiz:{ckey}", style="success")]]
    )
    out = (
        f"<b>{sc('5-Min Revision Sniper')}</b>\n"
        f"<b>Target:</b> <code>{esc(target_ch[:60])}</code>\n"
        f"──────────────────────\n"
        f"{md_to_tg_html(capsule[:3300])}"
    )
    await msg.reply_text(out, parse_mode=ParseMode.HTML, reply_markup=kb)


async def _dispatch_track_poll(update: Update, context: ContextTypes.DEFAULT_TYPE, forced_track: str | None = None, pyq_only: bool = False) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
        db.wake_sleeping_chat(chat.id)

    raw_args = " ".join(context.args).strip() if context.args else ""
    if raw_args.lower() in ("help", "usage"):
        await update.effective_message.reply_text(
            "📚 <b>Usage:</b> <code>/quiz Chapter Name</code>\n<b>Example:</b> <code>/quiz Cell The Unit of Life</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    subj_try = normalize_subject(context.args[0], fallback="ALL") if context.args else "ALL"
    chapter_query = raw_args if (raw_args and subj_try == "ALL") else None
    subject = subj_try
    stream = forced_track or user_row.get("stream", "BOTH")
    series = ""
    chat_timer = 0
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        cfg = db.get_chat(chat.id) or {}
        series = f"{int(cfg.get('session_current') or 0) + 1}/{int(cfg.get('session_target') or 25)}"
        chat_timer = int(cfg.get("poll_timer") or 0)

    sent = await send_quiz_poll_to_chat(
        bot=context.bot,
        chat_id=chat.id,
        stream=stream,
        subject=subject,
        chapter=chapter_query,
        pyq_only=pyq_only,
        series_tag=series,
        poll_timer=chat_timer,
    )
    if not sent and chapter_query:
        ai_qs = await generate_ai_questions(stream=stream, subject=subject if subject != "ALL" else ("Physics" if str(stream).upper() == "JEE" else "Biology"), chapter=chapter_query, count=1)
        if ai_qs:
            q0 = ai_qs[0]
            engine.import_payload(__import__("json").dumps(ai_qs), filename=f"ai_{chapter_query[:12]}.json", added_by=user.id)
            sent = await send_quiz_poll_to_chat(
                bot=context.bot, chat_id=chat.id, stream=stream,
                subject=q0.get("subject", "Biology"), chapter=chapter_query,
                series_tag=series, poll_timer=chat_timer,
            )
    if sent and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        db.mark_chat_poll_sent(chat.id)
    elif not sent:
        await update.effective_message.reply_text("No matching questions found for this filter.")


async def quiz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _dispatch_track_poll(update, context)


async def neet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _dispatch_track_poll(update, context, forced_track="NEET")


async def jee_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _dispatch_track_poll(update, context, forced_track="JEE")


async def pyq_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _dispatch_track_poll(update, context, pyq_only=True)


# ---------- Interactive Timed Mock Test Engine (+4 / -1) ----------
async def _start_mock_session(target_msg, user_id: int, stream: str, subject: str = "ALL", chapter: str | None = None, count: int = 10) -> None:
    qs = engine.sample(count=count, stream=stream, subject=subject, chapter=chapter)
    if not qs:
        await target_msg.reply_text("No questions found for the selected filter.")
        return
    ACTIVE_MOCKS[user_id] = {
        "stream": stream,
        "subject": subject,
        "chapter": chapter or "Mixed NCERT",
        "questions": qs,
        "index": 0,
        "started_at": time.time(),
        "results": [],
    }
    await _render_mock_question(target_msg, user_id, edit=False)


async def _render_mock_question(target_msg, user_id: int, edit: bool = True) -> None:
    session = ACTIVE_MOCKS.get(user_id)
    if not session:
        return
    idx = session["index"]
    qs = session["questions"]
    if idx >= len(qs):
        await _finish_mock_session(target_msg, user_id)
        return

    q = qs[idx]
    total = len(qs)
    year_tag = f" · {esc(q['year'])}" if q.get("year") else ""
    bar = progress_bar(idx + 1, total)
    opts_text = "\n".join(f"<b>{chr(65 + i)})</b> {esc(opt)}" for i, opt in enumerate(q["options"][:4]))
    text = (
        f"<b>{sc('NTA MOCK TEST')} ({session['stream']})</b>  <code>{idx + 1}/{total}</code>\n"
        f"{bar}\n"
        f"<b>{esc(q['subject'])}</b> — {esc(q['chapter'])}{year_tag}\n"
        f"──────────────────────\n"
        f"<b>Q{idx + 1}.</b> {esc(q['question'])}\n\n"
        f"{opts_text}\n"
        f"──────────────────────\n"
        f"<i>Scoring: +4 Correct · -1 Wrong · 0 Skip</i>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn("A", callback_data="mock:ans:0", style="primary"),
                styled_btn("B", callback_data="mock:ans:1", style="primary"),
                styled_btn("C", callback_data="mock:ans:2", style="primary"),
                styled_btn("D", callback_data="mock:ans:3", style="primary"),
            ],
            [
                styled_btn(sc("Skip (0)"), callback_data="mock:skip"),
                styled_btn(sc("Bookmark"), callback_data=f"bm:{q['id']}"),
                styled_btn(sc("Submit"), callback_data="mock:finish", style="danger"),
            ],
        ]
    )
    if edit:
        await target_msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await target_msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def _finish_mock_session(target_msg, user_id: int) -> None:
    session = ACTIVE_MOCKS.pop(user_id, None)
    if not session:
        return
    results = session["results"]
    total_q = len(session["questions"])
    correct = sum(1 for r in results if r["status"] == "correct")
    wrong = sum(1 for r in results if r["status"] == "wrong")
    skipped = total_q - correct - wrong
    nta_score = correct * config.MARKS_CORRECT + wrong * config.MARKS_WRONG
    max_score = total_q * config.MARKS_CORRECT
    elapsed = int(time.time() - session["started_at"])
    mins, secs = divmod(elapsed, 60)
    acc = accuracy_pct(correct, correct + wrong)

    missed = [r for r in results if r["status"] != "correct"]
    await target_msg.edit_text(f"<code>{sc('Evaluating NTA Score & KAI Diagnosis...')}</code>", parse_mode=ParseMode.HTML)

    try:
        ai_diag = await asyncio.wait_for(
            diagnose_performance(
                stream=session["stream"], subject=session["subject"],
                correct=correct, wrong=wrong, skipped=skipped, missed_items=missed,
            ),
            timeout=12.0,
        )
    except Exception:
        ai_diag = (
            f"Score {nta_score}/{max_score} ({acc}% accuracy). "
            + ("Solid run — speed aur badhao!" if acc >= 70 else "Galat questions ke NCERT concepts ek baar revise kar le, agle mock me +20 confirm.")
        )
    db.save_mock_test(
        user_id=user_id, stream=session["stream"], subject=session["subject"], chapter=session["chapter"],
        total_questions=total_q, correct=correct, wrong=wrong, skipped=skipped,
        time_taken_sec=elapsed, details=results, ai_diagnosis=ai_diag,
    )
    summary = (
        f"<b>{sc('NTA MOCK TEST SUMMARY')}</b>\n"
        f"──────────────────────\n"
        f"<b>Score:</b> <code>{nta_score} / {max_score}</code>  |  <b>Accuracy:</b> {acc}%\n"
        f"<b>Correct:</b> {correct} (+{correct * 4})  |  <b>Wrong:</b> {wrong} (-{wrong})  |  <b>Skipped:</b> {skipped}\n"
        f"<b>Duration:</b> {mins}m {secs}s\n"
        f"──────────────────────\n"
        f"<b>{sc('KAI DIAGNOSTIC')}</b>\n{md_to_tg_html(ai_diag[:1200])}"
    )
    kb = InlineKeyboardMarkup(
        [
            [styled_btn(sc("Download PDF Report Card"), callback_data="act:pdf_report", style="success")],
            [styled_btn(sc("New Mock Test"), callback_data="act:mock_menu", style="primary"), styled_btn(sc("Home"), callback_data="menu:home")],
        ]
    )
    try:
        await target_msg.edit_text(summary, parse_mode=ParseMode.HTML, reply_markup=kb)
    except TelegramError:
        await target_msg.reply_text(summary, parse_mode=ParseMode.HTML, reply_markup=kb)
    try:
        await send_log(
            target_msg.get_bot(),
            "MOCK COMPLETED",
            f"• <b>User:</b> <code>{user_id}</code>\n• <b>Track:</b> {session['stream']} ({session['subject']})\n• <b>Score:</b> {nta_score}/{max_score} ({acc}%)",
        )
    except Exception:
        pass


async def mock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    if not user:
        return
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    subject = "ALL"
    count = 10
    for arg in context.args:
        if arg.isdigit():
            count = max(3, min(30, int(arg)))
        else:
            subject = normalize_subject(arg, fallback="ALL")
    await _start_mock_session(update.effective_message, user.id, user_row.get("stream", "NEET"), subject=subject, count=count)


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    if not user:
        return
    latest = db.get_latest_mock_test(user.id)
    if not latest:
        await update.effective_message.reply_text("No completed mock tests found. Start one with /mock.")
        return
    await _send_action(context.bot, update.effective_chat.id, ChatAction.UPLOAD_DOCUMENT)
    pdf_path = generate_pdf_report(user.full_name, latest)
    await update.effective_message.reply_document(
        document=pdf_path.open("rb"),
        filename=pdf_path.name,
        caption=f"NTA Score Report — {latest['nta_score']}/{latest['max_score']} ({latest['subject']})",
    )


def _stream_subject_keyboard(
    stream: str,
    cb_prefix: str,
    back_cb: str,
    label_suffix: str = "",
    cb_suffix: str = "",
    extra_rows: list[list] | None = None,
) -> InlineKeyboardMarkup:
    """Build strict exam-track subject buttons (NEET: Bio/Chem/Phy, JEE: Phy/Chem/Maths, BOTH: all 4)."""
    st = (stream or "NEET").upper()
    subjects = config.EXAM_STREAMS.get(st, config.EXAM_STREAMS["NEET"])
    style_map = {
        "Biology": "success",
        "Chemistry": "primary",
        "Physics": "primary",
        "Mathematics": "success",
    }
    rows: list[list] = []
    for i in range(0, len(subjects), 2):
        chunk = subjects[i : i + 2]
        rows.append([
            styled_btn(
                sc(f"{subj}{label_suffix}"),
                callback_data=f"{cb_prefix}:{subj}{cb_suffix}",
                style=style_map.get(subj, "primary"),
            )
            for subj in chunk
        ])
    if extra_rows:
        rows.extend(extra_rows)
    rows.append([styled_btn(sc("Back" if back_cb == "menu:home" else "Home"), callback_data=back_cb)])
    return InlineKeyboardMarkup(rows)


async def chapter_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    user_row = db.upsert_user(user.id, user.username or "", user.full_name) if user else {"stream": "NEET"}
    stream = (user_row.get("stream") or "NEET").upper()
    kb = _stream_subject_keyboard(stream, cb_prefix="chap_subj", back_cb="menu:home")
    await update.effective_message.reply_text(
        f"<b>{sc('CHAPTER PRACTICE')} • {sc(stream)}</b>\nSelect a subject:",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def autoquiz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    chat = update.effective_chat
    if not chat or not await _is_group_admin(update, context):
        await update.effective_message.reply_text("Group Admin privileges required.")
        return

    db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
    interval = config.DEFAULT_AUTO_INTERVAL
    stream = "BOTH"
    subject = "ALL"
    for arg in context.args:
        up = arg.upper()
        if arg.isdigit():
            interval = max(1, min(1440, int(arg)))
        elif up in ("NEET", "JEE", "BOTH"):
            stream = up
        else:
            subject = normalize_subject(arg, fallback="ALL")

    cfg = db.configure_auto_quiz(chat.id, enabled=True, stream=stream, subject=subject, interval_minutes=interval)
    await update.effective_message.reply_text(
        _gc_setup_text(cfg), parse_mode=ParseMode.HTML, reply_markup=_gc_setup_keyboard(cfg)
    )
    sent = await send_quiz_poll_to_chat(context.bot, chat.id, stream=cfg["stream"], subject=cfg["subject"], series_tag=f"1/{cfg['session_target']}", poll_timer=int(cfg.get("poll_timer") or 0))
    if sent:
        db.mark_chat_poll_sent(chat.id)


async def stopquiz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or not await _is_group_admin(update, context):
        await update.effective_message.reply_text("Group Admin privileges required.")
        return
    db.configure_auto_quiz(chat.id, enabled=False)
    await update.effective_message.reply_text("Auto-Quiz has been disabled for this group.")


async def roast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or not await _is_group_admin(update, context):
        await update.effective_message.reply_text("Group Admin privileges required.")
        return
    arg = (context.args[0].lower() if context.args else "").strip()
    if arg in ("on", "savage"):
        db.configure_auto_quiz(chat.id, reactions_enabled=True, roast_mode="savage")
        await update.effective_message.reply_text("Live Poll Reactions: ON.")
    elif arg == "off":
        db.configure_auto_quiz(chat.id, reactions_enabled=False, roast_mode="off")
        await update.effective_message.reply_text("Live Poll Reactions: OFF.")
    else:
        await update.effective_message.reply_text("Usage: <code>/roast on</code> or <code>/roast off</code>", parse_mode=ParseMode.HTML)


async def autodelete_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or not await _is_group_admin(update, context):
        await update.effective_message.reply_text("Group Admin privileges required.")
        return
    arg = (context.args[0].lower() if context.args else "").strip()
    if arg in ("off", "0"):
        db.update_chat_autodelete(chat.id, 0)
        await update.effective_message.reply_text("Reaction Auto-Clean: OFF.")
    elif arg.isdigit():
        sec = max(15, min(600, int(arg)))
        db.update_chat_autodelete(chat.id, sec)
        await update.effective_message.reply_text(f"Reaction Auto-Clean set to {sec}s.")
    else:
        await update.effective_message.reply_text("Usage: <code>/autodelete 90</code> or <code>/autodelete off</code>", parse_mode=ParseMode.HTML)


# ---------- AI Doubt Solver, Photo Doubt Solver & Voice Note Support ----------
async def ask_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    doubt = " ".join(context.args).strip()
    if not doubt:
        await update.effective_message.reply_text("Usage: <code>/ask Difference between SN1 and SN2</code>", parse_mode=ParseMode.HTML)
        return
    user = update.effective_user
    mem = db.get_student_memory_context(user.id) if user else None
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    ans = await solve_doubt(doubt, mem)
    if user:
        db.append_student_chat(user.id, "user", doubt)
        db.append_student_chat(user.id, "kai", ans)
    await update.effective_message.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)


def _is_group_media_addressed(msg, bot_id: int, bot_username: str, caption: str, keywords: tuple[str, ...]) -> bool:
    """Return True only if a group media message actually addresses KAI (never match 'kai' inside 'kaisa'/'kaise' or channel forwards)."""
    is_reply_to_bot = bool(
        msg.reply_to_message
        and msg.reply_to_message.from_user
        and msg.reply_to_message.from_user.id == bot_id
    )
    if is_reply_to_bot:
        return True
    # Ignore forwarded channel/group posts unless explicitly tagging @bot_username
    cap = (caption or "").strip()
    bot_uname = (bot_username or "").lower()
    if bot_uname and f"@{bot_uname}" in cap.lower():
        return True
    if getattr(msg, "is_automatic_forward", False) or getattr(msg, "forward_origin", None) or getattr(msg, "sender_chat", None):
        return False
    if not cap:
        return False
    pattern = r"\b(" + "|".join(re.escape(k) for k in keywords) + r")\b"
    return bool(re.search(pattern, cap, flags=re.IGNORECASE))


async def photo_doubt_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Solve uploaded NEET/JEE question photos in DM or in GCs where GC Doubts are ON."""
    if await handle_owner_input(update, context):
        return
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not msg.photo or not user or not chat:
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not _is_group_media_addressed(
            msg,
            context.bot.id,
            getattr(context.bot, "username", "") or "",
            msg.caption or "",
            ("kai", "solve", "samjha", "doubt", "ans", "explain"),
        ):
            return

    if not await _check_access(update, context):
        return
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    await _send_action(context.bot, chat.id, ChatAction.TYPING)
    tg_file = await msg.photo[-1].get_file()
    img_bytes = bytes(await tg_file.download_as_bytearray())
    ans = await solve_photo_doubt(img_bytes, caption=msg.caption or "", stream=user_row.get("stream", "NEET/JEE"))
    await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)


async def voice_doubt_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Understand spoken Hinglish/English voice notes in DM or when replying to KAI in GC."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not msg.voice or not user or not chat:
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        is_reply_to_bot = bool(msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.id == context.bot.id)
        if not is_reply_to_bot:
            return

    if not await _check_access(update, context):
        return
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    await _send_action(context.bot, chat.id, ChatAction.TYPING)
    tg_file = await msg.voice.get_file()
    audio_bytes = bytes(await tg_file.download_as_bytearray())
    ans = await solve_voice_doubt(audio_bytes, stream=user_row.get("stream", "NEET/JEE"))
    await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)


async def video_doubt_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Watch short NEET/JEE lecture or doubt videos (<=18 MB) via Gemini multimodal video."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not msg.video or not user or not chat:
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not _is_group_media_addressed(
            msg,
            context.bot.id,
            getattr(context.bot, "username", "") or "",
            msg.caption or "",
            ("kai", "solve", "samjha", "explain", "doubt"),
        ):
            return

    if not await _check_access(update, context):
        return
    if msg.video.file_size and msg.video.file_size > config.MAX_VIDEO_BYTES:
        await msg.reply_text(
            "Telegram Bot API max 20 MB tak video download allow karta hai. "
            "20 MB se chhota clip bhej de ya YouTube link paste kar de — turant analyze kar dunga."
        )
        return

    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    await _send_action(context.bot, chat.id, ChatAction.TYPING)
    try:
        tg_file = await msg.video.get_file()
        vid_bytes = bytes(await tg_file.download_as_bytearray())
    except TelegramError:
        await msg.reply_text(
            "Telegram Bot API is video ko download nahi karne de raha (20 MB limit). "
            "Thoda chhota/compressed clip ya YouTube link bhej de."
        )
        return
    ans = await solve_video_doubt(vid_bytes, caption=msg.caption or "", stream=user_row.get("stream", "NEET/JEE"))
    await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)


async def _run_youtube_analysis(msg, user, url_text: str) -> None:
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    await _send_action(msg.get_bot(), msg.chat_id, ChatAction.TYPING)
    yt_info = await fetch_youtube_context(url_text)
    if not yt_info:
        await msg.reply_text("Invalid YouTube link. Send a valid youtube.com or youtu.be URL.")
        return
    is_study, summary = await analyze_youtube_lecture(yt_info, stream=user_row.get("stream", "NEET/JEE"))
    if not is_study:
        await msg.reply_text(md_to_tg_html(summary[:1200]), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return
    vid = yt_info["video_id"]
    _YT_QUIZ_CACHE[vid] = {"title": yt_info["title"], "stream": user_row.get("stream", "NEET")}
    kb = InlineKeyboardMarkup(
        [[styled_btn(sc("Quiz Me On This Lecture (3 Polls)"), callback_data=f"ytquiz:{vid}", style="success")]]
    )
    vault_note = ""
    if db.is_sudo(user.id):
        db.add_vault_entry(yt_info["title"], "youtube", url_text, summary, added_by=user.id)
        vault_note = f"\n\n<i>Saved to KAI Study Vault · Total: {db.get_vault_count()}</i>"
    out = (
        f"<b>{sc('YouTube Lecture Brief')}</b>\n"
        f"<b>{esc(yt_info['title'])}</b> · <i>{esc(yt_info['author'])}</i>\n"
        f"──────────────────────\n"
        f"{md_to_tg_html(summary[:3300])}{vault_note}"
    )
    await msg.reply_text(out, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)


async def _run_web_link_analysis(msg, user, url: str, user_note: str = "", is_group: bool = False) -> None:
    """Handle ANY direct link (webpage/question URL, direct image URL, or direct PDF URL) smartly."""
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    stream = user_row.get("stream", "NEET/JEE")
    await _send_action(msg.get_bot(), msg.chat_id, ChatAction.TYPING)
    info = await fetch_url_context(url)
    if not info:
        await msg.reply_text("Link open nahi ho paya (timeout ya site block). Question ka screenshot ya text bhej de — turant solve kar dunga.")
        return

    kind = info.get("kind")
    if kind == "error":
        await msg.reply_text(
            f"Site ne direct access block kiya (<code>{esc(str(info.get('status')))}</code>). "
            "Screenshot ya question text paste kar de — seedha solve kar dunga.",
            parse_mode=ParseMode.HTML,
        )
        return

    if kind == "image":
        ans = await solve_photo_doubt(info["bytes"], caption=user_note, stream=stream)
        await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)
        return

    if kind == "pdf":
        ans = await solve_pdf_doubt(info["bytes"], caption=user_note, stream=stream)
        out = (
            f"<b>{sc('PDF Analysis')}</b> · <i>{esc(info.get('title', 'document.pdf'))}</i>\n"
            f"──────────────────────\n"
            f"{md_to_tg_html(ans[:3400])}"
        )
        await msg.reply_text(out, parse_mode=ParseMode.HTML)
        return

    # Webpage / Q&A link (Toppr, Doubtnut, Vedantu, Sarthaks, PW, NCERT, Wikipedia, etc.)
    if not (info.get("text") or "").strip():
        await msg.reply_text("Is page pe readable text nahi mila (JavaScript-only page). Question ka screenshot bhej de.")
        return

    is_study, ans = await analyze_web_link(info, user_note=user_note, stream=stream, user_id=user.id, is_group=is_group)
    if not is_study:
        await msg.reply_text(md_to_tg_html(ans[:1200]), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return
    cache_key = f"w{abs(hash(info['url'])) % 10**8}"
    _YT_QUIZ_CACHE[cache_key] = {"title": info.get("title") or info.get("domain", "Topic"), "stream": stream}
    kb = InlineKeyboardMarkup(
        [[styled_btn(sc("Quiz Me On This Link (3 Polls)"), callback_data=f"ytquiz:{cache_key}", style="success")]]
    )
    vault_note = ""
    if db.is_sudo(user.id):
        db.add_vault_entry(info.get("title") or info.get("domain", "Study Link"), "web", url, ans, added_by=user.id)
        vault_note = f"\n\n<i>Saved to KAI Study Vault · Total: {db.get_vault_count()}</i>"
    out = (
        f"<b>{sc('Link Analysis')}</b> · <i>{esc(info.get('domain', 'Web'))}</i>\n"
        f"<b>{esc((info.get('title') or '')[:120])}</b>\n"
        f"──────────────────────\n"
        f"{md_to_tg_html(ans[:3300])}{vault_note}"
    )
    await msg.reply_text(out, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)


async def pdf_doubt_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Universal Smart Document Handler: reads PDFs, text/code files (.txt/.md/.csv/.json/.py), and uncompressed video/image docs."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not msg.document or not user or not chat:
        return
    doc = msg.document
    raw_fname = doc.file_name or "file"
    fname = raw_fname.lower()
    mime_t = (doc.mime_type or "").lower()
    caption = (msg.caption or "").strip()
    if caption.lower().startswith("/import"):
        return

    is_pdf = fname.endswith(".pdf") or mime_t == "application/pdf"
    is_text = (
        mime_t.startswith("text/")
        or fname.endswith((".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".html", ".xml", ".yaml", ".yml"))
    )
    is_video = mime_t.startswith("video/") or fname.endswith((".mp4", ".mov", ".mkv", ".webm"))
    is_image = mime_t.startswith("image/") or fname.endswith((".jpg", ".jpeg", ".png", ".webp"))

    if not (is_pdf or is_text or is_video or is_image):
        return

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not _is_group_media_addressed(
            msg,
            context.bot.id,
            getattr(context.bot, "username", "") or "",
            caption,
            ("kai", "solve", "read", "explain", "notes", "summary", "samjha", "pdf", "doubt", "check"),
        ):
            return

    if not await _check_access(update, context):
        return

    fsize = doc.file_size or 0
    if is_text and fsize > 2 * 1024 * 1024:
        await msg.reply_text("Text file 2 MB se badi hai — relevant part paste kar de.")
        return
    if (is_pdf or is_video) and fsize > 20 * 1024 * 1024:
        await msg.reply_text("Telegram Bot API max 20 MB tak file allow karta hai — chhota clip ya split pages bhej de, turant solve kar dunga.")
        return
    if is_image and fsize > 10 * 1024 * 1024:
        await msg.reply_text("Image 10 MB se badi hai — normal photo bhej de.")
        return

    user_row = db.upsert_user(user.id, user.username or "", user.full_name)
    stream = user_row.get("stream", "NEET/JEE")
    await _send_action(context.bot, chat.id, ChatAction.TYPING)
    tg_file = await doc.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())

    vault_note = ""
    if is_pdf:
        ans = await solve_pdf_doubt(raw_bytes, caption=caption, stream=stream)
        if db.is_sudo(user.id) and ans and not ans.startswith("Ye PDF abhi read nahi"):
            db.add_vault_entry(raw_fname, "pdf", raw_fname, ans, added_by=user.id)
            vault_note = f"\n\n<i>Saved to KAI Study Vault · Total: {db.get_vault_count()}</i>"
    elif is_text:
        decoded = raw_bytes.decode("utf-8", errors="replace")
        ans = await solve_text_file_doubt(decoded, filename=raw_fname, caption=caption, stream=stream)
    elif is_video:
        ans = await solve_video_doubt(raw_bytes, caption=caption, stream=stream)
    else:
        ans = await solve_photo_doubt(raw_bytes, caption=caption, stream=stream)

    await msg.reply_text(md_to_tg_html(ans[:3650]) + vault_note, parse_mode=ParseMode.HTML)


async def yt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    if not user:
        return
    url_text = " ".join(context.args).strip()
    if not url_text and update.effective_message.reply_to_message:
        url_text = update.effective_message.reply_to_message.text or ""
    if not extract_youtube_id(url_text):
        await update.effective_message.reply_text("Usage: <code>/yt https://youtu.be/VIDEO_ID</code>", parse_mode=ParseMode.HTML)
        return
    await _run_youtube_analysis(update.effective_message, user, url_text)


async def genquiz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Usage: <code>/genquiz Physics Rotational Motion</code>", parse_mode=ParseMode.HTML)
        return
    subject = normalize_subject(context.args[0], fallback="Physics")
    topic = " ".join(context.args[1:]).strip()
    exam = "NEET" if subject == "Biology" else ("JEE" if subject == "Mathematics" else "NEET/JEE")
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    qs = await generate_ai_questions(topic=topic, subject=subject, exam=exam, count=3)
    if not qs:
        await update.effective_message.reply_text("Fresh question engine abhi busy hai — 10 second baad dubara try kar, ya /quiz se instant poll laga!")
        return
    db.add_custom_questions(qs, added_by=update.effective_user.id if update.effective_user else 0)
    engine.reload()
    track = "JEE" if subject == "Mathematics" else "NEET"
    chat_cfg = db.get_chat(update.effective_chat.id) or {}
    timer_sec = int(chat_cfg.get("poll_timer") or 0) if update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) else 0
    for i, q in enumerate(qs, 1):
        poll_kwargs = dict(
            chat_id=update.effective_chat.id,
            question=truncate_poll_text(f"[{i}/{len(qs)}] {track} | {q['subject']} — {q['chapter']}\n{q['question']}", 295),
            options=[truncate_poll_text(o, 95) for o in q["options"][:4]],
            type=Poll.QUIZ,
            correct_option_id=int(q["correct_index"]),
            explanation=truncate_poll_text(q["explanation"], 195),
            is_anonymous=False,
        )
        if timer_sec > 0:
            poll_kwargs["open_period"] = max(5, min(600, timer_sec))
        msg = await context.bot.send_poll(**poll_kwargs)
        if msg and msg.poll:
            db.save_active_poll(msg.poll.id, update.effective_chat.id, q["id"], q["subject"], q["chapter"], q["correct_index"], exam_track=track, message_id=msg.message_id)


# ---------- Separate NEET & JEE Leaderboards + Daily Universal Top 50 ----------
def _format_daily_universal_text(track: str = "ALL") -> str:
    rows = db.get_daily_universal_leaderboard(limit=50, track=track)
    today_str = datetime.now().strftime("%Y-%m-%d")
    label = f"DAILY UNIVERSAL TOP 50 ({track})" if track != "ALL" else "DAILY UNIVERSAL TOP 50"
    lines = [
        f"<b>#{i}</b> {esc(r['full_name'][:24])} — <code>{r['nta_score']} pts</code> (+{r['correct_ans']}/-{r['wrong_ans']})"
        for i, r in enumerate(rows, 1)
    ]
    return (
        f"<b>{sc(label)}</b>\n"
        f"<i>Window: Last 24 Hours · {today_str}</i>\n"
        f"──────────────────────\n"
        + ("\n".join(lines) if lines else "<i>No responses logged in the last 24 hours.</i>")
    )


def _format_group_leaderboard_text(chat_id: int, track: str = "ALL") -> str:
    rows = db.get_chat_leaderboard(chat_id, limit=10, track=track)
    title = f"Group Standings • {track}" if track != "ALL" else "Group Standings • All"
    lines = []
    for i, r in enumerate(rows, 1):
        uid = int(r["user_id"])
        g_rank, d_rank = db.get_user_ranks(uid)
        cname = " ".join((r.get("full_name") or "Aspirant").split()).strip() or "Aspirant"
        mention = f'<a href="tg://user?id={uid}">{esc(cname)}</a>'
        lines.append(
            f"<b>#{i}</b> {mention} — <code>{r['nta_score']} pts</code>\n"
            f"   ✓ {r['correct_ans']} · ✗ {r['wrong_ans']} · Global #{g_rank or '-'} · Daily #{d_rank or '-'}"
        )
    body = "\n".join(lines) if lines else "<i>No scores recorded on this track yet.</i>"
    return (
        f"<b>{sc(title)}</b>\n"
        f"──────────────────────\n"
        f"{body}"
    )


def _lb_keyboard(is_group: bool) -> InlineKeyboardMarkup:
    prefix = "gclb" if is_group else "glblb"
    return InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("All"), callback_data=f"{prefix}:ALL", style="primary"),
                styled_btn(sc("NEET"), callback_data=f"{prefix}:NEET", style="success"),
                styled_btn(sc("JEE"), callback_data=f"{prefix}:JEE", style="primary"),
            ],
            [styled_btn(sc("Daily Universal Top 50"), callback_data="act:dailytop")],
        ]
    )


async def dailytop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context, enforce_gc=True):
        return
    track = context.args[0].upper() if context.args and context.args[0].upper() in ("NEET", "JEE") else "ALL"
    await update.effective_message.reply_text(_format_daily_universal_text(track), parse_mode=ParseMode.HTML)


async def leaderboard_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context, enforce_gc=True):
        return
    chat = update.effective_chat
    if chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        await update.effective_message.reply_text(
            _format_group_leaderboard_text(chat.id, "ALL"),
            parse_mode=ParseMode.HTML,
            reply_markup=_lb_keyboard(is_group=True),
        )
        return
    rows = db.get_global_leaderboard(limit=10, track="ALL")
    lines = [
        f"<b>#{i}</b> {esc(r['full_name'])} [{r['stream']}] — <code>{r['xp']} XP</code> ({r['streak_days']}d)"
        for i, r in enumerate(rows, 1)
    ]
    await update.effective_message.reply_text(
        f"<b>{sc('GLOBAL STANDINGS')}</b>\n──────────────────────\n"
        + ("\n".join(lines) if lines else "<i>No scores recorded yet.</i>"),
        parse_mode=ParseMode.HTML,
        reply_markup=_lb_keyboard(is_group=False),
    )


def _accuracy_bar(pct: float) -> str:
    filled = max(0, min(10, int(round(pct / 10.0))))
    return "█" * filled + "░" * (10 - filled)


async def profile_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    msg = update.effective_message
    caller = update.effective_user
    if not caller or not msg:
        return
    # Support checking another member's profile by replying to their message in a group
    target_user = caller
    if msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot:
        target_user = msg.reply_to_message.from_user

    mem = db.get_student_memory_context(target_user.id)
    u = db.upsert_user(target_user.id, target_user.username or "", target_user.full_name)
    g_rank, d_rank = db.get_user_ranks(target_user.id)

    clean_name = " ".join((u.get("full_name") or "Aspirant").split()).strip() or "Aspirant"
    mention = f'<a href="tg://user?id={target_user.id}">{esc(clean_name)}</a>'
    uname = (target_user.username or u.get("username") or "").strip().lstrip("@")
    user_line = f"{mention}  (<code>@{esc(uname)}</code>)" if uname else mention

    acc = float(mem.get("accuracy") or 0.0)
    bar = _accuracy_bar(acc)
    weak_list = (mem.get("weak_chapters") or [])[:3]
    weak_str = "\n".join(f"  • {esc(w)}" for w in weak_list) if weak_list else "  • None logged yet"

    text = (
        f"<b>{sc('Aspirant Profile')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('User')}:</b> {user_line}\n"
        f"<b>{sc('Track')}:</b> <code>{u['stream']}</code>  |  <b>{sc('Streak')}:</b> <code>{u['streak_days']}d</code>\n"
        f"<b>{sc('Tier')}:</b> {esc(config.get_rank(u['xp']))} (<code>{u['xp']} XP</code>)\n"
        f"<b>{sc('Ranks')}:</b> Global <code>#{g_rank or '—'}</code> · Daily <code>#{d_rank or '—'}</code>\n"
        f"<b>{sc('Accuracy')}:</b> <code>{acc}%</code> (+{u['correct_count']} / -{u['wrong_count']})\n"
        f"<code>{bar}</code>\n"
        f"<b>{sc('Weak Focus')}:</b>\n{weak_str}"
    )

    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Instant Poll"), callback_data="act:quick_poll", style="primary"),
                styled_btn(sc("Leaderboards"), callback_data="act:leaderboard", style="success"),
            ]
        ]
    )

    # Fetch user's live Telegram PFP (OLIVIA-style); fallback cleanly to text if hidden/absent
    pfp_file_id: str | None = None
    try:
        photos = await context.bot.get_user_profile_photos(target_user.id, limit=1)
        if photos and photos.photos and photos.photos[0]:
            pfp_file_id = photos.photos[0][-1].file_id
    except TelegramError:
        pass

    if pfp_file_id:
        try:
            await msg.reply_photo(
                photo=pfp_file_id,
                caption=text[:1020],
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return
        except TelegramError:
            pass
    await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def bookmarks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    if not user:
        return
    qids = db.get_bookmarks(user.id, limit=10)
    if not qids:
        await update.effective_message.reply_text("No bookmarked questions saved yet.")
        return
    lines = []
    for i, qid in enumerate(qids, 1):
        q = engine.get_by_id(qid)
        if q:
            lines.append(f"<b>{i}. [{q['subject']}]</b> {esc(q['question'][:110])}\n   <i>Ans: {esc(q['options'][q['correct_index']])}</i>")
    await update.effective_message.reply_text(
        f"<b>{sc('SAVED BOOKMARKS')}</b>\n──────────────────────\n" + "\n\n".join(lines),
        parse_mode=ParseMode.HTML,
    )


# ---------- Live Poll Answer Tracker + Dynamic KAI Hinglish Reactions ----------
async def poll_answer_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    answer = update.poll_answer
    if not answer or not answer.user:
        return
    u = answer.user
    db.upsert_user(u.id, u.username or "", u.full_name)
    recorded, is_correct, poll = db.record_poll_answer(answer.poll_id, u.id, list(answer.option_ids))
    if not recorded or not poll:
        return

    chat_id = int(poll["chat_id"])
    if chat_id < 0:
        key = (chat_id, u.id)
        if is_correct:
            combo = USER_COMBOS.get(key, 0) + 1
            USER_COMBOS[key] = combo
            USER_WRONG_STREAK[key] = 0
            if combo in (3, 5, 10):
                db.add_user_score(u.id, True, xp_gain=combo * 5)
            wrong_streak = 0
        else:
            combo = 0
            USER_COMBOS[key] = 0
            wrong_streak = USER_WRONG_STREAK.get(key, 0) + 1
            USER_WRONG_STREAK[key] = wrong_streak

        cfg = db.get_chat(chat_id) or {}
        await send_gc_reaction(
            bot=context.bot,
            chat_id=chat_id,
            user_id=u.id,
            full_name=u.full_name,
            is_correct=is_correct,
            subject=poll["subject"],
            chapter=poll["chapter"],
            combo=combo,
            wrong_streak=wrong_streak,
            media_enabled=True,
            auto_delete_sec=int(cfg.get("auto_delete_sec") or 0),
        )


# ---------- Unified Callback Router ----------
async def main_callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    data = query.data or ""
    user_row = db.upsert_user(user.id, user.username or "", user.full_name)

    # Admin-Only Interactive GC Setup Panel Callbacks
    if data.startswith("gcset:"):
        chat = query.message.chat
        if not await _is_group_admin(update, context):
            await query.answer("Admin access required.", show_alert=True)
            return
        cfg = db.upsert_chat(chat.id, chat.title or str(chat.id), chat.type)
        parts = data.split(":")
        if parts[1] == "mode":
            new_stream = parts[2].upper()
            allowed = config.EXAM_STREAMS.get(new_stream, config.EXAM_STREAMS["BOTH"])
            cur_subj = cfg.get("subject") or "ALL"
            fixed_subj = cur_subj if (cur_subj == "ALL" or cur_subj in allowed) else "ALL"
            cfg = db.configure_auto_quiz(chat.id, stream=new_stream, subject=fixed_subj)
        elif parts[1] == "toggle":
            target = parts[2]
            if target == "auto":
                cfg = db.configure_auto_quiz(chat.id, enabled=not bool(cfg.get("auto_enabled")))
            elif target == "reactions":
                cfg = db.configure_auto_quiz(chat.id, reactions_enabled=not bool(cfg.get("reactions_enabled", 1)))
            elif target == "media":
                cfg = db.configure_auto_quiz(chat.id, media_reactions_enabled=not bool(cfg.get("media_reactions_enabled", 1)))
            elif target == "chat":
                cfg = db.configure_auto_quiz(chat.id, natural_chat_enabled=not bool(cfg.get("natural_chat_enabled", 1)))
        elif parts[1] == "cycle":
            if parts[2] == "interval":
                order = [5, 10, 15, 30, 45, 60]
                cur = int(cfg.get("interval_minutes") or 60)
                nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else 60
                cfg = db.configure_auto_quiz(chat.id, interval_minutes=nxt)
            elif parts[2] == "timer":
                t_order = [0, 30, 45, 60, 90]
                cur_t = int(cfg.get("poll_timer") or 0)
                nxt_t = t_order[(t_order.index(cur_t) + 1) % len(t_order)] if cur_t in t_order else 0
                cfg = db.configure_auto_quiz(chat.id, poll_timer=nxt_t)
            elif parts[2] == "subject":
                g_stream = (cfg.get("stream") or "BOTH").upper()
                order = ["ALL"] + list(config.EXAM_STREAMS.get(g_stream, config.EXAM_STREAMS["BOTH"]))
                cur = cfg.get("subject") or "ALL"
                nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "ALL"
                cfg = db.configure_auto_quiz(chat.id, subject=nxt)
        elif parts[1] == "testpoll":
            await query.answer("Dispatching test poll...")
            sent = await send_quiz_poll_to_chat(context.bot, chat.id, stream=cfg["stream"], subject=cfg["subject"], series_tag=f"1/{cfg['session_target']}", poll_timer=int(cfg.get("poll_timer") or 0))
            if sent:
                db.mark_chat_poll_sent(chat.id)
            return
        await query.answer("Configuration updated.")
        await safe_edit_msg(query.message, _gc_setup_text(cfg), parse_mode=ParseMode.HTML, reply_markup=_gc_setup_keyboard(cfg))
        return

    # Separate NEET / JEE Leaderboard Switching
    if data.startswith("gclb:"):
        track = data.split(":", 1)[1]
        await query.answer()
        await safe_edit_msg(query.message, 
            _format_group_leaderboard_text(query.message.chat_id, track),
            parse_mode=ParseMode.HTML,
            reply_markup=_lb_keyboard(is_group=True),
        )
        return

    if data.startswith("glblb:"):
        track = data.split(":", 1)[1]
        await query.answer()
        rows = db.get_global_leaderboard(limit=10, track=track)
        lines = [
            f"<b>#{i}</b> {esc(r['full_name'])} — <code>{r['nta_score']} pts</code>"
            for i, r in enumerate(rows, 1)
        ]
        await safe_edit_msg(query.message, 
            f"<b>{sc(f'GLOBAL STANDINGS • {track}')}</b>\n──────────────────────\n"
            + ("\n".join(lines) if lines else "<i>No scores recorded on this track yet.</i>"),
            parse_mode=ParseMode.HTML,
            reply_markup=_lb_keyboard(is_group=False),
        )
        return

    if data.startswith("ytquiz:"):
        vid = data.split(":", 1)[1]
        cached = _YT_QUIZ_CACHE.get(vid)
        if not cached:
            await query.answer("Lecture cache expired. Send the YouTube link again.", show_alert=True)
            return
        await query.answer("Generating 3 NTA Quiz Polls from lecture...")
        topic = cached["title"][:120]
        stream = cached.get("stream", "NEET")
        subj = "Biology" if stream == "NEET" else "Physics"
        qs = await generate_ai_questions(topic=topic, subject=subj, exam=stream, count=3)
        if not qs:
            await query.message.reply_text("Fresh quiz generator abhi busy hai — thodi der baad tap kar ya `/quiz` use kar le.")
            return
        chat_cfg = db.get_chat(query.message.chat_id) or {}
        timer_sec = int(chat_cfg.get("poll_timer") or 0) if query.message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) else 0
        for i, q in enumerate(qs, 1):
            pk = dict(
                chat_id=query.message.chat_id,
                question=truncate_poll_text(f"[{i}/{len(qs)}] LINK QUIZ | {q['question']}", 295),
                options=[truncate_poll_text(o, 95) for o in q["options"][:4]],
                type=Poll.QUIZ,
                correct_option_id=int(q["correct_index"]),
                explanation=truncate_poll_text(q["explanation"], 195),
                is_anonymous=False,
            )
            if timer_sec > 0:
                pk["open_period"] = max(5, min(600, timer_sec))
            p_msg = await context.bot.send_poll(**pk)
            if p_msg and p_msg.poll:
                db.save_active_poll(p_msg.poll.id, query.message.chat_id, q["id"], q["subject"], q["chapter"], q["correct_index"], exam_track=stream, message_id=p_msg.message_id)
        return

    if data == "act:verify_fsub":
        fsub_channels = db.get_force_sub_list()
        is_priv = db.is_sudo(user.id) or (user.id in config.OWNER_IDS) or (user.id in config.ALIZA_USER_IDS)
        if fsub_channels and not is_priv:
            missing = []
            for ch in fsub_channels:
                if not await _is_user_joined_fsub(context.bot, ch, user.id):
                    target, join_url = _normalize_fsub_target(ch)
                    label = str(target) if isinstance(target, str) else "Official Channel"
                    missing.append((label, join_url))
            if missing:
                if len(missing) == 1:
                    join_btns = [[styled_btn(sc("Join Channel"), url=missing[0][1], style="primary")]]
                elif len(missing) == 2:
                    join_btns = [[
                        styled_btn(sc("Join Channel 1"), url=missing[0][1], style="primary"),
                        styled_btn(sc("Join Channel 2"), url=missing[1][1], style="primary"),
                    ]]
                else:
                    join_btns = [
                        [styled_btn(sc(f"Join Channel {idx}"), url=j_url, style="primary")]
                        for idx, (_, j_url) in enumerate(missing, 1)
                    ]
                rows = join_btns + [[styled_btn(sc("Verify Membership"), callback_data="act:verify_fsub", style="success")]]
                try:
                    await query.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(rows))
                except TelegramError:
                    pass
                names = ", ".join(lbl for lbl, _ in missing)
                await query.answer(f"Abhi join baki hai: {names}", show_alert=True)
                return
        await query.answer("Verified! Welcome to KAI.")
        try:
            await safe_edit_msg(query.message, _home_text(user_row), parse_mode=ParseMode.HTML, reply_markup=_home_keyboard(user_row.get("stream", "NEET")))
        except TelegramError:
            pass
        return

    if data == "menu:home":
        await query.answer()
        await safe_edit_msg(query.message, _home_text(user_row), parse_mode=ParseMode.HTML, reply_markup=_home_keyboard(user_row.get("stream", "NEET")))
        return

    if data == "act:switch_stream":
        order = ["NEET", "JEE", "BOTH"]
        nxt = order[(order.index(user_row.get("stream", "NEET")) + 1) % len(order)]
        db.set_user_stream(user.id, nxt)
        user_row["stream"] = nxt
        await query.answer(f"Track set to {nxt}")
        await safe_edit_msg(query.message, _home_text(user_row), parse_mode=ParseMode.HTML, reply_markup=_home_keyboard(nxt))
        return

    if data in ("act:quick_poll", "act:poll_neet", "act:poll_jee", "act:pyq_poll"):
        await query.answer("Sending quiz poll...")
        track = "NEET" if data == "act:poll_neet" else ("JEE" if data == "act:poll_jee" else user_row["stream"])
        await send_quiz_poll_to_chat(context.bot, query.message.chat_id, stream=track, pyq_only=(data == "act:pyq_poll"))
        return

    if data == "act:dailytop":
        await query.answer()
        await query.message.reply_text(_format_daily_universal_text("ALL"), parse_mode=ParseMode.HTML)
        return

    if data == "act:mock_menu":
        await query.answer()
        stream = (user_row.get("stream") or "NEET").upper()
        kb = _stream_subject_keyboard(
            stream,
            cb_prefix="start_mock",
            back_cb="menu:home",
            label_suffix=" (10 Q)",
            cb_suffix=":10",
            extra_rows=[[styled_btn(sc(f"Full {stream} Mock (15 Q)"), callback_data="start_mock:ALL:15", style="primary")]],
        )
        await safe_edit_msg(
            query.message,
            f"<b>{sc('SELECT NTA MOCK TEST')} • {sc(stream)}</b>\nScoring: +4 Correct · -1 Wrong · PDF Report included.",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if data.startswith("start_mock:"):
        await query.answer("Starting test...")
        _, subj, cnt = data.split(":")
        await _start_mock_session(query.message, user.id, user_row["stream"], subject=subj, count=int(cnt))
        return

    if data.startswith("mock:"):
        session = ACTIVE_MOCKS.get(user.id)
        if not session:
            await query.answer("Session expired. Start a new /mock test.", show_alert=True)
            return
        parts = data.split(":")
        if parts[1] == "finish":
            await query.answer("Submitting test...")
            await _finish_mock_session(query.message, user.id)
            return
        q = session["questions"][session["index"]]
        correct_idx = int(q["correct_index"])
        if parts[1] == "skip":
            await query.answer("Skipped (0)")
            session["results"].append({"question": q["question"], "subject": q["subject"], "chapter": q["chapter"], "status": "skipped", "chosen_text": "Skipped", "correct_text": q["options"][correct_idx], "explanation": q.get("explanation", "")})
        elif parts[1] == "ans":
            chosen_idx = int(parts[2])
            is_ok = chosen_idx == correct_idx
            await query.answer("+4 Correct" if is_ok else f"-1 Wrong (Ans: {chr(65 + correct_idx)})")
            session["results"].append({"question": q["question"], "subject": q["subject"], "chapter": q["chapter"], "status": "correct" if is_ok else "wrong", "chosen_text": q["options"][chosen_idx], "correct_text": q["options"][correct_idx], "explanation": q.get("explanation", "")})
        session["index"] += 1
        await _render_mock_question(query.message, user.id, edit=True)
        return

    if data.startswith("bm:"):
        saved = db.toggle_bookmark(user.id, data.split(":", 1)[1])
        await query.answer("Bookmarked" if saved else "Removed bookmark")
        return

    if data == "act:pdf_report":
        await query.answer("Building PDF...")
        latest = db.get_latest_mock_test(user.id)
        if latest:
            pdf_path = generate_pdf_report(user.full_name, latest)
            await query.message.reply_document(document=pdf_path.open("rb"), filename=pdf_path.name, caption=f"NTA Score Report ({latest['nta_score']}/{latest['max_score']})")
        return

    if data == "act:chapters":
        await query.answer()
        stream = (user_row.get("stream") or "NEET").upper()
        kb = _stream_subject_keyboard(stream, cb_prefix="chap_subj", back_cb="menu:home")
        await safe_edit_msg(
            query.message,
            f"<b>{sc('CHAPTER PRACTICE')} • {sc(stream)}</b>\nChoose a subject:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if data.startswith("chap_subj:"):
        await query.answer()
        subj = data.split(":", 1)[1]
        chaps = engine.get_chapters(subj)[:12]
        rows = [[styled_btn(f"{ch[:32]} ({cnt})", callback_data=f"chap_run:{subj}:{i}")] for i, (ch, cnt) in enumerate(chaps)]
        rows.append([styled_btn(sc("Back"), callback_data="act:chapters")])
        await safe_edit_msg(query.message, f"<b>{sc(subj)} • {sc('CHAPTERS')}</b>\nSelect a chapter for a 5-question drill:", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith("chap_run:"):
        await query.answer("Preparing chapter drill...")
        _, subj, idx_str = data.split(":")
        chaps = engine.get_chapters(subj)
        ch_name = chaps[int(idx_str)][0] if int(idx_str) < len(chaps) else None
        if ch_name:
            existing = engine.sample(count=5, stream="BOTH", subject=subj, chapter=ch_name)
            if len(existing) < 5:
                needed = 5 - len(existing)
                exam = "JEE" if subj == "Mathematics" else ("NEET" if subj == "Biology" else user_row.get("stream", "NEET/JEE"))
                fresh = await generate_ai_questions(
                    topic=ch_name,
                    subject=subj,
                    exam=exam,
                    count=needed,
                    avoid_questions=[x["question"] for x in existing],
                )
                if fresh:
                    db.add_custom_questions(fresh, added_by=0)
                    engine.reload()
        await _start_mock_session(query.message, user.id, user_row["stream"], subject=subj, chapter=ch_name, count=5)
        return

    if data == "act:leaderboard":
        await query.answer()
        rows = db.get_global_leaderboard(limit=10)
        lines = [f"<b>#{i}</b> {esc(r['full_name'])} [{r['stream']}] — <code>{r['xp']} XP</code>" for i, r in enumerate(rows, 1)]
        await safe_edit_msg(query.message, 
            f"<b>{sc('GLOBAL STANDINGS')}</b>\n──────────────────────\n" + ("\n".join(lines) or "<i>No scores yet.</i>"),
            parse_mode=ParseMode.HTML,
            reply_markup=_lb_keyboard(is_group=False),
        )
        return

    if data == "act:profile":
        await query.answer()
        mem = db.get_student_memory_context(user.id)
        g_rank, d_rank = db.get_user_ranks(user.id)
        await safe_edit_msg(query.message, 
            f"<b>{sc('ASPIRANT PROFILE')}</b>\n"
            f"<b>Name:</b> {esc(user_row['full_name'])}\n"
            f"<b>Track:</b> {user_row['stream']} · <b>Streak:</b> {user_row['streak_days']}d\n"
            f"<b>Tier:</b> {config.get_rank(user_row['xp'])} (<code>{user_row['xp']} XP</code>)\n"
            f"<b>Ranks:</b> Global #{g_rank or 'N/A'} · Daily #{d_rank or 'N/A'}\n"
            f"<b>Accuracy:</b> {mem['accuracy']}%",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[styled_btn(sc("Back"), callback_data="menu:home")]]),
        )
        return

    if data == "act:auto_help":
        await query.answer()
        await safe_edit_msg(query.message, 
            f"<b>{sc('GROUP AUTO-QUIZ SETUP')}</b>\n\n"
            "1. Add KAI to any NEET or JEE Group Chat and grant Poll permissions.\n"
            "2. KAI automatically posts an Admin-Only Setup Panel (or run <code>/settings</code> anytime).\n"
            "3. Configure Exam Mode (NEET / JEE / Both), Interval, Live Reactions, Stickers/GIFs, and GC Doubts in 1 tap.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[styled_btn(sc("Back"), callback_data="menu:home")]]),
        )
        return

    if data == "act:refer":
        await query.answer()
        txt, kb = _build_refer_view(user, context.bot.username or "")
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if data == "act:help":
        await query.answer()
        txt, kb = _help_panel("quiz")
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("help:"):
        await query.answer()
        tab = data.split(":", 1)[1]
        txt, kb = _help_panel(tab)
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return


# ---------- Natural Group Chat + Reply-to-Poll Doubt Solver + Smart Sleep Wakeup ----------
async def text_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await handle_owner_input(update, context):
        return
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat or not msg.text:
        return

    text = msg.text.strip()
    lower = text.lower()
    db.upsert_user(user.id, user.username or "", user.full_name)
    db.touch_user_activity(user.id, chat.id)

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if db.wake_sleeping_chat(chat.id):
            try:
                await context.bot.send_message(
                    chat_id=chat.id,
                    text=f"<b>{sc('AUTO-QUIZ RESUMED')}</b> — Activity detected.",
                    parse_mode=ParseMode.HTML,
                )
            except TelegramError:
                pass


        # 1) Reply-to-Poll Doubt Solver ("samjha de", "explain", "kaise", "why", "doubt")
        replied = msg.reply_to_message
        if replied:
            poll_meta = db.get_poll_by_message(chat.id, replied.message_id)
            if poll_meta:
                q_obj = engine.get_by_id(poll_meta["question_id"])
                if q_obj and any(k in lower for k in ("samjha", "explain", "kaise", "why", "doubt", "sol", "trick", "how", "?")):
                    mem = db.get_student_memory_context(user.id)
                    ans, _ = extract_mood_tag(await kai_natural_chat(text, mem, replied_poll=q_obj))
                    await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)
                    return

        # 2) Direct mention of KAI or reply to KAI's message
        bot_uname = (context.bot.username or "").lower()
        is_reply_to_kai = bool(replied and replied.from_user and replied.from_user.id == context.bot.id)
        mentioned_kai = ("kai" in lower.split()) or (bot_uname and f"@{bot_uname}" in lower)
        if not (is_reply_to_kai or mentioned_kai):
            # Smart GC Auto-Intervention (silent 1-line fact-check on common wrong concepts, cooldown-gated)
            fact_check = detect_concept_misconception(chat.id, text, cooldown_sec=300)
            if fact_check:
                await msg.reply_text(fact_check)
            return

        if bot_uname:
            import re as _re
            text = _re.sub(rf"@{_re.escape(bot_uname)}\b", "", text, flags=_re.IGNORECASE).strip() or "hey kai"
            lower = text.lower()

        # 2b) Reply to ANY captionless photo in GC asking "ye kaise hoga?" / "solve"
        if replied and replied.photo and any(k in lower for k in ("samjha", "solve", "kaise", "doubt", "ans", "explain", "how", "?")):
            await _send_action(context.bot, chat.id, ChatAction.TYPING)
            tg_file = await replied.photo[-1].get_file()
            img_bytes = bytes(await tg_file.download_as_bytearray())
            u_row = db.get_user(user.id) or {}
            ans = await solve_photo_doubt(img_bytes, caption=text, stream=u_row.get("stream", "NEET/JEE"))
            await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)
            return

        # 2c) Reply to ANY PDF document in GC asking KAI to read/solve/explain it
        if replied and replied.document and (
            (replied.document.file_name or "").lower().endswith(".pdf")
            or (replied.document.mime_type or "").lower() == "application/pdf"
        ):
            if replied.document.file_size and replied.document.file_size > 20 * 1024 * 1024:
                await msg.reply_text("Telegram Bot API max 20 MB tak PDF allow karta hai — relevant pages split karke bhej de.")
                return
            await _send_action(context.bot, chat.id, ChatAction.TYPING)
            tg_file = await replied.document.get_file()
            pdf_bytes = bytes(await tg_file.download_as_bytearray())
            u_row = db.get_user(user.id) or {}
            ans = await solve_pdf_doubt(pdf_bytes, caption=text, stream=u_row.get("stream", "NEET/JEE"))
            await msg.reply_text(md_to_tg_html(ans[:3800]), parse_mode=ParseMode.HTML)
            return

    # Auto-detect YouTube lecture links in DM or when addressing KAI in GC
    # Direct sticker pack link auto-import for Owner/Sudo in DM
    if chat.type == ChatType.PRIVATE and db.is_sudo(user.id):
        direct_pack = extract_sticker_pack_name(text)
        if direct_pack:
            await _send_action(context.bot, chat.id, ChatAction.TYPING)
            try:
                saved, scanned, skipped = await import_sticker_pack(context.bot, direct_pack, max_stickers=30)
                await msg.reply_text(
                    f"<b>{sc('Sticker Pack Imported')}</b>\n"
                    f"──────────────────────\n"
                    f"<b>Pack:</b> <a href=\"https://t.me/addstickers/{esc(direct_pack)}\">{esc(direct_pack)}</a>\n"
                    f"<b>Saved:</b> <code>{saved}/{scanned}</code> · <b>Skipped:</b> <code>{skipped}</code>\n"
                    f"<b>Total Bank:</b> <code>{len(db.get_sticker_bank())} stickers</code>",
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except Exception as exc:
                await msg.reply_text(f"Pack import failed: <code>{esc(str(exc)[:180])}</code>", parse_mode=ParseMode.HTML)
            return

    if extract_youtube_id(text):
        await _run_youtube_analysis(msg, user, text)
        return

    direct_url = extract_first_url(text)
    if direct_url:
        user_note = text.replace(direct_url, "").strip()
        await _run_web_link_analysis(
            msg,
            user,
            direct_url,
            user_note=user_note,
            is_group=(chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)),
        )
        return

    # 3) No-Command Natural Hinglish/English Intent Router
    intent, params = detect_intent(text)
    if intent == "gen_questions":
        subj = params.get("subject") or "ALL"
        topic = params.get("topic") or (subj if subj != "ALL" else "High-Yield NCERT")
        cnt = max(1, min(6, int(params.get("count") or 3)))
        stream = params.get("stream") or (db.get_user(user.id) or {}).get("stream", "NEET")
        if subj == "ALL":
            subj = "Physics" if str(stream).upper() == "JEE" else "Biology"
        exam = "JEE" if subj == "Mathematics" else ("NEET" if subj == "Biology" else (stream if stream in ("NEET", "JEE") else "NEET/JEE"))
        await _send_action(context.bot, chat.id, ChatAction.TYPING)
        qs = await generate_ai_questions(topic=topic, subject=subj, exam=exam, count=cnt)
        if not qs:
            await send_quiz_poll_to_chat(bot=context.bot, chat_id=chat.id, stream=stream, subject=subj)
            return
        db.add_custom_questions(qs, added_by=user.id)
        engine.reload()
        chat_cfg = db.get_chat(chat.id) or {}
        timer_sec = int(chat_cfg.get("poll_timer") or 0) if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) else 0
        for i, q in enumerate(qs, 1):
            pk = dict(
                chat_id=chat.id,
                question=truncate_poll_text(f"[{i}/{len(qs)}] {exam} | {q['subject']} — {q['chapter']} ({q.get('year', 'NTA 25-26')})\n{q['question']}", 295),
                options=[truncate_poll_text(o, 95) for o in q["options"][:4]],
                type=Poll.QUIZ,
                correct_option_id=int(q["correct_index"]),
                explanation=truncate_poll_text(q["explanation"], 195),
                is_anonymous=False,
            )
            if timer_sec > 0:
                pk["open_period"] = max(15, min(600, timer_sec))
            p_msg = await context.bot.send_poll(**pk)
            if p_msg and p_msg.poll:
                db.save_active_poll(p_msg.poll.id, chat.id, q["id"], q["subject"], q["chapter"], q["correct_index"], exam_track=exam, message_id=p_msg.message_id)
        return
    if intent in ("pyq", "quiz"):
        is_pyq = intent == "pyq"
        cnt = int(params.get("count") or 1)
        subj = params.get("subject") or "ALL"
        stream = params.get("stream")
        for i in range(cnt):
            await send_quiz_poll_to_chat(
                bot=context.bot,
                chat_id=chat.id,
                stream=stream or (db.get_chat(chat.id) or {}).get("stream", "BOTH"),
                subject=subj,
                pyq_only=is_pyq,
                series_tag=f"{i+1}/{cnt}" if cnt > 1 else "",
                poll_timer=int((db.get_chat(chat.id) or {}).get("poll_timer") or 0) if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) else 0,
            )
        return
    if intent == "autoquiz_on" and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if await _is_group_admin(update, context):
            db.configure_auto_quiz(
                chat.id,
                enabled=True,
                interval_minutes=int(params.get("interval") or 10),
                stream=params.get("stream") or "BOTH",
                subject=params.get("subject") or "ALL",
            )
            await msg.reply_text(
                f"Auto-Quiz ON — <b>{params.get('stream','BOTH')}</b> · <b>{params.get('subject','ALL')}</b> · every <b>{params.get('interval',10)} min</b>.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await msg.reply_text("Sirf group admin auto-quiz ON kar sakta hai.")
        return
    if intent == "autoquiz_off" and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if await _is_group_admin(update, context):
            db.configure_auto_quiz(chat.id, enabled=False)
            await msg.reply_text("Auto-Quiz OFF.")
        return
    if intent == "leaderboard":
        await leaderboard_cmd(update, context)
        return
    if intent == "dailytop":
        await dailytop_cmd(update, context)
        return
    if intent == "profile":
        await profile_cmd(update, context)
        return
    if intent == "report":
        await report_cmd(update, context)
        return
    if intent == "roast":
        await roast_cmd(update, context)
        return
    if intent == "settings":
        await settings_cmd(update, context)
        return
    if intent == "mock":
        u_row = db.get_user(user.id) or {}
        await _start_mock_session(
            msg, user.id, params.get("stream") or u_row.get("stream", "NEET"),
            subject=params.get("subject") or "ALL",
            count=int(params.get("count") or 10),
        )
        return
    if intent == "weak_drill":
        mem_w = db.get_student_memory_context(user.id)
        weak_list = mem_w.get("weak_chapters") or []
        if weak_list:
            top_weak = weak_list[0]
            subj_w, ch_w = (top_weak.split(":", 1) + [""])[:2]
            await msg.reply_text(f"Tera weak chapter pakda hua hai: <b>{esc(top_weak)}</b>. Chal {params.get('count',5)} question laga.", parse_mode=ParseMode.HTML)
            await _start_mock_session(msg, user.id, mem_w.get("stream", "NEET"), subject=subj_w.strip() or "ALL", chapter=ch_w.strip() or None, count=int(params.get("count") or 5))
            return

    # Private DM or triggered GC conversation with KAI
    try:
        await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)
    except TelegramError:
        pass
    db.upsert_user(user.id, user.username or "", user.full_name)
    mem = db.get_student_memory_context(user.id)
    raw_ans = await kai_natural_chat(text, mem, user_id=user.id, is_group=(chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)))
    clean_ans, mood = extract_mood_tag(raw_ans)
    db.append_student_chat(user.id, "user", text)
    db.append_student_chat(user.id, "kai", clean_ans)
    LAST_KAI_INTERACTION[(chat.id, user.id)] = time.monotonic()
    bubbles = chunk_casual_reply(clean_ans[:3800])
    for idx_b, bubble in enumerate(bubbles):
        if idx_b > 0:
            try:
                await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)
            except TelegramError:
                pass
            await asyncio.sleep(compute_typing_delay(bubble))
        try:
            if idx_b == 0:
                await msg.reply_text(md_to_tg_html(bubble), parse_mode=ParseMode.HTML)
            else:
                await context.bot.send_message(chat_id=chat.id, text=md_to_tg_html(bubble), parse_mode=ParseMode.HTML)
        except TelegramError:
            await msg.reply_text(bubble)

    # Rare, contextual sticker ONLY from KAI's curated Sticker Bank (180s cooldown, never on long doubts)
    async def _maybe_send_curated_sticker() -> None:
        try:
            fid = await pick_smart_sticker(chat.id, text, clean_ans, cooldown_sec=45)
            if fid:
                await _send_action(context.bot, chat.id, ChatAction.CHOOSE_STICKER)
                await asyncio.sleep(0.65)
                await msg.reply_sticker(sticker=fid)
        except Exception:
            pass

    if len(clean_ans) < 320 and db.get_sticker_bank():
        asyncio.create_task(_maybe_send_curated_sticker())


# ---------- Auto-DM on Group Join Request / Member Join / Member Leave ----------
async def group_join_request_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """When KAI is Admin and someone sends a Join Request to a GC/Channel, Telegram allows direct Auto-DM."""
    req = update.chat_join_request
    if not req or not req.from_user or req.from_user.is_bot:
        return
    user = req.from_user
    chat = req.chat
    db.upsert_user(user.id, user.username or "", user.full_name)
    group_title = esc(chat.title or "Study Arena")
    mention = f'<a href="tg://user?id={user.id}">{esc(user.full_name or "Aspirant")}</a>'
    text = (
        f"<b>{sc('KAI • Study Arena Invite')}</b>\n"
        f"──────────────────────\n"
        f"Hey {mention}, tumhari join request <b>{group_title}</b> ke liye mil gayi hai.\n\n"
        f"Jab tak admin approve kare, time waste mat kar — yahin DM mein koi bhi <b>NEET/JEE doubt, photo, PDF, ya PYQ</b> bhej de, ya neeche se instant drill start kar 💀"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Instant Poll"), callback_data="act:quick_poll", style="success"),
                styled_btn(sc("Open KAI Hub"), callback_data="menu:home", style="primary"),
            ]
        ]
    )
    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            disable_web_page_preview=True,
        )
    except TelegramError:
        pass


async def group_member_change_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Auto-DM members when they join or leave a GC where KAI is Admin (succeeds for users who have started KAI)."""
    cm = update.chat_member
    if not cm or not cm.chat or not cm.new_chat_member:
        return
    user = cm.new_chat_member.user
    if not user or user.is_bot:
        return
    chat = cm.chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    old_st = cm.old_chat_member.status if cm.old_chat_member else ChatMemberStatus.LEFT
    new_st = cm.new_chat_member.status
    group_title = esc(chat.title or "Study Group")
    mention = f'<a href="tg://user?id={user.id}">{esc(user.full_name or "Aspirant")}</a>'

    # Case A: User joined the group
    if old_st in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED) and new_st in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.RESTRICTED,
    ):
        db.upsert_user(user.id, user.username or "", user.full_name)
        text = (
            f"<b>{sc('KAI • Welcome To The Arena')}</b>\n"
            f"──────────────────────\n"
            f"Welcome {mention} to <b>{group_title}</b>.\n\n"
            f"Group mein daily NTA polls chalte rahenge — aur personal doubts, PDFs, ya weak chapter revision ke liye mujhe seedha yahin DM mein ping kar dena."
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    styled_btn(sc("Instant Poll"), callback_data="act:quick_poll", style="success"),
                    styled_btn(sc("Open KAI Hub"), callback_data="menu:home", style="primary"),
                ]
            ]
        )
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
        except TelegramError:
            pass
        return

    # Case B: User voluntarily left the group (ignore bans/kicks)
    if old_st in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.RESTRICTED,
        ChatMemberStatus.ADMINISTRATOR,
    ) and new_st == ChatMemberStatus.LEFT:
        text = (
            f"<b>{sc('KAI • Arena Check-In')}</b>\n"
            f"──────────────────────\n"
            f"<b>{group_title}</b> chhod diya, {mention}? Koi baat nahi — crowd se zyada focus matter karta hai.\n\n"
            f"Exam kisi ka wait nahi karta 💀 Solo grind karna ho, koi doubt/PDF solve karwana ho, ya wapas join karna ho — main yahin hoon."
        )
        rows = []
        if getattr(chat, "username", None):
            rows.append([styled_btn(sc("Rejoin Group"), url=f"https://t.me/{chat.username}", style="success")])
        rows.append([styled_btn(sc("Solo Study Mode"), callback_data="menu:home", style="primary")])
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(rows),
                disable_web_page_preview=True,
            )
        except TelegramError:
            pass


# ---------- Viral Egoist Referral System (/refer) ----------
def _build_refer_view(user, bot_username: str) -> tuple[str, InlineKeyboardMarkup]:
    from urllib.parse import quote_plus

    stats = db.get_referral_stats(user.id)
    cnt = stats["count"]
    badge = stats["badge"]
    nxt_target = stats["next_target"]
    nxt_desc = stats["next_desc"]
    bar = progress_bar(min(cnt, nxt_target), max(1, nxt_target))
    uname = (bot_username or "iKaiStudyBot").lstrip("@")
    ref_link = f"https://t.me/{uname}?start=ref_{user.id}"
    share_msg = (
        "Main KAI pe free NEET/JEE NTA polls, instant photo/PDF doubt solver aur formula sheets use kar raha hoon — "
        "aaja dekhte hain kiski padhai aur accuracy zyada sharp hai 💀"
    )
    share_url = f"https://t.me/share/url?url={quote_plus(ref_link)}&text={quote_plus(share_msg)}"

    top_rows = db.get_top_referrers(limit=5)
    top_lines = []
    for i, r in enumerate(top_rows, 1):
        nm = " ".join((r.get("full_name") or "Aspirant").split()).strip() or "Aspirant"
        top_lines.append(f"• <b>#{i}</b> {esc(nm)} — <code>{r['referrals_count']} refers</code>")
    top_block = "\n".join(top_lines) if top_lines else "<i>First recruiter ban ja — leaderboard abhi khali hai!</i>"

    text = (
        f"<b>{sc('KAI • Egoist Squad Referrals')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('Your Tier')}:</b> <code>{esc(badge)}</code>\n"
        f"<b>{sc('Total Refers')}:</b> <code>{cnt}</code>  {bar}\n"
        f"<b>{sc('Next Unlock')}:</b> {esc(nxt_desc)}\n\n"
        f"<b>{sc('Squad Milestones')}</b> <i>(Study Rank hamesha 100% padhai se hi milegi)</i>\n"
        f"• <b>1 Refer:</b> <code>Arena Scout</code> Badge\n"
        f"• <b>3 Refers:</b> <code>Squad Leader</code> Badge\n"
        f"• <b>5 Refers:</b> <code>Egoist Recruiter</code> + Top Board\n"
        f"• <b>10 Refers:</b> <code>TOP 1% Elite Commander</code> Crown\n\n"
        f"<b>{sc('Your Invite Link')}</b> (tap to copy):\n"
        f"<code>{esc(ref_link)}</code>\n\n"
        f"<b>{sc('Top Recruiters')}</b>\n"
        f"{top_block}"
    )
    kb = InlineKeyboardMarkup(
        [
            [styled_btn(sc("Challenge Your Friends"), url=share_url, style="success")],
            [styled_btn(sc("Back to Hub"), callback_data="menu:home", style="primary")],
        ]
    )
    return text, kb


async def refer_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _check_access(update, context):
        return
    user = update.effective_user
    if not user:
        return
    db.upsert_user(user.id, user.username or "", user.full_name)
    text, kb = _build_refer_view(user, context.bot.username or "")
    await update.effective_message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
        disable_web_page_preview=True,
    )


async def vault_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner/Sudo command to inspect KAI's auto-saved Study Knowledge Vault (PDFs & video links)."""
    user = update.effective_user
    if not user or not db.is_sudo(user.id):
        return
    entries = db.list_vault_entries(limit=12)
    total = db.get_vault_count()
    lines = [
        f"• <b>[{esc(e['source_type'].upper())}]</b> {esc(e['title'][:70])}"
        for e in entries
    ]
    body = "\n".join(lines) if lines else "<i>Abhi khali hai — DM mein koi bhi PDF ya YouTube lecture link bhej, KAI auto-save karke yaad rakhega.</i>"
    await update.effective_message.reply_text(
        f"<b>{sc('KAI • Study Knowledge Vault')}</b> (<code>{total}</code>)\n"
        f"──────────────────────\n"
        f"{body}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def checknews_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner/Sudo command to trigger live NEET/JEE Official News Radar immediately."""
    user = update.effective_user
    if not user or not db.is_sudo(user.id):
        return
    await _send_action(context.bot, update.effective_chat.id, ChatAction.TYPING)
    from news_radar import check_and_broadcast_news

    force = bool(context.args and context.args[0].lower() in ("force", "now", "test"))
    g_cnt, u_cnt, headline = await check_and_broadcast_news(context.bot, force_latest=force)
    if not headline:
        await update.effective_message.reply_text(
            "Abhi koi nayi NEET/JEE official notice nahi aayi (latest already broadcasted). Force test ke liye: <code>/checknews force</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await update.effective_message.reply_text(
        f"<b>{sc('KAI • News Radar Dispatched')}</b>\n"
        f"──────────────────────\n"
        f"<b>Headline:</b> {esc(headline[:180])}\n"
        f"<b>Groups Pinned:</b> <code>{g_cnt}</code> · <b>DMs Sent:</b> <code>{u_cnt}</code>",
        parse_mode=ParseMode.HTML,
    )


async def import_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner/Sudo /import <YouTube/Web URL> (or reply /import to a PDF) -> saves to Study Vault + adds fresh MCQs to Question Bank."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat or not db.is_sudo(user.id):
        return

    raw_arg = " ".join(context.args).strip() if context.args else ""
    replied = msg.reply_to_message
    if not raw_arg and replied and replied.text:
        raw_arg = replied.text.strip()

    # Case 1: Reply /import to a PDF document
    if replied and replied.document and (
        (replied.document.file_name or "").lower().endswith(".pdf")
        or (replied.document.mime_type or "").lower() == "application/pdf"
    ):
        await _send_action(context.bot, chat.id, ChatAction.TYPING)
        fname = replied.document.file_name or "study_notes.pdf"
        tg_file = await replied.document.get_file()
        pdf_bytes = bytes(await tg_file.download_as_bytearray())
        summary = await solve_pdf_doubt(pdf_bytes, caption="Extract key NEET/JEE concepts, formulas and chapter title concisely.", stream="NEET/JEE")
        if summary and not summary.startswith("Ye PDF abhi read nahi"):
            db.add_vault_entry(fname, "pdf", fname, summary, added_by=user.id)
        topic = fname.replace(".pdf", "").replace("_", " ")[:60]
        qs = await generate_ai_questions(topic=f"{topic} — {summary[:400]}", subject="Biology", exam="NEET/JEE", count=4)
        added = 0
        if qs:
            added = db.add_custom_questions(qs, added_by=user.id)
            engine.reload()
        await msg.reply_text(
            f"<b>{sc('KAI • PDF Imported')}</b>\n"
            f"──────────────────────\n"
            f"<b>File:</b> <code>{esc(fname)}</code>\n"
            f"<b>Study Vault:</b> <code>Saved (Total: {db.get_vault_count()})</code>\n"
            f"<b>New MCQs Added:</b> <code>+{added}</code> (Bank: <code>{engine.get_counts()['Total']}</code>)",
            parse_mode=ParseMode.HTML,
        )
        return

    # Case 2: /import <YouTube URL>
    yt_id = extract_youtube_id(raw_arg)
    if yt_id:
        await _send_action(context.bot, chat.id, ChatAction.TYPING)
        yt_info = await fetch_youtube_context(raw_arg)
        if not yt_info:
            await msg.reply_text("YouTube link metadata fetch nahi ho paya — valid lecture link bhej.")
            return
        _, summary = await analyze_youtube_lecture(yt_info, stream="NEET/JEE")
        title = yt_info.get("title") or "YouTube Lecture"
        db.add_vault_entry(title, "youtube", raw_arg, summary, added_by=user.id)
        low_t = title.lower()
        subj = "Physics" if any(k in low_t for k in ("physics", "optics", "mechanics", "electro", "magnet", "thermo", "kinematics")) else (
            "Chemistry" if any(k in low_t for k in ("chem", "organic", "inorganic", "mole", "equilibrium", "bond")) else (
                "Mathematics" if any(k in low_t for k in ("math", "calculus", "algebra", "trigo", "vector", "matrix")) else "Biology"
            )
        )
        exam = "JEE" if subj == "Mathematics" else ("NEET" if subj == "Biology" else "NEET/JEE")
        qs = await generate_ai_questions(topic=f"{title} ({summary[:350]})", subject=subj, exam=exam, count=4)
        added = 0
        if qs:
            added = db.add_custom_questions(qs, added_by=user.id)
            engine.reload()
        await msg.reply_text(
            f"<b>{sc('KAI • Lecture Imported')}</b>\n"
            f"──────────────────────\n"
            f"<b>Title:</b> {esc(title[:110])}\n"
            f"<b>Subject:</b> <code>{subj} ({exam})</code>\n"
            f"<b>Study Vault:</b> <code>Saved (Total: {db.get_vault_count()})</code>\n"
            f"<b>New MCQs Added:</b> <code>+{added}</code> (Bank: <code>{engine.get_counts()['Total']}</code>)",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    # Case 3: /import <Web / PDF URL>
    url = extract_first_url(raw_arg)
    if url:
        await _send_action(context.bot, chat.id, ChatAction.TYPING)
        info = await fetch_url_context(url)
        if not info or info.get("kind") == "error":
            await msg.reply_text("Link open nahi ho paya — direct PDF ya YouTube lecture URL bhej.")
            return
        title = info.get("title") or info.get("domain") or "Study Resource"
        if info.get("kind") == "pdf":
            summary = await solve_pdf_doubt(info["bytes"], caption="Summarize key NEET/JEE concepts & formulas.", stream="NEET/JEE")
        else:
            _, summary = await analyze_web_link(info, stream="NEET/JEE", user_id=user.id)
        db.add_vault_entry(title, "web", url, summary, added_by=user.id)
        qs = await generate_ai_questions(topic=f"{title} ({summary[:350]})", subject="Biology", exam="NEET/JEE", count=4)
        added = 0
        if qs:
            added = db.add_custom_questions(qs, added_by=user.id)
            engine.reload()
        await msg.reply_text(
            f"<b>{sc('KAI • Link Imported')}</b>\n"
            f"──────────────────────\n"
            f"<b>Title:</b> {esc(title[:110])}\n"
            f"<b>Study Vault:</b> <code>Saved (Total: {db.get_vault_count()})</code>\n"
            f"<b>New MCQs Added:</b> <code>+{added}</code> (Bank: <code>{engine.get_counts()['Total']}</code>)",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    await msg.reply_text(
        "<b>Usage:</b>\n"
        "• <code>/import https://youtu.be/...</code> — Lecture notes Vault mein save + 4 fresh MCQs Bank mein add\n"
        "• Reply <code>/import</code> to any PDF — PDF notes Vault mein save + MCQs Bank mein add\n"
        "• Send a <code>.json</code>/<code>.csv</code> file with caption <code>/import</code> — Bulk quiz pack import",
        parse_mode=ParseMode.HTML,
    )
