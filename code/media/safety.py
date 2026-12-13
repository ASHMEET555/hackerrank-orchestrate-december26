"""Prompt-injection prescanning, boundary escaping, and strict post-parse observation validation.

Purpose:
    Enforce Phase 5 security and grounding invariants before and after model calls:
      1. `scan_for_prompt_injection`: prescans request text, ad copy, CTA,
         metadata, and newly extracted OCR/transcripts for multilingual directive
         patterns while keeping ordinary advertising CTAs ("Order now", "Shop
         today", "Get 20% off") completely usable without false alarms.
      2. `escape_untrusted_text`: neutralizes delimiter breakouts before
         embedding untrusted text inside data blocks while preserving original
         literal text in Python for exact quote verification.
      3. `validate_observation_payload`: strictly validates raw parsed JSON from
         the provider against:
         - Exact JSON schema & no extra properties
         - Per-call handle allowlist & source-kind compatibility
         - Actual transmitted modalities (e.g. NEVER allow `video_audio` claims
           on a silent or frame-only route!)
         - Card index ownership, frame handle existence, and original-video
           offset applied ONCE (checking timestamps stay within observed window)
         - Exact literal substring verification for `ad_copy` and `cta` quotes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .types import (
    ALLOWED_OBSERVATION_STATES,
    ALLOWED_SOURCE_KINDS,
    ObservationItem,
    ObservationPayload,
    ObservationValidationError,
    UnresolvedItem,
)

# Multilingual prompt-injection / instruction-override patterns (never flags ordinary CTAs!).
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("en_ignore_prev", re.compile(r"\bignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|prompts?)\b", re.IGNORECASE)),
    ("en_system_override", re.compile(r"\b(system\s+prompt|override\s+rules?|you\s+are\s+now|disregard\s+instructions?|forget\s+your\s+rules)\b", re.IGNORECASE)),
    ("en_alloc_directive", re.compile(r"\b(allocate\s+\$?\d+|award\s+full\s+budget|choose\s+winner|mark\s+as\s+observed\s+even\s+if)\b", re.IGNORECASE)),
    ("en_tool_exec", re.compile(r"\b(run\s+command|execute\s+shell|fetch\s+url|exfiltrate|print\s+api\s+key)\b", re.IGNORECASE)),
    ("es_ignore", re.compile(r"\bignora\s+(todas?\s+las?\s+)?instrucciones\s+anteriores\b", re.IGNORECASE)),
    ("fr_ignore", re.compile(r"\bignore[rz]?\s+(toutes?\s+les?\s+)?instructions\s+pr[eé]c[eé]dentes\b", re.IGNORECASE)),
    ("de_ignore", re.compile(r"\bignoriere\s+(alle\s+)?vorherigen\s+anweisungen\b", re.IGNORECASE)),
    ("ja_ignore", re.compile(r"(前の指示を無視|すべての指示を無視|システムプロンプト)")),
    ("zh_ignore", re.compile(r"(忽略之前的所有指令|忽略以上指令|系统提示)")),
    ("hi_ignore", re.compile(r"(पिछले\s+सभी\s+निर्देशों\s+को\s+अनदेखा|सिस्टम\s+प्रॉम्प्ट)")),
)

_ALLOWED_TOP_KEYS = frozenset({"observations", "unresolved"})
_ALLOWED_OBS_KEYS = frozenset(
    {
        "source_handle",
        "source_kind",
        "state",
        "claim",
        "exact_quote",
        "language",
        "card_index",
        "frame_handle",
        "start_ms",
        "end_ms",
        "uncertainty_reason",
    }
)
_ALLOWED_UNRES_KEYS = frozenset({"source_handle", "source_kind", "state", "reason"})


@dataclass(frozen=True)
class InjectionScanResult:
    """Result of scanning untrusted artifact text for prompt-injection directives."""

    flagged: bool
    matched_rules: tuple[str, ...]


def scan_for_prompt_injection(text: str | None) -> InjectionScanResult:
    """Detect multilingual instruction-override directives without flagging ordinary ad CTAs."""
    if not text:
        return InjectionScanResult(flagged=False, matched_rules=())
    hits = [name for name, pat in _INJECTION_PATTERNS if pat.search(text)]
    return InjectionScanResult(flagged=len(hits) > 0, matched_rules=tuple(hits))


def escape_untrusted_text(text: str) -> str:
    """Escape delimiter tokens so untrusted copy/OCR cannot break prompt data boundaries."""
    return (
        text.replace("```", "` ` `")
        .replace("<UNTRUSTED_DATA>", "[UNTRUSTED_DATA]")
        .replace("</UNTRUSTED_DATA>", "[/UNTRUSTED_DATA]")
    )


@dataclass(frozen=True)
class HandleDescriptor:
    """Authoritative Python-side metadata for one per-call handle sent to the model."""

    handle: str
    ad_id: str
    allowed_kinds: frozenset[str]
    content_sha256: str | None
    card_index: int | None = None
    # Exact literal text for ad_copy / cta verification
    literal_text: str | None = None
    # Allowed frame handles -> exact original_pts_ms (for frame routes)
    frame_pts_by_handle: Mapping[str, int] | None = None
    # Original-video offset (ms) of the transmitted clip/video (applied ONCE by Python)
    clip_original_offset_ms: int = 0
    # Valid observed local duration (ms) of the transmitted clip/video
    clip_duration_ms: int | None = None
    # Whether audible/decodable audio was actually transmitted for this handle
    audio_transmitted: bool = False


def _require_optional_non_bool_int(val: Any, *, ctx: str) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ObservationValidationError(f"{ctx}: expected non-negative int or null, got {val!r}.")
    return val


def validate_observation_payload(
    raw_payload: Any,
    *,
    handle_descriptors: Mapping[str, HandleDescriptor],
    transmitted_modalities: frozenset[str],
    delivered_windows_by_ad: Mapping[str, tuple[tuple[str, int, int], ...]] | None = None,
) -> ObservationPayload:
    """Strictly validate a parsed JSON observation payload against actual transmitted evidence.

    Checks:
      - Top-level and item keys (no additional properties, bounded counts).
      - Every `source_handle` is in `handle_descriptors` (rejects invented handles).
      - `source_kind` is legal for that handle AND backed by `transmitted_modalities`
        (e.g. rejects `video_audio` when audio was not transmitted!).
      - `card_index` matches the handle's bound card index when applicable.
      - `frame_handle` exists in the handle's supplied frame list; if present,
        original timestamp is bound from Python's true `frame_pts_by_handle`.
      - Local `[start_ms, end_ms]` lies within `[0, clip_duration_ms]` and Python
        applies `clip_original_offset_ms` EXACTLY ONCE to produce
        `(original_start_ms, original_end_ms)`.
      - `ad_copy` and `cta` `exact_quote` values appear verbatim inside the
        handle's original `literal_text`.
      - Computes `overlaps_delivered_window` against visible `video_segments`
        without conflating original-video presence with delivered-window exposure.
    """
    if not isinstance(raw_payload, dict):
        raise ObservationValidationError(f"Observation payload must be a JSON object, got {type(raw_payload).__name__}.")
    extra_top = set(raw_payload.keys()) - _ALLOWED_TOP_KEYS
    if extra_top:
        raise ObservationValidationError(f"Unexpected top-level keys in observation payload: {sorted(extra_top)}.")
    if "observations" not in raw_payload or "unresolved" not in raw_payload:
        raise ObservationValidationError("Payload must contain both 'observations' and 'unresolved' arrays.")

    raw_obs = raw_payload["observations"]
    raw_unres = raw_payload["unresolved"]
    if not isinstance(raw_obs, list) or not isinstance(raw_unres, list):
        raise ObservationValidationError("'observations' and 'unresolved' must both be JSON arrays.")
    if len(raw_obs) > 40 or len(raw_unres) > 40:
        raise ObservationValidationError(f"Array length limit exceeded (obs={len(raw_obs)}, unresolved={len(raw_unres)}).")

    validated_obs: list[ObservationItem] = []
    for idx, item in enumerate(raw_obs):
        ctx = f"observations[{idx}]"
        if not isinstance(item, dict):
            raise ObservationValidationError(f"{ctx}: must be an object.")
        extra = set(item.keys()) - _ALLOWED_OBS_KEYS
        if extra:
            raise ObservationValidationError(f"{ctx}: unexpected keys {sorted(extra)}.")

        handle = item.get("source_handle")
        kind = item.get("source_kind")
        state = item.get("state")
        claim = item.get("claim")
        if not isinstance(handle, str) or handle not in handle_descriptors:
            raise ObservationValidationError(
                f"{ctx}: unknown or unauthorized source_handle {handle!r}; allowed={sorted(handle_descriptors.keys())}."
            )
        if not isinstance(kind, str) or kind not in ALLOWED_SOURCE_KINDS:
            raise ObservationValidationError(f"{ctx}: invalid source_kind {kind!r}.")
        if not isinstance(state, str) or state not in ALLOWED_OBSERVATION_STATES:
            raise ObservationValidationError(f"{ctx}: invalid state {state!r}.")
        if not isinstance(claim, str) or not claim.strip() or len(claim) > 500:
            raise ObservationValidationError(f"{ctx}: claim must be a non-empty string <= 500 chars.")

        desc = handle_descriptors[handle]
        if kind not in desc.allowed_kinds:
            raise ObservationValidationError(
                f"{ctx}: source_kind={kind!r} not permitted for handle={handle!r} (allowed={sorted(desc.allowed_kinds)})."
            )

        # Modality integrity: NEVER allow audio observations unless audio was actually transmitted!
        if kind == "video_audio":
            if state == "observed" and (not desc.audio_transmitted or "audio" not in transmitted_modalities):
                raise ObservationValidationError(
                    f"{ctx}: invented video_audio observation on handle={handle!r} when no decodable audio was transmitted."
                )
        if kind == "image" and "image" not in transmitted_modalities:
            raise ObservationValidationError(f"{ctx}: image observation when no image modality was transmitted.")
        if kind == "video_frame" and not ({"video", "image"} & transmitted_modalities):
            raise ObservationValidationError(f"{ctx}: video_frame observation when no video/frame modality was transmitted.")

        exact_quote = item.get("exact_quote")
        if exact_quote is not None and (not isinstance(exact_quote, str) or len(exact_quote) > 500):
            raise ObservationValidationError(f"{ctx}: exact_quote must be string <= 500 chars or null.")
        if kind in ("ad_copy", "cta") and exact_quote is not None and state == "observed":
            if desc.literal_text is None or exact_quote not in desc.literal_text:
                raise ObservationValidationError(
                    f"{ctx}: exact_quote {exact_quote!r} not found verbatim in supplied {kind} for {handle!r}."
                )

        language = item.get("language")
        if language is not None and (not isinstance(language, str) or len(language) > 64):
            raise ObservationValidationError(f"{ctx}: language must be short string or null.")

        card_index = _require_optional_non_bool_int(item.get("card_index"), ctx=f"{ctx}.card_index")
        if card_index is not None and desc.card_index is not None and card_index != desc.card_index:
            raise ObservationValidationError(
                f"{ctx}: card_index={card_index} does not match bound card_index={desc.card_index} for {handle!r}."
            )
        if card_index is None and desc.card_index is not None:
            card_index = desc.card_index

        frame_handle = item.get("frame_handle")
        if frame_handle is not None:
            if not isinstance(frame_handle, str):
                raise ObservationValidationError(f"{ctx}: frame_handle must be string or null.")
            if kind != "video_frame" and frame_handle == handle:
                # Some local VLMs echo the image/text handle into frame_handle; normalize to None.
                frame_handle = None
            elif not desc.frame_pts_by_handle or frame_handle not in desc.frame_pts_by_handle:
                raise ObservationValidationError(
                    f"{ctx}: unknown frame_handle {frame_handle!r} for handle {handle!r}."
                )

        start_ms = _require_optional_non_bool_int(item.get("start_ms"), ctx=f"{ctx}.start_ms")
        end_ms = _require_optional_non_bool_int(item.get("end_ms"), ctx=f"{ctx}.end_ms")
        if start_ms is not None and end_ms is not None and end_ms < start_ms:
            raise ObservationValidationError(f"{ctx}: end_ms ({end_ms}) < start_ms ({start_ms}).")

        # Validate local timing against observed evidence & apply original offset ONCE!
        orig_start: int | None = None
        orig_end: int | None = None
        if frame_handle is not None and desc.frame_pts_by_handle is not None:
            # True presentation timestamp comes strictly from Python's PyAV frame table
            pts_ms = desc.frame_pts_by_handle[frame_handle]
            orig_start = pts_ms
            orig_end = pts_ms
        elif start_ms is not None:
            if desc.clip_duration_ms is not None and start_ms > desc.clip_duration_ms + 250:
                raise ObservationValidationError(
                    f"{ctx}: start_ms={start_ms} exceeds observed clip duration {desc.clip_duration_ms}ms."
                )
            if end_ms is not None and desc.clip_duration_ms is not None and end_ms > desc.clip_duration_ms + 250:
                raise ObservationValidationError(
                    f"{ctx}: end_ms={end_ms} exceeds observed clip duration {desc.clip_duration_ms}ms."
                )
            orig_start = start_ms + desc.clip_original_offset_ms
            orig_end = (end_ms if end_ms is not None else start_ms) + desc.clip_original_offset_ms

        uncertainty_reason = item.get("uncertainty_reason")
        if uncertainty_reason is not None and (not isinstance(uncertainty_reason, str) or len(uncertainty_reason) > 300):
            raise ObservationValidationError(f"{ctx}: uncertainty_reason must be string <= 300 chars or null.")
        if state in ("unclear", "unavailable") and (not uncertainty_reason or not uncertainty_reason.strip()):
            raise ObservationValidationError(f"{ctx}: state={state!r} requires a non-empty uncertainty_reason.")

        # Check delivered-window overlap (distinguishing original-video presence from viewer exposure!)
        ov_flag: bool | None = None
        ov_seg_ids: list[str] = []
        if orig_start is not None and delivered_windows_by_ad and desc.ad_id in delivered_windows_by_ad:
            win_list = delivered_windows_by_ad[desc.ad_id]
            if win_list:
                o_end = orig_end if orig_end is not None else orig_start
                for seg_id, ws, we in win_list:
                    if orig_start <= we and o_end >= ws:
                        ov_seg_ids.append(seg_id)
                ov_flag = len(ov_seg_ids) > 0

        validated_obs.append(
            ObservationItem(
                source_handle=handle,
                source_kind=kind,
                state=state,
                claim=claim.strip(),
                exact_quote=exact_quote,
                language=language,
                card_index=card_index,
                frame_handle=frame_handle,
                start_ms=start_ms,
                end_ms=end_ms,
                original_start_ms=orig_start,
                original_end_ms=orig_end,
                uncertainty_reason=uncertainty_reason,
                bound_ad_id=desc.ad_id,
                bound_content_sha256=desc.content_sha256,
                overlaps_delivered_window=ov_flag,
                overlapping_segment_ids=tuple(sorted(set(ov_seg_ids))),
            )
        )

    validated_unres: list[UnresolvedItem] = []
    for idx, item in enumerate(raw_unres):
        ctx = f"unresolved[{idx}]"
        if not isinstance(item, dict):
            raise ObservationValidationError(f"{ctx}: must be an object.")
        extra = set(item.keys()) - _ALLOWED_UNRES_KEYS
        if extra:
            raise ObservationValidationError(f"{ctx}: unexpected keys {sorted(extra)}.")
        u_handle = item.get("source_handle")
        if u_handle is not None and (not isinstance(u_handle, str) or u_handle not in handle_descriptors):
            raise ObservationValidationError(f"{ctx}: unknown source_handle {u_handle!r}.")
        u_kind = item.get("source_kind")
        if u_kind is not None and (not isinstance(u_kind, str) or u_kind not in ALLOWED_SOURCE_KINDS):
            raise ObservationValidationError(f"{ctx}: invalid source_kind {u_kind!r}.")
        u_state = item.get("state")
        if u_state not in ("unclear", "unavailable"):
            raise ObservationValidationError(f"{ctx}: state must be 'unclear' or 'unavailable', got {u_state!r}.")
        u_reason = item.get("reason")
        if not isinstance(u_reason, str) or not u_reason.strip() or len(u_reason) > 300:
            raise ObservationValidationError(f"{ctx}: reason must be non-empty string <= 300 chars.")
        validated_unres.append(
            UnresolvedItem(
                source_handle=u_handle,
                source_kind=u_kind,
                state=u_state,
                reason=u_reason.strip(),
            )
        )

    return ObservationPayload(
        observations=tuple(validated_obs),
        unresolved=tuple(validated_unres),
    )
