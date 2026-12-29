#!/usr/bin/env python3
"""
1-Command Importer for neural-arun/neet-bot (20,195 NEET & JEE PYQs).
Run: python3 scripts/import_neural_arun.py
Clones https://github.com/neural-arun/neet-bot into a temp folder and copies all
JSON/JSONL datasets into ./dataset/neural_arun/ so QuestionEngine loads them automatically!
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_URL = "https://github.com/neural-arun/neet-bot.git"
ROOT_DIR = Path(__file__).resolve().parent.parent
TARGET_DIR = ROOT_DIR / "dataset" / "neural_arun"


def main() -> None:
    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="neural_arun_") as tmp:
        print(f"Cloning {REPO_URL} (shallow)...")
        subprocess.run(
            ["git", "clone", "--depth", "1", REPO_URL, tmp],
            check=True,
        )
        tmp_path = Path(tmp)
        copied = 0
        for ext in ("*.json", "*.jsonl"):
            for src in tmp_path.rglob(ext):
                if any(part.startswith(".") for part in src.parts):
                    continue
                rel_name = "_".join(src.relative_to(tmp_path).parts)
                dst = TARGET_DIR / rel_name
                shutil.copy2(src, dst)
                copied += 1

    print(f"Copied {copied} dataset files into {TARGET_DIR}")
    sys.path.insert(0, str(ROOT_DIR))
    from question_engine import engine

    total = engine.reload()
    print(f"Verified! Total questions now loaded in bot: {total}")
    print("Subject breakdown:", engine.get_counts())


if __name__ == "__main__":
    main()
