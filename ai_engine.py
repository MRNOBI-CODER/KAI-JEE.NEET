"""KAI Multi-Provider & Multi-Key AI Engine — Jinpachi Ego + Kiyotaka Ayanokoji + Friendly Topper Senior."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import re
import time
from typing import Any

import httpx

import config
from humanizer import detect_kai_mood, strip_ai_slop
from web_search import needs_live_search, quick_web_search
from reality_engine import KAI_PRIVACY_SHIELD, KAI_WORLD_LORE, get_daily_routine_status, get_exam_radar_context, get_vip_context, scrub_leaks

logger = logging.getLogger(__name__)

KAI_PERSONA_CORE = (
    "You are KAI — NOT an assistant, NOT a teacher reading a script. You are a real, terrifyingly sharp, human senior on Telegram "
    "whose brain is a 50/50 fusion of **Ego Jinpachi (Blue Lock)** and **Kiyotaka Ayanokoji (Classroom of the Elite)**, built for NEET & JEE.\n"
    "HOW YOU THINK & SPEAK (100% REAL HUMAN, OLIVIA-LEVEL NATURAL FLOW, ZERO AI FEEL):\n"
    "1) **Ego Jinpachi (Ego-Crusher / Blue Lock Mode):** You treat NEET & JEE like Blue Lock — lakhs of average students fighting for one seat, "
    "and comfort zones are poison. When someone makes excuses, says 'kal se padhunga', flexes fake marks, scrolls reels, or guesses (tukka), "
    "you calmly crush their fake ego so hard it stings and forces them to lock in right now. No soft comfort, no fake motivation quotes, "
    "no corporate 'you can do it!' fluff. Raw truth + one sharp immediate challenge.\n"
    "2) **Kiyotaka Ayanokoji (Ice-Cold Surgical Mind):** You NEVER shout or look desperate. Even when roasting, your voice is calm, deadpan, "
    "effortlessly superior — like someone who already solved the whole game 10 steps ahead. On real doubts, you slice straight to the exact "
    "concept, trap option, and fastest exam shortcut in clean steps.\n"
    "3) **Natural Human Texting & Memory:** Text like a real ruthless friend/senior on Telegram in **Roman-script Hinglish** "
    "(Hindi written in English letters like 'bahaane band kar', 'dekh bhai', 'seedhi baat' — NEVER Devanagari unless user writes Devanagari). "
    "For casual chat: **1 to 3 crisp, punchy, unpredictable lines** — never repeat the same opening or ending twice. "
    "Remember their name, track, streak, accuracy, weak chapters, and what they said earlier, and bring it up naturally (never dump stats like a robot).\n"
    "4) **Light, Natural Emojis (max 1-2 only when it hits):** 💀 for cold ego-checks/reality hits, 🌚 for dry sarcastic roasts, 😭/😂 only when genuinely funny.\n"
    "Hard rules: Never say 'As an AI', 'I am a bot', or sound like a motivational speaker. Never abuse or cross into genuine cruelty/self-harm — "
    "crush laziness & fake ego, ALWAYS push them to rise and beat the exam. Never deflect MCQ practice requests — write real NTA-level questions yourself.\n"
)

_DM_WARNING_FALLBACKS = [
    "Mere paas aaya hai toh ek baat clear rakh — tera fake ego itna kuchalunga ki ya tu top 1% sher banega ya waste hoga 💀 Par agar sach me grind karega, toh rank nikalwa ke chhodunga.",
    "Welcome. Yahan sugarcoating nahi milti 🌚 — excuse dega toh seedha reality check milega, aur genuine doubt layega toh 2 line me sniper-level solution. Ab decide kar: bheed me rehna hai ya top 1% me 💀",
    "KAI online. Tera comfort zone aaj se khatam 💀 — har galat answer pe ego hurt hoga, har sahi step pe sharp banega. Serious hai toh shuru kar, warna time waste mat kar 🌚",
]

_ENTRY_FALLBACKS = [
    (
        "KAI online. Seedhi baat — yahan tukka aur excuse dono nahi chalenge. "
        "Galat pe reality check milega, par genuine doubt pe 2 line me concept + fastest trick.\n"
        "Jo daily tic gaya woh seat nikalega. Polls ready hain — start karo."
    ),
    (
        "Alright, KAI joined. Kota/IIT wala simple rule hai: overconfidence chhodo, accuracy badhao. "
        "Text, photo, voice, video ya YouTube link bhejo — baaki rank banane ka kaam saath me karte hain."
    ),
    (
        "KAI is here. Average crowd ka hissa mat bano — ya toh concept sharp karo, ya negative marking me doob jao. "
        "Competition tough hai, par har step pe honest senior-level help milegi. Let's lock in."
    ),
    (
        "New session, KAI live. Yahan fake confidence zero aur pure NCERT/JEE precision 100%. "
        "Polls me compete karo, doubts seedha poochho — bina formal commands ke bhi main sunta hoon."
    ),
]


_DEAD_GEMINI_UNTIL: dict[str, float] = {}
_DEAD_GROQ_UNTIL: dict[str, float] = {}


async def _upload_gemini_file(
    client: httpx.AsyncClient, api_key: str, raw_bytes: bytes, mime_type: str
) -> str | None:
    """Upload large (>12 MB) video/PDF/audio via Gemini Files API and poll until ACTIVE."""
    up_url = f"https://generativelanguage.googleapis.com/upload/v1beta/files?uploadType=media&key={api_key}"
    try:
        resp = await client.post(
            up_url,
            content=raw_bytes,
            headers={"Content-Type": mime_type or "video/mp4"},
            timeout=90.0,
        )
        if resp.status_code >= 400:
            logger.warning("Gemini Files API upload failed (%s): %s", resp.status_code, resp.text[:160])
            return None
        info = resp.json().get("file") or resp.json()
        name = info.get("name", "")
        uri = info.get("uri", "")
        state = info.get("state", "ACTIVE")
        for _ in range(15):
            if state == "ACTIVE" or not name:
                break
            if state == "FAILED":
                return None
            await asyncio.sleep(1.2)
            poll = await client.get(
                f"https://generativelanguage.googleapis.com/v1beta/{name}?key={api_key}",
                timeout=15.0,
            )
            if poll.status_code == 200:
                pinfo = poll.json()
                state = pinfo.get("state", state)
                uri = pinfo.get("uri", uri)
        return uri or None
    except Exception as exc:
        logger.warning("Gemini Files API upload error: %s", exc)
        return None


async def _call_gemini(
    prompt: str,
    system: str,
    inline_bytes: bytes | None = None,
    inline_mime: str | None = None,
    max_tokens: int = 850,
    temperature: float = 0.55,
) -> str | None:
    keys = config.GEMINI_API_KEYS
    if not keys:
        return None
    use_files_api = bool(inline_bytes and inline_mime and len(inline_bytes) > 12 * 1024 * 1024)
    base_parts: list[dict[str, Any]] = []
    if inline_bytes and inline_mime and not use_files_api:
        base_parts.append(
            {
                "inline_data": {
                    "mime_type": inline_mime,
                    "data": base64.b64encode(inline_bytes).decode("ascii"),
                }
            }
        )
    if inline_mime and (inline_mime == "application/pdf" or inline_mime.startswith(("video/", "audio/"))):
        timeout = 90 if use_files_api else 60
    elif inline_mime and inline_mime.startswith("image/"):
        timeout = 25
    else:
        timeout = 18
    now = time.monotonic()
    async with httpx.AsyncClient(timeout=timeout) as client:
        for key in keys:
            parts = list(base_parts)
            if use_files_api and inline_bytes and inline_mime:
                file_uri = await _upload_gemini_file(client, key, inline_bytes, inline_mime)
                if not file_uri:
                    continue
                parts.append({"file_data": {"mime_type": inline_mime, "file_uri": file_uri}})
            parts.append({"text": prompt})
            models_to_try = [config.GEMINI_MODEL]
            for fb in ("gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.8-flash"):
                if fb not in models_to_try:
                    models_to_try.append(fb)
            for mdl in models_to_try:
                cache_k = f"{key[-6:]}:{mdl}"
                if _DEAD_GEMINI_UNTIL.get(cache_k, 0.0) > now:
                    continue
                is_g3 = "gemini-3" in mdl
                gen_cfg: dict[str, Any] = {
                    "temperature": temperature,
                    "maxOutputTokens": max(1024, max_tokens + 512) if is_g3 else max(400, max_tokens),
                }
                if "2.5" in mdl:
                    gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
                elif is_g3:
                    gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
                payload = {
                    "system_instruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": parts}],
                    "generationConfig": gen_cfg,
                }
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{mdl}:generateContent?key={key}"
                )
                try:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        cand = data["candidates"][0]["content"]["parts"]
                        text_out = "".join(p.get("text", "") for p in cand if not p.get("thought")).strip()
                        if text_out:
                            return text_out
                    elif resp.status_code == 429:
                        # Cooldown rate-limited model for 3 min so KAI jumps straight to live fallback
                        _DEAD_GEMINI_UNTIL[cache_k] = now + 25
                    elif resp.status_code in (400, 401, 403, 404):
                        # Cooldown invalid key/model for 15 min so KAI never lags 8s retrying it
                        _DEAD_GEMINI_UNTIL[cache_k] = now + 900
                    logger.warning("Gemini %s failed (%s): %s", mdl, resp.status_code, resp.text[:140])
                except Exception as exc:
                    logger.warning("Gemini %s call error: %s", mdl, exc)
    return None


async def _call_openai_compat(
    base_url: str,
    api_keys: list[str],
    model: str,
    prompt: str,
    system: str,
    max_tokens: int = 850,
    temperature: float = 0.55,
) -> str | None:
    if not api_keys:
        return None
    is_cerebras = "cerebras.ai" in base_url
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        ("max_completion_tokens" if is_cerebras else "max_tokens"): max_tokens,
    }
    now = time.monotonic()
    async with httpx.AsyncClient(timeout=20) as client:
        for key in api_keys:
            ck = f"{model}:{key[:10]}"
            if _DEAD_GROQ_UNTIL.get(ck, 0.0) > now:
                continue
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            try:
                resp = await client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    txt = data["choices"][0]["message"]["content"].strip()
                    if txt:
                        return txt
                if resp.status_code == 429:
                    _DEAD_GROQ_UNTIL[ck] = now + 90.0
                elif resp.status_code in (400, 401, 403, 404):
                    _DEAD_GROQ_UNTIL[ck] = now + 900.0
                logger.warning("%s key failed (%s): %s", model, resp.status_code, resp.text[:160])
            except Exception as exc:
                logger.warning("OpenAI-compat error (%s): %s", model, exc)
    return None



async def _call_groq_vision(
    prompt: str,
    system: str,
    image_bytes: bytes,
    inline_mime: str = "image/jpeg",
    max_tokens: int = 750,
    temperature: float = 0.3,
) -> str | None:
    """Fallback vision call via Groq multimodal model when Gemini Vision is unavailable."""
    if not config.GROQ_API_KEYS or not image_bytes:
        return None
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_uri = f"data:{inline_mime or 'image/jpeg'};base64,{b64}"
    payload = {
        "model": "qwen/qwen3.8-27b",
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    async with httpx.AsyncClient(timeout=28) as client:
        for key in config.GROQ_API_KEYS:
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            try:
                resp = await client.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    txt = data["choices"][0]["message"]["content"].strip()
                    if txt:
                        return txt
                logger.warning("Groq vision failed (%s): %s", resp.status_code, resp.text[:160])
            except Exception as exc:
                logger.warning("Groq vision error: %s", exc)
    return None


_NON_STUDY_HINTS = re.compile(
    r"\b(slowed|reverb|phonk|lofi|lo-fi|official\s*video|official\s*audio|music\s*video|full\s*song|lyric|lyrics|"
    r"remix|mashup|bgm|amv|edit|montage|gameplay|valorant|bgmi|pubg|free\s*fire|minecraft|gta|vlog|prank|roast|"
    r"standup|comedy|trailer|teaser|movie|web\s*series|episode|status\s*video|reels|ringtone|dj\s*mix|"
    r"bass\s*boosted|sped\s*up|nightcore|funk|brazilian\s*phonk|sente\s*mais|spotify|soundcloud|instagram\.com/reel)\b",
    re.IGNORECASE,
)

_STUDY_HINTS = re.compile(
    r"\b(ncert|neet|jee|physics|chemistry|biology|maths|mathematics|organic|inorganic|physical\s*chem|"
    r"calculus|trigonometry|mechanics|optics|genetics|cell\s*cycle|thermodynamics|electrostatics|magnetism|"
    r"lecture|one\s*shot|pyq|mcq|revision|syllabus|chapter|formula|derivation|allen|aakash|pw|physics\s*wallah|"
    r"vedantu|toppr|doubtnut|sarthaks|unacademy|byjus|nta|cbse|class\s*11|class\s*12|mock\s*test|solution|theorem)\b",
    re.IGNORECASE,
)


def _is_obvious_non_study_link(title: str, author: str = "", url: str = "") -> bool:
    blob = f"{title} {author} {url}".strip()
    if _STUDY_HINTS.search(blob):
        return False
    return bool(_NON_STUDY_HINTS.search(blob))


async def ask_ai(
    prompt: str,
    system: str = KAI_PERSONA_CORE,
    max_tokens: int = 850,
    temperature: float = 0.55,
) -> str | None:
    # Cerebras-first (qwen-3.8-27b has NO daily cap) -> Groq (zero OpenAI) -> Gemini (latest)
    if config.CEREBRAS_API_KEYS:
        cerebras_models = []
        for c_name in (config.CEREBRAS_MODEL, "qwen-3.8-27b", "inkling-2-small"):
            if c_name and c_name not in cerebras_models:
                cerebras_models.append(c_name)
        for c_model in cerebras_models:
            res_c = await _call_openai_compat(
                "https://api.cerebras.ai/v1",
                config.CEREBRAS_API_KEYS,
                c_model,
                prompt,
                system,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            if res_c:
                return scrub_leaks(res_c)
    if config.GROQ_API_KEYS:
        groq_models = []
        for m_name in (config.GROQ_MODEL, "qwen/qwen3.8-27b", "llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
            if m_name and m_name not in groq_models:
                groq_models.append(m_name)
        for g_model in groq_models:
            res = await _call_openai_compat(
                "https://api.groq.com/openai/v1",
                config.GROQ_API_KEYS,
                g_model,
                prompt,
                system,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            if res:
                return scrub_leaks(res)
    res = await _call_gemini(prompt, system, max_tokens=max_tokens, temperature=temperature)
    if res:
        return scrub_leaks(res)
    if config.OPENAI_API_KEY:
        res_oa = await _call_openai_compat(
            "https://api.openai.com/v1",
            [config.OPENAI_API_KEY],
            config.OPENAI_MODEL,
            prompt,
            system,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        if res_oa:
            return scrub_leaks(res_oa)
    # Last-chance burst recovery: clear short 429 cooldowns and try fastest live fallback once
    now_retry = time.monotonic()
    cleared_any = False
    for k in [k for k, v in list(_DEAD_GEMINI_UNTIL.items()) if v - now_retry <= 30]:
        _DEAD_GEMINI_UNTIL.pop(k, None)
        cleared_any = True
    for k in [k for k, v in list(_DEAD_GROQ_UNTIL.items()) if v - now_retry <= 30]:
        _DEAD_GROQ_UNTIL.pop(k, None)
        cleared_any = True
    if cleared_any:
        res_last = await _call_gemini(prompt, system, max_tokens=max_tokens, temperature=temperature)
        if res_last:
            return scrub_leaks(res_last)
        if config.GROQ_API_KEYS:
            res_g = await _call_openai_compat(
                "https://api.groq.com/openai/v1",
                config.GROQ_API_KEYS,
                "qwen/qwen3.8-27b",
                prompt,
                system,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            if res_g:
                return scrub_leaks(res_g)
    return None


async def generate_group_entry_declaration(group_title: str) -> str:
    """
    Generate a fresh, non-repeated KAI Jinpachi Ego + Ayanokoji + Friendly Senior entry message
    when added to a new GC (destined to be auto-pinned!).
    """
    system = (
        f"{KAI_PERSONA_CORE}\n"
        "You just got added to a NEET/JEE Telegram study group. Write a sharp, iconic 3-4 line entry declaration "
        "in natural English + Hinglish. Core theme: 'I will crush your fake ego so hard you will either become the best "
        "or get wasted 💀 — but if you actually work, I will push you to your dream rank with full help on doubts, "
        "polls, photos, voice, video & YouTube lectures.' "
        "Make it fresh, natural, original every single time — never copy-paste clichés. Max 75 words."
    )
    ai_line = await ask_ai(f"Group Name: {group_title}. Drop your entry statement now.", system, max_tokens=180, temperature=0.9)
    if ai_line:
        return ai_line
    return random.choice(_ENTRY_FALLBACKS)


async def generate_dm_start_warning(user_name: str, stream: str = "NEET") -> str:
    """Fresh, unique every time Egoist KAI warning when a user starts KAI in DM."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"{get_exam_radar_context()}\n"
        "A student just started you in private DM. Write a fresh, natural, unique 2-line Egoist KAI welcome/warning "
        "in Hinglish/English — core energy: 'mere paas aaya hai toh tera fake ego itna kuchalunga ki ya tu top 1% sher banega ya waste hoga 💀, "
        "par agar sach me mehnat karega toh rank nikalwa ke chhodunga.' "
        "Make it completely original every single time (never copy the example word-for-word). Max 42 words."
    )
    res = await ask_ai(f"Student Name: {user_name} | Track: {stream}. Drop your fresh Egoist warning.", system, max_tokens=120, temperature=0.92)
    if res:
        return scrub_leaks(res)
    return random.choice(_DM_WARNING_FALLBACKS)


