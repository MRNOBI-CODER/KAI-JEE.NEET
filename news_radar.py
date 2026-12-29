"""KAI Live NEET & JEE Official News Radar — Auto-Pin in GCs + Auto-DM to Students."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx
from telegram import InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError

from ai_engine import ask_ai
from database import db
from ui_helpers import esc, md_to_tg_html, sc, styled_btn

logger = logging.getLogger("kai-news")

_RSS_QUERIES = [
    "NEET UG 2026 NTA official notification OR exam date OR admit card OR registration",
    "JEE Main 2026 NTA official notice OR admit card OR result OR registration",
]

_MUST_MATCH_KEYWORDS = (
    "neet", "jee", "nta", "nmc", "mcc", "josaa", "jeemain", "neet.nta",
)
_EXAM_EVENT_KEYWORDS = (
    "notice", "notification", "admit card", "exam date", "registration", "application",
    "form", "syllabus", "result", "answer key", "counselling", "cut off", "cutoff",
    "schedule", "city slip", "intimation", "official", "postpone", "update", "merit",
)


def _news_id(title: str, link: str) -> str:
    norm = " ".join((title or "").lower().split())[:120]
    return hashlib.sha1(f"{norm}|{link[:80]}".encode("utf-8")).hexdigest()[:16]


async def fetch_latest_exam_news(limit: int = 5) -> list[dict[str, str]]:
    """Fetch fresh NEET/JEE/NTA official news headlines via Google News RSS (zero API keys)."""
    items: list[dict[str, str]] = []
    seen_local: set[str] = set()
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36"}

    async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=headers) as client:
        for q in _RSS_QUERIES:
            url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"
            try:
                resp = await client.get(url)
                if resp.status_code != 200 or not resp.text:
                    continue
                root = ET.fromstring(resp.text)
                for item in root.findall(".//item")[:8]:
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    if not title or not link:
                        continue
                    low = title.lower()
                    if not any(k in low for k in _MUST_MATCH_KEYWORDS):
                        continue
                    if not any(k in low for k in _EXAM_EVENT_KEYWORDS):
                        continue
                    nid = _news_id(title, link)
                    if nid in seen_local:
                        continue
                    seen_local.add(nid)
                    items.append({"id": nid, "title": title, "link": link, "pub": pub})
                    if len(items) >= limit:
                        return items
            except Exception as exc:
                logger.debug("News RSS fetch error: %s", exc)
    return items


async def _format_news_alert(item: dict[str, str]) -> str:
    """Summarize the breaking NEET/JEE notice in KAI's crisp Egoist style."""
    title = item["title"]
    pub = item.get("pub", "")
    system = (
        "You are KAI, an elite NEET & JEE mentor. Summarize this official exam headline into 2-3 ultra-crisp, "
        "no-nonsense lines in Roman-script Hinglish/English for Indian aspirants: what changed, what action students "
        "must take immediately, and a sharp 1-line wake-up nudge. Never invent dates not in the headline."
    )
    summary = await ask_ai(f"Headline: {title}\nPublished: {pub}", system, max_tokens=220, temperature=0.35)
    body = md_to_tg_html(summary[:700]) if summary else f"• {esc(title)}\n• Official NTA/Exam portal check kar lo turant — deadline miss mat karna 💀"
    return (
        f"<b>{sc('KAI • Official NEET / JEE Alert')}</b>\n"
        f"──────────────────────\n"
        f"<b>{esc(title[:220])}</b>\n\n"
        f"{body}"
    )


async def check_and_broadcast_news(bot, *, force_latest: bool = False) -> tuple[int, int, str]:
    """
    Check for brand-new NEET/JEE official news.
    When a fresh notice arrives (or force_latest=True from Owner /checknews):
      1. Send & AUTO-PIN in all active Groups where KAI is present.
      2. Auto-DM active students (rate-limited safely).
    Returns (groups_sent, dms_sent, headline).
    """
    items = await fetch_latest_exam_news(limit=6)
    if not items:
        return 0, 0, ""

    target = None
    for it in items:
        if force_latest or not db.is_news_seen(it["id"]):
            target = it
            break

    if not target:
        return 0, 0, ""

    db.mark_news_seen(target["id"])
    alert_html = await _format_news_alert(target)
    kb = InlineKeyboardMarkup(
        [
            [
                styled_btn(sc("Read Official Source"), url=target["link"], style="primary"),
                styled_btn(sc("Updates"), url="https://t.me/EGOxNETWORKS", style="success"),
            ]
        ]
    )

    groups_sent = 0
    for cid in db.get_all_chat_ids():
        try:
            sent = await bot.send_message(
                chat_id=cid,
                text=alert_html,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
            groups_sent += 1
            try:
                await bot.pin_chat_message(chat_id=cid, message_id=sent.message_id, disable_notification=False)
            except TelegramError:
                pass
            await asyncio.sleep(0.08)
        except TelegramError:
            continue

    dms_sent = 0
    for uid in db.get_all_user_ids():
        try:
            await bot.send_message(
                chat_id=uid,
                text=alert_html,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
            dms_sent += 1
            await asyncio.sleep(0.06)
        except TelegramError:
            continue

    return groups_sent, dms_sent, target["title"]
