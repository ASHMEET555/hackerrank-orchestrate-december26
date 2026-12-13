"""Phase 6 bounded investigator tool loop (`agent/loop.py`).

Design:
  1. `NormalizedReasoningClient` unifies `LocalReasoningAdapter` (`call_structured`
     with grammar-constrained JSON envelope) and `GroqReasoningAdapter`
     (`call_reasoning` with OpenAI function tool declarations) behind ONE method
     `request_calls(messages, system_prompt)`. Provider stays fixed for the entire
     case and its repair; zero silent failover.
  2. `run_case_loop` runs:
       - mandatory `open_case` in Python
       - up to `MAX_MODEL_TURNS` (6) normal model turns
       - at most `MAX_CREATIVE_REQUESTS` (3) creative inspections
       - at most `MAX_SCHEMA_REPAIRS` (1) shared repair across the case
     Every tool call is validated via `schema.normalize_call` before dispatch to
     `CaseSession`. Every `submit_plan` is rendered by Python (`agent/render.py`)
     and independently validated by `validate.py`.
  3. On unrecoverable failure (provider outage, two malformed responses, turn
     exhaustion, or unrepairable validation failure), `build_fallback_row`
     constructs an honest validated fallback row (empty allocations, full
     request budget, independently verified metrics & sources only) and records
     a failure marker outside the 8 official CSV columns.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from providers.groq import GroqPermanentError, GroqQuotaOrTransientError
from providers.local import LlamaCppServerManager, LocalRuntimeError

from . import render
from .schema import (
    MAX_CALLS_PER_TURN,
    MAX_CREATIVE_REQUESTS,
    MAX_MODEL_TURNS,
    MAX_SCHEMA_REPAIRS,
    RULE_VERSION,
    SCHEMA_VERSION,
    ToolArgumentError,
    groq_tool_declarations,
    local_envelope_schema,
    normalize_call,
)
from .tools import CaseSession, ToolExecutionError, UsageEntry, fit_json
import validate as val_mod

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
INVESTIGATE_PROMPT_PATH = PROMPTS_DIR / "investigate.md"
SUBMIT_PROMPT_PATH = PROMPTS_DIR / "submit.md"


def load_phase6_prompts() -> tuple[str, str, str]:
    """Load `(investigate_text, submit_text, combined_sha256)`."""
    inv = INVESTIGATE_PROMPT_PATH.read_text(encoding="utf-8")
    sub = SUBMIT_PROMPT_PATH.read_text(encoding="utf-8")
    sha = hashlib.sha256((inv + "\n---\n" + sub).encode("utf-8")).hexdigest()
    return inv, sub, sha


class ReasoningProviderError(RuntimeError):
    """Raised on provider outage, timeout, quota exhaustion, or auth failure."""

    def __init__(self, message: str, *, quota_exhausted: bool = False) -> None:
        super().__init__(message)
        self.quota_exhausted = quota_exhausted


@dataclass(frozen=True)
class ModelTurnResult:
    """Normalized output of one reasoning model turn."""

    raw_calls: tuple[Any, ...]
    raw_text: str
    provider: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


class NormalizedReasoningClient:
    """Uniform wrapper over `LocalReasoningAdapter`, `GroqReasoningAdapter`, or a test double."""

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter
        self.provider = getattr(adapter, "provider_name", "unknown")
        self.model = getattr(adapter, "model", "unknown")
        self._local_schema = local_envelope_schema()
        self._groq_tools = groq_tool_declarations()

    def request_calls(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        json_schema: dict[str, Any] | None = None,
    ) -> ModelTurnResult:
        """Issue one bounded reasoning turn; never switches provider or adds hidden retries."""
        t0 = time.monotonic()
        # 1. Groq / function-calling adapter path (`call_reasoning`)
        if hasattr(self.adapter, "call_reasoning"):
            full_msgs = [{"role": "system", "content": system_prompt}] + list(messages)
            try:
                resp = self.adapter.call_reasoning(
                    messages=full_msgs,
                    tools=self._groq_tools,
                    max_tokens=1024,
                )
            except GroqQuotaOrTransientError as exc:
                msg = str(exc)
                is_daily = "daily" in msg.lower() or "tpd" in msg.lower() or "429" in msg
                raise ReasoningProviderError(msg, quota_exhausted=is_daily) from exc
            except (GroqPermanentError, Exception) as exc:
                raise ReasoningProviderError(f"Groq reasoning error: {exc}") from exc
            calls = tuple(resp.tool_calls)
            raw_txt = resp.content or ""
            if not calls and raw_txt.strip():
                # Allow fallback JSON parse if model wrote JSON envelope in content
                try:
                    parsed = json.loads(raw_txt)
                    if isinstance(parsed, dict) and isinstance(parsed.get("calls"), list):
                        calls = tuple(parsed["calls"])
                except ValueError:
                    pass
            return ModelTurnResult(
                raw_calls=calls,
                raw_text=raw_txt,
                provider=self.provider,
                model=resp.model_returned or resp.model_requested,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                latency_ms=resp.latency_ms,
            )

        # 2. Local grammar-constrained JSON adapter path (`call_structured`)
        if hasattr(self.adapter, "call_structured"):
            user_blob = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in messages)
            try:
                resp = self.adapter.call_structured(
                    system_prompt=system_prompt,
                    user_prompt=user_blob,
                    json_schema=(json_schema if json_schema is not None else self._local_schema),
                )
            except (LocalRuntimeError, Exception) as exc:
                raise ReasoningProviderError(f"Local reasoning error: {exc}") from exc
            raw_txt = (resp.raw_text or "").strip()
            calls: tuple[Any, ...] = ()
            if raw_txt:
                try:
                    parsed = json.loads(raw_txt)
                    if isinstance(parsed, dict) and isinstance(parsed.get("calls"), list):
                        calls = tuple(parsed["calls"])
                except ValueError:
                    # Leave `calls` empty so the loop triggers its bounded single repair.
                    calls = ()
            return ModelTurnResult(
                raw_calls=calls,
                raw_text=raw_txt,
                provider=self.provider,
                model=resp.model_returned or resp.model_requested,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                latency_ms=resp.latency_ms,
            )

        raise ReasoningProviderError(f"Unsupported reasoning adapter type: {type(self.adapter).__name__}")


@dataclass
class CaseRunOutcome:
    """Complete result of running one case through the Phase 6 investigator loop."""

    case_id: str
    row: dict[str, str]
    trace: dict[str, Any]
    is_fallback: bool
    failure_reason: str | None
    quota_exhausted: bool
    option_handle: str | None
    validation_errors: tuple[str, ...]


def _assemble_submission_row(session: CaseSession, args: Mapping[str, Any]) -> dict[str, str]:
    """Assemble the 8 official CSV columns strictly from computed facts + validated `submit_plan` args."""
    rep = session.active_report
    assert rep is not None

    allocs = render.render_allocations(rep)
    metrics = render.render_decision_metrics(session.perf)
    comparisons = render.render_analyzed_comparisons(session.arms)

    # Proposed test (when submitted)
    pt = args.get("proposed_test")
    if pt is not None:
        pt_arms = list(pt.get("arm_names") or ())
        if not pt_arms and pt.get("control_arm") and pt.get("treatment_arm"):
            pt_arms = [str(pt["control_arm"]).strip(), str(pt["treatment_arm"]).strip()]
        comp_obj: dict[str, Any] = {
            "status": "proposed",
            "comparison_id": None,
            "arms": pt_arms,
            "varied": list(pt["varied"]),
            "held_fixed": list(pt["held_fixed"]),
            "decision_rule": str(pt["decision_rule"]).strip(),
        }
        slot_id = pt.get("slot_id")
        if slot_id and rep.test_feasibility is not None:
            for sv in rep.test_feasibility.slots:
                if sv.slot_id == slot_id:
                    if sv.estimated_cost_usd is not None:
                        comp_obj["estimated_cost_usd"] = sv.estimated_cost_usd
                        comp_obj["available_for_test_usd"] = sv.available_for_test_usd
                        comp_obj["fits_budget"] = sv.fits_budget
                    if sv.test_result_deadline is not None:
                        comp_obj["fits_deadline"] = sv.fits_deadline
                    break
        comparisons.append(comp_obj)

    # Creative recommendations (when submitted)
    creatives: list[dict[str, Any]] = []
    for rec in args.get("creative_recommendations") or []:
        cobj: dict[str, Any] = {
            "ad_variant_id": rec.get("ad_handle"),
            "element": str(rec["element"]).strip(),
            "proposed_change": str(rec["proposed_change"]).strip(),
        }
        obs_id = rec.get("observation_id")
        if obs_id and obs_id in session.observations:
            obs = session.observations[obs_id]
            tref = render.time_reference(obs.start_ms, obs.end_ms)
            if tref:
                cobj["reference"] = tref
            if obs.segment_ids:
                cobj["source_id"] = obs.segment_ids[0]
        creatives.append(cobj)

    # Rationale assembled from validated `{fact_id}` placeholders
    rationale_parts: list[str] = []
    for rp in args.get("rationale_points") or []:
        rendered_txt, _ = render.resolve_placeholders(str(rp["text"]).strip(), session.facts)
        rationale_parts.append(rendered_txt)
    rationale = " ".join(rationale_parts).strip()

    # Evidence references strictly drawn from verified provenance IDs in `session.ledger`
    ev_refs: list[dict[str, str]] = []
    seen_ev: set[str] = set()

    def _add_ev(sid: str, detail: str) -> None:
        if sid in seen_ev or sid not in session.ledger:
            return
        if not session.case.provenance.contains(sid):
            return
        seen_ev.add(sid)
        ev_refs.append({"source_id": sid, "detail": detail})

    _add_ev(
        session.case.case_id,
        f"Request budget {render.money_text(session.case.request.budget_usd)}, objective {session.case.request.objective}, "
        f"secondary {session.case.request.secondary_metric} {session.case.request.secondary_operator} "
        f"{render.dec_text(session.case.request.secondary_limit_pct)}%.",
    )
    for comp in session.arms.comparisons:
        _add_ev(comp.comparison_id, f"Completed comparison {comp.comparison_id} with arms {[a.arm_id for a in comp.arms]}.")
    for pp in session.perf.placements:
        for rid in pp.primary.selected_report_ids:
            _add_ev(rid, f"Selected primary report {rid} for {pp.ad_id} in {pp.scope_id} ({render.primary_text(pp.primary)}).")
        for rid in pp.secondary.selected_report_ids:
            _add_ev(rid, f"Selected secondary report {rid} for {pp.ad_id} in {pp.scope_id} ({render.secondary_text(pp.secondary)}).")
        for lim in pp.active_limits:
            _add_ev(lim.limit_id, f"Active limit {lim.limit_id} for {pp.ad_id} in {pp.scope_id}.")
    for obs in session.observations.values():
        for seg_id in obs.segment_ids:
            _add_ev(seg_id, f"Delivered video segment {seg_id} overlapping creative observation {obs.observation_id}.")

    return render.assemble_row(
        case_id=session.case.case_id,
        allocations=allocs,
        unallocated=rep.unallocated_usd,
        metrics=metrics,
        creative=creatives,
        comparisons=comparisons,
        evidence=ev_refs,
        rationale=rationale,
    )


def build_fallback_row(session: CaseSession, reason: str) -> dict[str, str]:
    """Construct an honest validated fallback row on unrecoverable failure.

    Preserves `case_id`, empty allocations, full request budget, independently
    reconstructed metrics and ledger-verified sources only, empty unsupported
    recommendation/test arrays, and an honest explanation.
    """
    metrics = render.render_decision_metrics(session.perf)
    ev_refs: list[dict[str, str]] = []
    seen: set[str] = set()
    for sid, detail in [
        (session.case.case_id, f"Request budget {render.money_text(session.case.request.budget_usd)} held unallocated on fallback."),
    ] + [
        (rid, f"Verified report {rid} for {pp.ad_id} in {pp.scope_id}.")
        for pp in session.perf.placements
        for rid in (pp.primary.selected_report_ids + pp.secondary.selected_report_ids)
    ]:
        if sid not in seen and sid in session.ledger and session.case.provenance.contains(sid):
            seen.add(sid)
            ev_refs.append({"source_id": sid, "detail": detail})

    rationale = (
        f"Unrecoverable agent failure ({reason}). Holding the full "
        f"{render.money_text(session.case.request.budget_usd)} budget unallocated; "
        f"independently reconstructed historical metrics are preserved."
    )
    return render.assemble_row(
        case_id=session.case.case_id,
        allocations=[],
        unallocated=session.case.request.budget_usd,
        metrics=metrics,
        creative=[],
        comparisons=[],
        evidence=ev_refs,
        rationale=rationale,
    )


def _trim_messages(messages: list[dict[str, Any]], max_chars: int = 12000) -> list[dict[str, Any]]:
    """Keep initial open_case context and latest turns when context grows large."""
    if sum(len(m["content"]) for m in messages) <= max_chars or len(messages) <= 3:
        return messages
    return [messages[0]] + messages[-4:]


def run_case_loop(
    session: CaseSession,
    reasoning_client: NormalizedReasoningClient,
    *,
    max_turns: int = MAX_MODEL_TURNS,
) -> CaseRunOutcome:
    """Run the bounded model-selected tool loop for one case."""
    inv_prompt, sub_prompt, prompt_sha = load_phase6_prompts()
    open_payload = session.open_case()
    open_json = fit_json(open_payload)

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": f"CASE OPENED (open_case):\n{open_json}"}
    ]
    trace_steps: list[dict[str, Any]] = [
        {"turn": 0, "tool": "open_case", "status": "ok", "candidates": len(open_payload["candidates"])}
    ]
    tool_sequence: list[str] = ["open_case"]

    normal_turns_used = 0
    repairs_used = 0
    quota_exhausted = False
    failure_reason: str | None = None
    submitted_row: dict[str, str] | None = None
    validation_errors: tuple[str, ...] = ()
    inspected_focuses: set[str] = set()

    try:
        while normal_turns_used < max_turns:
            normal_turns_used += 1
            on_last_turn = normal_turns_used == max_turns
            sys_prompt = sub_prompt if (on_last_turn or session.active_report is not None) else inv_prompt
            if normal_turns_used > 1:
                state_lines = [
                    f"TURN {normal_turns_used}/{max_turns}",
                    f"inspected_focuses={sorted(inspected_focuses)}",
                    f"required_deliverables={sorted(session.required_deliverables())}",
                ]
                if session.active_report is None:
                    state_lines.append(
                        "active_option_handle=NONE. Call evaluate_options now (claims=[] and test_slots=[] if no special prose clauses apply)."
                    )
                else:
                    state_lines.append(
                        f"active_option_handle={session.active_report.option_handle}. "
                        "Call submit_plan now using this exact option_handle and real keys from fact_ids "
                        "(such as {budget}, {allocated_total}, {unallocated}; never write literal {fact_id} or raw digits)."
                    )
                messages.append({"role": "user", "content": "\n".join(state_lines)})

            turn_repaired = False
            while True:
                turn_schema = local_envelope_schema(
                    allowed_ad_handles=session._ad_ids,
                    allowed_observation_ids=tuple(session.observations.keys()),
                    allowed_slot_ids=tuple(s.slot_id for s in session.active_slots),
                    allowed_fact_ids=tuple(session.facts.keys()),
                    active_option_handle=(session.active_report.option_handle if session.active_report else None),
                    required_deliverables=sorted(session.required_deliverables()),
                )
                try:
                    mres = reasoning_client.request_calls(
                        system_prompt=sys_prompt,
                        messages=_trim_messages(messages),
                        json_schema=turn_schema,
                    )
                except ReasoningProviderError as exc:
                    quota_exhausted = exc.quota_exhausted
                    failure_reason = f"provider_error: {exc}"
                    trace_steps.append({"turn": normal_turns_used, "event": "provider_error", "error": str(exc)})
                    break

                session.usage.append(UsageEntry(
                    role="reasoning_repair" if turn_repaired else "reasoning",
                    provider=mres.provider,
                    model=mres.model,
                    input_tokens=mres.input_tokens,
                    output_tokens=mres.output_tokens,
                    duration_ms=mres.latency_ms,
                    cache="miss",
                    usd="0.000000",
                ))

                # Validate raw calls
                parse_errors: list[str] = []
                parsed_calls: list[tuple[str, dict[str, Any]]] = []
                if not mres.raw_calls:
                    parse_errors.append("Response contained no valid tool calls matching the schema.")
                elif len(mres.raw_calls) > MAX_CALLS_PER_TURN:
                    parse_errors.append(f"Too many tool calls ({len(mres.raw_calls)} > {MAX_CALLS_PER_TURN}).")
                else:
                    for idx, rc in enumerate(mres.raw_calls):
                        try:
                            parsed_calls.append(normalize_call(rc))
                        except ToolArgumentError as exc:
                            parse_errors.append(f"calls[{idx}]: {exc}")

                if parse_errors:
                    trace_steps.append({
                        "turn": normal_turns_used,
                        "event": "schema_error",
                        "errors": parse_errors,
                        "repair_attempt": repairs_used,
                    })
                    if session.repair_budget[0] > 0:
                        session.repair_budget[0] -= 1
                        repairs_used += 1
                        turn_repaired = True
                        messages.append({
                            "role": "user",
                            "content": f"SCHEMA ERROR (repair 1/{MAX_SCHEMA_REPAIRS}): {'; '.join(parse_errors)}\n"
                                       f"Fix these exact errors and return valid JSON.",
                        })
                        sys_prompt = sub_prompt
                        continue
                    failure_reason = f"repeated_schema_error: {'; '.join(parse_errors)}"
                    break

                # Execute each validated tool call in sequence
                turn_results: list[dict[str, Any]] = []
                submit_failed_errors: list[str] = []
                for tool_name, targs in parsed_calls:
                    tool_sequence.append(tool_name)
                    if tool_name == "inspect_records":
                        try:
                            out = session.inspect_records(targs["handles"], targs["focus"])
                            inspected_focuses.add(targs["focus"])
                            turn_results.append({"tool": tool_name, "status": "ok", "result": out})
                            trace_steps.append({"turn": normal_turns_used, "tool": tool_name, "focus": targs["focus"], "status": "ok"})
                        except ToolExecutionError as exc:
                            turn_results.append({"tool": tool_name, "status": "error", "error": str(exc)})
                            trace_steps.append({"turn": normal_turns_used, "tool": tool_name, "status": "error", "error": str(exc)})

                    elif tool_name == "inspect_creative":
                        try:
                            out = session.inspect_creative(
                                targs["ad_handles"],
                                targs["question"],
                                card_index=targs.get("card_index"),
                                modality=targs.get("modality"),
                                start_ms=targs.get("start_ms"),
                                end_ms=targs.get("end_ms"),
                            )
                            turn_results.append({"tool": tool_name, "status": "ok", "result": out})
                            trace_steps.append({
                                "turn": normal_turns_used,
                                "tool": tool_name,
                                "ads": list(targs["ad_handles"]),
                                "status": "ok",
                                "obs_count": len(out.get("observations", ())),
                            })
                        except ToolExecutionError as exc:
                            turn_results.append({"tool": tool_name, "status": "error", "error": str(exc)})
                            trace_steps.append({"turn": normal_turns_used, "tool": tool_name, "status": "error", "error": str(exc)})

                    elif tool_name == "evaluate_options":
                        try:
                            out = session.evaluate_options(
                                claims=targs.get("claims"),
                                test_slots=targs.get("test_slots"),
                            )
                            turn_results.append({"tool": tool_name, "status": "ok", "result": out})
                            trace_steps.append({
                                "turn": normal_turns_used,
                                "tool": tool_name,
                                "status": "ok",
                                "option_handle": out["option_handle"][:12],
                                "plan_status": out["plan_status"],
                            })
                        except ToolExecutionError as exc:
                            turn_results.append({"tool": tool_name, "status": "error", "error": str(exc)})
                            trace_steps.append({"turn": normal_turns_used, "tool": tool_name, "status": "error", "error": str(exc)})

                    elif tool_name == "submit_plan":
                        vrep = val_mod.validate_submit_plan_args(session, targs)
                        if not vrep.valid:
                            submit_failed_errors.extend(vrep.errors)
                            trace_steps.append({
                                "turn": normal_turns_used,
                                "tool": "submit_plan",
                                "status": "validation_error",
                                "errors": list(vrep.errors),
                            })
                            break
                        cand_row = _assemble_submission_row(session, targs)
                        rrep = val_mod.validate_rendered_row(session, cand_row, is_fallback=False)
                        if not rrep.valid:
                            submit_failed_errors.extend(rrep.errors)
                            trace_steps.append({
                                "turn": normal_turns_used,
                                "tool": "submit_plan",
                                "status": "row_validation_error",
                                "errors": list(rrep.errors),
                            })
                            break
                        submitted_row = cand_row
                        trace_steps.append({
                            "turn": normal_turns_used,
                            "tool": "submit_plan",
                            "status": "accepted",
                            "option_handle": targs["option_handle"][:12],
                        })
                        break

                if submitted_row is not None:
                    break

                if submit_failed_errors:
                    if session.repair_budget[0] > 0:
                        session.repair_budget[0] -= 1
                        repairs_used += 1
                        turn_repaired = True
                        messages.append({
                            "role": "user",
                            "content": f"SUBMISSION VALIDATION ERROR (repair 1/{MAX_SCHEMA_REPAIRS}): "
                                       f"{'; '.join(submit_failed_errors)}\nFix all errors and re-submit.",
                        })
                        sys_prompt = sub_prompt
                        continue
                    failure_reason = f"submission_validation_failed: {'; '.join(submit_failed_errors)}"
                    validation_errors = tuple(submit_failed_errors)
                    break

                messages.append({
                    "role": "user",
                    "content": f"TOOL RESULTS (turn {normal_turns_used}/{max_turns}):\n{fit_json({'results': turn_results})}",
                })
                break

            if submitted_row is not None or failure_reason is not None:
                break

        if submitted_row is None and failure_reason is None:
            failure_reason = f"turn_limit_exhausted ({max_turns} turns without valid submit_plan)"
    finally:
        # Never leave GPU model leaked across external failure paths if local runtime errored.
        if reasoning_client.provider == "local" and failure_reason and "provider_error" in failure_reason:
            LlamaCppServerManager.unload_active()

    is_fallback = submitted_row is None
    if is_fallback:
        final_row = build_fallback_row(session, failure_reason or "unknown_failure")
        frep = val_mod.validate_rendered_row(session, final_row, is_fallback=True)
        if not frep.valid:
            validation_errors = validation_errors + frep.errors
    else:
        final_row = submitted_row

    trace = {
        "case_id": session.case.case_id,
        "as_of": str(session.case.as_of),
        "rule_version": RULE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "prompt_sha256": prompt_sha,
        "provider": reasoning_client.provider,
        "model": reasoning_client.model,
        "limits": {
            "max_turns": max_turns,
            "turns_used": normal_turns_used,
            "max_creative_requests": MAX_CREATIVE_REQUESTS,
            "creative_requests_used": session.creative_requests_used,
            "max_schema_repairs": MAX_SCHEMA_REPAIRS,
            "schema_repairs_used": repairs_used,
        },
        "tool_sequence": tool_sequence,
        "steps": trace_steps,
        "is_fallback": is_fallback,
        "failure_reason": failure_reason,
        "option_handle": session.active_report.option_handle if session.active_report else None,
        "usage": [
            {
                "role": u.role,
                "provider": u.provider,
                "model": u.model,
                "input_tokens": u.input_tokens,
                "output_tokens": u.output_tokens,
                "duration_ms": u.duration_ms,
                "cache": u.cache,
                "usd": u.usd,
                "note": u.note,
            }
            for u in session.usage
        ],
    }
    return CaseRunOutcome(
        case_id=session.case.case_id,
        row=final_row,
        trace=trace,
        is_fallback=is_fallback,
        failure_reason=failure_reason,
        quota_exhausted=quota_exhausted,
        option_handle=session.active_report.option_handle if session.active_report else None,
        validation_errors=validation_errors,
    )
