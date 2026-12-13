"""Phase 3 tests for `policy/snapshots.py`: cutoffs, revisions, conflicts, windows, and lineage."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(CODE_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from context.case import EvidenceStore
from policy.metrics import reconstruct_performance
from policy.snapshots import SnapshotIntegrityError, select_snapshots
from test_phase2_load import _minimal_jpeg_bytes, build_synthetic_dataset


def _build_snapshot_scenario(root: Path, *, reverse_rows: bool = False) -> Path:
    """Synthetic scenario 1: exercises cutoffs, favorable/pending revisions, conflicts, windows, funnel."""
    scopes = [
        ("sc_1", "c_snap", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 500.0),
        ("sc_empty", "c_snap", "US", "Austin", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0),
    ]
    ads = [
        ("ad_fav", "campaign_01", "Copy A", "Buy", "media/b/p.jpg", "campaign", "BrandS"),
        ("ad_pend", "campaign_01", "Copy B", "Buy", "media/b/p.jpg", "campaign", "BrandS"),
        ("ad_tie", "campaign_01", "Copy C", "Buy", "media/b/p.jpg", "campaign", "BrandS"),
        ("ad_dup", "campaign_01", "Copy D", "Buy", "media/b/p.jpg", "campaign", "BrandS"),
        ("ad_win", "campaign_01", "Copy E", "Buy", "media/b/p.jpg", "campaign", "BrandS"),
    ]
    deliveries = [
        # d_fav: earlier higher favorable count (ID r_999) vs later lower count ON cutoff (ID r_001) + late higher (as_of+1) + misleading funnel!
        ("d_fav", "sc_1", "2026-06-05", 2000, 300, 320, None, 100.0, "ad_fav"),
        # d_pend: earlier settled count (10) superseded by newer visible pending replacement (None)
        ("d_pend", "sc_1", "2026-06-06", 1500, 120, 130, None, 80.0, "ad_pend"),
        # d_tie: conflicting same-date latest revisions (count=12 vs count=15 on 2026-06-10)
        ("d_tie", "sc_1", "2026-06-06", 1200, 90, 95, None, 60.0, "ad_tie"),
        # d_dup: equivalent same-date duplicate reports (count=8 twice on 2026-06-10)
        ("d_dup", "sc_1", "2026-06-07", 1100, 80, 85, None, 40.0, "ad_dup"),
        # d_win: two distinct secondary windows (3d and 7d) + off-metric secondary
        ("d_win", "sc_1", "2026-06-07", 1000, 70, 75, None, 50.0, "ad_win"),
        # d_late_parent: hidden delivery 1 day after cutoff with an earlier child report
        ("d_late_parent", "sc_1", "2026-06-11", 900, 50, 55, None, 99.0, "ad_fav"),
    ]
    outcomes = [
        # ID order intentionally reversed relative to date: r_999 is earlier & more favorable (25), r_001 is ON cutoff (10)
        ("out_999_early_fav", "d_fav", "order", "outcome", 25, "2026-06-07", None, None),
        ("out_001_latest_on", "d_fav", "order", "outcome", 10, "2026-06-10", None, "Reconciled count."),
        ("out_002_late", "d_fav", "order", "outcome", 50, "2026-06-11", None, None),
        # Misleading high funnel count on d_fav (must NEVER substitute for qualifying outcome)
        ("fun_001", "d_fav", "app_install", "funnel", 400, "2026-06-10", None, None),
        # Newer pending replacement on d_pend (settled 10 -> pending None with passed settles_on!)
        ("out_p1_settled", "d_pend", "order", "outcome", 10, "2026-06-07", None, None),
        ("out_p2_pending", "d_pend", "order", "outcome", None, "2026-06-09", "2026-06-09", None),
        # Same-date conflicting tie on d_tie
        ("out_t1", "d_tie", "order", "outcome", 12, "2026-06-10", None, None),
        ("out_t2", "d_tie", "order", "outcome", 15, "2026-06-10", None, None),
        # Same-date equivalent duplicates on d_dup
        ("out_d1", "d_dup", "order", "outcome", 8, "2026-06-10", None, "Final count."),
        ("out_d2", "d_dup", "order", "outcome", 8, "2026-06-10", None, "Final count."),
        # Confirmed outcome on d_win
        ("out_w1", "d_win", "order", "outcome", 5, "2026-06-10", None, None),
        # Hidden parent's child report (must remain excluded)
        ("out_hidden_child", "d_late_parent", "order", "outcome", 77, "2026-06-09", None, None),
    ]
    secondaries = [
        # d_fav: on-cutoff settled secondary + late better secondary + off-metric secondary
        ("sec_f1_on", "d_fav", "return_rate", 4, 40, 7, "2026-06-10", None),
        ("sec_f2_late", "d_fav", "return_rate", 0, 40, 7, "2026-06-11", None),
        ("sec_f_off", "d_fav", "other_rate", 1, 40, 7, "2026-06-10", None),
        # d_pend: settled -> newer pending replacement (mirrors case_189 pattern)
        ("sec_p1_settled", "d_pend", "return_rate", 2, 20, 7, "2026-06-07", None),
        ("sec_p2_pending", "d_pend", "return_rate", None, 20, 7, "2026-06-10", "2026-06-14"),
        # d_tie: same-date conflicting secondary
        ("sec_t1", "d_tie", "return_rate", 1, 20, 7, "2026-06-10", None),
        ("sec_t2", "d_tie", "return_rate", 3, 20, 7, "2026-06-10", None),
        # d_dup: same-date equivalent duplicate secondaries
        ("sec_d1", "d_dup", "return_rate", 2, 25, 7, "2026-06-10", None),
        ("sec_d2", "d_dup", "return_rate", 2, 25, 7, "2026-06-10", None),
        # d_win: two distinct windows (3d and 7d) for generic metric name `return_rate` -> ambiguous!
        ("sec_w_3d", "d_win", "return_rate", 1, 20, 3, "2026-06-10", None),
        ("sec_w_7d", "d_win", "return_rate", 2, 20, 7, "2026-06-10", None),
    ]
    if reverse_rows:
        deliveries = list(reversed(deliveries))
        outcomes = list(reversed(outcomes))
        secondaries = list(reversed(secondaries))

    return build_synthetic_dataset(
        root,
        scored_rows=[
            ["c_snap", "campaign_01", "Snapshot revision check.", "2026-06-10", "2026-06-12", "200", "cost_per_outcome", "order", "", "", "return_rate", "<=", "10"],
        ],
        sample_rows=[],
        briefs={"s1.md": "# S1\n`campaign_01`\n"},
        scopes=scopes,
        ads=ads,
        deliveries=deliveries,
        outcomes=outcomes,
        secondaries=secondaries,
        ad_limits=[],
        ab_tests=[],
        video_segments=[],
        media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
    )


class TestPhase3Snapshots(unittest.TestCase):
    """Tests for revision selection, conflicts, windows, funnel isolation, and permutation invariance."""

    def test_revision_selection_conflicts_duplicates_windows_and_order_invariance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds_fwd = _build_snapshot_scenario(Path(td) / "fwd", reverse_rows=False)
            ds_rev = _build_snapshot_scenario(Path(td) / "rev", reverse_rows=True)

            cv_fwd = EvidenceStore(ds_fwd).get_case("c_snap")
            cv_rev = EvidenceStore(ds_rev).get_case("c_snap")
            sel_fwd = select_snapshots(cv_fwd)
            sel_rev = select_snapshots(cv_rev)
            # Permutation and repeated-call invariance
            self.assertEqual(sel_fwd, sel_rev)
            self.assertEqual(sel_fwd, select_snapshots(cv_fwd))

            # Hidden parent delivery excluded; empty scope preserved
            self.assertEqual(sel_fwd.empty_scope_ids, ("sc_empty",))
            self.assertNotIn("d_late_parent", [d.delivery_id for d in sel_fwd.deliveries])

            # 1. Later less-favorable revision ON cutoff wins over earlier favorable higher-ID row; funnel kept separate
            d_fav = sel_fwd.get_delivery("d_fav")
            self.assertEqual(d_fav.qualifying_outcome.settlement_status, "confirmed")
            self.assertEqual(d_fav.qualifying_outcome.selected_report_ids, ("out_001_latest_on",))
            self.assertEqual(d_fav.qualifying_outcome.selected_count, 10)
            self.assertEqual([r.report_id for r in d_fav.qualifying_outcome.rejected_alternatives], ["out_999_early_fav"])
            self.assertEqual(d_fav.funnel_outcomes[0].event, "app_install")
            self.assertEqual(d_fav.funnel_outcomes[0].selected_count, 400)
            self.assertEqual([r.report_id for r in d_fav.excluded_off_metric_secondaries], ["sec_f_off"])

            # 2. Newer pending replacement stays pending (never falls back to settled; passed settles_on gives no count)
            d_pend = sel_fwd.get_delivery("d_pend")
            self.assertEqual(d_pend.qualifying_outcome.settlement_status, "pending")
            self.assertIsNone(d_pend.qualifying_outcome.selected_count)
            self.assertIn("expected_settlement_date_passed_without_count", d_pend.qualifying_outcome.reasons)
            self.assertIn("newer_pending_superseded_earlier_settled", d_pend.qualifying_outcome.reasons)
            self.assertEqual(d_pend.selected_secondary.settlement_status, "pending")
            self.assertIsNone(d_pend.selected_secondary.selected_numerator)
            self.assertEqual(d_pend.selected_secondary.selected_denominator, 20)

            # 3. Same-date conflicting tie exposes conflict and withholds affected values
            d_tie = sel_fwd.get_delivery("d_tie")
            self.assertTrue(d_tie.qualifying_outcome.has_conflict)
            self.assertEqual(d_tie.qualifying_outcome.settlement_status, "conflict")
            self.assertIsNone(d_tie.qualifying_outcome.selected_count)
            self.assertTrue(d_tie.selected_secondary.has_conflict)
            self.assertEqual(d_tie.selected_secondary.settlement_status, "conflict")

            # 4. Equivalent same-date duplicates coalesce with ALL report IDs retained
            d_dup = sel_fwd.get_delivery("d_dup")
            self.assertEqual(d_dup.qualifying_outcome.settlement_status, "confirmed")
            self.assertEqual(d_dup.qualifying_outcome.selected_report_ids, ("out_d1", "out_d2"))
            self.assertEqual(d_dup.qualifying_outcome.selected_count, 8)
            self.assertEqual(d_dup.selected_secondary.selected_report_ids, ("sec_d1", "sec_d2"))

            # 5. Distinct windows with generic metric name expose ambiguity (NO longest-window default!)
            d_win = sel_fwd.get_delivery("d_win")
            self.assertTrue(d_win.has_secondary_window_ambiguity)
            self.assertIsNone(d_win.selected_secondary)
            self.assertEqual([w.window_days for w in d_win.secondary_window_series], [3, 7])

    def test_explicit_window_metric_name_resolves_multi_window_with_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_snapshot_scenario(Path(td) / "named_win")
            # Rename requested metric to `seven_day_return_rate` in CSV and DB -> 7d resolves unambiguously!
            csv_path = ds / "marketing_requests.csv"
            csv_path.write_text(
                csv_path.read_text(encoding="utf-8").replace("return_rate", "seven_day_return_rate"),
                encoding="utf-8",
            )
            conn = sqlite3.connect(ds / "secondary_reports.sqlite")
            conn.execute("UPDATE secondary_reports SET metric = 'seven_day_return_rate' WHERE metric = 'return_rate'")
            conn.commit()
            conn.close()

            sel = select_snapshots(EvidenceStore(ds).get_case("c_snap"))
            d_win = sel.get_delivery("d_win")
            self.assertFalse(d_win.has_secondary_window_ambiguity)
            self.assertEqual(d_win.selected_secondary.window_days, 7)
            self.assertEqual(d_win.secondary_window_resolution_evidence, "metric_name_explicit_window:seven_day_return_rate=7d")
            self.assertEqual([r.report_id for r in d_win.rejected_secondary_windows], ["sec_w_3d"])

    def test_future_record_mutation_leaves_all_historical_results_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_snapshot_scenario(Path(td) / "future_inv")
            before_perf = reconstruct_performance(EvidenceStore(ds).get_case("c_snap"))

            # Insert future settled rows AFTER cutoff (2026-06-12 > 2026-06-10)
            conn_o = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn_o.execute(
                "INSERT INTO outcome_reports VALUES (?,?,?,?,?,?,?,?)",
                ("out_p3_future_settled", "d_pend", "order", "outcome", 42, "2026-06-12", None, None),
            )
            conn_o.commit()
            conn_o.close()

            conn_s = sqlite3.connect(ds / "secondary_reports.sqlite")
            conn_s.execute(
                "INSERT INTO secondary_reports VALUES (?,?,?,?,?,?,?,?)",
                ("sec_p3_future_settled", "d_pend", "return_rate", 1, 20, 7, "2026-06-12", None),
            )
            conn_s.commit()
            conn_s.close()

            after_perf = reconstruct_performance(EvidenceStore(ds).get_case("c_snap"))
            self.assertEqual(before_perf, after_perf)

    def test_conflicting_definitions_with_identical_count_withhold_result(self) -> None:
        # Regression test (Step 2 Fix #2): same-date reports with identical counts but
        # incompatible definitions ("full cohort" vs "partial window first two hours")
        # must conflict and withhold the count while preserving both reports.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_snapshot_scenario(Path(td) / "def_conflict")
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Full cohort reconciled.' WHERE report_id = 'out_d1'"
            )
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Partial window first two hours.' WHERE report_id = 'out_d2'"
            )
            conn.commit()
            conn.close()

            sel = select_snapshots(EvidenceStore(ds).get_case("c_snap"))
            d_dup = sel.get_delivery("d_dup")
            self.assertTrue(d_dup.qualifying_outcome.has_conflict)
            self.assertEqual(d_dup.qualifying_outcome.settlement_status, "conflict")
            self.assertIsNone(d_dup.qualifying_outcome.selected_count)
            self.assertEqual([s.report_id for s in d_dup.qualifying_outcome.conflicting_snapshots], ["out_d1", "out_d2"])

            # Positive control: harmless wording variation without incompatibility still coalesces.
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "UPDATE outcome_reports SET measurement_definition = 'Paid orders verified.' WHERE report_id = 'out_d2'"
            )
            conn.commit()
            conn.close()
            sel_ok = select_snapshots(EvidenceStore(ds).get_case("c_snap"))
            d_dup_ok = sel_ok.get_delivery("d_dup")
            self.assertFalse(d_dup_ok.qualifying_outcome.has_conflict)
            self.assertEqual(d_dup_ok.qualifying_outcome.settlement_status, "confirmed")
            self.assertEqual(d_dup_ok.qualifying_outcome.selected_count, 8)

    def test_single_shorter_window_for_named_horizon_stays_partial_with_undecided_limit(self) -> None:
        # Regression test (Step 2 Fix #3): a 7-day metric with ONLY a single 3-day report
        # must NOT become a confirmed 7-day result; preserve it separately as partial_window
        # with meets_limit=None.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_snapshot_scenario(Path(td) / "short_win")
            csv_path = ds / "marketing_requests.csv"
            csv_path.write_text(
                csv_path.read_text(encoding="utf-8").replace("return_rate", "seven_day_return_rate"),
                encoding="utf-8",
            )
            conn = sqlite3.connect(ds / "secondary_reports.sqlite")
            conn.execute("UPDATE secondary_reports SET metric = 'seven_day_return_rate' WHERE metric = 'return_rate'")
            # Delete the 7-day report on d_win so ONLY the single 3-day report remains!
            conn.execute("DELETE FROM secondary_reports WHERE report_id = 'sec_w_7d'")
            conn.commit()
            conn.close()

            cv = EvidenceStore(ds).get_case("c_snap")
            sel = select_snapshots(cv)
            d_win = sel.get_delivery("d_win")
            self.assertIsNone(d_win.selected_secondary)
            self.assertIsNotNone(d_win.shorter_window_observation)
            self.assertEqual(d_win.shorter_window_observation.window_days, 3)

            perf = reconstruct_performance(cv, snapshot_selection=sel)
            dp_win = perf.get_delivery("d_win")
            self.assertEqual(dp_win.secondary.status, "partial_window")
            self.assertEqual(dp_win.secondary.window_days, 3)
            self.assertEqual(dp_win.secondary.numerator, 1)
            self.assertEqual(dp_win.secondary.denominator, 20)
            self.assertIsNone(dp_win.secondary.meets_limit)
            self.assertIsNone(dp_win.secondary.formatted_value)


if __name__ == "__main__":
    unittest.main()
