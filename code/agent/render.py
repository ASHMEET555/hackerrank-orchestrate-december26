"""Python-owned rendering of the eight output columns from computed facts.

Nothing here accepts model-authored numbers. Every figure comes from the Phase 3/4
result objects passed in. The model contributes only validated narrative text
(with `{fact_id}` placeholders resolved here), element/proposed-change wording and
the proposed-test arm/varied/held-fixed lists.

Invariants:
    * Money is exact `Decimal`; JSON numbers are emitted from decimal text, never
      through binary floats, and non-finite values are rejected.
    * `null` means unknown; `0` is a measured zero.
    * Fact placeholders may only reference ids in the case's fact catalogue.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from policy.allocation import AllocationOptionsReport
from policy.arms import CaseArmsReport
from policy.metrics import CasePerformanceReport, PrimaryMetricResult, SecondaryMetricResult

OUTPUT_COLUMNS = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_:.\-]+)\}")


# --------------------------------------------------------------------------- #
# Exact-decimal JSON
# --------------------------------------------------------------------------- #
def dec_text(value: Decimal) -> str:
    """Canonical decimal text: `Decimal('55.00')` -> `55`, `Decimal('6.50')` -> `6.5`."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"non-finite or non-Decimal numeric value {value!r}")
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


class _Num(str):
    """Marker: pre-rendered exact JSON number literal."""


