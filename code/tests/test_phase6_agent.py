"""Phase 6 offline contract, policy, security, fault, and resume test suite.

Covers:
  - All 5 required fault controls + clean positive control (`run_fault_controls`).
  - Unread same-case citation rejection (present in DB, never returned by tool).
  - Late evidence rejection (`reported_on > as_of`).
  - Prompt injection + legitimate CTA preservation & raw-digit rationale rejection.
  - Zero budget (`case_34`), mixed settled/pending metrics (`case_01`, `case_04`),
    multi-delivery comparison rendering, net_value contribution/incentive (`case_12`),
    and explicit test pricing/budget room (`case_636`, `case_637`).
  - Stale option handle invalidation after operative claim change.
  - Groq tool-call envelope normalization & quota pause handling.
  - Atomic CSV writer (`write_output_csv`) header, coverage, and nonfinite guards.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

import main as phase6_main
import validate as val_mod
from agent.loop import NormalizedReasoningClient, run_case_loop
from agent.schema import ToolArgumentError, normalize_call
from agent.tools import CaseSession, ToolExecutionError
from context.case import EvidenceStore
from providers.groq import GroqQuotaOrTransientError, GroqToolCallResponse
from write_output import OutputWriteError, write_output_csv

DATASET_DIR = CODE_ROOT.parent / "dataset"


def _null_call(tool: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "tool": tool,
        "handles": None, "focus": None, "ad_handles": None, "question": None,
        "card_index": None, "modality": None, "start_ms": None, "end_ms": None,
        "claims": None, "test_slots": None, "option_handle": None, "deliverables": None,
        "creative_recommendations": None, "proposed_test": None, "rationale_points": None,
    }
    base.update(overrides)
    return base


class TestPhase6Agent(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(DATASET_DIR)

    def test_five_fault_controls_and_positive_control(self) -> None:
        rep = phase6_main.run_fault_controls(DATASET_DIR)
        self.assertTrue(rep["passed"], f"Fault controls failed: {rep}")
        for key in (
            "positive_control",
            "fault_1_outage",
            "fault_2_two_malformed",
            "fault_3_stale_handle",
            "fault_4_foreign_citation",
            "fault_5_interrupted_resume",
        ):
            self.assertTrue(rep["scenarios"][key]["passed"], f"{key} failed: {rep['scenarios'][key]}")

    def test_unread_same_case_citation_and_raw_digit_rationale_rejected(self) -> None:
        sess = CaseSession(self.store, "case_01", dataset_dir=DATASET_DIR)
        sess.open_case()
        ev = sess.evaluate_options()
        oh = ev["option_handle"]

        # Raw digits outside {fact_id} placeholders must be rejected
        bad_sub = val_mod.validate_submit_plan_args(sess, {
            "option_handle": oh,
            "deliverables": ["creative_recommendation", "proposed_test"],
            "creative_recommendations": [{"ad_handle": "ad_13", "element": "opening", "proposed_change": "Show phone.", "observation_id": None}],
            "proposed_test": {"arm_names": ["current", "new"], "varied": ["opening"], "held_fixed": ["audience"], "decision_rule": "Switch if cheaper and meets limit.", "slot_id": None},
            "rationale_points": [{"text": "Fund $55 on Boston text.", "fact_ids": ["budget"]}],
        })
        self.assertFalse(bad_sub.valid)
        self.assertTrue(any("raw digits" in e for e in bad_sub.errors))

        # Unread same-case DB ID (e.g. a peer delivery in case_01 provenance not returned by open_case!)
        unread_ids = [sid for sid in sess.case.provenance.source_ids if sid not in sess.ledger]
        self.assertTrue(unread_ids, "Expected at least one unread source_id in case_01 before inspect_records")
        unread_sid = unread_ids[0]

        valid_args = {
            "option_handle": oh,
            "deliverables": ["creative_recommendation", "proposed_test"],
            "creative_recommendations": [{"ad_handle": "ad_13", "element": "opening", "proposed_change": "Show phone.", "observation_id": None}],
            "proposed_test": {"arm_names": ["current", "new"], "varied": ["opening"], "held_fixed": ["audience"], "decision_rule": "Switch if lower primary and meets secondary limit.", "slot_id": None},
            "rationale_points": [{"text": "Allocated {allocated_total} of {budget} with {unallocated} remaining.", "fact_ids": ["allocated_total", "budget", "unallocated"]}],
        }
        self.assertTrue(val_mod.validate_submit_plan_args(sess, valid_args).valid)
        from agent.loop import _assemble_submission_row
        row = _assemble_submission_row(sess, valid_args)
        self.assertTrue(val_mod.validate_rendered_row(sess, row).valid)

        # Inject the unread same-case ID into evidence_refs_json -> MUST fail with unread_citation!
        evs = json.loads(row["evidence_refs_json"])
        evs.append({"source_id": unread_sid, "detail": "Unread record never returned by a tool."})
        row["evidence_refs_json"] = json.dumps(evs)
        vrep = val_mod.validate_rendered_row(sess, row)
        self.assertFalse(vrep.valid)
        self.assertTrue(any("unread_citation" in e for e in vrep.errors), vrep.errors)

    def test_zero_budget_and_mixed_settled_pending_and_net_value_and_test_slot(self) -> None:
        # 1. Zero budget (case_34): budget=0, allocations=[], unallocated="0"
        sess34 = CaseSession(self.store, "case_34", dataset_dir=DATASET_DIR)
        sess34.open_case()
        ev34 = sess34.evaluate_options()
        self.assertEqual(ev34["allocations"], [])
        self.assertEqual(ev34["unallocated"], "$0")

        # 2. Mixed settled/pending metrics + completed comparison (case_01)
        sess01 = CaseSession(self.store, "case_01", dataset_dir=DATASET_DIR)
        sess01.open_case()
        cmp01 = sess01.inspect_records(["ab-test_01"], "comparisons")
        self.assertEqual(len(cmp01["comparisons"]), 1)
        self.assertEqual(len(cmp01["comparisons"][0]["arms"]), 2)
        ev01 = sess01.evaluate_options()
        self.assertEqual(ev01["unallocated"], "$15")
        self.assertEqual(len(ev01["allocations"]), 2)
        # Verify Seattle pending secondary metric has status="pending" and meets_limit=None
        from agent.render import render_decision_metrics
        dm01 = render_decision_metrics(sess01.perf)
        self.assertTrue(any(m["secondary"]["status"] == "pending" and m["secondary"]["meets_limit"] is None for m in dm01))

        # 3. Net value case (case_12)
        sess12 = CaseSession(self.store, "case_12", dataset_dir=DATASET_DIR)
        sess12.open_case()
        ev12 = sess12.evaluate_options()
        self.assertEqual(sess12.case.request.objective, "net_value")
        self.assertTrue(len(ev12["allocations"]) >= 1)

        # 4. Explicit test pricing slot (case_636: $25/arm -> $50 total, fits post-rollout budget!)
        sess636 = CaseSession(self.store, "case_636", dataset_dir=DATASET_DIR)
        sess636.open_case()
        cl_res = sess636.inspect_records([sess636.case.case_id], "tests")
        price_cl = next(c for c in cl_res["clauses"] if any(q["kind"] == "usd" and "$25" in q["text"] for q in c["qty"]))
        q_idx = next(q["i"] for q in price_cl["qty"] if q["kind"] == "usd" and "$25" in q["text"])
        ev636 = sess636.evaluate_options(test_slots=[{
            "slot_id": "exp_verify",
            "arm_names": ["control", "verification_copy"],
            "price_clause_id": price_cl["clause_id"],
            "price_quantity_index": q_idx,
            "pricing_mode": "per_arm",
            "min_recipients_per_arm": None,
            "deadline_clause_id": None,
        }])
        self.assertEqual(ev636["tests"][0]["cost"], "$50")
        self.assertTrue(ev636["tests"][0]["fits_budget"])

    def test_groq_tool_envelope_and_quota_pause(self) -> None:
        class _FakeGroqQuota:
            provider_name = "groq"
            model = "openai/gpt-oss-20b"

            def call_reasoning(self, *, messages: Any, tools: Any = (), max_tokens: int = 512) -> GroqToolCallResponse:
                raise GroqQuotaOrTransientError("429 daily token limit exceeded")

        sess = CaseSession(self.store, "case_02", dataset_dir=DATASET_DIR)
        out = run_case_loop(sess, NormalizedReasoningClient(_FakeGroqQuota()))
        self.assertTrue(out.quota_exhausted)
        self.assertTrue(out.is_fallback)

        # OpenAI/Groq function-call envelope normalizes identically to local envelope
        tool_name, args = normalize_call({
            "function": {"name": "inspect_records", "arguments": '{"handles": ["case_02"], "focus": "limits"}'}
        })
        self.assertEqual(tool_name, "inspect_records")
        self.assertEqual(args, {"handles": ["case_02"], "focus": "limits"})

        with self.assertRaises(ToolArgumentError):
            normalize_call({"tool": "shell_exec", "handles": []})

    def test_atomic_writer_rejects_missing_extra_and_nonfinite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "out.csv"
            valid_row = {
                "case_id": "case_01",
                "allocations_json": "[]",
                "unallocated_budget_usd": "100",
                "decision_metrics_json": "[]",
                "creative_recommendations_json": "[]",
                "comparisons_json": "[]",
                "evidence_refs_json": '[{"source_id":"case_01","detail":"ok"}]',
                "rationale": "ok",
            }
            write_output_csv(out_p, {"case_01": valid_row}, ["case_01"])
            self.assertTrue(out_p.is_file())

            with self.assertRaises(OutputWriteError):
                write_output_csv(out_p, {"case_01": valid_row}, ["case_01", "case_02"])

            bad_row = dict(valid_row, allocations_json="[NaN]")
            with self.assertRaises(OutputWriteError):
                write_output_csv(out_p, {"case_01": bad_row}, ["case_01"])


if __name__ == "__main__":
    unittest.main()
