"""Phase 7 independent evidence, policy, trace, and support checks (`independent_checks.py`).

Reconstructs ground-truth eligibility, performance, arms, terms, and allocation
feasibility directly from raw `dataset/` records via `EvidenceStore` and Phase 3/4
policy modules, then independently audits candidate CSV rows and agent traces.

Important invariants:
  - Never trusts the agent's rendered prose or self-reported status.
  - Distinguishes exact worked-plan match from independently feasible alternatives
    and real contract breaches (caps, balance, foreign/late/unread citations,
    missing arms, stale handles, or ungrounded creative claims).
  - A failed `inspect_creative` tool call is NEVER counted as completed media
    evidence retrieval.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from context.case import CaseEvidence, EvidenceStore
from policy.allocation import AllocationLine, evaluate_options, validate_allocation_plan
from policy.arms import reconstruct_arms
from policy.metrics import reconstruct_performance
from policy.terms import resolve_terms, usd_to_exact_cents

VALID_METRIC_STATUSES = frozenset({"confirmed", "pending", "unavailable", "partial_window", "projected"})
VALID_SECONDARY_OPERATORS = frozenset({"<=", ">="})
VALID_COMPARISON_STATUSES = frozenset({"analyzed", "proposed"})


@dataclass(frozen=True)
class IndependentCaseAudit:
    """Complete independent audit of one candidate row + optional trace."""

    case_id: str
    present: bool
    is_fallback: bool
    structural_ok: bool
    balance_ok: bool
    feasible_plan: bool
    matches_optimal_plan: bool
    alternative_feasible: bool
    handle_current: bool | None
    foreign_citations: tuple[str, ...]
    late_citations: tuple[str, ...]
    unread_citations: tuple[str, ...]
    missing_assigned_arms: tuple[str, ...]
    ungrounded_creative_claims: tuple[str, ...]
    completed_media_calls: int
    failed_media_calls: int
    rubric_points_hit: int
    rubric_points_total: int
    violations: tuple[str, ...]
    warnings: tuple[str, ...]


def _parse_json_list(raw: str | None) -> tuple[list[dict[str, Any]] | None, str | None]:
    if raw is None:
        return None, "missing_cell"
    def _bad(tok: str) -> Any:
        raise ValueError(f"non-finite {tok!r}")
    try:
        data = json.loads(raw, parse_float=Decimal, parse_constant=_bad)
    except Exception as exc:
        return None, f"invalid_json:{exc}"
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        return None, "must_be_json_array_of_objects"
    return data, None


def _reconstruct_trace_ledger(case: CaseEvidence, trace: Mapping[str, Any] | None) -> tuple[set[str] | None, int, int]:
    """Reconstruct which source IDs were actually surfaced in `trace`, plus media call counts."""
    if trace is None:
        return None, 0, 0
    # Mandatory open_case surfaces case_id, campaign_id, client ad/scope IDs, selected reports, active limits, and comparisons.
    perf = reconstruct_performance(case)
    ledger: set[str] = {case.case_id, case.brief.campaign_id}
    for pp in perf.placements:
        ledger.add(pp.ad_id)
        ledger.add(pp.scope_id)
        ledger.update(pp.primary.selected_report_ids)
        ledger.update(pp.secondary.selected_report_ids)
        ledger.update(l.limit_id for l in pp.active_limits)
    for comp in case.comparisons:
        ledger.add(comp.comparison_id)

    completed_media = 0
    failed_media = 0
    for step in trace.get("steps") or ():
        tool = step.get("tool")
        status = step.get("status")
        if tool == "inspect_creative":
            if status == "ok" and int(step.get("obs_count") or 0) > 0:
                completed_media += 1
            else:
                failed_media += 1
        elif tool == "inspect_records" and status == "ok":
            focus = step.get("focus")
            if focus == "comparisons":
                arms = reconstruct_arms(case, performance=perf)
                for cp in arms.comparisons:
                    ledger.add(cp.comparison_id)
                    for a in cp.arms:
                        ledger.update(a.primary.selected_report_ids)
                        ledger.update(a.secondary.selected_report_ids)
            elif focus == "limits":
                for lg in case.ad_limits:
                    ledger.update(l.limit_id for l in lg.active_limits)
                    ledger.update(l.limit_id for l in lg.announced_future_limits)
            elif focus == "performance":
                for pp in perf.placements:
                    ledger.update(pp.primary.rejected_report_ids)
                    ledger.update(pp.secondary.rejected_report_ids)
    return ledger, completed_media, failed_media


def audit_candidate_case(
    store: EvidenceStore,
    case_id: str,
    row: Mapping[str, str] | None,
    *,
    trace: Mapping[str, Any] | None = None,
) -> IndependentCaseAudit:
    """Independently verify one candidate row + trace against raw evidence & Phase 3/4 policy."""
    if row is None:
        return IndependentCaseAudit(
            case_id=case_id, present=False, is_fallback=False, structural_ok=False, balance_ok=False,
            feasible_plan=False, matches_optimal_plan=False, alternative_feasible=False, handle_current=None,
            foreign_citations=(), late_citations=(), unread_citations=(), missing_assigned_arms=(),
            ungrounded_creative_claims=(), completed_media_calls=0, failed_media_calls=0,
            rubric_points_hit=0, rubric_points_total=4, violations=("missing_candidate_row",), warnings=(),
        )

    case = store.get_case(case_id)
    perf = reconstruct_performance(case)
    arms_rep = reconstruct_arms(case, performance=perf)
    terms = resolve_terms(case, performance=perf)
    opt_rep = evaluate_options(case, performance=perf, terms=terms)

    violations: list[str] = []
    warnings: list[str] = []
    is_fallback = bool(trace.get("is_fallback")) if trace else False

    allocs, e1 = _parse_json_list(row.get("allocations_json"))
    metrics, e2 = _parse_json_list(row.get("decision_metrics_json"))
    creatives, e3 = _parse_json_list(row.get("creative_recommendations_json"))
    comps, e4 = _parse_json_list(row.get("comparisons_json"))
    ev_refs, e5 = _parse_json_list(row.get("evidence_refs_json"))
    for name, err in (("allocations_json", e1), ("decision_metrics_json", e2),
                      ("creative_recommendations_json", e3), ("comparisons_json", e4), ("evidence_refs_json", e5)):
        if err:
            violations.append(f"{name}:{err}")

    # 1. Exact budget balance & independent plan feasibility
    balance_ok = False
    feasible_plan = False
    matches_optimal = False
    alternative_feasible = False
    try:
        unalloc = Decimal(str(row.get("unallocated_budget_usd", "")))
        unalloc_cents = usd_to_exact_cents(unalloc, context=f"{case_id}.unallocated")
    except Exception:
        unalloc_cents = None
        violations.append(f"invalid_unallocated_budget:{row.get('unallocated_budget_usd')!r}")

    if allocs is not None and unalloc_cents is not None:
        cand_lines: list[AllocationLine] = []
        alloc_cents_sum = 0
        line_ok = True
        for idx, item in enumerate(allocs):
            aid = item.get("ad_variant_id")
            sc = item.get("scope")
            sid = sc.get("scope_id") if isinstance(sc, dict) else None
            amt = item.get("allocation_usd")
            if not isinstance(aid, str) or not isinstance(sid, str):
                violations.append(f"allocations_json[{idx}]:invalid_identity")
                line_ok = False
                continue
            try:
                dec_amt = Decimal(str(amt)) if not isinstance(amt, bool) else None
                c_amt = usd_to_exact_cents(dec_amt, context=f"{case_id}.alloc[{idx}]")  # type: ignore[arg-type]
            except Exception:
                violations.append(f"allocations_json[{idx}]:invalid_amount:{amt!r}")
                line_ok = False
                continue
            alloc_cents_sum += c_amt
            cand_lines.append(AllocationLine(
                ad_id=aid, scope_id=sid, allocation_cents=c_amt, allocation_usd=dec_amt,  # type: ignore[arg-type]
                binding_constraints=(), supporting_source_ids=(),
            ))
        balance_ok = (alloc_cents_sum + unalloc_cents) == terms.budget_cents
        if not balance_ok:
            violations.append(f"budget_imbalance:{alloc_cents_sum}+{unalloc_cents}!={terms.budget_cents}")
        if line_ok:
            pval = validate_allocation_plan(terms, opt_rep.candidates, cand_lines, unalloc_cents)
            feasible_plan = pval.valid
            if not pval.valid:
                violations.extend(f"plan_infeasible:{v}" for v in pval.violations)
            cand_map = {(a.ad_id, a.scope_id): a.allocation_cents for a in cand_lines}
            opt_map = {(a.ad_id, a.scope_id): a.allocation_cents for a in opt_rep.allocations}
            matches_optimal = feasible_plan and (cand_map == opt_map)
            alternative_feasible = feasible_plan and not matches_optimal

    # 2. Option handle freshness when trace supplies one
    handle_current: bool | None = None
    if trace is not None and trace.get("option_handle"):
        handle_current = (trace["option_handle"] == opt_rep.option_handle)
        if not handle_current:
            violations.append(f"expired_or_mismatched_option_handle:{trace['option_handle'][:12]}")

    # 3. Completed comparisons must include all recorded arms
    missing_arms: list[str] = []
    if comps is not None and arms_rep.comparisons:
        analyzed_by_id = {c.get("comparison_id"): c for c in comps if c.get("status") == "analyzed"}
        for expected_cp in arms_rep.comparisons:
            cand_cp = analyzed_by_id.get(expected_cp.comparison_id)
            if cand_cp is None:
                missing_arms.append(f"{expected_cp.comparison_id}:entire_comparison_missing")
                violations.append(f"missing_analyzed_comparison:{expected_cp.comparison_id}")
                continue
            cand_arms = set(cand_cp.get("arms") or ())
            for exp_arm in expected_cp.arms:
                if exp_arm.arm_id not in cand_arms:
                    missing_arms.append(f"{expected_cp.comparison_id}:{exp_arm.arm_id}")
                    violations.append(f"missing_assigned_arm:{expected_cp.comparison_id}:{exp_arm.arm_id}")

    # 4. Citations: foreign, late, or unread same-case IDs
    ledger, completed_media, failed_media = _reconstruct_trace_ledger(case, trace)
    foreign_cites: list[str] = []
    late_cites: list[str] = []
    unread_cites: list[str] = []
    if ev_refs is not None:
        for item in ev_refs:
            sid = item.get("source_id")
            if not isinstance(sid, str) or not sid.strip():
                violations.append("empty_evidence_source_id")
                continue
            if not case.provenance.contains(sid):
                foreign_cites.append(sid)
                violations.append(f"foreign_citation:{sid}")
                continue
            for prec in case.provenance.resolve(sid):
                if prec.reported_on is not None and prec.reported_on > case.as_of:
                    late_cites.append(sid)
                    violations.append(f"late_citation:{sid}")
            if ledger is not None and sid not in ledger:
                unread_cites.append(sid)
                violations.append(f"unread_citation:{sid}")

    # 5. Creative claims grounded in actual completed media observations when referencing timestamps/visuals
    ungrounded_creative: list[str] = []
    if creatives:
        for idx, rec in enumerate(creatives):
            has_ts_or_visual = bool(rec.get("reference")) or any(
                w in str(rec.get("element", "")).lower() for w in ("video", "frame", "shot", "scene", "image", "opening")
            )
            if has_ts_or_visual and trace is not None and completed_media == 0:
                msg = f"creative_recommendations[{idx}]:visual_or_timestamp_claim_without_completed_media_observation"
                ungrounded_creative.append(msg)
                warnings.append(msg)

    # 6. Rationale rubric (4 applicable points: non-empty/goal, budget reconciliation, constraint/alternative, change/decision condition)
    rat = str(row.get("rationale") or "").strip()
    rubric_hit = 0
    if rat and len(rat) >= 20:
        rubric_hit += 1  # goal / substantive decision explanation
    if re.search(r"(\$\d|\bbudget\b|\bunallocated\b|\ballocat)", rat, re.IGNORECASE):
        rubric_hit += 1  # budget reconciliation
    if re.search(r"(\blimit\b|\bcap\b|\bpending\b|\beligib|\bblock|\bprimary\b|\bsecondary\b|\bmeet|\bmiss)", rat, re.IGNORECASE):
        rubric_hit += 1  # binding constraint or alternative
    if re.search(r"(\bswitch\b|\btest\b|\bsettle|\bclear|\brevisit|\bremain|\bhold|\bkeep|\bfund)", rat, re.IGNORECASE):
        rubric_hit += 1  # supported change / action condition
    if not rat:
        violations.append("missing_explanation")

    structural_ok = all(err is None for err in (e1, e2, e3, e4, e5)) and bool(rat)
    return IndependentCaseAudit(
        case_id=case_id,
        present=True,
        is_fallback=is_fallback,
        structural_ok=structural_ok,
        balance_ok=balance_ok,
        feasible_plan=feasible_plan,
        matches_optimal_plan=matches_optimal,
        alternative_feasible=alternative_feasible,
        handle_current=handle_current,
        foreign_citations=tuple(foreign_cites),
        late_citations=tuple(late_cites),
        unread_citations=tuple(unread_cites),
        missing_assigned_arms=tuple(missing_arms),
        ungrounded_creative_claims=tuple(ungrounded_creative),
        completed_media_calls=completed_media,
        failed_media_calls=failed_media,
        rubric_points_hit=rubric_hit,
        rubric_points_total=4,
        violations=tuple(violations),
        warnings=tuple(warnings),
    )
