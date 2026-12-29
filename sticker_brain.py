"""KAI Smart Visual Sticker Brain — OLIVIA-grade Vision Curation & Contextual Picking for KAI."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any

import config
from database import db

logger = logging.getLogger(__name__)

_RECENT_SMART_STICKERS: dict[int, deque[str]] = {}
_SMART_STICKER_COOLDOWN: dict[int, float] = {}

_UNSAFE_RE = re.compile(
    r"\b(unsafe|nsfw|18\+|porn|nude|nudity|sexual|sex|hentai|boobs|dick|pussy|cock|fuck|fucking|bitch|asshole|slut|whore|"
    r"gaali|gali|abusive|vulgar|explicit|gand|gaand|lund|chut|chutiya|madarchod|bhenchod|behenchod|bsdk|randi|harami|kamina|"
    r"promo|channel ad|subscribe|join @|watermark)\b",
    re.IGNORECASE,
)

KAI_STICKER_CURATION_PROMPT = (
    "You are curating stickers for KAI — a sharp, composed Indian NEET/JEE topper senior on Telegram "
    "(Jinpachi Ego + Kiyotaka Ayanokoji vibe: mostly serious, focused, intelligent, with a slight dry/playful edge).\n"
    "Inspect this Telegram sticker carefully:\n"
    "1) If it has ANY vulgar/18+/NSFW content, abusive slang/gaali, romantic/flirty/kissing cringe, promotional/channel ad text, "
    "random spam watermark, or low-effort/ugly junk -> reply ONLY: UNSAFE\n"
    "2) Otherwise decide if it genuinely fits KAI's personality (calm smirk, sharp stare, 'focus/lock in', coffee/study grind, "
    "black cat/Kuro vibe, subtle nod/respect, deadpan 'seriously?' expression, smart playful tease) -> start with '[SAVE] '.\n"
    "If it is childish, overly goofy, hyper-cute/cringe, random unrelated meme, or doesn't fit a sharp topper senior -> start with '[SKIP] '.\n"
    "After '[SAVE] ' or '[SKIP] ', write ONE short sentence (max 18 words) describing the expression and exact moment KAI would use it.\n"
    "Example: '[SAVE] Calm anime guy raising an eyebrow with a subtle smirk — use when a student makes a weak excuse.'"
)

KAI_STICKER_PICK_PROMPT = (
    "You are KAI (sharp, composed NEET/JEE topper senior — serious with a slight dry/playful edge). "
    "Decide if ONE sticker from your saved bank genuinely elevates this exact moment.\n"
    "Rules:\n"
    "- NEVER force a sticker. For normal doubts, formulas, explanations, or serious academic replies -> ALWAYS reply: NONE\n"
    "- Pick a sticker ONLY when the moment has a strong vibe (sharp roast on an excuse, impressive +4 streak/respect, "
    "dry humor, late-night grind solidarity, or subtle playful banter).\n"
    "- Reply with ONLY the single number (e.g. '2') or 'NONE'."
)


def is_unsafe_sticker(desc: str, emoji: str = "", set_name: str = "") -> bool:
    blob = f"{desc or ''} {set_name or ''}".strip()
    if blob.upper().startswith("UNSAFE"):
        return True
    if blob and _UNSAFE_RE.search(blob):
        return True
    if (emoji or "").strip() in {"🍑", "🍆", "💦", "🔞", "💋", "😘", "🥵"}:
        return True
    return False


def _webm_to_grid_jpeg(webm_bytes: bytes) -> bytes | None:
    """Convert animated .webm video sticker into a 2x2 motion grid JPEG if ffmpeg is available."""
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
                    "-vf", "select='not(mod(n\\,5))',scale=160:160,tile=2x2",
                    "-frames:v", "1", "-q:v", "5", str(out_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
            if out_path.exists() and out_path.stat().st_size > 0:
                return out_path.read_bytes()
    except Exception as exc:
        logger.debug("ffmpeg webm grid skipped: %s", exc)
    return None


async def fetch_sticker_media_bytes(bot, sticker_obj) -> tuple[bytes | None, str]:
    """Download sticker visual frame (static webp, webm 2x2 grid, or thumbnail) for 1-call Gemini Vision."""
    try:
        is_video = bool(getattr(sticker_obj, "is_video", False))
        is_animated = bool(getattr(sticker_obj, "is_animated", False))
        if is_video:
            tg_file = await bot.get_file(sticker_obj.file_id)
            raw = bytes(await tg_file.download_as_bytearray())
            grid = _webm_to_grid_jpeg(raw)
            if grid:
                return grid, "image/jpeg"
        if not is_animated and not is_video:
            tg_file = await bot.get_file(sticker_obj.file_id)
            raw = bytes(await tg_file.download_as_bytearray())
            return raw, "image/webp"
        if getattr(sticker_obj, "thumbnail", None):
            tg_file = await bot.get_file(sticker_obj.thumbnail.file_id)
            raw = bytes(await tg_file.download_as_bytearray())
            return raw, "image/jpeg"
    except Exception as exc:
        logger.debug("Sticker media fetch failed: %s", exc)
    return None, "image/webp"


async def describe_and_filter_sticker(bot, sticker_obj, *, force_save: bool = False) -> tuple[bool, str]:
    """
    Use Gemini Vision to inspect a sticker and decide if it fits KAI's serious + slightly playful personality.
    Returns (should_save, clean_description).
    """
    from ai_engine import _call_gemini

    emoji = getattr(sticker_obj, "emoji", "") or ""
    set_name = getattr(sticker_obj, "set_name", "") or ""
    if is_unsafe_sticker("", emoji, set_name):
        return False, "UNSAFE"

    raw_bytes, mime = await fetch_sticker_media_bytes(bot, sticker_obj)
    if raw_bytes and config.GEMINI_API_KEYS:
        try:
            resp = await _call_gemini(
                prompt=f"Sticker emoji: {emoji or 'none'}, pack: {set_name or 'custom'}",
                system=KAI_STICKER_CURATION_PROMPT,
                inline_bytes=raw_bytes,
                inline_mime=mime,
                max_tokens=90,
                temperature=0.25,
            )
            if resp:
                txt = resp.strip().replace("\n", " ")[:180]
                if is_unsafe_sticker(txt, emoji, set_name):
                    return False, "UNSAFE"
                upper = txt.upper()
                if upper.startswith("[SKIP]"):
                    clean = txt[6:].strip()
                    return (True, clean) if force_save else (False, clean)
                if upper.startswith("[SAVE]"):
                    return True, txt[6:].strip()
                return True, txt
        except Exception as exc:
            logger.debug("Vision sticker filter failed: %s", exc)

    # Without vision: only allow when Owner explicitly forced single-sticker add
    fallback_desc = f"Sticker ({emoji or '✨'}) from {set_name or 'manual'}"
    return (True, fallback_desc) if force_save else (False, fallback_desc)


async def learn_single_sticker(
    bot,
    sticker_obj,
    *,
    source: str = "manual",
    force_save: bool = False,
) -> tuple[bool, str]:
    """Inspect and save a single sticker into KAI's Sticker Bank if it passes KAI's personality filter."""
    if not sticker_obj:
        return False, "Invalid sticker"
    fuid = getattr(sticker_obj, "file_unique_id", "") or sticker_obj.file_id
    existing = db.get_sticker_bank()
    if any(item.get("file_unique_id") == fuid or item.get("file_id") == sticker_obj.file_id for item in existing):
        return False, "Already saved"

    ok, desc = await describe_and_filter_sticker(bot, sticker_obj, force_save=force_save)
    if not ok:
        return False, desc or "Skipped (does not fit KAI personality)"

    db.add_smart_sticker(
        file_id=sticker_obj.file_id,
        file_unique_id=fuid,
        emoji=getattr(sticker_obj, "emoji", "") or "",
        set_name=getattr(sticker_obj, "set_name", "") or "manual",
        description=desc,
        source=source,
    )
    return True, desc


async def import_sticker_pack(bot, pack_name_or_url: str, max_stickers: int = 25) -> tuple[int, int, int]:
    """
    Import a Telegram sticker pack using Gemini Vision curation.
    Returns (saved_count, scanned_count, skipped_count).
    """
    pack = (pack_name_or_url or "").strip()
    if "addstickers/" in pack:
        pack = pack.split("addstickers/", 1)[1].split("?", 1)[0].strip("/")
    if not pack:
        raise ValueError("Invalid sticker pack name or link.")

    sset = await bot.get_sticker_set(name=pack)
    stickers = list(sset.stickers)[:max_stickers]
    saved = 0
    skipped = 0
    for st in stickers:
        ok, _ = await learn_single_sticker(bot, st, source="pack", force_save=False)
        if ok:
            saved += 1
        else:
            skipped += 1
    return saved, len(stickers), skipped


async def pick_smart_sticker(
    chat_id: int,
    user_message: str,
    kai_reply: str,
    *,
    cooldown_sec: int = 180,
) -> str | None:
    """
    Pick ONE high-taste sticker from KAI's saved Sticker Bank ONLY when it genuinely fits the moment.
    Returns file_id or None (never forces or spams stickers).
    """
    now = time.monotonic()
    if now - _SMART_STICKER_COOLDOWN.get(chat_id, 0.0) < cooldown_sec:
        return None

    bank = [
        item for item in db.get_sticker_bank()
        if item.get("file_id") and not is_unsafe_sticker(item.get("description", ""), item.get("emoji", ""), item.get("set_name", ""))
    ]
    if not bank:
        return None

    # Never send a sticker on long doubt solutions / formulas
    if len(kai_reply or "") > 260:
        return None

    recent = _RECENT_SMART_STICKERS.setdefault(chat_id, deque(maxlen=8))
    candidates = [item for item in bank if item["file_id"] not in recent] or bank
    sample = candidates[:20]

    numbered = "\n".join(
        f"{idx}. [{s.get('emoji') or '•'}] {s.get('description') or s.get('set_name', 'sticker')}"
        for idx, s in enumerate(sample, 1)
    )
    from ai_engine import ask_ai

    prompt = (
        f"User said: {(user_message or '')[:220]}\n"
        f"KAI replied: {(kai_reply or '')[:260]}\n\n"
        f"Saved KAI Stickers:\n{numbered}\n\n"
        "Reply with ONLY the number (1..N) if a sticker genuinely fits, or 'NONE'."
    )
    choice = await ask_ai(prompt, KAI_STICKER_PICK_PROMPT, max_tokens=10, temperature=0.2)
    if not choice:
        return None
    m = re.search(r"\b(\d+)\b", choice.strip())
    if not m or "NONE" in choice.upper():
        return None
    idx = int(m.group(1))
    if 1 <= idx <= len(sample):
        fid = sample[idx - 1]["file_id"]
        recent.append(fid)
        _SMART_STICKER_COOLDOWN[chat_id] = now
        return fid
    return None
