"""KAI Auto-Quiz Scheduler with [1/25] Series Counter, Separate NEET/JEE Tracks, Smart Sleep, Time-Aware Proactive Engine & Ego/Ayanokoji Data-Smart DMs."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
import json
import logging
import random
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Bot, InlineKeyboardMarkup, Poll
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError

from ai_engine import (
    generate_ai_questions,
    generate_daily_skip_nudge,
    generate_smart_ego_dm,
)
import config
from database import db
from question_engine import engine
from ui_helpers import esc, sc, styled_btn, truncate_poll_text

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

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


def _get_ist_phase() -> tuple[str, str, int]:
    """Return (time_phase, formatted_ist_clock, ist_hour) for natural time-aware behavior."""
    now_ist = datetime.now(IST)
    h = now_ist.hour
    clock = now_ist.strftime("%I:%M %p IST").lstrip("0")
    if 5 <= h < 12:
        return "MORNING", clock, h
    if 12 <= h < 17:
        return "AFTERNOON", clock, h
    if 17 <= h < 21:
        return "EVENING", clock, h
    if 21 <= h <= 23:
        return "NIGHT", clock, h
    return "LATE_NIGHT", clock, h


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


def _query_chat_low_and_missed(
    chat_id: int, hours: int = 24, limit_low: int = 3, limit_missed: int = 4
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch (low_performers, missed_students) in a group over the last 24h."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    try:
        with db._conn() as conn:
            played = conn.execute(
                """
                SELECT u.user_id, u.full_name, u.username,
                       COUNT(pa.id) AS total_ans,
                       SUM(pa.is_correct) AS correct_ans,
                       (SUM(pa.is_correct) * 4 - (COUNT(pa.id) - SUM(pa.is_correct))) AS nta_score
                FROM poll_answers pa
                JOIN users u ON u.user_id = pa.user_id
                WHERE pa.chat_id = ? AND pa.answered_at >= ?
                GROUP BY pa.user_id
                ORDER BY nta_score ASC, correct_ans ASC
                """,
                (chat_id, cutoff),
            ).fetchall()
            played_list = [dict(r) for r in played]
            played_ids = {int(r["user_id"]) for r in played_list}
            low_performers = []
            for r in played_list:
                tot = int(r["total_ans"] or 0)
                cor = int(r["correct_ans"] or 0)
                acc = int(round((cor / tot) * 100)) if tot > 0 else 0
                if acc < 55 or int(r["nta_score"] or 0) <= 0:
                    r["accuracy"] = acc
                    low_performers.append(r)
                if len(low_performers) >= limit_low:
                    break

            gc_users = conn.execute(
                """
                SELECT user_id, full_name, username, stream, streak_days
                FROM users
                WHERE last_chat_id = ? AND COALESCE(is_banned, 0) = 0
                ORDER BY last_active_date DESC
                LIMIT 30
                """,
                (chat_id,),
            ).fetchall()
            missed = [dict(r) for r in gc_users if int(r["user_id"]) not in played_ids][:limit_missed]
            return low_performers, missed
    except Exception as exc:
        logger.debug("_query_chat_low_and_missed skipped: %s", exc)
        return [], []


def _extract_recent_user_topic(chat_history_json: str | None) -> str:
    """Pull the student's most recent non-command chat message so KAI remembers what they were discussing."""
    if not chat_history_json:
        return ""
    try:
        hist = json.loads(chat_history_json)
        if not isinstance(hist, list):
            return ""
        for item in reversed(hist):
            if isinstance(item, dict) and item.get("role") == "user":
                txt = str(item.get("content") or "").strip()
                if txt and not txt.startswith("/") and len(txt) >= 5:
                    return txt[:75]
    except Exception:
        pass
    return ""


def _extract_saved_weak_chapter(weak_chapters_json: str | None) -> str:
    """Extract the student's top saved weak chapter from users.weak_chapters_json."""
    if not weak_chapters_json:
        return ""
    try:
        data = json.loads(weak_chapters_json)
        if isinstance(data, list) and data:
            return str(data[0])[:40]
        if isinstance(data, dict) and data:
            top = max(data.items(), key=lambda kv: int(kv[1] or 0))
            return str(top[0])[:40]
    except Exception:
        pass
    return ""


