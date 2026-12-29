"""Strictly Owner-Only Stealth Control Center (/owner) for KAI — Clean English + Small-Caps + Bot API 9.4."""

from __future__ import annotations

import asyncio
import logging
from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

import config
from ai_engine import check_ai_providers
from database import db
from logger_utils import send_log
from question_engine import engine
from sticker_brain import import_sticker_pack, learn_single_sticker
from ui_helpers import safe_edit_msg, esc, sc, styled_btn

logger = logging.getLogger(__name__)

_OWNER_INPUT_STATE: dict[int, str] = {}


def _owner_keyboard() -> InlineKeyboardMarkup:
    maint = "ON" if db.is_maintenance() else "OFF"
    return InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Live AI Status"), callback_data="own:live_check", style="success"),
                styled_btn(sc("Telemetry"), callback_data="own:stats", style="primary"),
            ],
            [
                styled_btn(sc("Logger Settings"), callback_data="own:logger_menu", style="primary"),
                styled_btn(sc(f"Maintenance: {maint}"), callback_data="own:toggle_maint", style="danger" if maint == "ON" else None),
            ],
            [
                styled_btn(sc("Set Force-Sub"), callback_data="own:set_fsub"),
                styled_btn(sc("Clear Force-Sub"), callback_data="own:clear_fsub", style="danger"),
            ],
            [
                styled_btn(sc("Start Media"), callback_data="own:set_start_pic"),
                styled_btn(sc("Ping Media"), callback_data="own:set_ping_pic"),
            ],
            [
                styled_btn(sc("Set Start Sticker"), callback_data="own:set_start_sticker", style="primary"),
                styled_btn(sc("Clear Start Sticker"), callback_data="own:clear_start_sticker", style="danger"),
            ],
            [
                styled_btn(sc("Sticker Bank"), callback_data="own:sticker_bank", style="primary"),
                styled_btn(sc("GC Welcome Pic"), callback_data="own:set_welcome_pic"),
            ],
            [
                styled_btn(sc("Mood Buckets"), callback_data="own:mood_menu"),
                styled_btn(sc("Sudo Admins"), callback_data="own:sudo_list"),
            ],
            [
                styled_btn(sc("Add Correct Sticker"), callback_data="own:add_media_right", style="success"),
                styled_btn(sc("Add Wrong Sticker"), callback_data="own:add_media_wrong", style="danger"),
            ],
            [
                styled_btn(sc("Broadcast Users"), callback_data="own:bcast_users", style="primary"),
                styled_btn(sc("Broadcast Groups"), callback_data="own:bcast_chats", style="primary"),
            ],
            [
                styled_btn(sc("Quiz Pack Import"), callback_data="own:import_help", style="success"),
                styled_btn(sc("Backup Database"), callback_data="own:backup_db"),
            ],
            [styled_btn(sc("Close Panel"), callback_data="own:close", style="danger")],
        ]
    )


def _owner_header() -> str:
    stats = db.get_bot_stats()
    qc = engine.get_counts()
    mongo_status = "Connected" if stats.get("mongo_active") else "SQLite Local"
    return (
        f"<b>{sc(db.get_bot_name())} • {sc('Owner Control Center')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('Users')}:</b> <code>{stats['users']}</code> · <b>{sc('Groups')}:</b> <code>{stats['chats']}</code> (Auto: <code>{stats['auto_chats']}</code>)\n"
        f"<b>{sc('Bank')}:</b> <code>{qc['Total']} MCQs</code> (B:{qc['Biology']} C:{qc['Chemistry']} P:{qc['Physics']} M:{qc['Mathematics']})\n"
        f"<b>{sc('Memory')}:</b> <code>{mongo_status}</code> · <b>{sc('Maint')}:</b> <code>{'ON' if db.is_maintenance() else 'OFF'}</code>\n"
        f"<b>{sc('Force-Sub')}:</b> <code>{esc(db.get_force_sub() or 'OFF')}</code>\n"
        f"<b>{sc('Logger ID')}:</b> <code>{db.get_logger_id() or 'OFF'}</code>\n"
        f"<b>{sc('Stickers')}:</b> <code>{len(db.get_sticker_bank())}</code> · <b>{sc('Auto-Learn')}:</b> <code>{'ON' if db.get_auto_learn_stickers() else 'OFF'}</code>"
    )


