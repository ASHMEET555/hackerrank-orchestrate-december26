"""Pure historical snapshot selection, revision lineage, and settlement status.

Purpose:
    Given an immutable, cutoff-filtered `CaseEvidence` object from Phase 2,
    select the authoritative visible snapshot for every client delivery's
    qualifying outcome series, funnel series, and requested secondary series
    without performing metric division, pooling, or SQL I/O.

Inputs:
    `case: CaseEvidence` (from `EvidenceStore.get_case(case_id)`). Never opens
    SQLite databases, never reads `sample_output.csv`, and never holds shared
    mutable state.

Outputs:
    `CaseSnapshotSelection`: immutable per-delivery snapshot selections with
    explicit selected report IDs, rejected visible alternatives and reasons,
    same-date duplicate coalescing vs. conflict detection, multi-window
    preservation, and scoped provenance verification.

Important invariants:
    - Revision grain is `(delivery_id, stage="outcome", event=request.success_event)`
      for qualifying outcomes and `(delivery_id, metric=request.secondary_metric, window_days)`
      for requested secondaries. Never sums revisions and never chooses by
      `report_id`, input order, highest count, or most recent settled row.
    - A newer visible pending replacement (`count is None` or `numerator is None`)
      stays `pending` and supersedes an earlier settled snapshot.
    - Equivalent same-date duplicates coalesce with ALL supporting `report_id`s
      retained; conflicting same-date latest ties expose `has_conflict=True` and
      withhold the affected value.
    - Multiple distinct secondary `window_days` are preserved separately; never
      defaults to the longest window. A window is resolved automatically ONLY
      when the requested `secondary_metric` name explicitly names that exact
      day horizon; otherwise ambiguity is exposed and selection is withheld.
    - Every returned ID is verified against `case.provenance` with category and
      parent-link checks; foreign or late records raise `SnapshotIntegrityError`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Sequence

from context.case import CaseEvidence, ClientDeliveryBundle
from context.provenance import CaseProvenanceIndex
from load.models import OutcomeSnapshot, ProvenanceResolutionError, SecondarySnapshot

# Explicit word-to-number map strictly for parsing canonical metric names such as
# `seven_day_uninstall_rate` or `3d_return_rate` when disambiguating multiple windows.
_WORD_DAY_PREFIXES: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "ten": 10,
    "fourteen": 14,
    "twenty_one": 21,
    "thirty": 30,
}

_NUMERIC_DAY_METRIC_RE = re.compile(r"(?:^|_)(\d+)(?:_day|d)(?:_|$)", re.IGNORECASE)
_PARTIAL_PERIOD_RE = re.compile(
    r"(?:partial\s+(?:window|export|period)[^.]*\.?|first\s+\w+\s+hours[^.]*\.?|incomplete\s+window[^.]*\.?)",
    re.IGNORECASE,
)
_DEF_HORIZON_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|ten|fourteen|twenty[- ]one|thirty)[-\s]+(day|days|hour|hours)\b",
    re.IGNORECASE,
)
_COMPLETE_COHORT_RE = re.compile(
    r"\b(full\s+cohort|complete\s+cohort|final\s+unique|signed\s+review|signed\s+\w+\s+reconciliation|reconciled)\b",
    re.IGNORECASE,
)
_OPEN_PARTIAL_COHORT_RE = re.compile(
    r"\b(partial|provisional|incomplete|open\s+for\s+this\s+cohort|reconciliation\s+pending|still\s+open|draft)\b",
    re.IGNORECASE,
)
_NEW_POP_RE = re.compile(r"\b(new\s+(?:shopper|customer|buyer|install|advertiser)|first\s+(?:order|install|purchase))\b", re.IGNORECASE)
_EXISTING_POP_RE = re.compile(r"\b(existing\s+(?:shopper|customer|household|advertiser|install)|returning|repeat\s+(?:customer|org|order))\b", re.IGNORECASE)


class SnapshotIntegrityError(ValueError):
    """Raised when scoped case evidence violates ownership, cutoff, provenance, or count invariants."""


@dataclass(frozen=True)
class RejectedSnapshot:
    """One visible snapshot excluded from selection, with exact machine-readable reason."""

    report_id: str
    delivery_id: str
    category: str  # "outcome_report" or "secondary_report"
    reported_on: date
    reason: str
    event_or_metric: str
    window_days: int | None = None
    count_or_numerator: int | None = None
    denominator: int | None = None
    settles_on: date | None = None
    measurement_definition: str | None = None


@dataclass(frozen=True)
class OutcomeSeriesSelection:
    """Revision selection result for one `(delivery_id, stage, event)` outcome series."""

    delivery_id: str
    stage: str
    event: str
    # One of: "confirmed", "pending", "missing", "conflict", "partial_window"
    settlement_status: str
    selected: OutcomeSnapshot | None
    selected_report_ids: tuple[str, ...]
    selected_count: int | None
    selected_reported_on: date | None
    selected_settles_on: date | None
    measurement_definition: str | None
    partial_window_period: str | None
    has_conflict: bool
    conflicting_snapshots: tuple[OutcomeSnapshot, ...]
    rejected_alternatives: tuple[RejectedSnapshot, ...]
    all_visible_report_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class SecondarySeriesSelection:
    """Revision selection result for one `(delivery_id, metric, window_days)` secondary series."""

    delivery_id: str
    metric: str
    window_days: int
    # One of: "confirmed", "pending", "missing", "conflict", "partial_window"
    settlement_status: str
    selected: SecondarySnapshot | None
    selected_report_ids: tuple[str, ...]
    selected_numerator: int | None
    selected_denominator: int | None
    selected_reported_on: date | None
    selected_settles_on: date | None
    has_conflict: bool
    conflicting_snapshots: tuple[SecondarySnapshot, ...]
    rejected_alternatives: tuple[RejectedSnapshot, ...]
    all_visible_report_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class DeliverySnapshotSelection:
    """Complete snapshot selection lineage for one visible client delivery."""

    case_id: str
    delivery_id: str
    scope_id: str
    ad_id: str
    delivery_date: date
    qualifying_outcome: OutcomeSeriesSelection
    funnel_outcomes: tuple[OutcomeSeriesSelection, ...]
    excluded_other_outcomes: tuple[RejectedSnapshot, ...]
    secondary_window_series: tuple[SecondarySeriesSelection, ...]
    selected_secondary: SecondarySeriesSelection | None
    secondary_window_resolution_evidence: str | None
    has_secondary_window_ambiguity: bool
    rejected_secondary_windows: tuple[RejectedSnapshot, ...]
    excluded_off_metric_secondaries: tuple[RejectedSnapshot, ...]
    reasons: tuple[str, ...]
    shorter_window_observation: SecondarySeriesSelection | None = None


@dataclass(frozen=True)
class CaseSnapshotSelection:
    """Complete immutable snapshot selection output for all visible deliveries of one case."""

    case_id: str
    as_of: date
    success_event: str
    secondary_metric: str
    deliveries: tuple[DeliverySnapshotSelection, ...]
    by_delivery_id: tuple[tuple[str, DeliverySnapshotSelection], ...]
    empty_scope_ids: tuple[str, ...]

    def get_delivery(self, delivery_id: str) -> DeliverySnapshotSelection:
        """Look up one delivery's snapshot selection by `delivery_id`."""
        for did, sel in self.by_delivery_id:
            if did == delivery_id:
                return sel
        raise KeyError(f"Delivery {delivery_id!r} not found in CaseSnapshotSelection for {self.case_id!r}.")


