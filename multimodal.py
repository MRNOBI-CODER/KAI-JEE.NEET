"""Multimodal YouTube Transcript & Metadata Extractor for KAI NEET/JEE Lecture Analysis."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_YT_REGEX = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def extract_youtube_id(text: str) -> str | None:
    if not text:
        return None
    m = _YT_REGEX.search(text)
    return m.group(1) if m else None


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
