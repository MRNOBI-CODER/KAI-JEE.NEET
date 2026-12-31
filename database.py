"""Hybrid Persistence Layer: SQLite WAL core + Optional MongoDB Long-Term Student Memory."""

from __future__ import annotations

import atexit
import json
import logging
import re
import sqlite3
import tempfile
import threading
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()


class MongoMemoryMirror:
    """MongoDB cloud persistence layer: full SQLite snapshot backup/restore + student memory."""

    def __init__(self) -> None:
        self.db = None
        if not config.MONGO_URI:
            return
        try:
            from pymongo import MongoClient

            kwargs: dict[str, Any] = {"serverSelectionTimeoutMS": 8000}
            if config.MONGO_URI.startswith("mongodb+srv://") or "tls=true" in config.MONGO_URI.lower():
                try:
                    import certifi
                    kwargs["tlsCAFile"] = certifi.where()
                except ImportError:
                    pass
            client = MongoClient(config.MONGO_URI, **kwargs)
            client.admin.command("ping")
            self.db = client[config.MONGO_DB_NAME]
            logger.info("MongoDB cloud persistence connected (%s).", config.MONGO_DB_NAME)
        except Exception as exc:
            logger.warning("MongoDB unavailable (%s); continuing with SQLite persistence.", exc)
            self.db = None

    def restore_sqlite(self, db_path: Path) -> bool:
        """Restore full SQLite database snapshot from MongoDB on fresh Heroku dyno boot."""
        if not self.enabled:
            return False
        try:
            # ALWAYS restore from MongoDB cloud snapshot on boot (overrides any stale repo-committed .db file!)
            doc = self.db.kai_cloud_backup.find_one({"_id": "sqlite_snapshot_v1"})
            if not doc or not doc.get("data"):
                return False
            raw = zlib.decompress(bytes(doc["data"]))
            if not raw.startswith(b"SQLite format 3"):
                logger.warning("MongoDB snapshot header invalid; skipping restore.")
                return False
            db_path.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("-wal", "-shm"):
                stale = Path(f"{db_path}{suffix}")
                if stale.exists():
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            tmp = db_path.with_suffix(".restore.tmp")
            tmp.write_bytes(raw)
            tmp.replace(db_path)
            logger.info("Restored KAI SQLite DB from MongoDB cloud snapshot (%d bytes).", len(raw))
            return True
        except Exception as exc:
            logger.warning("MongoDB SQLite restore skipped: %s", exc)
            return False

    def backup_sqlite(self, db_path: Path) -> bool:
        """Create a WAL-safe compressed SQLite snapshot and persist it to MongoDB."""
        if not self.enabled or not db_path.exists():
            return False
        tmp_path: Path | None = None
        try:
            try:
                from bson.binary import Binary
                wrap_bytes = Binary
            except ImportError:
                wrap_bytes = bytes

            with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
                tmp_path = Path(tf.name)
            with _LOCK:
                src = sqlite3.connect(db_path, timeout=30)
                dst = sqlite3.connect(tmp_path)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            raw = tmp_path.read_bytes()
            compressed = zlib.compress(raw, level=6)
            if len(compressed) > 14_500_000:
                logger.warning("SQLite snapshot exceeds 14.5MB BSON safety cap (%d bytes).", len(compressed))
                return False
            # Count active rows so a blank/corrupt dyno DB can NEVER wipe a populated cloud backup
            cur_users, cur_settings = 0, 0
            try:
                chk = sqlite3.connect(tmp_path)
                try:
                    cur_users = int(chk.execute("SELECT COUNT(*) FROM users").fetchone()[0])
                    cur_settings = int(chk.execute("SELECT COUNT(*) FROM bot_settings").fetchone()[0])
                finally:
                    chk.close()
            except Exception:
                pass
            existing_meta = self.db.kai_cloud_backup.find_one(
                {"_id": "sqlite_snapshot_v1"}, {"users_count": 1, "settings_count": 1}
            )
            if existing_meta:
                prev_u = int(existing_meta.get("users_count") or 0)
                prev_s = int(existing_meta.get("settings_count") or 0)
                if cur_users == 0 and cur_settings == 0 and (prev_u > 0 or prev_s > 0):
                    logger.warning("Blocked empty SQLite backup from overwriting populated MongoDB cloud snapshot.")
                    return False
            self.db.kai_cloud_backup.update_one(
                {"_id": "sqlite_snapshot_v1"},
                {
                    "$set": {
                        "data": wrap_bytes(compressed),
                        "raw_bytes": len(raw),
                        "compressed_bytes": len(compressed),
                        "users_count": cur_users,
                        "settings_count": cur_settings,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
            return True
        except Exception as exc:
            logger.warning("MongoDB SQLite cloud backup failed: %s", exc)
            return False
        finally:
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @property
    def enabled(self) -> bool:
        return self.db is not None

    def sync_student(self, user_id: int, doc: dict[str, Any]) -> None:
        if not self.enabled:
            return
        try:
            self.db.students.update_one(
                {"user_id": user_id},
                {"$set": {**doc, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        except Exception:
            pass

    def push_chat_turn(self, user_id: int, role: str, content: str) -> None:
        if not self.enabled:
            return
        try:
            self.db.students.update_one(
                {"user_id": user_id},
                {
                    "$push": {
                        "chat_history": {
                            "$each": [{"role": role, "content": content[:500]}],
                            "$slice": -10,
                        }
                    }
                },
                upsert=True,
            )
        except Exception:
            pass

    def get_student_memory(self, user_id: int) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            return self.db.students.find_one({"user_id": user_id}, {"_id": 0})
        except Exception:
            return None


class Database:
    def __init__(self, db_path: Path | str = config.DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.mongo = MongoMemoryMirror()
        self._dirty = False
        self._last_synced_mtime = 0.0
        # Auto-restore full DB from MongoDB on fresh Heroku restart/redeploy!
        self.mongo.restore_sqlite(self.db_path)
        self._init_schema()
        self._ensure_v5_columns()
        if self.mongo.enabled:
            self._last_synced_mtime = self._current_db_mtime()
            atexit.register(self.flush_cloud_backup)
            t = threading.Thread(target=self._cloud_sync_loop, name="kai-mongo-sync", daemon=True)
            t.start()

    def _current_db_mtime(self) -> float:
        m = 0.0
        for p_str in (str(self.db_path), f"{self.db_path}-wal"):
            fp = Path(p_str)
            if fp.exists():
                try:
                    m = max(m, fp.stat().st_mtime)
                except OSError:
                    pass
        return m

    def _mark_dirty(self, immediate: bool = False) -> None:
        self._dirty = True
        if immediate and self.mongo.enabled:
            threading.Thread(target=self.flush_cloud_backup, daemon=True).start()

    def flush_cloud_backup(self) -> None:
        if not self.mongo.enabled:
            return
        if self.mongo.backup_sqlite(self.db_path):
            self._dirty = False
            self._last_synced_mtime = self._current_db_mtime()

    def _cloud_sync_loop(self) -> None:
        while True:
            time.sleep(10)
            try:
                cur_m = self._current_db_mtime()
                if self._dirty or cur_m > self._last_synced_mtime:
                    self.flush_cloud_backup()
            except Exception:
                pass

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with _LOCK, self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    full_name TEXT DEFAULT '',
                    stream TEXT DEFAULT 'NEET',
                    xp INTEGER DEFAULT 0,
                    correct_count INTEGER DEFAULT 0,
                    wrong_count INTEGER DEFAULT 0,
                    streak_days INTEGER DEFAULT 0,
                    weak_chapters_json TEXT DEFAULT '{}',
                    chat_history_json TEXT DEFAULT '[]',
                    last_active_date TEXT DEFAULT '',
                    is_banned INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chats (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT DEFAULT '',
                    chat_type TEXT DEFAULT 'group',
                    auto_enabled INTEGER DEFAULT 0,
                    stream TEXT DEFAULT 'BOTH',
                    subject TEXT DEFAULT 'ALL',
                    interval_minutes INTEGER DEFAULT 15,
                    poll_timer INTEGER DEFAULT 0,
                    roast_mode TEXT DEFAULT 'savage',
                    reactions_enabled INTEGER DEFAULT 1,
                    media_reactions_enabled INTEGER DEFAULT 1,
                    natural_chat_enabled INTEGER DEFAULT 1,
                    auto_delete_sec INTEGER DEFAULT 0,
                    empty_poll_streak INTEGER DEFAULT 0,
                    is_sleeping INTEGER DEFAULT 0,
                    session_target INTEGER DEFAULT 25,
                    session_current INTEGER DEFAULT 0,
                    nightly_lb_enabled INTEGER DEFAULT 1,
                    last_sent_at TEXT DEFAULT '',
                    total_polls_sent INTEGER DEFAULT 0,
                    added_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS active_polls (
                    poll_id TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER DEFAULT 0,
                    question_id TEXT NOT NULL,
                    exam_track TEXT DEFAULT 'NEET',
                    subject TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    correct_option_id INTEGER NOT NULL,
                    answer_count INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS poll_answers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    poll_id TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    exam_track TEXT DEFAULT 'NEET',
                    subject TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    is_correct INTEGER NOT NULL,
                    answered_at TEXT NOT NULL,
                    UNIQUE(poll_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS mock_tests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    stream TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    total_questions INTEGER NOT NULL,
                    correct INTEGER NOT NULL,
                    wrong INTEGER NOT NULL,
                    skipped INTEGER NOT NULL,
                    nta_score INTEGER NOT NULL,
                    max_score INTEGER NOT NULL,
                    time_taken_sec INTEGER DEFAULT 0,
                    details_json TEXT DEFAULT '[]',
                    ai_diagnosis TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bookmarks (
                    user_id INTEGER NOT NULL,
                    question_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, question_id)
                );

                CREATE TABLE IF NOT EXISTS custom_questions (
                    id TEXT PRIMARY KEY,
                    exam TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    question TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    correct_index INTEGER NOT NULL,
                    explanation TEXT DEFAULT '',
                    year TEXT DEFAULT '',
                    difficulty TEXT DEFAULT 'Medium',
                    added_by INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sudo_users (
                    user_id INTEGER PRIMARY KEY,
                    added_at TEXT NOT NULL
                );
                """
            )
            # Safe forward migrations for existing databases
            def _migrate(table: str, cols: dict[str, str]) -> None:
                existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for col, cdef in cols.items():
                    if col not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {cdef}")

            _migrate("users", {
                "weak_chapters_json": "TEXT DEFAULT '{}'",
                "chat_history_json": "TEXT DEFAULT '[]'",
                "referred_by": "INTEGER DEFAULT 0",
                "referrals_count": "INTEGER DEFAULT 0",
            })
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS study_vault (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    source_type TEXT DEFAULT 'pdf',
                    source_ref TEXT DEFAULT '',
                    summary TEXT NOT NULL,
                    added_by INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            # One-time migration: turn off legacy 90s auto-delete default so KAI stops deleting its own GC replies
            migrated = conn.execute("SELECT value FROM bot_settings WHERE key='v63_autodelete_off'").fetchone()
            if not migrated:
                conn.execute("UPDATE chats SET auto_delete_sec = 0 WHERE auto_delete_sec = 90")
                conn.execute("INSERT OR REPLACE INTO bot_settings (key, value) VALUES ('v63_autodelete_off', '1')")
            _migrate("chats", {
                "roast_mode": "TEXT DEFAULT 'savage'",
                "reactions_enabled": "INTEGER DEFAULT 1",
                "media_reactions_enabled": "INTEGER DEFAULT 1",
                "natural_chat_enabled": "INTEGER DEFAULT 1",
                "auto_delete_sec": "INTEGER DEFAULT 0",
                "empty_poll_streak": "INTEGER DEFAULT 0",
                "is_sleeping": "INTEGER DEFAULT 0",
                "session_target": "INTEGER DEFAULT 25",
                "session_current": "INTEGER DEFAULT 0",
                "nightly_lb_enabled": "INTEGER DEFAULT 1",
            })
            _migrate("active_polls", {
                "message_id": "INTEGER DEFAULT 0",
                "exam_track": "TEXT DEFAULT 'NEET'",
                "answer_count": "INTEGER DEFAULT 0",
            })
            _migrate("poll_answers", {
                "exam_track": "TEXT DEFAULT 'NEET'",
            })

            now = datetime.now(timezone.utc).isoformat()
            for uid in config.SUDO_USERS:
                conn.execute(
                    "INSERT OR IGNORE INTO sudo_users (user_id, added_at) VALUES (?, ?)",
                    (uid, now),
                )

    # ---------- Settings ----------
    def get_setting(self, key: str, default: str = "") -> str:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with _LOCK, self._conn() as conn:
            conn.execute(
                "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        self._mark_dirty(immediate=True)

    def delete_setting(self, key: str) -> None:
        with _LOCK, self._conn() as conn:
            conn.execute("DELETE FROM bot_settings WHERE key = ?", (key,))
        self._mark_dirty(immediate=True)

    def is_maintenance(self) -> bool:
        return self.get_setting("maintenance", "0") == "1"

    def get_force_sub_list(self) -> list[str]:
        """Return list of active Force-Sub channels (supports multiple comma/space-separated channels; 'OFF' disables all)."""
        raw = self.get_setting("force_sub", "__DEFAULT__")
        if raw != "__DEFAULT__" and (not raw or raw.strip().upper() in ("OFF", "NONE", "0")):
            return []
        source_str = (config.FORCE_SUB_CHANNEL or "") if raw == "__DEFAULT__" else raw
        parts = [p.strip() for p in re.split(r"[,\s]+", source_str) if p.strip()]
        for extra in getattr(config, "EXTRA_FORCE_SUB_CHANNELS", []):
            extra_slug = extra.split("t.me/")[-1].strip("/").lstrip("@").lower()
            if extra_slug and not any(p.split("t.me/")[-1].strip("/").lstrip("@").lower() == extra_slug for p in parts):
                parts.append(extra)
        return parts

    def get_force_sub(self) -> str:
        channels = self.get_force_sub_list()
        return ", ".join(channels)

    def get_logger_id(self) -> int:
        try:
            return int(self.get_setting("logger_id", str(config.LOGGER_GROUP_ID)))
        except ValueError:
            return 0

    def get_welcome_media(self) -> str:
        return self.get_setting("welcome_media", "") or ""

    def get_mood_stickers(self, mood: str) -> list[str]:
        """Return mood-tagged sticker pool, falling back only to tightly matching legacy pools."""
        m = (mood or "").strip().lower()
        items = self.get_media_pool(f"stickers_{m}")
        if items:
            return items
        if m == "hype":
            return self.get_media_pool("stickers_right")
        if m == "roast":
            return self.get_media_pool("stickers_wrong")
        return []

    def get_start_media(self) -> str:
        return self.get_setting("start_media", config.START_MEDIA_URL)

    def get_ping_media(self) -> str:
        return self.get_setting("ping_media", config.PING_MEDIA_URL)

    def get_bot_name(self) -> str:
        return self.get_setting("bot_name", config.BOT_NAME)

    def get_media_pool(self, key: str) -> list[str]:
        raw = self.get_setting(key, "[]")
        try:
            arr = json.loads(raw)
            return [str(x) for x in arr if x] if isinstance(arr, list) else []
        except Exception:
            return []

    def add_media_to_pool(self, key: str, file_id: str) -> int:
        pool = self.get_media_pool(key)
        if file_id not in pool:
            pool.append(file_id)
        self.set_setting(key, json.dumps(pool))
        return len(pool)


    # ---------- Smart Sticker Bank (OLIVIA-style Owner View & Curation) ----------
    def get_sticker_bank(self) -> list[dict[str, Any]]:
        raw = self.get_setting("kai_sticker_bank", "[]")
        try:
            arr = json.loads(raw)
            return [x for x in arr if isinstance(x, dict) and x.get("file_id")] if isinstance(arr, list) else []
        except Exception:
            return []

    def add_smart_sticker(
        self,
        file_id: str,
        file_unique_id: str,
        emoji: str = "",
        set_name: str = "manual",
        description: str = "",
        source: str = "manual",
    ) -> int:
        bank = self.get_sticker_bank()
        for item in bank:
            if item.get("file_id") == file_id or (file_unique_id and item.get("file_unique_id") == file_unique_id):
                return len(bank)
        bank.append({
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "emoji": emoji or "",
            "set_name": set_name or "manual",
            "description": (description or "")[:200],
            "source": source,
            "added_at": datetime.now(timezone.utc).isoformat(),
        })
        self.set_setting("kai_sticker_bank", json.dumps(bank))
        return len(bank)

    def list_sticker_packs(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for item in self.get_sticker_bank():
            pname = item.get("set_name") or "manual"
            counts[pname] = counts.get(pname, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    def delete_sticker_pack(self, pack_name: str) -> int:
        target = (pack_name or "").strip().lower()
        bank = self.get_sticker_bank()
        kept = [x for x in bank if (x.get("set_name") or "").strip().lower() != target]
        removed = len(bank) - len(kept)
        if removed:
            self.set_setting("kai_sticker_bank", json.dumps(kept))
        return removed

    def clear_smart_stickers(self, source_only: str | None = None) -> int:
        bank = self.get_sticker_bank()
        if source_only:
            kept = [x for x in bank if x.get("source") != source_only]
        else:
            kept = []
        removed = len(bank) - len(kept)
        self.set_setting("kai_sticker_bank", json.dumps(kept))
        return removed

    def get_auto_learn_stickers(self) -> bool:
        return self.get_setting("auto_learn_stickers", "0") == "1"

    def set_auto_learn_stickers(self, enabled: bool) -> None:
        self.set_setting("auto_learn_stickers", "1" if enabled else "0")

    # ---------- Sudo ----------
    def is_sudo(self, user_id: int) -> bool:
        if user_id in config.OWNER_IDS:
            return True
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT 1 FROM sudo_users WHERE user_id = ?", (user_id,)).fetchone()
            return bool(row)

    def add_sudo(self, user_id: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            conn.execute("INSERT OR IGNORE INTO sudo_users (user_id, added_at) VALUES (?, ?)", (user_id, now))

    def remove_sudo(self, user_id: int) -> None:
        if user_id in config.OWNER_IDS:
            return
        with _LOCK, self._conn() as conn:
            conn.execute("DELETE FROM sudo_users WHERE user_id = ?", (user_id,))

    def list_sudos(self) -> list[int]:
        with _LOCK, self._conn() as conn:
            return [int(r["user_id"]) for r in conn.execute("SELECT user_id FROM sudo_users ORDER BY user_id").fetchall()]

    # ---------- Users & Long-Term Student Memory ----------
    def _ensure_v5_columns(self) -> None:
        with _LOCK, self._conn() as conn:
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            for col, ddl in (
                ("last_chat_id", "INTEGER DEFAULT 0"),
                ("last_active_at", "TEXT DEFAULT ''"),
                ("last_nudge_at", "TEXT DEFAULT ''"),
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")

    def touch_user_activity(self, user_id: int, chat_id: int = 0) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            if chat_id and chat_id < 0:
                conn.execute(
                    "UPDATE users SET last_active_at = ?, last_chat_id = ? WHERE user_id = ?",
                    (now_iso, int(chat_id), int(user_id)),
                )
            else:
                conn.execute(
                    "UPDATE users SET last_active_at = ? WHERE user_id = ?",
                    (now_iso, int(user_id)),
                )

    def get_inactive_students(
        self, hours: int = 8, cooldown_hours: int = 10, limit: int = 15
    ) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(hours=hours)).isoformat()
        nudge_cutoff = (now - timedelta(hours=cooldown_hours)).isoformat()
        with _LOCK, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT user_id, username, full_name, stream, streak_days,
                       weak_chapters_json, last_chat_id, last_active_at, last_nudge_at
                FROM users
                WHERE is_banned = 0
                  AND last_active_at != ''
                  AND last_active_at <= ?
                  AND (last_nudge_at = '' OR last_nudge_at <= ?)
                ORDER BY streak_days DESC, last_active_at ASC
                LIMIT ?
                """,
                (cutoff, nudge_cutoff, int(limit)),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    wc = json.loads(d.get("weak_chapters_json") or "{}")
                    d["weak_chapters"] = [
                        k for k, v in sorted(wc.items(), key=lambda x: x[1], reverse=True) if v > 0
                    ][:3]
                except Exception:
                    d["weak_chapters"] = []
                out.append(d)
            return out

    def mark_student_nudged(self, user_id: int) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            conn.execute(
                "UPDATE users SET last_nudge_at = ? WHERE user_id = ?",
                (now_iso, int(user_id)),
            )

    def upsert_user(self, user_id: int, username: str = "", full_name: str = "") -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        today = date.today().isoformat()
        with _LOCK, self._conn() as conn:
            existing = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO users (user_id, username, full_name, last_active_date, streak_days, created_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (user_id, username or "", full_name or "Aspirant", today, now),
                )
            else:
                streak = existing["streak_days"]
                last_date = existing["last_active_date"]
                if last_date != today:
                    try:
                        diff = (date.today() - date.fromisoformat(last_date)).days
                        streak = streak + 1 if diff == 1 else 1
                    except Exception:
                        streak = 1
                conn.execute(
                    "UPDATE users SET username = ?, full_name = ?, last_active_date = ?, streak_days = ? WHERE user_id = ?",
                    (username or "", full_name or existing["full_name"], today, streak, user_id),
                )
            row = dict(conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone())

        self.mongo.sync_student(user_id, {
            "user_id": user_id,
            "username": row["username"],
            "full_name": row["full_name"],
            "stream": row["stream"],
            "xp": row["xp"],
            "streak_days": row["streak_days"],
        })
        return row

    def set_user_stream(self, user_id: int, stream: str) -> None:
        with _LOCK, self._conn() as conn:
            conn.execute("UPDATE users SET stream = ? WHERE user_id = ?", (stream, user_id))
        self.mongo.sync_student(user_id, {"stream": stream})

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def append_student_chat(self, user_id: int, role: str, content: str) -> None:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT chat_history_json FROM users WHERE user_id = ?", (user_id,)).fetchone()
            hist = json.loads(row["chat_history_json"] or "[]") if row else []
            hist.append({"role": role, "content": content[:500]})
            hist = hist[-10:]
            conn.execute(
                "UPDATE users SET chat_history_json = ? WHERE user_id = ?",
                (json.dumps(hist, ensure_ascii=False), user_id),
            )
        self.mongo.push_chat_turn(user_id, role, content)

    def get_student_memory_context(self, user_id: int) -> dict[str, Any]:
        """Return structured long-term student profile for KAI persona & doubt solver."""
        u = self.get_user(user_id)
        if not u:
            return {"stream": "NEET", "weak_chapters": [], "streak_days": 1, "accuracy": 0.0, "chat_history": []}
        weak_map = json.loads(u.get("weak_chapters_json") or "{}")
        top_weak = [k for k, _ in sorted(weak_map.items(), key=lambda x: -x[1])[:4]]
        total = int(u["correct_count"]) + int(u["wrong_count"])
        acc = round((int(u["correct_count"]) / total) * 100, 1) if total > 0 else 0.0
        hist = json.loads(u.get("chat_history_json") or "[]")
        mongo_mem = self.mongo.get_student_memory(user_id)
        if mongo_mem and mongo_mem.get("chat_history"):
            hist = mongo_mem["chat_history"][-8:]
        return {
            "user_id": u["user_id"],
            "username": u["username"],
            "full_name": u["full_name"],
            "stream": u["stream"],
            "xp": u["xp"],
            "streak_days": u["streak_days"],
            "accuracy": acc,
            "weak_chapters": top_weak,
            "chat_history": hist,
        }

    def add_user_score(self, user_id: int, is_correct: bool, xp_gain: int | None = None) -> None:
        if xp_gain is None:
            xp_gain = 10 if is_correct else 2
        with _LOCK, self._conn() as conn:
            conn.execute(
                """
                UPDATE users
                SET xp = MAX(0, xp + ?),
                    correct_count = correct_count + ?,
                    wrong_count = wrong_count + ?
                WHERE user_id = ?
                """,
                (xp_gain, 1 if is_correct else 0, 0 if is_correct else 1, user_id),
            )

    def get_all_user_ids(self) -> list[int]:
        with _LOCK, self._conn() as conn:
            return [int(r["user_id"]) for r in conn.execute("SELECT user_id FROM users WHERE is_banned = 0").fetchall()]

    # ---------- Groups & Auto Quiz Settings ----------
    def upsert_chat(self, chat_id: int, title: str, chat_type: str = "group") -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            conn.execute(
                """
                INSERT INTO chats (chat_id, title, chat_type, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title, chat_type = excluded.chat_type
                """,
                (chat_id, title or str(chat_id), chat_type, now),
            )
            return dict(conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone())

    def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
            return dict(row) if row else None

    def configure_auto_quiz(
        self,
        chat_id: int,
        enabled: bool | None = None,
        stream: str | None = None,
        subject: str | None = None,
        interval_minutes: int | None = None,
        poll_timer: int | None = None,
        roast_mode: str | None = None,
        reactions_enabled: bool | None = None,
        media_reactions_enabled: bool | None = None,
        natural_chat_enabled: bool | None = None,
        auto_delete_sec: int | None = None,
        session_target: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO chats (chat_id, title, chat_type, added_at) VALUES (?, ?, 'group', ?)",
                (chat_id, str(chat_id), now),
            )
            conn.execute(
                """
                UPDATE chats
                SET auto_enabled = COALESCE(?, auto_enabled),
                    is_sleeping = CASE WHEN ? = 1 THEN 0 ELSE is_sleeping END,
                    empty_poll_streak = CASE WHEN ? = 1 THEN 0 ELSE empty_poll_streak END,
                    stream = COALESCE(?, stream),
                    subject = COALESCE(?, subject),
                    interval_minutes = COALESCE(?, interval_minutes),
                    poll_timer = COALESCE(?, poll_timer),
                    roast_mode = COALESCE(?, roast_mode),
                    reactions_enabled = COALESCE(?, reactions_enabled),
                    media_reactions_enabled = COALESCE(?, media_reactions_enabled),
                    natural_chat_enabled = COALESCE(?, natural_chat_enabled),
                    auto_delete_sec = COALESCE(?, auto_delete_sec),
                    session_target = COALESCE(?, session_target)
                WHERE chat_id = ?
                """,
                (
                    (1 if enabled else 0) if enabled is not None else None,
                    (1 if enabled else 0) if enabled is not None else None,
                    (1 if enabled else 0) if enabled is not None else None,
                    stream,
                    subject,
                    interval_minutes,
                    poll_timer,
                    roast_mode,
                    (1 if reactions_enabled else 0) if reactions_enabled is not None else None,
                    (1 if media_reactions_enabled else 0) if media_reactions_enabled is not None else None,
                    (1 if natural_chat_enabled else 0) if natural_chat_enabled is not None else None,
                    auto_delete_sec,
                    session_target,
                    chat_id,
                ),
            )
            return dict(conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone())

    def update_chat_roast(self, chat_id: int, roast_mode: str) -> None:
        self.configure_auto_quiz(chat_id, roast_mode=roast_mode, reactions_enabled=(roast_mode != "off"))

    def update_chat_autodelete(self, chat_id: int, seconds: int) -> None:
        self.configure_auto_quiz(chat_id, auto_delete_sec=seconds)

    def get_enabled_auto_chats(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM chats WHERE auto_enabled = 1 AND is_sleeping = 0").fetchall()
            ]

    def get_nightly_lb_chats(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM chats WHERE auto_enabled = 1 AND nightly_lb_enabled = 1").fetchall()
            ]

    def wake_sleeping_chat(self, chat_id: int) -> bool:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT is_sleeping, auto_enabled FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
            if row and row["auto_enabled"] == 1 and row["is_sleeping"] == 1:
                conn.execute("UPDATE chats SET is_sleeping = 0, empty_poll_streak = 0 WHERE chat_id = ?", (chat_id,))
                return True
            return False

    def mark_chat_poll_sent(self, chat_id: int) -> tuple[int, int, bool]:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            prev = conn.execute(
                "SELECT answer_count FROM active_polls WHERE chat_id = ? ORDER BY created_at DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
            empty_inc = 1 if (prev and int(prev["answer_count"]) == 0) else 0

            row = conn.execute(
                "SELECT session_current, session_target, empty_poll_streak FROM chats WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            cur_num = (int(row["session_current"]) + 1) if row else 1
            target = max(5, int(row["session_target"])) if row else 25
            done = cur_num >= target
            next_cur = 0 if done else cur_num
            new_empty = (int(row["empty_poll_streak"]) + empty_inc) if (row and empty_inc) else 0

            conn.execute(
                """
                UPDATE chats
                SET last_sent_at = ?,
                    total_polls_sent = total_polls_sent + 1,
                    session_current = ?,
                    empty_poll_streak = ?
                WHERE chat_id = ?
                """,
                (now, next_cur, new_empty, chat_id),
            )
            return cur_num, target, done

    def set_chat_sleeping(self, chat_id: int, sleeping: bool = True) -> None:
        with _LOCK, self._conn() as conn:
            conn.execute("UPDATE chats SET is_sleeping = ? WHERE chat_id = ?", (1 if sleeping else 0, chat_id))

    def get_all_chat_ids(self) -> list[int]:
        with _LOCK, self._conn() as conn:
            return [int(r["chat_id"]) for r in conn.execute("SELECT chat_id FROM chats").fetchall()]

    # ---------- Polls & Answers ----------
    def save_active_poll(
        self,
        poll_id: str,
        chat_id: int,
        question_id: str,
        subject: str,
        chapter: str,
        correct_option_id: int,
        exam_track: str = "NEET",
        message_id: int = 0,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO active_polls
                (poll_id, chat_id, message_id, question_id, exam_track, subject, chapter, correct_option_id, answer_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (poll_id, chat_id, message_id, question_id, exam_track, subject, chapter, correct_option_id, now),
            )

    def get_poll_by_message(self, chat_id: int, message_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM active_polls WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            return dict(row) if row else None

    def record_poll_answer(
        self, poll_id: str, user_id: int, option_ids: list[int]
    ) -> tuple[bool, bool, dict[str, Any] | None]:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            poll = conn.execute("SELECT * FROM active_polls WHERE poll_id = ?", (poll_id,)).fetchone()
            if not poll or not option_ids:
                return False, False, None
            is_correct = int(option_ids[0]) == int(poll["correct_option_id"])
            exam_track = poll["exam_track"] or ("JEE" if poll["subject"] == "Mathematics" else "NEET")
            try:
                conn.execute(
                    """
                    INSERT INTO poll_answers (poll_id, chat_id, user_id, exam_track, subject, chapter, is_correct, answered_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        poll_id,
                        poll["chat_id"],
                        user_id,
                        exam_track,
                        poll["subject"],
                        poll["chapter"],
                        1 if is_correct else 0,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                return False, is_correct, dict(poll)

            conn.execute("UPDATE active_polls SET answer_count = answer_count + 1 WHERE poll_id = ?", (poll_id,))
            conn.execute("UPDATE chats SET empty_poll_streak = 0, is_sleeping = 0 WHERE chat_id = ?", (poll["chat_id"],))

            xp_gain = 10 if is_correct else 2
            u_row = conn.execute("SELECT weak_chapters_json FROM users WHERE user_id = ?", (user_id,)).fetchone()
            weak_map = json.loads((u_row["weak_chapters_json"] if u_row else "{}") or "{}")
            chap_key = f"{poll['subject']}: {poll['chapter']}"
            if not is_correct:
                weak_map[chap_key] = int(weak_map.get(chap_key, 0)) + 1
            elif chap_key in weak_map and weak_map[chap_key] > 1:
                weak_map[chap_key] -= 1

            conn.execute(
                """
                UPDATE users
                SET xp = MAX(0, xp + ?),
                    correct_count = correct_count + ?,
                    wrong_count = wrong_count + ?,
                    weak_chapters_json = ?
                WHERE user_id = ?
                """,
                (xp_gain, 1 if is_correct else 0, 0 if is_correct else 1, json.dumps(weak_map), user_id),
            )
            return True, is_correct, dict(poll)

    # ---------- Mock Tests ----------
    def save_mock_test(
        self,
        user_id: int,
        stream: str,
        subject: str,
        chapter: str,
        total_questions: int,
        correct: int,
        wrong: int,
        skipped: int,
        time_taken_sec: int,
        details: list[dict[str, Any]],
        ai_diagnosis: str = "",
    ) -> int:
        nta_score = correct * config.MARKS_CORRECT + wrong * config.MARKS_WRONG
        max_score = total_questions * config.MARKS_CORRECT
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO mock_tests (
                    user_id, stream, subject, chapter, total_questions,
                    correct, wrong, skipped, nta_score, max_score,
                    time_taken_sec, details_json, ai_diagnosis, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id, stream, subject, chapter, total_questions,
                    correct, wrong, skipped, nta_score, max_score,
                    time_taken_sec, json.dumps(details, ensure_ascii=False), ai_diagnosis, now,
                ),
            )
            xp_gain = max(5, correct * 10 + wrong * 2)
            conn.execute(
                "UPDATE users SET xp = xp + ?, correct_count = correct_count + ?, wrong_count = wrong_count + ? WHERE user_id = ?",
                (xp_gain, correct, wrong, user_id),
            )
            return int(cur.lastrowid)

    def get_latest_mock_test(self, user_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as conn:
            row = conn.execute("SELECT * FROM mock_tests WHERE user_id = ? ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
            if not row:
                return None
            data = dict(row)
            data["details"] = json.loads(data.get("details_json") or "[]")
            return data

    def get_user_subject_stats(self, user_id: int) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT subject, COUNT(*) as total, SUM(is_correct) as correct FROM poll_answers WHERE user_id = ? GROUP BY subject ORDER BY total DESC",
                    (user_id,),
                ).fetchall()
            ]

    # ---------- Bookmarks ----------
    def toggle_bookmark(self, user_id: int, question_id: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with _LOCK, self._conn() as conn:
            exists = conn.execute("SELECT 1 FROM bookmarks WHERE user_id = ? AND question_id = ?", (user_id, question_id)).fetchone()
            if exists:
                conn.execute("DELETE FROM bookmarks WHERE user_id = ? AND question_id = ?", (user_id, question_id))
                return False
            conn.execute("INSERT INTO bookmarks (user_id, question_id, created_at) VALUES (?, ?, ?)", (user_id, question_id, now))
            return True

    def get_bookmarks(self, user_id: int, limit: int = 20) -> list[str]:
        with _LOCK, self._conn() as conn:
            return [r["question_id"] for r in conn.execute("SELECT question_id FROM bookmarks WHERE user_id = ? ORDER BY created_at DESC LIMIT ?", (user_id, limit)).fetchall()]

    # ---------- Custom Questions ----------
    def add_custom_questions(self, questions: list[dict[str, Any]], added_by: int = 0) -> int:
        now = datetime.now(timezone.utc).isoformat()
        inserted = 0
        with _LOCK, self._conn() as conn:
            for q in questions:
                try:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO custom_questions
                        (id, exam, subject, chapter, question, options_json, correct_index,
                         explanation, year, difficulty, added_by, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            q["id"], q.get("exam", "BOTH"), q["subject"], q.get("chapter", "General"),
                            q["question"], json.dumps(q["options"], ensure_ascii=False),
                            int(q["correct_index"]), q.get("explanation", ""), str(q.get("year", "")),
                            q.get("difficulty", "Medium"), added_by, now,
                        ),
                    )
                    inserted += 1
                except Exception:
                    continue
        return inserted

    def get_custom_questions(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as conn:
            return [
                {
                    "id": r["id"], "exam": r["exam"], "subject": r["subject"], "chapter": r["chapter"],
                    "question": r["question"], "options": json.loads(r["options_json"]),
                    "correct_index": int(r["correct_index"]), "explanation": r["explanation"],
                    "year": r["year"], "difficulty": r["difficulty"],
                }
                for r in conn.execute("SELECT * FROM custom_questions").fetchall()
            ]

    # ---------- Separate NEET & JEE Leaderboards + Daily Universal Top 50 ----------
    def get_global_leaderboard(self, limit: int = 10, track: str = "ALL") -> list[dict[str, Any]]:
        with _LOCK, self._conn() as conn:
            if track in ("NEET", "JEE"):
                rows = conn.execute(
                    """
                    SELECT u.user_id, u.username, u.full_name, u.stream, u.xp, u.streak_days,
                           COUNT(pa.id) AS total_ans,
                           SUM(pa.is_correct) AS correct_ans,
                           (COUNT(pa.id) - SUM(pa.is_correct)) AS wrong_ans,
                           (SUM(pa.is_correct) * 4 - (COUNT(pa.id) - SUM(pa.is_correct))) AS nta_score
                    FROM poll_answers pa
                    JOIN users u ON u.user_id = pa.user_id
                    WHERE u.is_banned = 0 AND pa.exam_track = ?
                    GROUP BY pa.user_id
                    ORDER BY nta_score DESC, correct_ans DESC
                    LIMIT ?
                    """,
                    (track, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT user_id, username, full_name, stream, xp, correct_count AS correct_ans,
                           wrong_count AS wrong_ans, streak_days,
                           (correct_count * 4 - wrong_count) AS nta_score
                    FROM users
                    WHERE is_banned = 0 AND xp > 0
                    ORDER BY xp DESC, correct_count DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_daily_universal_leaderboard(self, limit: int = 50, track: str = "ALL") -> list[dict[str, Any]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with _LOCK, self._conn() as conn:
            if track in ("NEET", "JEE"):
                rows = conn.execute(
                    """
                    SELECT u.user_id, u.username, u.full_name, u.stream,
                           COUNT(pa.id) AS total_ans,
                           SUM(pa.is_correct) AS correct_ans,
                           (COUNT(pa.id) - SUM(pa.is_correct)) AS wrong_ans,
                           (SUM(pa.is_correct) * 4 - (COUNT(pa.id) - SUM(pa.is_correct))) AS nta_score
                    FROM poll_answers pa
                    JOIN users u ON u.user_id = pa.user_id
                    WHERE pa.answered_at >= ? AND pa.exam_track = ?
                    GROUP BY pa.user_id
                    ORDER BY nta_score DESC, correct_ans DESC
                    LIMIT ?
                    """,
                    (cutoff, track, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT u.user_id, u.username, u.full_name, u.stream,
                           COUNT(pa.id) AS total_ans,
                           SUM(pa.is_correct) AS correct_ans,
                           (COUNT(pa.id) - SUM(pa.is_correct)) AS wrong_ans,
                           (SUM(pa.is_correct) * 4 - (COUNT(pa.id) - SUM(pa.is_correct))) AS nta_score
                    FROM poll_answers pa
                    JOIN users u ON u.user_id = pa.user_id
                    WHERE pa.answered_at >= ?
                    GROUP BY pa.user_id
                    ORDER BY nta_score DESC, correct_ans DESC
                    LIMIT ?
                    """,
                    (cutoff, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_chat_leaderboard(
        self, chat_id: int, limit: int = 10, last_24h: bool = False, track: str = "ALL"
    ) -> list[dict[str, Any]]:
        clauses = ["pa.chat_id = ?"]
        params: list[Any] = [chat_id]
        if last_24h:
            clauses.append("pa.answered_at >= ?")
            params.append((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat())
        if track in ("NEET", "JEE"):
            clauses.append("pa.exam_track = ?")
            params.append(track)
        params.append(limit)
        where_sql = " AND ".join(clauses)
        with _LOCK, self._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT u.user_id, u.username, u.full_name,
                       COUNT(pa.id) AS total_ans,
                       SUM(pa.is_correct) AS correct_ans,
                       (COUNT(pa.id) - SUM(pa.is_correct)) AS wrong_ans,
                       (SUM(pa.is_correct) * 4 - (COUNT(pa.id) - SUM(pa.is_correct))) AS nta_score
                FROM poll_answers pa
                JOIN users u ON u.user_id = pa.user_id
                WHERE {where_sql}
                GROUP BY pa.user_id
                ORDER BY nta_score DESC, correct_ans DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_user_ranks(self, user_id: int) -> tuple[int, int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with _LOCK, self._conn() as conn:
            g_rows = conn.execute("SELECT user_id FROM users WHERE xp > 0 ORDER BY xp DESC, correct_count DESC").fetchall()
            global_rank = next((i for i, r in enumerate(g_rows, 1) if int(r["user_id"]) == user_id), 0)
            d_rows = conn.execute(
                """
                SELECT user_id, (SUM(is_correct) * 4 - (COUNT(id) - SUM(is_correct))) AS pts
                FROM poll_answers WHERE answered_at >= ?
                GROUP BY user_id ORDER BY pts DESC
                """,
                (cutoff,),
            ).fetchall()
            daily_rank = next((i for i, r in enumerate(d_rows, 1) if int(r["user_id"]) == user_id), 0)
            return global_rank, daily_rank

    def get_bot_stats(self) -> dict[str, int]:
        with _LOCK, self._conn() as conn:
            return {
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "chats": conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0],
                "auto_chats": conn.execute("SELECT COUNT(*) FROM chats WHERE auto_enabled = 1").fetchone()[0],
                "polls": conn.execute("SELECT COUNT(*) FROM active_polls").fetchone()[0],
                "answers": conn.execute("SELECT COUNT(*) FROM poll_answers").fetchone()[0],
                "mocks": conn.execute("SELECT COUNT(*) FROM mock_tests").fetchone()[0],
                "custom_questions": conn.execute("SELECT COUNT(*) FROM custom_questions").fetchone()[0],
                "mongo_active": 1 if self.mongo.enabled else 0,
            }


    # ---------- Study Knowledge Vault (Owner PDF / YouTube / Web Auto-Save & Recall) ----------
    def add_vault_entry(
        self,
        title: str,
        source_type: str,
        source_ref: str,
        summary: str,
        added_by: int = 0,
    ) -> int:
        now = datetime.utcnow().isoformat()
        clean_title = (title or "Study Note").strip()[:160]
        clean_sum = (summary or "").strip()[:4000]
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_vault (title, source_type, source_ref, summary, added_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_title, source_type[:32], (source_ref or "")[:300], clean_sum, int(added_by or 0), now),
            )
            row_id = int(cur.lastrowid or 0)
        self._mark_dirty(immediate=True)
        if self.mongo.enabled:
            try:
                self.mongo.db["study_vault"].insert_one(
                    {
                        "id": row_id,
                        "title": clean_title,
                        "source_type": source_type[:32],
                        "source_ref": (source_ref or "")[:300],
                        "summary": clean_sum,
                        "added_by": int(added_by or 0),
                        "created_at": now,
                    }
                )
            except Exception:
                pass
        return row_id

    def get_vault_count(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM study_vault").fetchone()
            return int(row["c"]) if row else 0

    def list_vault_entries(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, title, source_type, source_ref, summary, created_at FROM study_vault ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_vault(self, query: str, limit: int = 2) -> list[dict[str, Any]]:
        tokens = [t.lower() for t in re.findall(r"[a-zA-Z0-9]{3,}", query or "") if t.lower() not in (
            "the", "and", "for", "with", "what", "how", "why", "kya", "hai", "kaise", "bata", "explain", "solve", "kai"
        )]
        if not tokens:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, title, source_type, source_ref, summary FROM study_vault ORDER BY id DESC LIMIT 120"
            ).fetchall()
        scored: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            hay = f"{r['title']} {r['summary']}".lower()
            score = sum(3 if t in r["title"].lower() else 1 for t in tokens if t in hay)
            if score >= 2:
                scored.append((score, dict(r)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:limit]]

    # ---------- Viral Egoist Referral System (/refer + /start ref_<id>) ----------
    @staticmethod
    def get_referral_badge(count: int) -> tuple[str, int, str]:
        """Return (current_badge, next_milestone_target, next_reward_desc) — zero XP inflation."""
        if count >= 10:
            return ("TOP 1% ELITE COMMANDER", 10, "Max Squad Tier Unlocked")
        if count >= 5:
            return ("Egoist Recruiter", 10, "TOP 1% Elite Commander Crown")
        if count >= 3:
            return ("Squad Leader", 5, "Egoist Recruiter Badge + Top Board")
        if count >= 1:
            return ("Arena Scout", 3, "Squad Leader Badge + Priority Perks")
        return ("Solo Aspirant", 1, "Arena Scout Badge")

    def record_referral(self, new_user_id: int, referrer_id: int) -> dict[str, Any] | None:
        """Credit a unique referral safely (no self-refer, no double-credit). Returns reward dict or None."""
        if not new_user_id or not referrer_id or int(new_user_id) == int(referrer_id):
            return None
        with self._conn() as conn:
            u_new = conn.execute("SELECT referred_by FROM users WHERE user_id = ?", (new_user_id,)).fetchone()
            u_ref = conn.execute(
                "SELECT user_id, full_name, referrals_count, xp FROM users WHERE user_id = ?",
                (referrer_id,),
            ).fetchone()
            if not u_new or not u_ref:
                return None
            if int(u_new["referred_by"] or 0) != 0:
                return None  # Already referred once

            new_cnt = int(u_ref["referrals_count"] or 0) + 1
            milestone_title = ""
            if new_cnt == 1:
                milestone_title = "Arena Scout"
            elif new_cnt == 3:
                milestone_title = "Squad Leader"
            elif new_cnt == 5:
                milestone_title = "Egoist Recruiter"
            elif new_cnt == 10:
                milestone_title = "TOP 1% ELITE COMMANDER"

            # Zero XP touched — Study Rank & XP remain 100% pure padhai-only!
            conn.execute(
                "UPDATE users SET referred_by = ? WHERE user_id = ?",
                (referrer_id, new_user_id),
            )
            conn.execute(
                "UPDATE users SET referrals_count = ? WHERE user_id = ?",
                (new_cnt, referrer_id),
            )
        self._mark_dirty(immediate=False)
        if self.mongo.enabled:
            try:
                self.mongo.db["users"].update_one(
                    {"user_id": new_user_id},
                    {"$set": {"referred_by": referrer_id}},
                )
                self.mongo.db["users"].update_one(
                    {"user_id": referrer_id},
                    {"$set": {"referrals_count": new_cnt}},
                )
            except Exception:
                pass
        return {
            "referrer_id": referrer_id,
            "new_count": new_cnt,
            "milestone_title": milestone_title,
        }

    def get_referral_stats(self, user_id: int) -> dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT referrals_count, referred_by FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        cnt = int(row["referrals_count"] or 0) if row else 0
        badge, nxt_target, nxt_desc = self.get_referral_badge(cnt)
        return {
            "count": cnt,
            "badge": badge,
            "next_target": nxt_target,
            "next_desc": nxt_desc,
        }

    def get_top_referrers(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT user_id, full_name, referrals_count, xp FROM users WHERE referrals_count > 0 ORDER BY referrals_count DESC, xp DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- Live News Radar Dedup & Broadcast Targets ----------
    def is_news_seen(self, news_id: str) -> bool:
        raw = self.get_setting("seen_news_ids", "[]")
        try:
            arr = json.loads(raw) if raw else []
        except Exception:
            arr = []
        return news_id in arr

    def mark_news_seen(self, news_id: str) -> None:
        raw = self.get_setting("seen_news_ids", "[]")
        try:
            arr = json.loads(raw) if raw else []
        except Exception:
            arr = []
        if news_id not in arr:
            arr.append(news_id)
            arr = arr[-100:]
            self.set_setting("seen_news_ids", json.dumps(arr))

    def get_all_chat_ids(self) -> list[int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT chat_id FROM chats WHERE chat_type IN ('group', 'supergroup')").fetchall()
        return [int(r["chat_id"]) for r in rows]

    def get_all_user_ids(self) -> list[int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [int(r["user_id"]) for r in rows]

db = Database()
