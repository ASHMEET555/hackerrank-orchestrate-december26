"""Typed Phase 5 creative inspection contracts, internal observation schema, and exceptions.

Purpose:
    Define immutable dataclasses and explicit exception hierarchies for:
      - `CreativeInspectionRequest`: bounded on-demand inspection inputs
        (case, 1–2 authorized ad handles, narrow question, route/modality,
        optional card index, normalized crop, and original-video interval).
      - `ObservationPayload` / `ObservationItem` / `UnresolvedItem`: internal
        evidence states (`observed`, `unclear`, `unavailable`) and source kinds
        (`image`, `video_frame`, `video_audio`, `ad_copy`, `cta`).
      - `CreativeInspectionResult`: traceable output returned to future Phase 6
        investigators with zero authority over spend, winners, or budgets.

Important invariants:
    - Internal observation states (`observed`, `unclear`, `unavailable`) are
      strictly internal Phase 5 evidence states, NOT competition CSV labels.
    - Normalized crop coordinates satisfy `0.0 <= x0 < x1 <= 1.0` and
      `0.0 <= y0 < y1 <= 1.0` (finite floats, non-bool).
    - Original-video intervals satisfy `0 <= start_ms < end_ms` (strict non-bool
      integers in milliseconds relative to the linked original timeline).
    - Every inspection request accepts 1 or 2 authorized ad IDs only; arbitrary
      file paths, URLs, or unreturned handles are forbidden.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# Strict allowlists mirrored in `code/prompts/observe.md` and JSON response schema.
ALLOWED_SOURCE_KINDS = frozenset({"image", "video_frame", "video_audio", "ad_copy", "cta"})
ALLOWED_OBSERVATION_STATES = frozenset({"observed", "unclear", "unavailable"})
ALLOWED_ROUTE_NAMES = frozenset({"native_video", "uniform_frames", "targeted_frames", "image_only", "text_only"})
ALLOWED_MODALITIES = frozenset({"auto", "image", "video", "audio", "text"})


class MediaSecurityError(ValueError):
    """Raised on unauthorized handles, foreign/late records, path escapes, or policy breaches."""


class MediaDecodeError(ValueError):
    """Raised when an image, video stream, or audio track is corrupt, truncated, or undecodable."""


class ObservationValidationError(ValueError):
    """Raised when a model observation payload violates schema, modality, handle, or time invariants."""


def _require_non_bool_int(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}: expected int, got {type(value).__name__} ({value!r}).")
    return value


def _require_finite_float(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: expected finite number, got {type(value).__name__} ({value!r}).")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"{name}: non-finite number {value!r}.")
    return f


@dataclass(frozen=True)
class NormalizedCrop:
    """Normalized `[0.0, 1.0]` crop region applied after orientation normalization."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        x0 = _require_finite_float(self.x0, name="crop.x0")
        y0 = _require_finite_float(self.y0, name="crop.y0")
        x1 = _require_finite_float(self.x1, name="crop.x1")
        y1 = _require_finite_float(self.y1, name="crop.y1")
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise MediaSecurityError(
                f"Invalid normalized crop ({x0}, {y0}, {x1}, {y1}): require 0<=x0<x1<=1 and 0<=y0<y1<=1."
            )

    def to_cache_key(self) -> tuple[float, float, float, float]:
        return (round(self.x0, 6), round(self.y0, 6), round(self.x1, 6), round(self.y1, 6))


@dataclass(frozen=True)
class TimeIntervalMs:
    """Half-open `[start_ms, end_ms)` interval in original-video integer milliseconds."""

    start_ms: int
    end_ms: int

    def __post_init__(self) -> None:
        s = _require_non_bool_int(self.start_ms, name="interval.start_ms")
        e = _require_non_bool_int(self.end_ms, name="interval.end_ms")
        if s < 0 or e <= s:
            raise MediaSecurityError(f"Invalid TimeIntervalMs({s}, {e}): require 0 <= start_ms < end_ms.")


