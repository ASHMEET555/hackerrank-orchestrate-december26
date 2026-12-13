"""Phase 3 tests for `policy/metrics.py`: exact arithmetic, operators, pooling, and edge cases."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(CODE_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from context.case import EvidenceStore
from policy.metrics import (
    MetricValidationError,
    compute_primary_from_operands,
    compute_secondary_from_operands,
    evaluate_secondary_limit,
    fraction_to_worked_decimal,
    reconstruct_performance,
)
from policy.snapshots import SnapshotIntegrityError, select_snapshots
from test_phase2_load import _minimal_jpeg_bytes, build_synthetic_dataset


def _build_arithmetic_scenario(root: Path) -> Path:
    """Synthetic scenario 2: multiple objectives on one campaign, unequal denominators, equal spends, zeros."""
    scopes = [
        ("sc_cpo", "c_cpo", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
        ("sc_nv", "c_nv", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
        ("sc_nv_noval", "c_nv_noval", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
        ("sc_max", "c_max", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
    ]
    ads = [
        ("ad_pool", "campaign_01", "Pool Ad", "Go", "media/m/p.jpg", "campaign", "BrandM"),
        ("ad_zero", "campaign_01", "Zero Ad", "Go", "media/m/p.jpg", "campaign", "BrandM"),
        ("ad_free", "campaign_01", "Free Ad", "Go", "media/m/p.jpg", "campaign", "BrandM"),
        ("ad_partial", "campaign_01", "Partial Ad", "Go", "media/m/p.jpg", "campaign", "BrandM"),
    ]
    deliveries = [
        # Two EQUAL-SPEND deliveries ($100 + $100 = $200) on same placement with UNEQUAL secondary denominators (32/400=8% vs 32/320=10% -> pooled 64/720=8.89%, NOT 9.00%)
        ("d_p1", "sc_cpo", "2026-06-05", 1000, 50, 60, None, 100.0, "ad_pool"),
        ("d_p2", "sc_cpo", "2026-06-06", 1000, 50, 60, None, 100.0, "ad_pool"),
        # Zero outcomes on CPO (unavailable) + 0/25 secondary (0.00%, passes <= 10%)
        ("d_z_cpo", "sc_cpo", "2026-06-06", 500, 20, 25, None, 75.0, "ad_zero"),
        # Zero spend with positive outcomes ($0 / 10 = $0.00 confirmed) + zero denominator (unavailable)
        ("d_free_cpo", "sc_cpo", "2026-06-06", 500, 20, 25, None, 0.0, "ad_free"),
        # Partial-window outcome definition -> partial_window status, no confirmed numeric
        ("d_part_cpo", "sc_cpo", "2026-06-06", 500, 20, 25, None, 50.0, "ad_partial"),
        # Net value case with zero outcomes -> negative net value (-$75.00) is valid & confirmed!
        ("d_z_nv", "sc_nv", "2026-06-06", 500, 20, 25, None, 75.0, "ad_zero"),
        # Net value case with missing outcome_value_usd -> unavailable (never defaults to 0!)
        ("d_nv_missing", "sc_nv_noval", "2026-06-06", 500, 20, 25, None, 75.0, "ad_pool"),
        # Max confirmed outcomes case with zero outcomes -> confirmed 0!
        ("d_z_max", "sc_max", "2026-06-06", 500, 20, 25, None, 75.0, "ad_zero"),
    ]
    outcomes = [
        # Multiple revisions on d_p1 (spend must NOT multiply across revisions!)
        ("o_p1_r1", "d_p1", "order", "outcome", 99, "2026-06-07", None, None),
        ("o_p1_r2", "d_p1", "order", "outcome", 10, "2026-06-09", None, None),
        ("o_p2_r1", "d_p2", "order", "outcome", 15, "2026-06-09", None, None),
        ("o_z_cpo", "d_z_cpo", "order", "outcome", 0, "2026-06-09", None, None),
        ("o_free_cpo", "d_free_cpo", "order", "outcome", 10, "2026-06-09", None, None),
        ("o_part_cpo", "d_part_cpo", "order", "outcome", 4, "2026-06-09", None, "Partial export covers first six hours only."),
        ("o_z_nv", "d_z_nv", "order", "outcome", 0, "2026-06-09", None, None),
        ("o_nv_missing", "d_nv_missing", "order", "outcome", 12, "2026-06-09", None, None),
        ("o_z_max", "d_z_max", "order", "outcome", 0, "2026-06-09", None, None),
    ]
    secondaries = [
        ("s_p1", "d_p1", "ret_rate", 32, 400, 7, "2026-06-09", None),
        ("s_p2", "d_p2", "ret_rate", 32, 320, 7, "2026-06-09", None),
        ("s_z_cpo", "d_z_cpo", "ret_rate", 0, 25, 7, "2026-06-09", None),
        ("s_free_cpo", "d_free_cpo", "ret_rate", 0, 0, 7, "2026-06-09", None),
        ("s_part_cpo", "d_part_cpo", "ret_rate", None, 20, 7, "2026-06-09", "2026-06-15"),
        # Same campaign, different operator `>=` on c_nv (80/100 = 80.00% >= 80% -> True)
        ("s_z_nv", "d_z_nv", "qual_share", 80, 100, 7, "2026-06-09", None),
        ("s_nv_missing", "d_nv_missing", "qual_share", 79, 100, 7, "2026-06-09", None),
        ("s_z_max", "d_z_max", "ret_rate", 0, 10, 7, "2026-06-09", None),
    ]
    return build_synthetic_dataset(
        root,
        scored_rows=[
            ["c_cpo", "campaign_01", "CPO test.", "2026-06-10", "2026-06-12", "200", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "9"],
            ["c_nv", "campaign_01", "NV test.", "2026-06-10", "2026-06-12", "200", "net_value", "order", "15", "", "qual_share", ">=", "80"],
            ["c_nv_noval", "campaign_01", "NV missing unit val.", "2026-06-10", "2026-06-12", "200", "net_value", "order", "", "", "qual_share", ">=", "80"],
            ["c_max", "campaign_01", "Max outcomes test.", "2026-06-10", "2026-06-12", "200", "max_confirmed_outcomes", "order", "", "", "ret_rate", "<=", "9"],
        ],
        sample_rows=[],
        briefs={"m.md": "# M\n`campaign_01`\n"},
        scopes=scopes,
        ads=ads,
        deliveries=deliveries,
        outcomes=outcomes,
        secondaries=secondaries,
        ad_limits=[],
        ab_tests=[],
        video_segments=[],
        media_files={"media/m/p.jpg": _minimal_jpeg_bytes()},
    )


class TestPhase3Metrics(unittest.TestCase):
    """Tests for exact Fraction/Decimal arithmetic, rounding boundaries, and invalid inputs."""

    def test_exact_ties_to_even_and_unrounded_boundary_limit_comparisons(self) -> None:
        # Worked ties-to-even checks (independent calculations)
        self.assertEqual(fraction_to_worked_decimal(Fraction(82, 16)), Decimal("5.12"))
        self.assertEqual(fraction_to_worked_decimal(Fraction(79, 8)), Decimal("9.88"))
        self.assertEqual(fraction_to_worked_decimal(Fraction(100, 32)), Decimal("3.12"))

        # Inclusive equality for BOTH <= and >=
        self.assertIs(evaluate_secondary_limit(Fraction(10, 1), operator="<=", limit_pct=Decimal("10"), status="confirmed"), True)
        self.assertIs(evaluate_secondary_limit(Fraction(10, 1), operator=">=", limit_pct=Decimal("10"), status="confirmed"), True)

        # Boundary where 2-decimal display rounding hides the true side of the limit!
        # 1000 / 9999 * 100 = 10.0010001...% -> rounds to 10.00%, yet unrounded > 10% -> `<= 10` is FALSE!
        slightly_above = compute_secondary_from_operands(
            metric_name="m", operator="<=", limit_pct=Decimal("10"),
            numerator=1000, denominator=9999, window_days=7, source_status="confirmed",
            selected_report_ids=("s1",), selected_reported_dates=(), settles_on_dates=(),
            window_resolution_evidence=(), delivery_count=1, settled_delivery_count=1,
            pending_delivery_count=0, unavailable_delivery_count=0, rejected_report_ids=(),
            base_reasons=(), context="boundary_above",
        )
        self.assertEqual(slightly_above.formatted_value, Decimal("10.00"))
        self.assertIs(slightly_above.meets_limit, False)

        # 9999 / 100000 * 100 = 9.999% -> rounds to 10.00%, yet unrounded < 10% -> `>= 10` is FALSE and `<= 10` is TRUE!
        slightly_below_ge = compute_secondary_from_operands(
            metric_name="m", operator=">=", limit_pct=Decimal("10"),
            numerator=9999, denominator=100000, window_days=7, source_status="confirmed",
            selected_report_ids=("s2",), selected_reported_dates=(), settles_on_dates=(),
            window_resolution_evidence=(), delivery_count=1, settled_delivery_count=1,
            pending_delivery_count=0, unavailable_delivery_count=0, rejected_report_ids=(),
            base_reasons=(), context="boundary_below_ge",
        )
        self.assertEqual(slightly_below_ge.formatted_value, Decimal("10.00"))
        self.assertIs(slightly_below_ge.meets_limit, False)

        slightly_below_le = compute_secondary_from_operands(
            metric_name="m", operator="<=", limit_pct=Decimal("10"),
            numerator=9999, denominator=100000, window_days=7, source_status="confirmed",
            selected_report_ids=("s2",), selected_reported_dates=(), settles_on_dates=(),
            window_resolution_evidence=(), delivery_count=1, settled_delivery_count=1,
            pending_delivery_count=0, unavailable_delivery_count=0, rejected_report_ids=(),
            base_reasons=(), context="boundary_below_le",
        )
        self.assertIs(slightly_below_le.meets_limit, True)

    def test_objectives_pooling_unequal_denominators_equal_spends_and_edge_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arithmetic_scenario(Path(td) / "arith")
            store = EvidenceStore(ds)

            # 1. CPO case
            cpo = reconstruct_performance(store.get_case("c_cpo"))
            # Equal spends ($100 + $100 = $200) NOT deduplicated & NOT multiplied by revisions; outcomes 10+15=25 -> $8.00
            pl_pool = cpo.get_placement("ad_pool", "sc_cpo")
            self.assertEqual(pl_pool.total_spend_usd, Decimal("200.0"))
            self.assertEqual(pl_pool.primary.qualifying_outcomes, 25)
            self.assertEqual(pl_pool.primary.formatted_value, Decimal("8.00"))
            # Unequal denominators: (32+32)/(400+320) = 64/720 = 8.89% (NOT naive mean (8%+10%)/2 = 9.00%!)
            self.assertEqual(pl_pool.secondary.numerator, 64)
            self.assertEqual(pl_pool.secondary.denominator, 720)
            self.assertEqual(pl_pool.secondary.formatted_value, Decimal("8.89"))
            self.assertIs(pl_pool.secondary.meets_limit, True)

            # Zero outcomes on CPO -> primary unavailable (count=0 preserved), secondary 0/25 -> 0.00% confirmed True
            pl_zero = cpo.get_placement("ad_zero", "sc_cpo")
            self.assertEqual(pl_zero.primary.status, "unavailable")
            self.assertEqual(pl_zero.primary.qualifying_outcomes, 0)
            self.assertIsNone(pl_zero.primary.formatted_value)
            self.assertEqual(pl_zero.secondary.status, "confirmed")
            self.assertEqual(pl_zero.secondary.formatted_value, Decimal("0.00"))
            self.assertIs(pl_zero.secondary.meets_limit, True)

            # Zero spend with positive outcomes -> $0.00 confirmed; zero secondary denominator -> unavailable, None
            pl_free = cpo.get_placement("ad_free", "sc_cpo")
            self.assertEqual(pl_free.primary.status, "confirmed")
            self.assertEqual(pl_free.primary.formatted_value, Decimal("0.00"))
            self.assertEqual(pl_free.secondary.status, "unavailable")
            self.assertEqual(pl_free.secondary.denominator, 0)
            self.assertIsNone(pl_free.secondary.meets_limit)

            # Partial-window outcome -> partial_window status & covered period; pending secondary -> pending & None
            pl_part = cpo.get_placement("ad_partial", "sc_cpo")
            self.assertEqual(pl_part.primary.status, "partial_window")
            self.assertIsNone(pl_part.primary.formatted_value)
            self.assertIsNotNone(pl_part.primary.covered_period)
            self.assertEqual(pl_part.secondary.status, "pending")
            self.assertEqual(pl_part.secondary.denominator, 20)
            self.assertIsNone(pl_part.secondary.meets_limit)

            # 2. Net value with zero outcomes -> negative net value -$75.00 confirmed; >= 80% pass
            nv = reconstruct_performance(store.get_case("c_nv"))
            pl_nv = nv.get_placement("ad_zero", "sc_nv")
            self.assertEqual(pl_nv.primary.status, "confirmed")
            self.assertEqual(pl_nv.primary.formatted_value, Decimal("-75.00"))
            self.assertIs(pl_nv.secondary.meets_limit, True)

            # 3. Net value with missing outcome_value_usd -> unavailable (never defaults to 0!)
            nv_miss = reconstruct_performance(store.get_case("c_nv_noval"))
            pl_nvm = nv_miss.get_placement("ad_pool", "sc_nv_noval")
            self.assertEqual(pl_nvm.primary.status, "unavailable")
            self.assertIsNone(pl_nvm.primary.formatted_value)
            self.assertIn("missing_outcome_value_usd", pl_nvm.primary.reasons)
            self.assertIs(pl_nvm.secondary.meets_limit, False)

            # 4. Max confirmed outcomes with zero outcomes -> confirmed 0!
            mx = reconstruct_performance(store.get_case("c_max"))
            pl_mx = mx.get_placement("ad_zero", "sc_max")
            self.assertEqual(pl_mx.primary.status, "confirmed")
            self.assertEqual(pl_mx.primary.formatted_value, Decimal("0"))
            self.assertEqual(pl_mx.primary.unit, "count")

    def test_rejects_invalid_numeric_types_nonfinite_and_unsupported_operators(self) -> None:
        with self.assertRaises(MetricValidationError):
            evaluate_secondary_limit(Fraction(5, 1), operator="<", limit_pct=Decimal("10"), status="confirmed")
        with self.assertRaises(MetricValidationError):
            compute_primary_from_operands(
                objective="unknown_obj", event="e", spend_usd=Decimal("10"), qualifying_outcomes=5,
                outcome_value_usd=None, incentive_cost_usd=None, source_status="confirmed",
                selected_report_ids=(), selected_reported_dates=(), settles_on_dates=(),
                measurement_definitions=(), covered_period=None, delivery_count=1,
                settled_delivery_count=1, pending_delivery_count=0, unavailable_delivery_count=0,
                rejected_report_ids=(), base_reasons=(), context="bad_obj",
            )
        with self.assertRaises(MetricValidationError):
            compute_primary_from_operands(
                objective="cost_per_outcome", event="e", spend_usd=Decimal("NaN"), qualifying_outcomes=5,
                outcome_value_usd=None, incentive_cost_usd=None, source_status="confirmed",
                selected_report_ids=(), selected_reported_dates=(), settles_on_dates=(),
                measurement_definitions=(), covered_period=None, delivery_count=1,
                settled_delivery_count=1, pending_delivery_count=0, unavailable_delivery_count=0,
                rejected_report_ids=(), base_reasons=(), context="nan_spend",
            )
        with self.assertRaises(MetricValidationError):
            compute_primary_from_operands(
                objective="cost_per_outcome", event="e", spend_usd=Decimal("10"), qualifying_outcomes=True,  # type: ignore[arg-type]
                outcome_value_usd=None, incentive_cost_usd=None, source_status="confirmed",
                selected_report_ids=(), selected_reported_dates=(), settles_on_dates=(),
                measurement_definitions=(), covered_period=None, delivery_count=1,
                settled_delivery_count=1, pending_delivery_count=0, unavailable_delivery_count=0,
                rejected_report_ids=(), base_reasons=(), context="bool_count",
            )
        with self.assertRaises(MetricValidationError):
            compute_secondary_from_operands(
                metric_name="m", operator="<=", limit_pct=Decimal("10"),
                numerator=12, denominator=10, window_days=7, source_status="confirmed",
                selected_report_ids=(), selected_reported_dates=(), settles_on_dates=(),
                window_resolution_evidence=(), delivery_count=1, settled_delivery_count=1,
                pending_delivery_count=0, unavailable_delivery_count=0, rejected_report_ids=(),
                base_reasons=(), context="num_gt_den",
            )

    def test_reconstruct_performance_validates_supplied_snapshot_selection(self) -> None:
        # Regression test (Step 2 Fix #1): reconstruct_performance must reject a supplied
        # snapshot_selection with foreign case_id, missing deliveries, or unverified report IDs.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arithmetic_scenario(Path(td) / "sel_val")
            store = EvidenceStore(ds)
            cv = store.get_case("c_cpo")
            valid_sel = select_snapshots(cv)

            # 1. Foreign case_id + empty deliveries
            foreign_sel = replace(valid_sel, case_id="foreign_case", deliveries=(), by_delivery_id=())
            with self.assertRaises(SnapshotIntegrityError):
                reconstruct_performance(cv, snapshot_selection=foreign_sel)

            # 2. Same case_id but incomplete deliveries
            partial_sel = replace(valid_sel, deliveries=valid_sel.deliveries[:-1])
            with self.assertRaises(SnapshotIntegrityError):
                reconstruct_performance(cv, snapshot_selection=partial_sel)

            # 3. Tampered report ID inside selected_report_ids
            bad_d0 = replace(
                valid_sel.deliveries[0],
                qualifying_outcome=replace(
                    valid_sel.deliveries[0].qualifying_outcome,
                    selected_report_ids=("foreign-report_999",),
                ),
            )
            tampered_sel = replace(valid_sel, deliveries=(bad_d0,) + valid_sel.deliveries[1:])
            with self.assertRaises(SnapshotIntegrityError):
                reconstruct_performance(cv, snapshot_selection=tampered_sel)

    def test_placement_pooling_blocks_incompatible_primary_definitions(self) -> None:
        # Regression test (Step 2 Fix #4): two deliveries in one placement with incompatible
        # primary definitions must NOT sum counts, while preserving spend & member deliveries.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_arithmetic_scenario(Path(td) / "pool_def")
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Full seven-day reconciled cohort.' WHERE report_id = 'o_p1_r2'"
            )
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Provisional open partial window first two hours.' WHERE report_id = 'o_p2_r1'"
            )
            conn.commit()
            conn.close()

            perf = reconstruct_performance(EvidenceStore(ds).get_case("c_cpo"))
            pl = perf.get_placement("ad_pool", "sc_cpo")
            self.assertEqual(pl.total_spend_usd, Decimal("200.0"))
            self.assertEqual(len(pl.member_deliveries), 2)
            self.assertEqual(pl.primary.status, "unavailable")
            self.assertIsNone(pl.primary.formatted_value)
            self.assertTrue(
                any("incompatible_primary_definitions" in r for r in pl.primary.reasons),
                pl.primary.reasons,
            )

            # Harmless wording difference without incompatibility still pools normally.
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Verified paid orders.' WHERE report_id = 'o_p2_r1'"
            )
            conn.commit()
            conn.close()
            perf_ok = reconstruct_performance(EvidenceStore(ds).get_case("c_cpo"))
            pl_ok = perf_ok.get_placement("ad_pool", "sc_cpo")
            self.assertEqual(pl_ok.primary.status, "confirmed")
            self.assertEqual(pl_ok.primary.formatted_value, Decimal("8.00"))


if __name__ == "__main__":
    unittest.main()
