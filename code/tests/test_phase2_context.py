"""Phase 2 tests for cutoff chronology, provenance isolation, pooling preservation, and peers."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(CODE_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from context.case import EvidenceStore
from load.models import ProvenanceResolutionError
from test_phase2_load import _minimal_jpeg_bytes, _minimal_mp4_bytes, build_synthetic_dataset


def _build_rich_chronology_fixture(root: Path, *, reverse_rows: bool = False) -> Path:
    """Build a synthetic fixture exercising every cutoff boundary, revision, limit, arm, and peer rule."""
    scopes = [
        ("sc_elig", "c_main", "US", "Boston", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0),
        ("sc_elig2", "c_main", "US", "Seattle", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 100.0),
        ("sc_inelig_empty", "c_main", "US", "Archive", "excluded", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 0, None),
        ("sc_foreign", "c_other", "US", "Chicago", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 80.0),
        ("sc_foreign_empty", "c_other", "US", "Denver", "adults", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", 1, 50.0),
        ("sc_peer_vis", None, "US", "PeerVis", "peer_aud", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
        ("sc_peer_late", None, "US", "PeerLate", "peer_aud", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
        ("sc_peer_othercamp", None, "US", "PeerC2", "peer_aud", "Facebook", "feed", "mobile", "iOS", "en-US", "18+", None, None),
    ]
    ads = [
        ("ad_v1", "campaign_01", "Video 1", "Order", "media/c1/v1.mp4", "campaign", "Brand1"),
        ("ad_t1", "campaign_01", "Text 1", "Order", "", "campaign", "Brand1"),
        ("ad_peer_c1", "campaign_01", "Peer C1", "Shop", "media/c1/p1.jpg", "peer", "Rival1"),
        ("ad_peer_c2", "campaign_02", "Peer C2", "Shop", "media/c1/p1.jpg", "peer", "Rival2"),
    ]
    # Include: delivery before cutoff, delivery ON cutoff, delivery AFTER cutoff (hidden parent!),
    # repeated (sc_elig, ad_v1) deliveries for spend integrity + multi-delivery arm!
    deliveries = [
        ("d_before", "sc_elig", "2026-06-05", 1000, 50, 60, 400, 40.0, "ad_v1"),
        ("d_on", "sc_elig", "2026-06-10", 1200, 55, 65, 420, 35.0, "ad_v1"),
        ("d_cross", "sc_elig2", "2026-06-06", 1100, 45, 55, None, 75.0, "ad_t1"),
        ("d_late_parent", "sc_elig", "2026-06-11", 900, 30, 35, 200, 99.0, "ad_v1"),
        ("d_foreign", "sc_foreign", "2026-06-05", 800, 20, 25, None, 50.0, "ad_t1"),
        ("d_peer_vis", "sc_peer_vis", "2026-06-04", 500, 15, 18, None, 20.0, "ad_peer_c1"),
        ("d_peer_late", "sc_peer_late", "2026-06-12", 500, 15, 18, None, 20.0, "ad_peer_c1"),
        ("d_peer_c2", "sc_peer_othercamp", "2026-06-04", 500, 15, 18, None, 20.0, "ad_peer_c2"),
    ]
    outcomes = [
        # Pre-cutoff revision on d_before + post-cutoff revision
        ("o_1_rev1", "d_before", "order", "outcome", 10, "2026-06-07", None, None),
        ("o_1_rev2_on", "d_before", "order", "outcome", 9, "2026-06-10", None, None),
        ("o_1_late", "d_before", "order", "outcome", 8, "2026-06-11", None, None),
        # Explicit measured zero on d_on
        ("o_2_zero", "d_on", "order", "outcome", 0, "2026-06-10", None, None),
        # Pending outcome on d_cross
        ("o_3_pend", "d_cross", "order", "outcome", None, "2026-06-09", "2026-06-12", None),
        # Child of hidden late parent (even with an earlier reported_on!) MUST stay excluded!
        ("o_hidden_child", "d_late_parent", "order", "outcome", 7, "2026-06-09", None, None),
        ("o_foreign", "d_foreign", "order", "outcome", 5, "2026-06-08", None, None),
        ("o_peer_vis", "d_peer_vis", "peer_ev", "outcome", 4, "2026-06-08", None, "Peer def"),
        ("o_peer_late_rep", "d_peer_vis", "peer_ev", "outcome", 6, "2026-06-15", None, "Late peer def"),
    ]
    secondaries = [
        # Explicit zero (7d) + distinct window (3d) + off-metric row on d_before
        ("s_1_zero_7d", "d_before", "return_rate", 0, 20, 7, "2026-06-09", None),
        ("s_1_win3d", "d_before", "return_rate", 1, 20, 3, "2026-06-08", None),
        ("s_1_offmetric", "d_before", "other_rate", 2, 20, 7, "2026-06-09", None),
        # Pending on d_on + late settlement on 2026-06-12
        ("s_2_pend", "d_on", "return_rate", None, 15, 7, "2026-06-10", "2026-06-12"),
        ("s_2_late", "d_on", "return_rate", 0, 15, 7, "2026-06-12", None),
        # Absent secondary on d_cross (intentionally omitted)
        ("s_foreign", "d_foreign", "return_rate", 1, 10, 7, "2026-06-08", None),
        # Peer visible delivery intentionally has NO secondary report (valid coverage gap)
    ]
    ad_limits = [
        # Active zero-capacity limit vs active null-capacity earlier limit vs announced future limit vs late limit
        ("lim_1_nullcap", "sc_elig", "ad_v1", 90.0, None, "2026-06-05", "2026-06-05", "Initial limit"),
        ("lim_2_zerocap", "sc_elig", "ad_v1", 0.0, 0, "2026-06-09", "2026-06-09", "Local capacity zero"),
        ("lim_3_future", "sc_elig", "ad_v1", 120.0, None, "2026-06-14", "2026-06-10", "Next week release"),
        ("lim_4_late", "sc_elig", "ad_v1", 50.0, None, "2026-06-11", "2026-06-11", "Post-cutoff revision"),
    ]
    # Multi-delivery arm (arm_01 has d_before + d_on) AND cross-scope (arm_02 in sc_elig2), plus late comparison
    ab_tests = [
        ("ab_vis", "arm_01", "d_before", "rand", "video", "fixed", "2026-06-10"),
        ("ab_vis", "arm_01", "d_on", "rand", "video", "fixed", "2026-06-10"),
        ("ab_vis", "arm_02", "d_cross", "rand", "text", "fixed", "2026-06-10"),
        ("ab_late", "arm_01", "d_before", "rand", "v", "f", "2026-06-11"),
        ("ab_late", "arm_02", "d_cross", "rand", "t", "f", "2026-06-11"),
    ]
    video_segments = [
        ("vs_1_on", "d_before", 0, 3000, 400, 250, 10, "2026-06-10"),
        ("vs_2_on", "d_before", 3000, 6000, 250, 180, 15, "2026-06-10"),
        ("vs_3_late", "d_before", 6000, 8000, 180, 120, 4, "2026-06-11"),
    ]
    if reverse_rows:
        outcomes = list(reversed(outcomes))
        secondaries = list(reversed(secondaries))
        ad_limits = list(reversed(ad_limits))
        ab_tests = list(reversed(ab_tests))
        video_segments = list(reversed(video_segments))

    return build_synthetic_dataset(
        root,
        scored_rows=[
            ["c_main", "campaign_01", "Main chronology test.", "2026-06-10", "2026-06-13", "150", "cost_per_outcome", "order", "", "", "return_rate", "<=", "8"],
            ["c_other", "campaign_01", "Foreign case.", "2026-06-10", "2026-06-13", "100", "cost_per_outcome", "order", "", "", "return_rate", "<=", "8"],
        ],
        sample_rows=[],
        briefs={
            "c1.md": "# C1\n`campaign_01`\nTotal budget** USD 500.\n",
            "c2.md": "# C2\n`campaign_02`\nTotal budget** USD 400.\n",
        },
        scopes=scopes,
        ads=ads,
        deliveries=deliveries,
        outcomes=outcomes,
        secondaries=secondaries,
        ad_limits=ad_limits,
        ab_tests=ab_tests,
        video_segments=video_segments,
        media_files={
            "media/c1/v1.mp4": _minimal_mp4_bytes(8000),
            "media/c1/p1.jpg": _minimal_jpeg_bytes(),
        },
    )


class TestPhase2Context(unittest.TestCase):
    """Tests for cutoff enforcement, provenance isolation, spend preservation, and peers."""

    def test_cutoff_boundaries_hidden_parent_future_limits_and_order_invariance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d_fwd = _build_rich_chronology_fixture(Path(td) / "fwd", reverse_rows=False)
            d_rev = _build_rich_chronology_fixture(Path(td) / "rev", reverse_rows=True)
            case = EvidenceStore(d_fwd).get_case("c_main")
            case_rev = EvidenceStore(d_rev).get_case("c_main")
            self.assertEqual(case, case_rev)

            # Scopes: eligible, ineligible, empty preserved distinctly; peer scopes kept out of client_scopes.
            self.assertEqual(case.eligible_scope_ids, ("sc_elig", "sc_elig2"))
            self.assertEqual(case.ineligible_scope_ids, ("sc_inelig_empty",))
            self.assertEqual(case.empty_scope_ids, ("sc_inelig_empty",))

            # Deliveries: before + on + cross visible; late parent excluded; spend NOT multiplied ($40 + $35 + $75 = $150).
            dids = [b.delivery.delivery_id for b in case.deliveries]
            self.assertEqual(dids, ["d_before", "d_on", "d_cross"])
            total_spend = sum((b.delivery.spend_usd for b in case.deliveries), Decimal("0"))
            self.assertEqual(total_spend, Decimal("150.0"))

            # Outcomes: pre-cutoff revisions preserved in order; late & hidden-parent child excluded; 0 vs None preserved.
            by_d = {b.delivery.delivery_id: b for b in case.deliveries}
            self.assertEqual([o.report_id for o in by_d["d_before"].qualifying_outcome_history], ["o_1_rev1", "o_1_rev2_on"])
            self.assertEqual(by_d["d_on"].qualifying_outcome_history[0].count, 0)
            self.assertIsNone(by_d["d_cross"].qualifying_outcome_history[0].count)
            self.assertFalse(case.provenance.contains("o_1_late"))
            self.assertFalse(case.provenance.contains("o_hidden_child"))

            # Secondaries: distinct windows (3d vs 7d), off-metric separated, pending preserved, late excluded, absent kept empty.
            req_secs = dict(by_d["d_before"].requested_secondary_histories)
            self.assertEqual(sorted(req_secs.keys()), [3, 7])
            self.assertEqual(req_secs[7][0].numerator, 0)
            self.assertEqual(dict(by_d["d_before"].other_secondary_histories)[("other_rate", 7)][0].report_id, "s_1_offmetric")
            self.assertEqual([s.report_id for s in dict(by_d["d_on"].requested_secondary_histories)[7]], ["s_2_pend"])
            self.assertEqual(by_d["d_cross"].requested_secondary_histories, ())
            self.assertFalse(case.provenance.contains("s_2_late"))

            # Ad limits: active (null cap vs zero cap preserved) separated from announced future; late excluded.
            self.assertEqual(len(case.ad_limits), 1)
            lg = case.ad_limits[0]
            self.assertEqual([l.limit_id for l in lg.active_limits], ["lim_1_nullcap", "lim_2_zerocap"])
            self.assertIsNone(lg.active_limits[0].remaining_capacity)
            self.assertEqual(lg.active_limits[1].remaining_capacity, 0)
            self.assertEqual([l.limit_id for l in lg.announced_future_limits], ["lim_3_future"])
            self.assertFalse(case.provenance.contains("lim_4_late"))

            # Comparisons: multi-delivery arm & cross-scope preserved without pooling; late comparison excluded.
            self.assertEqual([c.comparison_id for c in case.comparisons], ["ab_vis"])
            self.assertTrue(case.comparisons[0].has_multi_delivery_arm)
            self.assertTrue(case.comparisons[0].spans_multiple_scopes)
            self.assertEqual(case.comparisons[0].arms[0].delivery_ids, ("d_before", "d_on"))
            self.assertFalse(case.provenance.contains("ab_late"))

            # Video segments: on-cutoff visible, late excluded.
            self.assertEqual([v.segment_report_id for v in by_d["d_before"].video_segments], ["vs_1_on", "vs_2_on"])
            self.assertFalse(case.provenance.contains("vs_3_late"))

            # Peers: restricted to campaign_01 and delivery_date/reported_on <= as_of; missing secondary preserved.
            self.assertEqual([p.delivery.delivery_id for p in case.peer_deliveries], ["d_peer_vis"])
            self.assertTrue(case.peer_deliveries[0].missing_secondary_report)
            self.assertFalse(case.provenance.contains("o_peer_late_rep"))
            self.assertFalse(case.provenance.contains("d_peer_late"))
            self.assertFalse(case.provenance.contains("d_peer_c2"))

            # Case-scoped provenance rejects foreign client IDs, hidden future IDs, and unknown IDs.
            for forbidden in ("d_foreign", "sc_foreign", "o_foreign", "s_foreign", "d_late_parent", "s_2_late", "unknown_xyz"):
                with self.assertRaises(ProvenanceResolutionError):
                    case.provenance.resolve(forbidden)

    def test_future_settlement_invariance_and_cutoff_positive_control(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ds = _build_rich_chronology_fixture(Path(td) / "pos_ctrl")
            before_case = EvidenceStore(ds).get_case("c_main")

            # Add an extra future settlement published AFTER as_of -> CaseEvidence & provenance MUST be identical.
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "INSERT INTO outcome_reports VALUES (?,?,?,?,?,?,?,?)",
                ("o_3_settled_future", "d_cross", "order", "outcome", 14, "2026-06-12", None, None),
            )
            conn.commit()
            conn.close()
            after_future_case = EvidenceStore(ds).get_case("c_main")
            self.assertEqual(before_case, after_future_case)
            self.assertEqual(before_case.provenance, after_future_case.provenance)

            # Positive control: move that exact publication ONTO as_of (2026-06-10) -> MUST become visible.
            conn = sqlite3.connect(ds / "outcome_reports.sqlite")
            conn.execute(
                "UPDATE outcome_reports SET reported_on = '2026-06-10' WHERE report_id = 'o_3_settled_future'"
            )
            conn.commit()
            conn.close()
            after_on_cutoff = EvidenceStore(ds).get_case("c_main")
            d_cross = next(b for b in after_on_cutoff.deliveries if b.delivery.delivery_id == "d_cross")
            self.assertEqual([o.report_id for o in d_cross.qualifying_outcome_history], ["o_3_pend", "o_3_settled_future"])
            self.assertTrue(after_on_cutoff.provenance.contains("o_3_settled_future", category="outcome_report"))

    def test_rejects_foreign_client_scopes_even_empty_ones(self) -> None:
        # Regression test (Phase 2 final review): foreign client scopes (including empty
        # scopes with zero deliveries) must never appear in another case's scope lists or
        # provenance index, and resolving them must raise ProvenanceResolutionError.
        with tempfile.TemporaryDirectory() as td:
            ds = _build_rich_chronology_fixture(Path(td) / "foreign_empty_scope")
            store = EvidenceStore(ds)
            c_main = store.get_case("c_main")
            c_other = store.get_case("c_other")

            # Confirm sc_foreign_empty truly belongs to c_other as an empty scope
            self.assertIn("sc_foreign_empty", c_other.empty_scope_ids)
            self.assertTrue(c_other.provenance.contains("sc_foreign_empty", category="scope"))

            # Confirm c_main completely excludes sc_foreign and sc_foreign_empty
            main_scope_ids = {s.scope_id for s in c_main.client_scopes}
            self.assertNotIn("sc_foreign", main_scope_ids)
            self.assertNotIn("sc_foreign_empty", main_scope_ids)
            self.assertNotIn("sc_foreign_empty", c_main.empty_scope_ids)
            self.assertFalse(c_main.provenance.contains("sc_foreign_empty"))
            with self.assertRaises(ProvenanceResolutionError):
                c_main.provenance.resolve("sc_foreign_empty")


if __name__ == "__main__":
    unittest.main()
