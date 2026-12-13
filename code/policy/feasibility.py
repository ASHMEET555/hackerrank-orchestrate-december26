"""Post-rollout test feasibility evaluation: budget, sample supply, throughput, and calendar.

Purpose:
    Evaluate proposed experiment slots strictly against the chosen rollout's
    remaining unallocated balance (`available_for_test_cents`), distinct
    recipient supply, daily delivery throughput, start/clearance rules,
    review/reporting delays, and any explicit test-result deadline.

Inputs:
    - `case: CaseEvidence`
    - `available_for_test_cents: int` (post-rollout remaining budget in exact
      integer cents; never reduces mandatory rollout to fund a test)
    - `test_slots: Sequence[TestSlotSpec]` (structured slot specifications)
    - Optional `terms: ResolvedTerms`

Outputs:
    `TestFeasibilityReport`: immutable per-slot cost, sample, calendar, and
    executability verdicts, plus deduplicated obligation tracking and mutually
    exclusive group summaries.

Important invariants:
    - Exact integer cents for all money; catches exact equality and 1-cent
      shortfalls cleanly.
    - Distinguishes `pricing_mode="per_arm"` (`num_arms * unit_price + fees`)
      from `pricing_mode="total"` (`unit_price + fees`) and applies one-time
      fees ONCE (never duplicated per arm).
    - Deduplicates identical slot obligations repeated across multiple ads via
      `obligation_signature` so one obligation is never double-counted.
    - Checks total unique recipient supply (`sum(arm_min_recipients) <=
      total_available_unique_recipients`) SEPARATELY from daily delivery speed.
      Zero daily throughput with positive demand is infeasible.
    - Emits `fits_deadline` ONLY when an explicit `test_result_deadline` is
      supplied (general `request.decision_deadline` alone is NEVER used).
    - A slot is `executable` ONLY when cost, sample supply, AND calendar (if
      constrained) are all satisfied — a cheap slot lacking recipients is never
      marked executable.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Sequence

from context.case import CaseEvidence

from .terms import ResolvedTerms, cents_to_usd


class FeasibilityValidationError(ValueError):
    """Raised when a `TestSlotSpec` contains invalid types, negative counts/prices, or unknown modes."""


SUPPORTED_PRICING_MODES = frozenset({"per_arm", "total"})
SUPPORTED_SCHEDULING_MODES = frozenset({"parallel", "shared_throughput", "serial"})


def _require_non_neg_int(val: object, *, context: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise FeasibilityValidationError(f"{context}: expected non-negative int, got {val!r}.")
    return val


@dataclass(frozen=True)
class TestSlotSpec:
    """Typed specification for one proposed post-rollout experiment slot."""

    slot_id: str
    arm_names: tuple[str, ...]
    pricing_mode: str = "per_arm"  # "per_arm" | "total"
    unit_price_cents: int | None = None
    one_time_fees_cents: int = 0
    additional_charges_cents: int = 0
    arm_min_recipients: tuple[int, ...] = ()
    total_available_unique_recipients: int | None = None
    daily_throughput_per_arm: tuple[int, ...] = ()
    shared_daily_throughput: int | None = None
    scheduling_mode: str = "parallel"  # "parallel" | "shared_throughput" | "serial"
    earliest_start_date: date | None = None
    start_clearance_days: int = 0
    day_zero_inclusive: bool = False
    review_window_days: int = 0
    test_result_deadline: date | None = None
    exclusive_group_id: str | None = None
    obligation_signature: str | None = None
    date_ambiguity_reason: str | None = None
    supporting_source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class TestSlotVerdict:
    """Independent cost, sample, calendar, and executability verdict for one test slot."""

    slot_id: str
    arm_names: tuple[str, ...]
    pricing_mode: str
    estimated_cost_cents: int | None
    estimated_cost_usd: Decimal | None
    available_for_test_cents: int
    available_for_test_usd: Decimal
    room_or_shortfall_cents: int | None
    affordable_per_arm_max_cents: int | None
    fits_budget: bool | None
    total_required_recipients: int | None
    total_available_unique_recipients: int | None
    sample_supply_feasible: bool | None
    delivery_days: int | None
    review_window_days: int
    start_date: date | None
    estimated_completion_date: date | None
    test_result_deadline: date | None
    fits_deadline: bool | None
    cost_feasible: bool | None
    sample_feasible: bool | None
    calendar_feasible: bool | None
    executable: bool
    exclusive_group_id: str | None
    deduplicated_slot_ids: tuple[str, ...]
    reasons: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class TestFeasibilityReport:
    """Complete immutable post-rollout test feasibility evaluation for one case."""

    case_id: str
    as_of: date
    available_for_test_cents: int
    available_for_test_usd: Decimal
    slots: tuple[TestSlotVerdict, ...]
    exclusive_group_executable_slots: tuple[tuple[str, tuple[str, ...]], ...]
    deduplicated_obligations_collapsed: int


def _evaluate_one_slot(
    case: CaseEvidence,
    slot: TestSlotSpec,
    *,
    available_for_test_cents: int,
    merged_slot_ids: tuple[str, ...],
) -> TestSlotVerdict:
    """Evaluate cost, sample supply, throughput, and calendar independently for one slot."""
    ctx = f"case={case.case_id} slot={slot.slot_id}"
    if not slot.slot_id or not slot.slot_id.strip():
        raise FeasibilityValidationError(f"{ctx}: slot_id must be non-empty.")
    if not slot.arm_names:
        raise FeasibilityValidationError(f"{ctx}: arm_names must be non-empty.")
    if slot.pricing_mode not in SUPPORTED_PRICING_MODES:
        raise FeasibilityValidationError(f"{ctx}: unsupported pricing_mode {slot.pricing_mode!r}.")
    if slot.scheduling_mode not in SUPPORTED_SCHEDULING_MODES:
        raise FeasibilityValidationError(f"{ctx}: unsupported scheduling_mode {slot.scheduling_mode!r}.")

    one_time = _require_non_neg_int(slot.one_time_fees_cents, context=f"{ctx}.one_time_fees_cents")
    extra = _require_non_neg_int(slot.additional_charges_cents, context=f"{ctx}.additional_charges_cents")
    clearance = _require_non_neg_int(slot.start_clearance_days, context=f"{ctx}.start_clearance_days")
    review_days = _require_non_neg_int(slot.review_window_days, context=f"{ctx}.review_window_days")

    reasons: list[str] = []
    num_arms = len(slot.arm_names)

    # --- 1. Pricing & budget check (exact integer cents) ---
    est_cents: int | None = None
    est_usd: Decimal | None = None
    room_cents: int | None = None
    max_per_arm_cents: int | None = None
    fits_budget: bool | None = None
    cost_feasible: bool | None = None

    if slot.unit_price_cents is not None:
        unit_c = _require_non_neg_int(slot.unit_price_cents, context=f"{ctx}.unit_price_cents")
        if slot.pricing_mode == "per_arm":
            est_cents = (num_arms * unit_c) + one_time + extra
            rem_for_arms = available_for_test_cents - one_time - extra
            max_per_arm_cents = max(0, rem_for_arms // num_arms)
        else:
            # Quoted total is ALREADY the total across arms; never multiply by num_arms!
            est_cents = unit_c + one_time + extra
        est_usd = cents_to_usd(est_cents)
        room_cents = available_for_test_cents - est_cents
        fits_budget = est_cents <= available_for_test_cents
        cost_feasible = fits_budget
        if fits_budget:
            reasons.append(f"budget_fits:room_cents={room_cents}")
        else:
            reasons.append(f"budget_shortfall:shortfall_cents={-room_cents}")
    else:
        reasons.append("unpriced_test_slot")

    # --- 2. Distinct recipient supply & delivery throughput (checked separately!) ---
    total_req_recip: int | None = None
    sample_supply_ok: bool | None = None
    delivery_days: int | None = None
    sample_feasible: bool | None = None

    if slot.arm_min_recipients:
        if len(slot.arm_min_recipients) != num_arms:
            raise FeasibilityValidationError(
                f"{ctx}: arm_min_recipients length ({len(slot.arm_min_recipients)}) != arm_names length ({num_arms})."
            )
        reqs = [_require_non_neg_int(r, context=f"{ctx}.arm_min_recipients[{i}]") for i, r in enumerate(slot.arm_min_recipients)]
        total_req_recip = sum(reqs)

        # Total unique recipient supply check
        if total_req_recip == 0:
            sample_supply_ok = True
        elif slot.total_available_unique_recipients is not None:
            avail_u = _require_non_neg_int(
                slot.total_available_unique_recipients, context=f"{ctx}.total_available_unique_recipients"
            )
            sample_supply_ok = total_req_recip <= avail_u
            if not sample_supply_ok:
                reasons.append(f"insufficient_unique_recipients:required={total_req_recip}_available={avail_u}")
        else:
            sample_supply_ok = None

        # Throughput / delivery duration check
        throughput_ok: bool | None = None
        if total_req_recip == 0:
            delivery_days = 0
            throughput_ok = True
        elif slot.scheduling_mode == "shared_throughput":
            if slot.shared_daily_throughput is not None:
                sd = _require_non_neg_int(slot.shared_daily_throughput, context=f"{ctx}.shared_daily_throughput")
                if sd == 0:
                    throughput_ok = False
                    reasons.append("zero_daily_throughput_for_positive_demand")
                else:
                    delivery_days = math.ceil(total_req_recip / sd)
                    throughput_ok = True
        elif slot.daily_throughput_per_arm:
            if len(slot.daily_throughput_per_arm) != num_arms:
                raise FeasibilityValidationError(
                    f"{ctx}: daily_throughput_per_arm length != arm_names length."
                )
            dailies = [_require_non_neg_int(d, context=f"{ctx}.daily_throughput[{i}]") for i, d in enumerate(slot.daily_throughput_per_arm)]
            arm_days: list[int] = []
            zero_tp = False
            for r_i, d_i in zip(reqs, dailies):
                if r_i > 0 and d_i == 0:
                    zero_tp = True
                    break
                arm_days.append(0 if r_i == 0 else math.ceil(r_i / d_i))
            if zero_tp:
                throughput_ok = False
                reasons.append("zero_daily_throughput_for_positive_demand")
            else:
                delivery_days = max(arm_days) if slot.scheduling_mode == "parallel" else sum(arm_days)
                throughput_ok = True

        # [PHASE4-STEP3-2] Unknown required supply or throughput cannot establish
        # sample feasibility (`None` instead of silently passing).
        if sample_supply_ok is False or throughput_ok is False:
            sample_feasible = False
        elif sample_supply_ok is True and throughput_ok is True:
            sample_feasible = True
        else:
            sample_feasible = None
            reasons.append("missing_required_sample_or_throughput_evidence")
    else:
        # No sample requirement specified; validate optional supply if provided.
        if slot.total_available_unique_recipients is not None:
            _require_non_neg_int(slot.total_available_unique_recipients, context=f"{ctx}.total_available_unique_recipients")

    # --- 3. Calendar & explicit test-result deadline ---
    start_dt: date | None = None
    completion_dt: date | None = None
    fits_deadline: bool | None = None
    calendar_feasible: bool | None = None

    if slot.date_ambiguity_reason is not None:
        reasons.append(f"calendar_date_ambiguous:{slot.date_ambiguity_reason}")
        calendar_feasible = None
        fits_deadline = None
    else:
        # [PHASE4-STEP3-4] Future-test schedules cannot start before `case.as_of`.
        # Bug prevented: previously `earliest_start_date = as_of - 10d` produced a
        # completion date before `as_of` and `executable=True`.
        # Fix: clamp `base_start = max(case.as_of, earliest_start_date)` so `as_of`
        # is always a hard lower bound, then add `start_clearance_days`.
        base_start = max(case.as_of, slot.earliest_start_date) if slot.earliest_start_date is not None else case.as_of
        start_dt = base_start + timedelta(days=clearance)
        if delivery_days is not None:
            # Day-zero inclusive convention: if delivery starts and counts day 0 as day 1 of delivery,
            # the last delivery day is start_dt + (delivery_days - 1) for delivery_days >= 1.
            deliv_offset = max(0, delivery_days - 1) if (slot.day_zero_inclusive and delivery_days > 0) else delivery_days
            completion_dt = start_dt + timedelta(days=deliv_offset + review_days)
            if slot.test_result_deadline is not None:
                fits_deadline = completion_dt <= slot.test_result_deadline
                calendar_feasible = fits_deadline
                if fits_deadline:
                    reasons.append(f"meets_test_result_deadline:{completion_dt}<={slot.test_result_deadline}")
                else:
                    reasons.append(f"misses_test_result_deadline:{completion_dt}>{slot.test_result_deadline}")
            else:
                # General decision_deadline alone NEVER produces fits_deadline.
                fits_deadline = None
                calendar_feasible = True
                reasons.append("no_explicit_test_result_deadline_fits_deadline_omitted")
        elif slot.test_result_deadline is not None:
            # Explicit deadline exists, but delivery duration could not be computed.
            fits_deadline = None
            calendar_feasible = None
            reasons.append("cannot_evaluate_deadline_without_delivery_days")
        else:
            # No explicit deadline and no delivery_days required.
            fits_deadline = None
            calendar_feasible = True

    # [PHASE4-STEP3-2] Executable requires:
    #   - cost_feasible is True
    #   - sample_feasible is True whenever sample requirements (`arm_min_recipients`) are present
    #   - calendar_feasible is True (unknown deadline completion is NOT executable)
    #   - no date ambiguity
    sample_ok_for_exec = (sample_feasible is True) if bool(slot.arm_min_recipients) else (sample_feasible is not False)
    executable = (
        (cost_feasible is True)
        and sample_ok_for_exec
        and (calendar_feasible is True)
        and (slot.date_ambiguity_reason is None)
    )
    if not executable and cost_feasible is True and sample_feasible is False:
        reasons.append("not_executable_despite_budget_fit:sample_constraint_failed")
    elif not executable and cost_feasible is True and (not sample_ok_for_exec or calendar_feasible is None):
        reasons.append("not_executable_unknown_required_sample_or_timing")

    return TestSlotVerdict(
        slot_id=slot.slot_id,
        arm_names=slot.arm_names,
        pricing_mode=slot.pricing_mode,
        estimated_cost_cents=est_cents,
        estimated_cost_usd=est_usd,
        available_for_test_cents=available_for_test_cents,
        available_for_test_usd=cents_to_usd(available_for_test_cents),
        room_or_shortfall_cents=room_cents,
        affordable_per_arm_max_cents=max_per_arm_cents,
        fits_budget=fits_budget,
        total_required_recipients=total_req_recip,
        total_available_unique_recipients=slot.total_available_unique_recipients,
        sample_supply_feasible=sample_supply_ok,
        delivery_days=delivery_days,
        review_window_days=review_days,
        start_date=start_dt,
        estimated_completion_date=completion_dt,
        test_result_deadline=slot.test_result_deadline,
        fits_deadline=fits_deadline,
        cost_feasible=cost_feasible,
        sample_feasible=sample_feasible,
        calendar_feasible=calendar_feasible,
        executable=executable,
        exclusive_group_id=slot.exclusive_group_id,
        deduplicated_slot_ids=merged_slot_ids,
        reasons=tuple(reasons),
        supporting_source_ids=tuple(sorted(set(slot.supporting_source_ids))),
    )


def _canonical_obligation_key(slot: TestSlotSpec) -> tuple[object, ...]:
    """[PHASE4-STEP3-3] Canonical operative-term tuple for obligation deduplication."""
    return (
        slot.arm_names,
        slot.pricing_mode,
        slot.unit_price_cents,
        slot.one_time_fees_cents,
        slot.additional_charges_cents,
        slot.arm_min_recipients,
        slot.total_available_unique_recipients,
        slot.daily_throughput_per_arm,
        slot.shared_daily_throughput,
        slot.scheduling_mode,
        slot.earliest_start_date,
        slot.start_clearance_days,
        slot.day_zero_inclusive,
        slot.review_window_days,
        slot.test_result_deadline,
        slot.exclusive_group_id,
        slot.date_ambiguity_reason,
        tuple(sorted(set(slot.supporting_source_ids))),
    )


def evaluate_test_slots(
    case: CaseEvidence,
    available_for_test_cents: int,
    test_slots: Sequence[TestSlotSpec],
    *,
    terms: ResolvedTerms | None = None,
) -> TestFeasibilityReport:
    """Evaluate proposed test slots against post-rollout `available_for_test_cents`.

    Public entry point for `code/policy/feasibility.py`. Deduplicates repeated
    demonstrably identical slot obligations across ads and evaluates cost, sample
    supply, throughput, and explicit deadlines independently.
    """
    avail = _require_non_neg_int(available_for_test_cents, context=f"case={case.case_id}.available_for_test_cents")
    if terms is not None and (terms.case_id != case.case_id or terms.as_of != case.as_of):
        raise FeasibilityValidationError("ResolvedTerms header mismatch in evaluate_test_slots.")

    # [PHASE4-STEP3-3] Reject duplicate slot_ids with inconsistent content and
    # deduplicate `obligation_signature` ONLY when all canonical operative terms
    # match identically (never collapse conflicting prices, fees, delays, or capacities!).
    seen_by_slot_id: dict[str, tuple[object, ...]] = {}
    grouped_slots: list[tuple[TestSlotSpec, list[str]]] = []
    sig_to_idx: dict[str, int] = {}
    collapsed = 0
    for slot in sorted(test_slots, key=lambda s: s.slot_id):
        op_key = _canonical_obligation_key(slot)
        if slot.slot_id in seen_by_slot_id:
            if seen_by_slot_id[slot.slot_id] != op_key:
                raise FeasibilityValidationError(
                    f"case={case.case_id}: duplicate slot_id {slot.slot_id!r} with inconsistent operative terms."
                )
            # Identical duplicate slot_id: skip redundant entry cleanly.
            continue
        seen_by_slot_id[slot.slot_id] = op_key

        sig = slot.obligation_signature
        if sig is not None and sig in sig_to_idx:
            canonical_slot, merged_ids = grouped_slots[sig_to_idx[sig]]
            if _canonical_obligation_key(canonical_slot) != op_key:
                raise FeasibilityValidationError(
                    f"case={case.case_id}: conflicting operative terms for obligation_signature={sig!r} "
                    f"between slots {canonical_slot.slot_id!r} and {slot.slot_id!r}."
                )
            merged_ids.append(slot.slot_id)
            collapsed += 1
        else:
            if sig is not None:
                sig_to_idx[sig] = len(grouped_slots)
            grouped_slots.append((slot, [slot.slot_id]))

    verdicts: list[TestSlotVerdict] = []
    excl_groups: dict[str, list[str]] = defaultdict(list)
    for slot, merged_ids in grouped_slots:
        verdict = _evaluate_one_slot(
            case,
            slot,
            available_for_test_cents=avail,
            merged_slot_ids=tuple(sorted(merged_ids)),
        )
        verdicts.append(verdict)
        if verdict.exclusive_group_id is not None and verdict.executable:
            excl_groups[verdict.exclusive_group_id].append(verdict.slot_id)

    return TestFeasibilityReport(
        case_id=case.case_id,
        as_of=case.as_of,
        available_for_test_cents=avail,
        available_for_test_usd=cents_to_usd(avail),
        slots=tuple(verdicts),
        exclusive_group_executable_slots=tuple(
            (gid, tuple(sorted(sids))) for gid, sids in sorted(excl_groups.items())
        ),
        deduplicated_obligations_collapsed=collapsed,
    )
