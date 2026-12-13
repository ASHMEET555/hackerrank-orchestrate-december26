"""Phase 7 end-to-end evaluation CLI (`code/evaluation/run.py`).

Gate command:
    python code/evaluation/run.py --samples --ablate --review

Uses:
  - Phase 1 `evaluation/split.py` (verifies frozen manifest SHA-256)
  - Phase 1 `evaluation/score.py` (`score_batch`, `load_candidate_csv_resilient`)
  - Phase 7 `evaluation/independent_checks.py` (independent raw-evidence audit)
  - Phase 7 `evaluation/review.py` (`failures.md`, `comparison.md`, `review_packet.md`)

Never fabricates missing hold-out rows or scores; reports exact coverage,
per-field numerators/denominators, fallbacks, and remaining blocked work clearly.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Sequence

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from context.case import EvidenceStore
from evaluation import independent_checks as ic
from evaluation import review as rev_mod
from evaluation import score as score_mod
from evaluation import split as split_mod

DEFAULT_DATASET_DIR = CODE_ROOT.parent / "dataset"
DEFAULT_SPLIT_PATH = CODE_ROOT / "evaluation" / "split.json"
DEFAULT_RUN_DIR = CODE_ROOT / "evaluation" / "runs" / "phase6"
EXPECTED_SPLIT_SHA = "ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf"


def _load_csv_map(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None or not path.is_file():
        return {}
    rows: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            cid = r.get("case_id", "").strip()
            if cid:
                rows[cid] = dict(r)
    return rows


def _load_trace_map(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None or not path.is_file():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        cid = obj.get("case_id")
        if cid:
            out[cid] = obj
    return out


def _evaluate_split(
    store: EvidenceStore,
    split_name: str,
    case_ids: Sequence[str],
    rows_by_case: dict[str, dict[str, str]],
    traces_by_case: dict[str, dict[str, Any]],
    *,
    dataset_dir: Path,
    manifest_path: Path,
) -> dict[str, Any]:
    present_rows = {cid: rows_by_case[cid] for cid in case_ids if cid in rows_by_case}
    audits = [
        ic.audit_candidate_case(store, cid, present_rows.get(cid), trace=traces_by_case.get(cid))
        for cid in case_ids
    ]
    # Run Phase 1 reference scorer on this split (if dev or holdout)
    p1_summary: dict[str, Any] | None = None
    if present_rows:
        by_id = split_mod.load_validated_samples(
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
        )
        target_pairs = [by_id[cid] for cid in case_ids if cid in by_id]
        batch = score_mod.score_batch(
            list(present_rows.values()),
            by_id,
            expected_case_ids=list(case_ids),
            split_name=split_name,
        )
        p1_summary = batch

    n = len(case_ids)
    present_n = sum(1 for a in audits if a.present)
    fallbacks = [a.case_id for a in audits if a.is_fallback]
    balanced_n = sum(1 for a in audits if a.balance_ok)
    feasible_n = sum(1 for a in audits if a.feasible_plan)
    opt_n = sum(1 for a in audits if a.matches_optimal_plan)
    alt_n = sum(1 for a in audits if a.alternative_feasible)
    rubric_hit = sum(a.rubric_points_hit for a in audits if a.present)
    rubric_tot = sum(a.rubric_points_total for a in audits if a.present)
    hard_viols = sum(len(a.violations) for a in audits if a.present)
    ungrounded_cre = sum(len(a.ungrounded_creative_claims) for a in audits if a.present)

    return {
        "split": split_name,
        "total_cases": n,
        "present_cases": present_n,
        "fallbacks": fallbacks,
        "balanced": f"{balanced_n}/{n}",
        "feasible": f"{feasible_n}/{n}",
        "matches_policy_optimal": f"{opt_n}/{n}",
        "feasible_alternatives": alt_n,
        "rubric": f"{rubric_hit}/{rubric_tot}" if rubric_tot else "0/0",
        "hard_violations": hard_viols,
        "ungrounded_creative_flags": ungrounded_cre,
        "phase1_aggregate": p1_summary,
        "audits": audits,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 7 end-to-end evaluator, ablations, and review packet.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument("--samples", action="store_true", help="Evaluate saved dev and holdout sample outputs.")
    parser.add_argument("--ablate", action="store_true", help="Run deterministic agent vs baseline & ablations.")
    parser.add_argument("--review", action="store_true", help="Write failures.md, comparison.md, and review_packet.md.")
    args = parser.parse_args(argv)

    # 1. Verify frozen split manifest integrity
    manifest_bytes = DEFAULT_SPLIT_PATH.read_bytes()
    import hashlib
    actual_sha = hashlib.sha256(manifest_bytes).hexdigest()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    dev_ids: list[str] = list(manifest["development_case_ids"])
    holdout_ids: list[str] = list(manifest["holdout_case_ids"])
    print(f"=== PHASE 7 FROZEN SPLIT: sha256={actual_sha} (match={actual_sha == EXPECTED_SPLIT_SHA}) ===")

    store = EvidenceStore(args.dataset)
    dev_rows = _load_csv_map(args.run_dir / "dev.csv")
    dev_traces = _load_trace_map(args.run_dir / "traces_dev.jsonl")
    holdout_rows = _load_csv_map(args.run_dir / "holdout.csv")
    holdout_traces = _load_trace_map(args.run_dir / "traces_holdout.jsonl")

    all_rows = {**dev_rows, **holdout_rows}
    all_traces = {**dev_traces, **holdout_traces}

    dev_eval = _evaluate_split(
        store, "dev", dev_ids, all_rows, all_traces, dataset_dir=args.dataset, manifest_path=DEFAULT_SPLIT_PATH
    )
    holdout_eval = _evaluate_split(
        store, "holdout", holdout_ids, all_rows, all_traces, dataset_dir=args.dataset, manifest_path=DEFAULT_SPLIT_PATH
    )

    print("=== PHASE 7 SAMPLE EVALUATION ===")
    for ev in (dev_eval, holdout_eval):
        p1 = ev["phase1_aggregate"] or {}
        print(
            f"  Split={ev['split']:<8} | present={ev['present_cases']}/{ev['total_cases']} | "
            f"fallbacks={len(ev['fallbacks'])} | balanced={ev['balanced']} | feasible={ev['feasible']} | "
            f"opt={ev['matches_policy_optimal']} | alt={ev['feasible_alternatives']} | "
            f"rubric={ev['rubric']} | hard_viols={ev['hard_violations']} | ungrounded_cre={ev['ungrounded_creative_flags']}"
        )
        if p1:
            ms = p1.get("measures", {})
            b_alloc = ms.get("B_allocation_exactness", {})
            d_stat = ms.get("D_metric_status_accuracy", {})
            f_ev = ms.get("F_evidence_id_matching", {}).get("micro_prf", {})
            print(
                f"    Phase1: alloc_exact={b_alloc.get('exact_cases')}/{b_alloc.get('total_cases')} | "
                f"p_status={d_stat.get('primary_status', {}).get('rate')} | "
                f"s_status={d_stat.get('secondary_status', {}).get('rate')} | "
                f"meets_limit={d_stat.get('secondary_meets_limit', {}).get('rate')} | "
                f"comp_status={d_stat.get('comparison_status', {}).get('rate')} | "
                f"ev_f1={f_ev.get('f1')}"
            )

    if holdout_eval["present_cases"] < holdout_eval["total_cases"]:
        print(
            f"  [PENDING] Hold-out output not yet generated ({holdout_eval['present_cases']}/{holdout_eval['total_cases']}). "
            "Run `python code/main.py --split holdout --trace` when GPU is free."
        )

    all_audits = dev_eval["audits"] + holdout_eval["audits"]
    audits_by_case = {a.case_id: a for a in all_audits}

    if args.ablate:
        abl = rev_mod.run_deterministic_ablations(store, dev_ids, dev_rows, audits_by_case)
        print(
            f"=== PHASE 7 ABLATIONS === baseline_feasible={abl['baseline_observation_only_feasible']}/{abl['dev_total']} | "
            f"agent_feasible={abl['agent_feasible']}/{abl['dev_total']} | "
            f"completed_media={abl['media_ablation']['completed_media_calls_in_dev']} | "
            f"failed_media={abl['media_ablation']['failed_media_calls_in_dev']}"
        )
        if args.review:
            rev_mod.write_comparison_md(CODE_ROOT / "evaluation" / "comparison.md", abl)

    if args.review:
        rev_mod.write_failures_md(CODE_ROOT / "evaluation" / "failures.md", all_audits, {})
        # Identify positive creative/comparison cases from frozen manifest coverage
        pos_cases = sorted(
            set(
                cid
                for cid in (dev_ids + holdout_ids)
                if store.get_case(cid).comparisons or any(
                    r["id"] in ("creative_recommendation", "proposed_test")
                    for r in _quick_reqs(store, cid)
                )
            )
        )
        rev_mod.write_review_packet_md(
            CODE_ROOT / "evaluation" / "review_packet.md", pos_cases, all_rows, audits_by_case
        )
        print("Wrote code/evaluation/{failures,comparison,review_packet}.md")

    return 0 if (dev_eval["hard_violations"] == 0 and dev_eval["present_cases"] == len(dev_ids)) else 1


def _quick_reqs(store: EvidenceStore, cid: str) -> list[dict[str, Any]]:
    from agent.tools import CaseSession
    return CaseSession(store, cid, dataset_dir=DEFAULT_DATASET_DIR).requirements()


if __name__ == "__main__":
    raise SystemExit(main())
