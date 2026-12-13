"""Exact Phase 4 rollout allocation solver, counterfactual challenger, and feasibility validator.

Purpose:
    Given a scoped `CaseEvidence` (plus validated Phase 3 performance, Phase 4
    resolved terms, and uncertainty bounds), build the complete candidate set,
    solve for the exact optimal rollout allocation in integer cents, challenge
    each funded winner via counterfactual removal, validate the final plan
    independently against original terms, and emit a stable versioned handle.

Inputs:
    - `case: CaseEvidence`
    - Optional validated `performance: CasePerformanceReport`, `terms: ResolvedTerms`,
      `bounds: CaseBoundsReport`, `claims: Sequence[ClauseClaim]`, and
      `test_slots: Sequence[TestSlotSpec]`.

Outputs:
    `AllocationOptionsReport`: immutable options report containing exact
    cent allocations, unallocated balance, funded set, excluded/blocked rivals
    and reasons, tied alternatives, binding constraints, counterfactual
    challenges, post-rollout test feasibility, and a SHA-256 `option_handle`.

Important invariants:
    - Exact arithmetic: integer cents for money, exact `Fraction` for rates and
      objectives. Zero binary float comparisons, zero clipping to repair a
      constraint breach, and zero model-selected dollar amounts.
    - Always includes the zero-spend plan (`allocations = ()`, `unallocated = budget`).
      Never assumes spending all cash is optimal; withholds nonpositive net-value
      allocations.
    - Handles divisible linear placements, indivisible fixed blocks, minimum
      allocations, mutually exclusive (`at_most_one_group`) sets, mandatory
      rollouts, shared scope caps, ad-level caps, and local capacity limits
      via exact discrete enumeration + exact optimal divisible fill.
    - Deterministic tie rule: among demonstrably equivalent optima, prefers
      lower spend for identical objective (zero waste), then explicit
      `tie_preference_rank`, then canonical `(scope_id, ad_id)` order, logging
      every tied alternative explicitly.
    - `validate_allocation_plan` independently checks every constraint against
      original terms without trusting solver internals.
    - `verify_option_handle` detects stale handles whenever any operative input
      or rule version changes.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Mapping, Sequence

from context.case import CaseEvidence

from .bounds import CaseBoundsReport, PlacementBounds, compute_bounds, validate_case_bounds
from .feasibility import TestFeasibilityReport, TestSlotSpec, evaluate_test_slots
from .metrics import (
    CasePerformanceReport,
    PlacementPerformance,
    reconstruct_performance,
    validate_performance_report,
)
from .terms import (
    PHASE4_RULE_VERSION,
    ClauseClaim,
    PlacementTerms,
    ResolvedTerms,
    cents_to_usd,
    resolve_terms,
    validate_resolved_terms,
)

MAX_EXACT_DISCRETE_STATES = 200_000


class AllocationValidationError(ValueError):
    """Raised when an allocation plan violates budget, cap, eligibility, or handle invariants."""


@dataclass(frozen=True)
class CandidateAssessment:
    """Complete eligibility, rate, cap, and blocking assessment for one client placement."""

    ad_id: str
    scope_id: str
    eligible_for_funding: bool
    is_discrete: bool
    indivisible_block_cents: int | None
    min_allocation_cents: int | None
    max_ad_cents: int | None
    scope_max_cents: int | None
    remaining_capacity: int | None
    mandatory_rollout: bool
    exclusive_group_ids: tuple[str, ...]
    tie_preference_rank: int | None
    # Exact objective contribution per cent for divisible placements (or total for indivisible block).
    divisible_rate_per_cent: Fraction | None
    block_objective_value: Fraction | None
    blocking_reasons: tuple[str, ...]
    unresolved_reasons: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]
    future_announcement_ids: tuple[str, ...]


@dataclass(frozen=True)
class AllocationLine:
    """One strictly positive funded placement line in exact integer cents."""

    ad_id: str
    scope_id: str
    allocation_cents: int
    allocation_usd: Decimal
    binding_constraints: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class CounterfactualChallenge:
    """Best feasible alternative obtained by removing one funded winner from the candidate set."""

    removed_ad_id: str
    removed_scope_id: str
    alternative_allocations: tuple[AllocationLine, ...]
    alternative_unallocated_cents: int
    alternative_objective_exact: Fraction
    objective_delta_exact: Fraction  # winner_objective - alternative_objective (>= 0)
    summary: str
    # [PHASE4-STEP3-6] Preserve counterfactual optimality proof & truncation/infeasibility notes.
    alternative_optimality_proven: bool = True
    alternative_optimality_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanValidationResult:
    """Output of the independent feasibility validator `validate_allocation_plan`."""

    valid: bool
    violations: tuple[str, ...]


@dataclass(frozen=True)
class AllocationOptionsReport:
    """Complete immutable Phase 4 decision options report with versioned `option_handle`."""

    case_id: str
    as_of: date
    rule_version: str
    input_fingerprint: str
    option_handle: str
    objective: str
    budget_cents: int
    budget_usd: Decimal
    # "funded" | "valid_zero_spend" | "incomplete_evidence_zero_spend"
    plan_status: str
    optimality_proven: bool
    optimality_notes: tuple[str, ...]
    allocations: tuple[AllocationLine, ...]
    unallocated_cents: int
    unallocated_usd: Decimal
    objective_value_exact: Fraction
    candidates: tuple[CandidateAssessment, ...]
    excluded_rivals: tuple[CandidateAssessment, ...]
    tied_alternatives: tuple[tuple[AllocationLine, ...], ...]
    binding_constraints: tuple[str, ...]
    counterfactuals: tuple[CounterfactualChallenge, ...]
    missing_evidence: tuple[str, ...]
    conflicts: tuple[str, ...]
    test_feasibility: TestFeasibilityReport | None
    validation: PlanValidationResult
    supporting_source_ids: tuple[str, ...]
    future_announcement_ids: tuple[str, ...]


def compute_option_handle(
    *,
    rule_version: str,
    input_fingerprint: str,
    allocations: Sequence[AllocationLine],
    unallocated_cents: int,
) -> str:
    """Compute a deterministic SHA-256 handle binding the plan to exact inputs and rule version."""
    payload = {
        "rule_version": rule_version,
        "input_fingerprint": input_fingerprint,
        "allocations": [
            {"ad_id": a.ad_id, "scope_id": a.scope_id, "cents": a.allocation_cents}
            for a in sorted(allocations, key=lambda x: (x.scope_id, x.ad_id))
        ],
        "unallocated_cents": unallocated_cents,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def verify_option_handle(report: AllocationOptionsReport, current_terms: ResolvedTerms) -> bool:
    """Return True iff `report.option_handle` matches `current_terms` and `PHASE4_RULE_VERSION`."""
    if report.rule_version != PHASE4_RULE_VERSION or report.input_fingerprint != current_terms.input_fingerprint:
        return False
    expected = compute_option_handle(
        rule_version=PHASE4_RULE_VERSION,
        input_fingerprint=current_terms.input_fingerprint,
        allocations=report.allocations,
        unallocated_cents=report.unallocated_cents,
    )
    return report.option_handle == expected


def _assess_candidate(
    terms: ResolvedTerms,
    pt: PlacementTerms,
    pl: PlacementPerformance,
    pb: PlacementBounds,
) -> CandidateAssessment:
    """Evaluate eligibility, exact objective rate, and blocking reasons for one client placement."""
    blocking: list[str] = []
    unresolved: list[str] = list(pt.unresolved_obligations)

    # 1. Structural scope, creative, language, market, and active-limit checks
    if not pt.scope_eligible:
        blocking.append("ineligible_scope")
    if pt.scope_max_spend_cents is not None and pt.scope_max_spend_cents == 0:
        blocking.append("scope_cap_zero")
    if pt.ad_max_spend_cents is not None and pt.ad_max_spend_cents == 0:
        blocking.append("active_ad_limit_zero_spend")
    if pt.remaining_capacity is not None and pt.remaining_capacity == 0:
        blocking.append("active_ad_limit_zero_local_capacity")
    if pt.limit_resolution is not None and pt.limit_resolution.has_conflict:
        blocking.append("conflicting_active_ad_limits")
    if pt.creative_blocked:
        blocking.append("creative_restriction_blocked")
    if pt.creative_pending_requirements:
        blocking.append("pending_creative_requirement")
    if pt.language_mismatch_reasons:
        blocking.extend(pt.language_mismatch_reasons)
    if pt.market_mismatch_reasons:
        blocking.extend(pt.market_mismatch_reasons)
    if pt.unresolved_obligations:
        blocking.append("unresolved_term_obligations")

    # 2. Secondary guardrail & fixed-cohort uncertainty authorization check
    sec = pl.secondary
    cb = pb.cohort_bounds
    if sec.status == "confirmed":
        if sec.meets_limit is not True:
            blocking.append(f"failed_secondary_guardrail:{sec.name}({sec.formatted_value}%_{sec.operator}_{sec.limit_pct}%)")
    elif cb is not None:
        if not cb.authorized_under_policy:
            blocking.append(f"secondary_uncertainty_not_authorized:{cb.authorization_state}")
    else:
        blocking.append(f"secondary_not_confirmed:{sec.status}")

    # 3. Primary metric & objective rate / reservation forecast check
    pri = pl.primary
    div_rate: Fraction | None = None
    block_val: Fraction | None = None
    h_spend_cents = int((pl.total_spend_usd * Decimal("100")).to_integral_value())

    if pt.indivisible_block_cents is not None:
        # Indivisible fixed block uses explicit reservation forecast when available.
        rf = pb.reservation_forecast
        if rf is None or rf.status != "projected":
            blocking.append(f"reservation_forecast_unavailable:{rf.reasons if rf else ('no_forecast',)}")
        else:
            if terms.objective == "net_value":
                if rf.projected_net_value_exact is None:
                    blocking.append("missing_projected_net_value")
                elif rf.projected_net_value_exact <= 0 and not pt.mandatory_rollout:
                    blocking.append(f"nonpositive_projected_net_value:{rf.projected_net_value_usd}")
                else:
                    block_val = rf.projected_net_value_exact
            else:
                # cost_per_outcome or max_confirmed_outcomes -> projected whole outcomes from block
                if rf.projected_outcomes is None or rf.projected_outcomes <= 0:
                    blocking.append("zero_projected_outcomes_for_block")
                else:
                    block_val = Fraction(rf.projected_outcomes, 1)
        # Verify block itself fits inside scope & ad caps
        if pt.scope_max_spend_cents is not None and pt.indivisible_block_cents > pt.scope_max_spend_cents:
            blocking.append("indivisible_block_exceeds_scope_cap")
        if pt.ad_max_spend_cents is not None and pt.indivisible_block_cents > pt.ad_max_spend_cents:
            blocking.append("indivisible_block_exceeds_ad_cap")
        if pt.indivisible_block_cents > terms.budget_cents:
            blocking.append("indivisible_block_exceeds_budget")
    else:
        # Divisible linear placement
        if pri.status != "confirmed" or pri.qualifying_outcomes is None:
            blocking.append(f"primary_not_confirmed:{pri.status}")
        elif h_spend_cents <= 0:
            blocking.append("zero_historical_spend_cannot_project_linear_rate")
        else:
            q = pri.qualifying_outcomes
            if terms.objective in ("cost_per_outcome", "max_confirmed_outcomes"):
                if q <= 0:
                    blocking.append("zero_qualifying_outcomes")
                else:
                    # Exact outcomes per cent: higher q/H_cents == lower CPO and higher outcomes per dollar!
                    div_rate = Fraction(q, h_spend_cents)
            else:  # net_value
                if pt.signed_contribution_usd is None:
                    blocking.append("missing_signed_contribution_for_net_value")
                else:
                    eff_inc = (
                        Decimal("0")
                        if (pt.incentive_cost_usd is None or pt.contribution_includes_incentive)
                        else pt.incentive_cost_usd
                    )
                    net_per_hist = Fraction(q) * (Fraction(pt.signed_contribution_usd) - Fraction(eff_inc)) - Fraction(pl.total_spend_usd)
                    # Convert to net USD per cent spent: net_per_hist / h_spend_cents
                    div_rate = net_per_hist / Fraction(h_spend_cents)
                    if div_rate <= 0 and not pt.mandatory_rollout:
                        blocking.append("nonpositive_incremental_net_value")

        # Validate min_allocation against caps
        if pt.min_allocation_cents is not None:
            if pt.scope_max_spend_cents is not None and pt.min_allocation_cents > pt.scope_max_spend_cents:
                blocking.append("min_allocation_exceeds_scope_cap")
            if pt.ad_max_spend_cents is not None and pt.min_allocation_cents > pt.ad_max_spend_cents:
                blocking.append("min_allocation_exceeds_ad_cap")
            if pt.min_allocation_cents > terms.budget_cents:
                blocking.append("min_allocation_exceeds_budget")

    eligible = len(blocking) == 0
    is_discrete = (
        pt.indivisible_block_cents is not None
        or pt.min_allocation_cents is not None
        or bool(pt.exclusive_group_ids)
        or pt.mandatory_rollout
    )

    return CandidateAssessment(
        ad_id=pt.ad_id,
        scope_id=pt.scope_id,
        eligible_for_funding=eligible,
        is_discrete=is_discrete,
        indivisible_block_cents=pt.indivisible_block_cents,
        min_allocation_cents=pt.min_allocation_cents,
        max_ad_cents=pt.ad_max_spend_cents,
        scope_max_cents=pt.scope_max_spend_cents,
        remaining_capacity=pt.remaining_capacity,
        mandatory_rollout=pt.mandatory_rollout,
        exclusive_group_ids=pt.exclusive_group_ids,
        tie_preference_rank=pt.tie_preference_rank,
        divisible_rate_per_cent=div_rate,
        block_objective_value=block_val,
        blocking_reasons=tuple(dict.fromkeys(blocking)),
        unresolved_reasons=tuple(dict.fromkeys(unresolved)),
        supporting_source_ids=pt.supporting_source_ids,
        future_announcement_ids=pt.future_announcement_ids,
    )


def _optimal_divisible_fill(
    divisible_cands: Sequence[CandidateAssessment],
    *,
    rem_budget: int,
    rem_scope_caps: dict[str, int | None],
    already_allocated: dict[tuple[str, str], int],
    objective: str,
) -> tuple[dict[tuple[str, str], int], Fraction, list[dict[tuple[str, str], int]]]:
    """Fill remaining budget across linear divisible placements in exact descending rate order.

    Returns `(final_alloc_map, added_objective_exact, tied_alloc_maps)`.
    For exact rate ties where remaining budget/cap cannot fund all tied
    candidates simultaneously, chooses deterministically by `(tie_preference_rank,
    scope_id, ad_id)` and records the equivalent tied split/alternative!
    """
    alloc = dict(already_allocated)
    if rem_budget <= 0 or not divisible_cands:
        return alloc, Fraction(0), []

    # Sort descending by exact Fraction rate, then tie_preference_rank (lower is preferred, None last), then (scope_id, ad_id).
    def sort_key(c: CandidateAssessment) -> tuple[Fraction, int, int, str, str]:
        assert c.divisible_rate_per_cent is not None
        pref_flag = 0 if c.tie_preference_rank is not None else 1
        pref_val = c.tie_preference_rank if c.tie_preference_rank is not None else 0
        return (-c.divisible_rate_per_cent, pref_flag, pref_val, c.scope_id, c.ad_id)

    ordered = sorted(divisible_cands, key=sort_key)
    added_obj = Fraction(0)
    ties: list[dict[tuple[str, str], int]] = []

    # Group by identical (rate, tie_preference_rank) to detect true ties cleanly.
    i = 0
    while i < len(ordered) and rem_budget > 0:
        rate = ordered[i].divisible_rate_per_cent
        assert rate is not None
        if rate <= 0:
            break
        pref = ordered[i].tie_preference_rank
        j = i + 1
        while j < len(ordered) and ordered[j].divisible_rate_per_cent == rate and ordered[j].tie_preference_rank == pref:
            j += 1
        group = ordered[i:j]

        # Check if group has a true tie (more than 1 candidate competing for scarce budget/scope cap)
        if len(group) > 1:
            max_group_take = 0
            for c in group:
                cur_a = alloc.get((c.ad_id, c.scope_id), 0)
                ad_rem = (c.max_ad_cents - cur_a) if c.max_ad_cents is not None else rem_budget
                sc_cap = rem_scope_caps.get(c.scope_id)
                sc_rem = sc_cap if sc_cap is not None else rem_budget
                max_group_take += max(0, min(rem_budget, ad_rem, sc_rem))
            if max_group_take > rem_budget:
                # Record reversed-order alternative as a demonstrably equivalent tied optimum
                alt_alloc = dict(alloc)
                alt_rem_b = rem_budget
                alt_rem_sc = dict(rem_scope_caps)
                for c in reversed(group):
                    if alt_rem_b <= 0:
                        break
                    cur_a = alt_alloc.get((c.ad_id, c.scope_id), 0)
                    ad_rem = (c.max_ad_cents - cur_a) if c.max_ad_cents is not None else alt_rem_b
                    sc_cap = alt_rem_sc.get(c.scope_id)
                    sc_rem = sc_cap if sc_cap is not None else alt_rem_b
                    take = max(0, min(alt_rem_b, ad_rem, sc_rem))
                    if take > 0:
                        alt_alloc[(c.ad_id, c.scope_id)] = cur_a + take
                        alt_rem_b -= take
                        if sc_cap is not None:
                            alt_rem_sc[c.scope_id] = sc_cap - take
                if alt_alloc != alloc:
                    ties.append(alt_alloc)

        # Deterministic canonical fill across the group: (scope_id, ad_id) order
        for c in group:
            if rem_budget <= 0:
                break
            cur_a = alloc.get((c.ad_id, c.scope_id), 0)
            ad_rem = (c.max_ad_cents - cur_a) if c.max_ad_cents is not None else rem_budget
            sc_cap = rem_scope_caps.get(c.scope_id)
            sc_rem = sc_cap if sc_cap is not None else rem_budget
            take = max(0, min(rem_budget, ad_rem, sc_rem))
            if take > 0:
                alloc[(c.ad_id, c.scope_id)] = cur_a + take
                rem_budget -= take
                if sc_cap is not None:
                    rem_scope_caps[c.scope_id] = sc_cap - take
                added_obj += Fraction(take) * rate
        i = j

    return alloc, added_obj, ties


def _solve_exact_rollout(
    candidates: Sequence[CandidateAssessment],
    *,
    budget_cents: int,
    scope_caps: Mapping[str, int | None],
    objective: str,
    max_discrete_states: int = MAX_EXACT_DISCRETE_STATES,
) -> tuple[dict[tuple[str, str], int], Fraction, list[dict[tuple[str, str], int]], bool, tuple[str, ...]]:
    """Exact rollout optimizer over mixed discrete blocks/exclusivity + divisible linear placements.

    Returns `(best_alloc_map, best_objective_exact, tied_maps, optimality_proven, notes)`.
    Always considers the zero-spend plan (unless a mandatory rollout exists).
    """
    eligible = [c for c in candidates if c.eligible_for_funding]
    discrete = sorted((c for c in eligible if c.is_discrete), key=lambda c: (c.scope_id, c.ad_id))
    pure_div = sorted((c for c in eligible if not c.is_discrete), key=lambda c: (c.scope_id, c.ad_id))

    # If any mandatory candidate is ineligible, no feasible plan satisfies mandatory rollout!
    mandatory_ineligible = [c for c in candidates if c.mandatory_rollout and not c.eligible_for_funding]
    if mandatory_ineligible:
        return {}, Fraction(0), [], True, (
            f"mandatory_rollout_ineligible:{[(c.ad_id, c.scope_id) for c in mandatory_ineligible]}",
        )

    best_alloc: dict[tuple[str, str], int] | None = None
    best_obj: Fraction | None = None
    best_spend: int = budget_cents + 1
    best_pref_key: tuple[tuple[int, int, str, str], ...] = ()
    tied_maps: list[dict[tuple[str, str], int]] = []
    states_explored = 0
    optimality_proven = True
    notes: list[str] = []

    def _plan_tie_key(alloc_map: Mapping[tuple[str, str], int], cand_map: Mapping[tuple[str, str], CandidateAssessment]) -> tuple[tuple[int, int, str, str], ...]:
        funded = []
        for (aid, sid), cents in sorted(alloc_map.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if cents > 0:
                c = cand_map[(aid, sid)]
                pf = 0 if c.tie_preference_rank is not None else 1
                pv = c.tie_preference_rank if c.tie_preference_rank is not None else 0
                funded.append((pf, pv, sid, aid))
        return tuple(funded)

    cand_by_pair = {(c.ad_id, c.scope_id): c for c in eligible}

    def _evaluate_leaf(
        chosen_discrete: list[CandidateAssessment],
        rem_b: int,
        rem_sc: dict[str, int | None],
    ) -> None:
        nonlocal best_alloc, best_obj, best_spend, best_pref_key, tied_maps
        base_alloc: dict[tuple[str, str], int] = {}
        base_obj = Fraction(0)
        extra_divisible: list[CandidateAssessment] = list(pure_div)

        for c in chosen_discrete:
            if c.indivisible_block_cents is not None:
                base_alloc[(c.ad_id, c.scope_id)] = c.indivisible_block_cents
                assert c.block_objective_value is not None
                base_obj += c.block_objective_value
            else:
                # Discrete because of min_allocation, exclusive_group, or mandatory_rollout (divisible above min!)
                min_c = c.min_allocation_cents if c.min_allocation_cents is not None else 0
                if min_c > 0:
                    base_alloc[(c.ad_id, c.scope_id)] = min_c
                    assert c.divisible_rate_per_cent is not None
                    base_obj += Fraction(min_c) * c.divisible_rate_per_cent
                if c.divisible_rate_per_cent is not None:
                    extra_divisible.append(c)

        final_alloc, div_obj, div_ties = _optimal_divisible_fill(
            extra_divisible,
            rem_budget=rem_b,
            rem_scope_caps=dict(rem_sc),
            already_allocated=base_alloc,
            objective=objective,
        )
        # Filter zero entries cleanly
        final_alloc = {k: v for k, v in final_alloc.items() if v > 0}
        # Mandatory divisible placements with min_allocation=0 must still receive > 0 cents!
        for c in chosen_discrete:
            if c.mandatory_rollout and final_alloc.get((c.ad_id, c.scope_id), 0) <= 0:
                return

        total_obj = base_obj + div_obj
        total_spend = sum(final_alloc.values())
        tkey = _plan_tie_key(final_alloc, cand_by_pair)

        if best_obj is None or total_obj > best_obj:
            best_obj = total_obj
            best_alloc = final_alloc
            best_spend = total_spend
            best_pref_key = tkey
            tied_maps = [m for m in div_ties if m != final_alloc]
        elif total_obj == best_obj:
            # Prefer strictly less spend for identical objective (zero wasted dollars).
            if total_spend < best_spend:
                best_alloc = final_alloc
                best_spend = total_spend
                best_pref_key = tkey
                tied_maps = [m for m in div_ties if m != final_alloc]
            elif total_spend == best_spend:
                if tkey < best_pref_key:
                    if best_alloc is not None and best_alloc != final_alloc:
                        tied_maps.append(best_alloc)
                    best_alloc = final_alloc
                    best_pref_key = tkey
                elif best_alloc != final_alloc and final_alloc not in tied_maps:
                    tied_maps.append(final_alloc)

    def _dfs(
        idx: int,
        chosen: list[CandidateAssessment],
        rem_b: int,
        rem_sc: dict[str, int | None],
        used_groups: set[str],
    ) -> None:
        nonlocal states_explored, optimality_proven
        if states_explored >= max_discrete_states:
            optimality_proven = False
            return
        if idx == len(discrete):
            states_explored += 1
            _evaluate_leaf(chosen, rem_b, rem_sc)
            return

        c = discrete[idx]
        # Branch 1: Include c (if feasible under remaining budget, scope cap, and exclusive groups)
        req_cents = (
            c.indivisible_block_cents
            if c.indivisible_block_cents is not None
            else (c.min_allocation_cents if c.min_allocation_cents is not None else 0)
        )
        sc_cap = rem_sc.get(c.scope_id)
        group_conflict = any(g in used_groups for g in c.exclusive_group_ids)
        if not group_conflict and req_cents <= rem_b and (sc_cap is None or req_cents <= sc_cap):
            next_sc = dict(rem_sc)
            if sc_cap is not None:
                next_sc[c.scope_id] = sc_cap - req_cents
            next_groups = used_groups | set(c.exclusive_group_ids)
            chosen.append(c)
            _dfs(idx + 1, chosen, rem_b - req_cents, next_sc, next_groups)
            chosen.pop()

        # Branch 2: Exclude c (permitted unless mandatory_rollout is True)
        if not c.mandatory_rollout:
            _dfs(idx + 1, chosen, rem_b, rem_sc, used_groups)

    _dfs(0, [], budget_cents, dict(scope_caps), set())

    if not optimality_proven:
        notes.append(f"discrete_search_state_limit_reached:{max_discrete_states}")
    if best_alloc is None or best_obj is None:
        return {}, Fraction(0), [], optimality_proven, tuple(notes + ["no_feasible_positive_plan"])
    return best_alloc, best_obj, tied_maps, optimality_proven, tuple(notes)


def validate_allocation_plan(
    terms: ResolvedTerms,
    candidates: Sequence[CandidateAssessment],
    allocations: Sequence[AllocationLine],
    unallocated_cents: int,
) -> PlanValidationResult:
    """Independent feasibility validator checking a rollout plan against original resolved terms.

    Never mutates or clips allocations. Rejects duplicate placements, non-positive
    or non-integer cents, budget imbalance, scope/ad cap breaches, blocked/ineligible
    funding, exclusive-group breaches, missing mandatory rollouts, and invalid
    block/minimum amounts.
    """
    violations: list[str] = []
    if isinstance(unallocated_cents, bool) or not isinstance(unallocated_cents, int) or unallocated_cents < 0:
        violations.append(f"invalid_unallocated_cents:{unallocated_cents!r}")

    cand_by_pair = {(c.ad_id, c.scope_id): c for c in candidates}
    # [PHASE4-STEP3-6] Reconcile operative constraints directly against original
    # validated `terms.placements` rather than trusting `candidates` metadata alone.
    terms_by_pair = {(pt.ad_id, pt.scope_id): pt for pt in terms.placements}
    scope_caps = dict(terms.scope_max_spend_cents)
    seen_pairs: set[tuple[str, str]] = set()
    spend_by_scope: dict[str, int] = defaultdict(int)
    funded_by_group: dict[str, list[tuple[str, str]]] = defaultdict(list)
    total_allocated = 0

    for line in allocations:
        pair = (line.ad_id, line.scope_id)
        if pair in seen_pairs:
            violations.append(f"duplicate_placement:{pair}")
        seen_pairs.add(pair)

        if isinstance(line.allocation_cents, bool) or not isinstance(line.allocation_cents, int) or line.allocation_cents <= 0:
            violations.append(f"nonpositive_or_invalid_allocation_cents:{pair}:{line.allocation_cents!r}")
            continue

        total_allocated += line.allocation_cents
        spend_by_scope[line.scope_id] += line.allocation_cents

        cand = cand_by_pair.get(pair)
        pt = terms_by_pair.get(pair)
        if cand is None or pt is None:
            violations.append(f"unknown_or_foreign_or_peer_placement:{pair}")
            continue
        if not cand.eligible_for_funding or not pt.scope_eligible or pt.creative_blocked or pt.unresolved_obligations:
            violations.append(f"funded_blocked_or_ineligible_placement:{pair}:{cand.blocking_reasons}")
        eff_ad_cap = pt.ad_max_spend_cents if pt.ad_max_spend_cents is not None else cand.max_ad_cents
        if eff_ad_cap is not None and line.allocation_cents > eff_ad_cap:
            violations.append(f"exceeds_ad_cap:{pair}:{line.allocation_cents}>{eff_ad_cap}")
        eff_block = pt.indivisible_block_cents if pt.indivisible_block_cents is not None else cand.indivisible_block_cents
        if eff_block is not None and line.allocation_cents != eff_block:
            violations.append(
                f"violates_indivisible_block:{pair}:{line.allocation_cents}!={eff_block}"
            )
        eff_min = pt.min_allocation_cents if pt.min_allocation_cents is not None else cand.min_allocation_cents
        if eff_min is not None and line.allocation_cents < eff_min:
            violations.append(
                f"below_min_allocation:{pair}:{line.allocation_cents}<{eff_min}"
            )
        for gid in pt.exclusive_group_ids:
            funded_by_group[gid].append(pair)

    # Budget balance invariant: sum(allocations) + unallocated == request budget (no test fee inside!)
    if isinstance(unallocated_cents, int) and not isinstance(unallocated_cents, bool):
        if total_allocated + unallocated_cents != terms.budget_cents:
            violations.append(
                f"budget_imbalance:allocated({total_allocated})+unallocated({unallocated_cents})!=budget({terms.budget_cents})"
            )
    if total_allocated > terms.budget_cents:
        violations.append(f"overspend:allocated({total_allocated})>budget({terms.budget_cents})")

    # Shared scope cap invariant across all funded ads in each scope
    for sid, sc_spend in sorted(spend_by_scope.items()):
        sc_cap = scope_caps.get(sid)
        if sc_cap is not None and sc_spend > sc_cap:
            violations.append(f"exceeds_shared_scope_cap:{sid}:{sc_spend}>{sc_cap}")

    # Mutually exclusive group invariant
    for gid, members in sorted(funded_by_group.items()):
        if len(members) > 1:
            violations.append(f"violates_at_most_one_group:{gid}:{members}")

    # Mandatory rollout invariant (check BOTH eligible missing rollouts AND
    # blocked/ineligible mandatory placements that forbid any positive rollout).
    for pt in terms.placements:
        pair = (pt.ad_id, pt.scope_id)
        cand = cand_by_pair.get(pair)
        if pt.mandatory_rollout:
            if cand is not None and cand.eligible_for_funding and pair not in seen_pairs:
                violations.append(f"missed_mandatory_rollout:{pair}")
            elif (cand is None or not cand.eligible_for_funding) and total_allocated > 0:
                violations.append(f"mandatory_rollout_ineligible_with_nonzero_plan:{pair}")

    return PlanValidationResult(valid=len(violations) == 0, violations=tuple(violations))


def _build_allocation_lines(
    alloc_map: Mapping[tuple[str, str], int],
    cand_by_pair: Mapping[tuple[str, str], CandidateAssessment],
    *,
    budget_cents: int,
    scope_caps: Mapping[str, int | None],
) -> tuple[AllocationLine, ...]:
    """Convert raw cent map to deterministic `AllocationLine` tuple with binding-constraint tags."""
    total_alloc = sum(alloc_map.values())
    spend_by_scope: dict[str, int] = defaultdict(int)
    for (_, sid), cents in alloc_map.items():
        spend_by_scope[sid] += cents

    lines: list[AllocationLine] = []
    for (aid, sid), cents in sorted(alloc_map.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if cents <= 0:
            continue
        c = cand_by_pair[(aid, sid)]
        binding: list[str] = []
        if c.indivisible_block_cents is not None and cents == c.indivisible_block_cents:
            binding.append(f"indivisible_block:{cents}")
        if c.max_ad_cents is not None and cents == c.max_ad_cents:
            binding.append(f"ad_cap:{cents}")
        sc_cap = scope_caps.get(sid)
        if sc_cap is not None and spend_by_scope[sid] == sc_cap:
            binding.append(f"scope_cap:{sid}:{sc_cap}")
        if total_alloc == budget_cents:
            binding.append(f"case_budget:{budget_cents}")
        lines.append(
            AllocationLine(
                ad_id=aid,
                scope_id=sid,
                allocation_cents=cents,
                allocation_usd=cents_to_usd(cents),
                binding_constraints=tuple(binding),
                supporting_source_ids=c.supporting_source_ids,
            )
        )
    return tuple(lines)


def evaluate_options(
    case: CaseEvidence,
    *,
    performance: CasePerformanceReport | None = None,
    terms: ResolvedTerms | None = None,
    bounds: CaseBoundsReport | None = None,
    claims: Sequence[ClauseClaim] = (),
    test_slots: Sequence[TestSlotSpec] = (),
    max_discrete_states: int = MAX_EXACT_DISCRETE_STATES,
) -> AllocationOptionsReport:
    """Build full candidate set, optimize rollout, challenge winners, and evaluate post-rollout tests.

    Public entry point for `code/policy/allocation.py`. Pure and deterministic.
    """
    perf = (
        validate_performance_report(case, performance)
        if performance is not None
        else reconstruct_performance(case)
    )
    # [PHASE4-STEP3-1] Validate caller-supplied `terms` and `bounds` against canonical
    # case inputs before solving so altered budgets, caps, objectives, claims, or
    # bounds can never bypass request integrity.
    resolved = (
        validate_resolved_terms(case, terms, performance=perf, claims=(claims if claims else None))
        if terms is not None
        else resolve_terms(case, performance=perf, claims=claims)
    )
    bounds_rep = (
        validate_case_bounds(case, resolved, bounds, performance=perf)
        if bounds is not None
        else compute_bounds(case, resolved, performance=perf)
    )

    perf_by_pair = {(p.ad_id, p.scope_id): p for p in perf.placements}
    bounds_by_pair = {(p.ad_id, p.scope_id): p for p in bounds_rep.placements}
    scope_caps = dict(resolved.scope_max_spend_cents)

    candidates = tuple(
        _assess_candidate(
            resolved,
            pt,
            perf_by_pair[(pt.ad_id, pt.scope_id)],
            bounds_by_pair[(pt.ad_id, pt.scope_id)],
        )
        for pt in resolved.placements
    )
    cand_by_pair = {(c.ad_id, c.scope_id): c for c in candidates}

    best_map, best_obj, raw_ties, opt_proven, opt_notes = _solve_exact_rollout(
        candidates,
        budget_cents=resolved.budget_cents,
        scope_caps=scope_caps,
        objective=resolved.objective,
        max_discrete_states=max_discrete_states,
    )

    alloc_lines = _build_allocation_lines(
        best_map, cand_by_pair, budget_cents=resolved.budget_cents, scope_caps=scope_caps
    )
    unallocated_cents = resolved.budget_cents - sum(a.allocation_cents for a in alloc_lines)

    # Independent feasibility validation against original terms (never clips violations!)
    val_res = validate_allocation_plan(resolved, candidates, alloc_lines, unallocated_cents)
    if not val_res.valid:
        raise AllocationValidationError(
            f"case={case.case_id}: solver produced invalid rollout plan: {val_res.violations}"
        )

    # Counterfactual challenge: remove each funded winner, re-solve, validate,
    # and preserve optimality/truncation/infeasibility flags explicitly.
    counterfactuals: list[CounterfactualChallenge] = []
    for line in alloc_lines:
        reduced_cands = [c for c in candidates if (c.ad_id, c.scope_id) != (line.ad_id, line.scope_id)]
        alt_map, alt_obj, _, alt_opt_proven, alt_opt_notes = _solve_exact_rollout(
            reduced_cands,
            budget_cents=resolved.budget_cents,
            scope_caps=scope_caps,
            objective=resolved.objective,
            max_discrete_states=max_discrete_states,
        )
        alt_lines = _build_allocation_lines(
            alt_map, cand_by_pair, budget_cents=resolved.budget_cents, scope_caps=scope_caps
        )
        alt_unalloc = resolved.budget_cents - sum(a.allocation_cents for a in alt_lines)
        cf_terms = replace(
            resolved,
            placements=tuple(pt for pt in resolved.placements if (pt.ad_id, pt.scope_id) != (line.ad_id, line.scope_id)),
        )
        cf_val = validate_allocation_plan(cf_terms, reduced_cands, alt_lines, alt_unalloc)
        if not cf_val.valid:
            raise AllocationValidationError(
                f"case={case.case_id}: counterfactual removing ({line.ad_id},{line.scope_id}) invalid: {cf_val.violations}"
            )
        delta = best_obj - alt_obj
        alt_desc = (
            ", ".join(f"({a.ad_id},{a.scope_id})=${a.allocation_usd}" for a in alt_lines)
            if alt_lines
            else "zero_spend"
        )
        if not alt_opt_proven:
            cf_summary = (
                f"without ({line.ad_id},{line.scope_id}): unproven_search_truncated_alt=[{alt_desc}], "
                f"delta={delta}, notes={list(alt_opt_notes)}"
            )
        elif any("mandatory_rollout_ineligible" in n or "no_feasible_positive_plan" in n for n in alt_opt_notes):
            cf_summary = (
                f"without ({line.ad_id},{line.scope_id}): infeasible_or_zero_alt=[{alt_desc}], "
                f"delta={delta}, notes={list(alt_opt_notes)}"
            )
        else:
            cf_summary = f"without ({line.ad_id},{line.scope_id}): best_alt=[{alt_desc}], delta={delta}"
        counterfactuals.append(
            CounterfactualChallenge(
                removed_ad_id=line.ad_id,
                removed_scope_id=line.scope_id,
                alternative_allocations=alt_lines,
                alternative_unallocated_cents=alt_unalloc,
                alternative_objective_exact=alt_obj,
                objective_delta_exact=delta,
                summary=cf_summary,
                alternative_optimality_proven=alt_opt_proven,
                alternative_optimality_notes=alt_opt_notes,
            )
        )

    # Build tied alternatives, excluded rivals, missing evidence, conflicts, and binding constraints
    tied_lines = tuple(
        _build_allocation_lines(tm, cand_by_pair, budget_cents=resolved.budget_cents, scope_caps=scope_caps)
        for tm in raw_ties
    )
    funded_pairs = {(a.ad_id, a.scope_id) for a in alloc_lines}
    excluded_rivals = tuple(c for c in candidates if (c.ad_id, c.scope_id) not in funded_pairs)
    all_binding = tuple(dict.fromkeys(b for a in alloc_lines for b in a.binding_constraints))
    missing_ev = tuple(dict.fromkeys(u for c in candidates for u in c.unresolved_reasons))
    conflicts = tuple(
        f"({pt.ad_id},{pt.scope_id}):conflicting_active_ad_limits:{list(pt.limit_resolution.conflicting_limit_ids)}"
        for pt in resolved.placements
        if pt.limit_resolution is not None and pt.limit_resolution.has_conflict
    )

    if alloc_lines:
        plan_status = "funded"
    elif missing_ev or conflicts:
        plan_status = "incomplete_evidence_zero_spend"
    else:
        plan_status = "valid_zero_spend"

    # Evaluate post-rollout test slots strictly against `unallocated_cents`
    test_rep = (
        evaluate_test_slots(case, unallocated_cents, test_slots, terms=resolved)
        if test_slots
        else None
    )

    handle = compute_option_handle(
        rule_version=PHASE4_RULE_VERSION,
        input_fingerprint=resolved.input_fingerprint,
        allocations=alloc_lines,
        unallocated_cents=unallocated_cents,
    )

    supp_ids = tuple(
        sorted(
            {case.case_id}
            | {sid for a in alloc_lines for sid in a.supporting_source_ids}
            | {sid for c in candidates for sid in c.supporting_source_ids}
        )
    )
    future_ids = tuple(sorted({fid for c in candidates for fid in c.future_announcement_ids}))

    return AllocationOptionsReport(
        case_id=case.case_id,
        as_of=case.as_of,
        rule_version=PHASE4_RULE_VERSION,
        input_fingerprint=resolved.input_fingerprint,
        option_handle=handle,
        objective=resolved.objective,
        budget_cents=resolved.budget_cents,
        budget_usd=cents_to_usd(resolved.budget_cents),
        plan_status=plan_status,
        optimality_proven=opt_proven,
        optimality_notes=opt_notes,
        allocations=alloc_lines,
        unallocated_cents=unallocated_cents,
        unallocated_usd=cents_to_usd(unallocated_cents),
        objective_value_exact=best_obj,
        candidates=candidates,
        excluded_rivals=excluded_rivals,
        tied_alternatives=tied_lines,
        binding_constraints=all_binding,
        counterfactuals=tuple(counterfactuals),
        missing_evidence=missing_ev,
        conflicts=conflicts,
        test_feasibility=test_rep,
        validation=val_res,
        supporting_source_ids=supp_ids,
        future_announcement_ids=future_ids,
    )