def _require_non_neg_int_or_none(
    value: object,
    *,
    case_id: str,
    delivery_id: str,
    report_id: str,
    field_name: str,
) -> int | None:
    """Reject booleans, floats, strings, and negative integers on count fields."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SnapshotIntegrityError(
            f"case={case_id} delivery={delivery_id} report={report_id} field={field_name}: "
            f"expected non-negative int or None, got {value!r}."
        )
    return value


def _verify_provenance_link(
    provenance: CaseProvenanceIndex,
    *,
    case_id: str,
    source_id: str,
    category: str,
    expected_parent: tuple[str, str] | None = None,
) -> None:
    """Resolve `source_id` through scoped provenance and check category + parent link."""
    try:
        records = provenance.resolve(source_id, category=category)
    except ProvenanceResolutionError as exc:
        raise SnapshotIntegrityError(
            f"case={case_id} source_id={source_id!r} category={category!r}: "
            f"failed scoped provenance resolution ({exc})."
        ) from exc

    if expected_parent is not None:
        p_key, p_val = expected_parent
        if not any((p_key, p_val) in rec.parent_links for rec in records):
            raise SnapshotIntegrityError(
                f"case={case_id} source_id={source_id!r} category={category!r}: "
                f"expected parent link {expected_parent!r} not present in provenance."
            )


def _extract_partial_window_clause(definition: str | None) -> str | None:
    """Return an explicit partial-measurement clause from `measurement_definition` when present."""
    if not definition:
        return None
    match = _PARTIAL_PERIOD_RE.search(definition)
    if match:
        return match.group(0).strip()
    return None


def _extract_metric_declared_window_days(metric_name: str) -> tuple[int | None, str | None]:
    """Extract an explicitly named day window from a canonical secondary metric identifier.

    Returns `(window_days, evidence_clause)` when the metric name unambiguously
    encodes a horizon (e.g. `seven_day_uninstall_rate` -> `7`), or `(None, None)`.
    Never guesses or defaults when the metric name carries no explicit day horizon.
    """
    lowered = metric_name.strip().lower()
    num_match = _NUMERIC_DAY_METRIC_RE.search(lowered)
    if num_match:
        days = int(num_match.group(1))
        if days > 0:
            return days, f"metric_name_explicit_window:{metric_name}={days}d"

    for word, days in _WORD_DAY_PREFIXES.items():
        token = f"{word}_day"
        if lowered.startswith(token + "_") or f"_{token}_" in lowered or lowered.endswith("_" + token):
            return days, f"metric_name_explicit_window:{metric_name}={days}d"
    return None, None


def _normalize_horizon_token(qty_raw: str, unit_raw: str) -> str:
    word_map = {k.replace("_", "-"): str(v) for k, v in _WORD_DAY_PREFIXES.items()}
    qty_norm = qty_raw.lower().replace(" ", "-")
    qty = word_map.get(qty_norm, qty_norm)
    unit = "day" if unit_raw.lower().startswith("day") else "hour"
    return f"{qty}_{unit}"


def classify_definition_incompatibility(defs: Sequence[str | None]) -> str | None:
    """Detect whether non-empty measurement definitions establish incompatible populations or windows.

    Note:
        - Missing (`None`) definitions or mere wording variations that do NOT assert
          conflicting completeness, horizons, or populations return `None` (no conflict).
        - Shared by same-date duplicate checking (`select_outcome_series`) and
          multi-delivery placement pooling (`aggregate_member_deliveries`).
    """
    non_empty = [d.strip() for d in defs if d and d.strip()]
    unique_defs = list(dict.fromkeys(non_empty))
    if len(unique_defs) <= 1:
        return None

    # 1. Partial-window vs full/non-partial definition
    partial_flags = [_extract_partial_window_clause(d) is not None for d in unique_defs]
    if any(partial_flags) and not all(partial_flags):
        return "incompatible_partial_vs_full_window_definitions"
    if all(partial_flags):
        clauses = {_extract_partial_window_clause(d) for d in unique_defs}
        if len(clauses) > 1:
            return "incompatible_partial_window_periods"

    # 2. Explicit horizon mismatch (e.g. 7-day vs 14-day, first 2 hours vs 48 hours)
    horizons_by_def = {
        tuple(sorted({_normalize_horizon_token(m.group(1), m.group(2)) for m in _DEF_HORIZON_RE.finditer(d)}))
        for d in unique_defs
    }
    non_empty_horizons = {h for h in horizons_by_def if h}
    if len(non_empty_horizons) > 1:
        return f"incompatible_definition_horizons:{sorted(non_empty_horizons)}"

    # 3. Cohort completeness / reconciliation state mismatch (e.g. "full cohort" vs "provisional/open/partial")
    has_complete = any(_COMPLETE_COHORT_RE.search(d) for d in unique_defs)
    has_open_partial = any(_OPEN_PARTIAL_COHORT_RE.search(d) for d in unique_defs)
    if has_complete and has_open_partial:
        return "incompatible_cohort_completeness_definitions"

    # 4. Population scope mismatch (e.g. new customers vs existing/returning customers)
    has_new = any(_NEW_POP_RE.search(d) and not _EXISTING_POP_RE.search(d) for d in unique_defs)
    has_existing = any(_EXISTING_POP_RE.search(d) and not _NEW_POP_RE.search(d) for d in unique_defs)
    if has_new and has_existing:
        return "incompatible_population_definitions"

    return None


def extract_definition_periods(defs: Sequence[str | None]) -> tuple[str, ...]:
    """Extract normalized explicit time-horizon tokens (e.g. '48_hour', '7_day') from definitions."""
    found: set[str] = set()
    for d in defs:
        if not d:
            continue
        for m in _DEF_HORIZON_RE.finditer(d):
            found.add(_normalize_horizon_token(m.group(1), m.group(2)))
    return tuple(sorted(found))


def select_outcome_series(
    snapshots: Sequence[OutcomeSnapshot],
    *,
    case_id: str,
    delivery_id: str,
    stage: str,
    event: str,
    as_of: date,
    provenance: CaseProvenanceIndex,
    provenance_category: str = "outcome_report",
    error_cls: type[Exception] = SnapshotIntegrityError,
) -> OutcomeSeriesSelection:
    """Select the authoritative visible snapshot for one `(delivery_id, stage, event)` series.

    Revision rules:
        1. Validate parent delivery, stage, event, inclusive `reported_on <= as_of`,
           non-negative integer count, and scoped provenance.
        2. Partition by latest `reported_on <= as_of` (never by `report_id` or input order).
        3. Earlier snapshots are rejected as `superseded_by_later_revision`.
        4. Same-date latest duplicates with identical `(count, settles_on)` coalesce
           with ALL supporting `report_id`s retained.
        5. Same-date latest rows with differing `(count, settles_on)` trigger
           `has_conflict=True` and withhold the affected count.
        6. A newer visible pending snapshot (`count is None`) stays `pending`
           even if an earlier snapshot was settled or `settles_on <= as_of`.
    """
    validated: list[OutcomeSnapshot] = []
    for snap in snapshots:
        if snap.delivery_id != delivery_id:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"parent delivery_id mismatch (expected={delivery_id!r}, actual={snap.delivery_id!r})."
            )
        if snap.stage != stage or snap.event != event:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"series key mismatch (expected=({stage!r}, {event!r}), actual=({snap.stage!r}, {snap.event!r}))."
            )
        if snap.reported_on > as_of:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"late {provenance_category} (reported_on={snap.reported_on} > as_of={as_of})."
            )
        try:
            _require_non_neg_int_or_none(
                snap.count,
                case_id=case_id,
                delivery_id=delivery_id,
                report_id=snap.report_id,
                field_name="count",
            )
            _verify_provenance_link(
                provenance,
                case_id=case_id,
                source_id=snap.report_id,
                category=provenance_category,
                expected_parent=("delivery_id", delivery_id),
            )
        except SnapshotIntegrityError as exc:
            if error_cls is SnapshotIntegrityError:
                raise
            raise error_cls(str(exc)) from exc
        validated.append(snap)

    # Sort deterministically by (reported_on, report_id) purely for canonical presentation;
    # selection below depends strictly on `max(reported_on)` and payload equivalence.
    ordered = tuple(sorted(validated, key=lambda s: (s.reported_on, s.report_id)))
    all_ids = tuple(s.report_id for s in ordered)

    if not ordered:
        return OutcomeSeriesSelection(
            delivery_id=delivery_id,
            stage=stage,
            event=event,
            settlement_status="missing",
            selected=None,
            selected_report_ids=(),
            selected_count=None,
            selected_reported_on=None,
            selected_settles_on=None,
            measurement_definition=None,
            partial_window_period=None,
            has_conflict=False,
            conflicting_snapshots=(),
            rejected_alternatives=(),
            all_visible_report_ids=(),
            reasons=("missing_outcome_report",),
        )

    latest_date = max(s.reported_on for s in ordered)
    earlier = [s for s in ordered if s.reported_on < latest_date]
    latest_group = [s for s in ordered if s.reported_on == latest_date]

    rejected: list[RejectedSnapshot] = [
        RejectedSnapshot(
            report_id=s.report_id,
            delivery_id=delivery_id,
            category=provenance_category,
            reported_on=s.reported_on,
            reason="superseded_by_later_revision",
            event_or_metric=s.event,
            count_or_numerator=s.count,
            settles_on=s.settles_on,
            measurement_definition=s.measurement_definition,
        )
        for s in earlier
    ]

    reasons: list[str] = []
    if earlier:
        reasons.append(f"superseded_earlier_revisions:{len(earlier)}")

    # Bug fix (Phase 3 Step 2 Review #2): Check BOTH measured payload (count, settles_on)
    # AND measurement_definition compatibility on latest_date. Same-count duplicates with
    # incompatible populations/windows (e.g. "full cohort" vs "partial window first two hours")
    # must conflict and withhold the result while preserving both snapshots.
    distinct_payloads = {(s.count, s.settles_on) for s in latest_group}
    def_incompat = classify_definition_incompatibility([s.measurement_definition for s in latest_group])
    if len(distinct_payloads) > 1 or def_incompat is not None:
        reasons.append("conflicting_same_date_revisions")
        if def_incompat is not None:
            reasons.append(def_incompat)
        return OutcomeSeriesSelection(
            delivery_id=delivery_id,
            stage=stage,
            event=event,
            settlement_status="conflict",
            selected=None,
            selected_report_ids=(),
            selected_count=None,
            selected_reported_on=latest_date,
            selected_settles_on=None,
            measurement_definition=None,
            partial_window_period=None,
            has_conflict=True,
            conflicting_snapshots=tuple(latest_group),
            rejected_alternatives=tuple(rejected),
            all_visible_report_ids=all_ids,
            reasons=tuple(reasons),
        )

    # Equivalent same-date duplicates coalesce while retaining all supporting report IDs.
    chosen = latest_group[0]
    selected_ids = tuple(s.report_id for s in latest_group)
    if len(latest_group) > 1:
        reasons.append(f"equivalent_same_date_duplicates_coalesced:{len(latest_group)}")

    # Pick deterministic non-empty definition if any equivalent duplicate provides one.
    defs = [s.measurement_definition for s in latest_group if s.measurement_definition]
    chosen_def = defs[0] if defs else chosen.measurement_definition
    if len(set(defs)) > 1:
        reasons.append("same_date_duplicate_definition_text_differs")

    # Classify settlement state: null is ALWAYS pending (never inferred settled by date).
    partial_clause = _extract_partial_window_clause(chosen_def)
    if chosen.count is None:
        status = "pending"
        reasons.append("pending_outcome_count_null")
        if chosen.settles_on is not None and chosen.settles_on <= as_of:
            reasons.append("expected_settlement_date_passed_without_count")
        if any(e.count is not None for e in earlier):
            reasons.append("newer_pending_superseded_earlier_settled")
    elif partial_clause is not None:
        status = "partial_window"
        reasons.append("partial_window_measurement_definition")
    else:
        status = "confirmed"
        if earlier:
            reasons.append("reconciled_latest_snapshot")

    return OutcomeSeriesSelection(
        delivery_id=delivery_id,
        stage=stage,
        event=event,
        settlement_status=status,
        selected=chosen,
        selected_report_ids=selected_ids,
        selected_count=chosen.count,
        selected_reported_on=chosen.reported_on,
        selected_settles_on=chosen.settles_on,
        measurement_definition=chosen_def,
        partial_window_period=partial_clause,
        has_conflict=False,
        conflicting_snapshots=(),
        rejected_alternatives=tuple(rejected),
        all_visible_report_ids=all_ids,
        reasons=tuple(reasons),
    )


def select_secondary_series(
    snapshots: Sequence[SecondarySnapshot],
    *,
    case_id: str,
    delivery_id: str,
    metric: str,
    window_days: int,
    as_of: date,
    provenance: CaseProvenanceIndex,
    provenance_category: str = "secondary_report",
    error_cls: type[Exception] = SnapshotIntegrityError,
) -> SecondarySeriesSelection:
    """Select the authoritative visible snapshot for one `(delivery_id, metric, window_days)` series."""
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days <= 0:
        raise error_cls(
            f"case={case_id} delivery={delivery_id} metric={metric!r}: "
            f"invalid window_days={window_days!r} (expected positive int)."
        )

    validated: list[SecondarySnapshot] = []
    for snap in snapshots:
        if snap.delivery_id != delivery_id:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"parent delivery_id mismatch (expected={delivery_id!r}, actual={snap.delivery_id!r})."
            )
        if snap.metric != metric or snap.window_days != window_days:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"series key mismatch (expected=({metric!r}, {window_days}), actual=({snap.metric!r}, {snap.window_days}))."
            )
        if snap.reported_on > as_of:
            raise error_cls(
                f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                f"late {provenance_category} (reported_on={snap.reported_on} > as_of={as_of})."
            )
        try:
            num = _require_non_neg_int_or_none(
                snap.numerator,
                case_id=case_id,
                delivery_id=delivery_id,
                report_id=snap.report_id,
                field_name="numerator",
            )
            den = _require_non_neg_int_or_none(
                snap.denominator,
                case_id=case_id,
                delivery_id=delivery_id,
                report_id=snap.report_id,
                field_name="denominator",
            )
            if num is not None and den is not None and num > den:
                raise error_cls(
                    f"case={case_id} delivery={delivery_id} report={snap.report_id}: "
                    f"impossible secondary ratio numerator={num} > denominator={den}."
                )
            _verify_provenance_link(
                provenance,
                case_id=case_id,
                source_id=snap.report_id,
                category=provenance_category,
                expected_parent=("delivery_id", delivery_id),
            )
        except SnapshotIntegrityError as exc:
            if error_cls is SnapshotIntegrityError:
                raise
            raise error_cls(str(exc)) from exc
        validated.append(snap)

    ordered = tuple(sorted(validated, key=lambda s: (s.reported_on, s.report_id)))
    all_ids = tuple(s.report_id for s in ordered)

    if not ordered:
        return SecondarySeriesSelection(
            delivery_id=delivery_id,
            metric=metric,
            window_days=window_days,
            settlement_status="missing",
            selected=None,
            selected_report_ids=(),
            selected_numerator=None,
            selected_denominator=None,
            selected_reported_on=None,
            selected_settles_on=None,
            has_conflict=False,
            conflicting_snapshots=(),
            rejected_alternatives=(),
            all_visible_report_ids=(),
            reasons=("missing_secondary_report",),
        )

    latest_date = max(s.reported_on for s in ordered)
    earlier = [s for s in ordered if s.reported_on < latest_date]
    latest_group = [s for s in ordered if s.reported_on == latest_date]

    rejected: list[RejectedSnapshot] = [
        RejectedSnapshot(
            report_id=s.report_id,
            delivery_id=delivery_id,
            category=provenance_category,
            reported_on=s.reported_on,
            reason="superseded_by_later_revision",
            event_or_metric=s.metric,
            window_days=s.window_days,
            count_or_numerator=s.numerator,
            denominator=s.denominator,
            settles_on=s.settles_on,
        )
        for s in earlier
    ]

    reasons: list[str] = []
    if earlier:
        reasons.append(f"superseded_earlier_revisions:{len(earlier)}")

    distinct_payloads = {(s.numerator, s.denominator, s.settles_on) for s in latest_group}
    if len(distinct_payloads) > 1:
        reasons.append("conflicting_same_date_revisions")
        return SecondarySeriesSelection(
            delivery_id=delivery_id,
            metric=metric,
            window_days=window_days,
            settlement_status="conflict",
            selected=None,
            selected_report_ids=(),
            selected_numerator=None,
            selected_denominator=None,
            selected_reported_on=latest_date,
            selected_settles_on=None,
            has_conflict=True,
            conflicting_snapshots=tuple(latest_group),
            rejected_alternatives=tuple(rejected),
            all_visible_report_ids=all_ids,
            reasons=tuple(reasons),
        )

    chosen = latest_group[0]
    selected_ids = tuple(s.report_id for s in latest_group)
    if len(latest_group) > 1:
        reasons.append(f"equivalent_same_date_duplicates_coalesced:{len(latest_group)}")

    # A newer visible pending snapshot (numerator is None, even with a known denominator)
    # remains pending and MUST NOT fall back to an earlier settled revision (e.g. case_189).
    if chosen.numerator is None:
        status = "pending"
        reasons.append("pending_secondary_numerator_null")
        if chosen.settles_on is not None and chosen.settles_on <= as_of:
            reasons.append("expected_settlement_date_passed_without_numerator")
        if any(e.numerator is not None for e in earlier):
            reasons.append("newer_pending_superseded_earlier_settled")
    elif chosen.denominator is None:
        status = "pending"
        reasons.append("pending_secondary_denominator_null")
    else:
        status = "confirmed"
        if earlier:
            reasons.append("reconciled_latest_snapshot")

    return SecondarySeriesSelection(
        delivery_id=delivery_id,
        metric=metric,
        window_days=window_days,
        settlement_status=status,
        selected=chosen,
        selected_report_ids=selected_ids,
        selected_numerator=chosen.numerator,
        selected_denominator=chosen.denominator,
        selected_reported_on=chosen.reported_on,
        selected_settles_on=chosen.settles_on,
        has_conflict=False,
        conflicting_snapshots=(),
        rejected_alternatives=tuple(rejected),
        all_visible_report_ids=all_ids,
        reasons=tuple(reasons),
    )


def _validate_client_bundle(case: CaseEvidence, bundle: ClientDeliveryBundle) -> None:
    """Validate ownership, parent keys, campaign, ad_source, cutoff, and provenance for one delivery."""
    req = case.request
    d = bundle.delivery
    sc = bundle.scope
    ad = bundle.ad

    if sc.is_peer or sc.case_id != case.case_id:
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id} scope={sc.scope_id}: "
            f"foreign or peer scope in client deliveries (scope.case_id={sc.case_id!r}, is_peer={sc.is_peer})."
        )
    if d.scope_id != sc.scope_id:
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id}: "
            f"delivery.scope_id={d.scope_id!r} != bundle.scope.scope_id={sc.scope_id!r}."
        )
    if d.ad_id != ad.ad_id:
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id}: "
            f"delivery.ad_id={d.ad_id!r} != bundle.ad.ad_id={ad.ad_id!r}."
        )
    if ad.campaign_id != req.campaign_id:
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id} ad={ad.ad_id}: "
            f"campaign mismatch (expected={req.campaign_id!r}, actual={ad.campaign_id!r})."
        )
    if ad.ad_source != "campaign":
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id} ad={ad.ad_id}: "
            f"expected ad_source='campaign' in client delivery, got {ad.ad_source!r}."
        )
    if d.delivery_date > case.as_of:
        raise SnapshotIntegrityError(
            f"case={case.case_id} delivery={d.delivery_id}: "
            f"late delivery (delivery_date={d.delivery_date} > as_of={case.as_of})."
        )

    _verify_provenance_link(
        case.provenance,
        case_id=case.case_id,
        source_id=sc.scope_id,
        category="scope",
        expected_parent=("case_id", case.case_id),
    )
    _verify_provenance_link(
        case.provenance,
        case_id=case.case_id,
        source_id=ad.ad_id,
        category="ad",
        expected_parent=("case_id", case.case_id),
    )
    _verify_provenance_link(
        case.provenance,
        case_id=case.case_id,
        source_id=d.delivery_id,
        category="delivery",
        expected_parent=("scope_id", sc.scope_id),
    )


def resolve_secondary_window(
    sec_window_sels: Sequence[SecondarySeriesSelection],
    *,
    delivery_id: str,
    secondary_metric: str,
    metric_window_days: int | None,
    metric_window_evidence: str | None,
    as_of: date,
    provenance_category: str = "secondary_report",
) -> tuple[
    SecondarySeriesSelection | None,
    SecondarySeriesSelection | None,
    str | None,
    bool,
    list[RejectedSnapshot],
    list[str],
]:
    """Resolve requested secondary window without longest-window defaults or unverified shorter horizons."""
    reasons: list[str] = []
    rejected_windows: list[RejectedSnapshot] = []

    if len(sec_window_sels) == 0:
        reasons.append("missing_requested_secondary")
        return None, None, None, False, rejected_windows, reasons

    if len(sec_window_sels) == 1:
        only_w = sec_window_sels[0]
        # Bug fix (Phase 3 Step 2 Review #3): validate requested metric horizon even when
        # only one window exists; a 3d observation for a 7d metric must not become a full-window result.
        if metric_window_days is None or only_w.window_days == metric_window_days:
            ev = metric_window_evidence if metric_window_days is not None else f"unique_visible_window:{only_w.window_days}d"
            return only_w, None, ev, False, rejected_windows, reasons
        if only_w.window_days < metric_window_days:
            reasons.append(f"shorter_window_observation_only:{only_w.window_days}d_requested_{metric_window_days}d")
            ev = f"shorter_observation_than_requested_horizon:{only_w.window_days}d_lt_{metric_window_days}d"
            return None, only_w, ev, False, rejected_windows, reasons
        reasons.append(f"window_horizon_mismatch:{only_w.window_days}d_requested_{metric_window_days}d")
        for rep_id in only_w.all_visible_report_ids:
            rejected_windows.append(
                RejectedSnapshot(
                    report_id=rep_id,
                    delivery_id=delivery_id,
                    category=provenance_category,
                    reported_on=only_w.selected_reported_on or as_of,
                    reason="window_mismatch_with_requested_metric",
                    event_or_metric=secondary_metric,
                    window_days=only_w.window_days,
                    count_or_numerator=only_w.selected_numerator,
                    denominator=only_w.selected_denominator,
                    settles_on=only_w.selected_settles_on,
                )
            )
        return None, None, None, False, rejected_windows, reasons

    # Multiple distinct windows exist: resolve ONLY if metric name explicitly names one exact horizon.
    matching = [w for w in sec_window_sels if metric_window_days is not None and w.window_days == metric_window_days]
    if len(matching) == 1:
        selected_sec = matching[0]
        reasons.append(f"resolved_multi_window_via_metric_name:{selected_sec.window_days}d")
        for other_w in sec_window_sels:
            if other_w.window_days == selected_sec.window_days:
                continue
            for rep_id in other_w.all_visible_report_ids:
                rejected_windows.append(
                    RejectedSnapshot(
                        report_id=rep_id,
                        delivery_id=delivery_id,
                        category=provenance_category,
                        reported_on=other_w.selected_reported_on or as_of,
                        reason="window_mismatch_with_requested_metric",
                        event_or_metric=secondary_metric,
                        window_days=other_w.window_days,
                        count_or_numerator=other_w.selected_numerator,
                        denominator=other_w.selected_denominator,
                        settles_on=other_w.selected_settles_on,
                    )
                )
        return selected_sec, None, metric_window_evidence, False, rejected_windows, reasons

    shorter_obs = None
    if metric_window_days is not None:
        shorter_candidates = [w for w in sec_window_sels if w.window_days < metric_window_days]
        if len(shorter_candidates) == 1:
            shorter_obs = shorter_candidates[0]
    reasons.append(f"ambiguous_secondary_windows:{[w.window_days for w in sec_window_sels]}")
    return None, shorter_obs, None, True, rejected_windows, reasons


def select_snapshots(case: CaseEvidence) -> CaseSnapshotSelection:
    """Select authoritative visible snapshots and lineage for every client delivery in `case`.

    Public entry point for `code/policy/snapshots.py`. Pure and deterministic:
    reordering input bundles or snapshots produces identical `CaseSnapshotSelection`.
    """
    req = case.request
    if case.case_id != req.case_id or case.as_of != req.as_of:
        raise SnapshotIntegrityError(
            f"CaseEvidence header mismatch: case_id=({case.case_id!r} vs {req.case_id!r}), "
            f"as_of=({case.as_of} vs {req.as_of})."
        )

    # Validate client_scopes ownership so foreign or peer scopes cannot sneak into empty_scope_ids.
    client_scope_ids: set[str] = set()
    for sc in case.client_scopes:
        if sc.is_peer or sc.case_id != case.case_id:
            raise SnapshotIntegrityError(
                f"case={case.case_id} scope={sc.scope_id}: foreign or peer scope inside CaseEvidence.client_scopes."
            )
        _verify_provenance_link(
            case.provenance,
            case_id=case.case_id,
            source_id=sc.scope_id,
            category="scope",
            expected_parent=("case_id", case.case_id),
        )
        client_scope_ids.add(sc.scope_id)

    seen_delivery_ids: set[str] = set()
    ordered_bundles = sorted(
        case.deliveries,
        key=lambda b: (b.scope.scope_id, b.ad.ad_id, b.delivery.delivery_date, b.delivery.delivery_id),
    )

    delivery_selections: list[DeliverySnapshotSelection] = []
    metric_window_days, metric_window_evidence = _extract_metric_declared_window_days(req.secondary_metric)

    for bundle in ordered_bundles:
        did = bundle.delivery.delivery_id
        if did in seen_delivery_ids:
            raise SnapshotIntegrityError(
                f"case={case.case_id} delivery={did}: duplicate delivery_id in CaseEvidence.deliveries."
            )
        seen_delivery_ids.add(did)
        _validate_client_bundle(case, bundle)

        # 1. Qualifying outcome series (stage='outcome', event=request.success_event)
        qual_sel = select_outcome_series(
            bundle.qualifying_outcome_history,
            case_id=case.case_id,
            delivery_id=did,
            stage="outcome",
            event=req.success_event,
            as_of=case.as_of,
            provenance=case.provenance,
        )

        # 2. Funnel outcome series preserved separately (never substituted for qualifying outcome)
        funnel_sels: list[OutcomeSeriesSelection] = []
        for funnel_event, f_snaps in sorted(bundle.funnel_outcome_histories, key=lambda kv: kv[0]):
            funnel_sels.append(
                select_outcome_series(
                    f_snaps,
                    case_id=case.case_id,
                    delivery_id=did,
                    stage="funnel",
                    event=funnel_event,
                    as_of=case.as_of,
                    provenance=case.provenance,
                )
            )

        # 3. Non-matching outcome events preserved explicitly as rejected records
        excluded_other_outcomes: list[RejectedSnapshot] = []
        for other_event, o_snaps in sorted(bundle.other_outcome_histories, key=lambda kv: kv[0]):
            for snap in sorted(o_snaps, key=lambda s: (s.reported_on, s.report_id)):
                if snap.reported_on > case.as_of:
                    raise SnapshotIntegrityError(
                        f"case={case.case_id} delivery={did} report={snap.report_id}: "
                        f"late other outcome_report (reported_on={snap.reported_on} > as_of={case.as_of})."
                    )
                _verify_provenance_link(
                    case.provenance,
                    case_id=case.case_id,
                    source_id=snap.report_id,
                    category="outcome_report",
                    expected_parent=("delivery_id", did),
                )
                excluded_other_outcomes.append(
                    RejectedSnapshot(
                        report_id=snap.report_id,
                        delivery_id=did,
                        category="outcome_report",
                        reported_on=snap.reported_on,
                        reason="non_matching_outcome_event",
                        event_or_metric=other_event,
                        count_or_numerator=snap.count,
                        settles_on=snap.settles_on,
                        measurement_definition=snap.measurement_definition,
                    )
                )

        # 4. Requested secondary series grouped strictly by (metric, window_days)
        sec_window_sels: list[SecondarySeriesSelection] = []
        for win_days, s_snaps in sorted(bundle.requested_secondary_histories, key=lambda kv: kv[0]):
            sec_window_sels.append(
                select_secondary_series(
                    s_snaps,
                    case_id=case.case_id,
                    delivery_id=did,
                    metric=req.secondary_metric,
                    window_days=win_days,
                    as_of=case.as_of,
                    provenance=case.provenance,
                )
            )

        # Resolve window without ever defaulting to the longest window or accepting a wrong horizon.
        (
            selected_sec,
            shorter_obs,
            window_evidence,
            has_window_ambiguity,
            rejected_sec_windows,
            delivery_reasons,
        ) = resolve_secondary_window(
            sec_window_sels,
            delivery_id=did,
            secondary_metric=req.secondary_metric,
            metric_window_days=metric_window_days,
            metric_window_evidence=metric_window_evidence,
            as_of=case.as_of,
        )

        # 5. Off-metric secondary reports preserved explicitly as excluded alternatives
        excluded_off_metric: list[RejectedSnapshot] = []
        for (other_metric, other_win), s_snaps in sorted(
            bundle.other_secondary_histories, key=lambda kv: (kv[0][0], kv[0][1])
        ):
            for snap in sorted(s_snaps, key=lambda s: (s.reported_on, s.report_id)):
                if snap.reported_on > case.as_of:
                    raise SnapshotIntegrityError(
                        f"case={case.case_id} delivery={did} report={snap.report_id}: "
                        f"late off-metric secondary_report (reported_on={snap.reported_on} > as_of={case.as_of})."
                    )
                _verify_provenance_link(
                    case.provenance,
                    case_id=case.case_id,
                    source_id=snap.report_id,
                    category="secondary_report",
                    expected_parent=("delivery_id", did),
                )
                excluded_off_metric.append(
                    RejectedSnapshot(
                        report_id=snap.report_id,
                        delivery_id=did,
                        category="secondary_report",
                        reported_on=snap.reported_on,
                        reason="off_metric_secondary",
                        event_or_metric=other_metric,
                        window_days=other_win,
                        count_or_numerator=snap.numerator,
                        denominator=snap.denominator,
                        settles_on=snap.settles_on,
                    )
                )

        if excluded_off_metric:
            delivery_reasons.append(f"excluded_off_metric_secondaries:{len(excluded_off_metric)}")

        delivery_selections.append(
            DeliverySnapshotSelection(
                case_id=case.case_id,
                delivery_id=did,
                scope_id=bundle.scope.scope_id,
                ad_id=bundle.ad.ad_id,
                delivery_date=bundle.delivery.delivery_date,
                qualifying_outcome=qual_sel,
                funnel_outcomes=tuple(funnel_sels),
                excluded_other_outcomes=tuple(excluded_other_outcomes),
                secondary_window_series=tuple(sec_window_sels),
                selected_secondary=selected_sec,
                secondary_window_resolution_evidence=window_evidence,
                has_secondary_window_ambiguity=has_window_ambiguity,
                rejected_secondary_windows=tuple(rejected_sec_windows),
                excluded_off_metric_secondaries=tuple(excluded_off_metric),
                reasons=tuple(delivery_reasons),
                shorter_window_observation=shorter_obs,
            )
        )

    deliv_tuple = tuple(delivery_selections)
    return CaseSnapshotSelection(
        case_id=case.case_id,
        as_of=case.as_of,
        success_event=req.success_event,
        secondary_metric=req.secondary_metric,
        deliveries=deliv_tuple,
        by_delivery_id=tuple(sorted(((d.delivery_id, d) for d in deliv_tuple), key=lambda kv: kv[0])),
        empty_scope_ids=tuple(sorted(sid for sid in case.empty_scope_ids if sid in client_scope_ids)),
    )
