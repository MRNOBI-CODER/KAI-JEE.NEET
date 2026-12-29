"""KAI Natural Hinglish/English Intent Router, Smart GC Fact-Check & Sticker Punchlines."""

from __future__ import annotations

import random
import re
import time
from typing import Any

# Cooldown trackers (anti-spam)
_GC_FACTCHECK_COOLDOWN: dict[int, float] = {}
_GC_STICKER_COOLDOWN: dict[int, float] = {}

_SUBJECT_PATTERNS: list[tuple[str, str]] = [
    (r"\b(bio|biology|botany|zoology|ncert bio)\b", "Biology"),
    (r"\b(phy|physics|mechanics|electro|optics|modern)\b", "Physics"),
    (r"\b(chem|chemistry|organic|inorganic|physical chem)\b", "Chemistry"),
    (r"\b(math|maths|mathematics|calculus|algebra|coord)\b", "Mathematics"),
]

_STICKER_REPLIES: dict[str, list[str]] = {
    "sad": [
        "Rona band kar bhai, -1 gaya hai seat nahi. Agla poll nikal.",
        "Mood off se syllabus cover nahi hoga — 2 min paani pi, wapas lag.",
        "Sad sticker bhejne se mock score nahi badhega. Ready ho toh /quiz bol.",
    ],
    "laugh": [
        "Itna confidence mock ke result ke baad bhi rakhna.",
        "Hasi acchi hai, par accuracy isse zyada sharp honi chahiye.",
        "Comedian baad me banna, pehle aaj ka target khatam kar.",
    ],
    "fire": [
        "Energy solid hai. Ab isko continuous +1 streak me convert karke dikha.",
        "Fire tabhi maana jayega jab 5-streak lagayega.",
    ],
    "angry": [
        "Gussa sahi jagah laga — jo chapter weak hai uspe nikal.",
        "Chill bhai, ego mujhse nahi apne negative marks se lada.",
    ],
    "default": [
        "Samajh gaya. Ab bata — koi doubt atka hai ya ek quick quiz lagayega?",
        "Thik hai, break over. Kaunsa chapter revise kar raha hai aaj?",
        "Noted. Seedha question ya topic bhej, wahi se start karte hain.",
    ],
}

_SAD_EMOJIS = {"😢", "😭", "😔", "😞", "☹️", "😥", "🥺", "💔", "😩", "😫"}
_LAUGH_EMOJIS = {"😂", "🤣", "😆", "😹", "💀", "😜", "🤪"}
_FIRE_EMOJIS = {"🔥", "⚡", "💪", "🚀", "😎", "👑", "💯"}
_ANGRY_EMOJIS = {"😡", "🤬", "😤", "😠", "👊"}

# Common NEET/JEE misconceptions for silent Smart GC Auto-Intervention
_MISCONCEPTIONS: list[tuple[str, str]] = [
    (
        r"entropy\s+(humesha|hamesha|always)\s+(badhti|increases)",
        "Quick fact-check: Entropy humesha sirf isolated system (ya Universe) ki badhti hai, har system ki nahi (ΔS_system < 0 possible hai).",
    ),
    (
        r"(centrifugal|pseudo)\s+force\s+(is\s+real|asli|reaction\s+of\s+centripetal)",
        "Quick fact-check: Centrifugal force pseudo force hai (non-inertial frame me), centripetal ka action-reaction pair nahi hota.",
    ),
    (
        r"(mitosis|meiosis)\s+.*(atp|energy)\s+.*no",
        "Quick fact-check: Cell division aur spindle movement ATP-dependent active processes hain.",
    ),
    (
        r"(ph)\s+(of|ka)\s+water\s+.*(always|humesha)\s*7",
        "Quick fact-check: Pure water ka pH sirf 25°C pe 7 hota hai. Temperature badhne pe Kw badhta hai aur pH 7 se kam ho jaata hai.",
    ),
    (
        r"current\s+(is\s+a\s+)?vector",
        "Quick fact-check: Electric current me magnitude aur direction dono hote hain, par yeh scalar quantity hai (vector addition follow nahi karta).",
    ),
    (
        r"(work\s+done)\s+by\s+friction\s+(always|humesha)\s+negative",
        "Quick fact-check: Friction ka work done positive bhi ho sakta hai (e.g. block kept on accelerating truck) — frame pe depend karta hai.",
    ),
    (
        r"xylem\s+.*(bidirectional|both\s+directions|dono\s+direction)",
        "Quick fact-check: Xylem transport unidirectional hai (roots to leaves), phloem bidirectional (multidirectional) hota hai — NCERT trap!",
    ),
]


