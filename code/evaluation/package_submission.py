"""Package HackerRank Orchestrate December 2026 submission archives (`code.zip`, `chat_transcript.zip`).

Usage:
    python code/evaluation/package_submission.py
"""

from __future__ import annotations

import csv
import json
import shutil
import zipfile
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CODE_DIR = REPO_ROOT / "code"
STAGE_DIR = REPO_ROOT / "submission-stage"

EXCLUDE_DIRS = frozenset({
    "__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".pilot_cache",
    ".local_pilot_cache", "models", "submission-stage",
})
EXCLUDE_FILES = frozenset({".env", "code.zip", "chat_transcript.zip"})


def build_code_zip() -> Path:
    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)

    for src in CODE_DIR.rglob("*"):
        rel = src.relative_to(CODE_DIR)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if src.name in EXCLUDE_FILES or src.suffix in (".pyc", ".pyo", ".zip"):
            continue
        dst = STAGE_DIR / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    out_zip = REPO_ROOT / "code.zip"
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(STAGE_DIR.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(STAGE_DIR).as_posix())

    shutil.rmtree(STAGE_DIR)
    return out_zip


def build_chat_transcript_zip() -> Path | None:
    log_p = REPO_ROOT / "log.txt"
    trace_zip = REPO_ROOT / "agent-trace.zip"
    if not log_p.is_file() or not trace_zip.is_file():
        return None
    out_zip = REPO_ROOT / "chat_transcript.zip"
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(log_p, "log.txt")
        zf.write(trace_zip, "agent-trace.zip")
    return out_zip


def main() -> int:
    code_zip = build_code_zip()
    print(f"Built {code_zip} ({code_zip.stat().st_size} bytes)")
    chat_zip = build_chat_transcript_zip()
    if chat_zip is not None:
        print(f"Built {chat_zip} ({chat_zip.stat().st_size} bytes)")
    else:
        print("Skipped chat_transcript.zip: export agent-trace.zip to repo root first (see agent_trace_instructions.md).")
    out_csv = REPO_ROOT / "output.csv"
    if out_csv.is_file():
        with out_csv.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        print(f"Found output.csv: {len(rows)} data rows")
    else:
        print("Pending: output.csv at repo root (waiting for scored run output).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