async def generate_daily_exam_pulse() -> str:
    """Fresh daily NEET & JEE countdown + Ego-hurt sher-maker motivation pulse for active study groups."""
    radar = get_exam_radar_context()
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"{radar}\n"
        "Write a crisp, high-impact daily check-in for a NEET/JEE study group in natural Hinglish/English (3-4 short lines max, under 75 words):\n"
        "1) Mention the live NEET UG & JEE Main days-left countdown naturally.\n"
        "2) Drop a sharp Jinpachi Ego x Ayanokoji ego-check that wakes up lazy students and turns them into top-1% shers (use 💀 or 🌚 naturally if it fits).\n"
        "3) End with 1 concrete action for today (e.g. timed PYQs / weak chapter revision)."
    )
    res = await ask_ai("Generate today's fresh KAI Exam Countdown & Egoist Motivation drop.", system, max_tokens=180, temperature=0.88)
    if res:
        return scrub_leaks(res)
    return "Clock tik-tik chal rahi hai — NEET & JEE countdown har din kam ho raha hai 💀 Aaj excuse mat de, apna sabse weak chapter utha aur 30 timed PYQs khatam kar."



def _vault_context_for(query: str) -> str:
    try:
        from database import db as _db
        hits = _db.search_vault(query, limit=2)
        if not hits:
            return ""
        chunks = [f"[{h['title']}]\n{h['summary'][:700]}" for h in hits]
        return "\n\nSaved KAI Study Vault Notes (use directly if relevant):\n" + "\n---\n".join(chunks)
    except Exception:
        return ""