def _sticker_bank_view() -> tuple[str, InlineKeyboardMarkup]:
    bank = db.get_sticker_bank()
    packs = db.list_sticker_packs()
    auto_learn = db.get_auto_learn_stickers()
    if packs:
        pack_lines = []
        for pname, cnt in packs[:18]:
            if pname == "manual":
                pack_lines.append(f"• <b>Manual / Single Stickers</b> ({cnt}) — <code>/delpack manual</code>")
            else:
                pack_lines.append(
                    f'• <a href="https://t.me/addstickers/{esc(pname)}">{esc(pname)}</a> ({cnt}) — <code>/delpack {esc(pname)}</code>'
                )
    else:
        pack_lines = ["<i>No curated stickers saved yet. Tap Import Pack or Add Sticker below.</i>"]

    text = (
        f"<b>{sc('KAI • Smart Sticker Bank')}</b>\n"
        f"──────────────────────\n"
        f"<b>{sc('Saved Stickers')}:</b> <code>{len(bank)}</code> · <b>{sc('Auto-Learn')}:</b> <code>{'ON' if auto_learn else 'OFF'}</code>\n"
        f"──────────────────────\n"
        f"<b>{sc('Saved Packs')}</b> (tap to preview):\n"
        + "\n".join(pack_lines)
        + "\n\n<i>Tip: Paste any <code>t.me/addstickers/...</code> link directly in DM or tap Import Pack below.</i>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Import Sticker Pack"), callback_data="own:sb_import_pack", style="success"),
                styled_btn(sc("Add Single Sticker"), callback_data="own:sb_add_single", style="primary"),
            ],
            [
                styled_btn(
                    sc(f"Auto-Learn: {'ON' if auto_learn else 'OFF'}"),
                    callback_data="own:sb_toggle_auto",
                    style="success" if auto_learn else None,
                ),
                styled_btn(sc("Mood Buckets"), callback_data="own:mood_menu"),
            ],
            [
                styled_btn(sc("Clear Auto-Learned"), callback_data="own:sb_clear_auto", style="danger"),
                styled_btn(sc("Clear All"), callback_data="own:sb_clear_all", style="danger"),
            ],
            [styled_btn(sc("Back"), callback_data="own:back")],
        ]
    )
    return text, kb


