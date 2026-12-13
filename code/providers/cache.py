"""Durable SHA-256 keyed validated observation cache with cross-case citation rebinding.

Purpose:
    Persist ONLY validated, schema-checked creative observations keyed by every
    operative input that affects the factual output:
      - Ordered content SHA-256 digests (`source_hashes`)
      - Provider, requested model, thinking level
      - Prompt version & SHA-256, schema version
      - Actual transmitted modalities, preprocessing settings, source order,
        frame timestamps, audio settings, extraction version
      - Focused question, card index, normalized crop, original interval

Important invariants:
    - NEVER caches suitability verdicts, spend recommendations, or case-specific
      citations.
    - Every cache hit MUST be rebound to the current case's authorized handles
      and provenance (a shared asset can NEVER carry a foreign case_id or
      foreign ad_id!).
    - Corrupt, truncated, or malformed cache files raise/invalidate safely
      (blocked and never trusted).
    - Atomic write via temporary file + `os.replace` prevents partial writes.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

CACHE_EXTRACTION_VERSION = "phase5.extract.v2.fullspan8"


def build_observation_cache_key(
    *,
    provider: str,
    model: str,
    thinking_level: str,
    prompt_version: str,
    prompt_sha256: str,
    schema_version: str,
    route: str,
    modalities: Sequence[str],
    source_order_hashes: Sequence[tuple[str, str]],
    question: str,
    card_index: int | None = None,
    crop_key: tuple[float, float, float, float] | None = None,
    interval_ms: tuple[int, int] | None = None,
    frame_timestamps_ms: Sequence[int] = (),
    audio_settings: Mapping[str, Any] | None = None,
    preprocessing_settings: Mapping[str, Any] | None = None,
) -> str:
    """Compute a deterministic SHA-256 cache key independent of case ID or external handle names."""
    payload = {
        "extraction_version": CACHE_EXTRACTION_VERSION,
        "provider": provider,
        "model": model,
        "thinking_level": thinking_level,
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256,
        "schema_version": schema_version,
        "route": route,
        "modalities": sorted(set(modalities)),
        # Content hashes + modality role in exact source order (invariant to renamed external handles!)
        "source_order_hashes": [[role, digest] for role, digest in source_order_hashes],
        "question": question.strip(),
        "card_index": card_index,
        "crop": list(crop_key) if crop_key is not None else None,
        "interval_ms": list(interval_ms) if interval_ms is not None else None,
        "frame_timestamps_ms": list(frame_timestamps_ms),
        "audio_settings": dict(audio_settings) if audio_settings else None,
        "preprocessing_settings": dict(preprocessing_settings) if preprocessing_settings else None,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ObservationCache:
    """Durable directory-backed JSON observation cache with atomic writes and corruption defense."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir

    def _entry_path(self, cache_key: str) -> Path:
        if not cache_key or not all(c in "0123456789abcdef" for c in cache_key):
            raise ValueError(f"Invalid hex cache_key: {cache_key!r}.")
        return self.cache_dir / f"{cache_key}.json"

    def get(self, cache_key: str) -> dict[str, Any] | None:
        """Read and verify a cached entry; return `None` on miss or corrupt/partial JSON."""
        path = self._entry_path(cache_key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            # Corrupt or truncated cache file -> block and treat as cache miss!
            return None
        if not isinstance(data, dict):
            return None
        if data.get("cache_key") != cache_key or "raw_payload" not in data or "handle_slot_map" not in data:
            return None
        if not isinstance(data["raw_payload"], dict) or "observations" not in data["raw_payload"]:
            return None
        return data

    def put(
        self,
        *,
        cache_key: str,
        raw_payload: dict[str, Any],
        handle_slot_map: Mapping[str, str],
        model_returned: str | None,
        provider: str,
        prompt_sha256: str,
    ) -> Path:
        """Atomically persist a validated observation payload keyed by `cache_key`.

        `handle_slot_map` maps each original call handle (e.g. `ad_12_img_1`)
        to a handle-independent positional slot (e.g. `slot_0`), enabling safe
        cross-case/renamed-handle cache hits that ALWAYS rebind to the caller's
        current authorized handles!
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # Store payload with positional slot IDs so no foreign ad_id is ever persisted in cache!
        slot_payload = _rewrite_payload_handles(raw_payload, handle_slot_map)
        entry = {
            "extraction_version": CACHE_EXTRACTION_VERSION,
            "cache_key": cache_key,
            "provider": provider,
            "model_returned": model_returned,
            "prompt_sha256": prompt_sha256,
            "handle_slot_map": {v: v for v in handle_slot_map.values()},
            "raw_payload": slot_payload,
        }
        target = self._entry_path(cache_key)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_cache_", suffix=".json", dir=str(self.cache_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(entry, fh, sort_keys=True, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target


def _rewrite_payload_handles(
    payload: dict[str, Any],
    handle_map: Mapping[str, str],
) -> dict[str, Any]:
    """Deterministically map `source_handle` values through `handle_map`."""
    obs_out = []
    for item in payload.get("observations", []):
        copy_item = dict(item)
        sh = copy_item.get("source_handle")
        if sh in handle_map:
            copy_item["source_handle"] = handle_map[sh]
        obs_out.append(copy_item)
    unres_out = []
    for item in payload.get("unresolved", []):
        copy_item = dict(item)
        sh = copy_item.get("source_handle")
        if sh in handle_map:
            copy_item["source_handle"] = handle_map[sh]
        unres_out.append(copy_item)
    return {"observations": obs_out, "unresolved": unres_out}


def rebind_cached_payload_to_handles(
    cached_entry: dict[str, Any],
    *,
    slot_to_current_handle: Mapping[str, str],
) -> dict[str, Any]:
    """Rebind positional slot handles in a cached payload to the current case's authorized handles."""
    return _rewrite_payload_handles(cached_entry["raw_payload"], slot_to_current_handle)
