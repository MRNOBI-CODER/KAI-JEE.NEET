"""KAI Natural Humanizer & Egoist Mood Engine (ported from OLIVIAA for KAI's Egoist Sher persona)."""

from __future__ import annotations

import random
import re

SLOP_PATTERNS = [
    re.compile(r"\bas an ai\b[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bas a language model\b[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bi('?m| am) a(n)? (ai|virtual|digital) assistant\b[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bhow can i (help|assist) you( today)?\b[.!?]?", re.IGNORECASE),
    re.compile(r"\bi('?m| am) here to (help|assist)( you)?\b[.!?]?", re.IGNORECASE),
    re.compile(r"\bi('?d| would) be happy to (help|assist)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bfeel free to (ask|let me know|reach out)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\blet me know if you need anything else\b[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"^\s*(certainly|sure thing|of course|absolutely)!\s*", re.IGNORECASE),
]

ROLEPLAY_ACTION_RE = re.compile(r"\*(?![*\s])([^\*\n]{1,60}?)(?<!\s)\*")

REFUSAL_MARKERS = (
    "i'm sorry, but i can't comply",
    "i cannot comply",
    "i can't comply",
    "i'm sorry, i can't help with that",
    "i cannot fulfill this request",
    "as an ai",
    "as a language model",
    "against my guidelines",
    "i'm unable to comply",
    "i can't engage",
    "cannot encourage",
)

KAI_REFUSAL_COMEBACKS = (
    "Chal hatt 😂 itna drama mat kar — sidha baat kar ya NCERT khol 🌚",
    "Itna attitude exam hall me dikhana, yahan nahi 💀",
    "Bakchodi kam kar aur kaam ki baat pe aa 🌚",
)

# Real-time Egoist KAI Mood Detector
_EGO_CHECK_RE = re.compile(
    r"\b(nhi padhna|nahi padhna|nhi bhejunga|nahi bhejunga|kal se|kal padhunga|kal padhungi|man nahi|mann nahi|"
    r"bore ho|boring|alas|aalas|lazy|chhod|chhodo|skip|nahi hoga|nhi hoga|koi nhi|koi nahi|baad me|thak gaya|neend aa)\b",
    re.IGNORECASE,
)
_STRESS_RE = re.compile(
    r"\b(sad|dukh|depressed|stress|stressed|tension|darr|dar lag|fail ho|score kam|marks kam|ro raha|ro rahi|"
    r"toot gaya|burnout|overthink|anxiety|akela|demotivat)\b",
    re.IGNORECASE,
)
_BANTER_RE = re.compile(
    r"\b(haha|hehe|lol|lmao|roast|masti|joke|funny|bro|bhai|oye|abe|chup|pagal|bakwas|attitude|😂|😭|💀|🌚)\b",
    re.IGNORECASE,
)
_WIN_RE = re.compile(
    r"\b(top kiya|full marks|sahi hua|crack|pass ho|jeet|streak|mock me|650\+|680\+|99 percentile|complete kar liya)\b",
    re.IGNORECASE,
)


def detect_kai_mood(user_text: str) -> tuple[str, str]:
    """Return (mood_key, directive) tailored to KAI's Jinpachi Ego x Kiyotaka Ayanokoji persona."""
    txt = (user_text or "").strip()
    if _STRESS_RE.search(txt):
        return (
            "ayanokoji_calm",
            "Student is genuinely stressed/low. Switch to calm Kiyotaka Ayanokoji strategist mode: "
            "zero judgment, stabilize them in 1-2 grounded lines, and give ONE small doable step right now.",
        )
    if _EGO_CHECK_RE.search(txt):
        return (
            "ego_check",
            "Student is making excuses, refusing to study, or slacking. Switch to Jinpachi Ego sher-maker mode: "
            "hit their ego sharply (use 💀 or 🌚 naturally), remind them competition isn't sleeping, and drop a crisp challenge.",
        )
    if _WIN_RE.search(txt):
        return (
            "sharp_respect",
            "Student hit a win or milestone. Give calm Ayanokoji respect — acknowledge it cleanly, then push them not to get complacent.",
        )
    if _BANTER_RE.search(txt):
        return (
            "witty_banter",
            "Playful banter vibe. Match their energy like a sharp, cool, witty senior dost (use 😂, 😭, or 🌚 naturally if it fits).",
        )
    return (
        "composed_senior",
        "Default KAI mode: smart, cool, composed Indian topper senior — crisp, real Hinglish texting energy.",
    )


def is_robotic_refusal(text: str) -> bool:
    low = (text or "").strip().lower().replace("’", "'").replace("‘", "'")
    return any(m in low for m in REFUSAL_MARKERS)


def strip_ai_slop(text: str, *, keep_formatting: bool = False) -> str:
    cleaned = (text or "").strip()
    if is_robotic_refusal(cleaned):
        return random.choice(KAI_REFUSAL_COMEBACKS)
    for pat in SLOP_PATTERNS:
        cleaned = pat.sub("", cleaned)
    if not keep_formatting:
        cleaned = ROLEPLAY_ACTION_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def compute_typing_delay(text: str) -> float:
    base = 0.12
    per_char = min(len(text) * 0.0022, 0.25)
    return max(0.10, min(0.38, base + per_char + random.uniform(-0.02, 0.05)))


def chunk_casual_reply(text: str, max_chunks: int = 2) -> list[str]:
    """
    OLIVIA-style natural texting bubble splitter for SHORT casual chat only.
    Never splits structured study doubts, bullet lists, or long explanations.
    """
    clean = (text or "").strip()
    if not clean:
        return []
    # Keep structured study answers / bullets / long explanations in 1 clean message
    if len(clean) > 220 or "•" in clean or "1)" in clean or "1." in clean or "```" in clean:
        return [clean]
    if "\n\n" in clean:
        parts = [p.strip() for p in clean.split("\n\n") if p.strip()]
        if 2 <= len(parts) <= max_chunks and all(len(p) >= 8 for p in parts):
            return parts[:max_chunks]
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    if len(lines) == 2 and min(len(lines[0]), len(lines[1])) >= 10:
        return lines
    return [clean]
