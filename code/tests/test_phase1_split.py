"""Automated tests for Phase 1 sample validation and frozen hold-out splitting."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parents[1] / "evaluation"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import split as split_mod


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def _make_sample_req_row(
    case_id: str,
    campaign_id: str,
    question: str,
    *,
    budget: str = "100",
    objective: str = "cost_per_outcome",
    op: str = "<=",
) -> list[str]:
    return [
        case_id,
        campaign_id,
        question,
        "2026-06-05",
        "2026-06-07",
        budget,
        objective,
        "qualifying_event",
        "",
        "",
        "secondary_rate",
        op,
        "10",
    ]


def _make_sample_out_row(
    case_id: str,
    *,
    alloc_usd: float = 100.0,
    unalloc_usd: str = "0",
    has_creative: bool = False,
    has_comp: bool = False,
) -> list[str]:
    allocs = (
        [{"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": alloc_usd}]
        if alloc_usd > 0
        else []
    )
    dms = [
        {
            "ad_variant_id": "ad_1",
            "scope": {"scope_id": "scope_1"},
            "primary": {"name": "cost_per_outcome", "value": 5.0, "unit": "USD", "status": "confirmed"},
            "secondary": {
                "name": "secondary_rate",
                "value": 4.0,
                "unit": "percent",
                "status": "confirmed",
                "operator": "<=",
                "limit": 10.0,
                "meets_limit": True,
            },
        }
    ]
    creatives = (
        [{"ad_variant_id": "ad_1", "element": "headline", "proposed_change": "Test clearer offer."}]
        if has_creative
        else []
    )
    comps = (
        [
            {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["A", "B"],
                "varied": ["headline"],
                "held_fixed": ["audience"],
                "decision_rule": "Switch if cheaper and rate <= 10%.",
            }
        ]
        if has_comp
        else []
    )
    evs = [{"source_id": case_id, "detail": "Request constraints."}]
    return [
        case_id,
        json.dumps(allocs),
        unalloc_usd,
        json.dumps(dms),
        json.dumps(creatives),
        json.dumps(comps),
        json.dumps(evs),
        "Allocate to ad_1 within cap.",
    ]


def _build_synthetic_fixture(
    tmp_dir: Path,
    req_rows: list[list[str]],
    out_rows: list[list[str]],
) -> tuple[Path, Path, Path]:
    req_csv = tmp_dir / "sample_marketing_requests.csv"
    out_csv = tmp_dir / "sample_output.csv"
    tmpl_csv = tmp_dir / "output.csv"
    _write_csv(req_csv, list(split_mod.EXPECTED_REQUEST_COLUMNS), req_rows)
    _write_csv(out_csv, list(split_mod.EXPECTED_OUTPUT_COLUMNS), out_rows)
    _write_csv(tmpl_csv, list(split_mod.EXPECTED_OUTPUT_COLUMNS), [])
    return req_csv, out_csv, tmpl_csv


class TestPhase1Split(unittest.TestCase):
    """Behavior-based unit tests for grouping, splitting, freezing, and verifying."""

    def test_normalization_and_short_text_boundary(self) -> None:
        # Short texts (< 3 tokens) link ONLY on exact normalized equality.
        linked, reason, sim = split_mod.are_questions_linked("Budget $100", "budget 250")
        self.assertTrue(linked)
        self.assertEqual(reason, "exact_normalized_question")
        self.assertEqual(sim, 1.0)

        linked2, reason2, sim2 = split_mod.are_questions_linked("Budget $100", "Spend $100")
        self.assertFalse(linked2)
        self.assertEqual(reason2, "short_text_non_exact")
        self.assertEqual(sim2, 0.0)

    def test_near_duplicate_trigram_threshold_boundary(self) -> None:
        # Construct two 7-token texts -> 5 trigrams each.
        # Shared 4 trigrams, union 6 -> Jaccard = 4/6 = 0.6667 (< 0.80 -> NOT linked).
        q_a = "alpha beta gamma delta epsilon zeta eta"
        q_b = "alpha beta gamma delta epsilon zeta theta"
        linked_low, _, sim_low = split_mod.are_questions_linked(q_a, q_b, threshold=0.80)
        self.assertAlmostEqual(sim_low, 4 / 6, places=6)
        self.assertFalse(linked_low)

        # Construct two 11-token texts -> 9 trigrams each.
        # Differ only at the final token -> 8 shared trigrams, union 10 -> Jaccard = 8/10 = 0.80 (>= 0.80 -> LINKED).
        q_c = "one two three four five six seven eight nine ten eleven"
        q_d = "one two three four five six seven eight nine ten twelve"
        linked_eq, reason_eq, sim_eq = split_mod.are_questions_linked(q_c, q_d, threshold=0.80)
        self.assertAlmostEqual(sim_eq, 0.80, places=6)
        self.assertTrue(linked_eq)
        self.assertEqual(reason_eq, "near_duplicate_trigram_jaccard")

    def test_transitive_connected_components_prevent_leakage(self) -> None:
        # A and B share campaign_1; B and C share identical normalized question (cross-campaign).
        # Connected components MUST keep A, B, and C in one atomic group.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            shared_q = "Allocate the remaining $150 budget across eligible placements safely."
            reqs = [
                _make_sample_req_row("c1", "camp_1", "Unique prompt for campaign one alpha beta gamma."),
                _make_sample_req_row("c2", "camp_1", shared_q),
                _make_sample_req_row("c3", "camp_2", shared_q.replace("150", "220")),
                _make_sample_req_row("c4", "camp_3", "Completely separate question about video opening timing."),
                _make_sample_req_row("c5", "camp_4", "Another separate question about dealer appointments today."),
            ]
            outs = [_make_sample_out_row(r[0]) for r in reqs]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs, outs)

            manifest = split_mod.build_split_manifest(
                req_csv, out_csv, tmpl_csv,
                seed=42, target_dev=3, target_holdout=2, expected_count=5,
                walkthrough_case_ids=frozenset(),
            )
            self.assertEqual(len(manifest["cross_campaign_links"]), 1)
            dev_set = set(manifest["development_case_ids"])
            hold_set = set(manifest["holdout_case_ids"])
            # {c1, c2, c3} must be entirely on one side.
            self.assertTrue({"c1", "c2", "c3"}.issubset(dev_set) or {"c1", "c2", "c3"}.issubset(hold_set))
            self.assertEqual(manifest["counts"]["case_overlap"], 0)
            self.assertEqual(manifest["counts"]["campaign_overlap"], 0)
            self.assertEqual(manifest["counts"]["duplicate_group_overlap"], 0)

    def test_reproducibility_and_row_order_invariance_with_fingerprint_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reqs = [
                _make_sample_req_row(f"case_{i:02d}", f"camp_{i:02d}", f"Distinct question number {i} for campaign {i} review.")
                for i in range(1, 11)
            ]
            outs = [
                _make_sample_out_row(f"case_{i:02d}", has_creative=(i in (2, 7)), has_comp=(i in (2, 7)))
                for i in range(1, 11)
            ]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs, outs)
            manifest_path = tmp / "split.json"

            m1, d1, wrote1 = split_mod.freeze_split_manifest(
                manifest_path, req_csv, out_csv, tmpl_csv,
                seed=20261213, target_dev=7, target_holdout=3, expected_count=10,
            )
            self.assertTrue(wrote1)

            # Repeated identical freeze produces identical digest and does not rewrite.
            m2, d2, wrote2 = split_mod.freeze_split_manifest(
                manifest_path, req_csv, out_csv, tmpl_csv,
                seed=20261213, target_dev=7, target_holdout=3, expected_count=10,
            )
            self.assertFalse(wrote2)
            self.assertEqual(d1, d2)
            self.assertEqual(m1["development_case_ids"], m2["development_case_ids"])

            # Reorder input CSV rows -> membership MUST stay identical, but raw input
            # SHA-256 fingerprint MUST change so --verify catches raw file drift.
            req_reord, out_reord, tmpl_reord = _build_synthetic_fixture(
                tmp, list(reversed(reqs)), list(reversed(outs))
            )
            m_reord = split_mod.build_split_manifest(
                req_reord, out_reord, tmpl_reord,
                seed=20261213, target_dev=7, target_holdout=3, expected_count=10,
                walkthrough_case_ids=frozenset(),
            )
            self.assertEqual(m1["development_case_ids"], m_reord["development_case_ids"])
            self.assertEqual(m1["holdout_case_ids"], m_reord["holdout_case_ids"])
            self.assertNotEqual(m1["input_sha256"], m_reord["input_sha256"])

            with self.assertRaises(split_mod.SplitFreezeError):
                split_mod.verify_split_manifest(
                    manifest_path, req_reord, out_reord, tmpl_reord,
                    seed=20261213, target_dev=7, target_holdout=3, expected_count=10,
                )

    def test_closest_feasible_split_when_exact_target_impossible(self) -> None:
        # Three groups of size 2 (total 6); target 5/1 is impossible without breaking a group.
        # Nearest feasible split must be 4/2 with zero group splits.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reqs = [
                _make_sample_req_row("a1", "camp_a", "Question alpha one"),
                _make_sample_req_row("a2", "camp_a", "Question alpha two"),
                _make_sample_req_row("b1", "camp_b", "Question beta one"),
                _make_sample_req_row("b2", "camp_b", "Question beta two"),
                _make_sample_req_row("c1", "camp_c", "Question gamma one"),
                _make_sample_req_row("c2", "camp_c", "Question gamma two"),
            ]
            outs = [_make_sample_out_row(r[0]) for r in reqs]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs, outs)

            manifest = split_mod.build_split_manifest(
                req_csv, out_csv, tmpl_csv,
                seed=123, target_dev=5, target_holdout=1, expected_count=6,
                walkthrough_case_ids=frozenset(),
            )
            self.assertEqual(manifest["counts"]["development_samples"], 4)
            self.assertEqual(manifest["counts"]["holdout_samples"], 2)
            self.assertEqual(manifest["counts"]["campaign_overlap"], 0)
            self.assertTrue(any("nearest feasible split 4/2" in lim for lim in manifest["limitations"]))

    def test_reject_duplicate_missing_and_unexpected_case_ids(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Duplicate case_id in requests
            reqs_dup = [
                _make_sample_req_row("c1", "camp_1", "Prompt one"),
                _make_sample_req_row("c1", "camp_1", "Prompt two"),
            ]
            outs_ok = [_make_sample_out_row("c1")]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs_dup, outs_ok)
            with self.assertRaises(split_mod.SampleValidationError):
                split_mod.load_validated_samples(req_csv, out_csv, tmpl_csv, expected_count=None)

            # Missing worked row
            reqs_two = [
                _make_sample_req_row("c1", "camp_1", "Prompt one"),
                _make_sample_req_row("c2", "camp_2", "Prompt two"),
            ]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs_two, outs_ok)
            with self.assertRaises(split_mod.SampleValidationError):
                split_mod.load_validated_samples(req_csv, out_csv, tmpl_csv, expected_count=None)

            # Unexpected worked row
            outs_extra = [_make_sample_out_row("c1"), _make_sample_out_row("c2"), _make_sample_out_row("c_extra")]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs_two, outs_extra)
            with self.assertRaises(split_mod.SampleValidationError):
                split_mod.load_validated_samples(req_csv, out_csv, tmpl_csv, expected_count=None)

    def test_conflict_refusal_and_tampering_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reqs = [
                _make_sample_req_row(f"c{i}", f"camp_{i}", f"Unique request prompt text number {i}.")
                for i in range(1, 9)
            ]
            outs = [_make_sample_out_row(f"c{i}") for i in range(1, 9)]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs, outs)
            manifest_path = tmp / "split.json"

            split_mod.freeze_split_manifest(
                manifest_path, req_csv, out_csv, tmpl_csv,
                seed=111, target_dev=6, target_holdout=2, expected_count=8,
            )
            orig_bytes = manifest_path.read_bytes()

            # Conflicting seed freeze MUST fail without overwriting the existing manifest.
            with self.assertRaises(split_mod.SplitFreezeError):
                split_mod.freeze_split_manifest(
                    manifest_path, req_csv, out_csv, tmpl_csv,
                    seed=999, target_dev=6, target_holdout=2, expected_count=8,
                )
            self.assertEqual(manifest_path.read_bytes(), orig_bytes)

            # Verify does not modify the frozen manifest.
            _, _ = split_mod.verify_split_manifest(
                manifest_path, req_csv, out_csv, tmpl_csv,
                seed=111, target_dev=6, target_holdout=2, expected_count=8,
            )
            self.assertEqual(manifest_path.read_bytes(), orig_bytes)

            # Manipulating membership inside split.json MUST fail verification.
            tampered = json.loads(orig_bytes.decode("utf-8"))
            moved = tampered["development_case_ids"].pop()
            tampered["holdout_case_ids"].append(moved)
            tampered["holdout_case_ids"].sort()
            manifest_path.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")

            with self.assertRaises(split_mod.SplitFreezeError):
                split_mod.verify_split_manifest(
                    manifest_path, req_csv, out_csv, tmpl_csv,
                    seed=111, target_dev=6, target_holdout=2, expected_count=8,
                )

    def test_real_frozen_manifest_integrity(self) -> None:
        repo = split_mod.resolve_repo_root()
        manifest_path = repo / "code" / "evaluation" / "split.json"
        dataset_dir = repo / "dataset"
        before_bytes = manifest_path.read_bytes()

        manifest, digest = split_mod.verify_split_manifest(
            manifest_path,
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
            seed=split_mod.DEFAULT_SEED,
        )
        self.assertEqual(manifest_path.read_bytes(), before_bytes)
        self.assertEqual(manifest["counts"]["total_samples"], 37)
        self.assertEqual(manifest["counts"]["development_samples"], 27)
        self.assertEqual(manifest["counts"]["holdout_samples"], 10)
        self.assertEqual(manifest["counts"]["case_overlap"], 0)
        self.assertEqual(manifest["counts"]["campaign_overlap"], 0)
        self.assertEqual(manifest["counts"]["duplicate_group_overlap"], 0)
        self.assertEqual(len(digest), 64)

    def test_unicode_normalization_preserves_scripts_and_rejects_empty_linking(self) -> None:
        # [FIX-1 / Phase 1 Review] Regression tests verifying non-ASCII scripts are
        # preserved (never collapsed to "") and punctuation-only inputs never link.
        jp_a = "日本語の広告予算配分 100"
        jp_b = "別のキャンペーン質問 200"
        jp_a2 = "日本語の広告予算配分 350"
        self.assertNotEqual(split_mod.normalize_question(jp_a)[0], "")
        self.assertNotEqual(split_mod.normalize_question(jp_b)[0], "")
        self.assertFalse(split_mod.are_questions_linked(jp_a, jp_b)[0])
        self.assertTrue(split_mod.are_questions_linked(jp_a, jp_a2)[0])

        hi_a = "पंचवटी नाशिक अमूल पार्लर 150"
        hi_b = "पुणे फ्लिपकार्ट ऑर्डर 150"
        hi_a2 = "पंचवटी, नाशिक अमूल पार्लर 200"
        norm_hi_a, tok_hi_a = split_mod.normalize_question(hi_a)
        self.assertIn("नाशिक", tok_hi_a)
        self.assertIn("पार्लर", tok_hi_a)
        self.assertNotEqual(norm_hi_a, "")
        self.assertFalse(split_mod.are_questions_linked(hi_a, hi_b)[0])
        self.assertTrue(split_mod.are_questions_linked(hi_a, hi_a2)[0])

        acc_a = "Café résumé niño 50"
        acc_b = "Été hôtel façade 50"
        acc_a2 = "CAFÉ RÉSUMÉ NIÑO 99"
        self.assertNotEqual(split_mod.normalize_question(acc_a)[0], "")
        self.assertFalse(split_mod.are_questions_linked(acc_a, acc_b)[0])
        self.assertTrue(split_mod.are_questions_linked(acc_a, acc_a2)[0])

        mix_a = "Stripe prueba enlace pago 100"
        mix_b = "Stripe test payment link 100"
        mix_a2 = "Stripe prueba enlace pago $250"
        self.assertFalse(split_mod.are_questions_linked(mix_a, mix_b)[0])
        self.assertTrue(split_mod.are_questions_linked(mix_a, mix_a2)[0])

        # Punctuation-only inputs produce empty tokens and MUST NOT link.
        linked_punc, reason_punc, sim_punc = split_mod.are_questions_linked("!!! ??? ---", "... ;;;")
        self.assertFalse(linked_punc)
        self.assertEqual(reason_punc, "empty_normalized_question")
        self.assertEqual(sim_punc, 0.0)

    def test_malformed_manifest_structures_raise_split_freeze_error(self) -> None:
        # [FIX-3 / Phase 1 Review] Regression tests verifying [], null, scalars,
        # and malformed input_sha256 raise controlled SplitFreezeError (never AttributeError).
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reqs = [_make_sample_req_row("c1", "camp_1", "Allocate $100 safely.")]
            outs = [_make_sample_out_row("c1")]
            req_csv, out_csv, tmpl_csv = _build_synthetic_fixture(tmp, reqs, outs)
            manifest_path = tmp / "split.json"

            bad_payloads = [
                "[]",
                "null",
                "42",
                '"scalar_string"',
                "true",
                json.dumps({"input_sha256": []}),
                json.dumps({"input_sha256": None}),
                json.dumps({"input_sha256": "not-a-dict"}),
                json.dumps({"input_sha256": {"sample_output.csv": 12345}}),
                json.dumps({"input_sha256": {}, "development_case_ids": "bad", "holdout_case_ids": []}),
            ]
            for payload in bad_payloads:
                manifest_path.write_text(payload, encoding="utf-8")
                with self.assertRaises(split_mod.SplitFreezeError, msg=f"verify failed for {payload}"):
                    split_mod.verify_split_manifest(
                        manifest_path, req_csv, out_csv, tmpl_csv, expected_count=1
                    )
                with self.assertRaises(split_mod.SplitFreezeError, msg=f"load failed for {payload}"):
                    split_mod.load_frozen_split(manifest_path)


if __name__ == "__main__":
    unittest.main()
