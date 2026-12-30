"""KAI Live Web Search — Zero-API-Key Real-World & NTA/NEET/JEE Live Awareness (OLIVIA-style)."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

logger = logging.getLogger(__name__)

LIVE_QUERY_HINTS = re.compile(
    r"\b("
    r"news|khabar|samachar|weather|mausam|score|cricket|ipl|match|price|rate|bitcoin|gold|silver|nifty|sensex|stock|"
    r"aaj ka|kal ka|abhi ka|today|latest|live|current|fresh|kya hua|winner|released|launch|launched|"
    r"20[2-9]\d|nta|nmc|mcc|josaa|cbse|board exam|admit card|result|cutoff|cut off|counselling|counseling|"
    r"neet date|jee date|exam date|jee advanced|registration|answer key|city slip|merit list|rank list|"
    r"syllabus change|notification|update|breaking|trending|movie|song|holiday|festival|new phone|new model"
    r")\b",
    re.IGNORECASE,
)


def needs_live_search(text: str) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) < 8:
        return False
    return bool(LIVE_QUERY_HINTS.search(cleaned))


async def _google_news_rss_fallback(
    client: httpx.AsyncClient, query: str, max_results: int = 3
) -> list[str]:
    """Zero-API-key Google News India RSS fallback when DuckDuckGo returns empty/throttled."""
    snippets: list[str] = []
    try:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
        resp = await client.get(url)
        if resp.status_code == 200 and resp.text:
            root = ET.fromstring(resp.text)
            for item in root.findall(".//item")[:max_results]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    line = f"{title} ({pub[:16]})" if pub else title
                    snippets.append(line[:240])
    except Exception as exc:
        logger.debug("KAI Google News RSS fallback skipped: %s", exc)
    return snippets


async def quick_web_search(query: str, max_results: int = 3, timeout: float = 6.5) -> str:
    """Fetch concise DuckDuckGo instant + lite snippets + Google News RSS fallback (zero API key)."""
    q = (query or "").strip()
    if not q:
        return ""
    snippets: list[str] = []
    headers = {"User-Agent": "Mozilla/5.0 (compatible; KAIBot/6.4)"}
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
            resp = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": q, "format": "json", "no_html": "1", "skip_disambig": "1"},
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("AbstractText"):
                    snippets.append(data["AbstractText"][:300])
                for topic in (data.get("RelatedTopics") or [])[:max_results]:
                    if isinstance(topic, dict) and topic.get("Text"):
                        snippets.append(topic["Text"][:220])
            if not snippets:
                html_resp = await client.post("https://html.duckduckgo.com/html/", data={"q": q})
                if html_resp.status_code == 200:
                    matches = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', html_resp.text, re.S)
                    for m in matches[:max_results]:
                        clean = re.sub(r"<[^>]+>", "", m).strip()
                        if clean:
                            snippets.append(clean[:240])
            if not snippets:
                snippets.extend(await _google_news_rss_fallback(client, q, max_results=max_results))
    except Exception as exc:
        logger.debug("KAI live web search skipped: %s", exc)
    return "\n".join(f"- {s}" for s in snippets[:max_results])
