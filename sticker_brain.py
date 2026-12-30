"""KAI Smart Visual Sticker Brain — OLIVIA-grade Vision Curation & Contextual Picking for KAI."""

from __future__ import annotations

import logging
import random
import re
import shutil
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path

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

# Off-mindset filter: reject cheesy romance, kawaii/baby spam, or soft cringe that clashes with KAI's Egoist mind
_OFF_MINDSET_RE = re.compile(
    r"\b(kiss|kissing|hug|hugging|cuddle|romantic|romance|love you|i love|baby|cutie|sweetheart|darling|husband|wife|"
    r"babe|flirt|flirting|crush|valentine|wedding|marry|heart eyes|blushing hard|uwu|kawaii|good morning love|miss you)\b",
    re.IGNORECASE,
)
_OFF_MINDSET_EMOJIS = {"😘", "😍", "🥰", "💕", "💖", "💗", "💓", "💞", "💝", "❤️", "❤️‍🔥", "🌹", "🫶", "🥺", "💋", "🥵", "💑", "💏", "😻"}

KAI_STICKER_CURATION_PROMPT = (
    "You are strictly curating the sticker brain of KAI — a 50/50 fusion of **Ego Jinpachi (Blue Lock)** and **Kiyotaka Ayanokoji (Classroom of the Elite)** for NEET & JEE.\n"
    "Inspect this Telegram sticker ruthlessly:\n"
    "1) If it has ANY 18+/NSFW, vulgarity, gaali, promo/ad/watermark -> reply ONLY: UNSAFE\n"
    "2) If it is cheesy romantic, kissing/hugging/hearts, cute-baby/kawaii uwu, overly soft/needy, random spam, or DOES NOT fit a cold, razor-sharp, intimidating genius egoist mindset -> start with '[SKIP] '.\n"
    "3) ONLY if it genuinely fits KAI's cold, commanding, sharp, savage, smirk, deadpan-stare, dark-humor, Blue-Lock/anime badass, or locked-in study-grind vibe -> start with '[SAVE] '.\n"
    "After '[SAVE] ' or '[SKIP] ', write ONE crisp sentence (max 18 words) describing the exact expression AND situation (e.g., 'ego_crush: cold glare for lazy excuses', 'smirk: calm win', 'deadpan: unimpressed stare', 'grind: locked-in focus')."
)

