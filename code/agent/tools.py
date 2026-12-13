"""`CaseSession`: the single boundary between the model loop and evidence/policy/media services.

The model supplies tool names and typed arguments only. This class:
    * performs the mandatory `open_case` initialisation (Python, not a model choice);
    * keeps a *retrieval ledger* - the set of IDs that tool results have actually
      returned in this case - so a source merely present in the database is not
      citable until a tool surfaced it;
    * mines exact clauses from request/brief/limit text so semantic claims are
      selected by `clause_id` and bound by Python to the verbatim quote, quantity,
      unit and parent ad/scope before the existing Phase 4 validators run;
    * evaluates options through the unchanged Phase 3/4 policy code and keeps one
      *active option*; changing any operative input mints a new handle and the
      previous handle is retired;
    * dispatches creative inspection to the accepted local services.

Nothing in this module lets the model set a dollar amount, an ID that was never
returned, or a structured request field.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from context.case import CaseEvidence, EvidenceStore
from media.types import (
    CreativeInspectionRequest,
    CreativeInspectionResult,
    MediaSecurityError,
    ObservationValidationError,
    TimeIntervalMs,
)
from policy.allocation import (
    AllocationOptionsReport,
    AllocationValidationError,
    evaluate_options,
    verify_option_handle,
)
from policy.arms import CaseArmsReport, reconstruct_arms
from policy.bounds import BoundsValidationError
from policy.feasibility import FeasibilityValidationError, TestSlotSpec
from policy.metrics import CasePerformanceReport, MetricValidationError, reconstruct_performance
from policy.peers import CasePeersReport, assess_peers
from policy.terms import (
    ClauseClaim,
    TermValidationError,
    resolve_terms,
    usd_to_exact_cents,
)

from . import render
from .schema import MAX_CREATIVE_REQUESTS, MAX_TOOL_RESULT_CHARS

_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])(\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)(%)?(?![A-Za-z0-9_])")
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MD_DATE_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2})\b")

# Obligation triggers are matched against the *active request text only* and each
# match is returned to the model together with the cited sentence.
_TEST_RE = re.compile(
    r"\b(propos\w*|sketch\w*|draft\w*|specify|design\w*|follow-up|controlled)\b[^.?!]*\b(test|experiment)\b"
    r"|\b(test|experiment)\b[^.?!]*\b(propos\w*|sketch\w*|draft\w*|follow-up)\b", re.IGNORECASE)
_CREATIVE_RE = re.compile(
    r"\b(opening|opener|edit|timestamp|first shot|shot|creative change|rewrite|recommend a single|"
    r"new creative|scene)\b", re.IGNORECASE)


class ToolExecutionError(ValueError):
    """A well-typed tool call that cannot be satisfied (unknown handle, unread clause, policy rejection)."""


@dataclass(frozen=True)
class Clause:
    clause_id: str
    source_id: str
    source_field: str
    text: str
    quantities: tuple[dict[str, Any], ...]
    parent_ad_id: str | None = None
    parent_scope_id: str | None = None
    reported_on: date | None = None
    effective_on: date | None = None
    future: bool = False


@dataclass
class ObservationRecord:
    observation_id: str
    ad_id: str
    source_handle: str
    source_kind: str
    state: str
    claim: str
    exact_quote: str | None
    start_ms: int | None
    end_ms: int | None
    overlaps_delivered_window: bool | None
    segment_ids: tuple[str, ...]
    model: str | None
    uncertainty: str | None


@dataclass
class UsageEntry:
    role: str
    provider: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    duration_ms: int | None
    cache: str
    usd: str = "0.000000"
    note: str | None = None


def fit_json(payload: Mapping[str, Any], limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    """Serialize `payload` within `limit` chars by shrinking whole list items (never cutting mid-object)."""
    data = json.loads(json.dumps(payload, default=str))

    def _longest_list(node: Any, path: tuple = ()) -> tuple[int, tuple] | None:
        best: tuple[int, tuple] | None = None
        if isinstance(node, list):
            real = [x for x in node if not (isinstance(x, dict) and "omitted_items" in x)]
            if len(real) > 1:
                best = (len(json.dumps(node)), path)
            for i, v in enumerate(node):
                sub = _longest_list(v, path + (i,))
                if sub and (best is None or sub[0] > best[0]):
                    best = sub
        elif isinstance(node, dict):
            for k, v in node.items():
                sub = _longest_list(v, path + (k,))
                if sub and (best is None or sub[0] > best[0]):
                    best = sub
        return best

    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    guard = 0
    while len(text) > limit and guard < 200:
        guard += 1
        found = _longest_list(data)
        if not found:
            break
        node = data
        for p in found[1]:
            node = node[p]
        real = [x for x in node if not (isinstance(x, dict) and "omitted_items" in x)]
        prev_omit = sum(x["omitted_items"] for x in node if isinstance(x, dict) and "omitted_items" in x)
        keep = max(1, len(real) // 2)
        dropped = len(real) - keep
        node[:] = real[:keep] + [{"omitted_items": prev_omit + dropped}]
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text


def _quantities(text: str, as_of: date) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for m in _NUM_RE.finditer(text):
        try:
            val = Decimal(m.group(2).replace(",", ""))
        except InvalidOperation:
            continue
        kind = "percent" if m.group(3) else ("usd" if m.group(1) else "count")
        out.append({"index": len(out), "text": m.group(0).strip(), "kind": kind, "value": val})
    for m in _ISO_DATE_RE.finditer(text):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        out.append({"index": len(out), "text": m.group(0), "kind": "date", "value": d})
    for m in _MD_DATE_RE.finditer(text):
        mon = _MONTHS.get(m.group(1)[:3].lower())
        try:
            d = date(as_of.year, mon, int(m.group(2)))
        except (ValueError, TypeError):
            continue
        out.append({"index": len(out), "text": m.group(0), "kind": "date", "value": d})
    return tuple(out)


def _sentences(text: str) -> list[str]:
    """Verbatim sentence substrings of `text` (stripped, never rewritten)."""
    out: list[str] = []
    pos = 0
    for m in _SENT_SPLIT_RE.finditer(text):
        seg = text[pos:m.start()].strip()
        if len(seg) >= 12 and seg in text:
            out.append(seg)
        pos = m.end()
    tail = text[pos:].strip()
    if len(tail) >= 12:
        out.append(tail)
    return out


class CaseSession:
    """All state for one case: evidence, ledger, active option, observations, trace."""

    def __init__(
        self,
        store: EvidenceStore,
        case_id: str,
        dataset_dir: Path,
        *,
        vision_adapter_factory: Callable[[], Any] | None = None,
        audio_service: Callable[..., Any] | None = None,
        media_cache_dir: Path | None = None,
        repair_budget: list[int] | None = None,
    ) -> None:
        self.dataset_dir = Path(dataset_dir)
        self.case: CaseEvidence = store.get_case(case_id)
        self.vision_adapter_factory = vision_adapter_factory
        self.audio_service = audio_service
        self.media_cache_dir = media_cache_dir
        self.repair_budget = repair_budget if repair_budget is not None else [1]
        self.perf: CasePerformanceReport = reconstruct_performance(self.case)
        self._arms: CaseArmsReport | None = None
        self._peers: CasePeersReport | None = None
        self.ledger: set[str] = set()
        self.clauses: dict[str, Clause] = {}
        self._returned_clauses: set[str] = set()
        self.observations: dict[str, ObservationRecord] = {}
        self.creative_requests_used = 0
        self.active_report: AllocationOptionsReport | None = None
        self.active_claims: tuple[ClauseClaim, ...] = ()
        self.active_slots: tuple[TestSlotSpec, ...] = ()
        self.retired_handles: list[str] = []
        self.facts: dict[str, str] = {}
        self.usage: list[UsageEntry] = []
        self.flags: list[str] = []
        self.opened = False
        self._ad_ids = tuple(sorted({d.ad.ad_id for d in self.case.deliveries}))
        self._scope_ids = tuple(sorted(s.scope_id for s in self.case.client_scopes))
        self._mine_clauses()

    @property
    def arms(self) -> CaseArmsReport:
        if self._arms is None:
            self._arms = reconstruct_arms(self.case, performance=self.perf)
        return self._arms

    @property
    def peers(self) -> CasePeersReport:
        if self._peers is None:
            self._peers = assess_peers(self.case, performance=self.perf)
        return self._peers

    def _add_clause(self, **kw: Any) -> None:
        cid = f"cl_{len(self.clauses) + 1}"
        self.clauses[cid] = Clause(clause_id=cid, quantities=_quantities(kw["text"], self.case.as_of), **kw)

    def _mine_clauses(self) -> None:
        c = self.case
        for s in _sentences(c.request.question):
            self._add_clause(source_id=c.case_id, source_field="request.question", text=s,
                             reported_on=None, effective_on=None)
        for s in _sentences(c.brief.text):
            self._add_clause(source_id=c.brief.campaign_id, source_field="brief.text", text=s)
        for lg in c.ad_limits:
            for lim in lg.active_limits:
                if lim.reason:
                    self._add_clause(source_id=lim.limit_id, source_field="ad_limit.reason", text=lim.reason,
                                     parent_ad_id=lim.ad_id, parent_scope_id=lim.scope_id,
                                     reported_on=lim.reported_on, effective_on=lim.effective_on)
            for lim in lg.announced_future_limits:
                if lim.reason:
                    self._add_clause(source_id=lim.limit_id, source_field="ad_limit.reason", text=lim.reason,
                                     parent_ad_id=lim.ad_id, parent_scope_id=lim.scope_id,
                                     reported_on=lim.reported_on, effective_on=lim.effective_on, future=True)
        for b in c.deliveries:
            for fld, txt in (("ad.ad_copy", b.ad.ad_copy), ("ad.cta", b.ad.cta)):
                if txt:
                    key = (b.ad.ad_id, fld)
                    if any((cl.source_id, cl.source_field) == key for cl in self.clauses.values()):
                        continue
                    self._add_clause(source_id=b.ad.ad_id, source_field=fld, text=txt, parent_ad_id=b.ad.ad_id)

    def requirements(self) -> list[dict[str, Any]]:
        reqs: list[dict[str, Any]] = [
            {"id": "allocation", "text": "Allocate the request budget exactly across eligible placements."},
            {"id": "decision_metrics", "text": "Report primary and secondary facts for each placement."},
        ]
        for comp in self.case.comparisons:
            reqs.append({"id": f"analyzed_comparison:{comp.comparison_id}",
                         "text": "Report both recorded arms with spend, outcomes, both metrics and pending status."})
        for cl in self.clauses.values():
            if cl.source_field != "request.question":
                continue
            if _TEST_RE.search(cl.text):
                reqs.append({"id": "proposed_test", "clause_id": cl.clause_id,
                             "text": "Propose a test: named arms, varied, held fixed, switch condition."})
                break
        for cl in self.clauses.values():
            if cl.source_field == "request.question" and _CREATIVE_RE.search(cl.text):
                reqs.append({"id": "creative_recommendation", "clause_id": cl.clause_id,
                             "text": "Recommend a creative element change grounded in an observation or exact copy."})
                break
        return reqs

    def required_deliverables(self) -> set[str]:
        ids = {r["id"] for r in self.requirements()}
        out = set()
        if "proposed_test" in ids:
            out.add("proposed_test")
        if "creative_recommendation" in ids:
            out.add("creative_recommendation")
        return out

    def open_case(self) -> dict[str, Any]:
        c, r = self.case, self.case.request
        rows: list[dict[str, Any]] = []
        for pp in self.perf.placements:
            ids = list(pp.primary.selected_report_ids) + list(pp.secondary.selected_report_ids)
            sc = pp.scope
            rows.append({
                "ad": pp.ad_id, "scope": pp.scope_id,
                "market": f"{sc.country}/{sc.region}", "lang": sc.language, "eligible": pp.scope_eligible,
                "spend": render.money_text(pp.total_spend_usd),
                "primary": f"{render.primary_text(pp.primary)} [{pp.primary.status}]",
                "secondary": f"{render.secondary_text(pp.secondary)} [{pp.secondary.status}] meets={pp.secondary.meets_limit}",
                "reports": ids,
                "active_cap": next((render.money_text(l.max_spend_usd) for l in pp.active_limits), None),
            })
            self.ledger.update(ids)
            self.ledger.update((pp.ad_id, pp.scope_id))
            self.ledger.update(l.limit_id for l in pp.active_limits)
        ads = []
        for b in c.deliveries:
            if any(a["ad"] == b.ad.ad_id for a in ads):
                continue
            kinds = sorted({a.file_info.detected_format for a in b.ad.media_assets})
            ads.append({"ad": b.ad.ad_id, "media": kinds or ["text_only"], "cards": len(b.ad.media_assets),
                        "copy": (b.ad.ad_copy or "")[:140], "cta": b.ad.cta})
        comps = [comp.comparison_id for comp in c.comparisons]
        self.ledger.update(comps)
        self.ledger.add(c.case_id)
        self.ledger.add(c.brief.campaign_id)
        self.opened = True
        return {
            "case_id": c.case_id, "as_of": str(c.as_of), "decision_deadline": str(r.decision_deadline),
            "request": {
                "question": r.question, "budget_usd": render.dec_text(r.budget_usd), "objective": r.objective,
                "success_event": r.success_event, "outcome_value_usd": r.outcome_value_usd,
                "incentive_cost_usd": r.incentive_cost_usd, "secondary": {
                    "metric": r.secondary_metric, "operator": r.secondary_operator,
                    "limit_pct": render.dec_text(r.secondary_limit_pct)},
            },
            "brief_title": c.brief.title,
            "candidates": rows,
            "creatives": ads,
            "completed_comparisons": comps,
            "limits": [l.limit_id for g in c.ad_limits for l in g.active_limits],
            "peer_deliveries": len(c.peer_deliveries),
            "clauses_available": len(self.clauses),
            "requirements": self.requirements(),
            "unresolved_obligations": list(self.perf.unresolved_clauses),
            "flags": list(c.flags),
        }

    def _known_handle(self, h: str) -> bool:
        return h in self.ledger or h in self._ad_ids or h in self._scope_ids

    def inspect_records(self, handles: Sequence[str], focus: str) -> dict[str, Any]:
        for h in handles:
            if not self._known_handle(h):
                raise ToolExecutionError(f"handle {h!r} was not returned by open_case for this case.")
        hs = set(handles)
        pays: dict[str, Any] = {"focus": focus, "handles": list(handles)}
        if focus == "performance":
            pays["placements"] = [self._placement_facts(pp) for pp in self.perf.placements
                                  if pp.ad_id in hs or pp.scope_id in hs or not hs]
        elif focus == "comparisons":
            comps = [cp for cp in self.arms.comparisons if cp.comparison_id in hs or not hs]
            pays["comparisons"] = [self._comparison_facts(cp) for cp in comps]
        elif focus == "peers":
            pays["peers"] = [self._peer_facts(p) for p in self.peers.peers][:8]
            pays["peers_missing_secondary"] = self.peers.peers_missing_secondary_count
        elif focus == "limits":
            lims = []
            for lg in self.case.ad_limits:
                if hs and lg.ad_id not in hs and lg.scope_id not in hs:
                    continue
                for l in lg.active_limits:
                    lims.append({"limit_id": l.limit_id, "ad": l.ad_id, "scope": l.scope_id,
                                 "max_spend_usd": l.max_spend_usd, "remaining_capacity": l.remaining_capacity,
                                 "effective_on": str(l.effective_on), "status": "active", "reason": l.reason})
                    self.ledger.add(l.limit_id)
                for l in lg.announced_future_limits:
                    lims.append({"limit_id": l.limit_id, "ad": l.ad_id, "scope": l.scope_id,
                                 "max_spend_usd": l.max_spend_usd, "effective_on": str(l.effective_on),
                                 "status": "future_not_active_today", "reason": l.reason})
                    self.ledger.add(l.limit_id)
            pays["limits"] = lims
            pays["scopes"] = [{"scope": s.scope_id, "eligible": bool(s.eligible), "cap_usd": s.max_spend_usd,
                               "market": f"{s.country}/{s.region}", "lang": s.language}
                              for s in self.case.client_scopes if not hs or s.scope_id in hs]
        elif focus in ("clauses", "tests"):
            pays["clauses"] = self._clause_listing(hs, tests_only=(focus == "tests"))
        else:
            raise ToolExecutionError(f"unsupported focus {focus!r}.")
        return pays

    def _placement_facts(self, pp: Any) -> dict[str, Any]:
        p, s = pp.primary, pp.secondary
        self.ledger.update(p.selected_report_ids)
        self.ledger.update(s.selected_report_ids)
        self.ledger.update(p.rejected_report_ids)
        self.ledger.update(s.rejected_report_ids)
        return {
            "ad": pp.ad_id, "scope": pp.scope_id, "deliveries": list(pp.delivery_ids),
            "spend": render.money_text(pp.total_spend_usd),
            "primary": {"value": render.primary_text(p), "status": p.status, "outcomes": p.qualifying_outcomes,
                        "reports": list(p.selected_report_ids), "rejected_reports": list(p.rejected_report_ids),
                        "reasons": list(p.reasons)[:3]},
            "secondary": {"value": render.secondary_text(s), "status": s.status, "num": s.numerator,
                          "den": s.denominator, "window_days": s.window_days, "meets_limit": s.meets_limit,
                          "reports": list(s.selected_report_ids), "reasons": list(s.reasons)[:3]},
        }

    def _comparison_facts(self, cp: Any) -> dict[str, Any]:
        self.ledger.add(cp.comparison_id)
        arms = []
        for a in cp.arms:
            self.ledger.update(a.primary.selected_report_ids)
            self.ledger.update(a.secondary.selected_report_ids)
            arms.append({
                "arm": a.arm_id, "deliveries": list(a.delivery_ids), "ads": list(a.ad_ids), "scopes": list(a.scope_ids),
                "spend": render.money_text(a.total_assigned_spend_usd),
                "primary": f"{render.primary_text(a.primary)} [{a.primary.status}]",
                "outcomes": a.primary.qualifying_outcomes,
                "secondary": f"{render.secondary_text(a.secondary)} [{a.secondary.status}] meets={a.secondary.meets_limit}",
                "num_den": [a.secondary.numerator, a.secondary.denominator],
                "pooling_supported": a.pooling_supported,
                "reports": list(a.primary.selected_report_ids) + list(a.secondary.selected_report_ids),
            })
        return {"comparison_id": cp.comparison_id, "design_complete": cp.design_complete,
                "design_issues": list(cp.design_issues), "arms": arms,
                "declared_changed": [list(x[1]) for x in cp.declared_changed_elements],
                "declared_held_fixed": [list(x[1]) for x in cp.declared_held_fixed],
                "direction": cp.directional_summary.direction}

    def _peer_facts(self, p: Any) -> dict[str, Any]:
        self.ledger.update(p.supporting_source_ids)
        ctx = [{"client_scope": cc.client_scope_id, "primary_comparable": cc.primary_benchmark_comparable,
                "secondary_comparable": cc.secondary_benchmark_comparable,
                "why_not": list(cc.blocking_reasons)[:2]} for cc in p.context_comparisons[:3]]
        return {"peer_delivery": p.delivery_id, "ad": p.ad_id, "brand": p.brand,
                "spend": render.money_text(p.spend_usd), "primary": render.primary_text(p.primary_for_request_event),
                "secondary": render.secondary_text(p.secondary_for_request_metric),
                "has_media": p.has_media_assets, "contexts": ctx}

    def _clause_listing(self, hs: set[str], *, tests_only: bool) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for cl in self.clauses.values():
            if cl.source_field in ("ad.ad_copy", "ad.cta") and cl.parent_ad_id not in hs:
                continue
            if cl.source_field == "ad_limit.reason" and hs and cl.parent_ad_id not in hs and cl.parent_scope_id not in hs:
                continue
            if tests_only and not re.search(r"\b(test|arm|experiment|minimum|per arm|reserve|deadline|result)\b",
                                            cl.text, re.IGNORECASE):
                continue
            self._returned_clauses.add(cl.clause_id)
            self.ledger.add(cl.source_id)
            rows.append({
                "clause_id": cl.clause_id, "source": cl.source_id, "field": cl.source_field, "text": cl.text,
                "qty": [{"i": q["index"], "kind": q["kind"], "text": q["text"]} for q in cl.quantities],
                "parent": {"ad": cl.parent_ad_id, "scope": cl.parent_scope_id}
                if (cl.parent_ad_id or cl.parent_scope_id) else None,
                "future_not_active": cl.future or None,
            })
        return rows

    def inspect_creative(self, ad_handles: Sequence[str], question: str, *, card_index: int | None = None,
                         modality: str | None = None, start_ms: int | None = None,
                         end_ms: int | None = None) -> dict[str, Any]:
        if self.creative_requests_used >= MAX_CREATIVE_REQUESTS:
            raise ToolExecutionError(f"creative request limit {MAX_CREATIVE_REQUESTS} exhausted.")
        for h in ad_handles:
            if h not in self._ad_ids:
                raise ToolExecutionError(f"ad handle {h!r} is not a client ad returned by open_case.")
        if len(ad_handles) > 2 or len(set(ad_handles)) != len(ad_handles):
            raise ToolExecutionError("inspect_creative takes one or two distinct ad handles.")
        if (start_ms is None) != (end_ms is None):
            raise ToolExecutionError("start_ms and end_ms must be supplied together.")
        try:
            interval = TimeIntervalMs(start_ms, end_ms) if start_ms is not None else None
        except (MediaSecurityError, ValueError) as exc:
            raise ToolExecutionError(f"invalid interval ({start_ms}, {end_ms}): {exc}") from exc
        by_id = {b.ad.ad_id: b.ad for b in self.case.deliveries}
        formats = {a.file_info.detected_format for h in ad_handles for a in by_id[h].media_assets}
        mod = modality or "auto"
        if mod == "audio" and "mp4" not in formats:
            raise ToolExecutionError("audio modality requires a video ad; this ad has no mp4 asset.")
        route = "uniform_frames" if "mp4" in formats else ("image_only" if "jpeg" in formats else "text_only")
        self.creative_requests_used += 1
        t0 = time.monotonic()
        try:
            req = CreativeInspectionRequest(
                ad_ids=tuple(ad_handles), question=question, modality=mod, route=route,
                card_index=card_index, interval_ms=interval, include_audio=(mod == "audio"))
            res = self._audio(req) if mod == "audio" else self._vision(req)
        except (MediaSecurityError, ObservationValidationError, ValueError) as exc:
            raise ToolExecutionError(f"creative inspection rejected: {exc}") from exc
        self.usage.append(UsageEntry(
            role="media", provider=res.provider, model=res.model_returned or res.model_requested,
            input_tokens=(res.usage_record or {}).get("input_tokens"),
            output_tokens=(res.usage_record or {}).get("output_tokens"),
            duration_ms=int((time.monotonic() - t0) * 1000),
            cache="hit" if res.cache_hit else "miss",
            usd=str((res.usage_record or {}).get("estimated_usd", "0.000000")), note=res.status))
        if res.status != "ok":
            raise ToolExecutionError(f"creative inspection status={res.status}: {res.error_message}")
        out_obs: list[dict[str, Any]] = []
        for o in res.observations:
            oid = f"obs_{len(self.observations) + 1}"
            aid = o.bound_ad_id or ad_handles[0]
            rec = ObservationRecord(
                observation_id=oid, ad_id=aid, source_handle=o.source_handle, source_kind=o.source_kind,
                state=o.state, claim=o.claim, exact_quote=o.exact_quote, start_ms=o.original_start_ms,
                end_ms=o.original_end_ms, overlaps_delivered_window=o.overlaps_delivered_window,
                segment_ids=tuple(o.overlapping_segment_ids), model=res.model_returned,
                uncertainty=o.uncertainty_reason)
            self.observations[oid] = rec
            self.ledger.add(oid)
            self.ledger.update(rec.segment_ids)
            out_obs.append({
                "observation_id": oid, "ad": aid, "kind": o.source_kind, "state": o.state, "claim": o.claim[:240],
                "quote": (o.exact_quote or "")[:160] or None,
                "time": render.time_reference(o.original_start_ms, o.original_end_ms),
                "within_delivered_window": o.overlaps_delivered_window, "segments": list(rec.segment_ids),
                "uncertainty": o.uncertainty_reason,
            })
        return {"model": res.model_returned, "cache_hit": res.cache_hit, "observations": out_obs,
                "unresolved": [u.reason if hasattr(u, "reason") else str(u) for u in res.unresolved][:4],
                "creative_requests_left": MAX_CREATIVE_REQUESTS - self.creative_requests_used}

    def _vision(self, req: CreativeInspectionRequest) -> CreativeInspectionResult:
        from media.inspect import inspect_creative as _inspect
        from providers.cache import ObservationCache
        adapter = self.vision_adapter_factory() if self.vision_adapter_factory else None
        cache = ObservationCache(self.media_cache_dir) if self.media_cache_dir else None
        return _inspect(self.case, req, dataset_dir=self.dataset_dir, adapter=adapter, cache=cache,
                        repair_budget=self.repair_budget, probe_id=f"{self.case.case_id}:{uuid.uuid4().hex[:6]}")

    def _audio(self, req: CreativeInspectionRequest) -> CreativeInspectionResult:
        if self.audio_service is None:
            raise ToolExecutionError("no audio service configured for this run.")
        return self.audio_service(self.case, req, self.dataset_dir, self.media_cache_dir)

    def _build_claims(self, raw_claims: Sequence[Mapping[str, Any]]) -> tuple[ClauseClaim, ...]:
        out: list[ClauseClaim] = []
        for i, rc in enumerate(raw_claims):
            cid = rc["clause_id"]
            cl = self.clauses.get(cid)
            if cl is None or cid not in self._returned_clauses:
                raise ToolExecutionError(f"claims[{i}]: clause {cid!r} was not returned by inspect_records(focus=clauses).")
            ad, sc = rc.get("ad_handle"), rc.get("scope_handle")
            for h, pool, nm in ((ad, self._ad_ids, "ad_handle"), (sc, self._scope_ids, "scope_handle")):
                if h is not None and h not in pool:
                    raise ToolExecutionError(f"claims[{i}].{nm}: {h!r} is not a case-local handle.")
            ctype = rc["claim_type"]
            qi = rc.get("quantity_index")
            qty = None
            if qi is not None:
                if qi < 0 or qi >= len(cl.quantities):
                    raise ToolExecutionError(f"claims[{i}].quantity_index {qi} out of range for {cid}.")
                qty = cl.quantities[qi]
            money = ctype in ("indivisible_block", "signed_contribution", "incentive_cost", "min_allocation")
            if money:
                if qty is None or qty["kind"] != "usd":
                    raise ToolExecutionError(f"claims[{i}]: {ctype} requires a USD quantity_index from clause {cid}.")
                unit, value = "USD", qty["value"]
            elif ctype == "tie_preference":
                if qty is None or qty["kind"] != "count":
                    raise ToolExecutionError(f"claims[{i}]: tie_preference requires a count quantity.")
                unit, value = "count", int(qty["value"])
            elif ctype in ("mandatory_rollout", "creative_restriction"):
                unit, value = "boolean", True
            else:
                tv = rc.get("text_value")
                if not tv:
                    raise ToolExecutionError(f"claims[{i}]: {ctype} requires text_value.")
                unit, value = "text", tv
            out.append(ClauseClaim(
                claim_id=f"claim_{i + 1}_{cid}", claim_type=ctype, source_id=cl.source_id,
                source_field=cl.source_field, exact_quote=cl.text, unit=unit, value=value,
                scope_id=sc, ad_id=ad, reported_on=cl.reported_on if cl.source_field == "ad_limit.reason" else None,
                effective_on=cl.effective_on if cl.source_field == "ad_limit.reason" else None))
        return tuple(out)

    def _build_slots(self, raw_slots: Sequence[Mapping[str, Any]]) -> tuple[TestSlotSpec, ...]:
        specs: list[TestSlotSpec] = []
        for i, rs in enumerate(raw_slots):
            def _qty(cid: str | None, idx: int | None, kind: str) -> Any:
                if cid is None:
                    return None
                cl = self.clauses.get(cid)
                if cl is None or cid not in self._returned_clauses:
                    raise ToolExecutionError(f"test_slots[{i}]: clause {cid!r} was not returned by inspect_records.")
                qs = [q for q in cl.quantities if q["kind"] == kind]
                if idx is not None:
                    qs = [q for q in cl.quantities if q["index"] == idx and q["kind"] == kind]
                if not qs:
                    raise ToolExecutionError(f"test_slots[{i}]: clause {cid} has no {kind} quantity at the given index.")
                return qs[0]["value"], cl.source_id

            price = _qty(rs.get("price_clause_id"), rs.get("price_quantity_index"), "usd")
            deadline = _qty(rs.get("deadline_clause_id"), None, "date")
            arms = tuple(rs["arm_names"]) or ("arm_a", "arm_b")
            mins = rs.get("min_recipients_per_arm")
            srcs = tuple(x[1] for x in (price, deadline) if x)
            specs.append(TestSlotSpec(
                slot_id=rs["slot_id"], arm_names=arms,
                pricing_mode=rs.get("pricing_mode") or "per_arm",
                unit_price_cents=(usd_to_exact_cents(price[0], context=f"test_slots[{i}].price") if price else None),
                arm_min_recipients=((int(mins),) * len(arms)) if mins is not None else (),
                test_result_deadline=(deadline[0] if deadline else None),
                supporting_source_ids=srcs))
        return tuple(specs)

    def evaluate_options(self, claims: Sequence[Mapping[str, Any]] | None = None,
                         test_slots: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        built_claims = self._build_claims(claims or ())
        built_slots = self._build_slots(test_slots or ())
        try:
            report = evaluate_options(self.case, performance=self.perf, claims=built_claims, test_slots=built_slots)
        except (TermValidationError, AllocationValidationError, BoundsValidationError,
                FeasibilityValidationError, MetricValidationError) as exc:
            raise ToolExecutionError(f"options rejected by policy validation: {exc}") from exc
        if self.active_report is not None and self.active_report.option_handle != report.option_handle:
            self.retired_handles.append(self.active_report.option_handle)
        self.active_report, self.active_claims, self.active_slots = report, built_claims, built_slots
        self.facts = render.build_fact_catalogue(self.perf, report, self.arms)
        return self._option_facts(report)

    def _option_facts(self, rep: AllocationOptionsReport) -> dict[str, Any]:
        tf = rep.test_feasibility
        facts_view = {k: v for k, v in self.facts.items()
                      if k in ("budget", "unallocated", "allocated_total", "secondary_limit", "available_for_test")
                      or k.startswith(("alloc:", "test_", "primary:", "secondary:", "arm_primary:", "arm_secondary:"))}
        self.ledger.update(rep.supporting_source_ids)
        return {
            "option_handle": rep.option_handle, "plan_status": rep.plan_status,
            "optimality_proven": rep.optimality_proven,
            "allocations": [{"ad": a.ad_id, "scope": a.scope_id, "usd": render.money_text(a.allocation_usd),
                             "binding": list(a.binding_constraints)} for a in rep.allocations],
            "unallocated": render.money_text(rep.unallocated_usd),
            "excluded": [{"ad": c.ad_id, "scope": c.scope_id, "why": list(c.blocking_reasons + c.unresolved_reasons)[:3]}
                         for c in rep.excluded_rivals][:8],
            "counterfactuals": [c.summary[:160] for c in rep.counterfactuals][:3],
            "missing_evidence": list(rep.missing_evidence)[:5], "conflicts": list(rep.conflicts)[:5],
            "tests": None if tf is None else [{
                "slot": v.slot_id, "cost": render.money_text(v.estimated_cost_usd), "fits_budget": v.fits_budget,
                "fits_deadline": v.fits_deadline, "executable": v.executable, "reasons": list(v.reasons)[:3]}
                for v in tf.slots],
            "fact_ids": facts_view,
            "note": "Use {fact_id} placeholders in rationale text; never type digits.",
        }

    def option_is_current(self, handle: str) -> tuple[bool, str]:
        """True only if `handle` is the active option AND still matches freshly resolved terms."""
        rep = self.active_report
        if rep is None:
            return False, "no option has been evaluated in this case."
        if handle != rep.option_handle:
            why = "retired by a later evaluation" if handle in self.retired_handles else "unknown to this case"
            return False, f"option handle {handle[:12]}... is {why}."
        try:
            terms = resolve_terms(self.case, performance=self.perf, claims=self.active_claims)
        except TermValidationError as exc:
            return False, f"current terms no longer resolve: {exc}"
        if not verify_option_handle(rep, terms):
            return False, "operative inputs changed since evaluation; re-run evaluate_options."
        return True, ""
