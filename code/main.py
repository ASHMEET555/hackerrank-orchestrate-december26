"""Phase 6 investigator entry point (`code/main.py`).

Provides:
  - Importable `run_case(...)` and `run_dataset(...)` API.
  - CLI supporting `--dataset`, `--split dev|holdout|samples|scored`, `--case`,
    `--output`, `--trace`, `--resume`, `--fault-tests`, and
    `--reasoning-provider local|groq`.
  - Built-in 5-scenario fault control suite (`run_fault_controls`) exercising
    the real loop, validator, checkpoint, and atomic writer paths:
      1. Outage (honest validated fallback; independent cases continue)
      2. Two malformed returns (1 schema repair, 2nd stops case, no illegal row)
      3. Stale option handle (operative change invalidates old handle)
      4. Foreign citation (valid-looking ID from another case rejected)
      5. Interrupted resume (restart without duplicate rows or lost results)
      + Clean positive control.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

CODE_ROOT = Path(__file__).resolve().parent
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from agent.loop import (
    CaseRunOutcome,
    NormalizedReasoningClient,
    load_phase6_prompts,
    run_case_loop,
)
from agent.schema import RULE_VERSION, SCHEMA_VERSION
from agent.tools import CaseSession
from context.case import EvidenceStore
from media.audio import inspect_local_audio
from media.inspect import DEFAULT_PROMPT_PATH, load_observe_prompt
from policy.terms import resolve_terms
from providers.cache import ObservationCache
from providers.checkpoint import CaseCheckpointStore
from providers.gemini import ProviderCallResponse
from providers.local import LlamaCppServerManager, LocalRuntimeError
from providers.registry import (
    create_asr_adapter,
    create_audio_adapter,
    create_reasoning_adapter,
    create_vision_adapter,
    get_reasoning_provider_name,
)
import validate as val_mod
from write_output import write_output_csv

DEFAULT_DATASET_DIR = CODE_ROOT.parent / "dataset"
DEFAULT_SPLIT_MANIFEST = CODE_ROOT / "evaluation" / "split.json"
DEFAULT_RUN_DIR = CODE_ROOT / "evaluation" / "runs" / "phase6"


def runtime_source_fingerprint() -> str:
    """Freeze runtime source while independent evaluation files may change."""
    paths = [CODE_ROOT / n for n in ("main.py", "validate.py", "write_output.py")]
    for directory in ("agent", "providers", "media", "policy", "context", "load", "prompts"):
        paths.extend(p for p in (CODE_ROOT / directory).rglob("*")
                     if p.suffix in (".py", ".md") and "__pycache__" not in p.parts)
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(CODE_ROOT).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _load_local_env_silent() -> None:
    """Load untracked `code/.env` variables if not already exported, without printing values."""
    env_file = CODE_ROOT / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _resolve_case_ids(
    store: EvidenceStore,
    *,
    split: str,
    manifest_path: Path = DEFAULT_SPLIT_MANIFEST,
    explicit_cases: Sequence[str] = (),
) -> list[str]:
    if explicit_cases:
        return list(explicit_cases)
    if split in ("dev", "holdout"):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        key = "development_case_ids" if split == "dev" else "holdout_case_ids"
        return list(manifest[key])
    if split == "samples":
        return [r.case_id for r in store._raw.requests.values() if r.origin == "sample"]
    if split == "scored":
        return [r.case_id for r in store._raw.requests.values() if r.origin == "scored"]
    raise ValueError(f"Unsupported split {split!r}.")


def _default_audio_service(case: Any, req: Any, dataset_dir: Path, cache_dir: Path | None) -> Any:
    prompt_text, prompt_sha = load_observe_prompt(DEFAULT_PROMPT_PATH)
    cache = ObservationCache(cache_dir) if cache_dir else None
    res, _metrics = inspect_local_audio(
        case=case,
        req=req,
        dataset_dir=dataset_dir,
        asr=create_asr_adapter(provider="local"),
        audio_adapter=create_audio_adapter(provider="local"),
        prompt_text=prompt_text,
        prompt_sha=prompt_sha,
        cache=cache,
        replay_only=False,
    )
    return res


def run_case(
    store: EvidenceStore,
    case_id: str,
    *,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    reasoning_adapter: Any | None = None,
    reasoning_provider: str | None = None,
    vision_adapter_factory: Any | None = None,
    audio_service: Any | None = _default_audio_service,
    media_cache_dir: Path | None = None,
) -> CaseRunOutcome:
    """Run one case through the bounded Phase 6 investigator loop."""
    if reasoning_adapter is None:
        pname = get_reasoning_provider_name(reasoning_provider)
        if pname == "local":
            reasoning_adapter = create_reasoning_adapter(
                provider="local", ctx_size=8192, max_output_tokens=1536, timeout_s=120.0
            )
        else:
            reasoning_adapter = create_reasoning_adapter(provider="groq", timeout_s=45.0)

    if vision_adapter_factory is None:
        vision_adapter_factory = lambda: create_vision_adapter(  # noqa: E731
            provider="local", candidate="qwen3_vl", ctx_size=8192, max_output_tokens=1536, timeout_s=90.0
        )

    session = CaseSession(
        store,
        case_id,
        dataset_dir=dataset_dir,
        vision_adapter_factory=vision_adapter_factory,
        audio_service=audio_service,
        media_cache_dir=media_cache_dir,
    )
    client = NormalizedReasoningClient(reasoning_adapter)
    return run_case_loop(session, client)


def run_dataset(
    *,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    split: str = "dev",
    explicit_cases: Sequence[str] = (),
    output_path: Path | None = None,
    run_dir: Path = DEFAULT_RUN_DIR,
    write_trace: bool = False,
    resume: bool = False,
    reasoning_provider: str | None = None,
    reasoning_adapter: Any | None = None,
    vision_adapter_factory: Any | None = None,
    audio_service: Any | None = _default_audio_service,
) -> dict[str, Any]:
    """Run all cases in `split` (or `explicit_cases`) with atomic checkpoints & canonical CSV publish."""
    store = EvidenceStore(dataset_dir)
    case_ids = _resolve_case_ids(store, split=split, explicit_cases=explicit_cases)

    pname = get_reasoning_provider_name(reasoning_provider) if reasoning_adapter is None else getattr(
        reasoning_adapter, "provider_name", "custom"
    )
    if reasoning_adapter is None:
        if pname == "local":
            reasoning_adapter = create_reasoning_adapter(
                provider="local", ctx_size=8192, max_output_tokens=1536, timeout_s=120.0
            )
        else:
            reasoning_adapter = create_reasoning_adapter(provider="groq", timeout_s=45.0)

    _, _, prompt_sha = load_phase6_prompts()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    media_cache_dir = run_dir / "media_cache"
    ckpt_path = run_dir / f"checkpoint_{split}.json"
    trace_path = run_dir / f"traces_{split}.jsonl"

    run_config = {
        "runtime_source_sha256": runtime_source_fingerprint(),
        "split": split,
        "rule_version": RULE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "prompt_sha256": prompt_sha,
        "reasoning_provider": pname,
        "reasoning_model": getattr(reasoning_adapter, "model", "unknown"),
        "media_config": "qwen3_vl:uniform_frames:8frames:ctx8192+whisper_small+lfm3_audio",
    }
    ckpt = CaseCheckpointStore(ckpt_path, run_config=run_config, resume=resume)

    rows_by_case: dict[str, dict[str, str]] = {}
    traces: list[dict[str, Any]] = []
    fallbacks: list[str] = []
    resumed_count = 0
    quota_paused_at: str | None = None
    distinct_paths: set[tuple[str, ...]] = set()

    try:
        for idx, cid in enumerate(case_ids, start=1):
            if runtime_source_fingerprint() != run_config["runtime_source_sha256"]:
                raise RuntimeError("Runtime source changed during this run. Completed cases are checkpointed; stop and verify the new configuration before resuming.")
            case_obj = store.get_case(cid)
            base_fp = resolve_terms(case_obj).input_fingerprint
            saved = ckpt.get_completed_case(cid, as_of=str(case_obj.as_of), input_fingerprint=base_fp)
            if saved is not None:
                resumed_count += 1
                rows_by_case[cid] = saved["row"]
                traces.append(saved["trace"])
                distinct_paths.add(tuple(saved["trace"].get("tool_sequence", ())))
                if saved.get("is_fallback"):
                    fallbacks.append(cid)
                continue

            att_id = f"case_{uuid.uuid4().hex[:10]}"
            ckpt.mark_in_flight(case_id=cid, as_of=str(case_obj.as_of), input_fingerprint=base_fp, attempt_id=att_id)
            print(f"[{idx}/{len(case_ids)}] Running {cid} ({pname}) ...", file=sys.stderr, flush=True)
            outcome = run_case(
                store,
                cid,
                dataset_dir=dataset_dir,
                reasoning_adapter=reasoning_adapter,
                vision_adapter_factory=vision_adapter_factory,
                audio_service=audio_service,
                media_cache_dir=media_cache_dir,
            )
            if outcome.quota_exhausted:
                quota_paused_at = cid
                print(f"  [QUOTA] Paused at {cid}: {outcome.failure_reason}", file=sys.stderr, flush=True)
                break

            ckpt.mark_completed(
                case_id=cid,
                as_of=str(case_obj.as_of),
                input_fingerprint=base_fp,
                option_handle=outcome.option_handle,
                row=outcome.row,
                trace=outcome.trace,
                is_fallback=outcome.is_fallback,
                failure_reason=outcome.failure_reason,
            )
            rows_by_case[cid] = outcome.row
            traces.append(outcome.trace)
            distinct_paths.add(tuple(outcome.trace.get("tool_sequence", ())))
            if outcome.is_fallback:
                fallbacks.append(cid)
            print(
                f"  -> {cid}: fallback={outcome.is_fallback} turns={outcome.trace['limits']['turns_used']} "
                f"seq={outcome.trace['tool_sequence']}",
                file=sys.stderr,
                flush=True,
            )
    finally:
        if pname == "local":
            LlamaCppServerManager.unload_active()

    if write_trace:
        with trace_path.open("w", encoding="utf-8", newline="\n") as fh:
            for tr in traces:
                fh.write(json.dumps(tr, sort_keys=True) + "\n")

    published_csv: Path | None = None
    if len(rows_by_case) == len(case_ids) and quota_paused_at is None:
        out_p = Path(output_path) if output_path is not None else (run_dir / f"{split}.csv")
        published_csv = write_output_csv(out_p, rows_by_case, case_ids)

    total_calls = sum(len(t.get("usage", ())) for t in traces)
    total_in_tok = sum((u.get("input_tokens") or 0) for t in traces for u in t.get("usage", ()))
    total_out_tok = sum((u.get("output_tokens") or 0) for t in traces for u in t.get("usage", ()))
    media_calls = sum(1 for t in traces for u in t.get("usage", ()) if u.get("role") == "media")
    total_usd = sum((Decimal(u.get("usd", "0")) for t in traces for u in t.get("usage", ())), Decimal("0"))

    return {
        "split": split,
        "requested_cases": len(case_ids),
        "completed_cases": len(rows_by_case),
        "resumed_cases": resumed_count,
        "fallback_cases": fallbacks,
        "distinct_tool_paths": sorted(list(p) for p in distinct_paths),
        "quota_paused_at": quota_paused_at,
        "output_csv": str(published_csv) if published_csv else None,
        "trace_file": str(trace_path) if write_trace else None,
        "usage": {
            "total_calls": total_calls,
            "media_calls": media_calls,
            "input_tokens": total_in_tok,
            "output_tokens": total_out_tok,
            "estimated_usd": str(total_usd.quantize(Decimal("0.000001"))),
        },
        "traces": traces,
        "rows_by_case": rows_by_case,
    }


# --------------------------------------------------------------------------- #
# Built-in 5-scenario fault control suite (+ clean positive control)
# --------------------------------------------------------------------------- #
class _ScriptedDoubleAdapter:
    """Deterministic double strictly for controlled fault & contract tests."""

    provider_name = "local"
    model = "fault_test_double"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls = 0

    def call_structured(self, *, system_prompt: str, user_prompt: str, json_schema: dict[str, Any]) -> ProviderCallResponse:
        self.calls += 1
        out = self._handler(self.calls, system_prompt, user_prompt)
        if isinstance(out, Exception):
            raise out
        return ProviderCallResponse(
            provider="local",
            model_requested=self.model,
            model_returned=self.model,
            raw_text=out if isinstance(out, str) else json.dumps(out),
            latency_ms=1,
            input_tokens=10,
            output_tokens=10,
            thinking_tokens=0,
            cached_input_tokens=0,
            total_tokens=20,
        )


def _valid_plain_handler(_step: int, _sys: str, user: str) -> dict[str, Any]:
    """2-turn clean positive control handler for a plain case (`case_02`, `case_04`)."""
    if "TOOL RESULTS" not in user:
        return {"calls": [{"tool": "evaluate_options", **{k: None for k in (
            "handles", "focus", "ad_handles", "question", "card_index", "modality", "start_ms", "end_ms",
            "claims", "test_slots", "option_handle", "deliverables", "creative_recommendations",
            "proposed_test", "rationale_points")}}]}
    m = json.loads(user.split("TOOL RESULTS", 1)[1].split(":\n", 1)[1].split("\n\n[USER]", 1)[0])
    oh = m["results"][0]["result"]["option_handle"]
    base = {k: None for k in (
        "handles", "focus", "ad_handles", "question", "card_index", "modality", "start_ms", "end_ms",
        "claims", "test_slots", "creative_recommendations", "proposed_test")}
    return {"calls": [{
        "tool": "submit_plan", **base,
        "option_handle": oh,
        "deliverables": [],
        "rationale_points": [{"text": "Allocated {allocated_total} of {budget} with {unallocated} remaining.",
                              "fact_ids": ["allocated_total", "budget", "unallocated"]}],
    }]}


def run_fault_controls(dataset_dir: Path = DEFAULT_DATASET_DIR) -> dict[str, Any]:
    """Execute all 5 required fault controls + clean positive control through real loop/validator/writer."""
    store = EvidenceStore(dataset_dir)
    results: dict[str, dict[str, Any]] = {}

    # 0. Clean positive control
    pos = run_case(store, "case_02", dataset_dir=dataset_dir, reasoning_adapter=_ScriptedDoubleAdapter(_valid_plain_handler))
    pos_ok = (not pos.is_fallback) and len(pos.validation_errors) == 0
    results["positive_control"] = {"passed": pos_ok, "is_fallback": pos.is_fallback, "seq": pos.trace["tool_sequence"]}

    # 1. Outage: affected case gets honest validated fallback; independent case continues
    with tempfile.TemporaryDirectory() as td:
        def _outage_handler(step: int, s: str, u: str) -> Any:
            if '"case_id":"case_02"' in u:
                raise LocalRuntimeError("simulated provider outage")
            return _valid_plain_handler(step, s, u)

        rep = run_dataset(
            dataset_dir=dataset_dir,
            split="dev",
            explicit_cases=["case_02", "case_04"],
            run_dir=Path(td),
            reasoning_adapter=_ScriptedDoubleAdapter(_outage_handler),
        )
        c2_row = rep["rows_by_case"]["case_02"]
        c4_ok = "case_04" not in rep["fallback_cases"]
        c2_fallback_honest = (
            "case_02" in rep["fallback_cases"]
            and c2_row["allocations_json"] == "[]"
            and Decimal(c2_row["unallocated_budget_usd"]) == store.get_case("case_02").request.budget_usd
        )
        results["fault_1_outage"] = {"passed": c2_fallback_honest and c4_ok, "fallbacks": rep["fallback_cases"]}

    # 2. Two malformed returns -> exactly 1 repair, 2nd stops case, no illegal row
    bad_adp = _ScriptedDoubleAdapter(lambda _step, _s, _u: "NOT VALID JSON AT ALL")
    bad_res = run_case(store, "case_02", dataset_dir=dataset_dir, reasoning_adapter=bad_adp)
    f2_ok = bad_res.is_fallback and bad_res.trace["limits"]["schema_repairs_used"] == 1 and bad_adp.calls == 2
    results["fault_2_two_malformed"] = {
        "passed": f2_ok,
        "calls": bad_adp.calls,
        "repairs_used": bad_res.trace["limits"]["schema_repairs_used"],
        "is_fallback": bad_res.is_fallback,
    }

    # 3. Stale option handle -> rejected and cannot fund stale amounts
    sess3 = CaseSession(store, "case_02", dataset_dir=dataset_dir)
    sess3.open_case()
    ev1 = sess3.evaluate_options()
    stale_handle = ev1["option_handle"]
    sess3.retired_handles.append(stale_handle)
    sess3.active_report = None
    vrep3 = val_mod.validate_submit_plan_args(sess3, {
        "option_handle": stale_handle, "deliverables": [],
        "rationale_points": [{"text": "Budget {budget}.", "fact_ids": ["budget"]}],
    })
    f3_ok = (not vrep3.valid) and any("stale_or_invalid_option_handle" in e for e in vrep3.errors)
    results["fault_3_stale_handle"] = {"passed": f3_ok, "errors": list(vrep3.errors)}

    # 4. Foreign citation -> valid-looking ID from another case rejected even when JSON is legal
    sess4 = CaseSession(store, "case_02", dataset_dir=dataset_dir)
    sess4.open_case()
    sess4.evaluate_options()
    row4 = dict(pos.row)
    ev_list = json.loads(row4["evidence_refs_json"])
    ev_list.append({"source_id": "ab-test_01", "detail": "Foreign comparison from case_01."})
    row4["evidence_refs_json"] = json.dumps(ev_list)
    vrep4 = val_mod.validate_rendered_row(sess4, row4, is_fallback=False)
    f4_ok = (not vrep4.valid) and any("foreign_or_late_citation" in e for e in vrep4.errors)
    results["fault_4_foreign_citation"] = {"passed": f4_ok, "errors": list(vrep4.errors)}

    # 5. Interrupted resume -> restart without duplicate rows, lost results, or repeated calls
    with tempfile.TemporaryDirectory() as td:
        rd = Path(td)
        run_dataset(
            dataset_dir=dataset_dir, split="dev", explicit_cases=["case_02"],
            run_dir=rd, reasoning_adapter=_ScriptedDoubleAdapter(_valid_plain_handler),
        )
        adp_resume = _ScriptedDoubleAdapter(_valid_plain_handler)
        r2 = run_dataset(
            dataset_dir=dataset_dir, split="dev", explicit_cases=["case_02", "case_04"],
            run_dir=rd, resume=True, reasoning_adapter=adp_resume,
        )
        csv_lines = Path(r2["output_csv"]).read_text(encoding="utf-8").strip().splitlines()
        f5_ok = (r2["resumed_cases"] == 1) and (adp_resume.calls == 2) and (len(csv_lines) == 3)
        results["fault_5_interrupted_resume"] = {
            "passed": f5_ok, "resumed": r2["resumed_cases"], "calls_on_resume": adp_resume.calls, "csv_lines": len(csv_lines),
        }

    all_passed = all(v["passed"] for v in results.values())
    return {"passed": all_passed, "scenarios": results}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6 marketing budget investigator runner.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_DIR, help="Path to read-only dataset/.")
    parser.add_argument("--split", choices=("dev", "holdout", "samples", "scored"), default="dev")
    parser.add_argument("--case", action="append", default=[], help="Optional specific case_id(s) for smoke testing.")
    parser.add_argument("--output", type=Path, default=None, help="Output CSV path (defaults under evaluation/runs/phase6/).")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR, help="Untracked directory for checkpoints/traces/cache.")
    parser.add_argument("--trace", action="store_true", help="Write per-case trace JSONL.")
    parser.add_argument("--resume", action="store_true", help="Resume from matching case checkpoints.")
    parser.add_argument("--fault-tests", action="store_true", help="Run the 5-scenario Phase 6 fault control suite.")
    parser.add_argument("--reasoning-provider", choices=("local", "groq"), default=None, help="Reasoning provider (default: local).")
    args = parser.parse_args(argv)

    _load_local_env_silent()

    fault_ok = True
    if args.fault_tests:
        frep = run_fault_controls(args.dataset)
        print(f"=== PHASE 6 FAULT CONTROLS: {'PASS' if frep['passed'] else 'FAIL'} ===")
        for name, data in frep["scenarios"].items():
            print(f"  {name:<26} | {data}")
        fault_ok = frep["passed"]

    rep = run_dataset(
        dataset_dir=args.dataset,
        split=args.split,
        explicit_cases=args.case,
        output_path=args.output,
        run_dir=args.run_dir,
        write_trace=args.trace,
        resume=args.resume,
        reasoning_provider=args.reasoning_provider,
    )
    print(f"=== PHASE 6 RUN ({rep['split']}): completed={rep['completed_cases']}/{rep['requested_cases']} ===")
    print(
        f"  resumed={rep['resumed_cases']} | fallbacks={len(rep['fallback_cases'])} {rep['fallback_cases']} | "
        f"distinct_paths={len(rep['distinct_tool_paths'])} | usage={rep['usage']}"
    )
    if rep["output_csv"]:
        print(f"  output_csv={rep['output_csv']}")
    if rep["trace_file"]:
        print(f"  trace_file={rep['trace_file']}")
    if rep["quota_paused_at"]:
        print(f"  PAUSED ON QUOTA AT: {rep['quota_paused_at']}", file=sys.stderr)
        return 2

    run_ok = (
        rep["completed_cases"] == rep["requested_cases"]
        and len(rep["fallback_cases"]) == 0
        and rep["output_csv"] is not None
    )
    return 0 if (fault_ok and run_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