KAI_STICKER_PICK_PROMPT = (
    "You are KAI (Ego Jinpachi x Kiyotaka Ayanokoji). Pick ONE sticker ONLY when it lands like a real human reaction in this exact situation.\n"
    "Rules:\n"
    "- Serious doubts, formulas, derivations, PDF/voice/video solutions -> reply: NONE\n"
    "- Excuses / laziness / 'kal se padhunga' -> pick a cold glare, disappointed deadpan, or ruthless reality-check sticker.\n"
    "- Savage roast / funny fumble -> pick a dry smirk or dark-humor reaction sticker.\n"
    "- Earned win / real grind / streak flex -> pick a calm respect, nod, or subtle smirk sticker.\n"
    "- If NONE of the stickers truly fit the exact emotion -> reply: NONE (never force a random sticker!).\n"
    "- Reply with ONLY the single number (e.g. '3') or 'NONE'."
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


def is_off_mindset_sticker(desc: str, emoji: str = "", set_name: str = "") -> bool:
    """Return True if a sticker is overly romantic/kawaii/soft and clashes with KAI's Ego Jinpachi x Ayanokoji mindset."""
    if (emoji or "").strip() in _OFF_MINDSET_EMOJIS:
        return True
    blob = f"{desc or ''} {set_name or ''}".strip()
    if blob and _OFF_MINDSET_RE.search(blob):
        return True
    return False


def extract_sticker_pack_name(text: str) -> str | None:
    """Extract Telegram sticker pack short name from a direct t.me/addstickers/<name> URL."""
    if not text:
        return None
    m = re.search(r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/addstickers/([A-Za-z0-9_]+)", text, re.IGNORECASE)
    return m.group(1).strip() if m else None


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
    """Download sticker visual frame (static webp, webm 2x2 grid, or thumbnail) for 1-call Vision."""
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
    Use Vision to inspect a sticker and decide if it fits KAI's smart, cool & occasionally cute personality.
    Returns (should_save, clean_description).
    """
    from ai_engine import _call_gemini

    emoji = getattr(sticker_obj, "emoji", "") or ""
    set_name = getattr(sticker_obj, "set_name", "") or ""
    if is_unsafe_sticker("", emoji, set_name):
        return False, "UNSAFE"
    if not force_save and is_off_mindset_sticker("", emoji, set_name):
        return False, "Skipped (off KAI Egoist mindset)"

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
                if is_off_mindset_sticker(txt, emoji, set_name):
                    return False, txt.replace("[SKIP]", "").replace("[SAVE]", "").strip() or "Skipped (off KAI mindset)"
                upper = txt.upper()
                if upper.startswith("[SKIP]"):
                    clean = txt[6:].strip()
                    return False, clean
                if upper.startswith("[SAVE]"):
                    return True, txt[6:].strip()
                return True, txt
        except Exception as exc:
            logger.debug("Vision sticker filter failed: %s", exc)

    # Without vision (or when Gemini is rate-limited): still allow Owner-imported packs & manual adds
    fallback_desc = f"Expressive {emoji or 'cool'} reaction sticker from {set_name or 'curated pack'}"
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


async def import_sticker_pack(bot, pack_name_or_url: str, max_stickers: int = 30) -> tuple[int, int, int]:
    """
    Import a Telegram sticker pack from a direct link or pack name.
    Uses Vision when available and cleanly falls back to emoji/pack metadata for Owner-chosen packs
    (always rejecting unsafe/vulgar stickers).
    Returns (saved_count, scanned_count, skipped_count).
    """
    pack = extract_sticker_pack_name(pack_name_or_url) or (pack_name_or_url or "").strip()
    if "addstickers/" in pack:
        pack = pack.split("addstickers/", 1)[1].split("?", 1)[0].strip("/")
    pack = pack.strip().lstrip("@")
    if not pack:
        raise ValueError("Invalid sticker pack name or link.")

    sset = await bot.get_sticker_set(name=pack)
    stickers = list(sset.stickers)[:max_stickers]
    saved = 0
    skipped = 0
    for st in stickers:
        # Owner explicitly chose this pack, so force_save=True keeps clean stickers even if Vision is offline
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
    cooldown_sec: int = 45,
    prefer_send: bool = False,
    exclude_file_id: str | None = None,
    exclude_file_unique_id: str | None = None,
) -> str | None:
    """
    Pick ONE high-taste sticker from KAI's saved Sticker Bank when it naturally fits the moment.
    Returns file_id or None.
    """
    now = time.monotonic()
    if not prefer_send and (now - _SMART_STICKER_COOLDOWN.get(chat_id, 0.0) < cooldown_sec):
        return None

    bank = [
        item for item in db.get_sticker_bank()
        if item.get("file_id")
        and item.get("file_id") != exclude_file_id
        and (not exclude_file_unique_id or item.get("file_unique_id") != exclude_file_unique_id)
        and not is_unsafe_sticker(item.get("description", ""), item.get("emoji", ""), item.get("set_name", ""))
        and not is_off_mindset_sticker(item.get("description", ""), item.get("emoji", ""), item.get("set_name", ""))
    ]
    if not bank:
        return None

    # Never send a sticker on long doubt solutions / formulas unless explicitly replying to a sticker
    if not prefer_send and len(kai_reply or "") > 320:
        return None

    recent = _RECENT_SMART_STICKERS.setdefault(chat_id, deque(maxlen=20))
    candidates = [item for item in bank if item["file_id"] not in recent] or list(bank)
    random.shuffle(candidates)
    sample = candidates[:24]

    numbered = "\n".join(
        f"{idx}. [{s.get('emoji') or '•'}] {s.get('description') or s.get('set_name', 'sticker')}"
        for idx, s in enumerate(sample, 1)
    )
    from ai_engine import ask_ai

    prompt = (
        f"User said: {(user_message or '')[:220]}\n"
        f"KAI replied: {(kai_reply or '')[:260]}\n\n"
        f"Saved KAI Stickers:\n{numbered}\n\n"
        + (
            "The user sent a sticker or playful vibe — pick the single best matching sticker number (1..N)."
            if prefer_send
            else "Reply with ONLY the number (1..N) if a sticker fits naturally, or 'NONE'."
        )
    )
    choice = await ask_ai(prompt, KAI_STICKER_PICK_PROMPT, max_tokens=12, temperature=0.35)
    if choice:
        m = re.search(r"\b(\d+)\b", choice.strip())
        if m and "NONE" not in choice.upper():
            idx = int(m.group(1))
            if 1 <= idx <= len(sample):
                fid = sample[idx - 1]["file_id"]
                recent.append(fid)
                _SMART_STICKER_COOLDOWN[chat_id] = now
                return fid

    if prefer_send and sample:
        picked = random.choice(sample)
        fid = picked["file_id"]
        recent.append(fid)
        _SMART_STICKER_COOLDOWN[chat_id] = now
        return fid
    return None