@dataclass(frozen=True)
class CreativeInspectionRequest:
    """Typed on-demand creative inspection request bound to a single scoped case."""

    ad_ids: tuple[str, ...]
    question: str
    modality: str = "auto"  # "auto" | "image" | "video" | "audio" | "text"
    route: str = "native_video"  # "native_video" | "uniform_frames" | "targeted_frames" | "image_only" | "text_only"
    card_index: int | None = None  # 1-based carousel card index when targeting a specific card
    crop: NormalizedCrop | None = None
    interval_ms: TimeIntervalMs | None = None
    include_audio: bool = True
    # Optional explicit delivery_id to bind visible `video_segments` overlap checks
    delivery_id: str | None = None

    def __post_init__(self) -> None:
        if not self.ad_ids or len(self.ad_ids) > 2:
            raise MediaSecurityError(f"CreativeInspectionRequest requires 1 or 2 ad_ids, got {len(self.ad_ids)}.")
        if len(set(self.ad_ids)) != len(self.ad_ids):
            raise MediaSecurityError(f"Duplicate ad_ids in request: {self.ad_ids!r}.")
        for aid in self.ad_ids:
            if not isinstance(aid, str) or not aid.strip():
                raise MediaSecurityError(f"Invalid ad_id {aid!r}.")
        if not isinstance(self.question, str) or not self.question.strip():
            raise MediaSecurityError("CreativeInspectionRequest.question must be a non-empty string.")
        if self.modality not in ALLOWED_MODALITIES:
            raise MediaSecurityError(f"Unsupported modality {self.modality!r}; allowed={sorted(ALLOWED_MODALITIES)}.")
        if self.route not in ALLOWED_ROUTE_NAMES:
            raise MediaSecurityError(f"Unsupported route {self.route!r}; allowed={sorted(ALLOWED_ROUTE_NAMES)}.")
        if self.card_index is not None:
            ci = _require_non_bool_int(self.card_index, name="card_index")
            if ci < 1:
                raise MediaSecurityError(f"card_index must be >= 1, got {ci}.")
        if not isinstance(self.include_audio, bool):
            raise MediaSecurityError(f"include_audio must be strict bool, got {self.include_audio!r}.")


@dataclass(frozen=True)
class ObservationItem:
    """One atomic grounded observation bound to an authorized per-call handle."""

    source_handle: str
    source_kind: str  # "image" | "video_frame" | "video_audio" | "ad_copy" | "cta"
    state: str  # "observed" | "unclear" | "unavailable"
    claim: str
    exact_quote: str | None = None
    language: str | None = None
    card_index: int | None = None
    frame_handle: str | None = None
    # Source-local timestamps emitted by model (in ms relative to the transmitted clip/video)
    start_ms: int | None = None
    end_ms: int | None = None
    # Python-computed absolute timestamps on the linked original video timeline (offset applied once!)
    original_start_ms: int | None = None
    original_end_ms: int | None = None
    uncertainty_reason: str | None = None
    # Python-bound provenance metadata populated during validation/rebinding
    bound_ad_id: str | None = None
    bound_content_sha256: str | None = None
    overlaps_delivered_window: bool | None = None
    overlapping_segment_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class UnresolvedItem:
    """Explicitly unresolved, unclear, or unavailable aspect reported by inspection."""

    source_handle: str | None
    source_kind: str | None
    state: str  # "unclear" | "unavailable"
    reason: str


@dataclass(frozen=True)
class ObservationPayload:
    """Validated structured JSON response returned by a vision/audio provider."""

    observations: tuple[ObservationItem, ...]
    unresolved: tuple[UnresolvedItem, ...]


@dataclass(frozen=True)
class CreativeInspectionResult:
    """Complete traceable result returned by `inspect_creative` (zero budget authority)."""

    case_id: str
    campaign_id: str
    ad_ids: tuple[str, ...]
    route: str
    provider: str
    model_requested: str
    model_returned: str | None
    prompt_version: str
    prompt_sha256: str
    status: str  # "ok" | "failed_validation" | "blocked_budget" | "blocked_permission" | "provider_error"
    cache_hit: bool
    cache_key: str
    transmitted_modalities: tuple[str, ...]
    supplied_handles: tuple[str, ...]
    asset_hashes: tuple[tuple[str, str], ...]  # (handle, sha256)
    observations: tuple[ObservationItem, ...]
    unresolved: tuple[UnresolvedItem, ...]
    injection_warnings: tuple[str, ...]
    repair_attempts_used: int
    error_class: str | None
    error_message: str | None
    usage_record: dict[str, Any] | None
    supporting_source_ids: tuple[str, ...]