async def owner_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Strictly Owner/Sudo stealth command: completely silent for non-authorized users."""
    user = update.effective_user
    if not user or not db.is_sudo(user.id):
        return  # Stealth: zero response for unauthorized users
    await update.effective_message.reply_text(
        _owner_header(),
        parse_mode=ParseMode.HTML,
        reply_markup=_owner_keyboard(),
    )


async def owner_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user or not db.is_sudo(user.id):
        if query:
            await query.answer()
        return

    await query.answer()
    action = query.data.split(":", 1)[1]

    if action == "close":
        _OWNER_INPUT_STATE.pop(user.id, None)
        try:
            await query.message.delete()
        except TelegramError:
            pass
        return

    if action == "sticker_bank":
        txt, kb = _sticker_bank_view()
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if action == "sb_toggle_auto":
        db.set_auto_learn_stickers(not db.get_auto_learn_stickers())
        txt, kb = _sticker_bank_view()
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if action == "sb_clear_auto":
        removed = db.clear_smart_stickers(source_only="auto")
        await query.answer(f"Cleared {removed} auto-learned stickers.", show_alert=True)
        txt, kb = _sticker_bank_view()
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if action == "sb_clear_all":
        removed = db.clear_smart_stickers(source_only=None)
        await query.answer(f"Cleared all {removed} stickers from bank.", show_alert=True)
        txt, kb = _sticker_bank_view()
        await safe_edit_msg(query.message, txt, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if action == "sb_import_pack":
        _OWNER_INPUT_STATE[user.id] = "sb_import_pack"
        await query.message.reply_text(
            "Send <b>any sticker from the pack</b> OR paste the pack link/name (e.g. <code>https://t.me/addstickers/PackName</code>).\n"
            "KAI will inspect up to 25 stickers with Vision and save ONLY clean stickers matching KAI's personality.\n\n"
            "<i>Send /cancel to abort.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "sb_add_single":
        _OWNER_INPUT_STATE[user.id] = "sb_add_single"
        await query.message.reply_text(
            "Send a single Telegram Sticker to Vision-tag and save directly into KAI's Sticker Bank.\n\n"
            "<i>Send /cancel to abort.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "mood_menu":
        moods = [
            ("hype", "Hype"), ("roast", "Roast"),
            ("shocked", "Shocked"), ("study_grind", "Study Grind"),
            ("chill_ok", "Chill OK"), ("laugh", "Laugh"),
        ]
        lines = [f"• <b>{label}:</b> {len(db.get_media_pool(f'stickers_{k}'))} stickers" for k, label in moods]
        kb = InlineKeyboardMarkup([
            [styled_btn(sc("Add Hype"), callback_data="own:mood_add:hype", style="success"), styled_btn(sc("Add Roast"), callback_data="own:mood_add:roast", style="danger")],
            [styled_btn(sc("Add Shocked"), callback_data="own:mood_add:shocked", style="primary"), styled_btn(sc("Add Study Grind"), callback_data="own:mood_add:study_grind", style="primary")],
            [styled_btn(sc("Add Chill OK"), callback_data="own:mood_add:chill_ok"), styled_btn(sc("Add Laugh"), callback_data="own:mood_add:laugh")],
            [styled_btn(sc("Back"), callback_data="own:back")],
        ])
        await safe_edit_msg(query.message, 
            f"<b>{sc('MOOD STICKER BUCKETS')}</b>\n──────────────────────\n" + "\n".join(lines) + "\n\n<i>Tap a mood below and send a sticker to tag it directly.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "back":
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action.startswith("mood_add:"):
        mood_key = action.split(":", 1)[1]
        _OWNER_INPUT_STATE[user.id] = f"mood_add:{mood_key}"
        await query.message.reply_text(
            f"Send a Telegram Sticker to add to the <b>{mood_key.upper()}</b> mood bucket.\n\n<i>Send /cancel to abort.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "live_check":
        await safe_edit_msg(query.message, f"<code>{sc('Testing Gemini, Groq, MongoDB & Logger...')}</code>", parse_mode=ParseMode.HTML)
        ai_res = await check_ai_providers()
        ai_lines = "\n".join(f"• <b>{esc(k)}:</b> <code>{esc(v)}</code>" for k, v in ai_res.items())
        mem_status = "MongoDB Cloud ✅" if db.mongo.enabled else "SQLite Local ⚠️ (DNS/URI check)"
        log_id = db.get_logger_id()
        log_status = "OFF"
        if log_id:
            try:
                await context.bot.send_chat_action(chat_id=log_id, action="typing")
                log_status = f"OK ✅ ({log_id})"
            except Exception as exc:
                log_status = f"FAIL ❌ ({str(exc)[:60]})"
        stats = db.get_bot_stats()
        qc = engine.get_counts()
        text = (
            f"<b>{sc('KAI • LIVE SYSTEM STATUS')}</b>\n"
            f"──────────────────────\n"
            f"{ai_lines}\n"
            f"• <b>Memory Engine:</b> {mem_status}\n"
            f"• <b>Logger Group:</b> <code>{esc(log_status)}</code>\n"
            f"• <b>Questions:</b> <b>{qc['Total']}</b> (Bio {qc.get('Biology',0)} | Chem {qc.get('Chemistry',0)} | Phy {qc.get('Physics',0)} | Maths {qc.get('Mathematics',0)})\n"
            f"• <b>Users / Groups:</b> {stats['users']} / {stats['chats']} (Auto ON: {stats['auto_chats']})"
        )
        await safe_edit_msg(query.message, text, parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "logger_menu":
        log_id = db.get_logger_id()
        has_pic = "SET ✅" if db.get_setting("logger_pic", "") else "Not Set"
        kb = InlineKeyboardMarkup(
            [
                [
                    styled_btn(sc("Set Logger ID"), callback_data="own:set_logger", style="primary"),
                    styled_btn(sc("Clear ID"), callback_data="own:clear_logger", style="danger"),
                ],
                [
                    styled_btn(sc("Set Logger Pic"), callback_data="own:set_logger_pic", style="primary"),
                    styled_btn(sc("Clear Pic"), callback_data="own:clear_logger_pic", style="danger"),
                ],
                [styled_btn(sc("Send Test Log"), callback_data="own:test_log", style="success")],
                [styled_btn(sc("Back to Owner Panel"), callback_data="own:back_home")],
            ]
        )
        await safe_edit_msg(query.message, 
            f"<b>{sc('KAI • LOGGER SETTINGS')}</b>\n"
            f"──────────────────────\n"
            f"• <b>Logger Group ID:</b> <code>{log_id or 'OFF'}</code>\n"
            f"• <b>Logger Pic:</b> {has_pic}\n\n"
            f"<i>Sends Startup, New Group, Mock Test & Error logs automatically.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "clear_logger":
        db.set_setting("logger_id", "0")
        await query.answer("Logger ID cleared.", show_alert=True)
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "clear_logger_pic":
        db.delete_setting("logger_pic")
        await query.answer("Logger Pic cleared.", show_alert=True)
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "test_log":
        ok = await send_log(context.bot, "TEST LOG", f"• <b>Triggered by:</b> Owner (<code>{user.id}</code>)\n• <b>Status:</b> Logger working perfectly ✅")
        await query.answer("Test log sent! ✅" if ok else "Failed — check Logger ID & bot admin rights ❌", show_alert=True)
        return

    if action == "back_home":
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "set_start_sticker":
        _OWNER_INPUT_STATE[user.id] = "set_start_sticker"
        await query.message.reply_text(
            "Send ANY <b>Telegram Sticker</b> (static/animated/video) right now — KAI will play it as the intro animation on every <code>/start</code> (or /cancel):",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "clear_start_sticker":
        db.set_setting("start_sticker", "")
        await query.answer("Start Sticker cleared!", show_alert=True)
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "set_logger_pic":
        _OWNER_INPUT_STATE[user.id] = "set_logger_pic"
        await query.message.reply_text("Send a Photo to set as the <b>Logger Pic</b> (or /cancel to abort):", parse_mode=ParseMode.HTML)
        return

    if action == "stats":
        stats = db.get_bot_stats()
        qc = engine.get_counts()
        text = (
            f"<b>{sc('SYSTEM TELEMETRY')}</b>\n"
            f"──────────────────────\n"
            f"• Total Aspirants: <b>{stats['users']}</b>\n"
            f"• Registered Groups: <b>{stats['chats']}</b> (Auto Active: <b>{stats['auto_chats']}</b>)\n"
            f"• Polls Dispatched: <b>{stats['polls']}</b>\n"
            f"• Poll Responses: <b>{stats['answers']}</b>\n"
            f"• Mock Tests Completed: <b>{stats['mocks']}</b>\n"
            f"• Question Bank: <b>{qc['Total']}</b> (Custom: <b>{stats['custom_questions']}</b>)\n"
            f"• Reaction Pools: +1 Stickers/GIFs ({len(db.get_media_pool('stickers_right')) + len(db.get_media_pool('gifs_right'))}) | "
            f"-1 ({len(db.get_media_pool('stickers_wrong')) + len(db.get_media_pool('gifs_wrong'))})"
        )
        await safe_edit_msg(query.message, text, parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "toggle_maint":
        db.set_setting("maintenance", "0" if db.is_maintenance() else "1")
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "clear_fsub":
        db.set_setting("force_sub", "OFF")
        await safe_edit_msg(query.message, _owner_header(), parse_mode=ParseMode.HTML, reply_markup=_owner_keyboard())
        return

    if action == "sudo_list":
        lines = "\n".join(f"• <code>{uid}</code>" for uid in db.list_sudos()) or "None"
        await safe_edit_msg(query.message, 
            f"<b>{sc('SUDO ADMINISTRATORS')}</b>\n{lines}\n\n"
            f"Manage via <code>/addsudo USER_ID</code> and <code>/delsudo USER_ID</code>.",
            parse_mode=ParseMode.HTML,
            reply_markup=_owner_keyboard(),
        )
        return

    if action == "import_help":
        await safe_edit_msg(query.message, 
            f"<b>{sc('QUIZ PACK UPLOAD')}</b>\n\n"
            "Send any <code>.json</code> or <code>.jsonl</code> dataset file in DM with caption "
            "<code>/import</code> to merge questions live into KAI.\n\n"
            "For the 20,195 PYQ archive, run <code>python3 scripts/import_neural_arun.py</code> on host.",
            parse_mode=ParseMode.HTML,
            reply_markup=_owner_keyboard(),
        )
        return

    if action == "backup_db":
        if config.DB_PATH.exists():
            await query.message.reply_document(
                document=config.DB_PATH.open("rb"),
                filename="kai_database_backup.db",
                caption="Live SQLite Database Backup",
            )
        return

    prompts = {
        "set_fsub": "Send 1 or more Force-Sub channels separated by comma (e.g. <code>@EGOxCORE, @studieszonex</code>):",
        "set_start_pic": "Send Start Photo or direct image URL (type <code>none</code> to clear):",
        "set_ping_pic": "Send Ping Photo or direct image URL (type <code>none</code> to clear):",
        "set_welcome_pic": "Send GC Entry / Welcome Photo or URL shown when KAI is added to a group (type <code>none</code> to clear):",
        "set_logger": "Send Logger Group/Channel numeric ID (e.g. <code>-1001234567890</code>):",
        "add_media_right": "Send a Telegram Sticker or GIF to add to the <b>+4 Correct</b> reaction pool:",
        "add_media_wrong": "Send a Telegram Sticker or GIF to add to the <b>-1 Wrong</b> reaction pool:",
        "bcast_users": "Send the message you want to broadcast to all registered users:",
        "bcast_chats": "Send the message you want to broadcast to all registered groups:",
    }
    if action in prompts:
        _OWNER_INPUT_STATE[user.id] = action
        await query.message.reply_text(
            prompts[action] + "\n\n<i>Send /cancel to abort.</i>",
            parse_mode=ParseMode.HTML,
        )


async def handle_owner_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg or user.id not in _OWNER_INPUT_STATE:
        return False

    if msg.text and msg.text.strip().lower() == "/cancel":
        _OWNER_INPUT_STATE.pop(user.id, None)
        await msg.reply_text("Action cancelled.")
        return True

    action = _OWNER_INPUT_STATE.pop(user.id)
    text = (msg.text or "").strip()

    if action == "sb_import_pack":
        pack_ref = msg.sticker.set_name if (msg.sticker and msg.sticker.set_name) else text
        if not pack_ref:
            await msg.reply_text("Send a sticker that belongs to a pack, or paste a valid pack name/link.")
            return True
        wait = await msg.reply_text(f"Inspecting stickers in <code>{esc(pack_ref)}</code> with Vision...", parse_mode=ParseMode.HTML)
        try:
            saved, scanned, skipped = await import_sticker_pack(context.bot, pack_ref, max_stickers=30)
            await wait.edit_text(
                f"<b>Pack Curated</b>\n"
                f"• Saved for KAI: <b>{saved}</b> / {scanned}\n"
                f"• Skipped (junk/duplicate/off-vibe): <b>{skipped}</b>\n"
                f"• Total Sticker Bank: <b>{len(db.get_sticker_bank())}</b>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            await wait.edit_text(f"Pack import failed: <code>{esc(str(exc)[:180])}</code>", parse_mode=ParseMode.HTML)
        return True

    if action == "sb_add_single":
        if not msg.sticker:
            await msg.reply_text("Please send a valid Telegram Sticker.")
            return True
        ok, desc = await learn_single_sticker(context.bot, msg.sticker, source="manual", force_save=True)
        if ok:
            await msg.reply_text(
                f"Sticker saved to KAI Bank (total: <b>{len(db.get_sticker_bank())}</b>).\n<i>Tag: {esc(desc)}</i>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await msg.reply_text(f"Not saved: <code>{esc(desc)}</code>", parse_mode=ParseMode.HTML)
        return True

    if action == "set_fsub":
        db.set_setting("force_sub", text)
        await msg.reply_text(f"Force-Sub channel updated: <code>{esc(text)}</code>", parse_mode=ParseMode.HTML)
        return True

    if action == "set_start_sticker":
        if not msg.sticker:
            await msg.reply_text("Please send a Telegram Sticker (not text/photo). Try again or /cancel.")
            return True
        _OWNER_INPUT_STATE.pop(user.id, None)
        db.set_setting("start_sticker", msg.sticker.file_id)
        await msg.reply_text("Start Sticker saved! Har <code>/start</code> pe ab ye intro sticker play hoga.", parse_mode=ParseMode.HTML)
        return True

    if action in ("set_start_pic", "set_ping_pic", "set_welcome_pic"):
        key = {"set_start_pic": "start_media", "set_ping_pic": "ping_media", "set_welcome_pic": "welcome_media"}[action]
        if text.lower() == "none":
            db.delete_setting(key)
            await msg.reply_text(f"{key} cleared.")
        elif msg.photo:
            db.set_setting(key, msg.photo[-1].file_id)
            await msg.reply_text(f"{key} updated (Telegram photo saved).")
        else:
            db.set_setting(key, text)
            await msg.reply_text(f"{key} updated.")
        return True

    if action == "set_logger_pic":
        if msg.photo:
            db.set_setting("logger_pic", msg.photo[-1].file_id)
            await msg.reply_text("Logger Pic saved! ✅", parse_mode=ParseMode.HTML)
        else:
            await msg.reply_text("Please send a valid photo.")
        _OWNER_INPUT_STATE.pop(user.id, None)
        return True

    if action == "set_logger":
        db.set_setting("logger_id", text)
        await msg.reply_text(f"Logger ID set: <code>{esc(text)}</code>", parse_mode=ParseMode.HTML)
        return True

    if action.startswith("mood_add:"):
        mood_key = action.split(":", 1)[1]
        if msg.sticker:
            cnt = db.add_media_to_pool(f"stickers_{mood_key}", msg.sticker.file_id)
            await msg.reply_text(f"Sticker added to <b>{mood_key.upper()}</b> mood bucket (total: {cnt}).", parse_mode=ParseMode.HTML)
        else:
            await msg.reply_text("Please send a valid Telegram Sticker.")
        return True

    if action in ("add_media_right", "add_media_wrong"):
        suffix = "right" if action == "add_media_right" else "wrong"
        if msg.sticker:
            cnt = db.add_media_to_pool(f"stickers_{suffix}", msg.sticker.file_id)
            await msg.reply_text(f"Sticker added to {suffix.upper()} pool (total: {cnt}).")
        elif msg.animation:
            cnt = db.add_media_to_pool(f"gifs_{suffix}", msg.animation.file_id)
            await msg.reply_text(f"GIF added to {suffix.upper()} pool (total: {cnt}).")
        else:
            await msg.reply_text("Please send a valid Telegram Sticker or GIF.")
        return True

    if action in ("bcast_users", "bcast_chats"):
        targets = db.get_all_user_ids() if action == "bcast_users" else db.get_all_chat_ids()
        status_msg = await msg.reply_text(f"Broadcasting to {len(targets)} targets...")
        sent = 0
        failed = 0
        for tid in targets:
            try:
                await msg.copy(chat_id=tid)
                sent += 1
            except (Forbidden, TelegramError):
                failed += 1
            await asyncio.sleep(0.05)
        await status_msg.edit_text(
            f"<b>Broadcast Complete</b>\nDelivered: <b>{sent}</b> | Failed: <b>{failed}</b>",
            parse_mode=ParseMode.HTML,
        )
        return True

    return False


async def add_sudo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.id not in config.OWNER_IDS:
        return  # Stealth
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: <code>/addsudo USER_ID</code>", parse_mode=ParseMode.HTML)
        return
    uid = int(context.args[0])
    db.add_sudo(uid)
    await update.effective_message.reply_text(f"Added <code>{uid}</code> as Sudo Admin.", parse_mode=ParseMode.HTML)


async def del_sudo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.id not in config.OWNER_IDS:
        return  # Stealth
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: <code>/delsudo USER_ID</code>", parse_mode=ParseMode.HTML)
        return
    uid = int(context.args[0])
    db.remove_sudo(uid)
    await update.effective_message.reply_text(f"Removed <code>{uid}</code> from Sudo Admins.", parse_mode=ParseMode.HTML)


async def import_dataset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg or not msg.document or not db.is_sudo(user.id):
        return
    caption = (msg.caption or "").strip().lower()
    if not caption.startswith("/import"):
        return
    fname = msg.document.file_name or "upload.json"
    if not fname.lower().endswith((".json", ".jsonl")):
        await msg.reply_text("Only .json and .jsonl dataset files are supported.")
        return

    wait = await msg.reply_text("Importing quiz pack...")
    tg_file = await msg.document.get_file()
    raw_bytes = await tg_file.download_as_bytearray()
    try:
        count = engine.import_payload(raw_bytes.decode("utf-8"), filename=fname, added_by=user.id)
        qc = engine.get_counts()
        await wait.edit_text(
            f"<b>Import Complete</b>\n"
            f"Processed: <b>{count}</b> questions from <code>{esc(fname)}</code>\n"
            f"Total Bank Size: <b>{qc['Total']}</b>",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        await wait.edit_text(f"Import failed: <code>{esc(str(exc))}</code>", parse_mode=ParseMode.HTML)


async def addpack_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only stealth command: /addpack <pack_name_or_link> or reply to a sticker."""
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg or not db.is_sudo(user.id):
        return
    pack_ref = ""
    if msg.reply_to_message and msg.reply_to_message.sticker and msg.reply_to_message.sticker.set_name:
        pack_ref = msg.reply_to_message.sticker.set_name
    elif context.args:
        pack_ref = context.args[0].strip()
    if not pack_ref:
        await msg.reply_text("Usage: Reply to any sticker with <code>/addpack</code> or run <code>/addpack pack_name</code>.", parse_mode=ParseMode.HTML)
        return
    wait = await msg.reply_text(f"Inspecting <code>{esc(pack_ref)}</code> with Vision...", parse_mode=ParseMode.HTML)
    try:
        saved, scanned, skipped = await import_sticker_pack(context.bot, pack_ref, max_stickers=30)
        await wait.edit_text(
            f"<b>Pack Curated</b>\n• Saved: <b>{saved}</b> / {scanned} (Skipped: {skipped})\n"
            f"• Total Bank: <b>{len(db.get_sticker_bank())}</b>",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        await wait.edit_text(f"Import failed: <code>{esc(str(exc)[:180])}</code>", parse_mode=ParseMode.HTML)


async def delpack_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only stealth command: /delpack <pack_name>"""
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg or not db.is_sudo(user.id):
        return
    if not context.args:
        await msg.reply_text("Usage: <code>/delpack pack_name</code>", parse_mode=ParseMode.HTML)
        return
    pname = context.args[0].strip()
    removed = db.delete_sticker_pack(pname)
    await msg.reply_text(f"Removed <b>{removed}</b> stickers from <code>{esc(pname)}</code>.", parse_mode=ParseMode.HTML)