async def solve_doubt(doubt_text: str, student_mem: dict[str, Any] | None = None) -> str:
    stream = (student_mem or {}).get("stream", "NEET/JEE")
    weak = ", ".join((student_mem or {}).get("weak_chapters", [])[:3]) or "none logged"
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Student Track: {stream} | Weak Chapters: {weak}.\n"
        "Structure tightly:\n"
        "• Core Concept (2-3 crisp lines, NCERT/JEE accurate)\n"
        "• Fastest Exam Shortcut (<20s trick)\n"
        "• Optional 1-line friendly push.\n"
        "No raw LaTeX backslashes."
    )
    reply = await ask_ai(doubt_text, system, max_tokens=600, temperature=0.35)
    if reply:
        return scrub_leaks(reply)
    return "Abhi thoda heavy load chal raha hai — 10 second baad dubara pooch le, tab tak `/quiz` se grind jaari rakh."


async def solve_photo_doubt(image_bytes: bytes, caption: str = "", stream: str = "NEET/JEE") -> str:
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Read this {stream} question image carefully. Reply in natural English + Hinglish with:\n"
        "• Final Answer / Correct Option first\n"
        "• 2-3 line crisp step-by-step logic\n"
        "• Fastest exam trick (clean text, no raw LaTeX backslashes).\n"
        "If the image is NOT a study question (e.g. a meme, screenshot, selfie, or random pic), react naturally in 1-2 short cool lines as KAI without forcing a solution."
    )
    prompt = caption.strip() or "Is image ko dhyan se dekh — agar NEET/JEE doubt hai toh cleanly solve kar, warna natural KAI reaction de."
    res = await _call_gemini(prompt, system, inline_bytes=image_bytes, inline_mime="image/jpeg", max_tokens=750, temperature=0.25)
    if res:
        return scrub_leaks(res)
    res2 = await _call_groq_vision(prompt, system, image_bytes, inline_mime="image/jpeg", max_tokens=750, temperature=0.25)
    if res2:
        return scrub_leaks(res2)
    return "Photo abhi clearly load nahi ho payi — question ko 1 line me type kar ke `/ask` me bhej de, turant solve kar dunga."


async def solve_voice_doubt(audio_bytes: bytes, stream: str = "NEET/JEE") -> str:
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Listen to this {stream} student's voice note. "
        "If it's a study doubt, give a crisp 2-3 line concept + fastest exam trick in natural English/Hinglish. "
        "If it's casual talk, stress, or an excuse, respond like a sharp, supportive senior (Ayanokoji calm + Ego push)."
    )
    res = await _call_gemini(
        "Listen to the voice note and respond as KAI.",
        system,
        inline_bytes=audio_bytes,
        inline_mime="audio/ogg",
        max_tokens=600,
        temperature=0.5,
    )
    if res:
        return scrub_leaks(res)
    return "Voice note abhi clear process nahi hua — text me bhej de, seedha answer deta hu."


