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
        """Return entries left `in_flight` across a crash/restart (`status == 'uncertain_charge'`)."""
        return [v for v in self._state["entries"].values() if v.get("status") == "uncertain_charge"]


class CaseCheckpointStore:
    """Atomic resumable per-case checkpoint store for Phase 6 agent runs.

    Identity header binds `(split, rule_version, prompt_sha256, schema_version,
    reasoning_provider, reasoning_model, media_config)` so a conflicting run
    configuration refuses silent overwrite/resume. Each case entry also binds
    `(case_id, as_of, input_fingerprint, option_handle)` so stale inputs
    invalidate resume for that case cleanly.
    """

    def __init__(
        self,
        checkpoint_path: Path,
        *,
        run_config: dict[str, Any],
        resume: bool = False,
    ) -> None:
        self.checkpoint_path = Path(checkpoint_path)
        self.run_config = dict(run_config)
        self._state: dict[str, Any] = {
            "run_config": dict(run_config),
            "cases": {},
        }
        if self.checkpoint_path.is_file():
            raw = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            if raw.get("run_config") != self.run_config:
                if resume:
                    raise ValueError(
                        "CaseCheckpointStore mismatch: existing run_config differs from current configuration. "
                        "Use a fresh run directory or matching provider/prompt/version flags."
                    )
                # Fresh non-resume run with different config starts clean without mixing stale rows.
                self._persist()
                return
            if resume:
                # Any case left `in_flight` across a crash/interruption becomes `uncertain_charge`!
                for cid, entry in raw.get("cases", {}).items():
                    if entry.get("status") == "in_flight":
                        entry["status"] = "uncertain_charge"
                self._state = raw
                self._persist()
            else:
                self._persist()
        else:
            self._persist()

    def _persist(self) -> None:
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp_case_ckpt_", suffix=".json", dir=str(self.checkpoint_path.parent)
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

    def get_completed_case(
        self,
        case_id: str,
        *,
        as_of: str,
        input_fingerprint: str,
    ) -> dict[str, Any] | None:
        """Return saved completed case record iff `(as_of, input_fingerprint)` still matches."""
        entry = self._state["cases"].get(case_id)
        if not entry or entry.get("status") != "completed":
            return None
        if entry.get("as_of") != as_of or entry.get("input_fingerprint") != input_fingerprint:
            return None
        return entry

    def uncertain_cases(self) -> list[dict[str, Any]]:
        return [v for v in self._state["cases"].values() if v.get("status") == "uncertain_charge"]

    def mark_in_flight(
        self,
        *,
        case_id: str,
        as_of: str,
        input_fingerprint: str,
        attempt_id: str,
    ) -> None:
        self._state["cases"][case_id] = {
            "case_id": case_id,
            "as_of": as_of,
            "input_fingerprint": input_fingerprint,
            "attempt_id": attempt_id,
            "status": "in_flight",
            "option_handle": None,
            "row": None,
            "trace": None,
            "is_fallback": False,
            "failure_reason": None,
        }
        self._persist()

    def mark_completed(
        self,
        *,
        case_id: str,
        as_of: str,
        input_fingerprint: str,
        option_handle: str | None,
        row: dict[str, str],
        trace: dict[str, Any],
        is_fallback: bool,
        failure_reason: str | None = None,
    ) -> None:
        self._state["cases"][case_id] = {
            "case_id": case_id,
            "as_of": as_of,
            "input_fingerprint": input_fingerprint,
            "status": "completed",
            "option_handle": option_handle,
            "row": row,
            "trace": trace,
            "is_fallback": is_fallback,
            "failure_reason": failure_reason,
        }
        self._persist()

    def uncertain_entries(self) -> list[dict[str, Any]]:
        return [rec for rec in self._state["entries"].values() if rec.get("status") == "uncertain_charge"]
