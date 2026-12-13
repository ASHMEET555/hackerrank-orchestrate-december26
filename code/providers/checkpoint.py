"""Atomic resumable checkpoint store for Phase 5 pilot runs.

Purpose:
    Track pilot progress durably by `(run_id, split, probe_id, route,
    manifest_sha256, prompt_sha256)` so crashed or budget-paused runs resume
    cleanly without re-running completed probes or hiding interrupted calls.

Important invariants:
    - Before issuing a live attempt, `mark_in_flight(...)` durably records the
      `attempt_id`.
    - On crash/restart, any `in_flight` record is surfaced as `uncertain_charge`
      rather than silently recharged or treated as free!
    - Atomic JSON writes (`tempfile` + `os.replace`) prevent truncated state.
    - Resume only matches when `manifest_sha256`, `prompt_sha256`, `split`, and
      `route` match the stored checkpoint header.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class PilotCheckpointStore:
    """Durable atomic checkpoint manager for resumable media pilot runs."""

    def __init__(
        self,
        checkpoint_path: Path,
        *,
        run_id: str,
        split: str,
        manifest_sha256: str,
        prompt_sha256: str,
    ) -> None:
        self.checkpoint_path = checkpoint_path
        self.run_id = run_id
        self.split = split
        self.manifest_sha256 = manifest_sha256
        self.prompt_sha256 = prompt_sha256
        self._state: dict[str, Any] = {
            "run_id": run_id,
            "split": split,
            "manifest_sha256": manifest_sha256,
            "prompt_sha256": prompt_sha256,
            "entries": {},
        }
        if checkpoint_path.is_file():
            self._load_and_validate()

    def _load_and_validate(self) -> None:
        raw = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        if (
            raw.get("split") != self.split
            or raw.get("manifest_sha256") != self.manifest_sha256
            or raw.get("prompt_sha256") != self.prompt_sha256
        ):
            raise ValueError(
                "Checkpoint mismatch: existing checkpoint does not match current "
                "(split, manifest_sha256, prompt_sha256). Start a new run_id or clear stale state."
            )
        # Any entry left `in_flight` across a crash/restart becomes `uncertain_charge`!
        entries = raw.get("entries", {})
        for key, rec in entries.items():
            if rec.get("status") == "in_flight":
                rec["status"] = "uncertain_charge"
        self._state = raw
        self._persist()

    def _key(self, probe_id: str, route: str) -> str:
        return f"{probe_id}::{route}"

    def _persist(self) -> None:
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp_ckpt_", suffix=".json", dir=str(self.checkpoint_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(self._state, fh, sort_keys=True, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.checkpoint_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def get_entry(self, probe_id: str, route: str) -> dict[str, Any] | None:
        return self._state["entries"].get(self._key(probe_id, route))

    def mark_in_flight(self, *, probe_id: str, route: str, attempt_id: str) -> None:
        self._state["entries"][self._key(probe_id, route)] = {
            "probe_id": probe_id,
            "route": route,
            "attempt_id": attempt_id,
            "status": "in_flight",
            "result": None,
        }
        self._persist()

    def mark_completed(self, *, probe_id: str, route: str, attempt_id: str, result_dict: dict[str, Any]) -> None:
        self._state["entries"][self._key(probe_id, route)] = {
            "probe_id": probe_id,
            "route": route,
            "attempt_id": attempt_id,
            "status": "completed",
            "result": result_dict,
        }
        self._persist()

    def uncertain_entries(self) -> list[dict[str, Any]]:
        return [rec for rec in self._state["entries"].values() if rec.get("status") == "uncertain_charge"]
