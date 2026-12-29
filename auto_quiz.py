"""KAI Auto-Quiz Scheduler with [1/25] Series Counter, Separate NEET/JEE Tracks, Smart Sleep & Nightly Toppers."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Bot, Poll
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError

import config
from database import db
from question_engine import engine
from collections import deque
import random
from ai_engine import generate_ai_questions, generate_daily_skip_nudge
from ui_helpers import esc, sc, truncate_poll_text

logger = logging.getLogger(__name__)



_RECENT_CHAT_QIDS: dict[int, deque[str]] = {}

_HIGH_YIELD_TOPICS: dict[str, list[str]] = {
    "Biology": [
        "Cell: The Unit of Life", "Cell Cycle and Cell Division", "Molecular Basis of Inheritance",
        "Principles of Inheritance and Variation", "Biotechnology: Principles and Processes",
        "Human Reproduction", "Photosynthesis in Higher Plants", "Plant Growth and Development",
        "Neural Control and Coordination", "Chemical Coordination and Integration",
        "Human Health and Disease", "Biological Classification", "Animal Kingdom", "Body Fluids and Circulation",
    ],
    "Chemistry": [
        "Chemical Bonding and Molecular Structure", "Coordination Compounds", "Aldehydes, Ketones and Carboxylic Acids",
        "Organic Chemistry: General Principles (GOC)", "Electrochemistry", "Chemical Kinetics",
        "Thermodynamics", "Equilibrium", "Solutions", "d and f Block Elements", "Biomolecules", "Haloalkanes and Haloarenes",
    ],
    "Physics": [
        "Electrostatics", "Current Electricity", "Moving Charges and Magnetism", "Ray Optics and Optical Instruments",
        "Modern Physics & Dual Nature", "Semiconductor Electronics", "Rotational Motion", "Laws of Motion",
        "Work, Energy and Power", "Gravitation", "Thermodynamics & KTG", "Alternating Current",
    ],
    "Mathematics": [
        "Definite & Indefinite Integration", "Differential Equations", "Vectors and 3D Geometry",
        "Matrices and Determinants", "Probability", "Conic Sections", "Limits, Continuity and Differentiability",
        "Sequence and Series", "Complex Numbers", "Permutations and Combinations", "Binomial Theorem",
    ],
}


async def _replenish_fresh_questions(stream: str, subject: str, chapter: str | None = None, count: int = 4) -> list[dict[str, Any]]:
    """Auto-generate fresh PW/Allen/NTA-level questions and save them permanently into KAI's bank."""
    subj = subject if subject and subject.upper() != "ALL" else None
    if not subj:
        allowed = config.EXAM_STREAMS.get(stream.upper(), config.EXAM_STREAMS["BOTH"])
        subj = random.choice(allowed)
    topic = chapter if (chapter and chapter.lower() != "all") else random.choice(_HIGH_YIELD_TOPICS.get(subj, ["High Yield NCERT"]))
    exam = "JEE" if subj == "Mathematics" else ("NEET" if subj == "Biology" else (stream if stream in ("NEET", "JEE") else "NEET/JEE"))
    existing_qs = [q["question"] for q in engine.sample(count=6, stream=stream, subject=subj, chapter=chapter)]
    fresh = await generate_ai_questions(topic=topic, subject=subj, exam=exam, count=count, avoid_questions=existing_qs)
    if fresh:
        db.add_custom_questions(fresh, added_by=0)
        engine.reload()
        logger.info("Auto-replenished %d fresh %s (%s) PW/Allen/NTA questions.", len(fresh), subj, topic)
    return fresh


