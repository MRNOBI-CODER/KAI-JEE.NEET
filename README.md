# 𝐊𝐀𝐈 — 𝐍𝐄𝐄𝐓 & 𝐉𝐄𝐄 𝐒𝐦𝐚𝐫𝐭 𝐐𝐮𝐢𝐳 + 𝐒𝐭𝐮𝐝𝐲 𝐂𝐨𝐦𝐩𝐚𝐧𝐢𝐨𝐧 𝐁𝐨𝐭 (v4.0 ULTIMATE)

Single unified Telegram bot built for **NEET UG** and **JEE Main / Advanced** aspirants — combining automated NTA `+4 / -1` Quiz Polls, a balanced **Jinpachi Ego × Kiyotaka Ayanokoji × Friendly Topper Senior** AI mentor, full multimodal doubt solving (Text, Photo, Voice, Video, YouTube Lectures), separate NEET/JEE group tracks, and a hidden Owner Control Center.

---

## Key Highlights (v4.0 ULTIMATE)

- **Strict UI vs. Chat Language Split**
  - **UI, Menus, Setup Cards, Leaderboards & System Messages:** 100% Clean Professional English with minimal small-caps aesthetic and Telegram Bot API 9.4 colored buttons (`primary`, `success`, `danger`).
  - **Conversational Replies, `+4 / -1` Poll Reactions, Doubts & Voice:** Natural mix of sharp English + real human Hinglish — zero robotic templates.
- **Auto-Pinned Dynamic Group Entry (`MY_CHAT_MEMBER`)**
  - When KAI is added to any Group Chat (GC), it generates a fresh, non-repeated ego-challenge declaration, attaches the **Admin-Only 1-Tap Setup Card**, and auto-pins it (gracefully skipping pin if permission is missing).
  - Admins configure Exam Mode (`NEET Only` / `JEE Only` / `Both`), Auto Quiz Polls, Subject Filter, Interval, Live `+4 / -1` Reactions, Reaction Stickers/GIFs, and Natural Doubt Solver in one tap (`/settings`).
- **Full Multimodal NEET & JEE Doubt Engine**
  - **Text & Reply-to-Poll:** Ask in DM, mention KAI in GC, or reply `"samjha de"` to any quiz poll for an instant step-by-step NCERT/JEE breakdown + fastest exam shortcut.
  - **Photo / Image Doubts:** Send any question photo or handwritten derivation for OCR + solution.
  - **Voice Notes:** Speak your doubt in Hinglish/English for direct conceptual clarification.
  - **Video Clips (`<= 18 MB`):** Send short lecture clips or problem recordings for timestamped explanation.
  - **YouTube Lecture Analyzer (`/yt <url>` or paste link):** Extracts metadata & transcript, delivers NEET/JEE exam-focused revision notes + PYQ traps, and attaches a 1-tap **`Quiz Me On This Lecture (3 Polls)`** button.
- **OLIVIAA-Inspired Reliability & Memory**
  - **Multi-Key Auto-Rotation:** Comma-separated `GEMINI_API_KEYS` and `GROQ_API_KEYS` pools with automatic failover on rate limits.
  - **Unified Student Memory (MongoDB + SQLite Hybrid):** Tracks full student identity (`Name`, `@username`, `user_id`), stream (`NEET`/`JEE`), weak chapters, combo streaks, accuracy, and past chat context.
  - **Multi-Owner Stealth `/owner` Panel:** Supports `OWNER_IDS` (100% hidden from regular users) for Start/Ping media, Force-Sub, Sticker/GIF reaction pools, Quiz Pack uploads, Broadcast, Logger, Sudo, and DB Backup.
- **Complete Exam & Community Toolkit**
  - Built-in verified MCQs across Biology, Chemistry, Physics, and JEE Maths + 1-command importer (`scripts/import_neural_arun.py`) for 20,195+ PYQs.
  - Timed NTA `+4 / -1` `/mock`, `/chapter`, `/neet`, `/jee`, `/pyq`, `/quiz`, ReportLab `/report` PDF scorecards, FastAPI Dark-Obsidian CBT Mini App, separate NEET/JEE Group Leaderboards, `/dailytop` Universal Top 50, Smart Anti-Spam Sleep/Wake, and Nightly 9 PM IST Toppers.

---

## Quick Start (Local / Termux)

```bash
git clone <your-repo-url>
cd kai_neet_jee_bot
cp .env.example .env
# Fill BOT_TOKEN, OWNER_IDS, and at least one GEMINI_API_KEYS or GROQ_API_KEYS
pip install -r requirements.txt
python main.py
```

### Optional: Import 20,195+ PYQs
```bash
python scripts/import_neural_arun.py
```

---

## Multi-Cloud Deployment Ready

Includes ready-to-use manifests for **Heroku** (`app.json`, `Procfile`), **Render** (`render.yaml`), **Railway** (`railway.json`, `nixpacks.toml`), and **Docker / VPS** (`Dockerfile`, `docker-compose.yml`).

### Required Environment Variables
| Variable | Description |
| :--- | :--- |
| `BOT_TOKEN` | Telegram Bot Token from `@BotFather` |
| `OWNER_IDS` | Comma-separated Telegram User IDs for hidden `/owner` access |
| `GEMINI_API_KEYS` | Comma-separated Gemini API keys (auto-rotates on quota/429) |
| `GROQ_API_KEYS` | Optional comma-separated Groq API keys for fallback |
| `MONGO_URI` | Optional MongoDB URI (falls back cleanly to local SQLite if omitted) |
| `WEBAPP_URL` | Optional public HTTPS URL for the FastAPI CBT Mini App |
