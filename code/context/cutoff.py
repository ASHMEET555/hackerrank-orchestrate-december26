"""Pure historical cutoff, visibility, and effective-date predicates.

Purpose:
    Centralize all calendar-date visibility rules relative to a request's
    inclusive `as_of` cutoff, separating:
      - Historical visibility (`delivery_date <= as_of`, `reported_on <= as_of`),
      - Parent-child visibility propagation (a child of a hidden delivery is hidden),
      - Operational effectiveness of ad limits (`effective_on <= as_of` vs.
        already-announced future releases `reported_on <= as_of < effective_on`),
      - Pending settlement state (`count is None` / `numerator is None`,
        preserving `settles_on` even if `settles_on <= as_of` without a count).

Important invariants:
    - All cutoff comparisons are inclusive (`<= as_of`).
    - Pure functions with zero I/O, zero mutation, and explicit machine-readable
      exclusion reasons.
    - Video segment offsets (`segment_start_ms`, `segment_end_ms`) are relative
      to the linked original video and are independent of calendar cutoffs;
      only `video_segment_metrics.reported_on` is checked against `as_of`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

REASON_VISIBLE = "visible"
REASON_ACTIVE_EFFECTIVE = "active_effective"
REASON_ANNOUNCED_FUTURE_EFFECTIVE = "announced_future_effective"
REASON_LATE_DELIVERY = "late_delivery"
REASON_HIDDEN_PARENT_DELIVERY = "hidden_parent_delivery"
REASON_LATE_PUBLICATION = "late_publication"


@dataclass(frozen=True)
class CutoffDecision:
    """Result of evaluating one dated evidence record against `as_of`."""

    visible: bool
    active_effective: bool
    reason: str
    as_of: date
    record_date: date
    effective_date: date | None = None


def check_delivery_visibility(delivery_date: date, as_of: date) -> CutoffDecision:
    """A delivery is visible iff `delivery_date <= as_of` (inclusive)."""
    if delivery_date <= as_of:
        return CutoffDecision(
            visible=True,
            active_effective=True,
            reason=REASON_VISIBLE,
            as_of=as_of,
            record_date=delivery_date,
        )
    return CutoffDecision(
        visible=False,
        active_effective=False,
        reason=REASON_LATE_DELIVERY,
        as_of=as_of,
        record_date=delivery_date,
    )


def check_report_visibility(
    reported_on: date,
    as_of: date,
    *,
    parent_visible: bool = True,
) -> CutoffDecision:
    """A dated report, comparison, or video segment is visible iff parent is visible and `reported_on <= as_of`.

    Checks `parent_visible` first so a child record whose parent delivery ran
    after `as_of` is never leaked even if its `reported_on` were earlier.
    """
    if not parent_visible:
        return CutoffDecision(
            visible=False,
            active_effective=False,
            reason=REASON_HIDDEN_PARENT_DELIVERY,
            as_of=as_of,
            record_date=reported_on,
        )
    if reported_on <= as_of:
        return CutoffDecision(
            visible=True,
            active_effective=True,
            reason=REASON_VISIBLE,
            as_of=as_of,
            record_date=reported_on,
        )
    return CutoffDecision(
        visible=False,
        active_effective=False,
        reason=REASON_LATE_PUBLICATION,
        as_of=as_of,
        record_date=reported_on,
    )


def check_limit_status(
    reported_on: date,
    effective_on: date,
    as_of: date,
) -> CutoffDecision:
    """Classify an `ad_limits` approval by publication date and effective date.

    Visibility vs. effectiveness distinction:
        - `reported_on > as_of`: hidden (`visible=False`, `REASON_LATE_PUBLICATION`).
          The approval was not yet knowable at cutoff.
        - `reported_on <= as_of < effective_on`: visible for awareness ONLY
          (`visible=True`, `active_effective=False`, `REASON_ANNOUNCED_FUTURE_EFFECTIVE`).
          It must be stored separately from currently active limits and cannot
          replace active spend/capacity terms on `as_of`.
        - `reported_on <= as_of` and `effective_on <= as_of`: currently active
          (`visible=True`, `active_effective=True`, `REASON_ACTIVE_EFFECTIVE`).
    """
    if reported_on > as_of:
        return CutoffDecision(
            visible=False,
            active_effective=False,
            reason=REASON_LATE_PUBLICATION,
            as_of=as_of,
            record_date=reported_on,
            effective_date=effective_on,
        )
    if effective_on > as_of:
        return CutoffDecision(
            visible=True,
            active_effective=False,
            reason=REASON_ANNOUNCED_FUTURE_EFFECTIVE,
            as_of=as_of,
            record_date=reported_on,
            effective_date=effective_on,
        )
    return CutoffDecision(
        visible=True,
        active_effective=True,
        reason=REASON_ACTIVE_EFFECTIVE,
        as_of=as_of,
        record_date=reported_on,
        effective_date=effective_on,
    )


def is_pending_snapshot(measured_count: int | None, settles_on: date | None) -> bool:
    """Return True when a visible snapshot lacks a settled numeric measurement.

    Pending vs. measured zero:
        - `measured_count == 0` is a settled measured zero (`False`).
        - `measured_count is None` is pending (`True`), even if `settles_on <= as_of`
          (a passed settlement date alone cannot establish a missing count).
    """
    return measured_count is None or (settles_on is not None and measured_count is None)