def _build_smart_student_profile(st: dict[str, Any], hours: int = 24) -> dict[str, Any]:
    """Compute a deep, data-smart dossier for a student: today vs yesterday trend, weak spots, Top-3 gap, peak study window & recent chat context."""
    uid = int(st["user_id"])
    now_utc = datetime.now(timezone.utc)
    cutoff_24h = (now_utc - timedelta(hours=hours)).isoformat()
    cutoff_48h = (now_utc - timedelta(hours=hours * 2)).isoformat()
    cutoff_14d = (now_utc - timedelta(days=14)).isoformat()

    life_cor = int(st.get("correct_count") or 0)
    life_wrg = int(st.get("wrong_count") or 0)
    life_tot = life_cor + life_wrg
    lifetime_acc = int(round((life_cor / life_tot) * 100)) if life_tot > 0 else 0
    saved_weak = _extract_saved_weak_chapter(st.get("weak_chapters_json"))
    recent_topic = _extract_recent_user_topic(st.get("chat_history_json"))

    with db._conn() as conn:
        # 1) Today's performance
        row = conn.execute(
            """
            SELECT COUNT(id) AS attempted,
                   COALESCE(SUM(is_correct), 0) AS correct_ans
            FROM poll_answers
            WHERE user_id = ? AND answered_at >= ?
            """,
            (uid, cutoff_24h),
        ).fetchone()
        attempted = int(row["attempted"] or 0) if row else 0
        correct = int(row["correct_ans"] or 0) if row else 0
        wrong = max(0, attempted - correct)
        accuracy = int(round((correct / attempted) * 100)) if attempted > 0 else 0
        nta_score = correct * 4 - wrong

        # 2) Yesterday's performance (24h-48h ago) for trend comparison
        y_row = conn.execute(
            """
            SELECT COUNT(id) AS attempted,
                   COALESCE(SUM(is_correct), 0) AS correct_ans
            FROM poll_answers
            WHERE user_id = ? AND answered_at >= ? AND answered_at < ?
            """,
            (uid, cutoff_48h, cutoff_24h),
        ).fetchone()
        yest_attempted = int(y_row["attempted"] or 0) if y_row else 0
        yest_correct = int(y_row["correct_ans"] or 0) if y_row else 0
        yest_accuracy = int(round((yest_correct / yest_attempted) * 100)) if yest_attempted > 0 else 0

        if attempted == 0 and yest_attempted == 0:
            trend = "COLD"
        elif attempted == 0 and yest_attempted > 0:
            trend = "DROPPED"
        elif yest_attempted == 0 and attempted > 0:
            trend = "IMPROVED"
        elif accuracy <= yest_accuracy - 10:
            trend = "DROPPED"
        elif accuracy >= yest_accuracy + 10:
            trend = "IMPROVED"
        else:
            trend = "STEADY"

        # 3) Daily rank & exact point gap to Top 3
        d_rows = conn.execute(
            """
            SELECT user_id, (SUM(is_correct) * 4 - (COUNT(id) - SUM(is_correct))) AS pts
            FROM poll_answers
            WHERE answered_at >= ?
            GROUP BY user_id
            ORDER BY pts DESC, SUM(is_correct) DESC
            """,
            (cutoff_24h,),
        ).fetchall()
        total_ranked = len(d_rows)
        daily_rank = next((i for i, r in enumerate(d_rows, 1) if int(r["user_id"]) == uid), 0)
        points_to_top3 = 0
        if len(d_rows) >= 3 and (daily_rank == 0 or daily_rank > 3):
            third_pts = int(d_rows[2]["pts"] or 0)
            points_to_top3 = max(1, third_pts - nta_score + 1)

        # 4) Weakest subject/chapter today (fallback to saved historical weak chapter)
        weak_row = conn.execute(
            """
            SELECT subject, chapter, COUNT(id) AS tot, SUM(is_correct) AS cor
            FROM poll_answers
            WHERE user_id = ? AND answered_at >= ?
            GROUP BY subject, chapter
            ORDER BY (CAST(SUM(is_correct) AS REAL) / COUNT(id)) ASC, tot DESC
            LIMIT 1
            """,
            (uid, cutoff_24h),
        ).fetchone()
        weak_subj = str(weak_row["subject"]) if weak_row and weak_row["subject"] else ""
        weak_chap = str(weak_row["chapter"]) if weak_row and weak_row["chapter"] else saved_weak

        # 5) Detect student's natural peak study window in IST (from last 14d activity)
        ts_rows = conn.execute(
            """
            SELECT answered_at FROM poll_answers
            WHERE user_id = ? AND answered_at >= ?
            ORDER BY answered_at DESC
            LIMIT 60
            """,
            (uid, cutoff_14d),
        ).fetchall()
        bucket_counts: Counter[str] = Counter()
        for tr in ts_rows:
            raw_ts = tr["answered_at"]
            if not raw_ts:
                continue
            try:
                dt = datetime.fromisoformat(str(raw_ts))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                h_ist = dt.astimezone(IST).hour
                if 5 <= h_ist < 12:
                    bucket_counts["Morning grinder"] += 1
                elif 12 <= h_ist < 17:
                    bucket_counts["Afternoon solver"] += 1
                elif 17 <= h_ist < 22:
                    bucket_counts["Evening grinder"] += 1
                else:
                    bucket_counts["Night owl"] += 1
            except Exception:
                continue
        peak_window = bucket_counts.most_common(1)[0][0] if bucket_counts else ""

        return {
            "attempted": attempted,
            "correct": correct,
            "wrong": wrong,
            "accuracy": accuracy,
            "nta_score": nta_score,
            "daily_rank": daily_rank,
            "total_ranked": total_ranked,
            "weak_subject": weak_subj,
            "weak_chapter": weak_chap,
            "yest_attempted": yest_attempted,
            "yest_accuracy": yest_accuracy,
            "trend": trend,
            "lifetime_accuracy": lifetime_acc,
            "points_to_top3": points_to_top3,
            "peak_window": peak_window,
            "recent_topic": recent_topic,
        }


