"""Phase 2 tests for audit reconciliation, corruption detection, and real-dataset smoke checks."""

from __future__ import annotations

import hashlib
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
from evaluation import audit as audit_mod
from load.models import ProvenanceResolutionError
from test_phase2_load import make_minimal_clean_fixture


class TestPhase2Audit(unittest.TestCase):
    """Tests for `audit.py`, fixture corruption detection, and read-only real-data integrity."""

    def test_clean_fixture_passes_audit_and_corrupted_fixture_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            clean_ds = make_minimal_clean_fixture(base / "clean")
            clean_report = audit_mod.audit_all_inputs(clean_ds, check_competition_baselines=False)
            self.assertTrue(clean_report["passed"])
            self.assertEqual(clean_report["integrity"]["foreign_or_late_leaks"], 0)
            self.assertEqual(clean_report["integrity"]["over_filtered_cases"], 0)

            # Unknown case-id via CLI must fail with nonzero exit code on an intact fixture.
            rc_unknown = audit_mod.main(["--case-id", "does_not_exist", "--dataset-dir", str(clean_ds)])
            self.assertNotEqual(rc_unknown, 0)

            # Corrupt clean fixture (break media signature) -> CLI audit must fail with nonzero exit code.
            (clean_ds / "media" / "brand" / "card1.jpg").write_bytes(b"CORRUPTED_BYTES")
            rc = audit_mod.main(["--all-inputs", "--dataset-dir", str(clean_ds)])
            self.assertNotEqual(rc, 0)

    def test_audit_fails_when_peer_or_ab_assignment_disappears_with_intact_provenance(self) -> None:
        # Regression test (Phase 2 final review): audit_all_inputs must fail when a peer
        # delivery or an A/B arm assignment is dropped from the returned CaseEvidence view
        # even if CaseEvidence.provenance remains completely intact.
        from dataclasses import replace
        from unittest.mock import patch
        from test_phase2_context import _build_rich_chronology_fixture

        with tempfile.TemporaryDirectory() as td:
            ds = _build_rich_chronology_fixture(Path(td) / "rich_audit")
            clean_report = audit_mod.audit_all_inputs(ds, check_competition_baselines=False)
            self.assertTrue(clean_report["passed"], clean_report["failures"])

            orig_get_case = EvidenceStore.get_case

            # 1. Drop peer_deliveries from c_main view while keeping provenance intact
            def drop_peer_view(self_store: EvidenceStore, case_id: str):
                cv = orig_get_case(self_store, case_id)
                if case_id == "c_main":
                    return replace(cv, peer_deliveries=())
                return cv

            with patch.object(EvidenceStore, "get_case", new=drop_peer_view):
                rep_peer = audit_mod.audit_all_inputs(ds, check_competition_baselines=False)
            self.assertFalse(rep_peer["passed"])
            self.assertTrue(
                any("peer_delivery_view" in f and "d_peer_vis" in f for f in rep_peer["failures"]),
                rep_peer["failures"],
            )

            # 2. Drop one delivery (d_on) from arm_01 in c_main.comparisons while keeping provenance intact
            def drop_ab_arm_assignment_view(self_store: EvidenceStore, case_id: str):
                cv = orig_get_case(self_store, case_id)
                if case_id == "c_main":
                    comp = cv.comparisons[0]
                    trimmed_arm0 = replace(comp.arms[0], delivery_ids=("d_before",))
                    trimmed_comp = replace(comp, arms=(trimmed_arm0, comp.arms[1]))
                    return replace(cv, comparisons=(trimmed_comp,))
                return cv

            with patch.object(EvidenceStore, "get_case", new=drop_ab_arm_assignment_view):
                rep_ab = audit_mod.audit_all_inputs(ds, check_competition_baselines=False)
            self.assertFalse(rep_ab["passed"])
            self.assertTrue(
                any("ab_assignment_view" in f and "d_on" in f for f in rep_ab["failures"]),
                rep_ab["failures"],
            )

    def test_real_dataset_readonly_smoke_and_no_sqlite_side_files(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        ds_dir = repo_root / "dataset"

        def _snapshot_dataset() -> dict[str, str]:
            snap: dict[str, str] = {}
            for p in sorted(ds_dir.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(ds_dir).as_posix()
                    snap[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            return snap

        before = _snapshot_dataset()
        report = audit_mod.audit_all_inputs(ds_dir, check_competition_baselines=True)
        self.assertTrue(report["passed"], msg=f"Audit failures: {report['failures'][:5]}")

        # Verify single-case lookup invariants on real data without embedding marketing answers.
        store = EvidenceStore(ds_dir)
        c01 = store.get_case("case_01")
        self.assertEqual(c01.request.campaign_id, "campaign_03")
        self.assertFalse(c01.provenance.contains("secondary-report_05"))  # post-cutoff excluded
        self.assertTrue(c01.provenance.contains("secondary-report_04"))   # pending visible
        with self.assertRaises(ProvenanceResolutionError):
            c01.provenance.resolve("delivery_390")  # foreign client delivery rejected

        # Verify zero dataset mutations and zero SQLite side files (-wal, -shm, -journal).
        after = _snapshot_dataset()
        self.assertEqual(before, after)
        side_files = [
            p.name
            for p in ds_dir.rglob("*")
            if p.suffix.lower() in (".sqlite-wal", ".sqlite-shm", ".sqlite-journal")
            or p.name.endswith(("-wal", "-shm", "-journal"))
        ]
        self.assertEqual(side_files, [])


if __name__ == "__main__":
    unittest.main()