def _prepare(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return "\x00NUM:" + dec_text(obj) + "\x00"
    if isinstance(obj, str):
        # A NUL byte could spoof the exact-number marker; no legitimate text contains one.
        if "\x00" in obj:
            raise ValueError("NUL character in rendered text")
        return obj
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        raise ValueError("binary floats are not allowed in rendered output")
    if isinstance(obj, Mapping):
        return {str(k): _prepare(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_prepare(v) for v in obj]
    raise TypeError(f"unserializable type {type(obj).__name__}")


def json_dumps(obj: Any) -> str:
    """Compact JSON with exact Decimal numbers and no NaN/Infinity."""
    text = json.dumps(_prepare(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return re.sub(r'"\\u0000NUM:([^"\\]+)\\u0000"', r"\1", text)


# --------------------------------------------------------------------------- #
# Fact catalogue (what rationale placeholders may reference)
# --------------------------------------------------------------------------- #
def money_text(value: Decimal | None) -> str:
    return "unavailable" if value is None else "$" + dec_text(value)


def primary_text(p: PrimaryMetricResult) -> str:
    if p.formatted_value is None:
        return f"unavailable ({p.status})"
    if p.unit.upper() == "USD":
        return money_text(p.formatted_value)
    return f"{dec_text(p.formatted_value)} {p.unit}"


def secondary_text(s: SecondaryMetricResult) -> str:
    if s.formatted_value is None:
        return f"unavailable ({s.status})"
    return dec_text(s.formatted_value) + "%"


def build_fact_catalogue(
    perf: CasePerformanceReport,
    report: AllocationOptionsReport | None,
    arms: CaseArmsReport | None,
) -> dict[str, str]:
    """Return `fact_id -> rendered text` for every numeric fact prose may cite."""
    facts: dict[str, str] = {"budget": money_text(perf.request_budget_usd)}
    for pp in perf.placements:
        key = f"{pp.ad_id}:{pp.scope_id}"
        facts[key] = f"{pp.ad_id} in {pp.scope_id}"
        facts[f"primary:{key}"] = primary_text(pp.primary)
        facts[f"secondary:{key}"] = secondary_text(pp.secondary)
        facts[f"spend:{key}"] = money_text(pp.total_spend_usd)
        if pp.primary.qualifying_outcomes is not None:
            facts[f"outcomes:{key}"] = str(pp.primary.qualifying_outcomes)
    facts["secondary_limit"] = dec_text(perf.secondary_limit_pct) + "%"
    if report is not None:
        facts["unallocated"] = money_text(report.unallocated_usd)
        facts["allocated_total"] = money_text(sum((a.allocation_usd for a in report.allocations), Decimal(0)))
        for a in report.allocations:
            facts[f"alloc:{a.ad_id}:{a.scope_id}"] = money_text(a.allocation_usd)
        if report.test_feasibility is not None:
            facts["available_for_test"] = money_text(report.test_feasibility.available_for_test_usd)
            for v in report.test_feasibility.slots:
                if v.estimated_cost_usd is not None:
                    facts[f"test_cost:{v.slot_id}"] = money_text(v.estimated_cost_usd)
                if v.room_or_shortfall_cents is not None:
                    facts[f"test_room:{v.slot_id}"] = money_text(Decimal(v.room_or_shortfall_cents) / Decimal(100))
    if arms is not None:
        for comp in arms.comparisons:
            for arm in comp.arms:
                base = f"{comp.comparison_id}:{arm.arm_id}"
                facts[f"arm_primary:{base}"] = primary_text(arm.primary)
                facts[f"arm_secondary:{base}"] = secondary_text(arm.secondary)
                facts[f"arm_spend:{base}"] = money_text(arm.total_assigned_spend_usd)
                if arm.primary.qualifying_outcomes is not None:
                    facts[f"arm_outcomes:{base}"] = str(arm.primary.qualifying_outcomes)
    return facts


def resolve_placeholders(text: str, facts: Mapping[str, str]) -> tuple[str, list[str]]:
    """Replace `{fact_id}` with catalogue text; return `(rendered, unknown_ids)`."""
    unknown: list[str] = []

    def _sub(m: re.Match[str]) -> str:
        fid = m.group(1)
        if fid not in facts:
            unknown.append(fid)
            return m.group(0)
        return facts[fid]

    return _PLACEHOLDER_RE.sub(_sub, text), unknown


def placeholder_ids(text: str) -> list[str]:
    return _PLACEHOLDER_RE.findall(text)


def strip_placeholders(text: str) -> str:
    return _PLACEHOLDER_RE.sub("", text)


# --------------------------------------------------------------------------- #
# Column renderers
# --------------------------------------------------------------------------- #
def render_allocations(report: AllocationOptionsReport | None) -> list[dict[str, Any]]:
    if report is None:
        return []
    return [
        {"ad_variant_id": a.ad_id, "scope": {"scope_id": a.scope_id}, "allocation_usd": a.allocation_usd}
        for a in report.allocations
    ]


def render_decision_metrics(perf: CasePerformanceReport) -> list[dict[str, Any]]:
    """One entry per client placement: independently reconstructed primary + secondary facts."""
    out: list[dict[str, Any]] = []
    for pp in perf.placements:
        p, s = pp.primary, pp.secondary
        out.append({
            "ad_variant_id": pp.ad_id,
            "scope": {"scope_id": pp.scope_id},
            "primary": {"name": p.name, "value": p.formatted_value, "unit": p.unit, "status": p.status},
            "secondary": {
                "name": s.name, "value": s.formatted_value, "unit": s.unit, "status": s.status,
                "operator": s.operator, "limit": s.limit_pct, "meets_limit": s.meets_limit,
            },
        })
    return out


def render_analyzed_comparisons(arms: CaseArmsReport | None) -> list[dict[str, Any]]:
    """Completed comparisons rendered from recorded arms only (never from model text)."""
    if arms is None:
        return []
    out: list[dict[str, Any]] = []
    for comp in arms.comparisons:
        varied: list[str] = []
        for _arm, vals in comp.declared_changed_elements:
            for v in vals:
                if v not in varied:
                    varied.append(v)
        held: list[str] = []
        for _arm, vals in comp.declared_held_fixed:
            for v in vals:
                if v not in held:
                    held.append(v)
        parts: list[str] = []
        for arm in comp.arms:
            pr, sc = arm.primary, arm.secondary
            seg = f"{arm.arm_id}: primary {primary_text(pr)} ({pr.status})"
            if pr.qualifying_outcomes is not None:
                seg += f" from {money_text(pr.spend_usd)} spend and {pr.qualifying_outcomes} qualifying outcomes"
            seg += f"; secondary {secondary_text(sc)} ({sc.status})"
            if sc.numerator is not None and sc.denominator is not None:
                seg += f" = {sc.numerator}/{sc.denominator}"
            if sc.meets_limit is True:
                seg += f", meets the {sc.operator} {dec_text(sc.limit_pct)}% limit"
            elif sc.meets_limit is False:
                seg += f", misses the {sc.operator} {dec_text(sc.limit_pct)}% limit"
            else:
                seg += ", limit check undecided"
            if len(arm.delivery_ids) > 1:
                seg += f"; pooled deliveries {', '.join(arm.delivery_ids)}" + (
                    "" if arm.pooling_supported else " (pooling not supported)"
                )
            parts.append(seg)
        pending = [a.arm_id for a in comp.arms if a.primary.status == "pending" or a.secondary.status == "pending"]
        if pending:
            parts.append("pending results: " + ", ".join(pending))
        if comp.design_issues:
            parts.append("design issues: " + "; ".join(comp.design_issues))
        out.append({
            "status": "analyzed",
            "comparison_id": comp.comparison_id,
            "arms": [a.arm_id for a in comp.arms],
            "varied": varied,
            "held_fixed": held,
            "finding": ". ".join(parts) + ".",
        })
    return out


def fmt_ms(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def time_reference(start_ms: int | None, end_ms: int | None) -> str | None:
    if start_ms is None:
        return None
    if end_ms is None or end_ms <= start_ms:
        return fmt_ms(start_ms)
    return f"{fmt_ms(start_ms)}\u2013{fmt_ms(end_ms)}"


@dataclass(frozen=True)
class RenderedRow:
    case_id: str
    columns: dict[str, str]


def assemble_row(
    *,
    case_id: str,
    allocations: Sequence[Mapping[str, Any]],
    unallocated: Decimal,
    metrics: Sequence[Mapping[str, Any]],
    creative: Sequence[Mapping[str, Any]],
    comparisons: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    rationale: str,
) -> dict[str, str]:
    return {
        "case_id": case_id,
        "allocations_json": json_dumps(list(allocations)),
        "unallocated_budget_usd": dec_text(unallocated),
        "decision_metrics_json": json_dumps(list(metrics)),
        "creative_recommendations_json": json_dumps(list(creative)),
        "comparisons_json": json_dumps(list(comparisons)),
        "evidence_refs_json": json_dumps(list(evidence)),
        "rationale": rationale,
    }
