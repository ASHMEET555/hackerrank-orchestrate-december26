"""Automated tests for Phase 1 field-level scoring, controls, and reliability."""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

EVAL_DIR = Path(__file__).resolve().parents[1] / "evaluation"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import score as score_mod
import split as split_mod


def _fixture_case(case_id: str = "syn_01") -> tuple[split_mod.SamplePair, dict[str, str]]:
    allocs = [
        {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_a"}, "allocation_usd": 60},
        {"ad_variant_id": "ad_2", "scope": {"scope_id": "scope_b"}, "allocation_usd": 40},
    ]
    dms = [
        {
            "ad_variant_id": "ad_1",
            "scope": {"scope_id": "scope_a"},
            "primary": {"name": "cost_per_outcome", "value": 4.0, "unit": "USD", "status": "confirmed"},
            "secondary": {
                "name": "return_rate",
                "value": 0.0,
                "unit": "percent",
                "status": "confirmed",
                "operator": "<=",
                "limit": 10.0,
                "meets_limit": True,
            },
        },
        {
            "ad_variant_id": "ad_2",
            "scope": {"scope_id": "scope_b"},
            "primary": {"name": "cost_per_outcome", "value": 6.0, "unit": "USD", "status": "confirmed"},
            "secondary": {
                "name": "return_rate",
                "value": None,
                "unit": "percent",
                "status": "pending",
                "operator": "<=",
                "limit": 10.0,
                "meets_limit": None,
            },
        },
    ]
    creatives = [
        {
            "ad_variant_id": "ad_1",
            "element": "opening shot",
            "proposed_change": "Lead with product demo.",
            "reference": "00:02-00:04",
        }
    ]
    comps = [
        {
            "status": "analyzed",
            "comparison_id": "ab-test_syn",
            "arms": ["arm_01", "arm_02"],
            "varied": ["opening"],
            "held_fixed": ["audience", "spend"],
            "finding": "Arm 1 was cheaper and passed return rate.",
        },
        {
            "status": "proposed",
            "comparison_id": None,
            "arms": ["current", "new_opener"],
            "varied": ["opening shot"],
            "held_fixed": ["audience", "copy"],
            "estimated_cost_usd": 20,
            "available_for_test_usd": 20,
            "fits_budget": True,
            "decision_rule": "Switch if cheaper and return rate <= 10%.",
        },
    ]
    evs = [
        {"source_id": case_id, "detail": "$120 budget and 10% limit."},
        {"source_id": "ab-test_syn", "detail": "Completed comparison."},
        {"source_id": "outcome-report_1", "detail": "15 qualifying orders."},
        {"source_id": "secondary-report_1", "detail": "0 of 20 returns."},
    ]
    req = {
        "case_id": case_id,
        "campaign_id": "campaign_01",
        "question": "Allocate $120 using completed test.",
        "as_of": "2026-06-05",
        "decision_deadline": "2026-06-07",
        "budget_usd": "120",
        "objective": "cost_per_outcome",
        "success_event": "order",
        "outcome_value_usd": "",
        "incentive_cost_usd": "",
        "secondary_metric": "return_rate",
        "secondary_operator": "<=",
        "secondary_limit_pct": "10",
    }
    worked = {
        "case_id": case_id,
        "allocations_json": json.dumps(allocs),
        "unallocated_budget_usd": "20",
        "decision_metrics_json": json.dumps(dms),
        "creative_recommendations_json": json.dumps(creatives),
        "comparisons_json": json.dumps(comps),
        "evidence_refs_json": json.dumps(evs),
        "rationale": "Fund ad_1 in scope_a ($60) and ad_2 in scope_b ($40); keep $20 unallocated.",
    }
    pair = split_mod.SamplePair(
        case_id=case_id,
        request=req,
        worked_output=worked,
        parsed_json={
            "allocations_json": allocs,
            "decision_metrics_json": dms,
            "creative_recommendations_json": creatives,
            "comparisons_json": comps,
            "evidence_refs_json": evs,
        },
    )
    return pair, copy.deepcopy(worked)


class TestPhase1Score(unittest.TestCase):
    """Behavior-based unit tests for scoring, diagnostics, and batch reliability."""

    def test_identity_and_reordered_collections(self) -> None:
        pair, cand = _fixture_case()
        res = score_mod.score_case(cand, pair)
        self.assertTrue(res["structural_valid"])
        self.assertTrue(res["allocations"]["exact_match"])
        self.assertTrue(res["unallocated_budget"]["budget_balanced"])
        self.assertEqual(res["evidence_refs"]["prf"]["f1"], 1.0)
        self.assertEqual(res["diagnostics"], [])
        self.assertEqual(res["rationale"]["semantic_review_status"], score_mod.UNREVIEWED_SEMANTIC)

        # Reverse every order-insensitive collection -> identical perfect scores.
        reord = copy.deepcopy(cand)
        for col in ("allocations_json", "decision_metrics_json", "comparisons_json", "evidence_refs_json"):
            arr = json.loads(reord[col])
            arr.reverse()
            reord[col] = json.dumps(arr)
        res_r = score_mod.score_case(reord, pair)
        self.assertTrue(res_r["structural_valid"])
        self.assertTrue(res_r["allocations"]["exact_match"])
        self.assertEqual(res_r["decision_metrics"]["counters"], res["decision_metrics"]["counters"])
        self.assertEqual(res_r["evidence_refs"]["prf"], res["evidence_refs"]["prf"])
        self.assertEqual(res_r["diagnostics"], [])

    def test_one_cent_balanced_allocation_corruption(self) -> None:
        pair, cand = _fixture_case()
        al = json.loads(cand["allocations_json"])
        al[0]["allocation_usd"] = 59.99
        cand["allocations_json"] = json.dumps(al)
        cand["unallocated_budget_usd"] = "20.01"

        res = score_mod.score_case(cand, pair)
        self.assertTrue(res["unallocated_budget"]["budget_balanced"])
        self.assertFalse(res["allocations"]["exact_match"])
        self.assertEqual(res["allocations"]["abs_monetary_diff_usd"], "0.01")
        self.assertFalse(res["unallocated_budget"]["exact_match"])
        self.assertEqual(res["unallocated_budget"]["abs_diff_usd"], "0.01")

    def test_missing_additional_and_duplicate_funded_placements(self) -> None:
        pair, cand = _fixture_case()
        # Drop ad_2, add ad_3, duplicate ad_1
        cand["allocations_json"] = json.dumps([
            {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_a"}, "allocation_usd": 60},
            {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_a"}, "allocation_usd": 10},
            {"ad_variant_id": "ad_3", "scope": {"scope_id": "scope_c"}, "allocation_usd": 30},
        ])
        res = score_mod.score_case(cand, pair)
        cats = {d["category"] for d in res["diagnostics"]}
        self.assertFalse(res["allocations"]["structural_valid"])
        self.assertIn("duplicate_allocation_identity", cats)
        self.assertIn("missing_funded_placement", cats)
        self.assertIn("additional_funded_placement", cats)
        # TP=1 (ad_1), FP=1 (ad_3), FN=1 (ad_2) -> P=0.5, R=0.5, F1=0.5
        self.assertAlmostEqual(res["allocations"]["prf"]["precision"], 0.5)
        self.assertAlmostEqual(res["allocations"]["prf"]["recall"], 0.5)
        self.assertAlmostEqual(res["allocations"]["prf"]["f1"], 0.5)

    def test_missing_and_additional_metric_entries_and_status_confusion(self) -> None:
        pair, cand = _fixture_case()
        dms = json.loads(cand["decision_metrics_json"])
        # Mutate ad_1 status confirmed -> pending; drop ad_2; add ad_9
        dms[0]["primary"]["status"] = "pending"
        dms[0]["secondary"]["value"] = None  # was 0.0 (measured zero vs unavailable)
        extra_dm = copy.deepcopy(dms[0])
        extra_dm["ad_variant_id"] = "ad_9"
        cand["decision_metrics_json"] = json.dumps([dms[0], extra_dm])

        res = score_mod.score_case(cand, pair)
        dm = res["decision_metrics"]
        self.assertEqual(dm["total_reference_entries"], 2)
        self.assertEqual(dm["matched_entries"], 1)
        self.assertEqual(len(dm["missing_entries"]), 1)
        self.assertEqual(len(dm["additional_entries"]), 1)
        self.assertEqual(dm["counters"]["primary_status_correct"], 0)
        self.assertEqual(dm["counters"]["secondary_value_correct"], 0)
        self.assertEqual(dm["primary_status_confusion"]["confirmed->pending"], 1)
        self.assertEqual(dm["primary_status_confusion"]["confirmed->__missing__"], 1)

    def test_evidence_prf_duplicate_and_unknown_id(self) -> None:
        pair, cand = _fixture_case()
        # Reference has 4 IDs. Candidate keeps 2, duplicates 1 of those, drops 2, adds 1 unknown -> TP=2, FP=1, FN=2
        cand["evidence_refs_json"] = json.dumps([
            {"source_id": "syn_01", "detail": "Budget"},
            {"source_id": "syn_01", "detail": "Repeated"},
            {"source_id": "ab-test_syn", "detail": "Test"},
            {"source_id": "unknown-id_99", "detail": "Extra"},
        ])
        res = score_mod.score_case(cand, pair)
        ev = res["evidence_refs"]
        self.assertAlmostEqual(ev["prf"]["precision"], 2 / 3, places=6)
        self.assertAlmostEqual(ev["prf"]["recall"], 2 / 4, places=6)
        self.assertEqual(ev["duplicate_ids"], ["syn_01"])
        self.assertEqual(ev["additional_ids"], ["unknown-id_99"])
        self.assertEqual(ev["verification_boundaries"]["exists_in_dataset"], score_mod.UNVERIFIED_PHASE1)

    def test_rationale_missing_paraphrase_and_rubric(self) -> None:
        pair, cand = _fixture_case()

        # Empty/whitespace rationale fails structural check.
        c_empty = copy.deepcopy(cand)
        c_empty["rationale"] = "   "
        res_empty = score_mod.score_case(c_empty, pair)
        self.assertFalse(res_empty["rationale"]["structural_valid"])
        self.assertFalse(res_empty["structural_valid"])

        # Paraphrased rationale passes structural check without false penalty.
        c_para = copy.deepcopy(cand)
        c_para["rationale"] = "Completely reworded summary of the budget allocation and guardrails."
        res_para = score_mod.score_case(c_para, pair)
        self.assertTrue(res_para["rationale"]["structural_valid"])
        self.assertEqual(res_para["diagnostics"], [])
        self.assertEqual(res_para["rationale"]["semantic_review_status"], score_mod.UNREVIEWED_SEMANTIC)

        # Rubric supports explicit N/A with reason and rejects N/A without reason.
        rubric = score_mod.evaluate_rationale_rubric(
            scores={
                "goal_and_outcome": 1,
                "binding_constraint_or_alternative": 1,
                "budget_reconciliation": 0,
                "condition_for_change": "N/A",
            },
            reasons={"condition_for_change": "No pending or follow-up decision condition applies."},
        )
        self.assertEqual(rubric["earned_points"], 2)
        self.assertEqual(rubric["applicable_points"], 3)
        with self.assertRaises(ValueError):
            score_mod.evaluate_rationale_rubric(scores={"condition_for_change": "N/A"})

    def test_empty_reference_does_not_inflate_and_missing_creative_or_comparison(self) -> None:
        pair, cand = _fixture_case()
        # Drop both creative and comparisons on a positive-reference case.
        c_drop = copy.deepcopy(cand)
        c_drop["creative_recommendations_json"] = "[]"
        c_drop["comparisons_json"] = "[]"
        res_drop = score_mod.score_case(c_drop, pair)
        cats = {d["category"] for d in res_drop["diagnostics"]}
        self.assertIn("missing_creative_recommendation", cats)
        self.assertIn("missing_analyzed_comparison", cats)
        self.assertIn("missing_proposed_comparison", cats)

        # When BOTH reference and candidate are empty, PRF must be None (N/A) with positive_support=0.
        empty_pair = split_mod.SamplePair(
            case_id=pair.case_id,
            request=pair.request,
            worked_output=c_drop,
            parsed_json={
                **pair.parsed_json,
                "creative_recommendations_json": [],
                "comparisons_json": [],
            },
        )
        res_empty = score_mod.score_case(c_drop, empty_pair)
        self.assertIsNone(res_empty["creative_recommendations"]["prf"]["f1"])
        self.assertEqual(res_empty["creative_recommendations"]["prf"]["positive_support"], 0)
        self.assertIsNone(res_empty["comparisons"]["prf"]["f1"])

    def test_ambiguous_proposed_comparison_matching_is_reported(self) -> None:
        pair, cand = _fixture_case()
        # Put 2 proposed comparisons in reference and 2 non-matching proposed comparisons in candidate.
        ref_props = [
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["A1", "B1"],
                "varied": ["headline"],
                "held_fixed": ["audience"],
                "decision_rule": "Rule 1",
            },
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["A2", "B2"],
                "varied": ["cta"],
                "held_fixed": ["audience"],
                "decision_rule": "Rule 2",
            },
        ]
        cand_props = [
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["X1", "Y1"],
                "varied": ["color"],
                "held_fixed": ["audience"],
                "decision_rule": "Rule X",
            },
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["X2", "Y2"],
                "varied": ["font"],
                "held_fixed": ["audience"],
                "decision_rule": "Rule Y",
            },
        ]
        pair2 = split_mod.SamplePair(
            case_id=pair.case_id,
            request=pair.request,
            worked_output={**pair.worked_output, "comparisons_json": json.dumps(ref_props)},
            parsed_json={**pair.parsed_json, "comparisons_json": ref_props},
        )
        cand2 = {**cand, "comparisons_json": json.dumps(cand_props)}
        res = score_mod.score_case(cand2, pair2)
        self.assertTrue(res["comparisons"]["proposed_ambiguous"])
        self.assertIn("ambiguous_proposed_comparison_match", {d["category"] for d in res["diagnostics"]})

    def test_batch_resilience_missing_case_and_holdout_aggregate_only(self) -> None:
        p1, c1 = _fixture_case("syn_01")
        p2, c2 = _fixture_case("syn_02")
        p3, _ = _fixture_case("syn_03")
        refs = {"syn_01": p1, "syn_02": p2, "syn_03": p3}

        # Corrupt syn_01 JSON; keep syn_02 valid; omit syn_03 completely.
        c1["allocations_json"] = "{malformed"
        batch_dev = score_mod.score_batch(
            [c1, c2], refs, expected_case_ids=["syn_01", "syn_02", "syn_03"], split_name="dev"
        )
        # syn_02 must still score cleanly despite syn_01 malformed and syn_03 missing.
        self.assertTrue(batch_dev["cases"]["syn_02"]["structural_valid"])
        self.assertFalse(batch_dev["cases"]["syn_01"]["structural_valid"])
        self.assertTrue(batch_dev["cases"]["syn_03"].get("missing_from_candidate"))
        self.assertEqual(batch_dev["measures"]["A_structural_validity"]["valid_cases"], 1)
        self.assertEqual(batch_dev["measures"]["A_structural_validity"]["total_cases"], 3)

        # Hold-out defaults to aggregate_only=True (no per-case reference details exposed).
        batch_hold = score_mod.score_batch(
            [c1, c2], refs, expected_case_ids=["syn_01", "syn_02", "syn_03"], split_name="holdout"
        )
        self.assertTrue(batch_hold["aggregate_only"])
        self.assertNotIn("cases", batch_hold)
        self.assertNotIn("batch_diagnostics", batch_hold)

    def test_self_test_runs_without_api_key_and_leaves_dataset_untouched(self) -> None:
        repo = split_mod.resolve_repo_root()
        dataset_dir = repo / "dataset"
        manifest_path = repo / "code" / "evaluation" / "split.json"

        before_hashes = {
            name: split_mod.sha256_file(dataset_dir / name)
            for name in ("sample_marketing_requests.csv", "sample_output.csv", "output.csv")
        }
        clean_env = {k: v for k, v in os.environ.items() if "API_KEY" not in k.upper()}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            ok, payload = score_mod.run_self_test(dataset_dir, manifest_path, split_name="dev")

        self.assertTrue(ok)
        self.assertEqual(payload["api_calls"], 0)
        self.assertEqual(payload["estimated_cost_usd"], 0)
        for name, expected_sha in before_hashes.items():
            self.assertEqual(split_mod.sha256_file(dataset_dir / name), expected_sha)

    def test_mixed_batch_with_unhashable_malformed_row_preserves_valid_rows(self) -> None:
        # [FIX-2.1 / Phase 1 Review] A malformed row with unhashable list fields
        # must not crash batch scoring or corrupt subsequent valid rows.
        p1, c1 = _fixture_case("syn_01")
        p2, c2 = _fixture_case("syn_02")
        refs = {"syn_01": p1, "syn_02": p2}

        c1["creative_recommendations_json"] = json.dumps([
            {"ad_variant_id": [], "element": "opening", "proposed_change": "Change."}
        ])
        c1["comparisons_json"] = json.dumps([
            {"status": [], "comparison_id": "ab-test_syn", "arms": [[]], "varied": ["x"], "held_fixed": ["y"], "finding": "f"}
        ])
        dm1 = json.loads(c1["decision_metrics_json"])
        dm1[0]["primary"]["status"] = []
        c1["decision_metrics_json"] = json.dumps(dm1)

        batch = score_mod.score_batch([c1, c2], refs, expected_case_ids=["syn_01", "syn_02"], split_name="dev")
        self.assertFalse(batch["cases"]["syn_01"]["structural_valid"])
        self.assertTrue(batch["cases"]["syn_02"]["structural_valid"])
        self.assertTrue(batch["cases"]["syn_02"]["allocations"]["exact_match"])
        self.assertEqual(batch["cases"]["syn_02"]["diagnostics"], [])
        json.dumps(batch)

    def test_absent_nullable_keys_do_not_receive_credit_for_reference_null(self) -> None:
        # [FIX-2.2 / Phase 1 Review] On a 4-entry dev record with a pending secondary
        # metric (value=null, meets_limit=null), removing those keys must give 3/4
        # accuracy (not 4/4), whereas explicit null gives 4/4.
        repo = split_mod.resolve_repo_root()
        dataset_dir = repo / "dataset"
        samples = split_mod.load_validated_samples(
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
        )
        pair = samples["case_01"]  # 4 decision_metrics entries, 1 pending secondary (null/null)

        # Case A: explicit null preserved -> 4/4 accuracy for both fields.
        cand_explicit = copy.deepcopy(dict(pair.worked_output))
        res_explicit = score_mod.score_case(cand_explicit, pair)
        self.assertEqual(res_explicit["decision_metrics"]["total_reference_entries"], 4)
        self.assertEqual(res_explicit["decision_metrics"]["counters"]["secondary_value_correct"], 4)
        self.assertEqual(res_explicit["decision_metrics"]["counters"]["secondary_meets_limit_correct"], 4)

        # Case B: remove secondary.value and secondary.meets_limit on the pending entry -> 3/4 accuracy.
        cand_absent = copy.deepcopy(dict(pair.worked_output))
        dms = json.loads(cand_absent["decision_metrics_json"])
        pending_entry = next(e for e in dms if e["secondary"]["status"] == "pending")
        del pending_entry["secondary"]["value"]
        del pending_entry["secondary"]["meets_limit"]
        cand_absent["decision_metrics_json"] = json.dumps(dms)

        res_absent = score_mod.score_case(cand_absent, pair)
        self.assertFalse(res_absent["structural_valid"])
        self.assertEqual(res_absent["decision_metrics"]["counters"]["secondary_value_correct"], 3)
        self.assertEqual(res_absent["decision_metrics"]["counters"]["secondary_meets_limit_correct"], 3)

    def test_empty_batch_and_invalid_allocations_cannot_receive_placement_credit(self) -> None:
        # [FIX-2.4 / Phase 1 Review] Empty candidate batch against 27 dev cases must
        # report exact_cases=0 AND set_exact_cases=0 (even though 2 dev refs have []).
        repo = split_mod.resolve_repo_root()
        dataset_dir = repo / "dataset"
        manifest = split_mod.load_frozen_split(repo / "code" / "evaluation" / "split.json")
        samples = split_mod.load_validated_samples(
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
        )
        dev_ids = manifest["development_case_ids"]
        empty_batch = score_mod.score_batch([], samples, expected_case_ids=dev_ids, split_name="dev")

        self.assertEqual(empty_batch["measures"]["B_allocation_exactness"]["exact_cases"], 0)
        self.assertEqual(empty_batch["measures"]["B_allocation_exactness"]["set_exact_cases"], 0)
        self.assertEqual(empty_batch["measures"]["B_allocation_exactness"]["total_cases"], 27)
        # Missing cases also must not earn creative/comparison presence_match.
        for cid in dev_ids:
            self.assertFalse(empty_batch["cases"][cid]["creative_recommendations"]["presence_match"])
            self.assertFalse(empty_batch["cases"][cid]["comparisons"]["presence_match"])

        # Contrast: invalid allocation JSON on an empty-ref case gets set_exact=False,
        # while an explicitly submitted valid `[]` gets set_exact=True and exact_match=True.
        empty_ref_cid = next(c for c in dev_ids if len(samples[c].parsed_json["allocations_json"]) == 0)
        empty_ref_pair = samples[empty_ref_cid]

        cand_invalid = copy.deepcopy(dict(empty_ref_pair.worked_output))
        cand_invalid["allocations_json"] = "{broken"
        res_inv = score_mod.score_case(cand_invalid, empty_ref_pair)
        self.assertFalse(res_inv["allocations"]["set_exact"])
        self.assertFalse(res_inv["allocations"]["exact_match"])

        cand_valid_empty = copy.deepcopy(dict(empty_ref_pair.worked_output))
        cand_valid_empty["allocations_json"] = "[]"
        res_val = score_mod.score_case(cand_valid_empty, empty_ref_pair)
        self.assertTrue(res_val["allocations"]["set_exact"])
        self.assertTrue(res_val["allocations"]["exact_match"])

    def test_primary_metric_value_accuracy_and_aggregate_rate(self) -> None:
        # [FIX-3.1 / Phase 1 Review] Mutation-resistant test for primary_value_correct
        # and aggregate primary_value_rate across 3 entries (positive, measured 0, null).
        pair, base_cand = _fixture_case("syn_pv")
        dms_3 = [
            {
                "ad_variant_id": "ad_1",
                "scope": {"scope_id": "scope_a"},
                "primary": {"name": "cost_per_outcome", "value": 4.25, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "return_rate", "value": 2.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 10.0, "meets_limit": True},
            },
            {
                "ad_variant_id": "ad_2",
                "scope": {"scope_id": "scope_b"},
                "primary": {"name": "net_value", "value": 0.0, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "return_rate", "value": 3.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 10.0, "meets_limit": True},
            },
            {
                "ad_variant_id": "ad_3",
                "scope": {"scope_id": "scope_c"},
                "primary": {"name": "cost_per_outcome", "value": None, "unit": "USD", "status": "unavailable"},
                "secondary": {"name": "return_rate", "value": 4.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 10.0, "meets_limit": True},
            },
        ]
        ref_pair = split_mod.SamplePair(
            case_id="syn_pv",
            request=pair.request,
            worked_output={**pair.worked_output, "decision_metrics_json": json.dumps(dms_3)},
            parsed_json={**pair.parsed_json, "decision_metrics_json": dms_3},
        )
        refs = {"syn_pv": ref_pair}

        # A: all 3 values exact -> 3/3 (rate = 1.0)
        cand_all = {**base_cand, "decision_metrics_json": json.dumps(dms_3)}
        b_all = score_mod.score_batch([cand_all], refs, expected_case_ids=["syn_pv"], split_name="dev")
        self.assertEqual(b_all["cases"]["syn_pv"]["decision_metrics"]["counters"]["primary_value_correct"], 3)
        self.assertAlmostEqual(b_all["measures"]["E_metric_value_accuracy"]["primary_value_rate"], 1.0)

        # B: change 1 value (4.25 -> 4.26) -> 2/3
        dms_chg = copy.deepcopy(dms_3)
        dms_chg[0]["primary"]["value"] = 4.26
        cand_chg = {**base_cand, "decision_metrics_json": json.dumps(dms_chg)}
        b_chg = score_mod.score_batch([cand_chg], refs, expected_case_ids=["syn_pv"], split_name="dev")
        self.assertEqual(b_chg["cases"]["syn_pv"]["decision_metrics"]["counters"]["primary_value_correct"], 2)
        self.assertAlmostEqual(b_chg["measures"]["E_metric_value_accuracy"]["primary_value_rate"], 2 / 3)

        # C: absent primary.value key on null entry -> 2/3 (absent key != null)
        dms_abs = copy.deepcopy(dms_3)
        del dms_abs[2]["primary"]["value"]
        cand_abs = {**base_cand, "decision_metrics_json": json.dumps(dms_abs)}
        b_abs = score_mod.score_batch([cand_abs], refs, expected_case_ids=["syn_pv"], split_name="dev")
        self.assertEqual(b_abs["cases"]["syn_pv"]["decision_metrics"]["counters"]["primary_value_correct"], 2)
        self.assertAlmostEqual(b_abs["measures"]["E_metric_value_accuracy"]["primary_value_rate"], 2 / 3)

        # D: swap measured 0.0 and null -> 1/3 (0 != null)
        dms_swap = copy.deepcopy(dms_3)
        dms_swap[1]["primary"]["value"] = None
        dms_swap[2]["primary"]["value"] = 0.0
        cand_swap = {**base_cand, "decision_metrics_json": json.dumps(dms_swap)}
        b_swap = score_mod.score_batch([cand_swap], refs, expected_case_ids=["syn_pv"], split_name="dev")
        self.assertEqual(b_swap["cases"]["syn_pv"]["decision_metrics"]["counters"]["primary_value_correct"], 1)
        self.assertAlmostEqual(b_swap["measures"]["E_metric_value_accuracy"]["primary_value_rate"], 1 / 3)

    def test_secondary_limit_and_operator_accuracy_for_both_directions(self) -> None:
        # [FIX-3.2 / Phase 1 Review] Mutation-resistant test for secondary_limit_correct
        # and secondary_operator_correct across both <= and >= operators.
        pair, base_cand = _fixture_case("syn_lim")
        dms_4 = [
            {
                "ad_variant_id": "ad_1", "scope": {"scope_id": "scope_a"},
                "primary": {"name": "cost_per_outcome", "value": 5.0, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "return_rate", "value": 4.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 10.0, "meets_limit": True},
            },
            {
                "ad_variant_id": "ad_2", "scope": {"scope_id": "scope_b"},
                "primary": {"name": "cost_per_outcome", "value": 6.0, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "return_rate", "value": 12.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 8.0, "meets_limit": False},
            },
            {
                "ad_variant_id": "ad_3", "scope": {"scope_id": "scope_c"},
                "primary": {"name": "cost_per_outcome", "value": 7.0, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "quality_share", "value": 92.0, "unit": "percent", "status": "confirmed", "operator": ">=", "limit": 85.0, "meets_limit": True},
            },
            {
                "ad_variant_id": "ad_4", "scope": {"scope_id": "scope_d"},
                "primary": {"name": "cost_per_outcome", "value": 8.0, "unit": "USD", "status": "confirmed"},
                "secondary": {"name": "quality_share", "value": 78.0, "unit": "percent", "status": "confirmed", "operator": ">=", "limit": 88.0, "meets_limit": False},
            },
        ]
        ref_pair = split_mod.SamplePair(
            case_id="syn_lim",
            request=pair.request,
            worked_output={**pair.worked_output, "decision_metrics_json": json.dumps(dms_4)},
            parsed_json={**pair.parsed_json, "decision_metrics_json": dms_4},
        )
        refs = {"syn_lim": ref_pair}

        # A: all 4 limits & operators correct -> 4/4 (1.0)
        cand_ok = {**base_cand, "decision_metrics_json": json.dumps(dms_4)}
        b_ok = score_mod.score_batch([cand_ok], refs, expected_case_ids=["syn_lim"], split_name="dev")
        self.assertEqual(b_ok["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_limit_correct"], 4)
        self.assertAlmostEqual(b_ok["measures"]["E_metric_value_accuracy"]["secondary_limit_rate"], 1.0)
        self.assertAlmostEqual(b_ok["measures"]["E_metric_value_accuracy"]["secondary_operator_rate"], 1.0)

        # B: change limit 10.0 -> 9.0 while meets_limit remains True (4.0 <= 9.0) -> 3/4 (0.75)
        dms_lim = copy.deepcopy(dms_4)
        dms_lim[0]["secondary"]["limit"] = 9.0
        cand_lim = {**base_cand, "decision_metrics_json": json.dumps(dms_lim)}
        b_lim = score_mod.score_batch([cand_lim], refs, expected_case_ids=["syn_lim"], split_name="dev")
        self.assertEqual(b_lim["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_limit_correct"], 3)
        self.assertEqual(b_lim["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_meets_limit_correct"], 4)
        self.assertAlmostEqual(b_lim["measures"]["E_metric_value_accuracy"]["secondary_limit_rate"], 0.75)
        self.assertIn("secondary_limit_mismatch", {d["category"] for d in b_lim["cases"]["syn_lim"]["diagnostics"]})

        # C: remove limit key on >= entry -> 3/4 (0.75) + missing_field diagnostic
        dms_miss = copy.deepcopy(dms_4)
        del dms_miss[2]["secondary"]["limit"]
        cand_miss = {**base_cand, "decision_metrics_json": json.dumps(dms_miss)}
        b_miss = score_mod.score_batch([cand_miss], refs, expected_case_ids=["syn_lim"], split_name="dev")
        self.assertEqual(b_miss["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_limit_correct"], 3)
        self.assertAlmostEqual(b_miss["measures"]["E_metric_value_accuracy"]["secondary_limit_rate"], 0.75)
        cats_miss = {d["category"] for d in b_miss["cases"]["syn_lim"]["diagnostics"]}
        self.assertIn("missing_field", cats_miss)
        self.assertIn("secondary_limit_mismatch", cats_miss)

        # D: flip operator >= -> <= independently -> operator 3/4 (0.75), limit 4/4 (1.0)
        dms_op = copy.deepcopy(dms_4)
        dms_op[3]["secondary"]["operator"] = "<="
        cand_op = {**base_cand, "decision_metrics_json": json.dumps(dms_op)}
        b_op = score_mod.score_batch([cand_op], refs, expected_case_ids=["syn_lim"], split_name="dev")
        self.assertEqual(b_op["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_operator_correct"], 3)
        self.assertEqual(b_op["cases"]["syn_lim"]["decision_metrics"]["counters"]["secondary_limit_correct"], 4)
        self.assertAlmostEqual(b_op["measures"]["E_metric_value_accuracy"]["secondary_operator_rate"], 0.75)
        self.assertIn("secondary_operator_mismatch", {d["category"] for d in b_op["cases"]["syn_lim"]["diagnostics"]})

    def test_proposed_comparison_feasibility_fields_and_booleans(self) -> None:
        # [FIX-3.3 / Phase 1 Review] Mutation-resistant test for estimated_cost_usd,
        # available_for_test_usd, fits_budget, fits_deadline, fake booleans, and N/A absence.
        pair, base_cand = _fixture_case("syn_feas")
        prop_full = [
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["A", "B"],
                "varied": ["headline"],
                "held_fixed": ["audience"],
                "estimated_cost_usd": 50,
                "available_for_test_usd": 60,
                "fits_budget": True,
                "fits_deadline": False,
                "decision_rule": "Switch if cheaper and guardrail passes.",
            }
        ]
        ref_pair = split_mod.SamplePair(
            case_id="syn_feas",
            request=pair.request,
            worked_output={**pair.worked_output, "comparisons_json": json.dumps(prop_full)},
            parsed_json={**pair.parsed_json, "comparisons_json": prop_full},
        )
        refs = {"syn_feas": ref_pair}

        # A: all 4 feasibility fields match -> 4/4 (rate = 1.0)
        c_ok = {**base_cand, "comparisons_json": json.dumps(prop_full)}
        b_ok = score_mod.score_batch([c_ok], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertEqual(b_ok["cases"]["syn_feas"]["comparisons"]["feasibility_checked"], 4)
        self.assertEqual(b_ok["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 4)
        self.assertAlmostEqual(b_ok["measures"]["G_comparison_coverage"]["feasibility_rate"], 1.0)

        # B: incorrect monetary estimates -> 2/4 (0.5)
        p_mon = copy.deepcopy(prop_full)
        p_mon[0]["estimated_cost_usd"] = 55
        p_mon[0]["available_for_test_usd"] = 65
        b_mon = score_mod.score_batch([{**base_cand, "comparisons_json": json.dumps(p_mon)}], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertEqual(b_mon["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 2)
        self.assertAlmostEqual(b_mon["measures"]["G_comparison_coverage"]["feasibility_rate"], 0.5)

        # C: reversed fits_budget -> 3/4 (0.75)
        p_fb = copy.deepcopy(prop_full)
        p_fb[0]["fits_budget"] = False
        b_fb = score_mod.score_batch([{**base_cand, "comparisons_json": json.dumps(p_fb)}], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertEqual(b_fb["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 3)
        self.assertIn("test_feasibility_mismatch", {d["category"] for d in b_fb["cases"]["syn_feas"]["diagnostics"]})

        # D: reversed fits_deadline -> 3/4 (0.75)
        p_fd = copy.deepcopy(prop_full)
        p_fd[0]["fits_deadline"] = True
        b_fd = score_mod.score_batch([{**base_cand, "comparisons_json": json.dumps(p_fd)}], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertEqual(b_fd["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 3)
        self.assertIn("test_feasibility_mismatch", {d["category"] for d in b_fd["cases"]["syn_feas"]["diagnostics"]})

        # E: missing expected feasibility fields -> 2/4 (0.5)
        p_miss = copy.deepcopy(prop_full)
        del p_miss[0]["fits_budget"]
        del p_miss[0]["fits_deadline"]
        b_miss = score_mod.score_batch([{**base_cand, "comparisons_json": json.dumps(p_miss)}], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertEqual(b_miss["cases"]["syn_feas"]["comparisons"]["feasibility_checked"], 4)
        self.assertEqual(b_miss["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 2)

        # F: strings and numbers pretending to be booleans -> structural failure + 2/4
        p_fake = copy.deepcopy(prop_full)
        p_fake[0]["fits_budget"] = "true"
        p_fake[0]["fits_deadline"] = 0
        b_fake = score_mod.score_batch([{**base_cand, "comparisons_json": json.dumps(p_fake)}], refs, expected_case_ids=["syn_feas"], split_name="dev")
        self.assertFalse(b_fake["cases"]["syn_feas"]["structural_valid"])
        self.assertEqual(b_fake["cases"]["syn_feas"]["comparisons"]["feasibility_correct"], 2)
        cats_fake = {d["category"] for d in b_fake["cases"]["syn_feas"]["diagnostics"]}
        self.assertIn("invalid_boolean_type", cats_fake)
        self.assertIn("test_feasibility_mismatch", cats_fake)

        # G: legitimate absence when reference has no feasibility fields -> 0 checked, rate=None (N/A)
        prop_plain = [
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["A", "B"],
                "varied": ["headline"],
                "held_fixed": ["audience"],
                "decision_rule": "Switch if cheaper and guardrail passes.",
            }
        ]
        ref_plain = split_mod.SamplePair(
            case_id="syn_feas",
            request=pair.request,
            worked_output={**pair.worked_output, "comparisons_json": json.dumps(prop_plain)},
            parsed_json={**pair.parsed_json, "comparisons_json": prop_plain},
        )
        b_plain = score_mod.score_batch(
            [{**base_cand, "comparisons_json": json.dumps(prop_plain)}],
            {"syn_feas": ref_plain},
            expected_case_ids=["syn_feas"],
            split_name="dev",
        )
        self.assertTrue(b_plain["cases"]["syn_feas"]["structural_valid"])
        self.assertEqual(b_plain["cases"]["syn_feas"]["comparisons"]["feasibility_checked"], 0)
        self.assertIsNone(b_plain["measures"]["G_comparison_coverage"]["feasibility_rate"])
        self.assertEqual(b_plain["cases"]["syn_feas"]["diagnostics"], [])


if __name__ == "__main__":
    unittest.main()