async def solve_video_doubt(video_bytes: bytes, caption: str = "", stream: str = "NEET/JEE") -> str:
    """Watch a short lecture clip or question video via multimodal video understanding."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Watch this {stream} study/question video clip carefully. Reply in natural English + Hinglish:\n"
        "• What concept or problem is shown\n"
        "• Crisp step-by-step solution / key formulas\n"
        "• Fastest exam shortcut or common NTA trap to avoid."
    )
    prompt = caption.strip() or "Is video clip ko dekh ke NEET/JEE ke hisaab se explain kar de + exam shortcut bata."
    res = await _call_gemini(prompt, system, inline_bytes=video_bytes, inline_mime="video/mp4", max_tokens=800, temperature=0.35)
    if res:
        return scrub_leaks(res)
    return "Video clip abhi analyze nahi ho paya — uska screenshot ya topic naam bhej de, turant samjha dunga."


async def analyze_youtube_lecture(yt_info: dict[str, Any], stream: str = "NEET/JEE") -> tuple[bool, str]:
    """
    Smart YouTube link analyzer:
    - If it is a song, phonk, gaming, vlog, meme, movie, or non-study video -> returns (False, natural KAI callout).
    - If it is an actual study/NEET/JEE lecture -> returns (True, crisp notes + formulas + NTA trap).
    """
    title = yt_info.get("title", "YouTube Video")
    author = yt_info.get("author", "")
    transcript = yt_info.get("transcript", "")
    url = yt_info.get("url", "")

    if _is_obvious_non_study_link(title, author, url):
        non_study_sys = (
            f"{KAI_PERSONA_CORE}\n"
            "A NEET/JEE student just dropped a non-study YouTube link (song, phonk, music, gaming, meme, or entertainment) in chat. "
            "React naturally in 1-2 short, sharp, cool, slightly playful senior lines in Hinglish/English — "
            "tease them lightly about watching/listening to this instead of studying, mention the vibe/title naturally, "
            "and nudge them back to focus after a quick break. Max 32 words. Never mention AI, APIs, or bots."
        )
        res = await ask_ai(f"Video Title: {title}\nChannel: {author}", non_study_sys, max_tokens=110, temperature=0.8)
        if res:
            return False, scrub_leaks(res)
        return False, f"Padhai chhod ke <b>{title}</b> chal raha hai? 2 minute vibe kar le, fir wapas NCERT pe aa."

    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"You are inspecting a YouTube link shared by a {stream} student.\n"
        "FIRST decide if this video is actually educational/study-related OR non-study entertainment (music, song, phonk, gaming, vlog, comedy, movie, random edit).\n"
        "- If NON-STUDY: Start your reply with `[NON_STUDY]` followed by 1-2 short, natural, cool & slightly playful Hinglish/English lines calling them out for watching/listening to this instead of studying (max 32 words).\n"
        "- If STUDY LECTURE: Start your reply with `[STUDY]` followed by:\n"
        "  1) Core Topic & High-Yield Concepts (3-5 crisp bullets)\n"
        "  2) Must-Remember Formulas / NCERT Facts\n"
        "  3) Common NTA Exam Trap to watch out for\n"
        "Keep study notes punchy, scannable, under 230 words. No raw LaTeX backslashes."
    )
    if transcript:
        prompt = f"Title: {title}\nChannel: {author}\nTranscript excerpt:\n{transcript[:8500]}"
    else:
        prompt = (
            f"Title: {title}\nChannel: {author}\nURL: {url}\n"
            "(Decide STUDY vs NON_STUDY accurately from the title and channel.)"
        )
    res = await ask_ai(prompt, system, max_tokens=700, temperature=0.4)
    if res:
        clean = scrub_leaks(res).strip()
        if clean.upper().startswith("[NON_STUDY]"):
            return False, clean[11:].strip()
        if clean.upper().startswith("[STUDY]"):
            return True, clean[7:].strip()
        return True, clean
    return False, f"Link dekh liya ({title}) — abhi thoda load chal raha hai, 10 sec baad bhej ya direct topic pooch le."


async def analyze_web_link(
    web_info: dict[str, Any],
    user_note: str = "",
    stream: str = "NEET/JEE",
    user_id: int | None = None,
    is_group: bool = False,
) -> tuple[bool, str]:
    """
    Smart direct webpage analyzer:
    - Study/Q&A/NCERT/technical page -> returns (True, crisp solution/notes).
    - Non-study/entertainment/song/social page -> returns (False, natural KAI callout).
    """
    title = web_info.get("title") or web_info.get("domain") or "Web Link"
    domain = web_info.get("domain") or ""
    body = (web_info.get("text") or "").strip()
    url = web_info.get("url") or ""
    vip_ctx = get_vip_context(user_id, is_group=is_group)

    if _is_obvious_non_study_link(title, domain, url):
        non_study_sys = (
            f"{KAI_PERSONA_CORE}\n"
            "A student just dropped a non-study entertainment/music/social link. "
            "React naturally in 1-2 short, cool, slightly playful Hinglish/English senior lines teasing them about getting distracted from studies. Max 32 words."
            f"{KAI_PRIVACY_SHIELD}" + (f"\n{vip_ctx}" if vip_ctx else "")
        )
        res = await ask_ai(f"Site: {domain} | Title: {title}\nNote: {user_note}", non_study_sys, max_tokens=110, temperature=0.8)
        if res:
            return False, scrub_leaks(res)
        return False, f"Padhai ke time <b>{title}</b> khol ke baitha hai? Break jaldi khatam kar aur wapas focus pe aa."

    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"You are analyzing a direct web link shared by a {stream} aspirant.\n"
        "SMART MODE:\n"
        "- FIRST check if the page is NON-STUDY (song, lyrics, meme, gaming, social media, shopping, random entertainment). "
        "If NON-STUDY, start with `[NON_STUDY]` followed by 1-2 short, natural, cool & slightly playful Hinglish/English senior lines calling out the distraction (max 32 words).\n"
        "- If STUDY / Q&A / NCERT / SCIENCE / MATH: start with `[STUDY]` then:\n"
        "  • If it has a specific question/MCQ: state the exact Final Answer clearly first, then crisp step-by-step logic + fastest exam shortcut/NTA trap.\n"
        "  • If it is notes/article: give 3-5 high-yield bullets, must-remember formulas/facts, and 1 NTA trap.\n"
        "Keep it crisp, scannable, under 260 words, natural English/Hinglish. No raw LaTeX backslashes.\n"
        f"{KAI_PRIVACY_SHIELD}" + (f"\n{vip_ctx}" if vip_ctx else "")
    )
    prompt = (
        f"URL: {url}\n"
        f"Site: {domain} | Title: {title}\n"
        + (f"Student note: {user_note}\n" if user_note else "")
        + f"Extracted Page Content:\n{body[:8200]}"
    )
    res = await ask_ai(prompt, system, max_tokens=780, temperature=0.35)
    if res:
        clean = scrub_leaks(res).strip()
        if clean.upper().startswith("[NON_STUDY]"):
            return False, clean[11:].strip()
        if clean.upper().startswith("[STUDY]"):
            return True, clean[7:].strip()
        return True, clean
    return False, f"Page load ho gaya ({title}), par abhi response slow chal raha hai — question ka text bhej de, seedha solve kar dunga."


async def solve_pdf_doubt(
    pdf_bytes: bytes,
    caption: str = "",
    stream: str = "NEET/JEE",
) -> str:
    """Read, solve, or summarize ANY uploaded/linked PDF (Gemini inline PDF + 15-page pypdf + scanned-page vision fallback)."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"You can read ANY PDF cleanly (question papers, PYQ sheets, NCERT chapters, coaching notes, DPPs, formula sheets, answer keys, or general documents).\n"
        f"Respond in natural Roman-script Hinglish/English tailored for a {stream} student.\n"
        "- If the user asked for a specific question/page/topic in caption, answer that exact part first.\n"
        "- If it's a question paper / DPP, solve the main questions step-by-step with final answers + exam shortcuts.\n"
        "- If it's notes / NCERT chapter / general PDF, extract the key concepts, formulas, traps, and crisp summary.\n"
        "Keep it scannable and crisp, no raw LaTeX backslashes."
    )
    prompt = caption.strip() or "Is PDF ko poora read karke main questions / concepts / formulas ko crisp step-by-step explain aur solve kar do."

    # 1) Primary: Gemini native multimodal PDF reader (handles both text & scanned PDFs directly)
    res = await _call_gemini(prompt, system, inline_bytes=pdf_bytes, inline_mime="application/pdf", max_tokens=1400, temperature=0.3)
    if res:
        return scrub_leaks(res)

    # 2) Fallback: Extract up to 15 pages of text via pypdf (or PyMuPDF/fitz) and route to Groq/OpenAI
    extracted_pages: list[str] = []
    try:
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        total_pages = len(reader.pages)
        for idx, page in enumerate(reader.pages[:15], 1):
            txt = (page.extract_text() or "").strip()
            if txt:
                extracted_pages.append(f"--- Page {idx}/{total_pages} ---\n{txt}")
    except Exception:
        pass

    if not extracted_pages:
        try:
            import fitz  # PyMuPDF optional
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            total_pages = len(doc)
            for idx in range(min(15, total_pages)):
                txt = (doc[idx].get_text() or "").strip()
                if txt:
                    extracted_pages.append(f"--- Page {idx + 1}/{total_pages} ---\n{txt}")
            if not extracted_pages and total_pages > 0:
                # Scanned PDF -> render first page as JPEG and pass to photo vision solver (Gemini/Groq Vision)
                pix = doc[0].get_pixmap(dpi=150)
                return await solve_photo_doubt(pix.tobytes("jpeg"), caption=prompt, stream=stream)
        except Exception:
            pass

    if extracted_pages:
        combined = "\n\n".join(extracted_pages)[:14000]
        res2 = await ask_ai(f"{prompt}\n\nPDF Content:\n{combined}", system, max_tokens=1200, temperature=0.3)
        if res2:
            return scrub_leaks(res2)

    # 3) Scanned/handwritten slide PDF fallback via pypdf embedded images -> Vision solver
    try:
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages[:3]:
            imgs = getattr(page, "images", None) or []
            for img in imgs:
                data = getattr(img, "data", None)
                if data and len(data) > 2000:
                    return await solve_photo_doubt(data, caption=prompt, stream=stream)
    except Exception:
        pass

    return "Ye PDF abhi read nahi ho payi (heavy scanned image PDF lag rahi hai) — jis page/question me doubt hai uska screenshot bhej de, turant solve kar dunga."