def _query_all_nightly_groups() -> list[int]:
    """Return all group chat IDs with nightly leaderboard enabled (auto or manual quiz groups)."""
    try:
        with db._conn() as conn:
            rows = conn.execute(
                "SELECT chat_id FROM chats WHERE chat_id < 0 AND COALESCE(nightly_lb_enabled, 1) = 1"
            ).fetchall()
            return [int(r["chat_id"]) for r in rows]
    except Exception:
        return [int(c["chat_id"]) for c in db.get_nightly_lb_chats()]


def _query_all_students_for_dm(limit: int = 300) -> list[dict[str, Any]]:
    """Return all registered non-banned students with rich profile columns for smart personal DMs."""
    try:
        with db._conn() as conn:
            rows = conn.execute(
                """
                SELECT user_id, username, full_name, stream, streak_days, xp,
                       correct_count, wrong_count, weak_chapters_json, chat_history_json,
                       last_active_date, last_chat_id
                FROM users
                WHERE COALESCE(is_banned, 0) = 0
                ORDER BY last_active_date DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception:
        return []


async def post_group_toppers_card(
    bot: Bot,
    chat_id: int,
    title: str = "DAILY GROUP STANDINGS",
    track: str = "ALL",
    include_ego_tags: bool = False,
) -> bool:
    rows = db.get_chat_leaderboard(chat_id, limit=10, last_24h=True, track=track)
    low_list, missed_list = (
        _query_chat_low_and_missed(chat_id, hours=24, limit_low=3, limit_missed=4)
        if include_ego_tags
        else ([], [])
    )
    if not rows and not missed_list:
        return False

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = []
    for i, r in enumerate(rows, 1):
        tot = int(r.get("total_ans") or 0)
        cor = int(r.get("correct_ans") or 0)
        acc = int(round((cor / tot) * 100)) if tot > 0 else 0
        tag = f'<a href="tg://user?id={r["user_id"]}">{esc((r["full_name"] or "Aspirant")[:24])}</a>'
        badge = medals.get(i, f"<b>#{i}</b>")
        lines.append(
            f"{badge} {tag} — <code>{r['nta_score']} pts</code> ({acc}%)"
        )

    body = "\n".join(lines) if lines else "<i>Aaj is group mein kisi ne ek bhi question attempt nahi kiya.</i>"
    ego_block = ""
    if include_ego_tags:
        callouts = []
        if low_list:
            low_tags = ", ".join(
                f'<a href="tg://user?id={r["user_id"]}">{esc((r["full_name"] or "Aspirant")[:20])}</a> ({r["accuracy"]}%)'
                for r in low_list
            )
            callouts.append(f"Bottom of the board: {low_tags}")
        if missed_list:
            miss_tags = ", ".join(
                f'<a href="tg://user?id={r["user_id"]}">{esc((r["full_name"] or "Aspirant")[:20])}</a>'
                for r in missed_list
            )
            callouts.append(f"Absent today: {miss_tags}")
        if callouts:
            ego_block = (
                "\n\n"
                + "\n".join(callouts)
                + "\n\n<i>Real rankers excuses nahi banate — ya toh kal Top 3 mein dikho, ya phir accept kar lo ki bheed ka hissa banna hi kaafi hai.</i>"
            )

    text = f"<b>{sc(title)}</b>\n\n{body}{ego_block}"
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return True
    except TelegramError:
        return False


async def dispatch_daily_student_scorecards(
    bot: Bot,
    trigger_mode: str = "NIGHTLY",
    limit: int = 300,
) -> int:
    """Send time-aware, data-intelligent Jinpachi Ego + Ayanokoji personal DMs (zero boxy tin-can templates)."""
    time_phase, ist_clock, _ = _get_ist_phase()
    students = _query_all_students_for_dm(limit=limit)
    sent_count = 0
    dm_kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Prove Me Wrong"), callback_data="act:quick_poll", style="danger"),
                styled_btn(sc("10-Q Mock"), callback_data="act:mock_menu", style="primary"),
            ]
        ]
    )
    for st in students:
        uid = int(st["user_id"])
        name = st.get("full_name") or "Aspirant"
        stream = (st.get("stream") or "NEET").upper()
        streak = int(st.get("streak_days") or 0)
        prof = _build_smart_student_profile(st, hours=24)

        # Smart filtering for proactive morning/evening check-ins so we never spam top grinders unnecessarily
        if trigger_mode == "MORNING":
            if prof["yest_attempted"] > 0 and prof["yest_accuracy"] >= 85 and not prof["weak_chapter"]:
                continue
        elif trigger_mode == "EVENING":
            # Only nudge students who still have 0 attempts today before the 9 PM cutoff
            if prof["attempted"] > 0:
                continue

        ego_msg = await generate_smart_ego_dm(
            name=name,
            stream=stream,
            time_phase=time_phase,
            ist_clock=ist_clock,
            trigger_mode=trigger_mode,
            attempted=prof["attempted"],
            correct=prof["correct"],
            wrong=prof["wrong"],
            accuracy=prof["accuracy"],
            nta_score=prof["nta_score"],
            daily_rank=prof["daily_rank"],
            total_ranked=prof["total_ranked"],
            streak=streak,
            weak_subject=prof["weak_subject"],
            weak_chapter=prof["weak_chapter"],
            yest_attempted=prof["yest_attempted"],
            yest_accuracy=prof["yest_accuracy"],
            trend=prof["trend"],
            lifetime_accuracy=prof["lifetime_accuracy"],
            points_to_top3=prof["points_to_top3"],
            peak_window=prof["peak_window"],
            recent_topic=prof["recent_topic"],
        )
        mention = f'<a href="tg://user?id={uid}">{esc(name.split()[0][:24])}</a>'
        if trigger_mode == "NIGHTLY":
            if prof["attempted"] == 0:
                stat_foot = f"\n\n<code>{stream} · 0 Qs today · Streak {streak}d</code>"
            else:
                rank_part = f" · Rank #{prof['daily_rank']}/{prof['total_ranked']}" if prof["daily_rank"] > 0 else ""
                weak_part = f" · Weak: {esc((prof['weak_chapter'] or prof['weak_subject'])[:24])}" if (prof["weak_chapter"] or prof["weak_subject"]) else ""
                stat_foot = f"\n\n<code>{stream} · {prof['attempted']} Qs · {prof['accuracy']}% · {prof['nta_score']} pts{rank_part}{weak_part}</code>"
        else:
            # Morning & Evening check-ins stay 100% pure human text without even a stat footer
            stat_foot = ""

        text = f"{mention},\n\n{esc(ego_msg)}{stat_foot}"
        try:
            await bot.send_message(
                chat_id=uid,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=dm_kb,
                disable_web_page_preview=True,
            )
            sent_count += 1
        except TelegramError:
            pass
        await asyncio.sleep(0.08)
    return sent_count


async def run_nightly_report_now(bot: Bot) -> tuple[int, int]:
    """Run full nightly GC Leaderboard + Ego Callouts + Data-Smart Personal Ego/Ayanokoji DMs."""
    gc_sent = 0
    for chat_id in _query_all_nightly_groups():
        ok = await post_group_toppers_card(
            bot,
            chat_id,
            title="NIGHTLY STANDINGS (LAST 24H)",
            include_ego_tags=True,
        )
        if ok:
            gc_sent += 1
        await asyncio.sleep(0.12)
    dm_sent = await dispatch_daily_student_scorecards(bot, trigger_mode="NIGHTLY", limit=300)
    return gc_sent, dm_sent


class AutoQuizScheduler:
    """Dispatches scheduled polls, Smart Sleep, Time-Aware Morning/Evening/Nightly Ego+Ayanokoji Check-ins & GC Standings."""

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
            # 07:30 AM IST = 02:00 UTC — Morning Target Lock (selective weak-chapter / missed-yesterday students)
            self.scheduler.add_job(
                self._morning_target_lock_job,
                trigger="cron",
                hour=2,
                minute=0,
                id="kai_morning_target_lock",
                replace_existing=True,
                max_instances=1,
            )
            # 05:30 PM IST = 12:00 UTC — Evening Pre-Cutoff Reality Check (students still at 0 Qs today)
            self.scheduler.add_job(
                self._evening_cutoff_nudge_job,
                trigger="cron",
                hour=12,
                minute=0,
                id="kai_evening_cutoff_nudge",
                replace_existing=True,
                max_instances=1,
            )
            # 09:00 PM IST = 15:30 UTC — Daily GC Standings + Personal Data-Smart Ego/Ayanokoji DMs
            self.scheduler.add_job(
                self._nightly_leaderboard_job,
                trigger="cron",
                hour=15,
                minute=30,
                id="kai_nightly_leaderboard",
                replace_existing=True,
                max_instances=1,
            )
            # Smart Inactive-Student Nudge (respects IST sleep hours unless student is a Night owl)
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
            logger.info("KAI AutoQuizScheduler started (Time-Aware Morning/Evening/Nightly + Data-Smart Ego/Ayanokoji DMs).")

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

    async def _morning_target_lock_job(self) -> None:
        if db.is_maintenance():
            return
        sent = await dispatch_daily_student_scorecards(self.bot, trigger_mode="MORNING", limit=45)
        logger.info("Morning Target Lock complete: %s student DMs.", sent)

    async def _evening_cutoff_nudge_job(self) -> None:
        if db.is_maintenance():
            return
        sent = await dispatch_daily_student_scorecards(self.bot, trigger_mode="EVENING", limit=45)
        logger.info("Evening Pre-Cutoff Check complete: %s student DMs.", sent)

    async def _nightly_leaderboard_job(self) -> None:
        if db.is_maintenance():
            return
        gc_sent, dm_sent = await run_nightly_report_now(self.bot)
        logger.info("Nightly report complete: %s GC leaderboards, %s student DMs.", gc_sent, dm_sent)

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
            effective_stream = ("NEET" if next_num % 2 == 1 else "JEE") if stream == "BOTH" else stream
            sent = await send_quiz_poll_to_chat(
                bot=self.bot,
                chat_id=chat_id,
                stream=effective_stream,
                subject=chat.get("subject") or "ALL",
                poll_timer=int(chat.get("poll_timer") or 0),
                series_tag=f"{next_num}/{target}",
            )
            if sent:
                cur_num, target_num, session_done = db.mark_chat_poll_sent(chat_id)
                if session_done:
                    await post_group_toppers_card(
                        self.bot,
                        chat_id,
                        title=f"SESSION COMPLETE ({cur_num}/{target_num})",
                        include_ego_tags=True,
                    )

    async def _inactive_student_nudge_job(self) -> None:
        if db.is_maintenance():
            return
        # Respect natural sleep hours (11:30 PM - 6:30 AM IST) so KAI feels human & time-aware
        _, _, h_ist = _get_ist_phase()
        if h_ist >= 23 or h_ist < 6:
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
