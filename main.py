"""KAI Unified Entry Point: Telegram Bot + Auto-Quiz Scheduler + FastAPI CBT WebApp (v3.0 KAI EDITION)."""

from __future__ import annotations

import asyncio
import logging
import threading

import uvicorn
from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    Defaults,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    PollAnswerHandler,
    filters,
)

import config
from auto_quiz import AutoQuizScheduler
from owner_panel import (
    add_sudo_cmd,
    addpack_cmd,
    del_sudo_cmd,
    delpack_cmd,
    handle_owner_input,
    import_dataset_handler,
    owner_callback,
    owner_command,
)
from question_engine import engine
from quiz_handlers import (
    ask_cmd,
    autodelete_cmd,
    autoquiz_cmd,
    bookmarks_cmd,
    bot_added_to_group_handler,
    group_join_request_handler,
    group_member_change_handler,
    chapter_cmd,
    dailytop_cmd,
    genquiz_cmd,
    exams_cmd,
    formula_cmd,
    revision_cmd,
    timetable_cmd,
    help_cmd,
    import_cmd,
    jee_cmd,
    leaderboard_cmd,
    main_callback_router,
    mock_cmd,
    neet_cmd,
    pdf_doubt_handler,
    photo_doubt_handler,
    ping_cmd,
    poll_answer_handler,
    checknews_cmd,
    profile_cmd,
    refer_cmd,
    vault_cmd,
    pyq_cmd,
    quiz_cmd,
    report_cmd,
    roast_cmd,
    settings_cmd,
    start_cmd,
    stopquiz_cmd,
    text_message_router,
    video_doubt_handler,
    voice_doubt_handler,
    yt_cmd,
)
from webapp import app as fastapi_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("kai-bot")


def _start_webapp_thread() -> None:
    def _run() -> None:
        uvicorn.run(fastapi_app, host=config.HOST, port=config.PORT, log_level="warning")

    threading.Thread(target=_run, name="kai-webapp", daemon=True).start()
    logger.info("KAI CBT WebApp started on http://%s:%s", config.HOST, config.PORT)


async def _post_init(application: Application) -> None:
    scheduler = AutoQuizScheduler(application.bot)
    scheduler.start()
    application.bot_data["auto_scheduler"] = scheduler
    counts = engine.get_counts()
    public_cmds = [
        BotCommand("start", "Home & NEET/JEE study hub"),
        BotCommand("quiz", "Instant quiz poll (or /quiz Chapter)"),
        BotCommand("neet", "NEET quiz poll"),
        BotCommand("jee", "JEE quiz poll"),
        BotCommand("pyq", "Real NTA PYQ poll"),
        BotCommand("mock", "Timed NTA mock test (+4/-1)"),
        BotCommand("ask", "AI doubt solver (text/photo/PDF/voice)"),
        BotCommand("formula", "Chapter formula & NCERT trap sheet"),
        BotCommand("revision", "5-min rapid revision sniper"),
        BotCommand("timetable", "Personalized NEET/JEE timetable"),
        BotCommand("exams", "Live NEET & JEE countdown radar"),
        BotCommand("leaderboard", "Group NEET & JEE leaderboard"),
        BotCommand("dailytop", "Daily universal Top 50"),
        BotCommand("profile", "Your rank, streak & weak chapters"),
        BotCommand("refer", "Invite friends & unlock squad badges"),
        BotCommand("report", "Download PDF performance report"),
        BotCommand("settings", "Group admin quiz & timer panel"),
        BotCommand("help", "Interactive command directory"),
    ]
    try:
        await application.bot.set_my_commands(public_cmds)
    except Exception as exc:
        logger.warning("set_my_commands skipped: %s", exc)
    logger.info("KAI ready! Loaded %s questions: %s", counts["Total"], counts)
    from logger_utils import send_log
    from database import db
    await send_log(
        application.bot,
        "BOT STARTED",
        f"• <b>Bot:</b> @{application.bot.username}\n"
        f"• <b>Memory:</b> {'MongoDB Cloud' if db.mongo.enabled else 'SQLite Local'}\n"
        f"• <b>Questions:</b> {counts['Total']} (Bio {counts.get('Biology',0)} | Chem {counts.get('Chemistry',0)} | Phy {counts.get('Physics',0)} | Maths {counts.get('Mathematics',0)})\n"
        f"• <b>Models:</b> <code>{config.GEMINI_MODEL}</code> → <code>{config.GROQ_MODEL}</code>",
    )


async def _post_shutdown(application: Application) -> None:
    scheduler: AutoQuizScheduler | None = application.bot_data.get("auto_scheduler")
    if scheduler:
        scheduler.stop()


