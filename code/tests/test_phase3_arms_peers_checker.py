"""Phase 3 tests for `policy/arms.py`, `policy/peers.py`, and `evaluation/check_metrics.py`."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(CODE_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from context.case import ComparisonArmBundle, EvidenceStore
from evaluation import check_metrics as cm_mod
from policy.arms import reconstruct_arms
from policy.metrics import MetricValidationError, reconstruct_performance
from policy.peers import PeerIntegrityError, assess_peers
from test_phase2_load import _minimal_jpeg_bytes, build_synthetic_dataset


def _build_arms_and_peers_scenario(root: Path) -> Path:
    """Synthetic scenario 3: split arm, cross-scope arm, unassigned distractor, missing arm, and peers."""
    scopes = [
        ("sc_main", "c_ap", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
        ("sc_refill", "c_ap", "US", "Seattle", "broad", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 0, 200.0),
        ("sc_empty", "c_ap", "US", "Denver", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0),
        # Comparable peer scope (exact targeting match to sc_main)
        ("sc_p_match", None, "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
        # Incompatible audience peer scope (different region & audience)
        ("sc_p_diff_aud", None, "UK", "London", "teens", "Facebook", "feed", "mobile", "iOS", "en-GB", "13-17", None, None),
        # Peer scope with missing secondary report
        ("sc_p_no_sec", None, "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
        # Foreign campaign peer (must stay excluded from c_ap)
        ("sc_p_foreign", None, "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
    ]
    ads = [
        ("ad_ctrl", "campaign_01", "Control copy", "Buy", "media/ap/p.jpg", "campaign", "BrandAP"),
        ("ad_trt", "campaign_01", "Treatment copy", "Buy", "media/ap/p.jpg", "campaign", "BrandAP"),
        ("ad_peer_1", "campaign_01", "Rival 1 copy", "Shop", "media/ap/p.jpg", "peer", "Rival1"),
        ("ad_peer_2", "campaign_01", "Rival 2 copy", "Shop", "media/ap/p.jpg", "peer", "Rival2"),
        ("ad_peer_3", "campaign_01", "Rival 3 copy", "Shop", "media/ap/p.jpg", "peer", "Rival3"),
        ("ad_peer_other", "campaign_02", "Foreign rival", "Shop", "media/ap/p.jpg", "peer", "OtherRival"),
    ]
    deliveries = [
        # Split arm comparison ab_split (arm_01: d_ctrl; arm_02: d_t1 + d_t2 same scope/ad)
        ("d_ctrl", "sc_main", "2026-06-05", 1000, 50, 60, None, 100.0, "ad_ctrl"),
        ("d_t1", "sc_main", "2026-06-05", 600, 30, 35, None, 60.0, "ad_trt"),
        ("d_t2", "sc_main", "2026-06-05", 400, 20, 25, None, 40.0, "ad_trt"),
        # Unassigned distractor on the SAME ad_trt & sc_main! Must NOT leak into ab_split!
        ("d_unassigned", "sc_main", "2026-06-06", 500, 25, 30, None, 250.0, "ad_trt"),
        # Refill delivery in sc_refill (ineligible) for cross-scope comparison ab_cross
        ("d_refill", "sc_refill", "2026-06-05", 400, 20, 25, None, 40.0, "ad_trt"),
        # Pending member delivery for incomplete-coverage comparison ab_inc
        ("d_pend_arm", "sc_main", "2026-06-07", 500, 20, 25, None, 50.0, "ad_trt"),
        # Peer deliveries
        ("dp_match", "sc_p_match", "2026-06-04", 1000, 40, 50, None, 80.0, "ad_peer_1"),
        ("dp_diff_aud", "sc_p_diff_aud", "2026-06-04", 1000, 40, 50, None, 80.0, "ad_peer_2"),
        ("dp_no_sec", "sc_p_no_sec", "2026-06-04", 1000, 40, 50, None, 80.0, "ad_peer_3"),
        ("dp_foreign", "sc_p_foreign", "2026-06-04", 1000, 40, 50, None, 80.0, "ad_peer_other"),
    ]
    outcomes = [
        ("o_ctrl", "d_ctrl", "order", "outcome", 10, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("o_t1", "d_t1", "order", "outcome", 10, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("o_t2", "d_t2", "order", "outcome", 15, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("o_unas", "d_unassigned", "order", "outcome", 1, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("o_refill", "d_refill", "order", "outcome", 20, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("o_pend_arm", "d_pend_arm", "order", "outcome", None, "2026-06-08", "2026-06-14", None),
        # Peer outcomes (dp_match shares exact event, definition, AND 48-hour primary period!)
        ("op_match", "dp_match", "order", "outcome", 16, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("op_diff", "dp_diff_aud", "order", "outcome", 16, "2026-06-08", None, "Fulfilled first order within 48 hours."),
        ("op_nosec", "dp_no_sec", "other_ev", "outcome", 16, "2026-06-08", None, "Different peer goal."),
        ("op_foreign", "dp_foreign", "order", "outcome", 16, "2026-06-08", None, "Fulfilled first order within 48 hours."),
    ]
    secondaries = [
        ("s_ctrl", "d_ctrl", "ret_rate", 8, 100, 7, "2026-06-09", None),
        ("s_t1", "d_t1", "ret_rate", 4, 50, 7, "2026-06-09", None),
        ("s_t2", "d_t2", "ret_rate", 1, 50, 7, "2026-06-09", None),
        ("s_unas", "d_unassigned", "ret_rate", 50, 100, 7, "2026-06-09", None),
        ("s_refill", "d_refill", "ret_rate", 1, 50, 7, "2026-06-09", None),
        ("s_pend_arm", "d_pend_arm", "ret_rate", 2, 50, 7, "2026-06-09", None),
        # Peer secondaries: dp_match has exact 7d window; dp_diff_aud has incompatible 14d window; dp_no_sec has NONE!
        ("sp_match", "dp_match", "ret_rate", 4, 80, 7, "2026-06-09", None),
        ("sp_diff", "dp_diff_aud", "ret_rate", 4, 80, 14, "2026-06-09", None),
        ("sp_foreign", "dp_foreign", "ret_rate", 4, 80, 7, "2026-06-09", None),
    ]
    ab_tests = [
        # 1. Clean compatible split arm (arm_02 = d_t1 + d_t2, spend 60+40=100, q=10+15=25 -> $4.00; sec=5/100=5.00%)
        ("ab_split", "arm_01", "d_ctrl", "Randomized disjoint roster.", "Incumbent", "Audience & budget", "2026-06-09"),
        ("ab_split", "arm_02", "d_t1", "Randomized disjoint roster batch 1.", "Edit", "Audience & budget", "2026-06-09"),
        ("ab_split", "arm_02", "d_t2", "Randomized disjoint roster batch 2.", "Edit", "Audience & budget", "2026-06-09"),
        # 2. Cross-scope comparison (arm_02 spans sc_main + sc_refill -> pooling withheld!)
        ("ab_cross", "arm_01", "d_ctrl", "Main control.", "Incumbent", "Copy", "2026-06-09"),
        ("ab_cross", "arm_02", "d_t1", "Batch 1.", "Edit", "Copy", "2026-06-09"),
        ("ab_cross", "arm_02", "d_refill", "Refill in different scope.", "Edit", "Copy", "2026-06-09"),
        # 3. Missing arm comparison (only arm_01 visible)
        ("ab_one_arm", "arm_01", "d_ctrl", "Only control visible.", "Incumbent", "None", "2026-06-09"),
        # 4. Incomplete-coverage split arm (d_t1 settled + d_pend_arm pending -> arm primary MUST be pending!)
        ("ab_inc_cov", "arm_01", "d_ctrl", "Control.", "Incumbent", "Copy", "2026-06-09"),
        ("ab_inc_cov", "arm_02", "d_t1", "Batch 1.", "Edit", "Copy", "2026-06-09"),
        ("ab_inc_cov", "arm_02", "d_pend_arm", "Batch 2 pending.", "Edit", "Copy", "2026-06-09"),
    ]
    return build_synthetic_dataset(
        root,
        scored_rows=[
            ["c_ap", "campaign_01", "Arms and peers scenario.", "2026-06-10", "2026-06-12", "300", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
        ],
        sample_rows=[],
        briefs={"ap.md": "# AP\n`campaign_01`\n", "other.md": "# O\n`campaign_02`\n"},
        scopes=scopes,
        ads=ads,
        deliveries=deliveries,
        outcomes=outcomes,
        secondaries=secondaries,
        ad_limits=[],
        ab_tests=ab_tests,
        video_segments=[],
        media_files={"media/ap/p.jpg": _minimal_jpeg_bytes()},
    )


class TestPhase3ArmsPeersChecker(unittest.TestCase):
    """Tests for A/B arm reconstruction, peer comparability, and independent checker mutations."""

    def test_split_arm_cross_scope_distractor_incomplete_coverage_and_design_issues(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arms_and_peers_scenario(Path(td) / "ap")
            cv = EvidenceStore(ds).get_case("c_ap")
            perf = reconstruct_performance(cv)
            arms_rep = reconstruct_arms(cv, performance=perf)

            # Empty scope and ineligible placement preserved in performance report
            self.assertEqual([e.scope_id for e in perf.empty_scopes], ["sc_empty"])
            self.assertFalse(perf.get_placement("ad_trt", "sc_refill").scope_eligible)

            # 1. Compatible split arm pools raw operands & excludes unassigned same-ad distractor (d_unassigned)
            c_split = arms_rep.get_comparison("ab_split")
            self.assertTrue(c_split.design_complete)
            self.assertIn("d_unassigned", c_split.unassigned_same_ad_or_scope_deliveries)
            arm2 = c_split.arms[1]
            self.assertEqual(arm2.delivery_ids, ("d_t1", "d_t2"))
            self.assertEqual(arm2.total_assigned_spend_usd, Decimal("100.0"))
            self.assertTrue(arm2.pooling_supported)
            self.assertEqual(arm2.primary.qualifying_outcomes, 25)
            self.assertEqual(arm2.primary.formatted_value, Decimal("4.00"))
            self.assertEqual(arm2.secondary.formatted_value, Decimal("5.00"))
            self.assertTrue(c_split.directional_summary.available)
            self.assertEqual(c_split.directional_summary.direction, "lower")
            self.assertEqual(c_split.directional_summary.formatted_delta, Decimal("-6.00"))

            # 2. Cross-scope arm preserves members & exact spend, but withholds pooling!
            c_cross = arms_rep.get_comparison("ab_cross")
            self.assertTrue(c_cross.spans_multiple_scopes)
            cross_arm2 = c_cross.arms[1]
            self.assertFalse(cross_arm2.pooling_supported)
            self.assertIn("arm_spans_multiple_scopes", cross_arm2.pooling_reasons)
            self.assertEqual(cross_arm2.total_assigned_spend_usd, Decimal("100.0"))
            self.assertEqual(cross_arm2.primary.status, "unavailable")
            self.assertFalse(c_cross.directional_summary.available)

            # 3. Missing arm comparison flagged incomplete
            c_one = arms_rep.get_comparison("ab_one_arm")
            self.assertFalse(c_one.design_complete)
            self.assertIn("incomplete_arm_count:1", c_one.design_issues)

            # 4. Incomplete-coverage arm stays pending (never divides full $110 spend by subset 10 outcomes!)
            c_inc = arms_rep.get_comparison("ab_inc_cov")
            inc_arm2 = c_inc.arms[1]
            self.assertEqual(inc_arm2.total_assigned_spend_usd, Decimal("110.0"))
            self.assertEqual(inc_arm2.primary.status, "pending")
            self.assertIsNone(inc_arm2.primary.formatted_value)
            # Secondary IS settled on both members (4/50 + 2/50 = 6/100 = 6.00%) -> separate coverage!
            self.assertEqual(inc_arm2.secondary.status, "confirmed")
            self.assertEqual(inc_arm2.secondary.formatted_value, Decimal("6.00"))

            # 5. Duplicate assignment inside arm detected explicitly without doubling spend
            dup_comp = replace(
                c_split_raw := next(c for c in cv.comparisons if c.comparison_id == "ab_split"),
                arms=(
                    c_split_raw.arms[0],
                    ComparisonArmBundle(
                        arm_id="arm_02",
                        assignments=c_split_raw.arms[1].assignments + (c_split_raw.arms[1].assignments[0],),
                        delivery_ids=c_split_raw.arms[1].delivery_ids,
                    ),
                ),
            )
            cv_dup = replace(cv, comparisons=(dup_comp,))
            dup_res = reconstruct_arms(cv_dup, performance=perf).get_comparison("ab_split")
            self.assertFalse(dup_res.design_complete)
            self.assertTrue(any("duplicate_assignments" in i for i in dup_res.design_issues))
            self.assertEqual(dup_res.arms[1].total_assigned_spend_usd, Decimal("100.0"))

    def test_peers_isolation_comparability_dimensions_and_foreign_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arms_and_peers_scenario(Path(td) / "peers")
            cv = EvidenceStore(ds).get_case("c_ap")
            perf = reconstruct_performance(cv)
            peers_rep = assess_peers(cv, performance=perf)

            # Foreign campaign peer dp_foreign excluded; 3 campaign peers present
            peer_ids = [p.delivery_id for p in peers_rep.peers]
            self.assertEqual(sorted(peer_ids), ["dp_diff_aud", "dp_match", "dp_no_sec"])
            self.assertEqual(peers_rep.peers_missing_secondary_count, 1)

            by_pid = {p.delivery_id: p for p in peers_rep.peers}
            # 1. Comparable peer vs sc_main: both primary & secondary comparable
            cmp_match = next(c for c in by_pid["dp_match"].context_comparisons if c.client_scope_id == "sc_main")
            self.assertTrue(cmp_match.primary_benchmark_comparable)
            self.assertTrue(cmp_match.secondary_benchmark_comparable)

            # 2. Incompatible audience + incompatible window peer (14d vs 7d) -> NOT comparable, creative inspiration kept!
            cmp_diff = next(c for c in by_pid["dp_diff_aud"].context_comparisons if c.client_scope_id == "sc_main")
            self.assertFalse(cmp_diff.primary_benchmark_comparable)
            self.assertFalse(cmp_diff.secondary_benchmark_comparable)
            self.assertTrue(cmp_diff.creative_inspiration_available)
            dim_map = {d.dimension: d for d in cmp_diff.dimensions}
            self.assertEqual(dim_map["audience"].status, "mismatched")
            self.assertEqual(dim_map["measurement_window"].status, "mismatched")

            # 3. Missing peer secondary + mismatched goal event -> secondary unavailable & non-comparable
            p_nosec = by_pid["dp_no_sec"]
            self.assertTrue(p_nosec.missing_secondary_report)
            self.assertEqual(p_nosec.secondary_for_request_metric.status, "unavailable")
            self.assertIsNone(p_nosec.secondary_for_request_metric.meets_limit)
            self.assertTrue(p_nosec.creative_inspiration_available)

            # 4. Injecting a foreign campaign peer into CaseEvidence raises PeerIntegrityError
            bad_peer = replace(cv.peer_deliveries[0], ad=replace(cv.peer_deliveries[0].ad, campaign_id="campaign_02"))
            with self.assertRaises(PeerIntegrityError):
                assess_peers(replace(cv, peer_deliveries=(bad_peer,)), performance=perf)

    def test_checker_real_data_gates_and_five_in_memory_mutations(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        ds_dir = repo_root / "dataset"
        manifest = repo_root / "code" / "evaluation" / "split.json"

        # CLI must refuse invalid / holdout split
        with self.assertRaises(SystemExit) as cm_err:
            cm_mod.main(["--split", "holdout"])
        self.assertNotEqual(cm_err.exception.code, 0)

        # Clean positive control + all 12 targeted mutations (5 client/arm + 7 peer) must pass!
        mut_report = cm_mod.run_mutation_controls(ds_dir, manifest, seed=20261213)
        self.assertTrue(mut_report["all_passed"], mut_report)
        self.assertEqual(len(mut_report["controls"]), 13)

    def test_reconstruct_arms_and_assess_peers_validate_supplied_performance(self) -> None:
        # Regression test (Steps 3-4 Fix #1): both reconstruct_arms and assess_peers must
        # reject foreign headers, omitted deliveries, swapped source IDs, and tampered values,
        # while clean cached performance matches fresh reconstruction.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arms_and_peers_scenario(Path(td) / "perf_val")
            cv = EvidenceStore(ds).get_case("c_ap")
            clean_perf = reconstruct_performance(cv)

            self.assertEqual(reconstruct_arms(cv, performance=clean_perf), reconstruct_arms(cv))
            self.assertEqual(assess_peers(cv, performance=clean_perf), assess_peers(cv))

            bad_cases = [
                replace(clean_perf, case_id="foreign_case"),
                replace(clean_perf, deliveries=clean_perf.deliveries[:-1]),
                replace(clean_perf, total_client_spend_usd=Decimal("999999")),
                replace(
                    clean_perf,
                    deliveries=(
                        replace(
                            clean_perf.deliveries[0],
                            supporting_source_ids=("swapped-foreign-id",),
                        ),
                    )
                    + clean_perf.deliveries[1:],
                ),
            ]
            for bad_perf in bad_cases:
                with self.assertRaises(MetricValidationError):
                    reconstruct_arms(cv, performance=bad_perf)
                with self.assertRaises(MetricValidationError):
                    assess_peers(cv, performance=bad_perf)

    def test_peer_selection_matches_client_definition_conflict_and_horizon_rules(self) -> None:
        # Regression test (Steps 3-4 Fix #2): peer outcome selection rejects contradictory
        # same-date full/partial definitions, and peer secondary selection rejects a 3d
        # observation for a 7d named metric while preserving it as partial_window (meets_limit=None).
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arms_and_peers_scenario(Path(td) / "peer_rules")
            csv_path = ds / "marketing_requests.csv"
            csv_path.write_text(
                csv_path.read_text(encoding="utf-8").replace("ret_rate", "seven_day_ret_rate"),
                encoding="utf-8",
            )
            conn_o = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn_o.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Full cohort reconciled.' WHERE report_id = 'op_match'"
            )
            conn_o.execute(
                "INSERT INTO outcome_reports VALUES (?,?,?,?,?,?,?,?)",
                ("op_match_dup", "dp_match", "order", "outcome", 16, "2026-06-08", None, "Partial window first two hours."),
            )
            conn_o.commit()
            conn_o.close()

            conn_s = sqlite3.connect(ds / "secondary_reports.sqlite")
            conn_s.execute("UPDATE secondary_reports SET metric = 'seven_day_ret_rate' WHERE metric = 'ret_rate'")
            # Make dp_match have ONLY a 3-day observation for a 7-day requested metric
            conn_s.execute("UPDATE secondary_reports SET window_days = 3 WHERE report_id = 'sp_match'")
            conn_s.commit()
            conn_s.close()

            cv = EvidenceStore(ds).get_case("c_ap")
            peers_rep = assess_peers(cv)
            p_match = next(p for p in peers_rep.peers if p.delivery_id == "dp_match")
            self.assertEqual(p_match.primary_for_request_event.status, "unavailable")
            self.assertIsNone(p_match.primary_for_request_event.qualifying_outcomes)
            self.assertEqual(p_match.secondary_for_request_metric.status, "partial_window")
            self.assertEqual(p_match.secondary_for_request_metric.window_days, 3)
            self.assertIsNone(p_match.secondary_for_request_metric.meets_limit)

    def test_primary_benchmark_comparability_requires_own_period_independent_of_secondary(self) -> None:
        # Regression test (Steps 3-4 Fix #3): primary_benchmark_comparable requires its own
        # aligned outcome period (independent of secondary windows), rejects mismatched primary
        # periods, and refuses affirmative comparability when primary period is unknown.
        with tempfile.TemporaryDirectory() as td:
            # Case A: Aligned primary (48 hours) even when peer secondary is missing -> primary=True, secondary=False
            ds_a = _build_arms_and_peers_scenario(Path(td) / "pri_aligned_sec_miss")
            conn_s = sqlite3.connect(ds_a / "secondary_reports.sqlite")
            conn_s.execute("DELETE FROM secondary_reports WHERE report_id = 'sp_match'")
            conn_s.commit()
            conn_s.close()
            peers_a = assess_peers(EvidenceStore(ds_a).get_case("c_ap"))
            p_a = next(p for p in peers_a.peers if p.delivery_id == "dp_match")
            cmp_a = next(c for c in p_a.context_comparisons if c.client_scope_id == "sc_main")
            self.assertTrue(cmp_a.primary_benchmark_comparable)
            self.assertFalse(cmp_a.secondary_benchmark_comparable)
            self.assertEqual(cmp_a.primary_blocking_reasons, ())
            self.assertTrue(len(cmp_a.secondary_blocking_reasons) > 0)

            # Case B: Mismatched primary periods (peer 7-day vs client 48 hours) -> primary=False, secondary=True
            ds_b = _build_arms_and_peers_scenario(Path(td) / "pri_mismatched")
            conn_o = sqlite3.connect(ds_b / "outcome_reports.sqlite")
            conn_o.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Fulfilled first order within 7 days.' WHERE report_id = 'op_match'"
            )
            conn_o.commit()
            conn_o.close()
            peers_b = assess_peers(EvidenceStore(ds_b).get_case("c_ap"))
            p_b = next(p for p in peers_b.peers if p.delivery_id == "dp_match")
            cmp_b = next(c for c in p_b.context_comparisons if c.client_scope_id == "sc_main")
            self.assertFalse(cmp_b.primary_benchmark_comparable)
            self.assertTrue(cmp_b.secondary_benchmark_comparable)
            self.assertTrue(any("primary_measurement_period" in r for r in cmp_b.primary_blocking_reasons))

            # Case C: Unknown primary period (no explicit period in outcome definition, even with 7d secondary!) -> primary=False
            ds_c = _build_arms_and_peers_scenario(Path(td) / "pri_unknown")
            conn_o = sqlite3.connect(ds_c / "outcome_reports.sqlite")
            conn_o.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Fulfilled first order.' WHERE delivery_id IN ('d_ctrl', 'd_t1', 'd_t2', 'dp_match')"
            )
            conn_o.commit()
            conn_o.close()
            peers_c = assess_peers(EvidenceStore(ds_c).get_case("c_ap"))
            p_c = next(p for p in peers_c.peers if p.delivery_id == "dp_match")
            cmp_c = next(c for c in p_c.context_comparisons if c.client_scope_id == "sc_main")
            self.assertFalse(cmp_c.primary_benchmark_comparable)
            self.assertTrue(cmp_c.secondary_benchmark_comparable)
            self.assertIn("primary_measurement_period:unknown_or_missing", cmp_c.primary_blocking_reasons)


if __name__ == "__main__":
    unittest.main()
