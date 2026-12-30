"""Configuration & multi-key settings for KAI v4.0 ULTIMATE — NEET & JEE Smart Quiz + Study Companion."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATASET_DIR = Path(os.getenv("DATASET_DIR", str(BASE_DIR / "dataset")))
REPORTS_DIR = DATA_DIR / "reports"
DB_PATH = DATA_DIR / "kai_quizbot.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
DATASET_DIR.mkdir(parents=True, exist_ok=True)

# Telegram Bot Credentials
BOT_TOKEN: str = (os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
OWNER_ID: int = int(os.getenv("OWNER_ID", "0") or 0)
OWNER_IDS: set[int] = {
    int(uid.strip())
    for uid in os.getenv("OWNER_IDS", "").split(",")
    if uid.strip().isdigit()
}
if OWNER_ID:
    OWNER_IDS.add(OWNER_ID)

ALIZA_USER_IDS: set[int] = {
    int(uid.strip())
    for uid in os.getenv("ALIZA_USER_IDS", "").split(",")
    if uid.strip().isdigit()
}

SUDO_USERS: set[int] = {
    int(uid.strip())
    for uid in os.getenv("SUDO_USERS", "").split(",")
    if uid.strip().isdigit()
} | OWNER_IDS

# Optional MongoDB Long-Term Global Memory (auto-falls back to SQLite if unset)
MONGO_URI: str = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME: str = os.getenv("MONGO_DB_NAME", "kai_neet_jee_bot").strip()

# Branding & Links (editable live via stealth /owner)
BOT_NAME: str = os.getenv("BOT_NAME", "KAI")
BRAND_TAG: str = os.getenv("BRAND_TAG", "KAI • EGO NETWORKS")
SUPPORT_CHANNEL: str = os.getenv("SUPPORT_CHANNEL", "https://t.me/EGOxCORE")
SUPPORT_GROUP: str = os.getenv("SUPPORT_GROUP", "https://t.me/EGOxCORE")
FORCE_SUB_CHANNEL: str = os.getenv("FORCE_SUB_CHANNEL", "@EGOxCORE, @studieszonex").strip()
EXTRA_FORCE_SUB_CHANNELS: list[str] = ["@studieszonex"]
LOGGER_GROUP_ID: int = int(os.getenv("LOGGER_GROUP_ID") or os.getenv("LOG_GROUP_ID") or "0")
START_MEDIA_URL: str = os.getenv("START_MEDIA_URL", "").strip()
PING_MEDIA_URL: str = os.getenv("PING_MEDIA_URL", "").strip()


def _parse_keys(multi_env: str, single_env: str) -> list[str]:
    keys = [k.strip() for k in os.getenv(multi_env, "").split(",") if k.strip()]
    single = os.getenv(single_env, "").strip()
    if single and single not in keys:
        keys.insert(0, single)
    return keys


# Multi-Key Auto-Rotation Pools (inspired by OLIVIAA V8.3)
GEMINI_API_KEYS: list[str] = _parse_keys("GEMINI_API_KEYS", "GEMINI_API_KEY")
GEMINI_API_KEY: str = GEMINI_API_KEYS[0] if GEMINI_API_KEYS else ""
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

GROQ_API_KEYS: list[str] = _parse_keys("GROQ_API_KEYS", "GROQ_API_KEY")
GROQ_API_KEY: str = GROQ_API_KEYS[0] if GROQ_API_KEYS else ""
GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

# WebApp / Cloud Deploy Server
PORT: int = int(os.getenv("PORT", "8080"))
HOST: str = os.getenv("HOST", "0.0.0.0")
WEBAPP_URL: str = os.getenv("WEBAPP_URL", "").strip()

# NTA Exam Constants
MARKS_CORRECT: int = 4
MARKS_WRONG: int = -1
MARKS_SKIPPED: int = 0
DEFAULT_POLL_TIMER: int = int(os.getenv("DEFAULT_POLL_TIMER", "0"))
DEFAULT_AUTO_INTERVAL: int = int(os.getenv("DEFAULT_AUTO_INTERVAL", "15"))
MAX_VIDEO_BYTES: int = 20 * 1024 * 1024  # 20 MB Telegram Bot API max (uses Gemini Files API >12 MB)

EXAM_STREAMS = {
    "NEET": ["Biology", "Chemistry", "Physics"],
    "JEE": ["Physics", "Chemistry", "Mathematics"],
    "BOTH": ["Biology", "Chemistry", "Physics", "Mathematics"],
}

SUBJECT_EMOJIS = {
    "Biology": "🧬",
    "Chemistry": "🧪",
    "Physics": "⚡",
    "Mathematics": "📐",
}

RANKS = [
    (0, "Unranked Aspirant"),
    (100, "NCERT Contender"),
    (300, "Concept Tactician"),
    (700, "Mock Grinder"),
    (1500, "Top 1% Striker"),
    (3000, "AIIMS / IIT Caliber"),
    (6000, "AIR-1 Egoist"),
]


def get_rank(xp: int) -> str:
    rank = RANKS[0][1]
    for threshold, title in RANKS:
        if xp >= threshold:
            rank = title
    return rank