def _webm_to_grid_jpeg(webm_bytes: bytes) -> bytes | None:
    """Convert animated .webm video sticker/GIF into a 2x2 motion grid JPEG if ffmpeg is installed."""
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    if not shutil.which("ffmpeg") or not webm_bytes:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            in_path = Path(tmp) / "st.webm"
            out_path = Path(tmp) / "grid.jpg"
            in_path.write_bytes(webm_bytes)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", str(in_path),
                    "-vf", "select='not(mod(n\,5))',scale=160:160,tile=2x2",
                    "-frames:v", "1", "-q:v", "5", str(out_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
            if out_path.exists() and out_path.stat().st_size > 0:
                return out_path.read_bytes()
    except Exception:
        pass
    return None


async def _fetch_sticker_or_gif_bytes(bot, msg) -> tuple[bytes | None, str]:
    """OLIVIA-style sticker/GIF visual frame fetcher (static webp, webm 2x2 grid, or thumbnail)."""
    try:
        if msg.sticker:
            st = msg.sticker
            is_video = bool(getattr(st, "is_video", False))
            is_anim = bool(getattr(st, "is_animated", False))
            if is_video:
                tg_file = await bot.get_file(st.file_id)
                raw = bytes(await tg_file.download_as_bytearray())
                grid = _webm_to_grid_jpeg(raw)
                if grid:
                    return grid, "image/jpeg"
            if not is_anim and not is_video:
                tg_file = await bot.get_file(st.file_id)
                raw = bytes(await tg_file.download_as_bytearray())
                return raw, "image/webp"
            if getattr(st, "thumbnail", None):
                tg_file = await bot.get_file(st.thumbnail.file_id)
                raw = bytes(await tg_file.download_as_bytearray())
                return raw, "image/jpeg"
        elif msg.animation:
            anim = msg.animation
            if getattr(anim, "thumbnail", None):
                tg_file = await bot.get_file(anim.thumbnail.file_id)
                raw = bytes(await tg_file.download_as_bytearray())
                return raw, "image/jpeg"
    except Exception as exc:
        logger.debug("Sticker/GIF visual fetch failed: %s", exc)
    return None, "image/webp"


async def _sticker_or_gif_router(update: Update, context) -> None:
    if await handle_owner_input(update, context):
        return
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user or user.is_bot:
        return
    from telegram.constants import ChatAction, ParseMode
    from ai_engine import reply_to_sticker_with_vision
    from database import db
    from intent_router import get_sticker_reply
    from logger_utils import send_error_log
    from ui_helpers import md_to_tg_html

    try:
        db.touch_user_activity(user.id, chat.id)
        is_group = chat.type in ("group", "supergroup")
        if is_group:
            replied = msg.reply_to_message
            is_reply_to_bot = bool(replied and replied.from_user and replied.from_user.id == context.bot.id)
            from quiz_handlers import LAST_KAI_INTERACTION
            import time as _t
            recent_convo = (_t.monotonic() - LAST_KAI_INTERACTION.get((chat.id, user.id), 0.0)) < 90.0
            if not (is_reply_to_bot or recent_convo):
                return

        try:
            await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)
        except Exception:
            pass

        if msg.sticker and db.get_auto_learn_stickers():
            from sticker_brain import learn_single_sticker
            asyncio.create_task(learn_single_sticker(context.bot, msg.sticker, source="auto", force_save=False))

        emoji = msg.sticker.emoji if msg.sticker else None
        set_name = msg.sticker.set_name if msg.sticker else None
        media_bytes, mime = await _fetch_sticker_or_gif_bytes(context.bot, msg)

        db.upsert_user(user.id, user.username or "", user.full_name)
        mem = db.get_student_memory_context(user.id)
        reply_text = ""
        try:
            reply_text = await asyncio.wait_for(
                reply_to_sticker_with_vision(
                    sticker_bytes=media_bytes,
                    mime=mime,
                    emoji=emoji,
                    set_name=set_name,
                    student_mem=mem,
                    user_id=user.id,
                    is_group=is_group,
                    is_gif=bool(msg.animation and not msg.sticker),
                ),
                timeout=25.0,
            ) or ""
        except asyncio.TimeoutError:
            logger.info("Sticker AI reply timed out (25s) — using crisp fallback")
        except Exception as ai_exc:
            logger.warning("Sticker AI reply failed: %s", ai_exc)
            asyncio.create_task(send_error_log(context.bot, "sticker_ai_reply", ai_exc, chat_id=chat.id, user_id=user.id))

        if not reply_text.strip():
            reply_text = get_sticker_reply(emoji)

        from quiz_handlers import LAST_KAI_INTERACTION
        import time as _t
        LAST_KAI_INTERACTION[(chat.id, user.id)] = _t.monotonic()
        db.append_student_chat(user.id, "user", f"[Sent {'GIF' if msg.animation and not msg.sticker else 'sticker'} {emoji or ''}]".strip())
        db.append_student_chat(user.id, "kai", reply_text)

        try:
            await msg.reply_text(md_to_tg_html(reply_text[:1000]), parse_mode=ParseMode.HTML)
        except Exception:
            await msg.reply_text(reply_text[:1000])

        # Naturally send a matching sticker back asynchronously (never blocks next message)
        if db.get_sticker_bank():
            async def _send_sticker_back() -> None:
                from sticker_brain import pick_smart_sticker
                try:
                    fid = await pick_smart_sticker(
                        chat.id,
                        f"[User sent sticker {emoji or ''}]",
                        reply_text,
                        cooldown_sec=25,
                        prefer_send=True,
                        exclude_file_id=(msg.sticker.file_id if msg.sticker else None),
                        exclude_file_unique_id=(msg.sticker.file_unique_id if msg.sticker else None),
                    )
                    if fid:
                        try:
                            await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.CHOOSE_STICKER)
                            await asyncio.sleep(0.65)
                        except Exception:
                            pass
                        await msg.reply_sticker(sticker=fid)
                except Exception as st_exc:
                    logger.debug("Sticker-back send skipped: %s", st_exc)
            asyncio.create_task(_send_sticker_back())
    except Exception as exc:
        logger.exception("Unhandled error in _sticker_or_gif_router")
        await send_error_log(context.bot, "_sticker_or_gif_router", exc, chat_id=chat.id, user_id=user.id)