def _extract_subject(lower: str) -> str:
    for pattern, subj in _SUBJECT_PATTERNS:
        if re.search(pattern, lower):
            return subj
    return "ALL"


def _extract_count(lower: str, default: int = 1, max_val: int = 15) -> int:
    m = re.search(r"\b(\d{1,2})\s*(?:q|qs|ques|question|questions|pyq|pyqs|poll|polls|sawal)?\b", lower)
    if m:
        val = int(m.group(1))
        if 1 <= val <= max_val:
            return val
    return default


def _extract_stream(lower: str) -> str | None:
    has_neet = bool(re.search(r"\bneet\b", lower))
    has_jee = bool(re.search(r"\bjee\b", lower))
    if has_neet and has_jee:
        return "BOTH"
    if has_neet:
        return "NEET"
    if has_jee:
        return "JEE"
    return None


def detect_intent(text: str) -> tuple[str | None, dict[str, Any]]:
    """
    Detect natural Hinglish/English bot commands without requiring leading '/'.
    Returns (intent_name, params_dict) or (None, {}).
    """
    lower = " ".join((text or "").lower().split())
    if not lower:
        return None, {}

    # Remove leading 'kai' / '@bot' noise for cleaner matching
    clean = re.sub(r"^(?:hey\s+|oye\s+|sun\s+|bhai\s+)?kai[,:\s]+", "", lower).strip()
    subject = _extract_subject(clean)
    stream = _extract_stream(clean)

    # 1) Auto Quiz OFF / ON
    if re.search(r"\b(auto\s*quiz|autoquiz)\b", clean):
        if re.search(r"\b(off|band|stop|rok|ruk|pause|disable)\b", clean):
            return "autoquiz_off", {}
        if re.search(r"\b(on|chalu|start|lagao|laga|enable|shuru)\b", clean):
            m_min = re.search(r"\b(\d{1,3})\s*(?:min|mins|minute|minutes|m)\b", clean)
            interval = max(1, min(180, int(m_min.group(1)))) if m_min else 10
            return "autoquiz_on", {
                "interval": interval,
                "stream": stream or "BOTH",
                "subject": subject,
            }

    # 2) Weak chapter drill
    if re.search(r"\b(weak|kamzor)\b", clean) and re.search(r"\b(chapter|topic|ques|question|drill|practice|laga|de)\b", clean):
        return "weak_drill", {"count": _extract_count(clean, default=5, max_val=10)}

    # 3) PDF Report
    if re.search(r"\b(pdf|report|scorecard|result\s*pdf)\b", clean):
        return "report", {}

    # 4) Roast command
    if re.search(r"\b(roast|maar\s+isko|bajao|reality\s*check|troll)\b", clean):
        return "roast", {}

    # 5) Daily Top 50
    if re.search(r"\b(daily\s*top|top\s*50|24\s*h|aaj\s*ka\s*top)\b", clean):
        return "dailytop", {}

    # 6) Leaderboard
    if re.search(r"\b(leaderboard|leader\s*board|standings|topper|toppers|lb)\b", clean):
        return "leaderboard", {"stream": stream}

    # 7) Profile / Rank
    if re.search(r"\b(mera\s*rank|my\s*rank|rank\s*kya|profile|meri\s*accuracy|my\s*stats|mera\s*score)\b", clean):
        return "profile", {}

    # 8) Mock Test
    if re.search(r"\b(mock|test\s*laga|mock\s*test|full\s*test)\b", clean):
        cnt = _extract_count(clean, default=10, max_val=30)
        return "mock", {"subject": subject, "count": cnt, "stream": stream}

    # 9) PYQ / Quiz / Fresh Question Generation (e.g., "cell biology ke 5 questions bnao", "pw level physics mcq do")
    if re.search(r"\b(pyq|pyqs|quiz|poll|polls|sawal|question|questions|mcq|mcqs|dpp)\b", clean) and re.search(
        r"\b(chala|start|de|do|dedo|bhej|bhejo|laga|lagao|kar|karo|shuru|puch|pooch|launch|run|begin|banao|bnao|banake|generate|give|send|chahiye)\b",
        clean,
    ):
        is_pyq = bool(re.search(r"\b(pyq|pyqs)\b", clean))
        cnt = _extract_count(clean, default=3 if re.search(r"\b(questions|mcqs|dpp|banao|bnao|banake|generate)\b", clean) else 1, max_val=8)
        # Extract chapter/topic if user named a specific chapter/topic (e.g. "electrostatics ke 5 mcq do")
        topic_clean = re.sub(
            r"\b(neet|jee|bio|biology|phy|physics|chem|chemistry|math|maths|mathematics|pw|allen|aakash|nta|latest|level|ke|ki|ka|pe|par|on|of|for|some|more|fresh|new|pyq|pyqs|quiz|poll|polls|sawal|question|questions|mcq|mcqs|dpp|chala|start|de|do|dedo|bhej|bhejo|laga|lagao|kar|karo|shuru|puch|pooch|launch|run|begin|banao|bnao|banake|generate|give|send|me|mujhe|chahiye|plz|please|bhai|\d+)\b",
            " ",
            clean,
        )
        topic_clean = " ".join(topic_clean.split()).strip(" ,.-?!")
        if len(topic_clean) >= 3 or re.search(r"\b(pw|allen|aakash|latest|fresh|new|banao|bnao|banake|generate|dpp)\b", clean):
            return "gen_questions", {
                "subject": subject,
                "topic": topic_clean or (subject if subject != "ALL" else "High-Yield NEET/JEE"),
                "count": max(1, min(6, cnt)),
                "stream": stream,
            }
        return ("pyq" if is_pyq else "quiz"), {
            "subject": subject,
            "count": cnt,
            "stream": stream,
        }

    # 10) Settings panel
    if re.search(r"\b(settings|setup|config|configure)\b", clean):
        return "settings", {}

    return None, {}