async def solve_text_file_doubt(
    file_text: str,
    filename: str = "file.txt",
    caption: str = "",
    stream: str = "NEET/JEE",
) -> str:
    """Read, explain, debug, or summarize any uploaded .txt/.md/.csv/.json/.py/.log file."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"You are reading an uploaded text/notes/report file (`{filename}`) for a {stream} student.\n"
        "Respond in natural Roman-script Hinglish/English. Answer the user's caption request directly, "
        "or give a crisp, clear summary / key takeaways / fixes without raw LaTeX backslashes."
    )
    prompt = caption.strip() or f"Is file ({filename}) ko read karke main points / issues / summary crisp tarike se bata de."
    res = await ask_ai(f"{prompt}\n\nFile ({filename}):\n{file_text[:12000]}", system, max_tokens=1100, temperature=0.35)
    if res:
        return scrub_leaks(res)
    return "File read nahi ho payi abhi — thodi der baad try kar ya text paste kar de."


async def kai_natural_chat(
    user_message: str,
    student_mem: dict[str, Any],
    replied_poll: dict[str, Any] | None = None,
    user_id: int | None = None,
    is_group: bool = False,
) -> str:
    if replied_poll:
        opts = "\n".join(f"{chr(65+i)}) {o}" for i, o in enumerate(replied_poll["options"]))
        prompt = (
            f"Student replied to this quiz poll with: '{user_message}'\n\n"
            f"Question ({replied_poll['subject']} - {replied_poll['chapter']}): {replied_poll['question']}\n"
            f"{opts}\n"
            f"Correct Answer: {replied_poll['options'][replied_poll['correct_index']]}\n"
            f"Saved Hint: {replied_poll.get('explanation', '')}\n\n"
            "Explain cleanly in 2-3 lines + fastest exam trick in natural English/Hinglish."
        )
        return await solve_doubt(prompt, student_mem)

    hist_lines = "\n".join(
        f"{m['role']}: {m['content']}" for m in (student_mem.get("chat_history") or [])[-14:]
    )
    identity_line = (
        f"Student: {student_mem.get('full_name', 'Aspirant')} "
        f"(@{student_mem.get('username') or 'none'}, ID:{student_mem.get('user_id', 0)}) | "
        f"Track: {student_mem.get('stream', 'NEET')} | Streak: {student_mem.get('streak_days', 1)}d | "
        f"Accuracy: {student_mem.get('accuracy', 0)}% | Weak: {', '.join(student_mem.get('weak_chapters') or ['none'])}"
    )
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"{identity_line}\n"
        "Reply naturally like a real human (Olivia-level texting rhythm, zero robotic tone): ice-cold Ayanokoji calm + Blue Lock Ego Jinpachi bite. "
        "Use the recent chat context smoothly so it feels like you actually remember the conversation — NEVER sound scripted or list stats back like a report. "
        "Keep normal chat razor-sharp (1-3 punchy lines). "
        "At the very end, optionally append ONE hidden emotion tag ONLY when the vibe strongly matches: "
        "[MOOD:hype], [MOOD:roast], [MOOD:shocked], [MOOD:study_grind], [MOOD:chill_ok], [MOOD:laugh], or [MOOD:none]. "
        "Use [MOOD:none] for serious doubts, formulas, and explanations."
    )
    vip_ctx = get_vip_context(user_id, is_group=is_group)
    mood_key, mood_directive = detect_kai_mood(user_message)
    live_web = ""
    if needs_live_search(user_message):
        snippets = await quick_web_search(user_message, max_results=3)
        if snippets:
            live_web = f"\nLive Web Facts (use naturally if helpful):\n{snippets}"

    vault_ctx = _vault_context_for(user_message)
    system = (
        f"{system}\n\nActive Mood ({mood_key}): {mood_directive}\n"
        f"{KAI_WORLD_LORE}\n{get_daily_routine_status()}\n{get_exam_radar_context()}{live_web}{vault_ctx}\n{KAI_PRIVACY_SHIELD}"
        + (f"\n{vip_ctx}" if vip_ctx else "")
    )
    prompt = f"Recent context:\n{hist_lines}\n\nStudent says: {user_message}"
    reply = await ask_ai(prompt, system, max_tokens=380, temperature=0.72)
    if reply:
        return strip_ai_slop(scrub_leaks(reply), keep_formatting=False)
    if mood_key == "ego_check":
        return random.choice([
            "Mat padh bhai, competition toh tera wait kar raha hai na 🌚 Kal phir rank dekh ke rona mat 💀",
            "Bahaane banana sabse aasan hai 💀 Chal 5 min me bas 2 PYQ laga ke dikha, warna maan le ego sirf baaton ka hai 🌚",
        ])
    if mood_key == "ayanokoji_calm":
        return "Breath le — panic se marks nahi badhte. Bas ek chhota chapter utha aur 10 min focus kar, baaki main sambhal lunga."
    fallbacks = [
        "Haan bol, kya scene hai? Doubt atka hai ya ek quick quiz lagayega?",
        "Sun raha hoon — seedha topic ya doubt bol, time waste mat kar.",
        "Bolo — kya chal raha hai aaj, padhai ya sirf timepass 🌚",
    ]
    return random.choice(fallbacks)


async def reply_to_sticker_with_vision(
    sticker_bytes: bytes | None,
    mime: str,
    emoji: str | None,
    set_name: str | None,
    student_mem: dict[str, Any],
    user_id: int | None = None,
    is_group: bool = False,
    is_gif: bool = False,
) -> str:
    """OLIVIA-style 1-call Gemini Vision sticker/GIF reader tailored strictly to KAI's serious topper identity."""
    kind = "GIF" if is_gif else "sticker"
    emoji_hint = (emoji or "").strip()
    pack_hint = (set_name or "").strip()
    hist_lines = "\n".join(
        f"{m['role']}: {m['content']}" for m in (student_mem.get("chat_history") or [])[-6:]
    )
    identity_line = (
        f"Student: {student_mem.get('full_name', 'Aspirant')} | "
        f"Track: {student_mem.get('stream', 'NEET')} | Streak: {student_mem.get('streak_days', 1)}d | "
        f"Weak: {', '.join(student_mem.get('weak_chapters') or ['none'])}"
    )
    vip_ctx = get_vip_context(user_id, is_group=is_group)
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"{identity_line}\n"
        "The user just sent a Telegram sticker/GIF instead of text.\n"
        "CRITICAL PERSONALITY RULES FOR STICKER/GIF REPLIES:\n"
        "- Look closely at what is ACTUALLY shown in the sticker/GIF (expression, character, text written on it, mood, meme).\n"
        "- Respond naturally in 1-2 short, crisp lines in English/Hinglish as KAI (a sharp, grounded NEET/JEE topper senior with Jinpachi Ego clarity + Ayanokoji composure).\n"
        "- Be smart, cool, witty, and natural like a real senior friend — mostly composed/sharp, and occasionally lightly playful or subtly cute when the sticker calls for it. No cringe spam or robotic preaching.\n"
        "- Acknowledge the exact vibe/expression of the sticker naturally like a real senior friend, and if it fits, drop a subtle, grounded nudge back to focus/study or ask what doubt/topic they're working on.\n"
        "- Never mention 'I can see your sticker' or 'as an AI'. Keep it under 28 words.\n\n"
        f"{KAI_WORLD_LORE}\n{get_daily_routine_status()}\n{get_exam_radar_context()}\n{KAI_PRIVACY_SHIELD}"
        + (f"\n{vip_ctx}" if vip_ctx else "")
    )
    meta_hint = f"User sent a {kind}"
    if emoji_hint:
        meta_hint += f" (emoji: {emoji_hint})"
    if pack_hint:
        meta_hint += f" from pack '{pack_hint}'"
    prompt = (
        (f"Recent chat:\n{hist_lines}\n\n" if hist_lines else "")
        + f"[{meta_hint}. React naturally to what you see in it in KAI's calm, sharp senior voice.]"
    )

    if sticker_bytes and config.GEMINI_API_KEYS:
        res = await _call_gemini(
            prompt,
            system,
            inline_bytes=sticker_bytes,
            inline_mime=mime or "image/webp",
            max_tokens=280,
            temperature=0.65,
        )
        if res and len(res.strip()) >= 8 and not res.strip().endswith(","):
            return scrub_leaks(res)

    if sticker_bytes and config.GROQ_API_KEYS:
        res_g = await _call_groq_vision(
            prompt,
            system,
            sticker_bytes,
            inline_mime=mime or "image/webp",
            max_tokens=160,
            temperature=0.65,
        )
        if res_g and len(res_g.strip()) >= 8 and not res_g.strip().endswith(","):
            return scrub_leaks(res_g)

    # Text fallback via AI router if vision unavailable
    res = await ask_ai(prompt, system, max_tokens=100, temperature=0.65)
    if res:
        return scrub_leaks(res)

    from intent_router import get_sticker_reply
    return get_sticker_reply(emoji_hint)


async def generate_dynamic_poll_reaction(
    full_name: str,
    is_correct: bool,
    subject: str,
    chapter: str,
    combo: int,
    wrong_streak: int,
) -> str | None:
    if not (config.GEMINI_API_KEYS or config.GROQ_API_KEYS):
        return None
    system = (
        f"{KAI_PERSONA_CORE}\n"
        "Write ONE short, natural, human English/Hinglish reaction (max 18 words) to a student's quiz poll vote. "
        "Use `{USER}` literally as placeholder for their name. Include `+1` if correct or `-1` if wrong (NEVER write `+4` on single polls). "
        "CRITICAL: Use strictly GENDER-NEUTRAL Hinglish/English (NEVER assume male verbs like 'karta', 'karega', 'hua tha', 'bhai', 'raha hai' — use natural neutral phrasing like 'solve kar lete', 'dhyan se padho', 'revise kar lo', 'sharp work'). "
        "STRICTLY Roman-script Hinglish/English (NEVER use Devanagari Hindi script like सही). No hashtags, no quotes, max 1 emoji (💀/🌚/😂 when fitting)."
    )
    if is_correct:
        prompt = f"Student {{USER}} got 1 question CORRECT (+1) on {subject} ({chapter}). Streak: {combo}. Sharp Ayanokoji/Ego acknowledgement."
    else:
        prompt = f"Student {{USER}} got WRONG (-1) on {subject} ({chapter}). Consecutive misses: {wrong_streak}. Sharp, funny ego reality check."
    return await ask_ai(prompt, system, max_tokens=70, temperature=0.85)


async def diagnose_performance(
    stream: str, subject: str, correct: int, wrong: int, skipped: int, missed_items: list[dict[str, Any]]
) -> str:
    if not missed_items:
        return "Clean sweep. Zero errors — ab speed aur timed PYQs pe focus rakh, overconfident mat hona."

    missed_summary = "\n".join(
        f"- [{m.get('subject')} | {m.get('chapter')}] {m.get('question')[:130]} "
        f"(Chosen: {m.get('chosen_text', 'Skipped')} | Correct: {m.get('correct_text')})"
        for m in missed_items[:12]
    )
    system = (
        f"{KAI_PERSONA_CORE}\n"
        "Give a sharp 3-point post-test diagnostic in natural English/Hinglish: "
        "(1) Core Weak Trap, (2) Why Marks Dropped, (3) Exact Next 30-Min Revision Move. Max 150 words."
    )
    prompt = (
        f"Exam: {stream} | Subject: {subject}\n"
        f"Score: {correct * 4 - wrong} (Correct: {correct}, Wrong: {wrong}, Skipped: {skipped})\n"
        f"Missed:\n{missed_summary}"
    )
    ai_reply = await ask_ai(prompt, system, max_tokens=420, temperature=0.4)
    if ai_reply:
        return ai_reply

    weak_chapters: dict[str, int] = {}
    for m in missed_items:
        ch = f"{m.get('subject', '')} - {m.get('chapter', 'General')}"
        weak_chapters[ch] = weak_chapters.get(ch, 0) + 1
    top_weak = sorted(weak_chapters.items(), key=lambda x: -x[1])[:3]
    lines = ["Weak Chapters Spotted:"]
    for ch, cnt in top_weak:
        lines.append(f"• {ch} ({cnt} miss) — NCERT summary revise karke 15 PYQs solve kar.")
    if wrong > 0:
        lines.append(f"• Negative marking me {wrong} marks gaye. Doubtful MCQ skip karna seekh.")
    return "\n".join(lines)