_BENIGN_TG_ERRORS = (
    "message to be replied not found",
    "message is not modified",
    "message to edit not found",
    "message can't be deleted",
    "query is too old",
    "bot was blocked by the user",
    "bot was kicked",
    "user is deactivated",
    "not enough rights to send",
    "have no rights to send a message",
    "chat not found",
)


async def _global_error_handler(update: object, context) -> None:
    """Catch ANY unhandled exception across KAI and report it cleanly to Logger Group / Owner DM."""
    exc = getattr(context, "error", None)
    if not exc:
        return
    err_low = str(exc).lower()
    if any(tok in err_low for tok in _BENIGN_TG_ERRORS):
        logger.debug("Ignored benign Telegram error: %s", exc)
        return
    logger.error("Unhandled Telegram exception: %s", exc, exc_info=exc)
    chat_id = None
    user_id = None
    if isinstance(update, Update):
        if update.effective_chat:
            chat_id = update.effective_chat.id
        if update.effective_user:
            user_id = update.effective_user.id
    try:
        from logger_utils import send_error_log
        await send_error_log(context.bot, "global_error_handler", exc, chat_id=chat_id, user_id=user_id)
    except Exception:
        pass


async def _daily_exam_pulse_job(context) -> None:
    """Daily NEET/JEE Countdown + Egoist KAI Motivation drop for active auto-quiz study groups."""
    from ai_engine import generate_daily_exam_pulse
    from database import db
    from telegram.constants import ParseMode
    from ui_helpers import md_to_tg_html

    try:
        chats = db.get_auto_enabled_chats()
        if not chats:
            return
        msg_text = await generate_daily_exam_pulse()
        if not msg_text:
            return
        html_msg = md_to_tg_html(msg_text[:1200])
        for cfg in chats:
            cid = cfg.get("chat_id")
            if not cid:
                continue
            try:
                await context.bot.send_message(chat_id=cid, text=html_msg, parse_mode=ParseMode.HTML)
                await asyncio.sleep(0.5)
            except Exception:
                continue
    except Exception as exc:
        logger.warning("Daily exam pulse failed: %s", exc)




async def _neet_jee_news_radar_job(context) -> None:
    """Auto-check official NEET/JEE/NTA news every 2h -> Auto-Pin in GCs + Auto-DM students."""
    from news_radar import check_and_broadcast_news
    try:
        g_cnt, u_cnt, headline = await check_and_broadcast_news(context.bot, force_latest=False)
        if headline:
            logger.info("News Radar sent '%s' -> %d GCs, %d DMs", headline[:60], g_cnt, u_cnt)
    except Exception as exc:
        logger.warning("News Radar job error: %s", exc)


