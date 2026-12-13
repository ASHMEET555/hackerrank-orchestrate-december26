"""Independent Phase 6 submission validator (`validate.py`).

Validates both:
  1. Model `submit_plan` payloads against the active `CaseSession` (handle
     freshness, retrieval ledger membership, required deliverables, placeholder
     grounding, no raw digits in rationale text, and semantic claim binding).
  2. Final rendered 8-column CSV rows against the Phase 1 structural schema
     (`evaluation.score` rules), exact budget balance, cap/eligibility checks,
     and provenance/cutoff/ledger checks (zero foreign, late, or unread IDs).

Important invariants:
  - Never silently rewrites a false claim into an accepted one.
  - Never imports `sample_output.csv`.
  - Raises/returns explicit, field-specific error strings so the single case
    repair turn (or fault test) sees the exact violation.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from agent import render
from agent.schema import contains_digit
from agent.tools import CaseSession
from policy.allocation import validate_allocation_plan
from policy.terms import resolve_terms

VALID_METRIC_STATUSES = frozenset({"confirmed", "pending", "unavailable", "partial_window", "projected"})
VALID_SECONDARY_OPERATORS = frozenset({"<=", ">="})
VALID_COMPARISON_STATUSES = frozenset({"analyzed", "proposed"})


@dataclass(frozen=True)
class ValidationReport:
    """Result of validating a submission payload or rendered CSV row."""

    valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _parse_json_strict(raw: str, *, field: str) -> tuple[Any, str | None]:
    """Parse JSON array of objects, rejecting NaN/Infinity and non-list/non-dict items."""
    def _bad_const(tok: str) -> Any:
        raise ValueError(f"non-finite JSON constant {tok!r}")

    try:
        parsed = json.loads(raw, parse_float=Decimal, parse_constant=_bad_const)
    except Exception as exc:
        return None, f"{field}: invalid JSON ({exc})."
    if not isinstance(parsed, list):
        return None, f"{field}: must be a JSON array, got {type(parsed).__name__}."
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            return None, f"{field}[{idx}]: must be a JSON object, got {type(item).__name__}."
    return parsed, None


def _is_cent_decimal(val: Any) -> Decimal | None:
    if isinstance(val, bool) or not isinstance(val, (int, Decimal)):
        return None
    dec = Decimal(val) if isinstance(val, int) else val
    if not dec.is_finite():
        return None
    scaled = dec * Decimal("100")
    if scaled != scaled.to_integral_value():
        return None
    return dec


def validate_submit_plan_args(session: CaseSession, args: Mapping[str, Any]) -> ValidationReport:
    """Validate model-supplied `submit_plan` arguments against active `CaseSession` state."""
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Option handle must be current & match canonical freshly-resolved terms.
    handle = args.get("option_handle", "")
    ok_handle, handle_err = session.option_is_current(handle)
    if not ok_handle:
        errors.append(f"stale_or_invalid_option_handle: {handle_err}")

    # 2. Required deliverables cannot be dropped to force submission.
    req_deliv = session.required_deliverables()
    submitted_deliv = set(args.get("deliverables") or ())
    creatives = args.get("creative_recommendations") or []
    proposed_test = args.get("proposed_test")

    if "creative_recommendation" in req_deliv and not creatives:
        errors.append("missing_required_deliverable: creative_recommendation is required by request.")
    if "proposed_test" in req_deliv and proposed_test is None:
        errors.append("missing_required_deliverable: proposed_test is required by request.")
    if "creative_recommendation" in submitted_deliv and not creatives:
        errors.append("deliverables declared creative_recommendation but creative_recommendations is empty.")
    if "proposed_test" in submitted_deliv and proposed_test is None:
        errors.append("deliverables declared proposed_test but proposed_test is null.")

    # 3. Validate creative recommendations against case ads & observation ledger.
    for idx, rec in enumerate(creatives):
        ad_h = rec.get("ad_handle")
        if ad_h is not None and ad_h not in session._ad_ids:
            errors.append(f"creative_recommendations[{idx}].ad_handle: {ad_h!r} is not an authorized ad in this case.")
        obs_id = rec.get("observation_id")
        if obs_id is not None:
            if obs_id not in session.observations:
                errors.append(f"creative_recommendations[{idx}].observation_id: {obs_id!r} was not returned by inspect_creative.")
            else:
                obs = session.observations[obs_id]
                if obs.overlaps_delivered_window is False:
                    warnings.append(
                        f"creative_recommendations[{idx}]: observation {obs_id} lies outside delivered video window."
                    )
        if not str(rec.get("element", "")).strip():
            errors.append(f"creative_recommendations[{idx}].element: must be non-empty.")
        if not str(rec.get("proposed_change", "")).strip():
            errors.append(f"creative_recommendations[{idx}].proposed_change: must be non-empty.")

    # 4. Validate proposed test structure & slot binding.
    if proposed_test is not None:
        arms = list(proposed_test.get("arm_names") or ())
        if not arms and proposed_test.get("control_arm") and proposed_test.get("treatment_arm"):
            arms = [str(proposed_test["control_arm"]).strip(), str(proposed_test["treatment_arm"]).strip()]
        arms = [a for a in arms if str(a).strip()]
        varied = proposed_test.get("varied") or []
        held = proposed_test.get("held_fixed") or []
        rule = str(proposed_test.get("decision_rule") or "").strip()
        if len(arms) < 2:
            errors.append(
                'proposed_test.arm_names: must name at least 2 arms (e.g. ["control", "treatment"] — both baseline and variant).'
            )
        if not varied:
            errors.append("proposed_test.varied: must list at least one varied element.")
        if not held:
            errors.append("proposed_test.held_fixed: must list at least one held-fixed element.")
        if not rule:
            errors.append("proposed_test.decision_rule: must state a non-empty switch condition.")
        slot_id = proposed_test.get("slot_id")
        if slot_id is not None:
            known_slots = {s.slot_id for s in session.active_slots}
            if slot_id not in known_slots:
                errors.append(f"proposed_test.slot_id: {slot_id!r} not in evaluated test_slots {sorted(known_slots)}.")

    # 5. Validate rationale points: every fact_id must exist in computed facts,
    #    and literal digits outside `{fact_id}` placeholders are rejected.
    rpoints = args.get("rationale_points") or []
    if not rpoints:
        errors.append("rationale_points: must contain at least one grounded rationale point.")
    for idx, rp in enumerate(rpoints):
        txt = str(rp.get("text") or "").strip()
        fids = rp.get("fact_ids") or []
        if not txt:
            errors.append(f"rationale_points[{idx}].text: must be non-empty.")
            continue
        for fid in fids:
            if fid not in session.facts:
                errors.append(f"rationale_points[{idx}].fact_ids: unknown fact_id {fid!r}.")
        _, unknown_ph = render.resolve_placeholders(txt, session.facts)
        if unknown_ph:
            errors.append(f"rationale_points[{idx}].text: unknown placeholders {unknown_ph}.")
        stripped = render.strip_placeholders(txt)
        # Allow case entity identifiers (e.g. ad_12, scope_110, arm_01, ab-test_01) while rejecting raw numeric quantities.
        no_ids = re.sub(r"\b(?:ad|scope|arm|ab-test|case|delivery|ad-limit|outcome-report|secondary-report|video-segment|obs|cl)_[A-Za-z0-9_-]+\b", "", stripped)
        if contains_digit(no_ids):
            errors.append(
                f"rationale_points[{idx}].text: raw digits found outside {{fact_id}} placeholders ({stripped!r})."
            )

    return ValidationReport(valid=len(errors) == 0, errors=tuple(errors), warnings=tuple(warnings))


def validate_rendered_row(
    session: CaseSession,
    row: Mapping[str, str],
    *,
    is_fallback: bool = False,
) -> ValidationReport:
    """Independently validate a final 8-column CSV row before writing/publishing.

    Enforces:
      - exact 8-column contract (`render.OUTPUT_COLUMNS`)
      - exact case_id match
      - strict JSON arrays of objects with no NaN/Infinity or sub-cent money
      - allowed metric statuses, secondary operators, strict boolean/null `meets_limit`
      - exact balance: `sum(allocations) + unallocated == request.budget_usd`
      - policy plan validation (`validate_allocation_plan`) when not fallback
      - zero foreign, post-cutoff, or unread same-case IDs in `evidence_refs_json`
    """
    errors: list[str] = []
    warnings: list[str] = []

    missing_cols = [c for c in render.OUTPUT_COLUMNS if c not in row]
    extra_cols = [c for c in row if c not in render.OUTPUT_COLUMNS]
    if missing_cols:
        errors.append(f"missing_columns: {missing_cols}")
    if extra_cols:
        errors.append(f"extra_columns: {extra_cols}")
    if errors:
        return ValidationReport(valid=False, errors=tuple(errors))

    if row["case_id"] != session.case.case_id:
        errors.append(f"case_id_mismatch: row has {row['case_id']!r}, expected {session.case.case_id!r}.")

    # Parse unallocated_budget_usd
    try:
        unalloc = Decimal(row["unallocated_budget_usd"])
        if not unalloc.is_finite() or unalloc < Decimal("0") or _is_cent_decimal(unalloc) is None:
            errors.append(f"unallocated_budget_usd: invalid monetary value {row['unallocated_budget_usd']!r}.")
            unalloc = None
    except (InvalidOperation, TypeError):
        errors.append(f"unallocated_budget_usd: cannot parse {row['unallocated_budget_usd']!r}.")
        unalloc = None

    allocs, e1 = _parse_json_strict(row["allocations_json"], field="allocations_json")
    metrics, e2 = _parse_json_strict(row["decision_metrics_json"], field="decision_metrics_json")
    creatives, e3 = _parse_json_strict(row["creative_recommendations_json"], field="creative_recommendations_json")
    comps, e4 = _parse_json_strict(row["comparisons_json"], field="comparisons_json")
    ev_refs, e5 = _parse_json_strict(row["evidence_refs_json"], field="evidence_refs_json")
    for err in (e1, e2, e3, e4, e5):
        if err:
            errors.append(err)

    # 1. Allocations + exact balance
    alloc_sum = Decimal("0")
    seen_pairs: set[tuple[str, str]] = set()
    if allocs is not None:
        for idx, item in enumerate(allocs):
            aid = item.get("ad_variant_id")
            sc = item.get("scope")
            sid = sc.get("scope_id") if isinstance(sc, dict) else None
            amt = _is_cent_decimal(item.get("allocation_usd"))
            if not isinstance(aid, str) or not aid.strip():
                errors.append(f"allocations_json[{idx}].ad_variant_id: invalid {aid!r}.")
                continue
            if not isinstance(sid, str) or not sid.strip():
                errors.append(f"allocations_json[{idx}].scope.scope_id: invalid {sc!r}.")
                continue
            if amt is None or amt <= Decimal("0"):
                errors.append(f"allocations_json[{idx}].allocation_usd: must be >0 cent-denominated number.")
                continue
            pair = (aid, sid)
            if pair in seen_pairs:
                errors.append(f"allocations_json[{idx}]: duplicate placement {pair}.")
            seen_pairs.add(pair)
            alloc_sum += amt
            if aid not in session._ad_ids or sid not in session._scope_ids:
                errors.append(f"allocations_json[{idx}]: foreign or peer placement {pair}.")

    if unalloc is not None:
        expected_budget = session.case.request.budget_usd
        if (alloc_sum + unalloc) != expected_budget:
            errors.append(
                f"budget_imbalance: allocated({alloc_sum}) + unallocated({unalloc}) != budget({expected_budget})."
            )

    if is_fallback and allocs:
        errors.append("fallback_row_must_have_empty_allocations.")

    # Verify against Phase 4 policy validator when we have an active option report
    if not is_fallback and session.active_report is not None:
        terms = resolve_terms(session.case, performance=session.perf, claims=session.active_claims)
        pval = validate_allocation_plan(
            terms,
            session.active_report.candidates,
            session.active_report.allocations,
            session.active_report.unallocated_cents,
        )
        if not pval.valid:
            errors.extend(f"policy_plan_violation:{v}" for v in pval.violations)

    # 2. Decision metrics structural & status checks
    if metrics is not None:
        for idx, item in enumerate(metrics):
            p = item.get("primary")
            s = item.get("secondary")
            if not isinstance(p, dict) or not isinstance(s, dict):
                errors.append(f"decision_metrics_json[{idx}]: primary and secondary must be objects.")
                continue
            if p.get("status") not in VALID_METRIC_STATUSES:
                errors.append(f"decision_metrics_json[{idx}].primary.status: illegal {p.get('status')!r}.")
            if s.get("status") not in VALID_METRIC_STATUSES:
                errors.append(f"decision_metrics_json[{idx}].secondary.status: illegal {s.get('status')!r}.")
            if s.get("operator") not in VALID_SECONDARY_OPERATORS:
                errors.append(f"decision_metrics_json[{idx}].secondary.operator: illegal {s.get('operator')!r}.")
            ml = s.get("meets_limit")
            if ml is not None and not isinstance(ml, bool):
                errors.append(f"decision_metrics_json[{idx}].secondary.meets_limit: must be bool or null, got {ml!r}.")

    # 3. Comparisons structural checks
    if comps is not None:
        for idx, item in enumerate(comps):
            st = item.get("status")
            if st not in VALID_COMPARISON_STATUSES:
                errors.append(f"comparisons_json[{idx}].status: illegal {st!r}.")
                continue
            if st == "analyzed":
                cid = item.get("comparison_id")
                if not isinstance(cid, str) or not session.case.provenance.contains(cid):
                    errors.append(f"comparisons_json[{idx}].comparison_id: unknown or foreign {cid!r}.")
            elif st == "proposed":
                if item.get("comparison_id") is not None:
                    errors.append(f"comparisons_json[{idx}].comparison_id: proposed test must have null comparison_id.")
                if not str(item.get("decision_rule") or "").strip():
                    errors.append(f"comparisons_json[{idx}].decision_rule: proposed test requires decision_rule.")

    # 4. Evidence refs: MUST exist in case provenance (not foreign, not late) AND
    #    MUST have been returned in this session's retrieval ledger (not unread!).
    if ev_refs is not None:
        if not ev_refs:
            errors.append("evidence_refs_json: must contain at least one verified source reference.")
        for idx, item in enumerate(ev_refs):
            sid = item.get("source_id")
            det = item.get("detail")
            if not isinstance(sid, str) or not sid.strip():
                errors.append(f"evidence_refs_json[{idx}].source_id: must be non-empty string.")
                continue
            if not isinstance(det, str) or not det.strip():
                errors.append(f"evidence_refs_json[{idx}].detail: must be non-empty string.")
            if not session.case.provenance.contains(sid):
                errors.append(f"foreign_or_late_citation: evidence_refs_json[{idx}].source_id {sid!r} not in case provenance.")
                continue
            # Check cutoff explicitly on resolved provenance records
            for prec in session.case.provenance.resolve(sid):
                if prec.reported_on is not None and prec.reported_on > session.case.as_of:
                    errors.append(f"late_citation: {sid!r} reported_on={prec.reported_on} > as_of={session.case.as_of}.")
            # Check retrieval ledger: an unread database record cannot be cited!
            if sid not in session.ledger:
                errors.append(f"unread_citation: {sid!r} exists in case database but was never returned by a tool call.")

    if not str(row.get("rationale") or "").strip():
        errors.append("rationale: must be non-empty.")

    return ValidationReport(valid=len(errors) == 0, errors=tuple(errors), warnings=tuple(warnings))
