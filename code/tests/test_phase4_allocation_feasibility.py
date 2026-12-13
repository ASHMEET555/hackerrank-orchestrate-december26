"""Phase 4 regression fixtures (Rows 9-12) and negative controls: allocation & test feasibility."""

from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(CODE_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from context.case import EvidenceStore
from evaluation import check_options as co_mod
from policy.allocation import AllocationLine, evaluate_options, validate_allocation_plan
from policy.bounds import BoundsValidationError, compute_bounds
from policy.feasibility import FeasibilityValidationError, TestSlotSpec, evaluate_test_slots
from policy.terms import ClauseClaim, TermValidationError, resolve_terms
from test_phase2_load import _minimal_jpeg_bytes, build_synthetic_dataset


class TestPhase4AllocationAndFeasibility(unittest.TestCase):
    """End-to-end synthetic scenarios covering §7 table Rows 9-12 and negative controls."""

    def test_row9_greedy_trap_blocks_exclusive_groups_true_ties_and_preference(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Budget $60:
            # ad_big: indivisible $40 block, hist $40 -> 5 outcomes (yield 0.125/dollar, highest single block!)
            # ad_s1: indivisible $30 block, hist $30 -> 4 outcomes (yield 0.1333/dollar)
            # ad_s2: indivisible $30 block, hist $30 -> 4 outcomes (yield 0.1333/dollar)
            # Exact optimum picks ad_s1 + ad_s2 = $60 -> 8 outcomes (beats ad_big's 5)!
            # Also test mutually exclusive group & explicit tie preference.
            q_txt = (
                "Blocks: ad_big fixed $40, ad_s1 fixed $30, ad_s2 fixed $30. "
                "Exclusive group g1 on ad_x1 ($30) and ad_x2 ($30). Tie pref priority 1 on ad_t2, priority 2 on ad_t1."
            )
            ds = build_synthetic_dataset(
                Path(td) / "row9",
                scored_rows=[
                    ["c_blk", "campaign_01", q_txt, "2026-06-10", "2026-06-12", "60", "max_confirmed_outcomes", "order", "", "", "ret_rate", "<=", "10"],
                    ["c_tie", "campaign_01", q_txt, "2026-06-10", "2026-06-12", "40", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[
                    ("sc_1", "c_blk", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 60.0),
                    ("sc_t1", "c_tie", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 40.0),
                    ("sc_t2", "c_tie", "US", "Seattle", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 40.0),
                ],
                ads=[
                    ("ad_big", "campaign_01", "Big", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_s1", "campaign_01", "S1", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_s2", "campaign_01", "S2", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_t1", "campaign_01", "T1", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_t2", "campaign_01", "T2", "Go", "media/b/p.jpg", "campaign", "B"),
                ],
                deliveries=[
                    ("d_big", "sc_1", "2026-06-05", 1000, 50, 60, None, 40.0, "ad_big"),
                    ("d_s1", "sc_1", "2026-06-05", 1000, 50, 60, None, 30.0, "ad_s1"),
                    ("d_s2", "sc_1", "2026-06-05", 1000, 50, 60, None, 30.0, "ad_s2"),
                    ("d_t1", "sc_t1", "2026-06-05", 1000, 50, 60, None, 40.0, "ad_t1"),
                    ("d_t2", "sc_t2", "2026-06-05", 1000, 50, 60, None, 40.0, "ad_t2"),
                ],
                outcomes=[
                    ("o_big", "d_big", "order", "outcome", 6, "2026-06-08", None, None),  # higher per-$ than s1/s2 (6/40=0.15 > 4/30=0.133) -> GREEDY TRAP!
                    ("o_s1", "d_s1", "order", "outcome", 4, "2026-06-08", None, None),
                    ("o_s2", "d_s2", "order", "outcome", 4, "2026-06-08", None, None),
                    ("o_t1", "d_t1", "order", "outcome", 8, "2026-06-08", None, None),   # exact tie $5/order
                    ("o_t2", "d_t2", "order", "outcome", 8, "2026-06-08", None, None),   # exact tie $5/order
                ],
                secondaries=[
                    ("s_big", "d_big", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_s1", "d_s1", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_s2", "d_s2", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_t1", "d_t1", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_t2", "d_t2", "ret_rate", 1, 20, 7, "2026-06-09", None),
                ],
                ad_limits=[],
                ab_tests=[],
                video_segments=[],
                media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            store = EvidenceStore(ds)
            blk_claims = [
                ClauseClaim("b1", "indivisible_block", "c_blk", "request.question", "ad_big fixed $40", "USD", Decimal("40"), scope_id="sc_1", ad_id="ad_big"),
                ClauseClaim("b2", "indivisible_block", "c_blk", "request.question", "ad_s1 fixed $30", "USD", Decimal("30"), scope_id="sc_1", ad_id="ad_s1"),
                ClauseClaim("b3", "indivisible_block", "c_blk", "request.question", "ad_s2 fixed $30", "USD", Decimal("30"), scope_id="sc_1", ad_id="ad_s2"),
            ]
            # Greedy picks ad_big ($40 -> 6 outcomes); exact solver picks ad_s1 + ad_s2 ($60 -> 8 outcomes)!
            rep_blk = evaluate_options(store.get_case("c_blk"), claims=blk_claims)
            self.assertEqual({a.ad_id: a.allocation_cents for a in rep_blk.allocations}, {"ad_s1": 3000, "ad_s2": 3000})
            self.assertEqual(rep_blk.objective_value_exact, 8)

            # Add mutually exclusive group g1 on ad_s1 & ad_s2 -> now ad_big ($40 -> 6) beats single $30 block (4)!
            ex_claims = blk_claims + [
                ClauseClaim("ex1", "at_most_one_group", "c_blk", "request.question", "Exclusive group g1", "text", "g1", scope_id="sc_1", ad_id="ad_s1"),
                ClauseClaim("ex2", "at_most_one_group", "c_blk", "request.question", "Exclusive group g1", "text", "g1", scope_id="sc_1", ad_id="ad_s2"),
            ]
            rep_ex = evaluate_options(store.get_case("c_blk"), claims=ex_claims)
            self.assertEqual({a.ad_id: a.allocation_cents for a in rep_ex.allocations}, {"ad_big": 4000})

            # Deterministic true tie without preference: picks (sc_t1, ad_t1) and logs tied alternative!
            rep_tie = evaluate_options(store.get_case("c_tie"))
            self.assertEqual({(a.ad_id, a.scope_id): a.allocation_cents for a in rep_tie.allocations}, {("ad_t1", "sc_t1"): 4000})
            self.assertTrue(len(rep_tie.tied_alternatives) >= 1)

            # With explicit tie preference (priority 1 on ad_t2 vs priority 2 on ad_t1): picks (sc_t2, ad_t2)!
            pref_claims = [
                ClauseClaim("p1", "tie_preference", "c_tie", "request.question", "priority 2 on ad_t1", "count", 2, scope_id="sc_t1", ad_id="ad_t1"),
                ClauseClaim("p2", "tie_preference", "c_tie", "request.question", "priority 1 on ad_t2", "count", 1, scope_id="sc_t2", ad_id="ad_t2"),
            ]
            rep_pref = evaluate_options(store.get_case("c_tie"), claims=pref_claims)
            self.assertEqual({(a.ad_id, a.scope_id): a.allocation_cents for a in rep_pref.allocations}, {("ad_t2", "sc_t2"): 4000})

    def test_row10_cap_difference_flips_post_rollout_test_affordability(self) -> None:
        # Row 10: $150 budget, $90 vs $120 cap, $50 test -> $60 vs $30 balance and opposite affordability!
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "row10",
                scored_rows=[
                    ["c_cap90", "campaign_01", "Cap 90.", "2026-06-10", "2026-06-12", "150", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                    ["c_cap120", "campaign_01", "Cap 120.", "2026-06-10", "2026-06-12", "150", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[
                    ("sc_90", "c_cap90", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 90.0),
                    ("sc_120", "c_cap120", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 120.0),
                ],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[
                    ("d_90", "sc_90", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1"),
                    ("d_120", "sc_120", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1"),
                ],
                outcomes=[
                    ("o_90", "d_90", "order", "outcome", 10, "2026-06-08", None, None),
                    ("o_120", "d_120", "order", "outcome", 10, "2026-06-08", None, None),
                ],
                secondaries=[
                    ("s_90", "d_90", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_120", "d_120", "ret_rate", 1, 20, 7, "2026-06-09", None),
                ],
                ad_limits=[],
                ab_tests=[],
                video_segments=[],
                media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            store = EvidenceStore(ds)
            slot_50 = TestSlotSpec(slot_id="t50", arm_names=("ctrl", "trt"), pricing_mode="total", unit_price_cents=5000)

            rep90 = evaluate_options(store.get_case("c_cap90"), test_slots=[slot_50])
            rep120 = evaluate_options(store.get_case("c_cap120"), test_slots=[slot_50])

            self.assertEqual(rep90.unallocated_cents, 6000)
            self.assertIs(rep90.test_feasibility.slots[0].fits_budget, True)
            self.assertEqual(rep90.test_feasibility.slots[0].room_or_shortfall_cents, 1000)

            self.assertEqual(rep120.unallocated_cents, 3000)
            self.assertIs(rep120.test_feasibility.slots[0].fits_budget, False)
            self.assertEqual(rep120.test_feasibility.slots[0].room_or_shortfall_cents, -2000)

    def test_row11_pricing_fee_dedup_and_exact_cent_budget_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "row11",
                scored_rows=[
                    ["c_t", "campaign_01", "Test feasibility.", "2026-06-10", "2026-06-20", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_t", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[],
                ab_tests=[],
                video_segments=[],
                media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_t")

            # Row 11: per_arm ($20*2 + $10 once = $50 exact fit vs $49.99 1c short), total ($50 + $10 = $60), dedup obligation
            s_exact = TestSlotSpec("s_per_arm", ("a", "b"), pricing_mode="per_arm", unit_price_cents=2000, one_time_fees_cents=1000, obligation_signature="sig_shared")
            s_dup = TestSlotSpec("s_per_arm_dup", ("a", "b"), pricing_mode="per_arm", unit_price_cents=2000, one_time_fees_cents=1000, obligation_signature="sig_shared")
            s_total = TestSlotSpec("s_total", ("a", "b"), pricing_mode="total", unit_price_cents=5000, one_time_fees_cents=1000)

            rep_5000 = evaluate_test_slots(cv, 5000, [s_exact, s_dup, s_total])
            self.assertEqual(rep_5000.deduplicated_obligations_collapsed, 1)
            by_id = {v.slot_id: v for v in rep_5000.slots}
            self.assertEqual(by_id["s_per_arm"].estimated_cost_cents, 5000)
            self.assertIs(by_id["s_per_arm"].fits_budget, True)
            self.assertEqual(by_id["s_total"].estimated_cost_cents, 6000)
            self.assertIs(by_id["s_total"].fits_budget, False)

            rep_4999 = evaluate_test_slots(cv, 4999, [s_exact])
            self.assertIs(rep_4999.slots[0].fits_budget, False)
            self.assertEqual(rep_4999.slots[0].room_or_shortfall_cents, -1)

    def test_row12_day_zero_deadlines_and_recipient_supply_vs_speed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "row12",
                scored_rows=[
                    ["c_t", "campaign_01", "Test feasibility.", "2026-06-10", "2026-06-20", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_t", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[],
                ab_tests=[],
                video_segments=[],
                media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_t")

            # Row 12: day-zero start, delivery + review ON deadline vs 1 day late, no result deadline -> None,
            # and insufficient unique recipients despite ample daily speed -> NOT executable!
            # Start 2026-06-10, day_zero_inclusive=True, 3 delivery days -> deliv offset 2d + 3d review = 2026-06-15!
            s_on_dl = TestSlotSpec(
                "s_on", ("a", "b"), pricing_mode="total", unit_price_cents=1000,
                arm_min_recipients=(150, 150), total_available_unique_recipients=400,
                daily_throughput_per_arm=(50, 50), day_zero_inclusive=True,
                review_window_days=3, test_result_deadline=date(2026, 6, 15),
            )
            s_late_dl = TestSlotSpec(
                "s_late", ("a", "b"), pricing_mode="total", unit_price_cents=1000,
                arm_min_recipients=(150, 150), total_available_unique_recipients=400,
                daily_throughput_per_arm=(50, 50), day_zero_inclusive=True,
                review_window_days=3, test_result_deadline=date(2026, 6, 14),
            )
            s_no_dl = TestSlotSpec(
                "s_nodl", ("a", "b"), pricing_mode="total", unit_price_cents=1000,
                arm_min_recipients=(150, 150), total_available_unique_recipients=400,
                daily_throughput_per_arm=(50, 50), day_zero_inclusive=True,
                review_window_days=3, test_result_deadline=None,
            )
            s_no_supply = TestSlotSpec(
                "s_nosup", ("a", "b"), pricing_mode="total", unit_price_cents=1000,
                arm_min_recipients=(150, 150), total_available_unique_recipients=250,  # 300 needed > 250 available!
                daily_throughput_per_arm=(500, 500),  # ample daily speed!
                review_window_days=1, test_result_deadline=date(2026, 6, 20),
            )
            rep_cal = evaluate_test_slots(cv, 5000, [s_on_dl, s_late_dl, s_no_dl, s_no_supply])
            by_c = {v.slot_id: v for v in rep_cal.slots}
            self.assertEqual(by_c["s_on"].estimated_completion_date, date(2026, 6, 15))
            self.assertIs(by_c["s_on"].fits_deadline, True)
            self.assertTrue(by_c["s_on"].executable)

            self.assertIs(by_c["s_late"].fits_deadline, False)
            self.assertFalse(by_c["s_late"].executable)

            # General decision_deadline (2026-06-20) is NEVER used as test_result_deadline!
            self.assertIsNone(by_c["s_nodl"].fits_deadline)
            self.assertTrue(by_c["s_nodl"].executable)

            # Cheap slot with ample speed but insufficient unique recipients is NOT executable!
            self.assertIs(by_c["s_nosup"].fits_budget, True)
            self.assertIs(by_c["s_nosup"].sample_supply_feasible, False)
            self.assertFalse(by_c["s_nosup"].executable)

    def test_negative_controls_and_invalid_oracle_cli_rejected(self) -> None:
        nc = co_mod.run_negative_controls()
        self.assertTrue(nc["all_passed"], nc)
        self.assertEqual(len(nc["controls"]), 7)  # clean positive control + nc1..nc6
        self.assertTrue(nc["controls"]["clean_positive_control"]["caught"])
        cent_rep = co_mod.run_exhaustive_cent_grid_oracle(30, seed=20261214)
        self.assertTrue(cent_rep["passed"], cent_rep)
        self.assertEqual(cent_rep["matched"], 30)
        self.assertNotEqual(co_mod.main(["--oracle", "0", "--skip-real-diag"]), 0)

    def test_step3_1_validates_supplied_terms_and_bounds_against_case(self) -> None:
        """[PHASE4-STEP3-1] Reject tampered budget, cap, objective, claims, and bounds; accept clean cached inputs."""
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "step3_1",
                scored_rows=[
                    ["c_tamper", "campaign_01", "Minimum spend $20.", "2026-06-10", "2026-06-15", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_tamper", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[("lim_1", "sc_1", "ad_1", 60.0, None, "2026-06-10", "2026-06-10", "Cap $60.")],
                ab_tests=[],
                video_segments=[],
                media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_tamper")
            claims = [ClauseClaim("m1", "min_allocation", "c_tamper", "request.question", "Minimum spend $20.", "USD", Decimal("20"), scope_id="sc_1", ad_id="ad_1")]
            clean_terms = resolve_terms(cv, claims=claims)
            clean_bounds = compute_bounds(cv, clean_terms)

            # Positive control: unmodified cached terms & bounds match fresh evaluation identically
            rep_fresh = evaluate_options(cv, claims=claims)
            rep_cached = evaluate_options(cv, terms=clean_terms, bounds=clean_bounds, claims=claims)
            self.assertEqual(rep_cached.option_handle, rep_fresh.option_handle)
            self.assertEqual(rep_cached.allocations, rep_fresh.allocations)

            # Tampered budget_cents
            with self.assertRaises(TermValidationError):
                evaluate_options(cv, terms=replace(clean_terms, budget_cents=999999))
            # Tampered objective
            with self.assertRaises(TermValidationError):
                evaluate_options(cv, terms=replace(clean_terms, objective="net_value"))
            # Tampered placement ad_max_spend_cents
            bad_pt = replace(clean_terms.placements[0], ad_max_spend_cents=999999)
            with self.assertRaises(TermValidationError):
                evaluate_options(cv, terms=replace(clean_terms, placements=(bad_pt,)))
            # Tampered claims (dropped claim when caller passes claims)
            with self.assertRaises(TermValidationError):
                evaluate_options(cv, terms=replace(clean_terms, validated_claims=()), claims=claims)
            # Tampered bounds
            with self.assertRaises(BoundsValidationError):
                evaluate_options(cv, terms=clean_terms, bounds=replace(clean_bounds, placements=()))

    def test_step3_2_unknown_required_timing_not_executable_and_controls(self) -> None:
        """[PHASE4-STEP3-2] Unknown required throughput/supply/deadline is not executable; no-deadline & zero-demand pass."""
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "step3_2",
                scored_rows=[["c_u", "campaign_01", "Test.", "2026-06-10", "2026-06-20", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"]],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_u", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[], ab_tests=[], video_segments=[], media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_u")
            # Confirmed bug reproduction: unknown throughput & supply with explicit deadline -> NOT executable!
            s_unk = TestSlotSpec("s", ("A", "B"), unit_price_cents=100, arm_min_recipients=(10, 10), test_result_deadline=cv.as_of)
            v_unk = evaluate_test_slots(cv, 10000, [s_unk]).slots[0]
            self.assertIsNone(v_unk.delivery_days)
            self.assertIsNone(v_unk.fits_deadline)
            self.assertIsNone(v_unk.sample_feasible)
            self.assertIsNone(v_unk.calendar_feasible)
            self.assertFalse(v_unk.executable)

            # Positive no-deadline control
            s_nodl = TestSlotSpec(
                "s_nodl", ("A", "B"), unit_price_cents=100, arm_min_recipients=(10, 10),
                total_available_unique_recipients=30, daily_throughput_per_arm=(10, 10), test_result_deadline=None,
            )
            v_nodl = evaluate_test_slots(cv, 10000, [s_nodl]).slots[0]
            self.assertIsNone(v_nodl.fits_deadline)
            self.assertIs(v_nodl.calendar_feasible, True)
            self.assertTrue(v_nodl.executable)

            # Positive zero-demand control
            s_zero = TestSlotSpec("s_zero", ("A", "B"), unit_price_cents=100, arm_min_recipients=(0, 0), test_result_deadline=cv.as_of)
            v_zero = evaluate_test_slots(cv, 10000, [s_zero]).slots[0]
            self.assertEqual(v_zero.delivery_days, 0)
            self.assertIs(v_zero.sample_feasible, True)
            self.assertIs(v_zero.fits_deadline, True)
            self.assertTrue(v_zero.executable)

    def test_step3_3_strict_obligation_dedup_and_conflict_rejection(self) -> None:
        """[PHASE4-STEP3-3] Merge only identical obligations; reject conflicting prices/reviews/capacities & duplicate IDs."""
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "step3_3",
                scored_rows=[["c_d", "campaign_01", "Dedup.", "2026-06-10", "2026-06-20", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"]],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_d", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[], ab_tests=[], video_segments=[], media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_d")
            s1 = TestSlotSpec("s_a", ("A", "B"), unit_price_cents=100, arm_min_recipients=(10, 10), total_available_unique_recipients=50, daily_throughput_per_arm=(10, 10), review_window_days=1, obligation_signature="sig_1")
            s1_match = replace(s1, slot_id="s_b")
            ok_rep = evaluate_test_slots(cv, 10000, [s1, s1_match])
            self.assertEqual(ok_rep.deduplicated_obligations_collapsed, 1)
            self.assertEqual(ok_rep.slots[0].deduplicated_slot_ids, ("s_a", "s_b"))

            # Conflicting prices, review_window_days, capacities, or duplicate slot_id -> rejected!
            with self.assertRaises(FeasibilityValidationError):
                evaluate_test_slots(cv, 10000, [s1, replace(s1_match, unit_price_cents=9000)])
            with self.assertRaises(FeasibilityValidationError):
                evaluate_test_slots(cv, 10000, [s1, replace(s1_match, review_window_days=5)])
            with self.assertRaises(FeasibilityValidationError):
                evaluate_test_slots(cv, 10000, [s1, replace(s1_match, total_available_unique_recipients=25)])
            with self.assertRaises(FeasibilityValidationError):
                evaluate_test_slots(cv, 10000, [s1, replace(s1, unit_price_cents=500)])

    def test_step3_4_earliest_start_clamped_to_cutoff_as_of(self) -> None:
        """[PHASE4-STEP3-4] Future-test schedules cannot start before `as_of`; respect past/on-cutoff/future clearance."""
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "step3_4",
                scored_rows=[["c_cal", "campaign_01", "Cal.", "2026-06-10", "2026-06-20", "100", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"]],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_cal", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0)],
                ads=[("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B")],
                deliveries=[("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 50.0, "ad_1")],
                outcomes=[("o_1", "d_1", "order", "outcome", 10, "2026-06-08", None, None)],
                secondaries=[("s_1", "d_1", "ret_rate", 1, 20, 7, "2026-06-09", None)],
                ad_limits=[], ab_tests=[], video_segments=[], media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_cal")
            # Past earliest_start_date = as_of - 10d -> clamped to as_of (2026-06-10) -> completes 2026-06-11 > as_of!
            s_past = TestSlotSpec(
                "s_past", ("A", "B"), unit_price_cents=100, arm_min_recipients=(10, 10),
                total_available_unique_recipients=30, daily_throughput_per_arm=(10, 10),
                earliest_start_date=cv.as_of - timedelta(days=10), test_result_deadline=cv.as_of,
            )
            v_past = evaluate_test_slots(cv, 10000, [s_past]).slots[0]
            self.assertEqual(v_past.start_date, cv.as_of)
            self.assertEqual(v_past.estimated_completion_date, cv.as_of + timedelta(days=1))
            self.assertIs(v_past.fits_deadline, False)
            self.assertFalse(v_past.executable)

            # On-cutoff with day_zero_inclusive=True -> 1 delivery day finishes on as_of!
            s_day0 = replace(s_past, slot_id="s_day0", earliest_start_date=cv.as_of, day_zero_inclusive=True)
            v_day0 = evaluate_test_slots(cv, 10000, [s_day0]).slots[0]
            self.assertEqual(v_day0.estimated_completion_date, cv.as_of)
            self.assertIs(v_day0.fits_deadline, True)
            self.assertTrue(v_day0.executable)

            # Future earliest_start_date = as_of + 3d
            s_fut = replace(s_past, slot_id="s_fut", earliest_start_date=cv.as_of + timedelta(days=3), test_result_deadline=cv.as_of + timedelta(days=4))
            v_fut = evaluate_test_slots(cv, 10000, [s_fut]).slots[0]
            self.assertEqual(v_fut.start_date, cv.as_of + timedelta(days=3))
            self.assertEqual(v_fut.estimated_completion_date, cv.as_of + timedelta(days=4))
            self.assertIs(v_fut.fits_deadline, True)

    def test_step3_6_mandatory_blocked_and_low_search_limit_counterfactuals(self) -> None:
        """[PHASE4-STEP3-6] Reconcile validator against terms, reject nonzero plan on blocked mandatory, and flag truncated counterfactuals."""
        with tempfile.TemporaryDirectory() as td:
            ds = build_synthetic_dataset(
                Path(td) / "step3_6",
                scored_rows=[
                    ["c_opt", "campaign_01", "ad_1 mandatory. ad_2 fixed $20. ad_3 fixed $20. ad_4 fixed $20.", "2026-06-10", "2026-06-15", "60", "cost_per_outcome", "order", "", "", "ret_rate", "<=", "10"],
                ],
                sample_rows=[],
                briefs={"b.md": "# B\n`campaign_01`\n"},
                scopes=[("sc_1", "c_opt", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 60.0)],
                ads=[
                    ("ad_1", "campaign_01", "A1", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_2", "campaign_01", "A2", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_3", "campaign_01", "A3", "Go", "media/b/p.jpg", "campaign", "B"),
                    ("ad_4", "campaign_01", "A4", "Go", "media/b/p.jpg", "campaign", "B"),
                ],
                deliveries=[
                    ("d_1", "sc_1", "2026-06-05", 1000, 50, 60, None, 20.0, "ad_1"),
                    ("d_2", "sc_1", "2026-06-05", 1000, 50, 60, None, 20.0, "ad_2"),
                    ("d_3", "sc_1", "2026-06-05", 1000, 50, 60, None, 20.0, "ad_3"),
                    ("d_4", "sc_1", "2026-06-05", 1000, 50, 60, None, 20.0, "ad_4"),
                ],
                outcomes=[
                    ("o_1", "d_1", "order", "outcome", 2, "2026-06-08", None, None),
                    ("o_2", "d_2", "order", "outcome", 3, "2026-06-08", None, None),
                    ("o_3", "d_3", "order", "outcome", 4, "2026-06-08", None, None),
                    ("o_4", "d_4", "order", "outcome", 5, "2026-06-08", None, None),
                ],
                secondaries=[
                    ("s_1", "d_1", "ret_rate", 4, 20, 7, "2026-06-09", None),  # 20% > 10% -> blocked!
                    ("s_2", "d_2", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_3", "d_3", "ret_rate", 1, 20, 7, "2026-06-09", None),
                    ("s_4", "d_4", "ret_rate", 1, 20, 7, "2026-06-09", None),
                ],
                ad_limits=[], ab_tests=[], video_segments=[], media_files={"media/b/p.jpg": _minimal_jpeg_bytes()},
            )
            cv = EvidenceStore(ds).get_case("c_opt")
            # 1. Blocked mandatory ad_1 -> must return zero-spend & validator rejects nonzero plan!
            m_claim = [ClauseClaim("cm", "mandatory_rollout", "c_opt", "request.question", "ad_1 mandatory.", "boolean", True, scope_id="sc_1", ad_id="ad_1")]
            rep_blk = evaluate_options(cv, claims=m_claim)
            self.assertEqual(rep_blk.allocations, ())
            t_blk = resolve_terms(cv, claims=m_claim)
            bad_val = validate_allocation_plan(t_blk, rep_blk.candidates, (AllocationLine("ad_2", "sc_1", 2000, Decimal("20.00"), (), ()),), 4000)
            self.assertFalse(bad_val.valid)
            self.assertTrue(any("mandatory_rollout_ineligible_with_nonzero_plan" in v for v in bad_val.violations))

            # 2. Forced low search limit (max_discrete_states=2) flags unproven optimality on main AND counterfactuals!
            blk_claims = [
                ClauseClaim("b2", "indivisible_block", "c_opt", "request.question", "ad_2 fixed $20.", "USD", Decimal("20"), scope_id="sc_1", ad_id="ad_2"),
                ClauseClaim("b3", "indivisible_block", "c_opt", "request.question", "ad_3 fixed $20.", "USD", Decimal("20"), scope_id="sc_1", ad_id="ad_3"),
                ClauseClaim("b4", "indivisible_block", "c_opt", "request.question", "ad_4 fixed $20.", "USD", Decimal("20"), scope_id="sc_1", ad_id="ad_4"),
            ]
            rep_trunc = evaluate_options(cv, claims=blk_claims, max_discrete_states=2)
            self.assertFalse(rep_trunc.optimality_proven)
            self.assertTrue(any("discrete_search_state_limit_reached:2" in n for n in rep_trunc.optimality_notes))
            if rep_trunc.counterfactuals:
                self.assertTrue(any(not cf.alternative_optimality_proven for cf in rep_trunc.counterfactuals))


if __name__ == "__main__":
    unittest.main()