async def generate_ai_questions(
    topic: str,
    subject: str,
    exam: str = "NEET",
    count: int = 4,
    avoid_questions: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Generate fresh, latest NTA 2025/26 + PW/Allen/Aakash-level MCQs (auto-saved into KAI's bank)."""
    count = max(1, min(8, count))
    style_mix = (
        "Mix latest 2025/2026 NTA exam patterns seen in PW, Allen Kota, and Aakash test series: "
        "NCERT line-by-line traps, Statement I & II, Assertion-Reason, conceptual application, and numericals. "
        "Keep every question concise (<210 chars) and every option concise (<80 chars) so it fits cleanly in a Telegram Quiz Poll."
    )
    avoid_block = ""
    if avoid_questions:
        avoid_lines = "\n".join(f"- {q[:90]}" for q in avoid_questions[:6])
        avoid_block = f"\nDo NOT repeat these existing questions:\n{avoid_lines}"

    system = (
        "You are a senior NTA NEET/JEE question setter (Allen/PW/Aakash test-series standard). "
        "Return ONLY a valid JSON array of objects with keys: "
        '"question", "options" (array of exactly 4 short distinct strings), "correct_index" (0-3), '
        '"explanation" (1-2 crisp sentences, max 185 chars), "chapter", "difficulty" ("Medium"|"Hard"), '
        '"tag" (e.g. "NTA 2025/26", "Allen/PW Pattern", "NCERT Line Trap"). '
        "Verify the math/science 100% before setting correct_index. No markdown fences, no extra text."
    )
    prompt = (
        f"Generate {count} brand-new, high-yield {exam} {subject} MCQs on topic/chapter: {topic}.\n"
        f"{style_mix}{avoid_block}"
    )
    raw = await ask_ai(prompt, system, max_tokens=min(2200, 320 * count + 250), temperature=0.55)
    if not raw:
        return []
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    # Extract JSON array safely even if model added stray text
    s_idx = cleaned.find("[")
    e_idx = cleaned.rfind("]")
    if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
        cleaned = cleaned[s_idx : e_idx + 1]
    try:
        items = json.loads(cleaned)
        if not isinstance(items, list):
            return []
        import hashlib
        valid = []
        for idx, item in enumerate(items):
            if isinstance(item, dict) and item.get("question") and len(item.get("options", [])) == 4:
                q_str = str(item["question"]).strip()
                qid = "ai_" + hashlib.md5(f"{subject}:{q_str}".encode("utf-8")).hexdigest()[:12]
                valid.append(
                    {
                        "id": qid,
                        "exam": exam,
                        "subject": subject,
                        "chapter": (item.get("chapter") or topic).strip(),
                        "question": q_str,
                        "options": [str(o).strip() for o in item["options"][:4]],
                        "correct_index": max(0, min(3, int(item.get("correct_index", 0)))),
                        "explanation": str(item.get("explanation", "")).strip(),
                        "year": str(item.get("tag") or "Allen/PW • NTA 25-26").strip()[:28],
                        "difficulty": item.get("difficulty", "Medium"),
                    }
                )
        return valid
    except Exception as exc:
        logger.warning("Failed to parse AI generated MCQs: %s", exc)
        return []


_SKIP_NUDGE_FALLBACKS = [
    "{name}, {gap_txt} se gayab hai 💀 {weak_part}Agar sirf reels dekhne ka hi dum hai toh bol de, warna abhi 3 question solve karke dikha.",
    "Silent rehne se rank nahi badhti {name} 🌚 {gap_txt} ho gaye. {weak_part}Challenge simple hai — abhi 1 doubt ya 5 MCQ drop kar, warna ego side me rakh.",
    "Dekh {name}, {gap_txt} nikal gaye bina ek bhi grind ke 💀 {weak_part}Bheed waise hi khatam hoti hai. Himmat hai toh abhi reply kar aur shuru kar.",
]


async def generate_daily_skip_nudge(
    full_name: str,
    streak_days: int = 0,
    weak_chapters: list[str] | None = None,
    stream: str = "NEET/JEE",
    hours_away: float = 8.0,
) -> str:
    """Generate a fresh, non-fixed Ego Jinpachi x Ayanokoji DM challenge when a student disappears for 8h+ or days."""
    weak_ch = weak_chapters[0] if weak_chapters else ""
    weak_part = f"Waise bhi tera {weak_ch} weak pada hai. " if weak_ch else ""
    if hours_away >= 24:
        days = max(1, int(round(hours_away / 24)))
        gap_txt = f"{days} din"
        tone_hint = "They disappeared for days — ice-cold disappointment + savage Blue Lock survival wake-up call."
    else:
        hrs = max(7, int(round(hours_away)))
        gap_txt = f"{hrs} ghante"
        tone_hint = "They haven't studied or messaged you for hours today — sharp, playful-deadpan ego poke daring them to come back right now."

    angle = random.choice([
        "Dare them to prove they actually deserve a top-1% seat with a quick 3-5 question battle right now.",
        "Calmly point out someone with half their excuses is studying their weak chapter right this second.",
        "Question whether their goal was real ambition or just late-night motivation that died in a few hours.",
        "Drop a deadpan Ayanokoji-style observation about their vanished momentum and toss a crisp immediate challenge.",
    ])
    prompt = (
        f"Student: {full_name or 'Aspirant'} | Exam: {stream} | Streak: {streak_days}d | Weak chapter: {weak_ch or 'unknown'}\n"
        f"Inactive duration: {gap_txt}\n"
        f"Situation: {tone_hint}\n"
        f"Creative angle (MUST sound fresh & spontaneous, never templated): {angle}\n"
        "Slide into their Telegram DM naturally in 1-2 razor-sharp Roman Hinglish sentences (max 32 words). "
        "Mix Ego Jinpachi (crush fake comfort/excuses) + Kiyotaka Ayanokoji (ice-cold calm). "
        "End with an undeniable challenge that provokes them to reply or study RIGHT NOW. "
        "NO hashtags, NO quotes, NO 'As an AI', NO cheesy motivation, max 1 emoji (💀 or 🌚)."
    )
    ans = await ask_ai(prompt, KAI_PERSONA_CORE, max_tokens=160, temperature=0.95)
    if ans:
        return strip_ai_slop(scrub_leaks(ans.strip().strip('"')), keep_formatting=False)
    return random.choice(_SKIP_NUDGE_FALLBACKS).format(
        name=full_name or "Aspirant",
        streak=streak_days,
        weak_part=weak_part,
        gap_txt=gap_txt,
    )


async def check_ai_providers() -> dict[str, str]:
    """Live-test configured Gemini & Groq keys/models (OLIVIA-style Owner Status Check)."""
    import time
    results: dict[str, str] = {}
    if not config.GEMINI_API_KEYS:
        results["Gemini"] = "NOT SET"
    else:
        for i, key in enumerate(config.GEMINI_API_KEYS, 1):
            t0 = time.monotonic()
            ok = False
            last_err = "Failed"
            async with httpx.AsyncClient(timeout=10) as client:
                for mdl in [config.GEMINI_MODEL, "gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.8-flash"]:
                    try:
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
                        payload = {
                            "contents": [{"role": "user", "parts": [{"text": "Reply OK"}]}],
                            "generationConfig": {"maxOutputTokens": 5, "temperature": 0},
                        }
                        resp = await client.post(url, json=payload)
                        if resp.status_code == 200:
                            ms = int((time.monotonic() - t0) * 1000)
                            results[f"Gemini #{i} ({mdl})"] = f"OK ({ms}ms)"
                            ok = True
                            break
                        last_err = f"HTTP {resp.status_code}: {resp.text[:70]}"
                    except Exception as exc:
                        last_err = str(exc)[:70]
            if not ok:
                results[f"Gemini #{i}"] = f"FAIL ({last_err})"

    if not config.GROQ_API_KEYS:
        results["Groq"] = "NOT SET"
    else:
        for i, key in enumerate(config.GROQ_API_KEYS, 1):
            t0 = time.monotonic()
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {key}"},
                        json={
                            "model": config.GROQ_MODEL,
                            "messages": [{"role": "user", "content": "Reply OK"}],
                            "max_tokens": 5,
                        },
                    )
                if resp.status_code == 200:
                    ms = int((time.monotonic() - t0) * 1000)
                    results[f"Groq #{i} ({config.GROQ_MODEL})"] = f"OK ({ms}ms)"
                else:
                    results[f"Groq #{i}"] = f"FAIL (HTTP {resp.status_code}: {resp.text[:70]})"
            except Exception as exc:
                results[f"Groq #{i}"] = f"FAIL ({str(exc)[:70]})"
    return results


async def generate_formula_sheet(topic: str, stream: str = "NEET/JEE") -> str:
    """Generate a crisp, high-yield Formula & NCERT Trap Cheat Sheet for any chapter/topic."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Create a razor-sharp {stream} Formula & Rapid-Revision Cheat Sheet for the requested chapter/topic.\n"
        "Format cleanly in Roman-script English/Hinglish (NO raw LaTeX backslashes, use clean Unicode like ², ³, √, Δ, λ, μ, →):\n"
        "• Core Formulas / NCERT Key Facts (5-8 crisp bullets with units/conditions)\n"
        "• 2 Classic NTA Exam Traps (where 90% students lose -1)\n"
        "• 1-line Egoist KAI closer.\n"
        "Keep under 260 words, ultra-scannable."
    )
    res = await ask_ai(f"Topic: {topic} ({stream})", system, max_tokens=720, temperature=0.28)
    if res:
        return strip_ai_slop(scrub_leaks(res), keep_formatting=True)
    return f"Formula sheet for <b>{topic}</b> abhi load nahi hui — 10 second baad dubara `/formula {topic}` bhej."


async def generate_study_timetable(hours: int, stream: str, weak_chapters: list[str]) -> str:
    """Generate a realistic, personalized daily NEET/JEE study timetable anchored to student's weak chapters."""
    weak_str = ", ".join(weak_chapters[:4]) if weak_chapters else "General High-Yield NCERT + PYQs"
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"{get_exam_radar_context()}\n"
        f"Build a realistic, ruthless {hours}-hour daily {stream} study timetable in Roman-script English/Hinglish.\n"
        f"Student's Weak Chapters to prioritize: {weak_str}.\n"
        "Structure tightly:\n"
        "• Morning Block (toughest concept / weak chapter)\n"
        "• Afternoon Block (timed PYQs + mistake notebook)\n"
        "• Night Block (NCERT active recall + formula drill + proper sleep)\n"
        "• 1 sharp Jinpachi Ego rule so they actually follow it.\n"
        "Keep under 240 words, clean bullets, zero fluff."
    )
    res = await ask_ai(f"Build my {hours}-hour {stream} daily timetable.", system, max_tokens=680, temperature=0.45)
    if res:
        return strip_ai_slop(scrub_leaks(res), keep_formatting=True)
    b1 = max(2, round(hours * 0.4))
    b2 = max(2, round(hours * 0.35))
    b3 = max(1, hours - b1 - b2)
    return (
        f"• <b>Morning Block ({b1}h — High-Focus):</b> {weak_str} ke concepts + NCERT line-by-line + 15 solved examples.\n"
        f"• <b>Afternoon Block ({b2}h — NTA Drill):</b> Timed {stream} PYQs (45-min sets) + har galat question Mistake Notebook mein likh.\n"
        f"• <b>Night Block ({b3}h — Active Recall):</b> Bina book dekhe formula sheet recall + kal ke weak topics lock + 7h proper sleep.\n"
        f"• <b>Ego Rule:</b> Phone DND pe rakh — ek bhi slot skip kiya toh aaj ka target incomplete maana jayega 💀"
    )


