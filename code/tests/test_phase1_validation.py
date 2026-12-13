"""Automated tests for Phase 1 CSV schema, JSON structure, and strict type checks."""

from __future__ import annotations

import copy
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parents[1] / "evaluation"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import score as score_mod
import split as split_mod


def _make_pair(
    *,
    budget: str = "100",
    allocs: list | None = None,
    unalloc: str = "0",
    dms: list | None = None,
    creatives: list | None = None,
    comps: list | None = None,
    evs: list | None = None,
    rationale: str = "Valid rationale explaining allocation.",
) -> tuple[split_mod.SamplePair, dict[str, str]]:
    if allocs is None:
        allocs = [{"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 100}]
    if dms is None:
        dms = [
            {
                "ad_variant_id": "ad_1",
                "scope": {"scope_id": "scope_1"},
                "primary": {"name": "cost_per_outcome", "value": 5.0, "unit": "USD", "status": "confirmed"},
                "secondary": {
                    "name": "return_rate",
                    "value": 0.0,
                    "unit": "percent",
                    "status": "confirmed",
                    "operator": "<=",
                    "limit": 8.0,
                    "meets_limit": True,
                },
            }
        ]
    if creatives is None:
        creatives = []
    if comps is None:
        comps = []
    if evs is None:
        evs = [{"source_id": "case_x", "detail": "Budget $100 and 8% limit."}]

    req = {
        "case_id": "case_x",
        "campaign_id": "campaign_01",
        "question": "Allocate $100 across eligible placements.",
        "as_of": "2026-06-05",
        "decision_deadline": "2026-06-07",
        "budget_usd": budget,
        "objective": "cost_per_outcome",
        "success_event": "order",
        "outcome_value_usd": "",
        "incentive_cost_usd": "",
        "secondary_metric": "return_rate",
        "secondary_operator": "<=",
        "secondary_limit_pct": "8",
    }
    worked = {
        "case_id": "case_x",
        "allocations_json": json.dumps(allocs),
        "unallocated_budget_usd": unalloc,
        "decision_metrics_json": json.dumps(dms),
        "creative_recommendations_json": json.dumps(creatives),
        "comparisons_json": json.dumps(comps),
        "evidence_refs_json": json.dumps(evs),
        "rationale": rationale,
    }
    pair = split_mod.SamplePair(
        case_id="case_x",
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


class TestPhase1Validation(unittest.TestCase):
    """Strict schema, JSON root/element, numeric, boolean, and null-vs-zero tests."""

    def test_csv_header_missing_column_and_duplicate_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Missing column
            p_miss = tmp / "missing_col.csv"
            with p_miss.open("w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerow(list(split_mod.EXPECTED_OUTPUT_COLUMNS[:-1]))
            with self.assertRaises(split_mod.SampleValidationError):
                split_mod.read_csv_strict(p_miss, split_mod.EXPECTED_OUTPUT_COLUMNS, allow_empty_rows=True)

            # Duplicate header column
            p_dup = tmp / "dup_col.csv"
            dup_hdr = list(split_mod.EXPECTED_OUTPUT_COLUMNS)
            dup_hdr[-1] = "case_id"
            with p_dup.open("w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerow(dup_hdr)
            with self.assertRaises(split_mod.SampleValidationError):
                split_mod.read_csv_strict(p_dup, split_mod.EXPECTED_OUTPUT_COLUMNS, allow_empty_rows=True)
            with self.assertRaises(split_mod.SampleValidationError):
                score_mod.load_candidate_csv_resilient(p_dup)

    def test_malformed_json_object_root_and_non_object_elements(self) -> None:
        pair, cand = _make_pair()

        # Malformed JSON
        c_bad = copy.deepcopy(cand)
        c_bad["allocations_json"] = "[{broken"
        res = score_mod.score_case(c_bad, pair)
        self.assertFalse(res["structural_valid"])
        self.assertIn("malformed_json", {d["category"] for d in res["diagnostics"]})

        # JSON object where array required
        c_obj = copy.deepcopy(cand)
        c_obj["allocations_json"] = json.dumps({"ad_variant_id": "ad_1"})
        res_obj = score_mod.score_case(c_obj, pair)
        self.assertFalse(res_obj["structural_valid"])
        self.assertIn("invalid_json_root_type", {d["category"] for d in res_obj["diagnostics"]})

        # Non-object element inside array
        c_elem = copy.deepcopy(cand)
        c_elem["evidence_refs_json"] = json.dumps(["not_an_object"])
        res_elem = score_mod.score_case(c_elem, pair)
        self.assertFalse(res_elem["structural_valid"])
        self.assertIn("invalid_json_element_type", {d["category"] for d in res_elem["diagnostics"]})

    def test_missing_nested_field_vs_explicit_null(self) -> None:
        pair, cand = _make_pair()
        # Removing secondary.meets_limit key completely MUST fail structural check.
        dm = json.loads(cand["decision_metrics_json"])
        del dm[0]["secondary"]["meets_limit"]
        c_absent = copy.deepcopy(cand)
        c_absent["decision_metrics_json"] = json.dumps(dm)
        res = score_mod.score_case(c_absent, pair)
        self.assertFalse(res["structural_valid"])
        self.assertIn("missing_field", {d["category"] for d in res["diagnostics"]})

        # Explicit null is structurally legal (though a reference mismatch if reference is True).
        dm_null = json.loads(cand["decision_metrics_json"])
        dm_null[0]["secondary"]["meets_limit"] = None
        c_null = copy.deepcopy(cand)
        c_null["decision_metrics_json"] = json.dumps(dm_null)
        res_null = score_mod.score_case(c_null, pair)
        self.assertTrue(res_null["structural_valid"])
        self.assertIn("secondary_meets_limit_mismatch", {d["category"] for d in res_null["diagnostics"]})

    def test_invalid_status_operator_and_comparison_status(self) -> None:
        pair, cand = _make_pair()

        dm = json.loads(cand["decision_metrics_json"])
        dm[0]["primary"]["status"] = "settled_ish"
        dm[0]["secondary"]["operator"] = "<"
        c_bad = copy.deepcopy(cand)
        c_bad["decision_metrics_json"] = json.dumps(dm)
        c_bad["comparisons_json"] = json.dumps([
            {
                "status": "completed",
                "comparison_id": "ab-test_1",
                "arms": ["a", "b"],
                "varied": ["copy"],
                "held_fixed": ["audience"],
                "finding": "Test.",
            }
        ])
        res = score_mod.score_case(c_bad, pair)
        cats = {d["category"] for d in res["diagnostics"]}
        self.assertFalse(res["structural_valid"])
        self.assertIn("invalid_status", cats)
        self.assertIn("invalid_secondary_operator", cats)
        self.assertIn("invalid_comparison_status", cats)

    def test_string_and_numeric_pretending_to_be_boolean(self) -> None:
        pair, cand = _make_pair()
        for fake_bool in ("true", "false", 1, 0):
            dm = json.loads(cand["decision_metrics_json"])
            dm[0]["secondary"]["meets_limit"] = fake_bool
            c_bad = copy.deepcopy(cand)
            c_bad["decision_metrics_json"] = json.dumps(dm)
            res = score_mod.score_case(c_bad, pair)
            self.assertFalse(res["structural_valid"], msg=f"Failed to reject {fake_bool!r}")
            self.assertIn("invalid_boolean_type", {d["category"] for d in res["diagnostics"]})

    def test_null_versus_zero_strict_distinction(self) -> None:
        # Reference has measured secondary.value = 0.0; candidate provides null -> MUST mismatch.
        pair, cand = _make_pair()
        dm = json.loads(cand["decision_metrics_json"])
        dm[0]["secondary"]["value"] = None
        c_null = copy.deepcopy(cand)
        c_null["decision_metrics_json"] = json.dumps(dm)
        res = score_mod.score_case(c_null, pair)
        self.assertEqual(res["decision_metrics"]["counters"]["secondary_value_correct"], 0)
        self.assertIn("secondary_value_mismatch", {d["category"] for d in res["diagnostics"]})

    def test_empty_arrays_and_null_creative_variant_for_new_concept(self) -> None:
        new_concept = [
            {
                "ad_variant_id": None,
                "element": "new creative brief",
                "proposed_change": "Create a new opening scene highlighting the product demo.",
                "reference": "Derived from campaign brief",
            }
        ]
        pair, cand = _make_pair(allocs=[], unalloc="100", creatives=new_concept, comps=[])
        res = score_mod.score_case(cand, pair)
        self.assertTrue(res["structural_valid"])
        self.assertTrue(res["unallocated_budget"]["budget_balanced"])
        self.assertTrue(res["creative_recommendations"]["structural_valid"])
        self.assertEqual(res["creative_recommendations"]["matched_by_variant"], 1)

    def test_invalid_monetary_values_and_non_finite_numbers(self) -> None:
        pair, cand = _make_pair()

        # Zero funded placement must be rejected
        c_zero = copy.deepcopy(cand)
        c_zero["allocations_json"] = json.dumps([
            {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 0}
        ])
        res_zero = score_mod.score_case(c_zero, pair)
        self.assertFalse(res_zero["structural_valid"])
        self.assertIn("invalid_monetary_value", {d["category"] for d in res_zero["diagnostics"]})

        # Negative allocation and negative unallocated
        c_neg = copy.deepcopy(cand)
        c_neg["allocations_json"] = json.dumps([
            {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": -10}
        ])
        c_neg["unallocated_budget_usd"] = "-5"
        res_neg = score_mod.score_case(c_neg, pair)
        self.assertFalse(res_neg["structural_valid"])
        self.assertFalse(res_neg["unallocated_budget"]["structural_valid"])

        # Non-finite JSON numbers (NaN / Infinity)
        c_nan = copy.deepcopy(cand)
        c_nan["allocations_json"] = '[{"ad_variant_id":"ad_1","scope":{"scope_id":"scope_1"},"allocation_usd":NaN}]'
        c_nan["unallocated_budget_usd"] = "Infinity"
        res_nan = score_mod.score_case(c_nan, pair)
        self.assertFalse(res_nan["structural_valid"])
        self.assertFalse(res_nan["unallocated_budget"]["structural_valid"])

    def test_split_json_parser_rejects_nan_infinity_and_neg_infinity(self) -> None:
        # [FIX-2 / Phase 1 Review] Independent regression tests ensuring sample JSON
        # parsing rejects NaN, Infinity, and -Infinity with SampleValidationError
        # containing file, case_id, and column context.
        for constant in ("NaN", "Infinity", "-Infinity"):
            raw = f'[{{"ad_variant_id":"ad_1","scope":{{"scope_id":"scope_1"}},"allocation_usd":{constant}}}]'
            with self.assertRaises(split_mod.SampleValidationError) as ctx:
                split_mod.parse_json_array_of_objects(
                    raw,
                    file_name="sample_output.csv",
                    case_id="case_test_nf",
                    column="allocations_json",
                )
            msg = str(ctx.exception)
            self.assertIn("sample_output.csv", msg)
            self.assertIn("case_test_nf", msg)
            self.assertIn("allocations_json", msg)
            self.assertIn(constant, msg)

    def test_unhashable_malformed_types_produce_diagnostics_without_typeerror(self) -> None:
        # [FIX-2.1 / Phase 1 Review] Unhashable lists/dicts in status, operator,
        # ad_variant_id, and arms must emit structural diagnostics, never TypeError.
        pair, cand = _make_pair()
        cand["creative_recommendations_json"] = json.dumps([
            {"ad_variant_id": [], "element": "hook", "proposed_change": "Edit hook."}
        ])
        cand["comparisons_json"] = json.dumps([
            {
                "status": [],
                "comparison_id": "ab-test_1",
                "arms": [[]],
                "varied": {},
                "held_fixed": ["audience"],
                "finding": "Test.",
            }
        ])
        dm = json.loads(cand["decision_metrics_json"])
        dm[0]["primary"]["status"] = []
        dm[0]["secondary"]["status"] = {"bad": 1}
        dm[0]["secondary"]["operator"] = []
        cand["decision_metrics_json"] = json.dumps(dm)

        res = score_mod.score_case(cand, pair)
        cats = {d["category"] for d in res["diagnostics"]}
        self.assertFalse(res["structural_valid"])
        self.assertIn("invalid_status", cats)
        self.assertIn("invalid_secondary_operator", cats)
        self.assertIn("invalid_comparison_status", cats)
        self.assertIn("invalid_field", cats)
        # Ensure output remains JSON-serializable.
        json.dumps(res)

    def test_exact_monetary_precision_and_cent_level_policy(self) -> None:
        # [FIX-2.3 / Phase 1 Review] 55, 55.0, and 55.00 must be equivalent;
        # 55.001 and 55.0000000000000001 must fail cent-level monetary validation.
        pair, cand = _make_pair(
            budget="100",
            allocs=[{"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 55}],
            unalloc="45",
        )
        for eq_raw in ("55", "55.0", "55.00"):
            c_eq = copy.deepcopy(cand)
            c_eq["allocations_json"] = (
                f'[{{"ad_variant_id":"ad_1","scope":{{"scope_id":"scope_1"}},"allocation_usd":{eq_raw}}}]'
            )
            c_eq["unallocated_budget_usd"] = "45.00"
            r_eq = score_mod.score_case(c_eq, pair)
            self.assertTrue(r_eq["structural_valid"], msg=f"Failed for {eq_raw}")
            self.assertTrue(r_eq["allocations"]["exact_match"], msg=f"Not exact for {eq_raw}")
            self.assertTrue(r_eq["unallocated_budget"]["budget_balanced"])

        for subcent_raw in ("55.001", "55.0000000000000001"):
            c_sub = copy.deepcopy(cand)
            c_sub["allocations_json"] = (
                f'[{{"ad_variant_id":"ad_1","scope":{{"scope_id":"scope_1"}},"allocation_usd":{subcent_raw}}}]'
            )
            r_sub = score_mod.score_case(c_sub, pair)
            self.assertFalse(r_sub["structural_valid"], msg=f"Silently accepted {subcent_raw}")
            self.assertFalse(r_sub["allocations"]["exact_match"], msg=f"False exact match for {subcent_raw}")
            self.assertIn("invalid_monetary_value", {d["category"] for d in r_sub["diagnostics"]})
            # Diagnostics with Decimal values must serialize cleanly with json.dumps.
            json.dumps(r_sub)

        # Sub-cent unallocated_budget_usd must also be rejected.
        c_un = copy.deepcopy(cand)
        c_un["unallocated_budget_usd"] = "45.001"
        r_un = score_mod.score_case(c_un, pair)
        self.assertFalse(r_un["unallocated_budget"]["structural_valid"])
        self.assertIn("invalid_monetary_value", {d["category"] for d in r_un["diagnostics"]})

        # Non-monetary measurements (e.g., 3.333) are NOT restricted to currency cents.
        pair_nm, cand_nm = _make_pair()
        dm_nm = json.loads(cand_nm["decision_metrics_json"])
        dm_nm[0]["primary"]["value"] = 3.333
        cand_nm["decision_metrics_json"] = json.dumps(dm_nm)
        pair_nm2 = split_mod.SamplePair(
            case_id=pair_nm.case_id,
            request=pair_nm.request,
            worked_output={**pair_nm.worked_output, "decision_metrics_json": json.dumps(dm_nm)},
            parsed_json={**pair_nm.parsed_json, "decision_metrics_json": dm_nm},
        )
        r_nm = score_mod.score_case(cand_nm, pair_nm2)
        self.assertTrue(r_nm["structural_valid"])
        self.assertEqual(r_nm["decision_metrics"]["counters"]["primary_value_correct"], 1)


if __name__ == "__main__":
    unittest.main()
