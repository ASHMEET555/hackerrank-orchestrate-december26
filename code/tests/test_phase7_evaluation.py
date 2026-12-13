"""Phase 7 independent evaluation negative and positive control tests (`test_phase7_evaluation.py`).

Exercises real `evaluation/independent_checks.py` and `evaluation/score.py` code
on all required Phase 7 §7 controls:
  - Negative: changed status, one-cent allocation change, foreign citation,
    unread citation, missing explanation, missing assigned arm, expired handle,
    creative claim without a successful media observation.
  - Positive: harmless reordering, supported paraphrase, genuine feasible alternative.
"""

from __future__ import annotations

import csv
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from context.case import EvidenceStore
from evaluation import independent_checks as ic
from evaluation import score as score_mod
from evaluation import split as split_mod
from policy.allocation import evaluate_options

DATASET_DIR = CODE_ROOT.parent / "dataset"
DEV_CSV = CODE_ROOT / "evaluation" / "runs" / "phase6" / "dev.csv"
DEV_TRACE = CODE_ROOT / "evaluation" / "runs" / "phase6" / "traces_dev.jsonl"


def _load_dev_case(cid: str) -> tuple[dict[str, str], dict]:
    row = None
    with DEV_CSV.open("r", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["case_id"] == cid:
                row = dict(r)
                break
    assert row is not None, f"{cid} missing from {DEV_CSV}"
    trace = None
    for line in DEV_TRACE.read_text(encoding="utf-8").splitlines():
        obj = json.loads(line)
        if obj.get("case_id") == cid:
            trace = obj
            break
    assert trace is not None, f"{cid} missing from {DEV_TRACE}"
    return row, trace


class TestPhase7EvaluationControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(DATASET_DIR)

    def test_negative_controls_real_checker_code(self) -> None:
        row01, trace01 = _load_dev_case("case_01")

        # 1. One-cent allocation change -> budget_imbalance caught
        bad_cent = dict(row01)
        allocs = json.loads(bad_cent["allocations_json"])
        allocs[0]["allocation_usd"] = round(float(allocs[0]["allocation_usd"]) + 0.01, 2)
        bad_cent["allocations_json"] = json.dumps(allocs)
        aud_cent = ic.audit_candidate_case(self.store, "case_01", bad_cent, trace=trace01)
        self.assertFalse(aud_cent.balance_ok)
        self.assertTrue(any("budget_imbalance" in v for v in aud_cent.violations))

        # 2. Foreign citation -> caught
        bad_for = dict(row01)
        evs = json.loads(bad_for["evidence_refs_json"])
        evs.append({"source_id": "outcome-report_999999", "detail": "foreign"})
        bad_for["evidence_refs_json"] = json.dumps(evs)
        aud_for = ic.audit_candidate_case(self.store, "case_01", bad_for, trace=trace01)
        self.assertIn("outcome-report_999999", aud_for.foreign_citations)

        # 3. Unread same-case citation -> caught
        case01 = self.store.get_case("case_01")
        ledger, _, _ = ic._reconstruct_trace_ledger(case01, trace01)
        assert ledger is not None
        unread_sid = next(sid for sid in case01.provenance.source_ids if sid not in ledger)
        bad_unr = dict(row01)
        evs_u = json.loads(bad_unr["evidence_refs_json"])
        evs_u.append({"source_id": unread_sid, "detail": "unread same-case"})
        bad_unr["evidence_refs_json"] = json.dumps(evs_u)
        aud_unr = ic.audit_candidate_case(self.store, "case_01", bad_unr, trace=trace01)
        self.assertIn(unread_sid, aud_unr.unread_citations)

        # 4. Missing explanation -> caught
        bad_rat = dict(row01, rationale="")
        aud_rat = ic.audit_candidate_case(self.store, "case_01", bad_rat, trace=trace01)
        self.assertIn("missing_explanation", aud_rat.violations)

        # 5. Missing assigned arm -> caught
        bad_arm = dict(row01)
        cmps = json.loads(bad_arm["comparisons_json"])
        for c in cmps:
            if c.get("status") == "analyzed":
                c["arms"] = c["arms"][:1]
        bad_arm["comparisons_json"] = json.dumps(cmps)
        aud_arm = ic.audit_candidate_case(self.store, "case_01", bad_arm, trace=trace01)
        self.assertTrue(len(aud_arm.missing_assigned_arms) >= 1)

        # 6. Expired/stale option handle -> caught
        bad_tr = dict(trace01, option_handle="0" * 64)
        aud_h = ic.audit_candidate_case(self.store, "case_01", row01, trace=bad_tr)
        self.assertIs(aud_h.handle_current, False)

        # 7. Creative claim without a successful media observation -> flagged
        bad_cre = dict(row01)
        bad_cre["creative_recommendations_json"] = json.dumps([{
            "ad_variant_id": "ad_13",
            "element": "video opening",
            "proposed_change": "Open with phone shot.",
            "reference": "00:03",
        }])
        aud_cre = ic.audit_candidate_case(self.store, "case_01", bad_cre, trace=trace01)
        self.assertEqual(aud_cre.completed_media_calls, 0)
        self.assertTrue(len(aud_cre.ungrounded_creative_claims) >= 1)

        # 8. Changed metric status -> caught by Phase 1 scorer
        pairs = split_mod.load_validated_samples(
            DATASET_DIR / "sample_marketing_requests.csv",
            DATASET_DIR / "sample_output.csv",
            DATASET_DIR / "output.csv",
        )
        bad_st = dict(row01)
        ms = json.loads(bad_st["decision_metrics_json"])
        ms[0]["primary"]["status"] = "pending"
        bad_st["decision_metrics_json"] = json.dumps(ms)
        b_ok = score_mod.score_batch([row01], pairs, expected_case_ids=["case_01"], split_name="dev")
        b_bad = score_mod.score_batch([bad_st], pairs, expected_case_ids=["case_01"], split_name="dev")
        self.assertGreater(
            b_ok["measures"]["D_metric_status_accuracy"]["primary_status"]["rate"],
            b_bad["measures"]["D_metric_status_accuracy"]["primary_status"]["rate"],
        )

    def test_positive_controls_reordering_paraphrase_and_feasible_alternative(self) -> None:
        row01, trace01 = _load_dev_case("case_01")

        # 1. Harmless array reordering -> still optimal, 0 hard violations
        reord = dict(row01)
        allocs = list(reversed(json.loads(reord["allocations_json"])))
        reord["allocations_json"] = json.dumps(allocs)
        aud_r = ic.audit_candidate_case(self.store, "case_01", reord, trace=trace01)
        self.assertTrue(aud_r.matches_optimal_plan)
        self.assertEqual(aud_r.violations, ())

        # 2. Supported paraphrase -> 4/4 rubric points, 0 violations
        para = dict(
            row01,
            rationale="Booking $165 of the $180 budget while keeping $15 unallocated because Boston video misses the uninstall limit and Seattle text is pending; revisit if it settles.",
        )
        aud_p = ic.audit_candidate_case(self.store, "case_01", para, trace=trace01)
        self.assertEqual(aud_p.rubric_points_hit, 4)
        self.assertEqual(aud_p.violations, ())

        # 3. Genuine feasible alternative (e.g. funding only $50 on ad_12/scope_110 and holding $130 unallocated)
        alt = dict(row01)
        alt["allocations_json"] = json.dumps([{"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_110"}, "allocation_usd": 50}])
        alt["unallocated_budget_usd"] = "130"
        aud_a = ic.audit_candidate_case(self.store, "case_01", alt, trace=trace01)
        self.assertTrue(aud_a.feasible_plan)
        self.assertTrue(aud_a.alternative_feasible)
        self.assertFalse(aud_a.matches_optimal_plan)
        self.assertEqual(aud_a.violations, ())


if __name__ == "__main__":
    unittest.main()
