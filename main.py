"""KAI Unified Entry Point: Telegram Bot + Auto-Quiz Scheduler + FastAPI CBT WebApp (v3.0 KAI EDITION)."""

from __future__ import annotations

import logging
import threading

import uvicorn
from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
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
    del_sudo_cmd,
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
    chapter_cmd,
    dailytop_cmd,
    genquiz_cmd,
    help_cmd,
    jee_cmd,
    leaderboard_cmd,
    main_callback_router,
    mock_cmd,
    neet_cmd,
    photo_doubt_handler,
    ping_cmd,
    poll_answer_handler,
    profile_cmd,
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
        BotCommand("start", "Home & NEET/JEE track select"),
        BotCommand("quiz", "Quiz poll (or /quiz Chapter Name)"),
        BotCommand("neet", "NEET quiz poll"),
        BotCommand("jee", "JEE quiz poll"),
        BotCommand("pyq", "Real NTA PYQ poll"),
        BotCommand("mock", "Timed NTA mock test (+4/-1)"),
        BotCommand("ask", "Doubt solver (text/photo/voice/video)"),
        BotCommand("leaderboard", "Group NEET & JEE leaderboard"),
        BotCommand("dailytop", "Daily universal Top 50"),
        BotCommand("profile", "Your rank, streak & weak chapters"),
        BotCommand("report", "Download PDF performance report"),
        BotCommand("settings", "Group admin quiz & timer panel"),
        BotCommand("help", "All commands & guide"),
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


async def _sticker_or_gif_router(update: Update, context) -> None:
    if await handle_owner_input(update, context):
        return
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return
    from database import db
    from intent_router import can_send_sticker_reply, detect_sticker_mood, get_sticker_reply
    from roast_engine import send_mood_sticker

    db.touch_user_activity(user.id, chat.id)
    if chat.type in ("group", "supergroup"):
        cfg = db.get_chat(chat.id) or {}
        if not cfg.get("natural_chat_enabled", 1):
            return
        replied = msg.reply_to_message
        is_reply_to_bot = bool(replied and replied.from_user and replied.from_user.id == context.bot.id)
        if not is_reply_to_bot and not can_send_sticker_reply(chat.id, cooldown_sec=60):
            return

    emoji = msg.sticker.emoji if msg.sticker else None
    set_name = msg.sticker.set_name if msg.sticker else None
    mood = detect_sticker_mood(emoji)
    auto_del = (db.get_chat(chat.id) or {}).get("auto_delete_sec", 90) if chat.type in ("group", "supergroup") else 0

    sent = await send_mood_sticker(
        bot=context.bot,
        chat_id=chat.id,
        mood=mood,
        reply_to_message_id=msg.message_id,
        exclude_file_unique_id=(msg.sticker.file_unique_id if msg.sticker else None),
        force=False,
        cooldown_sec=50,
        auto_delete_sec=auto_del,
        fallback_set_name=set_name,
        match_emoji=emoji,
    )
    if not sent:
        try:
            await msg.reply_text(get_sticker_reply(emoji))
        except Exception:
            pass

def main() -> None:
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN missing! Copy .env.example to .env and set BOT_TOKEN.")

    _start_webapp_thread()

    application = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    # Core & Exam Track Commands
    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("help", help_cmd))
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

    # Stealth Owner Commands
    application.add_handler(CommandHandler("owner", owner_command))
    application.add_handler(CommandHandler("addsudo", add_sudo_cmd))
    application.add_handler(CommandHandler("delsudo", del_sudo_cmd))

    # Auto Group Setup Panel when added to any GC
    application.add_handler(ChatMemberHandler(bot_added_to_group_handler, ChatMemberHandler.MY_CHAT_MEMBER))

    # Callbacks
    application.add_handler(CallbackQueryHandler(owner_callback, pattern=r"^own:"))
    application.add_handler(CallbackQueryHandler(main_callback_router))

    # Live Poll Answer Tracking + Dynamic KAI Reactions
    application.add_handler(PollAnswerHandler(poll_answer_handler))

    # Multimodal & Media Routers (Photo Doubts, Voice Notes, Quiz Pack Import, Owner Sticker/GIF Input)
    application.add_handler(MessageHandler(filters.Document.ALL, import_dataset_handler))
    application.add_handler(MessageHandler(filters.PHOTO, photo_doubt_handler))
    application.add_handler(MessageHandler(filters.VOICE, voice_doubt_handler))
    application.add_handler(MessageHandler(filters.VIDEO, video_doubt_handler))
    application.add_handler(MessageHandler(filters.Sticker.ALL | filters.ANIMATION, _sticker_or_gif_router))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_router))

    logger.info("Starting %s polling...", config.BOT_NAME)
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
