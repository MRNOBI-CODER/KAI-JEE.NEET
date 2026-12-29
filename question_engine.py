"""Unified NEET & JEE Question Engine compatible with built-in bank + neural-arun 20,195 dataset."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

import config
from database import db

SUBJECT_ALIASES = {
    "bio": "Biology",
    "biology": "Biology",
    "botany": "Biology",
    "zoology": "Biology",
    "chem": "Chemistry",
    "chemistry": "Chemistry",
    "phy": "Physics",
    "physics": "Physics",
    "math": "Mathematics",
    "maths": "Mathematics",
    "mathematics": "Mathematics",
}

OPTION_LETTERS = {"a": 0, "b": 1, "c": 2, "d": 3, "0": 0, "1": 1, "2": 2, "3": 3}


def normalize_subject(raw: str, fallback: str = "Biology") -> str:
    key = (raw or "").strip().lower()
    for alias, canonical in SUBJECT_ALIASES.items():
        if alias in key:
            return canonical
    return fallback


def normalize_question(raw: dict[str, Any], default_subject: str = "Biology") -> dict[str, Any] | None:
    """
    Normalize both native EGO format and neural-arun/neet-bot JSON/JSONL records into a unified schema.
    """
    q_text = (
        raw.get("question")
        or raw.get("q")
        or raw.get("question_text")
        or raw.get("prompt")
        or ""
    ).strip()
    if not q_text:
        return None

    options = raw.get("options")
    if isinstance(options, dict):
        options = [options.get(k, "") for k in ("A", "B", "C", "D", "a", "b", "c", "d") if k in options][:4]
    elif not isinstance(options, list):
        options = [
            raw.get("option_a") or raw.get("a") or raw.get("A") or "",
            raw.get("option_b") or raw.get("b") or raw.get("B") or "",
            raw.get("option_c") or raw.get("c") or raw.get("C") or "",
            raw.get("option_d") or raw.get("d") or raw.get("D") or "",
        ]
    options = [str(o).strip() for o in options if str(o).strip()][:4]
    if len(options) < 2:
        return None

    # Resolve correct_index
    correct_idx = raw.get("correct_index")
    if correct_idx is None:
        ans = raw.get("answer") or raw.get("correct_answer") or raw.get("correct") or raw.get("correct_option")
        if isinstance(ans, int):
            correct_idx = ans if 0 <= ans < len(options) else (ans - 1 if 1 <= ans <= len(options) else 0)
        elif isinstance(ans, str):
            ans_clean = ans.strip().lower().rstrip(".)")
            if ans_clean in OPTION_LETTERS:
                correct_idx = OPTION_LETTERS[ans_clean]
            else:
                # Match by option text
                correct_idx = 0
                for idx, opt in enumerate(options):
                    if opt.lower() == ans.strip().lower():
                        correct_idx = idx
                        break
        else:
            correct_idx = 0
    correct_idx = max(0, min(len(options) - 1, int(correct_idx)))

    subject = normalize_subject(raw.get("subject", ""), fallback=default_subject)
    chapter = (raw.get("chapter") or raw.get("topic") or "General NCERT").strip()
    explanation = (raw.get("explanation") or raw.get("solution") or raw.get("hint") or "").strip()
    year = str(raw.get("year") or raw.get("pyq_year") or "").strip()
    difficulty = (raw.get("difficulty") or "Medium").strip()

    exam = (raw.get("exam") or "").upper().strip()
    if exam not in ("NEET", "JEE", "BOTH"):
        if subject == "Biology":
            exam = "NEET"
        elif subject == "Mathematics":
            exam = "JEE"
        else:
            exam = "BOTH"

    qid = raw.get("id") or hashlib.md5(f"{subject}:{q_text}".encode("utf-8")).hexdigest()[:12]
    return {
        "id": str(qid),
        "exam": exam,
        "subject": subject,
        "chapter": chapter,
        "question": q_text,
        "options": options,
        "correct_index": correct_idx,
        "explanation": explanation,
        "year": year,
        "difficulty": difficulty,
    }


class QuestionEngine:
    def __init__(self, dataset_dir: Path | str = config.DATASET_DIR) -> None:
        self.dataset_dir = Path(dataset_dir)
        self.questions: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> int:
        seen: dict[str, dict[str, Any]] = {}
        if self.dataset_dir.exists():
            for path in sorted(self.dataset_dir.rglob("*")):
                if path.suffix.lower() not in (".json", ".jsonl"):
                    continue
                default_subj = normalize_subject(path.stem + " " + path.parent.name, fallback="Biology")
                for raw in self._read_file(path):
                    q = normalize_question(raw, default_subject=default_subj)
                    if q:
                        seen[q["id"]] = q

        # Merge custom questions stored in SQLite
        for q in db.get_custom_questions():
            seen[q["id"]] = q

        self.by_id = seen
        self.questions = list(seen.values())
        return len(self.questions)

    @staticmethod
    def _read_file(path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        try:
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                return []
            if path.suffix.lower() == ".jsonl":
                for line in text.splitlines():
                    line = line.strip()
                    if line:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            records.append(obj)
            else:
                data = json.loads(text)
                if isinstance(data, list):
                    records.extend(x for x in data if isinstance(x, dict))
                elif isinstance(data, dict):
                    for key in ("questions", "data", "items"):
                        if isinstance(data.get(key), list):
                            records.extend(x for x in data[key] if isinstance(x, dict))
                            break
        except Exception:
            pass
        return records

    def import_payload(self, content: str, filename: str = "upload.json", added_by: int = 0) -> int:
        default_subj = normalize_subject(filename, fallback="Physics")
        raw_list: list[dict[str, Any]] = []
        if filename.lower().endswith(".jsonl"):
            for line in content.splitlines():
                line = line.strip()
                if line:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        raw_list.append(obj)
        else:
            parsed = json.loads(content)
            if isinstance(parsed, list):
                raw_list = [x for x in parsed if isinstance(x, dict)]
            elif isinstance(parsed, dict):
                raw_list = parsed.get("questions") or parsed.get("data") or []

        normalized = []
        for raw in raw_list:
            q = normalize_question(raw, default_subject=default_subj)
            if q:
                normalized.append(q)
        count = db.add_custom_questions(normalized, added_by=added_by)
        self.reload()
        return count

    def get_by_id(self, qid: str) -> dict[str, Any] | None:
        return self.by_id.get(qid)

    def get_counts(self) -> dict[str, int]:
        counts = {"Total": len(self.questions), "Biology": 0, "Chemistry": 0, "Physics": 0, "Mathematics": 0}
        for q in self.questions:
            subj = q["subject"]
            counts[subj] = counts.get(subj, 0) + 1
        return counts

    def get_chapters(self, subject: str) -> list[tuple[str, int]]:
        chap_counts: dict[str, int] = {}
        for q in self.questions:
            if q["subject"].lower() == subject.lower():
                chap_counts[q["chapter"]] = chap_counts.get(q["chapter"], 0) + 1
        return sorted(chap_counts.items(), key=lambda x: (-x[1], x[0]))

    def sample(
        self,
        count: int = 10,
        stream: str = "BOTH",
        subject: str = "ALL",
        chapter: str | None = None,
        pyq_only: bool = False,
        exclude_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        allowed_subjects = set(config.EXAM_STREAMS.get(stream.upper(), config.EXAM_STREAMS["BOTH"]))
        pool = []
        for q in self.questions:
            if exclude_ids and q["id"] in exclude_ids:
                continue
            if subject and subject.upper() != "ALL":
                if q["subject"].lower() != subject.lower():
                    continue
            elif q["subject"] not in allowed_subjects:
                continue
            if chapter and chapter.lower() != "all":
                if q["chapter"].lower() != chapter.lower():
                    continue
            if pyq_only and not q.get("year"):
                continue
            pool.append(q)

        if not pool:
            return []
        random.shuffle(pool)
        return pool[: min(count, len(pool))]


engine = QuestionEngine()
