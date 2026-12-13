"""Exact fixed-cohort uncertainty bounds and reservation forecasts for Phase 4.

Purpose:
    Provide pure exact rational (`Fraction` / `Decimal`) calculations for:
      1. Attainable secondary-rate intervals, exact remaining event allowances,
         and worst-case vs. possible authorization under fixed-cohort
         uncertainty (`N` reviewed members, `u` unresolved, `k` known events).
      2. Explicit reservation forecasts (`floor(R * q / H)` projected outcomes,
         signed contribution and incentive applied once per projected outcome,
         minus `R` once) with `status="projected"` reserved strictly for
         forecasts and never emitted as historical fact.

Inputs:
    `case: CaseEvidence`, `terms: ResolvedTerms`, and optional validated
    `performance: CasePerformanceReport`. Pure stdlib; zero binary float
    comparisons, zero I/O, zero model calls.

Outputs:
    `CaseBoundsReport`: immutable per-placement uncertainty bounds and
    reservation forecasts with exact operands, statuses, and blocking reasons.

Important invariants:
    - Fixed-cohort bounds require verified integers `N > 0`, `0 <= u <= N`,
      and `0 <= k <= N - u` (rejecting booleans, floats, negatives, and
      impossible counts). A blank numerator is NEVER treated as `0`.
    - Exact endpoints are `100*k/N` and `100*(k+u)/N`.
      - Ceiling `<= L`: `max_allowed = floor(L * N / 100)`,
        `remaining_allowance = max_allowed - k` (capped above by `u`; negative
        raw allowance means `existing_breach`).
      - Floor `>= L`: `min_required = ceil(L * N / 100)`,
        `additional_required = max(0, min_required - k)` (`> u` means `impossible`).
    - Distinguishes `guaranteed`, `indeterminate`, `existing_breach`,
      `impossible`, and `unresolved`. Under worst-case authorization, only
      `guaranteed` passes (upper endpoint for `<=`, lower endpoint for `>=`).
    - Reservation forecasts require historical spend `H > 0`, settled
      `qualifying_outcomes >= 0`, reservation `R > 0`, and signed contribution
      when `net_value` is requested. Avoids double-subtracting incentives when
      `contribution_includes_incentive=True`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from context.case import CaseEvidence

from .metrics import (
    CasePerformanceReport,
    PlacementPerformance,
    SUPPORTED_OBJECTIVES,
    VALID_HISTORICAL_STATUSES,
    SUPPORTED_SECONDARY_OPERATORS,
    fraction_to_worked_decimal,
    reconstruct_performance,
    validate_finite_decimal,
    validate_performance_report,
)
from .terms import PlacementTerms, ResolvedTerms, cents_to_usd, usd_to_exact_cents, validate_resolved_terms


class BoundsValidationError(ValueError):
    """Raised on impossible fixed-cohort counts, non-finite inputs, or unsupported operators."""


@dataclass(frozen=True)
class CohortBoundsResult:
    """Exact attainable-rate bounds and authorization state for one fixed cohort."""

    # One of: "guaranteed" | "indeterminate" | "existing_breach" | "impossible" | "unresolved"
    authorization_state: str
    operator: str
    limit_pct: Decimal
    denominator_n: int | None
    unresolved_u: int | None
    known_events_k: int | None
    min_rate_pct_exact: Fraction | None
    max_rate_pct_exact: Fraction | None
    min_rate_pct_formatted: Decimal | None
    max_rate_pct_formatted: Decimal | None
    # Ceiling: floor(L*N/100) - k (raw; negative indicates existing breach).
    remaining_allowance_raw: int | None
    # Ceiling: min(remaining_allowance_raw, u) when >= 0, else remaining_allowance_raw.
    remaining_allowance_capped: int | None
    # Floor: max(0, ceil(L*N/100) - k).
    additional_required_for_floor: int | None
    worst_case_passes: bool | None
    best_case_passes: bool | None
    requires_worst_case: bool
    authorized_under_policy: bool
    reasons: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class ReservationForecast:
    """Explicit reservation forecast (`floor(R * q / H)`) kept strictly separate from historical facts."""

    ad_id: str
    scope_id: str
    # Strictly "projected" when supported, else "unavailable".
    status: str
    reservation_cents: int
    reservation_usd: Decimal
    historical_spend_usd: Decimal
    historical_qualifying_outcomes: int | None
    projected_outcomes: int | None
    contribution_per_outcome_usd: Decimal | None
    incentive_per_outcome_usd: Decimal | None
    contribution_includes_incentive: bool
    projected_net_value_exact: Fraction | None
    projected_net_value_usd: Decimal | None
    projected_cost_per_outcome_exact: Fraction | None
    projected_cost_per_outcome_usd: Decimal | None
    assumptions: tuple[str, ...]
    reasons: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlacementBounds:
    """Combined uncertainty bounds and optional reservation forecast for one placement."""

    ad_id: str
    scope_id: str
    cohort_bounds: CohortBoundsResult | None
    reservation_forecast: ReservationForecast | None


@dataclass(frozen=True)
class CaseBoundsReport:
    """Complete immutable Phase 4 uncertainty bounds and forecast report for one case."""

    case_id: str
    as_of: date
    placements: tuple[PlacementBounds, ...]

    def get_placement(self, ad_id: str, scope_id: str) -> PlacementBounds:
        for p in self.placements:
            if p.ad_id == ad_id and p.scope_id == scope_id:
                return p
        raise KeyError(f"Placement ({ad_id!r}, {scope_id!r}) not in CaseBoundsReport for {self.case_id!r}.")


def _validate_non_bool_int(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BoundsValidationError(f"{name}: expected integer, got {type(value).__name__} ({value!r}).")
    return value


def _validate_strict_bool(value: object, *, name: str) -> bool:
    if not isinstance(value, bool):
        raise BoundsValidationError(f"{name}: expected strict bool, got {type(value).__name__} ({value!r}).")
    return value


def compute_fixed_cohort_bounds(
    *,
    denominator_n: int | None,
    unresolved_u: int | None,
    known_events_k: int | None,
    operator: str,
    limit_pct: Decimal,
    requires_worst_case: bool = True,
    supporting_source_ids: tuple[str, ...] = (),
) -> CohortBoundsResult:
    """Compute exact attainable percentage endpoints and authorization for a fixed cohort `(N, u, k)`.

    Mathematics (all exact in `Fraction` / `int`, zero floats):
        - Endpoints: `min_rate = 100*k / N`, `max_rate = 100*(k+u) / N`.
        - Ceiling (`<= L`): `max_allowed = floor(L * N / 100)`.
          - `k > max_allowed` -> `existing_breach` (`remaining_allowance_raw < 0`).
          - `k + u <= max_allowed` -> `guaranteed` (even worst case passes `<= L`).
          - Otherwise -> `indeterminate` (best case passes, worst case fails).
        - Floor (`>= L`): `min_required = ceil(L * N / 100)`.
          - `k + u < min_required` -> `impossible` (`additional_required > u`).
          - `k >= min_required` -> `guaranteed` (even worst case passes `>= L`).
          - Otherwise -> `indeterminate` (best case passes, worst case fails).
    """
    # [PHASE4-FIX-3.1] Validate ALL supplied operands (including `requires_worst_case`
    # and any non-None counts) BEFORE any early `unresolved` return.
    # Bug prevented: previously `requires_worst_case` was unchecked and partial
    # `None` combinations bypassed type/sign validation on supplied operands.
    if operator not in SUPPORTED_SECONDARY_OPERATORS:
        raise BoundsValidationError(f"Unsupported secondary operator: {operator!r}.")
    validate_finite_decimal(limit_pct, context="limit_pct", allow_negative=False)
    _validate_strict_bool(requires_worst_case, name="requires_worst_case")

    if denominator_n is not None:
        _validate_non_bool_int(denominator_n, name="denominator_n")
    if unresolved_u is not None:
        u_chk = _validate_non_bool_int(unresolved_u, name="unresolved_u")
        if u_chk < 0:
            raise BoundsValidationError(f"unresolved_u must be non-negative, got {u_chk}.")
    if known_events_k is not None:
        k_chk = _validate_non_bool_int(known_events_k, name="known_events_k")
        if k_chk < 0:
            raise BoundsValidationError(f"known_events_k must be non-negative, got {k_chk}.")

    # Missing N, u, or k -> unresolved (never default blank numerator to 0!).
    if denominator_n is None or unresolved_u is None or known_events_k is None:
        return CohortBoundsResult(
            authorization_state="unresolved",
            operator=operator,
            limit_pct=limit_pct,
            denominator_n=denominator_n,
            unresolved_u=unresolved_u,
            known_events_k=known_events_k,
            min_rate_pct_exact=None,
            max_rate_pct_exact=None,
            min_rate_pct_formatted=None,
            max_rate_pct_formatted=None,
            remaining_allowance_raw=None,
            remaining_allowance_capped=None,
            additional_required_for_floor=None,
            worst_case_passes=None,
            best_case_passes=None,
            requires_worst_case=requires_worst_case,
            authorized_under_policy=False,
            reasons=("missing_fixed_cohort_operands",),
            supporting_source_ids=supporting_source_ids,
        )

    n = _validate_non_bool_int(denominator_n, name="denominator_n")
    u = _validate_non_bool_int(unresolved_u, name="unresolved_u")
    k = _validate_non_bool_int(known_events_k, name="known_events_k")

    if n <= 0:
        return CohortBoundsResult(
            authorization_state="unresolved",
            operator=operator,
            limit_pct=limit_pct,
            denominator_n=n,
            unresolved_u=u,
            known_events_k=k,
            min_rate_pct_exact=None,
            max_rate_pct_exact=None,
            min_rate_pct_formatted=None,
            max_rate_pct_formatted=None,
            remaining_allowance_raw=None,
            remaining_allowance_capped=None,
            additional_required_for_floor=None,
            worst_case_passes=None,
            best_case_passes=None,
            requires_worst_case=requires_worst_case,
            authorized_under_policy=False,
            reasons=("unsupported_nonpositive_denominator",),
            supporting_source_ids=supporting_source_ids,
        )

    if u < 0 or u > n:
        raise BoundsValidationError(f"Invalid unresolved count u={u} for denominator N={n} (require 0 <= u <= N).")
    if k < 0 or k > (n - u):
        raise BoundsValidationError(
            f"Invalid known event count k={k} for N={n}, u={u} (require 0 <= k <= N - u = {n - u})."
        )

    min_rate = Fraction(100 * k, n)
    max_rate = Fraction(100 * (k + u), n)
    min_fmt = fraction_to_worked_decimal(min_rate, places=2)
    max_fmt = fraction_to_worked_decimal(max_rate, places=2)
    limit_frac = Fraction(limit_pct)
    target_events_exact = limit_frac * n / 100

    reasons: list[str] = []
    if operator == "<=":
        # Exact floor(L * N / 100) using Python Fraction floor division.
        max_allowed = target_events_exact.__floor__()
        rem_raw = max_allowed - k
        rem_capped = min(rem_raw, u) if rem_raw >= 0 else rem_raw
        add_req = None

        worst_passes = max_rate <= limit_frac
        best_passes = min_rate <= limit_frac
        if rem_raw < 0:
            state = "existing_breach"
            reasons.append(f"existing_ceiling_breach:known_k={k}_exceeds_max_allowed={max_allowed}")
        elif worst_passes:
            state = "guaranteed"
            reasons.append(f"worst_case_ceiling_guaranteed:max_rate={max_fmt}%<={limit_pct}%")
        else:
            state = "indeterminate"
            reasons.append(f"ceiling_indeterminate:range=[{min_fmt}%,{max_fmt}%],remaining_allowance={rem_capped}_of_u={u}")
    else:
        # Exact ceil(L * N / 100) using exact rational negation floor.
        min_required = -((-target_events_exact).__floor__())
        add_req = max(0, min_required - k)
        rem_raw = None
        rem_capped = None

        worst_passes = min_rate >= limit_frac
        best_passes = max_rate >= limit_frac
        if add_req > u:
            state = "impossible"
            reasons.append(f"floor_impossible:additional_required={add_req}_exceeds_unresolved_u={u}")
        elif worst_passes:
            state = "guaranteed"
            reasons.append(f"worst_case_floor_guaranteed:min_rate={min_fmt}%>={limit_pct}%")
        else:
            state = "indeterminate"
            reasons.append(f"floor_indeterminate:range=[{min_fmt}%,{max_fmt}%],additional_required={add_req}_of_u={u}")

    authorized = (state == "guaranteed") if requires_worst_case else (state in ("guaranteed", "indeterminate"))
    if not authorized and state == "indeterminate" and requires_worst_case:
        reasons.append("failed_worst_case_authorization_requirement_not_observed_breach")

    return CohortBoundsResult(
        authorization_state=state,
        operator=operator,
        limit_pct=limit_pct,
        denominator_n=n,
        unresolved_u=u,
        known_events_k=k,
        min_rate_pct_exact=min_rate,
        max_rate_pct_exact=max_rate,
        min_rate_pct_formatted=min_fmt,
        max_rate_pct_formatted=max_fmt,
        remaining_allowance_raw=rem_raw,
        remaining_allowance_capped=rem_capped,
        additional_required_for_floor=add_req,
        worst_case_passes=worst_passes,
        best_case_passes=best_passes,
        requires_worst_case=requires_worst_case,
        authorized_under_policy=authorized,
        reasons=tuple(reasons),
        supporting_source_ids=supporting_source_ids,
    )


def compute_reservation_forecast(
    *,
    ad_id: str,
    scope_id: str,
    reservation_cents: int,
    historical_spend_usd: Decimal,
    historical_qualifying_outcomes: int | None,
    historical_primary_status: str,
    contribution_per_outcome_usd: Decimal | None,
    incentive_per_outcome_usd: Decimal | None,
    contribution_includes_incentive: bool,
    objective: str,
    supporting_source_ids: tuple[str, ...] = (),
) -> ReservationForecast:
    """Compute an explicit reservation forecast using exact `floor(R * q / H)` arithmetic.

    Applies signed contribution and any applicable incentive ONCE per projected
    outcome (never double-subtracting when `contribution_includes_incentive=True`),
    then subtracts reservation `R` once. Emits `status="projected"` ONLY when
    all required operands are supported; otherwise `status="unavailable"`.
    """
    # [PHASE4-FIX-3.2] Validate ALL operands upfront (including strict bools,
    # non-bool nonnegative `historical_qualifying_outcomes`, supported `objective`
    # & `historical_primary_status`, and finite `contribution`/`incentive` Decimals)
    # BEFORE any early `unavailable` return or arithmetic.
    # Bug prevented: previously `historical_qualifying_outcomes=True` passed
    # `isinstance(..., int)` and computed `Fraction(True)=1`, invalid objectives
    # or non-bool policy flags passed silently, and invalid `contribution`/`incentive`
    # values were masked on `unavailable` branches.
    if not isinstance(ad_id, str) or not ad_id.strip():
        raise BoundsValidationError(f"ad_id must be a non-empty string, got {ad_id!r}.")
    if not isinstance(scope_id, str) or not scope_id.strip():
        raise BoundsValidationError(f"scope_id must be a non-empty string, got {scope_id!r}.")
    if isinstance(reservation_cents, bool) or not isinstance(reservation_cents, int) or reservation_cents <= 0:
        raise BoundsValidationError(f"Reservation amount must be positive integer cents, got {reservation_cents!r}.")
    validate_finite_decimal(historical_spend_usd, context="historical_spend_usd", allow_negative=False)
    if historical_qualifying_outcomes is not None:
        q_chk = _validate_non_bool_int(historical_qualifying_outcomes, name="historical_qualifying_outcomes")
        if q_chk < 0:
            raise BoundsValidationError(f"historical_qualifying_outcomes must be non-negative, got {q_chk}.")
    if historical_primary_status not in VALID_HISTORICAL_STATUSES:
        raise BoundsValidationError(
            f"Unsupported historical_primary_status {historical_primary_status!r}; "
            f"expected one of {VALID_HISTORICAL_STATUSES}."
        )
    if objective not in SUPPORTED_OBJECTIVES:
        raise BoundsValidationError(f"Unsupported objective {objective!r}; expected one of {SUPPORTED_OBJECTIVES}.")
    _validate_strict_bool(contribution_includes_incentive, name="contribution_includes_incentive")
    if contribution_per_outcome_usd is not None:
        validate_finite_decimal(contribution_per_outcome_usd, context="contribution_per_outcome_usd", allow_negative=False)
    if incentive_per_outcome_usd is not None:
        validate_finite_decimal(incentive_per_outcome_usd, context="incentive_per_outcome_usd", allow_negative=False)
    res_usd = cents_to_usd(reservation_cents)

    reasons: list[str] = []
    if historical_spend_usd <= Decimal("0"):
        reasons.append("historical_spend_zero_cannot_project_rate")
    if historical_primary_status != "confirmed" or historical_qualifying_outcomes is None:
        reasons.append(f"historical_primary_not_confirmed:{historical_primary_status}")
    if objective == "net_value" and contribution_per_outcome_usd is None:
        reasons.append("missing_signed_contribution_for_net_value_forecast")

    if reasons:
        return ReservationForecast(
            ad_id=ad_id,
            scope_id=scope_id,
            status="unavailable",
            reservation_cents=reservation_cents,
            reservation_usd=res_usd,
            historical_spend_usd=historical_spend_usd,
            historical_qualifying_outcomes=historical_qualifying_outcomes,
            projected_outcomes=None,
            contribution_per_outcome_usd=contribution_per_outcome_usd,
            incentive_per_outcome_usd=incentive_per_outcome_usd,
            contribution_includes_incentive=contribution_includes_incentive,
            projected_net_value_exact=None,
            projected_net_value_usd=None,
            projected_cost_per_outcome_exact=None,
            projected_cost_per_outcome_usd=None,
            assumptions=(),
            reasons=tuple(reasons),
            supporting_source_ids=supporting_source_ids,
        )

    assert historical_qualifying_outcomes is not None
    # Exact floor(R * q / H) using Fraction (never float division).
    exact_expected_q = Fraction(res_usd) * Fraction(historical_qualifying_outcomes) / Fraction(historical_spend_usd)
    proj_q = exact_expected_q.__floor__()

    assumptions = [
        f"linear_yield_floor:floor({res_usd}*{historical_qualifying_outcomes}/{historical_spend_usd})={proj_q}"
    ]

    proj_cpo_exact: Fraction | None = None
    proj_cpo_usd: Decimal | None = None
    if proj_q > 0:
        proj_cpo_exact = Fraction(res_usd) / Fraction(proj_q)
        proj_cpo_usd = fraction_to_worked_decimal(proj_cpo_exact, places=2)
    else:
        reasons.append("projected_outcomes_zero_cpo_undefined")

    proj_nv_exact: Fraction | None = None
    proj_nv_usd: Decimal | None = None
    if contribution_per_outcome_usd is not None:
        validate_finite_decimal(contribution_per_outcome_usd, context="contribution_per_outcome_usd", allow_negative=False)
        eff_inc = Decimal("0")
        if incentive_per_outcome_usd is not None:
            validate_finite_decimal(incentive_per_outcome_usd, context="incentive_per_outcome_usd", allow_negative=False)
            if contribution_includes_incentive:
                assumptions.append("incentive_already_included_in_signed_contribution_no_double_subtraction")
            else:
                eff_inc = incentive_per_outcome_usd
                assumptions.append(f"incentive_deducted_once_per_projected_outcome:{eff_inc}")
        proj_nv_exact = Fraction(proj_q) * (Fraction(contribution_per_outcome_usd) - Fraction(eff_inc)) - Fraction(res_usd)
        proj_nv_usd = fraction_to_worked_decimal(proj_nv_exact, places=2)
        if proj_nv_exact <= 0:
            reasons.append("nonpositive_projected_net_value")

    return ReservationForecast(
        ad_id=ad_id,
        scope_id=scope_id,
        status="projected",
        reservation_cents=reservation_cents,
        reservation_usd=res_usd,
        historical_spend_usd=historical_spend_usd,
        historical_qualifying_outcomes=historical_qualifying_outcomes,
        projected_outcomes=proj_q,
        contribution_per_outcome_usd=contribution_per_outcome_usd,
        incentive_per_outcome_usd=incentive_per_outcome_usd,
        contribution_includes_incentive=contribution_includes_incentive,
        projected_net_value_exact=proj_nv_exact,
        projected_net_value_usd=proj_nv_usd,
        projected_cost_per_outcome_exact=proj_cpo_exact,
        projected_cost_per_outcome_usd=proj_cpo_usd,
        assumptions=tuple(assumptions),
        reasons=tuple(reasons),
        supporting_source_ids=supporting_source_ids,
    )


def compute_bounds(
    case: CaseEvidence,
    terms: ResolvedTerms,
    *,
    performance: CasePerformanceReport | None = None,
) -> CaseBoundsReport:
    """Compute uncertainty bounds and reservation forecasts for all placements in `terms`.

    Public entry point for `code/policy/bounds.py`. Pure and deterministic.
    """
    perf = (
        validate_performance_report(case, performance)
        if performance is not None
        else reconstruct_performance(case)
    )
    if terms.case_id != case.case_id or terms.as_of != case.as_of:
        raise BoundsValidationError(
            f"ResolvedTerms header ({terms.case_id!r}, {terms.as_of}) != case ({case.case_id!r}, {case.as_of})."
        )

    perf_by_pair: dict[tuple[str, str], PlacementPerformance] = {
        (p.ad_id, p.scope_id): p for p in perf.placements
    }

    out: list[PlacementBounds] = []
    for pt in terms.placements:
        pl = perf_by_pair[(pt.ad_id, pt.scope_id)]

        # 1. Fixed-cohort uncertainty bounds (from cited `uncertainty_cohort` claim or pending secondary)
        cohort_claims = [vc for vc in pt.validated_claims if vc.claim.claim_type == "uncertainty_cohort"]
        cohort_res: CohortBoundsResult | None = None
        if cohort_claims:
            vc = cohort_claims[-1]
            cl = vc.claim
            n_val = int(cl.get_meta("denominator_n", str(pl.secondary.denominator or 0)) or "0")
            u_val = int(cl.get_meta("unresolved_u", str(cl.value)) or "0")
            k_str = cl.get_meta("known_events_k")
            k_val = int(k_str) if k_str is not None else None
            req_wc = (cl.get_meta("requires_worst_case", "true") or "true").lower() == "true"
            cohort_res = compute_fixed_cohort_bounds(
                denominator_n=n_val,
                unresolved_u=u_val,
                known_events_k=k_val,
                operator=terms.secondary_operator,
                limit_pct=terms.secondary_limit_pct,
                requires_worst_case=req_wc,
                supporting_source_ids=tuple(sorted(set(pl.supporting_source_ids) | {cl.source_id})),
            )
        elif pl.secondary.status == "pending":
            # Pending secondary without known (k, u) breakdown -> explicitly unresolved (blank != 0).
            cohort_res = compute_fixed_cohort_bounds(
                denominator_n=pl.secondary.denominator,
                unresolved_u=None,
                known_events_k=None,
                operator=terms.secondary_operator,
                limit_pct=terms.secondary_limit_pct,
                requires_worst_case=True,
                supporting_source_ids=pl.supporting_source_ids,
            )

        # 2. Explicit reservation forecast (when an indivisible block reservation is specified)
        forecast_res: ReservationForecast | None = None
        if pt.indivisible_block_cents is not None:
            forecast_res = compute_reservation_forecast(
                ad_id=pt.ad_id,
                scope_id=pt.scope_id,
                reservation_cents=pt.indivisible_block_cents,
                historical_spend_usd=pl.total_spend_usd,
                historical_qualifying_outcomes=pl.primary.qualifying_outcomes,
                historical_primary_status=pl.primary.status,
                contribution_per_outcome_usd=pt.signed_contribution_usd,
                incentive_per_outcome_usd=pt.incentive_cost_usd,
                contribution_includes_incentive=pt.contribution_includes_incentive,
                objective=terms.objective,
                supporting_source_ids=pt.supporting_source_ids,
            )

        out.append(
            PlacementBounds(
                ad_id=pt.ad_id,
                scope_id=pt.scope_id,
                cohort_bounds=cohort_res,
                reservation_forecast=forecast_res,
            )
        )

    return CaseBoundsReport(
        case_id=case.case_id,
        as_of=case.as_of,
        placements=tuple(out),
    )


def validate_case_bounds(
    case: CaseEvidence,
    terms: ResolvedTerms,
    bounds: CaseBoundsReport,
    *,
    performance: CasePerformanceReport | None = None,
) -> CaseBoundsReport:
    """[PHASE4-STEP3-1] Independently verify a caller-supplied `CaseBoundsReport` against `case` & `terms`.

    Bug prevented: previously `evaluate_options` trusted caller-supplied `bounds`
    without verifying `case_id`, `as_of`, placement membership, cohort bounds,
    or reservation forecasts against canonical inputs.
    """
    if not isinstance(bounds, CaseBoundsReport):
        raise BoundsValidationError(f"Expected CaseBoundsReport, got {type(bounds).__name__}.")
    validate_resolved_terms(case, terms, performance=performance)
    expected = compute_bounds(case, terms, performance=performance)
    if bounds != expected:
        raise BoundsValidationError(
            f"case={case.case_id}: supplied CaseBoundsReport does not match canonical bounds/forecasts."
        )
    return bounds
