# Development Metrics History

Permanent append-only engineering log of evaluation milestones and model/prompt iterations, structured for compatibility with `TWO_AGENT_PROTOCOL.md` and `PLAN.md` Section 6.

> **Honesty rule:** Phase 1 implements the offline evaluation harness only. No production model or runtime prompt exists yet; therefore, agent accuracy metrics are `N/A`, API calls are `0`, and estimated cost is `$0`. Scorer identity controls validate the evaluator itself and are never reported as agent accuracy.

## Summary Ledger

| Timestamp | Phase | Change | Dev Exact Match | Hold-Out Exact Match | Status Accuracy | Field-Level P / R / F1 | Distribution | Test Results | API Calls | Estimated Cost | Decision & Notes |
|---|---|---|---|---|---|---|---|---|---:|---:|---|
| 2026-12-13T10:50:00+05:30 | Phase 1 | Frozen dev/hold-out split (`split.py`, `split.json`), offline 8-column scorer & self-tests (`score.py`), rubric (`rubric.md`), and `unittest` suite (`test_phase1_*.py`) | N/A (no agent yet; scorer identity control 27/27 dev) | N/A (no agent yet; hold-out aggregate-only) | N/A (no agent yet) | N/A (no agent yet) | Dev: 27 rows, 21 camps (`24 cpo / 2 nv / 1 max`, `6 creative+`, `6 comp+ [2 analyzed, 6 proposed]`, `2 empty_alloc`); Hold-out: 10 rows, 9 camps (`10 cpo`, `1 creative+`, `1 comp+ [0 analyzed, 1 proposed]`, `0 empty_alloc`); Overlaps: 0 case, 0 camp, 0 dup-group | `26/26` unittest passed (0 failed, 0 skipped); Self-test: `3/3` positive controls PASS, `4/4` corruptions DETECTED | 0 | $0 | **KEPT (Phase 1 baseline frozen).** Manifest SHA-256: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`. Prior exposure from Phase 0 noted; zero prompts created. |
| 2026-12-13T11:16:00+05:30 | Phase 1 (Fix 1) | Targeted `split.py` edge-case fixes: Unicode word tokenization + empty-token guard, `parse_constant` rejection of `NaN`/`Infinity`/`-Infinity`, and manifest structure validation (`_validate_manifest_structure`) + 3 regression tests | N/A (no agent yet) | N/A (no agent yet) | N/A (no agent yet) | N/A (no agent yet) | Unchanged (`27` dev / `10` hold-out, `0` overlaps) | `29/29` unittest passed (`+3` new regression tests; 0 failed, 0 skipped); `split.py --verify` PASS | 0 | $0 | **KEPT.** Existing `split.json` preserved untouched (SHA-256 unchanged: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`). `score.py` untouched; Phase 2 not started. |
| 2026-12-13T11:24:00+05:30 | Phase 1 (Fix 2) | Targeted `score.py` edge-case fixes: unhashable-type guards before set/dict lookup, `_MISSING` sentinel separating absent keys from explicit `null`, `parse_float=Decimal` + cent-level monetary policy (`is_cent_denominated`) + JSON-safe diagnostics, and gating `set_exact`/`presence_match` on structurally valid submitted cells + 5 regression tests & `rubric.md` §9 update | N/A (no agent yet; scorer identity control 27/27 dev) | N/A (no agent yet; hold-out aggregate-only) | N/A (no agent yet) | N/A (no agent yet) | Unchanged (`27` dev / `10` hold-out, `0` overlaps) | `34/34` unittest passed (`+5` new regression tests; 0 failed, 0 skipped); Self-test: `3/3` controls PASS, `4/4` corruptions DETECTED; `split.py --verify` PASS | 0 | $0 | **KEPT.** `split.py` and `split.json` untouched (SHA-256 unchanged: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`). Phase 2 not started. |
| 2026-12-13T11:28:00+05:30 | Phase 1 (Fix 3) | Mutation-resistant tests for `primary_value_correct`/`primary_value_rate`, `secondary_limit_correct`/`secondary_operator_correct` (`<=` & `>=`), and proposed comparison feasibility (`estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline`); aggregated batch `feasibility_rate` and expanded `control_1_identity` to check all applicable exact-reference measures | N/A (no agent yet; expanded scorer identity control 27/27 dev) | N/A (no agent yet; hold-out aggregate-only) | N/A (no agent yet) | N/A (no agent yet) | Unchanged (`27` dev / `10` hold-out, `0` overlaps) | `37/37` unittest passed (`+3` mutation-resistant tests; 0 failed, 0 skipped); Self-test: `3/3` controls PASS, `4/4` corruptions DETECTED; `split.py --verify` PASS | 0 | $0 | **KEPT.** `split.py` and `split.json` untouched (SHA-256 unchanged: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`). Phase 2 not started. |

## Phase 1 Verification Details (2026-12-13T10:50:00+05:30)

- **Split verification (`python code/evaluation/split.py --verify --seed 20261213`):**
  - Development size: `27` (21 campaigns, 21 connected groups)
  - Hold-out size: `10` (9 campaigns, 9 connected groups)
  - Case overlap: `0` | Campaign overlap: `0` | Duplicate-group overlap: `0` | Cross-campaign question links: `0`
  - Manifest SHA-256: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`
  - Repeated `--freeze --seed 20261213` confirmed identical bytes and digest without modifying the manifest.
- **Scorer self-test (`python code/evaluation/score.py --self-test --split dev`):**
  - Positive Control 1 (Identity, 27/27 dev rows): PASS (`structural_valid_rate=1.0`, `allocation_exact_rate=1.0`, `evidence_f1=1.0`, `semantic_status=unreviewed_pending_independent_review`; explicitly labeled scorer control, not model accuracy).
  - Positive Control 2 (Order Invariance on `case_01`): PASS (`0` diagnostics after reversing order-insensitive collections).
  - Positive Control 3 (Paraphrase on `case_01`): PASS (`rationale_structural_valid=True`, `semantic_review_status=unreviewed_pending_independent_review`).
  - Negative Test 1 (Status corruption `confirmed -> pending` on `case_01`): PASS (detected `primary_status_mismatch` while `structural_valid=True`).
  - Negative Test 2 (Balanced `$0.01` allocation transfer on `case_01`): PASS (detected `allocation_amount_mismatch` + `unallocated_budget_mismatch` with `abs_monetary_diff_usd=0.01` while `budget_balanced=True`).
  - Negative Test 3 (Unknown evidence ID `case_01 -> synthetic-unknown-ref_999999`): PASS (detected `missing_evidence_ids` + `additional_evidence_ids`; `exists_in_dataset=unverified_phase1`).
  - Negative Test 4 (Whitespace rationale on `case_01`): PASS (detected `empty_rationale`, `rationale_structural_valid=False`).
- **Automated unit tests (`python -m unittest discover -s code/tests -p "test_phase1*.py" -v`):**
  - Total: `26` | Passed: `26` | Failed: `0` | Skipped: `0`
- **API usage:** `0` calls, `$0` estimated cost.
