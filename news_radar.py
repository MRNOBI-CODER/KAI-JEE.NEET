"""KAI Live NEET & JEE Official News Radar — Photo Alert Card + Auto-Pin in GCs + Auto-DM."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import httpx
from telegram import InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError

from ai_engine import ask_ai
from database import db
from ui_helpers import esc, md_to_tg_html, sc, styled_btn

logger = logging.getLogger("kai-news")

_IST = timezone(timedelta(hours=5, minutes=30))


def _get_rss_queries(now_ist: datetime | None = None) -> list[str]:
    """Build dynamic year-aware NTA/NEET/JEE RSS queries (auto-rolls over every year forever)."""
    cur = now_ist or datetime.now(_IST)
    y = cur.year
    # From Sept–Dec, upcoming year's registration/schedule notices start dropping alongside current year's counselling
    year_expr = f"({y} OR {y + 1})" if cur.month >= 9 else str(y)
    return [
        f"NEET UG {year_expr} NTA official notification OR exam date OR admit card OR registration OR counselling",
        f"JEE Main {year_expr} NTA official notice OR admit card OR result OR registration OR city slip",
        f"JEE Advanced {year_expr} OR NMC OR JoSAA OR MCC official notice OR schedule OR cutoff",
    ]


# Backward-compatible snapshot at import time (fetch_latest_exam_news always calls _get_rss_queries() live)
_RSS_QUERIES = _get_rss_queries()

_MUST_MATCH_KEYWORDS = (
    "neet", "jee", "nta", "nmc", "mcc", "josaa", "jeemain", "neet.nta",
)
_EXAM_EVENT_KEYWORDS = (
    "notice", "notification", "admit card", "exam date", "registration", "application",
    "form", "syllabus", "result", "answer key", "counselling", "cut off", "cutoff",
    "schedule", "city slip", "intimation", "official", "postpone", "update", "merit",
)

_OG_IMG_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMG_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
    re.IGNORECASE,
)


def _news_id(title: str, link: str) -> str:
    norm = " ".join((title or "").lower().split())[:120]
    return hashlib.sha1(f"{norm}|{link[:80]}".encode("utf-8")).hexdigest()[:16]


def _is_good_image_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    low = url.lower()
    if any(bad in low for bad in ("lh3.googleusercontent.com", "news.google.com", "gstatic.com", "favicon", "logo.svg", ".svg")):
        return False
    return True


async def _fetch_article_image(url: str) -> str:
    """Resolve article link and extract its og:image / twitter:image thumbnail if available."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True, headers=headers) as client:
            resp = await client.get(url)
            if resp.status_code != 200 or not resp.text:
                return ""
            html_head = resp.text[:45000]
            for rx in (_OG_IMG_RE, _OG_IMG_REV_RE):
                m = rx.search(html_head)
                if m:
                    img = m.group(1).strip()
                    if _is_good_image_url(img):
                        return img
    except Exception:
        pass
    return ""


async def fetch_latest_exam_news(limit: int = 5) -> list[dict[str, str]]:
    """Fetch fresh NEET/JEE/NTA official news headlines via Google News RSS (zero API keys)."""
    items: list[dict[str, str]] = []
    seen_local: set[str] = set()
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36"}

    async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=headers) as client:
        for q in _get_rss_queries():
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
                    img_url = ""
                    for child in item:
                        tag_l = child.tag.lower()
                        if tag_l.endswith("content") or tag_l.endswith("thumbnail") or tag_l == "enclosure":
                            cand = (child.attrib.get("url") or "").strip()
                            if _is_good_image_url(cand):
                                img_url = cand
                                break
                    items.append({"id": nid, "title": title, "link": link, "pub": pub, "image": img_url})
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
    summary = await ask_ai(f"Headline: {title}\nPublished: {pub}", system, max_tokens=200, temperature=0.35)
    body = md_to_tg_html(summary[:580]) if summary else f"• {esc(title)}\n• Official NTA/Exam portal check kar lo turant — deadline miss mat karna 💀"
    return (
        f"<b>{sc('KAI • Official NEET / JEE Alert')}</b>\n"
        f"──────────────────────\n"
        f"<b>{esc(title[:200])}</b>\n\n"
        f"{body}"
    )


async def _send_alert_card(bot, chat_id: int, alert_html: str, kb: InlineKeyboardMarkup, photo_src: str) -> object | None:
    """Send news alert as a Photo Card (article pic -> KAI banner fallback -> text fallback)."""
    if photo_src:
        try:
            return await bot.send_photo(
                chat_id=chat_id,
                photo=photo_src,
                caption=alert_html[:1010],
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        except TelegramError:
            fallback_pic = db.get_start_media()
            if fallback_pic and fallback_pic != photo_src:
                try:
                    return await bot.send_photo(
                        chat_id=chat_id,
                        photo=fallback_pic,
                        caption=alert_html[:1010],
                        parse_mode=ParseMode.HTML,
                        reply_markup=kb,
                    )
                except TelegramError:
                    pass
    try:
        return await bot.send_message(
            chat_id=chat_id,
            text=alert_html,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            disable_web_page_preview=True,
        )
    except TelegramError:
        return None


async def check_and_broadcast_news(bot, *, force_latest: bool = False) -> tuple[int, int, str]:
    """
    Check for brand-new NEET/JEE official news.
    When a fresh notice arrives (or force_latest=True from Owner /checknews):
      1. Extract article thumbnail image (or fallback to KAI Start Banner).
      2. Send Photo Alert Card & AUTO-PIN in all active Groups.
      3. Auto-DM active students (rate-limited safely).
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
    photo_src = target.get("image") or await _fetch_article_image(target["link"]) or db.get_start_media() or ""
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
        sent = await _send_alert_card(bot, cid, alert_html, kb, photo_src)
        if sent:
            groups_sent += 1
            try:
                await bot.pin_chat_message(chat_id=cid, message_id=sent.message_id, disable_notification=False)
            except TelegramError:
                pass
            await asyncio.sleep(0.08)

    dms_sent = 0
    for uid in db.get_all_user_ids():
        sent = await _send_alert_card(bot, uid, alert_html, kb, photo_src)
        if sent:
            dms_sent += 1
            await asyncio.sleep(0.06)

    return groups_sent, dms_sent, target["title"]
