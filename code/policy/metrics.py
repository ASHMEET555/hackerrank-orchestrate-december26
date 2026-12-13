"""Pure exact historical performance arithmetic at delivery and placement grain.

Purpose:
    Transform a `CaseEvidence` object (via `policy.snapshots.select_snapshots`)
    into typed, traceable historical performance facts at both:
      - Delivery grain (`DeliveryPerformance`), one per visible client delivery;
      - Placement grain (`PlacementPerformance`), keyed by `(case_id, ad_id, scope_id)`.

Inputs:
    `case: CaseEvidence` (and optionally a precomputed `CaseSnapshotSelection`).
    Pure Python standard library (`Decimal`, `Fraction`); zero I/O, zero float
    comparisons, zero model calls, zero reference-answer lookups.

Outputs:
    `CasePerformanceReport`: immutable delivery-level and placement-level facts,
    empty-scope diagnostics, preserved request/limit context (for Phase 4), and
    complete supporting/rejected source ID lineage.

Important invariants:
    - Exact arithmetic: monetary amounts stay `Decimal`, counts stay `int`, and
      ratios stay `Fraction`. Rounding (`ROUND_HALF_EVEN` to 2 decimals for USD
      and percent; exact integer for counts) is applied ONLY at formatted output.
    - Secondary limit comparisons (`<=` or `>=`) ALWAYS compare the unrounded
      `Fraction(100 * numerator, denominator)` against `Fraction(limit_pct)` so
      display rounding never flips a boundary decision.
    - Spend is summed ONCE per distinct `delivery_id` within each view; equal
      dollar amounts on two distinct deliveries both count.
    - Multi-delivery placement aggregation sums raw operands before division
      (never averaging percentages) and requires complete compatible coverage
      (never dividing full spend by a settled subset of outcomes).
    - Emits ONLY the field guide's historical statuses (`confirmed`, `pending`,
      `unavailable`, `partial_window`); `projected` is NEVER emitted here.
    - Null is unknown; zero is measured. Zero outcomes -> `cost_per_outcome`
      unavailable, `max_confirmed_outcomes` confirmed `0`, `net_value` confirmed
      `-spend` (when `outcome_value_usd` is supported). `0/N` (`N>0`) -> `0.00%`.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from fractions import Fraction
from typing import Sequence

from context.case import CaseEvidence, ClientDeliveryBundle, LimitGroup
from load.models import AdLimitRecord, ProvenanceResolutionError, ScopeRecord

from .snapshots import (
    CaseSnapshotSelection,
    DeliverySnapshotSelection,
    RejectedSnapshot,
    SnapshotIntegrityError,
    classify_definition_incompatibility,
    select_snapshots,
)

SUPPORTED_OBJECTIVES = frozenset({"cost_per_outcome", "max_confirmed_outcomes", "net_value"})
SUPPORTED_SECONDARY_OPERATORS = frozenset({"<=", ">="})
VALID_HISTORICAL_STATUSES = frozenset({"confirmed", "pending", "unavailable", "partial_window"})
_TWO_PLACES = Decimal("0.01")


class MetricValidationError(ValueError):
    """Raised on unsupported objective/operator, non-finite numeric input, or invalid operands."""


def validate_finite_decimal(value: object, *, context: str, allow_negative: bool = False) -> Decimal:
    """Validate an exact finite `Decimal` (rejecting bools, floats, NaN, and Infinity)."""
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise MetricValidationError(f"{context}: expected exact Decimal, got {type(value).__name__} ({value!r}).")
    if not value.is_finite():
        raise MetricValidationError(f"{context}: non-finite Decimal {value!r}.")
    if not allow_negative and value < Decimal("0"):
        raise MetricValidationError(f"{context}: negative amount {value} not allowed.")
    return value


def fraction_to_worked_decimal(value: Fraction, *, places: int = 2) -> Decimal:
    """Format an exact `Fraction` to a `Decimal` using exact ties-to-even (`ROUND_HALF_EVEN`).

    Computes the rounded integer at scale `10**places` directly in exact rational
    arithmetic (`Fraction`), avoiding any intermediate binary float or truncated
    `Decimal` division precision artifacts (e.g. `82/16 -> 5.12`, `79/8 -> 9.88`,
    `100/32 -> 3.12`).
    """
    if places < 0:
        raise MetricValidationError(f"Decimal places must be non-negative, got {places}.")
    scale = 10**places
    scaled = value * scale
    # Python's `round(Fraction)` implements exact IEEE-754 ties-to-even (banker's rounding)!
    rounded_int = round(scaled)
    quant = Decimal(1).scaleb(-places)
    return (Decimal(rounded_int) * quant).quantize(quant, rounding=ROUND_HALF_EVEN)


def objective_unit(objective: str) -> str:
    """Return the canonical published unit for a supported request objective."""
    if objective == "cost_per_outcome":
        return "USD"
    if objective == "max_confirmed_outcomes":
        return "count"
    if objective == "net_value":
        return "USD"
    raise MetricValidationError(f"Unsupported request objective: {objective!r}.")


def evaluate_secondary_limit(
    exact_rate_pct: Fraction | None,
    *,
    operator: str,
    limit_pct: Decimal,
    status: str,
) -> bool | None:
    """Compare unrounded exact percentage points against `limit_pct` using inclusive `<=` or `>=`.

    Returns strictly `True`, `False`, or `None` when undecidable (non-confirmed
    status or `exact_rate_pct is None`). Never treats missing, pending, or
    partial evidence as a pass.
    """
    if operator not in SUPPORTED_SECONDARY_OPERATORS:
        raise MetricValidationError(
            f"Unsupported secondary_operator {operator!r}; expected one of {sorted(SUPPORTED_SECONDARY_OPERATORS)}."
        )
    validate_finite_decimal(limit_pct, context="secondary_limit_pct", allow_negative=False)

    if status != "confirmed" or exact_rate_pct is None:
        return None

    limit_frac = Fraction(limit_pct)
    if operator == "<=":
        return exact_rate_pct <= limit_frac
    return exact_rate_pct >= limit_frac


@dataclass(frozen=True)
class PrimaryMetricResult:
    """Exact historical primary-metric evaluation for one delivery, placement, or arm."""

    name: str
    unit: str
    status: str  # confirmed | pending | unavailable | partial_window
    exact_value: Fraction | None
    formatted_value: Decimal | None
    spend_usd: Decimal
    qualifying_outcomes: int | None
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    event: str
    selected_report_ids: tuple[str, ...]
    selected_reported_dates: tuple[date, ...]
    settles_on_dates: tuple[date, ...]
    measurement_definitions: tuple[str, ...]
    covered_period: str | None
    delivery_count: int
    settled_delivery_count: int
    pending_delivery_count: int
    unavailable_delivery_count: int
    rejected_report_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class SecondaryMetricResult:
    """Exact historical secondary-guardrail evaluation for one delivery, placement, or arm."""

    name: str
    unit: str  # "percent"
    status: str  # confirmed | pending | unavailable | partial_window
    exact_value: Fraction | None
    formatted_value: Decimal | None
    operator: str
    limit_pct: Decimal
    meets_limit: bool | None
    numerator: int | None
    denominator: int | None
    window_days: int | None
    selected_report_ids: tuple[str, ...]
    selected_reported_dates: tuple[date, ...]
    settles_on_dates: tuple[date, ...]
    window_resolution_evidence: tuple[str, ...]
    delivery_count: int
    settled_delivery_count: int
    pending_delivery_count: int
    unavailable_delivery_count: int
    rejected_report_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class FunnelMetricFact:
    """Preserved non-qualifying funnel count kept strictly separate from qualifying outcomes."""

    event: str
    status: str
    count: int | None
    selected_report_ids: tuple[str, ...]
    reported_on: date | None
    measurement_definition: str | None


@dataclass(frozen=True)
class DeliveryPerformance:
    """Complete historical performance record for one visible client delivery."""

    case_id: str
    delivery_id: str
    scope_id: str
    ad_id: str
    delivery_date: date
    scope_eligible: bool
    spend_usd: Decimal
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    primary: PrimaryMetricResult
    secondary: SecondaryMetricResult
    funnel_facts: tuple[FunnelMetricFact, ...]
    rejected_snapshots: tuple[RejectedSnapshot, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlacementPerformance:
    """Complete historical performance record keyed by `(case_id, ad_id, scope_id)`.

    Aggregates multiple deliveries in the same `(ad_id, scope_id)` ONLY when
    compatible, summing raw spend and raw counts once per distinct delivery
    before division. Preserves scope eligibility and ad-limit inputs separately
    from measured performance.
    """

    case_id: str
    ad_id: str
    scope_id: str
    scope: ScopeRecord
    scope_eligible: bool
    scope_max_spend_usd: Decimal | None
    delivery_ids: tuple[str, ...]
    delivery_dates: tuple[date, ...]
    member_deliveries: tuple[DeliveryPerformance, ...]
    total_spend_usd: Decimal
    primary: PrimaryMetricResult
    secondary: SecondaryMetricResult
    active_limits: tuple[AdLimitRecord, ...]
    announced_future_limits: tuple[AdLimitRecord, ...]
    supporting_source_ids: tuple[str, ...]
    rejected_report_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class EmptyScopeDiagnostic:
    """Diagnostic record for a client scope that has zero visible deliveries by `as_of`."""

    case_id: str
    scope_id: str
    scope_eligible: bool
    max_spend_usd: Decimal | None
    reason: str


@dataclass(frozen=True)
class CasePerformanceReport:
    """Complete immutable Phase 3 historical performance report for one marketing request."""

    case_id: str
    campaign_id: str
    as_of: date
    objective: str
    success_event: str
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: Decimal
    request_budget_usd: Decimal
    deliveries: tuple[DeliveryPerformance, ...]
    placements: tuple[PlacementPerformance, ...]
    empty_scopes: tuple[EmptyScopeDiagnostic, ...]
    total_client_spend_usd: Decimal
    snapshot_selection: CaseSnapshotSelection
    unresolved_clauses: tuple[str, ...]

    def get_delivery(self, delivery_id: str) -> DeliveryPerformance:
        for d in self.deliveries:
            if d.delivery_id == delivery_id:
                return d
        raise KeyError(f"Delivery {delivery_id!r} not in CasePerformanceReport for {self.case_id!r}.")

    def get_placement(self, ad_id: str, scope_id: str) -> PlacementPerformance:
        for p in self.placements:
            if p.ad_id == ad_id and p.scope_id == scope_id:
                return p
        raise KeyError(f"Placement ({ad_id!r}, {scope_id!r}) not in CasePerformanceReport for {self.case_id!r}.")


def compute_primary_from_operands(
    *,
    objective: str,
    event: str,
    spend_usd: Decimal,
    qualifying_outcomes: int | None,
    outcome_value_usd: Decimal | None,
    incentive_cost_usd: Decimal | None,
    source_status: str,
    selected_report_ids: tuple[str, ...],
    selected_reported_dates: tuple[date, ...],
    settles_on_dates: tuple[date, ...],
    measurement_definitions: tuple[str, ...],
    covered_period: str | None,
    delivery_count: int,
    settled_delivery_count: int,
    pending_delivery_count: int,
    unavailable_delivery_count: int,
    rejected_report_ids: tuple[str, ...],
    base_reasons: Sequence[str],
    context: str,
) -> PrimaryMetricResult:
    """Compute exact primary metric value, formatted output, and historical status from raw operands."""
    if objective not in SUPPORTED_OBJECTIVES:
        raise MetricValidationError(
            f"{context}: unsupported objective {objective!r}; expected one of {sorted(SUPPORTED_OBJECTIVES)}."
        )
    validate_finite_decimal(spend_usd, context=f"{context}.spend_usd", allow_negative=False)
    if outcome_value_usd is not None:
        validate_finite_decimal(outcome_value_usd, context=f"{context}.outcome_value_usd", allow_negative=False)
    if incentive_cost_usd is not None:
        validate_finite_decimal(incentive_cost_usd, context=f"{context}.incentive_cost_usd", allow_negative=False)

    unit = objective_unit(objective)
    reasons = list(base_reasons)

    # Non-confirmed statuses never produce a confirmed numeric value.
    if source_status != "confirmed" or qualifying_outcomes is None:
        mapped_status = source_status if source_status in VALID_HISTORICAL_STATUSES else "unavailable"
        return PrimaryMetricResult(
            name=objective,
            unit=unit,
            status=mapped_status,
            exact_value=None,
            formatted_value=None,
            spend_usd=spend_usd,
            qualifying_outcomes=qualifying_outcomes,
            outcome_value_usd=outcome_value_usd,
            incentive_cost_usd=incentive_cost_usd,
            event=event,
            selected_report_ids=selected_report_ids,
            selected_reported_dates=selected_reported_dates,
            settles_on_dates=settles_on_dates,
            measurement_definitions=measurement_definitions,
            covered_period=covered_period,
            delivery_count=delivery_count,
            settled_delivery_count=settled_delivery_count,
            pending_delivery_count=pending_delivery_count,
            unavailable_delivery_count=unavailable_delivery_count,
            rejected_report_ids=rejected_report_ids,
            reasons=tuple(reasons),
        )

    if isinstance(qualifying_outcomes, bool) or not isinstance(qualifying_outcomes, int) or qualifying_outcomes < 0:
        raise MetricValidationError(
            f"{context}: invalid qualifying_outcomes={qualifying_outcomes!r}."
        )

    if objective == "cost_per_outcome":
        if qualifying_outcomes == 0:
            # Zero outcomes make cost/outcome undefined -> unavailable (preserve spend & count=0).
            reasons.append("zero_qualifying_outcomes_division_undefined")
            return PrimaryMetricResult(
                name=objective,
                unit=unit,
                status="unavailable",
                exact_value=None,
                formatted_value=None,
                spend_usd=spend_usd,
                qualifying_outcomes=0,
                outcome_value_usd=outcome_value_usd,
                incentive_cost_usd=incentive_cost_usd,
                event=event,
                selected_report_ids=selected_report_ids,
                selected_reported_dates=selected_reported_dates,
                settles_on_dates=settles_on_dates,
                measurement_definitions=measurement_definitions,
                covered_period=covered_period,
                delivery_count=delivery_count,
                settled_delivery_count=settled_delivery_count,
                pending_delivery_count=pending_delivery_count,
                unavailable_delivery_count=unavailable_delivery_count,
                rejected_report_ids=rejected_report_ids,
                reasons=tuple(reasons),
            )
        exact = Fraction(spend_usd) / Fraction(qualifying_outcomes)
        formatted = fraction_to_worked_decimal(exact, places=2)
    elif objective == "max_confirmed_outcomes":
        exact = Fraction(qualifying_outcomes, 1)
        formatted = Decimal(qualifying_outcomes)
    else:  # net_value
        if outcome_value_usd is None:
            # Phase 3 never invents unit value or defaults missing value to 0;
            # Phase 4 owns signed terms from briefs/contracts.
            reasons.append("missing_outcome_value_usd")
            return PrimaryMetricResult(
                name=objective,
                unit=unit,
                status="unavailable",
                exact_value=None,
                formatted_value=None,
                spend_usd=spend_usd,
                qualifying_outcomes=qualifying_outcomes,
                outcome_value_usd=None,
                incentive_cost_usd=incentive_cost_usd,
                event=event,
                selected_report_ids=selected_report_ids,
                selected_reported_dates=selected_reported_dates,
                settles_on_dates=settles_on_dates,
                measurement_definitions=measurement_definitions,
                covered_period=covered_period,
                delivery_count=delivery_count,
                settled_delivery_count=settled_delivery_count,
                pending_delivery_count=pending_delivery_count,
                unavailable_delivery_count=unavailable_delivery_count,
                rejected_report_ids=rejected_report_ids,
                reasons=tuple(reasons),
            )
        exact = Fraction(qualifying_outcomes) * Fraction(outcome_value_usd) - Fraction(spend_usd)
        formatted = fraction_to_worked_decimal(exact, places=2)

    return PrimaryMetricResult(
        name=objective,
        unit=unit,
        status="confirmed",
        exact_value=exact,
        formatted_value=formatted,
        spend_usd=spend_usd,
        qualifying_outcomes=qualifying_outcomes,
        outcome_value_usd=outcome_value_usd,
        incentive_cost_usd=incentive_cost_usd,
        event=event,
        selected_report_ids=selected_report_ids,
        selected_reported_dates=selected_reported_dates,
        settles_on_dates=settles_on_dates,
        measurement_definitions=measurement_definitions,
        covered_period=covered_period,
        delivery_count=delivery_count,
        settled_delivery_count=settled_delivery_count,
        pending_delivery_count=pending_delivery_count,
        unavailable_delivery_count=unavailable_delivery_count,
        rejected_report_ids=rejected_report_ids,
        reasons=tuple(reasons),
    )


def compute_secondary_from_operands(
    *,
    metric_name: str,
    operator: str,
    limit_pct: Decimal,
    numerator: int | None,
    denominator: int | None,
    window_days: int | None,
    source_status: str,
    selected_report_ids: tuple[str, ...],
    selected_reported_dates: tuple[date, ...],
    settles_on_dates: tuple[date, ...],
    window_resolution_evidence: tuple[str, ...],
    delivery_count: int,
    settled_delivery_count: int,
    pending_delivery_count: int,
    unavailable_delivery_count: int,
    rejected_report_ids: tuple[str, ...],
    base_reasons: Sequence[str],
    context: str,
) -> SecondaryMetricResult:
    """Compute exact secondary percentage rate and unrounded limit evaluation from raw operands."""
    if operator not in SUPPORTED_SECONDARY_OPERATORS:
        raise MetricValidationError(
            f"{context}: unsupported secondary_operator {operator!r}."
        )
    validate_finite_decimal(limit_pct, context=f"{context}.secondary_limit_pct", allow_negative=False)
    reasons = list(base_reasons)

    if source_status != "confirmed" or numerator is None or denominator is None:
        mapped_status = source_status if source_status in VALID_HISTORICAL_STATUSES else "unavailable"
        return SecondaryMetricResult(
            name=metric_name,
            unit="percent",
            status=mapped_status,
            exact_value=None,
            formatted_value=None,
            operator=operator,
            limit_pct=limit_pct,
            meets_limit=None,
            numerator=numerator,
            denominator=denominator,
            window_days=window_days,
            selected_report_ids=selected_report_ids,
            selected_reported_dates=selected_reported_dates,
            settles_on_dates=settles_on_dates,
            window_resolution_evidence=window_resolution_evidence,
            delivery_count=delivery_count,
            settled_delivery_count=settled_delivery_count,
            pending_delivery_count=pending_delivery_count,
            unavailable_delivery_count=unavailable_delivery_count,
            rejected_report_ids=rejected_report_ids,
            reasons=tuple(reasons),
        )

    if isinstance(numerator, bool) or not isinstance(numerator, int) or numerator < 0:
        raise MetricValidationError(f"{context}: invalid secondary numerator={numerator!r}.")
    if isinstance(denominator, bool) or not isinstance(denominator, int) or denominator < 0:
        raise MetricValidationError(f"{context}: invalid secondary denominator={denominator!r}.")
    if numerator > denominator:
        raise MetricValidationError(
            f"{context}: impossible secondary counts numerator={numerator} > denominator={denominator}."
        )

    if denominator == 0:
        reasons.append("zero_secondary_denominator")
        return SecondaryMetricResult(
            name=metric_name,
            unit="percent",
            status="unavailable",
            exact_value=None,
            formatted_value=None,
            operator=operator,
            limit_pct=limit_pct,
            meets_limit=None,
            numerator=numerator,
            denominator=0,
            window_days=window_days,
            selected_report_ids=selected_report_ids,
            selected_reported_dates=selected_reported_dates,
            settles_on_dates=settles_on_dates,
            window_resolution_evidence=window_resolution_evidence,
            delivery_count=delivery_count,
            settled_delivery_count=settled_delivery_count,
            pending_delivery_count=pending_delivery_count,
            unavailable_delivery_count=unavailable_delivery_count,
            rejected_report_ids=rejected_report_ids,
            reasons=tuple(reasons),
        )

    # Exact percentage in percentage points: 100 * numerator / denominator.
    exact = Fraction(100 * numerator, denominator)
    formatted = fraction_to_worked_decimal(exact, places=2)
    meets = evaluate_secondary_limit(
        exact,
        operator=operator,
        limit_pct=limit_pct,
        status="confirmed",
    )

    return SecondaryMetricResult(
        name=metric_name,
        unit="percent",
        status="confirmed",
        exact_value=exact,
        formatted_value=formatted,
        operator=operator,
        limit_pct=limit_pct,
        meets_limit=meets,
        numerator=numerator,
        denominator=denominator,
        window_days=window_days,
        selected_report_ids=selected_report_ids,
        selected_reported_dates=selected_reported_dates,
        settles_on_dates=settles_on_dates,
        window_resolution_evidence=window_resolution_evidence,
        delivery_count=delivery_count,
        settled_delivery_count=settled_delivery_count,
        pending_delivery_count=pending_delivery_count,
        unavailable_delivery_count=unavailable_delivery_count,
        rejected_report_ids=rejected_report_ids,
        reasons=tuple(reasons),
    )


def aggregate_member_deliveries(
    members: Sequence[DeliveryPerformance],
    *,
    objective: str,
    event: str,
    outcome_value_usd: Decimal | None,
    incentive_cost_usd: Decimal | None,
    secondary_metric: str,
    secondary_operator: str,
    secondary_limit_pct: Decimal,
    context: str,
    pooling_allowed: bool = True,
    pooling_block_reasons: Sequence[str] = (),
) -> tuple[Decimal, PrimaryMetricResult, SecondaryMetricResult]:
    """Pool compatible disjoint deliveries by summing raw spend and raw counts before division.

    Guarantees:
        - Each distinct `delivery_id` contributes its `spend_usd` exactly once.
        - Rejects duplicate `delivery_id`s inside the same member group.
        - Never divides full spend by a settled subset of outcomes (full coverage
          required for confirmed pooled results).
        - Sums raw secondary numerators and denominators before dividing; never
          averages delivery percentages.
        - If `pooling_allowed` is False, returns exact `total_spend_usd` while
          withholding pooled metric values (`status="unavailable"`).
    """
    if not members:
        raise MetricValidationError(f"{context}: cannot aggregate empty delivery list.")

    seen_ids: set[str] = set()
    for m in members:
        if m.delivery_id in seen_ids:
            raise MetricValidationError(
                f"{context}: duplicate delivery_id {m.delivery_id!r} passed to aggregate_member_deliveries."
            )
        seen_ids.add(m.delivery_id)

    ordered = tuple(sorted(members, key=lambda m: (m.delivery_date, m.delivery_id)))
    total_spend = sum((m.spend_usd for m in ordered), Decimal("0"))
    n = len(ordered)

    # Collect primary coverage and provenance across members
    p_report_ids = tuple(sorted({rid for m in ordered for rid in m.primary.selected_report_ids}))
    p_dates = tuple(sorted({d for m in ordered for d in m.primary.selected_reported_dates}))
    p_settles = tuple(sorted({d for m in ordered for d in m.primary.settles_on_dates}))
    p_defs = tuple(sorted({d for m in ordered for d in m.primary.measurement_definitions}))
    p_rejected = tuple(sorted({rid for m in ordered for rid in m.primary.rejected_report_ids}))
    p_settled = sum(1 for m in ordered if m.primary.status == "confirmed" or (m.primary.qualifying_outcomes is not None and m.primary.status == "unavailable" and "zero_qualifying_outcomes_division_undefined" in m.primary.reasons))
    # Count members whose raw qualifying outcome count is actually settled (including measured 0).
    p_raw_settled = sum(1 for m in ordered if m.primary.qualifying_outcomes is not None and m.primary.status not in ("pending", "partial_window"))
    p_pending = sum(1 for m in ordered if m.primary.status == "pending")
    p_partial = sum(1 for m in ordered if m.primary.status == "partial_window")
    p_unavail = n - p_raw_settled - p_pending - p_partial

    # Collect secondary coverage and provenance across members
    s_report_ids = tuple(sorted({rid for m in ordered for rid in m.secondary.selected_report_ids}))
    s_dates = tuple(sorted({d for m in ordered for d in m.secondary.selected_reported_dates}))
    s_settles = tuple(sorted({d for m in ordered for d in m.secondary.settles_on_dates}))
    s_win_ev = tuple(sorted({ev for m in ordered for ev in m.secondary.window_resolution_evidence}))
    s_rejected = tuple(sorted({rid for m in ordered for rid in m.secondary.rejected_report_ids}))
    s_windows = sorted({m.secondary.window_days for m in ordered if m.secondary.window_days is not None})
    s_raw_settled = sum(1 for m in ordered if m.secondary.status == "confirmed" or (m.secondary.numerator is not None and m.secondary.denominator == 0))
    s_pending = sum(1 for m in ordered if m.secondary.status == "pending")
    s_partial = sum(1 for m in ordered if m.secondary.status == "partial_window")
    s_unavail = n - s_raw_settled - s_pending - s_partial

    if not pooling_allowed:
        block_reasons = tuple(f"pooling_unsupported:{r}" for r in pooling_block_reasons) or ("pooling_unsupported",)
        primary_blocked = compute_primary_from_operands(
            objective=objective,
            event=event,
            spend_usd=total_spend,
            qualifying_outcomes=None,
            outcome_value_usd=outcome_value_usd,
            incentive_cost_usd=incentive_cost_usd,
            source_status="unavailable",
            selected_report_ids=p_report_ids,
            selected_reported_dates=p_dates,
            settles_on_dates=p_settles,
            measurement_definitions=p_defs,
            covered_period=None,
            delivery_count=n,
            settled_delivery_count=p_raw_settled,
            pending_delivery_count=p_pending,
            unavailable_delivery_count=p_unavail,
            rejected_report_ids=p_rejected,
            base_reasons=block_reasons,
            context=f"{context}.primary",
        )
        secondary_blocked = compute_secondary_from_operands(
            metric_name=secondary_metric,
            operator=secondary_operator,
            limit_pct=secondary_limit_pct,
            numerator=None,
            denominator=None,
            window_days=s_windows[0] if len(s_windows) == 1 else None,
            source_status="unavailable",
            selected_report_ids=s_report_ids,
            selected_reported_dates=s_dates,
            settles_on_dates=s_settles,
            window_resolution_evidence=s_win_ev,
            delivery_count=n,
            settled_delivery_count=s_raw_settled,
            pending_delivery_count=s_pending,
            unavailable_delivery_count=s_unavail,
            rejected_report_ids=s_rejected,
            base_reasons=block_reasons,
            context=f"{context}.secondary",
        )
        return total_spend, primary_blocked, secondary_blocked

    # Single-member pass-through preserves exact member status and reasons cleanly.
    if n == 1:
        return total_spend, ordered[0].primary, ordered[0].secondary

    # --- Multi-delivery primary aggregation (require compatible definitions & 100% settled coverage) ---
    # Bug fix (Phase 3 Step 2 Review #4): verify measurement_definition compatibility across
    # pooled deliveries before summing counts; incompatible populations/windows withhold pooled result
    # while preserving total_spend and individual member_deliveries.
    p_reasons: list[str] = [f"pooled_deliveries:{n}"]
    def_incompat = classify_definition_incompatibility(p_defs)
    if def_incompat is not None:
        p_status = "unavailable"
        p_total_q: int | None = None
        p_reasons.append(f"incompatible_primary_definitions:{def_incompat}")
    elif p_unavail > 0:
        p_status = "unavailable"
        p_total_q = None
        p_reasons.append(f"incomplete_primary_coverage:unavailable={p_unavail}_of_{n}")
    elif p_pending > 0:
        p_status = "pending"
        p_total_q = None
        p_reasons.append(f"incomplete_primary_coverage:pending={p_pending}_of_{n}")
    elif p_partial > 0:
        p_status = "partial_window"
        p_total_q = None
        p_reasons.append(f"incomplete_primary_coverage:partial_window={p_partial}_of_{n}")
    else:
        p_status = "confirmed"
        p_total_q = sum(m.primary.qualifying_outcomes for m in ordered if m.primary.qualifying_outcomes is not None)

    pooled_primary = compute_primary_from_operands(
        objective=objective,
        event=event,
        spend_usd=total_spend,
        qualifying_outcomes=p_total_q,
        outcome_value_usd=outcome_value_usd,
        incentive_cost_usd=incentive_cost_usd,
        source_status=p_status,
        selected_report_ids=p_report_ids,
        selected_reported_dates=p_dates,
        settles_on_dates=p_settles,
        measurement_definitions=p_defs,
        covered_period=None,
        delivery_count=n,
        settled_delivery_count=p_raw_settled,
        pending_delivery_count=p_pending,
        unavailable_delivery_count=p_unavail,
        rejected_report_ids=p_rejected,
        base_reasons=p_reasons,
        context=f"{context}.primary",
    )

    # --- Multi-delivery secondary aggregation (require compatible window & 100% settled coverage) ---
    s_reasons: list[str] = [f"pooled_deliveries:{n}"]
    if len(s_windows) > 1:
        s_status = "unavailable"
        s_total_num: int | None = None
        s_total_den: int | None = None
        s_win: int | None = None
        s_reasons.append(f"incompatible_secondary_windows_across_deliveries:{s_windows}")
    elif s_unavail > 0:
        s_status = "unavailable"
        s_total_num = None
        s_total_den = None
        s_win = s_windows[0] if len(s_windows) == 1 else None
        s_reasons.append(f"incomplete_secondary_coverage:unavailable={s_unavail}_of_{n}")
    elif s_pending > 0:
        s_status = "pending"
        s_total_num = None
        # Preserve summed known denominator when every member has a known denominator.
        s_total_den = (
            sum(m.secondary.denominator for m in ordered if m.secondary.denominator is not None)
            if all(m.secondary.denominator is not None for m in ordered)
            else None
        )
        s_win = s_windows[0] if len(s_windows) == 1 else None
        s_reasons.append(f"incomplete_secondary_coverage:pending={s_pending}_of_{n}")
    elif s_partial > 0:
        s_status = "partial_window"
        s_total_num = None
        s_total_den = None
        s_win = s_windows[0] if len(s_windows) == 1 else None
        s_reasons.append(f"incomplete_secondary_coverage:partial_window={s_partial}_of_{n}")
    else:
        s_status = "confirmed"
        s_total_num = sum(m.secondary.numerator for m in ordered if m.secondary.numerator is not None)
        s_total_den = sum(m.secondary.denominator for m in ordered if m.secondary.denominator is not None)
        s_win = s_windows[0] if len(s_windows) == 1 else None

    pooled_secondary = compute_secondary_from_operands(
        metric_name=secondary_metric,
        operator=secondary_operator,
        limit_pct=secondary_limit_pct,
        numerator=s_total_num,
        denominator=s_total_den,
        window_days=s_win,
        source_status=s_status,
        selected_report_ids=s_report_ids,
        selected_reported_dates=s_dates,
        settles_on_dates=s_settles,
        window_resolution_evidence=s_win_ev,
        delivery_count=n,
        settled_delivery_count=s_raw_settled,
        pending_delivery_count=s_pending,
        unavailable_delivery_count=s_unavail,
        rejected_report_ids=s_rejected,
        base_reasons=s_reasons,
        context=f"{context}.secondary",
    )
    return total_spend, pooled_primary, pooled_secondary


def _build_delivery_performance(
    case: CaseEvidence,
    bundle: ClientDeliveryBundle,
    sel: DeliverySnapshotSelection,
) -> DeliveryPerformance:
    """Compute exact primary, secondary, and funnel facts for one visible client delivery."""
    req = case.request
    d = bundle.delivery
    ctx = f"case={case.case_id} delivery={d.delivery_id}"

    spend_usd = validate_finite_decimal(d.spend_usd, context=f"{ctx}.spend_usd", allow_negative=False)

    # Primary metric from qualifying outcome selection ONLY (never clicks/impressions/funnel).
    q_sel = sel.qualifying_outcome
    p_status_map = {
        "confirmed": "confirmed",
        "pending": "pending",
        "partial_window": "partial_window",
        "missing": "unavailable",
        "conflict": "unavailable",
    }
    p_source_status = p_status_map[q_sel.settlement_status]
    p_rejected_ids = tuple(
        sorted(
            {r.report_id for r in q_sel.rejected_alternatives}
            | {s.report_id for s in q_sel.conflicting_snapshots}
            | {r.report_id for r in sel.excluded_other_outcomes}
        )
    )
    primary = compute_primary_from_operands(
        objective=req.objective,
        event=req.success_event,
        spend_usd=spend_usd,
        qualifying_outcomes=q_sel.selected_count,
        outcome_value_usd=req.outcome_value_usd,
        incentive_cost_usd=req.incentive_cost_usd,
        source_status=p_source_status,
        selected_report_ids=q_sel.selected_report_ids,
        selected_reported_dates=(q_sel.selected_reported_on,) if q_sel.selected_reported_on else (),
        settles_on_dates=(q_sel.selected_settles_on,) if q_sel.selected_settles_on else (),
        measurement_definitions=(q_sel.measurement_definition,) if q_sel.measurement_definition else (),
        covered_period=q_sel.partial_window_period,
        delivery_count=1,
        settled_delivery_count=1 if q_sel.settlement_status == "confirmed" else 0,
        pending_delivery_count=1 if q_sel.settlement_status == "pending" else 0,
        unavailable_delivery_count=1 if q_sel.settlement_status in ("missing", "conflict") else 0,
        rejected_report_ids=p_rejected_ids,
        base_reasons=q_sel.reasons,
        context=f"{ctx}.primary",
    )

    # Secondary metric from resolved requested secondary series (preserving ambiguity/missingness).
    s_sel = sel.selected_secondary
    s_rejected_ids = tuple(
        sorted(
            ({r.report_id for r in s_sel.rejected_alternatives} if s_sel else set())
            | ({s.report_id for s in s_sel.conflicting_snapshots} if s_sel else set())
            | {r.report_id for r in sel.rejected_secondary_windows}
            | {r.report_id for r in sel.excluded_off_metric_secondaries}
        )
    )

    if s_sel is None and sel.shorter_window_observation is not None:
        # Bug fix (Phase 3 Step 2 Review #3): preserve a shorter-horizon observation (e.g. 3d
        # when a 7d metric was requested) with status='partial_window' and meets_limit=None
        # instead of either promoting it to full-window confirmed or discarding its operands.
        obs = sel.shorter_window_observation
        s_reasons = list(sel.reasons) + list(obs.reasons)
        s_win_ev = (sel.secondary_window_resolution_evidence,) if sel.secondary_window_resolution_evidence else ()
        secondary = compute_secondary_from_operands(
            metric_name=req.secondary_metric,
            operator=req.secondary_operator,
            limit_pct=req.secondary_limit_pct,
            numerator=obs.selected_numerator,
            denominator=obs.selected_denominator,
            window_days=obs.window_days,
            source_status="partial_window",
            selected_report_ids=obs.selected_report_ids,
            selected_reported_dates=(obs.selected_reported_on,) if obs.selected_reported_on else (),
            settles_on_dates=(obs.selected_settles_on,) if obs.selected_settles_on else (),
            window_resolution_evidence=s_win_ev,
            delivery_count=1,
            settled_delivery_count=0,
            pending_delivery_count=1 if obs.settlement_status == "pending" else 0,
            unavailable_delivery_count=0,
            rejected_report_ids=s_rejected_ids,
            base_reasons=s_reasons,
            context=f"{ctx}.secondary",
        )
    elif s_sel is None:
        s_reasons = list(sel.reasons) if sel.reasons else ["missing_requested_secondary"]
        secondary = compute_secondary_from_operands(
            metric_name=req.secondary_metric,
            operator=req.secondary_operator,
            limit_pct=req.secondary_limit_pct,
            numerator=None,
            denominator=None,
            window_days=None,
            source_status="unavailable",
            selected_report_ids=(),
            selected_reported_dates=(),
            settles_on_dates=(),
            window_resolution_evidence=(),
            delivery_count=1,
            settled_delivery_count=0,
            pending_delivery_count=0,
            unavailable_delivery_count=1,
            rejected_report_ids=s_rejected_ids,
            base_reasons=s_reasons,
            context=f"{ctx}.secondary",
        )
    else:
        s_source_status = p_status_map[s_sel.settlement_status]
        s_win_ev = (sel.secondary_window_resolution_evidence,) if sel.secondary_window_resolution_evidence else ()
        secondary = compute_secondary_from_operands(
            metric_name=req.secondary_metric,
            operator=req.secondary_operator,
            limit_pct=req.secondary_limit_pct,
            numerator=s_sel.selected_numerator,
            denominator=s_sel.selected_denominator,
            window_days=s_sel.window_days,
            source_status=s_source_status,
            selected_report_ids=s_sel.selected_report_ids,
            selected_reported_dates=(s_sel.selected_reported_on,) if s_sel.selected_reported_on else (),
            settles_on_dates=(s_sel.selected_settles_on,) if s_sel.selected_settles_on else (),
            window_resolution_evidence=s_win_ev,
            delivery_count=1,
            settled_delivery_count=1 if s_sel.settlement_status == "confirmed" else 0,
            pending_delivery_count=1 if s_sel.settlement_status == "pending" else 0,
            unavailable_delivery_count=1 if s_sel.settlement_status in ("missing", "conflict") else 0,
            rejected_report_ids=s_rejected_ids,
            base_reasons=s_sel.reasons,
            context=f"{ctx}.secondary",
        )

    funnel_facts = tuple(
        FunnelMetricFact(
            event=f.event,
            status=p_status_map[f.settlement_status],
            count=f.selected_count,
            selected_report_ids=f.selected_report_ids,
            reported_on=f.selected_reported_on,
            measurement_definition=f.measurement_definition,
        )
        for f in sel.funnel_outcomes
    )

    all_rejected = tuple(
        list(q_sel.rejected_alternatives)
        + list(sel.excluded_other_outcomes)
        + (list(s_sel.rejected_alternatives) if s_sel else [])
        + list(sel.rejected_secondary_windows)
        + list(sel.excluded_off_metric_secondaries)
    )

    supporting_ids = tuple(
        sorted(
            {
                case.case_id,
                bundle.scope.scope_id,
                bundle.ad.ad_id,
                d.delivery_id,
                *primary.selected_report_ids,
                *secondary.selected_report_ids,
            }
        )
    )

    return DeliveryPerformance(
        case_id=case.case_id,
        delivery_id=d.delivery_id,
        scope_id=bundle.scope.scope_id,
        ad_id=bundle.ad.ad_id,
        delivery_date=d.delivery_date,
        scope_eligible=bundle.scope.eligible == 1,
        spend_usd=spend_usd,
        impressions=d.impressions,
        clicks=d.clicks,
        interactions=d.interactions,
        video_starts=d.video_starts,
        primary=primary,
        secondary=secondary,
        funnel_facts=funnel_facts,
        rejected_snapshots=all_rejected,
        supporting_source_ids=supporting_ids,
    )


def _validate_supplied_snapshot_selection(
    case: CaseEvidence,
    selection: CaseSnapshotSelection,
    bundle_by_id: dict[str, ClientDeliveryBundle],
) -> None:
    """Validate an externally supplied `CaseSnapshotSelection` against `case` and `case.provenance`.

    Bug fix (Phase 3 Step 2 Review #1): prevents a foreign, stale, partial, or
    unverified `snapshot_selection` from bypassing case ownership, cutoff, delivery
    completeness, or report provenance checks in `reconstruct_performance`.
    """
    req = case.request
    if selection.case_id != case.case_id:
        raise SnapshotIntegrityError(
            f"Supplied snapshot_selection case_id={selection.case_id!r} != active case_id={case.case_id!r}."
        )
    if selection.as_of != case.as_of:
        raise SnapshotIntegrityError(
            f"case={case.case_id}: supplied snapshot_selection as_of={selection.as_of} != {case.as_of}."
        )
    if selection.success_event != req.success_event or selection.secondary_metric != req.secondary_metric:
        raise SnapshotIntegrityError(
            f"case={case.case_id}: supplied snapshot_selection event/metric mismatch."
        )
    if set(selection.empty_scope_ids) != set(case.empty_scope_ids):
        raise SnapshotIntegrityError(
            f"case={case.case_id}: supplied snapshot_selection empty_scope_ids mismatch."
        )

    sel_ids = [d.delivery_id for d in selection.deliveries]
    if len(sel_ids) != len(set(sel_ids)):
        raise SnapshotIntegrityError(f"case={case.case_id}: duplicate delivery_id in supplied snapshot_selection.")
    if set(sel_ids) != set(bundle_by_id.keys()):
        raise SnapshotIntegrityError(
            f"case={case.case_id}: supplied snapshot_selection delivery set mismatch "
            f"(expected={sorted(bundle_by_id)}, got={sorted(sel_ids)})."
        )

    for deliv_sel in selection.deliveries:
        did = deliv_sel.delivery_id
        bundle = bundle_by_id[did]
        if (
            deliv_sel.case_id != case.case_id
            or deliv_sel.scope_id != bundle.scope.scope_id
            or deliv_sel.ad_id != bundle.ad.ad_id
            or deliv_sel.delivery_date != bundle.delivery.delivery_date
        ):
            raise SnapshotIntegrityError(
                f"case={case.case_id} delivery={did}: supplied selection metadata mismatch."
            )

        raw_out_ids = {o.report_id for o in bundle.qualifying_outcome_history}
        for rid in deliv_sel.qualifying_outcome.selected_report_ids:
            if rid not in raw_out_ids:
                raise SnapshotIntegrityError(
                    f"case={case.case_id} delivery={did}: selected outcome report {rid!r} not in bundle history."
                )
            try:
                recs = case.provenance.resolve(rid, category="outcome_report")
            except ProvenanceResolutionError as exc:
                raise SnapshotIntegrityError(f"case={case.case_id} delivery={did}: {exc}") from exc
            if not any(("delivery_id", did) in r.parent_links for r in recs):
                raise SnapshotIntegrityError(
                    f"case={case.case_id} delivery={did}: outcome report {rid!r} parent link mismatch."
                )

        raw_sec_by_win = {w: {s.report_id for s in snaps} for w, snaps in bundle.requested_secondary_histories}
        for sec_sel in (deliv_sel.selected_secondary, deliv_sel.shorter_window_observation):
            if sec_sel is None:
                continue
            allowed_sec_ids = raw_sec_by_win.get(sec_sel.window_days, set())
            for rid in sec_sel.selected_report_ids:
                if rid not in allowed_sec_ids:
                    raise SnapshotIntegrityError(
                        f"case={case.case_id} delivery={did}: secondary report {rid!r} not in bundle history."
                    )
                try:
                    recs = case.provenance.resolve(rid, category="secondary_report")
                except ProvenanceResolutionError as exc:
                    raise SnapshotIntegrityError(f"case={case.case_id} delivery={did}: {exc}") from exc
                if not any(("delivery_id", did) in r.parent_links for r in recs):
                    raise SnapshotIntegrityError(
                        f"case={case.case_id} delivery={did}: secondary report {rid!r} parent link mismatch."
                    )


def reconstruct_performance(
    case: CaseEvidence,
    *,
    snapshot_selection: CaseSnapshotSelection | None = None,
) -> CasePerformanceReport:
    """Reconstruct exact historical performance for every delivery and `(ad_id, scope_id)` placement.

    Public entry point for `code/policy/metrics.py`. Pure and deterministic:
    reordering input bundles/snapshots produces identical `CasePerformanceReport`.
    """
    req = case.request
    if req.objective not in SUPPORTED_OBJECTIVES:
        raise MetricValidationError(
            f"case={case.case_id}: unsupported request objective {req.objective!r}."
        )
    if req.secondary_operator not in SUPPORTED_SECONDARY_OPERATORS:
        raise MetricValidationError(
            f"case={case.case_id}: unsupported secondary_operator {req.secondary_operator!r}."
        )
    validate_finite_decimal(req.budget_usd, context=f"case={case.case_id}.budget_usd", allow_negative=False)
    validate_finite_decimal(
        req.secondary_limit_pct, context=f"case={case.case_id}.secondary_limit_pct", allow_negative=False
    )
    if req.outcome_value_usd is not None:
        validate_finite_decimal(
            req.outcome_value_usd, context=f"case={case.case_id}.outcome_value_usd", allow_negative=False
        )
    if req.incentive_cost_usd is not None:
        validate_finite_decimal(
            req.incentive_cost_usd, context=f"case={case.case_id}.incentive_cost_usd", allow_negative=False
        )

    bundle_by_id = {b.delivery.delivery_id: b for b in case.deliveries}
    if snapshot_selection is not None:
        _validate_supplied_snapshot_selection(case, snapshot_selection, bundle_by_id)
        selection = snapshot_selection
    else:
        selection = select_snapshots(case)
    scope_by_id = {s.scope_id: s for s in case.client_scopes}
    limits_by_pair: dict[tuple[str, str], LimitGroup] = {
        (lg.scope_id, lg.ad_id): lg for lg in case.ad_limits
    }

    delivery_perfs: list[DeliveryPerformance] = []
    for deliv_sel in selection.deliveries:
        bundle = bundle_by_id[deliv_sel.delivery_id]
        delivery_perfs.append(_build_delivery_performance(case, bundle, deliv_sel))

    # Group visible client deliveries into placements keyed by (ad_id, scope_id).
    by_placement: dict[tuple[str, str], list[DeliveryPerformance]] = defaultdict(list)
    for dp in delivery_perfs:
        by_placement[(dp.ad_id, dp.scope_id)].append(dp)

    placements: list[PlacementPerformance] = []
    for ad_id, scope_id in sorted(by_placement.keys()):
        members = tuple(sorted(by_placement[(ad_id, scope_id)], key=lambda m: (m.delivery_date, m.delivery_id)))
        scope = scope_by_id[scope_id]
        total_spend, primary, secondary = aggregate_member_deliveries(
            members,
            objective=req.objective,
            event=req.success_event,
            outcome_value_usd=req.outcome_value_usd,
            incentive_cost_usd=req.incentive_cost_usd,
            secondary_metric=req.secondary_metric,
            secondary_operator=req.secondary_operator,
            secondary_limit_pct=req.secondary_limit_pct,
            context=f"case={case.case_id} placement=({ad_id}, {scope_id})",
        )
        lg = limits_by_pair.get((scope_id, ad_id))
        active_lims = lg.active_limits if lg else ()
        future_lims = lg.announced_future_limits if lg else ()

        p_reasons: list[str] = []
        if scope.eligible != 1:
            p_reasons.append("ineligible_scope_preserved_for_diagnostics")
        if len(members) > 1:
            p_reasons.append(f"multi_delivery_placement:{len(members)}")
        if future_lims:
            p_reasons.append(f"announced_future_limits_present:{len(future_lims)}")

        supporting_ids = tuple(
            sorted(
                {sid for m in members for sid in m.supporting_source_ids}
                | {lim.limit_id for lim in active_lims}
                | {lim.limit_id for lim in future_lims}
            )
        )
        rejected_ids = tuple(
            sorted(set(primary.rejected_report_ids) | set(secondary.rejected_report_ids))
        )

        placements.append(
            PlacementPerformance(
                case_id=case.case_id,
                ad_id=ad_id,
                scope_id=scope_id,
                scope=scope,
                scope_eligible=scope.eligible == 1,
                scope_max_spend_usd=scope.max_spend_usd,
                delivery_ids=tuple(m.delivery_id for m in members),
                delivery_dates=tuple(m.delivery_date for m in members),
                member_deliveries=members,
                total_spend_usd=total_spend,
                primary=primary,
                secondary=secondary,
                active_limits=active_lims,
                announced_future_limits=future_lims,
                supporting_source_ids=supporting_ids,
                rejected_report_ids=rejected_ids,
                reasons=tuple(p_reasons),
            )
        )

    # Preserve empty scopes explicitly as diagnostics without inventing placements.
    empty_scopes = tuple(
        EmptyScopeDiagnostic(
            case_id=case.case_id,
            scope_id=sid,
            scope_eligible=scope_by_id[sid].eligible == 1,
            max_spend_usd=scope_by_id[sid].max_spend_usd,
            reason="no_visible_client_deliveries_by_cutoff",
        )
        for sid in selection.empty_scope_ids
    )

    unresolved_clauses: list[str] = []
    if req.objective == "net_value" and req.outcome_value_usd is None:
        unresolved_clauses.append(
            f"missing_request_outcome_value_usd:question={req.question}"
        )
    if req.incentive_cost_usd is not None:
        unresolved_clauses.append(
            f"request_incentive_cost_usd_preserved_for_phase4:{req.incentive_cost_usd}"
        )

    total_client_spend = sum((dp.spend_usd for dp in delivery_perfs), Decimal("0"))
    return CasePerformanceReport(
        case_id=case.case_id,
        campaign_id=req.campaign_id,
        as_of=case.as_of,
        objective=req.objective,
        success_event=req.success_event,
        outcome_value_usd=req.outcome_value_usd,
        incentive_cost_usd=req.incentive_cost_usd,
        secondary_metric=req.secondary_metric,
        secondary_operator=req.secondary_operator,
        secondary_limit_pct=req.secondary_limit_pct,
        request_budget_usd=req.budget_usd,
        deliveries=tuple(delivery_perfs),
        placements=tuple(placements),
        empty_scopes=empty_scopes,
        total_client_spend_usd=total_client_spend,
        snapshot_selection=selection,
        unresolved_clauses=tuple(unresolved_clauses),
    )


def validate_performance_report(
    case: CaseEvidence,
    performance: CasePerformanceReport,
) -> CasePerformanceReport:
    """Validate an externally supplied `CasePerformanceReport` against canonical reconstruction.

    Bug fix (Phase 3 Steps 3-4 Review #1): prevents `reconstruct_arms` and `assess_peers`
    from trusting foreign headers, omitted/extra deliveries, swapped source IDs, or
    tampered operands/values on a supplied `CasePerformanceReport`. Clean cached inputs
    produced by `reconstruct_performance(case)` pass equivalence and return unchanged.
    """
    if not isinstance(performance, CasePerformanceReport):
        raise MetricValidationError(
            f"case={case.case_id}: expected CasePerformanceReport, got {type(performance).__name__}."
        )
    req = case.request
    header_checks = (
        ("case_id", performance.case_id, case.case_id),
        ("campaign_id", performance.campaign_id, req.campaign_id),
        ("as_of", performance.as_of, case.as_of),
        ("objective", performance.objective, req.objective),
        ("success_event", performance.success_event, req.success_event),
        ("outcome_value_usd", performance.outcome_value_usd, req.outcome_value_usd),
        ("incentive_cost_usd", performance.incentive_cost_usd, req.incentive_cost_usd),
        ("secondary_metric", performance.secondary_metric, req.secondary_metric),
        ("secondary_operator", performance.secondary_operator, req.secondary_operator),
        ("secondary_limit_pct", performance.secondary_limit_pct, req.secondary_limit_pct),
        ("request_budget_usd", performance.request_budget_usd, req.budget_usd),
    )
    for field_name, actual, expected_val in header_checks:
        if actual != expected_val:
            raise MetricValidationError(
                f"Supplied CasePerformanceReport {field_name}={actual!r} != active {expected_val!r}."
            )

    expected = reconstruct_performance(case)
    obs_dids = [d.delivery_id for d in performance.deliveries]
    exp_dids = [d.delivery_id for d in expected.deliveries]
    if len(obs_dids) != len(set(obs_dids)) or set(obs_dids) != set(exp_dids):
        raise MetricValidationError(
            f"case={case.case_id}: supplied CasePerformanceReport delivery membership mismatch "
            f"(expected={sorted(exp_dids)}, got={sorted(obs_dids)})."
        )
    if performance.total_client_spend_usd != expected.total_client_spend_usd:
        raise MetricValidationError(
            f"case={case.case_id}: supplied CasePerformanceReport total_client_spend_usd="
            f"{performance.total_client_spend_usd} != expected {expected.total_client_spend_usd}."
        )
    if performance != expected:
        raise MetricValidationError(
            f"case={case.case_id}: supplied CasePerformanceReport failed canonical equivalence check "
            "(tampered operands, values, statuses, placements, or source IDs)."
        )
    return performance