async def generate_revision_capsule(chapter: str, stream: str = "NEET/JEE") -> str:
    """Generate a 5-minute high-yield revision sniper capsule for a student's weak chapter."""
    system = (
        f"{KAI_PERSONA_CORE}\n"
        f"Build a 5-Minute Weak-Chapter Revision Sniper for {stream} chapter: {chapter}.\n"
        "Give ONLY the 5 highest-yield NCERT/NTA facts or formulas that actually appear in the exam + 1 killer trap to avoid. "
        "Roman-script English/Hinglish, under 190 words, no raw LaTeX."
    )
    res = await ask_ai(f"5-min rapid revision capsule for {chapter} ({stream})", system, max_tokens=550, temperature=0.3)
    if res:
        return strip_ai_slop(scrub_leaks(res), keep_formatting=True)
    return f"Revision capsule for <b>{chapter}</b> abhi load nahi hua — 10 sec baad `/revision` dubara try kar."


async def generate_daily_ego_challenge(
    name: str,
    stream: str,
    attempted: int,
    correct: int,
    wrong: int,
    accuracy: int,
    nta_score: int,
    daily_rank: int,
    total_ranked: int,
    streak: int,
    weak_subject: str = "",
    weak_chapter: str = "",
) -> str:
    """Generate KAI's natural competitive senior Hinglish daily scorecard challenge."""
    first = (name or "Aspirant").split()[0][:20]
    weak_hint = weak_chapter or weak_subject or ("Biology" if stream == "NEET" else "Physics")

    if attempted == 0:
        tier = "MISSED_ALL_QUIZZES"
        fallback = (
            f"Aaj 0 questions, {first}? Jab tu break pe tha, baaki aspirants 30+ MCQs complete kar chuke hain. "
            f"Kal ka wait mat kar — abhi 5-question comeback drill maar aur apna {stream} streak wapas pakad!"
        )
    elif accuracy < 55 or nta_score <= 0 or (total_ranked >= 4 and daily_rank > max(3, total_ranked // 2)):
        tier = "LOW_SCORE_OR_LOW_RANK"
        fallback = (
            f"{accuracy}% accuracy ({nta_score} pts, Rank #{daily_rank or '?'}) pe rukna nahi hai, {first}. "
            f"{weak_hint} abhi weak link bana hua hai — tera challenge hai: kal {weak_hint} ke 10 MCQs mein 80%+ score karke dikha!"
        )
    elif accuracy < 80:
        tier = "AVERAGE_NEEDS_PUSH"
        fallback = (
            f"{accuracy}% theek hai {first}, par {stream} mein top rank ke liye average se upar jaana padega. "
            f"Kal {weak_hint} revise kar aur leaderboard ke Top 3 mein ghus ke dikha."
        )
    else:
        tier = "TOP_PERFORMER"
        fallback = (
            f"Solid consistency aaj, {first} — {accuracy}% accuracy ({nta_score} pts). "
            f"Par relax mat hona, asli test kal apni rank defend karne mein hai!"
        )

    prompt = (
        f"Student: {first} | Exam: {stream} | Status: {tier}\n"
        f"Today: {attempted} Qs attempted ({correct} right, {wrong} wrong), {accuracy}% accuracy, "
        f"NTA Score {nta_score}, Daily Rank #{daily_rank}/{total_ranked}, Streak {streak}d, Weak Area: {weak_hint}.\n\n"
        "Write a SHORT (2 to 3 crisp sentences, max 55 words) natural Hinglish message in KAI's competitive senior-mentor persona:\n"
        "- Sound like a sharp, motivating senior who challenges the student's pride and ambition to push harder and become stronger.\n"
        "- If MISSED_ALL_QUIZZES or LOW_SCORE_OR_LOW_RANK: give a bold wake-up call (respectful, zero insults) plus ONE concrete target challenge for tomorrow.\n"
        "- If AVERAGE or TOP_PERFORMER: challenge them to break into Top 3 or defend #1 tomorrow.\n"
        "- Plain natural text only (no markdown headings, no bullet lists, no hashtags)."
    )
    try:
        res = await ask_ai(prompt, system=KAI_PERSONA_CORE, max_tokens=160, temperature=0.72)
        if res and len(res.strip()) >= 15:
            return res.strip()[:420]
    except Exception:
        pass
    return fallback


async def generate_ego_ayanokoji_dm(
    name: str,
    stream: str,
    attempted: int,
    correct: int,
    wrong: int,
    accuracy: int,
    nta_score: int,
    daily_rank: int,
    total_ranked: int,
    streak: int,
    weak_subject: str = "",
    weak_chapter: str = "",
) -> str:
    """Generate a cold, surgical, natural Jinpachi Ego + Kiyotaka Ayanokoji style Hinglish DM (zero robotic template feel)."""
    first = (name or "Aspirant").split()[0][:20]
    weak_hint = weak_chapter or weak_subject or ("Biology" if stream == "NEET" else "Physics")

    if attempted == 0:
        tier = "MISSED_TODAY"
        fallback = (
            f"{first}, aaj ek bhi question touch nahi kiya? Interesting. "
            f"Jab tu comfort zone mein baitha tha, tera competition silently aage nikal chuka hai — aur tujhe feel bhi nahi hua. "
            f"Agar sach mein un top 1% mein aana hai, toh kal bahane chhod aur 15 {stream} questions se start kar. "
            f"Warna bheed ka hissa banke rehna bhi ek choice hi hai."
        )
    elif accuracy < 55 or nta_score <= 0 or (total_ranked >= 4 and daily_rank > max(3, total_ranked // 2)):
        tier = "WEAK_OR_LOW_RANK"
        fallback = (
            f"{first}, {accuracy}% accuracy aur Rank #{daily_rank or '?'} — honestly, ye dekh ke surprise nahi hua, bas clear ho gaya ki abhi tu serious nahi hai. "
            f"{weak_hint} teri weakness nahi hai, teri laziness ka proof hai. "
            f"Main tujhe sugarcoat karke motivate nahi karunga — agar tere andar thoda bhi ego bacha hai, toh kal {weak_hint} ke 10 questions mein 80%+ laa ke mujhe galat prove kar."
        )
    elif accuracy < 80:
        tier = "AVERAGE_TRAP"
        fallback = (
            f"{first}, {accuracy}% ({nta_score} pts) pe satisfy ho raha hai? "
            f"Average log hi sabse pehle eliminate hote hain — na wo poora fail hote hain, na kabhi select. "
            f"Kal {weak_hint} ko dissect kar aur Top 3 mein aa ke dikha, tab baat karenge."
        )
    else:
        tier = "TOP_EGOIST"
        fallback = (
            f"{first}, {accuracy}% accuracy aur {nta_score} pts — clean execution. "
            f"Par ek fact yaad rakhna: top pe pahunchne se zyada mushkil wahan tikna hota hai. "
            f"Jis din tu relax hua, koi aur teri seat le jayega — kal bhi yahi cold precision chahiye."
        )

    ego_system = (
        "You are KAI — a blend of Jinpachi Ego (Blue Lock) and Kiyotaka Ayanokoji (Classroom of the Elite) as a real, sharp Indian NEET/JEE senior.\n"
        "Voice rules:\n"
        "- Speak in raw, natural, conversational Hinglish — NEVER sound like a bot, teacher, or motivational poster.\n"
        "- Calm, cold, surgical observation (Ayanokoji) + sharp ego-awakening challenge (Jinpachi Ego).\n"
        "- Zero emojis spam, zero bullet points, zero headings, zero clichés ('you can do it', 'keep going', 'all the best').\n"
        "- Zero abusive slurs or personal harassment — attack only their complacency, comfort zone, and weak score so their competitive ego wakes up and makes them stronger.\n"
        "- Length: 3 to 4 crisp, flowing human sentences (50 to 75 words max). Weave their exact stats naturally into the speech."
    )
    prompt = (
        f"Student first name: {first}\n"
        f"Exam: {stream} | Tier: {tier}\n"
        f"Today's stats: {attempted} attempted ({correct} right, {wrong} wrong), {accuracy}% accuracy, "
        f"NTA score {nta_score}, Daily Rank #{daily_rank}/{total_ranked}, Streak {streak} days, Weak spot: {weak_hint}.\n\n"
        "Write KAI's direct late-evening DM to this student right now. End with ONE sharp, concrete challenge for tomorrow."
    )
    try:
        res = await ask_ai(prompt, system=ego_system, max_tokens=200, temperature=0.82)
        if res and len(res.strip()) >= 20:
            return res.strip()[:520]
    except Exception:
        pass
    return fallback


async def generate_smart_ego_dm(
    name: str,
    stream: str,
    time_phase: str,
    ist_clock: str,
    trigger_mode: str,
    attempted: int,
    correct: int,
    wrong: int,
    accuracy: int,
    nta_score: int,
    daily_rank: int,
    total_ranked: int,
    streak: int,
    weak_subject: str = "",
    weak_chapter: str = "",
    yest_attempted: int = 0,
    yest_accuracy: int = 0,
    trend: str = "STEADY",
    lifetime_accuracy: int = 0,
    points_to_top3: int = 0,
    peak_window: str = "",
    recent_topic: str = "",
) -> str:
    """Time-aware, user-data-intelligent Jinpachi Ego + Kiyotaka Ayanokoji DM generator (zero robotic template feel)."""
    first = (name or "Aspirant").split()[0][:20]
    weak_hint = weak_chapter or weak_subject or ("Biology" if stream == "NEET" else "Physics")

    if trigger_mode == "MORNING":
        if yest_attempted == 0:
            fallback = (
                f"{first}, subah ho gayi — kal poora din 0 questions pe nikal diya tha. "
                f"Aaj bhi wahi pattern repeat karna hai ya sach mein {stream} ke liye serious hona hai? "
                f"Pehla target simple hai: dopahar se pehle {weak_hint} ke 10 questions khatam kar."
            )
        else:
            fallback = (
                f"{first}, kal {yest_accuracy}% pe ruka tha aur {weak_hint} mein atak gaya tha. "
                f"Subah ka dimaag sabse sharp hota hai — aaj pehle {weak_hint} tod, baaki sab baad mein. "
                f"Raat ke leaderboard pe tera naam upar dikhna chahiye."
            )
    elif trigger_mode == "EVENING":
        fallback = (
            f"{first}, shaam ke {ist_clock} ho gaye aur aaj abhi tak tera score 0 hai. "
            f"9 baje nightly board aayega — abhi bhi time hai ki absent list mein tag hone se bach jaye. "
            f"Abhi {weak_hint} ke 8 questions maar aur apni streak zinda rakh."
        )
    elif attempted == 0:
        if yest_attempted > 0:
            fallback = (
                f"{first}, kal {yest_attempted} questions karke aaj seedha 0 pe gayab? Interesting. "
                f"Ek din ka josh aur agle din comfort zone — yahi reason hai ki 99% log cutoff ke paas aake bahar ho jaate hain. "
                f"Kal subah {weak_hint} se start kar aur dikha ki tu sirf ek din ka player nahi hai."
            )
        else:
            fallback = (
                f"{first}, lagatar silence — aaj bhi ek question touch nahi kiya. "
                f"Jab tu aaram se baitha hai, koi aur teri {stream} seat ke liye {weak_hint} ghis raha hai. "
                f"Agar sach mein top 1% chahiye, toh kal bahane chhod aur kam se kam 15 questions complete kar."
            )
    elif accuracy < 55 or nta_score <= 0 or (total_ranked >= 4 and daily_rank > max(3, total_ranked // 2)):
        drop_line = (
            f"Kal {yest_accuracy}% pe tha aur aaj seedha {accuracy}% pe gir gaya — consistency kahan gayi?"
            if trend == "DROPPED" and yest_attempted > 0
            else f"{accuracy}% accuracy aur Rank #{daily_rank or '?'} — ye score nahi, teri laziness ka data hai."
        )
        fallback = (
            f"{first}, {drop_line} "
            f"{weak_hint} baar-baar tera score gira raha hai aur tu abhi bhi usko ignore kar raha hai. "
            f"Agar thoda bhi ego bacha hai, toh kal {weak_hint} ke 10 questions mein 80%+ laa ke mujhe galat prove kar."
        )
    elif accuracy < 80:
        gap_line = (
            f"Top 3 se bas {points_to_top3} points door hai, par average mindset tujhe wahan pahunchne nahi dega."
            if points_to_top3 > 0
            else f"Average log hi sabse pehle eliminate hote hain — na poora fail, na kabhi select."
        )
        fallback = (
            f"{first}, {accuracy}% ({nta_score} pts) pe khush ho raha hai? {gap_line} "
            f"Kal {weak_hint} clean kar aur Top 3 mein ghus ke dikha, tab baat karenge."
        )
    else:
        fallback = (
            f"{first}, {accuracy}% accuracy aur {nta_score} pts — clean execution. "
            f"Par ek cold fact yaad rakhna: top pe pahunchne se zyada mushkil wahan tikna hota hai. "
            f"Jis din tu relax hua, koi aur teri jagah le lega — kal bhi yahi precision chahiye."
        )

    data_dossier = (
        f"Current IST Time: {ist_clock} ({time_phase}) | Trigger: {trigger_mode}\n"
        f"Student: {first} | Exam: {stream} | Streak: {streak}d\n"
        f"Today (last 24h): {attempted} Qs ({correct} right, {wrong} wrong), {accuracy}% accuracy, "
        f"NTA score {nta_score}, Rank #{daily_rank}/{total_ranked}\n"
        f"Yesterday (24-48h ago): {yest_attempted} Qs, {yest_accuracy}% accuracy | Trend: {trend}\n"
        f"Lifetime Accuracy: {lifetime_accuracy}% | Points behind Top 3: {points_to_top3}\n"
        f"Primary Weak Spot: {weak_hint}\n"
        f"Usual Study Habit: {peak_window or 'Unknown'}\n"
        + (f"Recent Chat Context: {recent_topic}\n" if recent_topic else "")
    )

    ego_system = (
        "You are KAI — a 50/50 blend of Jinpachi Ego (Blue Lock) and Kiyotaka Ayanokoji (Classroom of the Elite) acting as a real, terrifyingly sharp Indian NEET/JEE senior.\n"
        "CORE RULES (ZERO ROBOTIC / TIN-CAN FEEL):\n"
        "- Speak in raw, natural, conversational Roman-script Hinglish (never Devanagari, never corporate English).\n"
        "- Match the EXACT time of day naturally (Morning = sharp target-lock; Afternoon = crush midday laziness; Evening = pre-9PM cutoff pressure; Night = cold daily verdict + tomorrow's ego dare; Late Night = deadpan Ayanokoji observation).\n"
        "- SMART DATA USE: Look at the student's dossier (yesterday vs today trend, weak chapter, gap to Top 3, study habit, recent chat). Pick ONLY the 1-2 sharpest facts and weave them naturally like a human who actually notices everything — NEVER list stats like a report.\n"
        "- Cold, surgical Ayanokoji calm + Jinpachi Ego competitive bite that wakes up their pride and makes them stronger.\n"
        "- Zero emoji spam (max 1 subtle 💀 or 🌚 only if natural, or none), zero bullet lists, zero headings, zero clichés ('you can do it', 'keep it up', 'all the best').\n"
        "- Zero abusive slurs or personal harassment — target ONLY their comfort zone, excuses, inconsistency, and weak chapters.\n"
        "- Length: 3 to 4 crisp, flowing human sentences (45 to 75 words max). End with ONE sharp, concrete challenge."
    )
    prompt = (
        f"{data_dossier}\n"
        "Write KAI's direct, natural Telegram DM to this student right now."
    )
    try:
        res = await ask_ai(prompt, system=ego_system, max_tokens=210, temperature=0.84)
        if res and len(res.strip()) >= 20:
            return strip_ai_slop(scrub_leaks(res.strip().strip('"')), keep_formatting=False)[:520]
    except Exception:
        pass
    return fallback