def main() -> None:
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN missing! Copy .env.example to .env and set BOT_TOKEN.")

    _start_webapp_thread()

    application = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .defaults(Defaults(allow_sending_without_reply=True))
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    # Core & Exam Track Commands
    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("exams", exams_cmd))
    application.add_handler(CommandHandler("formula", formula_cmd))
    application.add_handler(CommandHandler("timetable", timetable_cmd))
    application.add_handler(CommandHandler("revision", revision_cmd))
    application.add_handler(CommandHandler("ping", ping_cmd))
    application.add_handler(CommandHandler("neet", neet_cmd))
    application.add_handler(CommandHandler("jee", jee_cmd))
    application.add_handler(CommandHandler("quiz", quiz_cmd))
    application.add_handler(CommandHandler("pyq", pyq_cmd))
    application.add_handler(CommandHandler("mock", mock_cmd))
    application.add_handler(CommandHandler("chapter", chapter_cmd))
    application.add_handler(CommandHandler("report", report_cmd))
    application.add_handler(CommandHandler("settings", settings_cmd))
    application.add_handler(CommandHandler("autoquiz", autoquiz_cmd))
    application.add_handler(CommandHandler("stopquiz", stopquiz_cmd))
    application.add_handler(CommandHandler("roast", roast_cmd))
    application.add_handler(CommandHandler("autodelete", autodelete_cmd))
    application.add_handler(CommandHandler("ask", ask_cmd))
    application.add_handler(CommandHandler("yt", yt_cmd))
    application.add_handler(CommandHandler("genquiz", genquiz_cmd))
    application.add_handler(CommandHandler("profile", profile_cmd))
    application.add_handler(CommandHandler("leaderboard", leaderboard_cmd))
    application.add_handler(CommandHandler("dailytop", dailytop_cmd))
    application.add_handler(CommandHandler("bookmarks", bookmarks_cmd))
    application.add_handler(CommandHandler("refer", refer_cmd))
    application.add_handler(CommandHandler("vault", vault_cmd))
    application.add_handler(CommandHandler("import", import_cmd))
    application.add_handler(CommandHandler("checknews", checknews_cmd))

    # Stealth Owner Commands
    application.add_handler(CommandHandler("owner", owner_command))
    application.add_handler(CommandHandler("addsudo", add_sudo_cmd))
    application.add_handler(CommandHandler("delsudo", del_sudo_cmd))
    application.add_handler(CommandHandler("addpack", addpack_cmd))
    application.add_handler(CommandHandler("delpack", delpack_cmd))

    # Auto Group Setup Panel when added to any GC
    application.add_handler(ChatMemberHandler(bot_added_to_group_handler, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(ChatJoinRequestHandler(group_join_request_handler))
    application.add_handler(ChatMemberHandler(group_member_change_handler, ChatMemberHandler.CHAT_MEMBER))

    # Callbacks
    application.add_handler(CallbackQueryHandler(owner_callback, pattern=r"^own:"))
    application.add_handler(CallbackQueryHandler(main_callback_router))

    # Live Poll Answer Tracking + Dynamic KAI Reactions
    application.add_handler(PollAnswerHandler(poll_answer_handler))

    # Multimodal & Media Routers (Photo Doubts, Voice Notes, Quiz Pack Import, Owner Sticker/GIF Input)
    async def _document_router(update: Update, context) -> None:
        msg = update.effective_message
        if msg and msg.document and (msg.caption or "").strip().lower().startswith("/import"):
            await import_dataset_handler(update, context)
            return
        await pdf_doubt_handler(update, context)

    application.add_handler(MessageHandler(filters.Document.ALL, _document_router))
    application.add_handler(MessageHandler(filters.PHOTO, photo_doubt_handler))
    application.add_handler(MessageHandler(filters.VOICE, voice_doubt_handler))
    application.add_handler(MessageHandler(filters.VIDEO, video_doubt_handler))
    application.add_handler(MessageHandler(filters.Sticker.ALL | filters.ANIMATION, _sticker_or_gif_router))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_router))

    logger.info("Starting %s polling...", config.BOT_NAME)
    application.add_error_handler(_global_error_handler)
    if application.job_queue:
        from datetime import time as _dtime, timezone as _tz, timedelta as _td
        application.job_queue.run_daily(_daily_exam_pulse_job, time=_dtime(hour=8, minute=30, tzinfo=_tz(_td(hours=5, minutes=30))), name="kai_daily_exam_pulse")
        application.job_queue.run_repeating(_neet_jee_news_radar_job, interval=7200, first=180, name="kai_news_radar")
    _allowed = list(dict.fromkeys(list(Update.ALL_TYPES) + [Update.CHAT_MEMBER, Update.CHAT_JOIN_REQUEST]))
    application.run_polling(allowed_updates=_allowed, drop_pending_updates=True)


if __name__ == "__main__":
    main()