async def send_quiz_poll_to_chat(
    bot: Bot,
    chat_id: int,
    stream: str = "BOTH",
    subject: str = "ALL",
    chapter: str | None = None,
    poll_timer: int = config.DEFAULT_POLL_TIMER,
    pyq_only: bool = False,
    series_tag: str = "",
) -> dict[str, Any] | None:
    """Send a native Telegram Quiz Poll with anti-repeat, auto PW/Allen/NTA question replenishment & timer support."""
    recent = _RECENT_CHAT_QIDS.setdefault(chat_id, deque(maxlen=40))
    exclude = set(recent)

    samples = engine.sample(count=1, stream=stream, subject=subject, chapter=chapter, pyq_only=pyq_only, exclude_ids=exclude)
    if not samples:
        # Auto-generate fresh latest PW/Allen/NTA questions on the spot so chapters NEVER run dry!
        fresh = await _replenish_fresh_questions(stream=stream, subject=subject, chapter=chapter, count=4)
        if fresh:
            samples = [fresh[0]]
    if not samples:
        samples = engine.sample(count=1, stream=stream, subject=subject, chapter=chapter, pyq_only=pyq_only)
    if not samples:
        samples = engine.sample(count=1, stream="BOTH", subject="ALL", exclude_ids=exclude) or engine.sample(count=1, stream="BOTH", subject="ALL")
    if not samples:
        return None

    q = samples[0]
    recent.append(q["id"])
    exam_track = stream.upper() if stream.upper() in ("NEET", "JEE") else (
        "JEE" if q["subject"] == "Mathematics" else ("NEET" if q["subject"] == "Biology" else "NEET")
    )
    year_tag = f" ({q['year']})" if q.get("year") else ""
    prefix = f"[{series_tag}] " if series_tag else ""
    brand_footer = f"\n[ ~{config.BRAND_TAG} ]"

    header = f"{prefix}{exam_track} | {q['subject']} — {q['chapter']}{year_tag}\n"
    max_q_len = 295 - len(brand_footer)
    poll_question = truncate_poll_text(header + q["question"], max_q_len) + brand_footer
    options = [truncate_poll_text(opt, 95) for opt in q["options"][:4]]
    explanation = truncate_poll_text(
        q.get("explanation") or f"Correct: {options[q['correct_index']]}", 195
    )

    raw_timer = int(poll_timer) if poll_timer is not None else 0
    poll_kwargs = dict(
        chat_id=chat_id,
        question=poll_question,
        options=options,
        type=Poll.QUIZ,
        correct_option_id=int(q["correct_index"]),
        explanation=explanation,
        is_anonymous=False,
    )
    if raw_timer > 0:
        poll_kwargs["open_period"] = max(15, min(600, raw_timer))
    try:
        msg = await bot.send_poll(**poll_kwargs)
        if msg and msg.poll:
            db.save_active_poll(
                poll_id=msg.poll.id,
                chat_id=chat_id,
                message_id=msg.message_id,
                question_id=q["id"],
                exam_track=exam_track,
                subject=q["subject"],
                chapter=q["chapter"],
                correct_option_id=int(q["correct_index"]),
            )
            return q
    except Forbidden:
        logger.warning("KAI removed from chat %s; disabling auto-quiz.", chat_id)
        db.configure_auto_quiz(chat_id, enabled=False)
    except TelegramError as exc:
        logger.warning("Failed to send quiz poll to %s: %s", chat_id, exc)
    return None


async def post_group_toppers_card(
    bot: Bot, chat_id: int, title: str = "DAILY GROUP STANDINGS", track: str = "ALL"
) -> None:
    rows = db.get_chat_leaderboard(chat_id, limit=5, last_24h=True, track=track)
    if not rows:
        return
    lines = []
    for i, r in enumerate(rows, 1):
        lines.append(
            f"<b>#{i}</b> {esc(r['full_name'])} — <code>{r['nta_score']} pts</code> "
            f"(+{r['correct_ans']} / -{r['wrong_ans']})"
        )
    text = (
        f"<b>{sc(title)}</b>\n"
        f"──────────────────────\n"
        + "\n".join(lines)
        + "\n──────────────────────\n"
        f"<i>Use /leaderboard or /dailytop for full standings.</i>"
    )
    try:
        await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)
    except TelegramError:
        pass