def detect_concept_misconception(chat_id: int, text: str, cooldown_sec: int = 300) -> str | None:
    """
    Cooldown-gated Smart GC Auto-Intervention.
    Returns a crisp 1-line fact-check if a common NEET/JEE misconception is spotted, else None.
    """
    if not text or len(text) < 12 or len(text) > 400:
        return None
    now = time.monotonic()
    if now - _GC_FACTCHECK_COOLDOWN.get(chat_id, 0.0) < cooldown_sec:
        return None

    lower = text.lower()
    for pattern, correction in _MISCONCEPTIONS:
        if re.search(pattern, lower):
            _GC_FACTCHECK_COOLDOWN[chat_id] = now
            return correction
    return None


def can_send_sticker_reply(chat_id: int, cooldown_sec: int = 45) -> bool:
    now = time.monotonic()
    if now - _GC_STICKER_COOLDOWN.get(chat_id, 0.0) < cooldown_sec:
        return False
    _GC_STICKER_COOLDOWN[chat_id] = now
    return True


def get_sticker_reply(emoji: str | None) -> str:
    """Return a context-aware natural Hinglish 1-liner for incoming stickers/GIFs."""
    e = (emoji or "").strip()
    if e in _SAD_EMOJIS:
        return random.choice(_STICKER_REPLIES["sad"])
    if e in _LAUGH_EMOJIS:
        return random.choice(_STICKER_REPLIES["laugh"])
    if e in _FIRE_EMOJIS:
        return random.choice(_STICKER_REPLIES["fire"])
    if e in _ANGRY_EMOJIS:
        return random.choice(_STICKER_REPLIES["angry"])
    return random.choice(_STICKER_REPLIES["default"])


_MOOD_VALID = {"hype", "roast", "shocked", "study_grind", "chill_ok", "laugh", "none"}

_MOOD_EMOJI_MAP: list[tuple[set[str], str]] = [
    ({"😂", "🤣", "😆", "😹", "😜", "🤪"}, "laugh"),
    ({"😱", "🤯", "😳", "💀", "☠️", "⚡", "😵"}, "shocked"),
    ({"😭", "😢", "😔", "😞", "🥺", "💔", "🤡", "👎", "🙄"}, "roast"),
    ({"🔥", "😎", "💪", "🚀", "👑", "💯", "🏆", "👏"}, "hype"),
    ({"📚", "📖", "✍️", "📝", "🎯", "🧠", "⏳", "🤓"}, "study_grind"),
]


def detect_sticker_mood(emoji: str | None) -> str:
    """Map an incoming sticker's emoji to one of KAI's 6 curated moods."""
    e = (emoji or "").strip()
    for emojis, mood in _MOOD_EMOJI_MAP:
        if e in emojis:
            return mood
    return "chill_ok"


def extract_mood_tag(text: str) -> tuple[str, str]:
    """Strip hidden [MOOD:...] tag from AI output and return (clean_text, mood)."""
    if not text:
        return "", "none"
    m = re.search(r"\[MOOD:([a-zA-Z_]+)\]", text)
    mood = "none"
    if m:
        cand = m.group(1).strip().lower()
        if cand in _MOOD_VALID:
            mood = cand
    clean = re.sub(r"\s*\[MOOD:[a-zA-Z_]+\]\s*", " ", text).strip()
    return clean, mood
