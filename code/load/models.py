"""Typed immutable records and domain exceptions for Phase 2 evidence loading.

Purpose:
    Define the canonical frozen data structures representing raw requests,
    campaign briefs, SQLite evidence tables, and validated media asset links,
    plus explicit exception types for load, media, lookup, and provenance errors.

Inputs / Outputs:
    Pure data definitions consumed by `code/load/*`, `code/context/*`, and
    `code/evaluation/audit.py`.

Important invariants:
    - All records are frozen dataclasses using immutable tuples/scalars so
      repeated lookups across cases cannot leak or mutate shared state.
    - Monetary and numeric request inputs use exact `Decimal`; optional missing
      values remain `None` (never implicitly converted to `0`).
    - All calendar dates are `datetime.date` objects; video segment bounds stay
      in integer milliseconds relative to the original video asset.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


class EvidenceLoadError(ValueError):
    """Raised when a required CSV, brief, or SQLite input violates structural or relational rules."""


class MediaValidationError(EvidenceLoadError):
    """Raised when a media reference is missing, escapes media/, or fails signature checks."""


class UnknownCaseError(KeyError):
    """Raised when a caller requests a `case_id` that does not exist in the loaded dataset."""


class ProvenanceResolutionError(KeyError):
    """Raised when a source ID is unknown, foreign to the active case, or hidden after `as_of`."""


@dataclass(frozen=True)
class RequestRecord:
    """One marketing request from `marketing_requests.csv` or `sample_marketing_requests.csv`."""

    case_id: str
    campaign_id: str
    origin: str  # "scored" or "sample"
    source_file: str
    row_number: int
    question: str
    as_of: date
    decision_deadline: date
    budget_usd: Decimal
    objective: str
    success_event: str
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: Decimal
    raw_fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class BriefRecord:
    """One shared campaign brief loaded from `campaign_briefs/*.md`."""

    campaign_id: str
    relative_path: str
    title: str
    text: str


@dataclass(frozen=True)
class ScopeRecord:
    """One row from `case_scopes.sqlite` (client scope or peer scope with `case_id=None`)."""

    scope_id: str
    case_id: str | None
    country: str
    region: str
    audience: str
    platform: str
    channel: str
    device: str
    os: str
    language: str | None
    age_band: str
    eligible: int | None
    max_spend_usd: Decimal | None
    is_peer: bool


@dataclass(frozen=True)
class MP4TimelineInfo:
    """Container and track-level timeline metadata parsed directly from MP4 `moov` boxes."""

    container_timescale: int
    container_duration_raw: int
    container_duration_ms: int
    video_track_duration_ms: int | None
    video_media_duration_ms: float | None
    video_elst_media_offset_ms: float | None
    audio_track_duration_ms: int | None
    audio_media_duration_ms: float | None
    audio_elst_media_offset_ms: float | None


@dataclass(frozen=True)
class MediaFileInfo:
    """Verified metadata for one physical media file under `dataset/media/`."""

    relative_path: str
    declared_extension: str
    detected_format: str  # "jpeg" or "mp4"
    size_bytes: int
    mp4_info: MP4TimelineInfo | None


@dataclass(frozen=True)
class MediaAssetRef:
    """One ordered creative asset link on an ad (preserves carousel card position)."""

    card_index: int  # 1-based order inside ads.media_path
    raw_path: str
    file_info: MediaFileInfo


@dataclass(frozen=True)
class AdRecord:
    """One creative catalog row from `ads.sqlite` with resolved media references."""

    ad_id: str
    campaign_id: str
    ad_copy: str | None
    cta: str | None
    raw_media_path: str
    media_assets: tuple[MediaAssetRef, ...]
    is_text_only: bool
    ad_source: str  # "campaign" or "peer"
    brand: str


@dataclass(frozen=True)
class DeliveryRecord:
    """One historical delivery cohort row from `delivery_report.sqlite`."""

    delivery_id: str
    scope_id: str
    ad_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    spend_usd: Decimal


@dataclass(frozen=True)
class OutcomeSnapshot:
    """One dated funnel or outcome report snapshot from `outcome_reports.sqlite`."""

    report_id: str
    delivery_id: str
    event: str
    stage: str  # "funnel" or "outcome"
    count: int | None
    reported_on: date
    settles_on: date | None
    measurement_definition: str | None


@dataclass(frozen=True)
class SecondarySnapshot:
    """One dated secondary guardrail snapshot from `secondary_reports.sqlite`."""

    report_id: str
    delivery_id: str
    metric: str
    numerator: int | None
    denominator: int | None
    window_days: int
    reported_on: date
    settles_on: date | None


@dataclass(frozen=True)
class AdLimitRecord:
    """One dated operational/financial approval from `ad_limits.sqlite`."""

    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Decimal | None
    remaining_capacity: int | None
    effective_on: date
    reported_on: date
    reason: str


@dataclass(frozen=True)
class ABTestAssignment:
    """One delivery-to-arm assignment row from `ab_tests.sqlite`."""

    comparison_id: str
    arm_id: str
    delivery_id: str
    assignment_method: str
    changed_element: str
    held_fixed: str
    reported_on: date


@dataclass(frozen=True)
class VideoSegmentRecord:
    """One video playback window telemetry row from `video_segment_metrics.sqlite`."""

    segment_report_id: str
    delivery_id: str
    segment_start_ms: int
    segment_end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: int
    reported_on: date


@dataclass(frozen=True)
class RawDataset:
    """Complete read-only, validated raw evidence store before case-specific cutoff filtering.

    Note:
        Retained internally by `EvidenceStore` for efficient per-case assembly and
        by `code/evaluation/audit.py` for independent reconciliation. Never expose
        unfiltered future or foreign rows through `CaseEvidence` or `CaseProvenanceIndex`.
    """

    requests: dict[str, RequestRecord]
    briefs: dict[str, BriefRecord]
    scopes: dict[str, ScopeRecord]
    ads: dict[str, AdRecord]
    deliveries: dict[str, DeliveryRecord]
    outcome_reports: tuple[OutcomeSnapshot, ...]
    secondary_reports: tuple[SecondarySnapshot, ...]
    ad_limits: tuple[AdLimitRecord, ...]
    ab_tests: tuple[ABTestAssignment, ...]
    video_segments: tuple[VideoSegmentRecord, ...]
    media_files: dict[str, MediaFileInfo]
    unique_multiline_media_paths: tuple[str, ...]
