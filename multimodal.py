"""Multimodal YouTube, Direct Webpage, PDF & Image URL Extractor for KAI NEET/JEE."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_YT_REGEX = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
_URL_REGEX = re.compile(r"https?://[^\s<>'\"()]+", re.IGNORECASE)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,image/*;q=0.8,*/*;q=0.5",
    "Accept-Language": "en-IN,en;q=0.9,hi;q=0.8",
}

_MAX_IMAGE_URL_BYTES = 6 * 1024 * 1024
_MAX_PDF_URL_BYTES = 10 * 1024 * 1024


def extract_youtube_id(text: str) -> str | None:
    if not text:
        return None
    m = _YT_REGEX.search(text)
    return m.group(1) if m else None


def extract_first_url(text: str) -> str | None:
    """Return the first non-Telegram http(s) URL found in text."""
    if not text:
        return None
    for m in _URL_REGEX.finditer(text):
        raw = m.group(0).rstrip(".,;:!?])}")
        try:
            host = (urlparse(raw).netloc or "").lower()
        except Exception:
            continue
        if not host or host in ("t.me", "telegram.me", "telegram.dog"):
            continue
        return raw
    return None


def _fetch_transcript_sync(video_id: str) -> str:
    """Fetch English or Hindi/Hinglish transcript using youtube-transcript-api (v0.6 & v1.x safe)."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        langs = ["en", "en-IN", "hi", "hi-IN"]
        if hasattr(YouTubeTranscriptApi, "get_transcript"):
            entries = YouTubeTranscriptApi.get_transcript(video_id, languages=langs)
            return " ".join(e.get("text", "") for e in entries)
        api = YouTubeTranscriptApi()
        fetched = api.fetch(video_id, languages=langs)
        return " ".join(getattr(snippet, "text", "") for snippet in fetched)
    except Exception as exc:
        logger.debug("Transcript fetch skipped for %s: %s", video_id, exc)
        return ""


async def fetch_youtube_context(url_or_text: str) -> dict[str, Any] | None:
    """Return video_id, title, channel, and truncated transcript for any YouTube lecture URL."""
    vid = extract_youtube_id(url_or_text)
    if not vid:
        return None

    title = "YouTube Lecture"
    author = "Unknown Channel"
    watch_url = f"https://www.youtube.com/watch?v={vid}"

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://www.youtube.com/oembed",
                params={"url": watch_url, "format": "json"},
            )
            if resp.status_code == 200:
                meta = resp.json()
                title = meta.get("title") or title
                author = meta.get("author_name") or author
    except Exception as exc:
        logger.debug("YouTube oEmbed failed for %s: %s", vid, exc)

    transcript = await asyncio.to_thread(_fetch_transcript_sync, vid)
    transcript_clean = " ".join(transcript.split())[:10000]

    return {
        "video_id": vid,
        "url": watch_url,
        "title": title,
        "author": author,
        "transcript": transcript_clean,
    }


def _clean_html_to_text(raw_html: str) -> tuple[str, str]:
    """Extract clean page title and readable main text from raw HTML without heavy dependencies."""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.IGNORECASE | re.DOTALL)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""

    # Also grab meta description / og:title if present
    meta_desc = ""
    md_m = re.search(
        r'<meta[^>]+(?:name=["\']description["\']|property=["\']og:description["\'])[^>]+content=["\'](.*?)["\']',
        raw_html,
        re.IGNORECASE | re.DOTALL,
    )
    if md_m:
        meta_desc = html.unescape(re.sub(r"\s+", " ", md_m.group(1))).strip()

    cleaned = re.sub(r"(?is)<(script|style|noscript|svg|iframe|header|footer|nav|aside)[^>]*>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?is)<!--.*?-->", " ", cleaned)
    cleaned = re.sub(r"(?i)</?(p|div|br|li|h[1-6]|tr|section|article)[^>]*>", "\n", cleaned)
    cleaned = re.sub(r"(?s)<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if len(ln) > 2]
    body = "\n".join(lines)
    if meta_desc and meta_desc.lower() not in body[:600].lower():
        body = f"{meta_desc}\n\n{body}"
    return title[:160], body[:9000]


async def fetch_url_context(url: str) -> dict[str, Any] | None:
    """
    Fetch any direct URL cleanly for KAI:
    - Direct image URL -> {'kind': 'image', 'url', 'bytes', 'mime'}
    - Direct PDF URL   -> {'kind': 'pdf', 'url', 'bytes', 'title'}
    - Webpage / Q&A    -> {'kind': 'webpage', 'url', 'title', 'domain', 'text'}
    """
    target = (url or "").strip()
    if not target:
        return None
    try:
        parsed = urlparse(target)
        domain = (parsed.netloc or "").lower().removeprefix("www.")
        async with httpx.AsyncClient(timeout=16, follow_redirects=True, headers=_HEADERS) as client:
            resp = await client.get(target)
            if resp.status_code >= 400:
                return {"kind": "error", "url": target, "domain": domain, "status": resp.status_code}
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            final_url = str(resp.url)
            final_domain = (urlparse(final_url).netloc or domain).lower().removeprefix("www.")
            raw = resp.content

            if ctype.startswith("image/") or final_url.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                if len(raw) > _MAX_IMAGE_URL_BYTES:
                    return {"kind": "error", "url": final_url, "domain": final_domain, "status": "Image > 6 MB"}
                return {
                    "kind": "image",
                    "url": final_url,
                    "domain": final_domain,
                    "bytes": raw,
                    "mime": ctype if ctype.startswith("image/") else "image/jpeg",
                }

            if ctype == "application/pdf" or final_url.lower().endswith(".pdf"):
                if len(raw) > _MAX_PDF_URL_BYTES:
                    return {"kind": "error", "url": final_url, "domain": final_domain, "status": "PDF > 10 MB"}
                fname = urlparse(final_url).path.rsplit("/", 1)[-1] or "document.pdf"
                return {
                    "kind": "pdf",
                    "url": final_url,
                    "domain": final_domain,
                    "bytes": raw,
                    "title": fname,
                }

            text_body = resp.text
            if "html" in ctype or "<html" in text_body[:500].lower() or "<body" in text_body[:1500].lower():
                title, clean_text = _clean_html_to_text(text_body)
            else:
                title = final_domain
                clean_text = " ".join(text_body.split())[:9000]

            return {
                "kind": "webpage",
                "url": final_url,
                "domain": final_domain,
                "title": title or final_domain,
                "text": clean_text,
            }
    except Exception as exc:
        logger.debug("Direct URL fetch failed for %s: %s", target, exc)
        return None