class AutoQuizScheduler:
    """Dispatches scheduled polls, Smart Anti-Spam Sleep, Marathon Round Toppers & Nightly Standings."""

    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self.scheduler = AsyncIOScheduler(timezone="UTC")

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.add_job(
                self._tick,
                trigger="interval",
                seconds=60,
                id="kai_auto_quiz_dispatcher",
                replace_existing=True,
                max_instances=1,
            )
            # 9:00 PM IST = 15:30 UTC daily standings
            self.scheduler.add_job(
                self._nightly_leaderboard_job,
                trigger="cron",
                hour=15,
                minute=30,
                id="kai_nightly_leaderboard",
                replace_existing=True,
                max_instances=1,
            )
            # Daily Streak-Guard: nudge students who skipped 24+ hours (DM + light GC tag)
            self.scheduler.add_job(
                self._inactive_student_nudge_job,
                trigger="interval",
                minutes=30,
                id="kai_inactive_nudge",
                replace_existing=True,
                max_instances=1,
            )
            # Auto-Fresh Question Dropper: adds 4 latest PW/Allen/NTA-level MCQs every 6 hours automatically
            self.scheduler.add_job(
                self._auto_refresh_question_bank_job,
                trigger="interval",
                hours=6,
                id="kai_auto_fresh_bank",
                replace_existing=True,
                max_instances=1,
            )
            self.scheduler.start()
            logger.info("KAI AutoQuizScheduler started (with 6h Auto-Fresh Question Engine).")

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def _auto_refresh_question_bank_job(self) -> None:
        """Silently expand KAI's permanent bank with latest PW/Allen/NTA-pattern questions every 6 hours."""
        if db.is_maintenance():
            return
        try:
            subj = random.choice(["Biology", "Chemistry", "Physics", "Mathematics"])
            stream = "JEE" if subj == "Mathematics" else ("NEET" if subj == "Biology" else "BOTH")
            await _replenish_fresh_questions(stream=stream, subject=subj, chapter=None, count=4)
        except Exception as exc:
            logger.debug("Auto fresh bank job skipped: %s", exc)

    async def _nightly_leaderboard_job(self) -> None:
        if db.is_maintenance():
            return
        for chat in db.get_nightly_lb_chats():
            await post_group_toppers_card(
                self.bot,
                int(chat["chat_id"]),
                title="NIGHTLY STANDINGS (LAST 24H)",
            )

    async def _tick(self) -> None:
        if db.is_maintenance():
            return
        now = datetime.now(timezone.utc)
        for chat in db.get_enabled_auto_chats():
            chat_id = int(chat["chat_id"])
            interval_min = max(1, int(chat.get("interval_minutes") or config.DEFAULT_AUTO_INTERVAL))
            last_sent_raw = chat.get("last_sent_at") or ""
            due = True
            if last_sent_raw:
                try:
                    last_dt = datetime.fromisoformat(last_sent_raw)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    due = (now - last_dt).total_seconds() / 60.0 >= interval_min
                except Exception:
                    due = True

            if not due:
                continue

            if int(chat.get("empty_poll_streak") or 0) >= 3:
                db.set_chat_sleeping(chat_id, sleeping=True)
                try:
                    await self.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"<b>{sc('AUTO-QUIZ PAUSED • IDLE MODE')}</b>\n"
                            "No responses were recorded on the last 3 polls. "
                            "Auto-Quiz will resume automatically once chat activity returns or /quiz is used."
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except TelegramError:
                    pass
                continue

            next_num = int(chat.get("session_current") or 0) + 1
            target = max(5, int(chat.get("session_target") or 25))
            stream = chat.get("stream") or "BOTH"
            # Alternate cleanly between NEET & JEE when mode is BOTH
            effective_stream = ("NEET" if next_num % 2 == 1 else "JEE") if stream == "BOTH" else stream
            sent = await send_quiz_poll_to_chat(
                bot=self.bot,
                chat_id=chat_id,
                stream=effective_stream,
                subject=chat.get("subject") or "ALL",
                poll_timer=int(chat.get("poll_timer") or config.DEFAULT_POLL_TIMER),
                series_tag=f"{next_num}/{target}",
            )
            if sent:
                cur_num, target_num, session_done = db.mark_chat_poll_sent(chat_id)
                if session_done:
                    await post_group_toppers_card(
                        self.bot,
                        chat_id,
                        title=f"SESSION COMPLETE ({cur_num}/{target_num})",
                    )

    async def _inactive_student_nudge_job(self) -> None:
        if db.is_maintenance():
            return
        students = db.get_inactive_students(hours=24, limit=15)
        gc_tagged_count: dict[int, int] = {}
        for st in students:
            uid = int(st["user_id"])
            name = st.get("full_name") or "Aspirant"
            streak = int(st.get("streak_days") or 0)
            stream = st.get("stream") or "NEET/JEE"
            weak = st.get("weak_chapters") or []
            nudge_text = await generate_daily_skip_nudge(name, streak, weak, stream)
            sent_dm = False
            try:
                await self.bot.send_message(chat_id=uid, text=nudge_text)
                sent_dm = True
            except TelegramError:
                sent_dm = False

            last_chat = int(st.get("last_chat_id") or 0)
            # If DM blocked or user hasn't started DM, tag naturally in their last active GC (max 2/chat/cycle)
            if (not sent_dm) and last_chat < 0 and gc_tagged_count.get(last_chat, 0) < 2:
                mention = f'<a href="tg://user?id={uid}">{esc(name[:28])}</a>'
                try:
                    await self.bot.send_message(
                        chat_id=last_chat,
                        text=f"{mention} — {esc(nudge_text)}",
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
                    gc_tagged_count[last_chat] = gc_tagged_count.get(last_chat, 0) + 1
                except TelegramError:
                    pass
            db.mark_student_nudged(uid)
