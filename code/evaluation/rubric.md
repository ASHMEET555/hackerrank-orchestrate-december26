# Offline Evaluation Rubric & Measurement Policy

This document defines the frozen Phase 1 evaluation framework for *Are the Campaigns Working?* (`code/evaluation/split.py`, `code/evaluation/score.py`, `code/evaluation/split.json`). No official HackerRank scoring formula, weights, or matching tolerances are published in `problem_statement.md`; therefore, this framework reports independent field-level diagnostic measures rather than a fabricated competition score.

---

## 1. Why Evaluation Is Frozen Before Prompt Development

Freezing the development/hold-out split before any runtime prompt or retrieval logic is written prevents post-hoc cherry-picking, threshold tuning on the full labeled set, and accidental campaign leakage. Any change to the inputs, seed, or grouping policy changes the manifest SHA-256 and fails `--verify` explicitly.

## 2. How Development and Hold-Out Membership Is Constructed

Implemented in `code/evaluation/split.py` (`policy_version = "1.0.0"`, `seed = 20261213`):

1. **Sample Validation:** Load `dataset/sample_marketing_requests.csv`, `dataset/sample_output.csv`, and `dataset/output.csv` strictly via `csv.reader`, rejecting duplicate headers, header mismatches, duplicate/empty `case_id`s, unmatched IDs, or malformed JSON arrays.
2. **Connected-Component Grouping:** Link two requests if they share the same `campaign_id`, OR if their normalized `question` texts match exactly, OR (for texts with $\ge 3$ word tokens) if their word-trigram Jaccard similarity is $\ge 0.80$. Question normalization applies Unicode NFKC, lowercase folding, numeric sequence replacement with `<num>`, alphanumeric/`<num>` tokenization, and single-space collapsing. Short texts ($< 3$ tokens) use exact normalized matching only. Connected components are extracted via deterministic BFS so transitive edges (`A ~ B`, `B ~ C`) keep `{A, B, C}` together.
3. **Deterministic Grouped Subset Optimization:** A dynamic programming optimizer over atomic groups enforces priorities in strict order:
   1. Preserve group integrity (never split a connected component).
   2. Minimize `abs(holdout_size - 10)` (target `27` development / `10` hold-out).
   3. Maximize dual presence of creative-positive and comparison-positive cases on both sides (using structural non-empty array flags only, never expected answers, amounts, statuses, or prose).
   4. Maximize Phase 0 §6 walkthrough cases (`case_01`, `case_24`, `case_32`, `case_636`, `case_637`) retained in development.
   5. Break remaining ties deterministically using seeded SHA-256 group hashes (never Python's randomized `hash()`, filesystem order, or CSV row order).

## 3. How Leakage Is Prevented

- **Zero case overlap:** Every sample `case_id` belongs to exactly one split.
- **Zero campaign overlap:** All requests from a given `campaign_id` are grouped together before selection.
- **Zero duplicate-family leakage:** Identical and near-duplicate ($\ge 0.80$ trigram Jaccard) questions are linked across campaigns via connected components, and any cross-campaign link is logged in `split.json`.
- **Aggregate-only hold-out scoring:** `score_batch(..., split_name="holdout")` defaults to `aggregate_only=True`, withholding per-case expected reference values from routine diagnostic payloads.

## 4. Prior Exposure Limitation from Phase 0

Phase 0 (`notes/DATA_PROFILE.md`) inspected all 37 worked sample rows to document schema extensions, arithmetic invariants, and coverage gaps. Accordingly, the 10-case hold-out is a **regression hold-out with prior exposure**, not a statistically independent or unseen estimate of leaderboard performance. Truly unseen verification is deferred to newly authored synthetic challenges in Phase 8.

## 5. Actual Frozen Split Composition

Frozen manifest: `code/evaluation/split.json`
Manifest SHA-256: `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`

| Metric | Development | Hold-Out | Overlap |
|---|---:|---:|---:|
| Sample requests | 27 | 10 | 0 |
| Campaigns | 21 | 9 | 0 |
| Connected groups | 21 | 9 | 0 |
| Cross-campaign question links | — | — | 0 |
| Objectives (`cost_per_outcome` / `net_value` / `max_confirmed_outcomes`) | 24 / 2 / 1 | 10 / 0 / 0 | — |
| Secondary operators (`<=` / `>=`) | 25 / 2 | 8 / 2 | — |
| Creative-positive cases | 6 | 1 | — |
| Comparison-positive cases (`analyzed` / `proposed`) | 6 (`2` / `6`) | 1 (`0` / `1`) | — |
| Empty-allocation (`[]`) cases | 2 | 0 | — |
| Primary metric status (`confirmed`) | 196 | 74 | — |
| Secondary metric status (`confirmed` / `pending`) | 150 / 46 | 56 / 18 | — |

## 6. Sparse Categories and Unavoidable Coverage Limitations

- **Zero `analyzed` comparisons in hold-out:** Only 2 of 37 worked samples contain completed A/B tests (`case_01`, `case_32`), and both belong to Phase 0 walkthrough campaigns kept in development.
- **Zero `net_value` and `max_confirmed_outcomes` cases in hold-out:** Only 3 of 37 worked samples use those objectives (`case_03`, `case_12`, `case_27`).
- **Zero empty-allocation cases in hold-out:** Only 2 of 37 worked samples have `allocations_json = []` (`case_13`, `case_34`).
- **Unexercised contract features across all 37 samples:** `incentive_cost_usd` (0/37), uncertainty bounds (0/37), language checks (0/37), post-cutoff `outcome_reports` (0/37), `primary.status` other than `confirmed` (0/37), `secondary.status = unavailable` (0/37), `creative_recommendations_json.ad_variant_id = null` (0/37), and `comparisons_json.fits_deadline` (0/37).

Individual cases are never moved manually to patch these gaps; they are covered by synthetic unit tests in Phase 1 and dedicated synthetic challenges in later phases.

## 7. Independent Diagnostic Measures & Mathematical Definitions

For a batch of $N$ expected cases in a split (missing candidate cases remain in $N$ and count as misses):

- **A. Structural validity:** `valid_cases / N`. Requires exact `case_id`, all 5 `_json` cells parsing as JSON arrays of objects, all required nested fields present with strict JSON types and allowed domains, nonnegative `unallocated_budget_usd`, positive funded `allocation_usd`, no duplicate placement/metric/comparison IDs, and nonempty textual `rationale`.
- **B. Allocation exactness:**
  - `exact_cases / N`: candidate funded placement set equals reference set with 0 duplicates and `$0.00` total absolute difference.
  - Placement precision `TP / (TP + FP)`, recall `TP / (TP + FN)`, F1 `2PR / (P + R)` over `(ad_variant_id, scope.scope_id)` keys.
- **C. Monetary accuracy:**
  - `allocation_amount_exact / allocation_amount_total`: exact `Decimal` equality on funded placements.
  - `unallocated_exact_cases / N`: exact `Decimal` equality against worked `unallocated_budget_usd`.
  - `budget_balanced_cases / N`: `sum(rollout allocations) + unallocated_budget_usd == request.budget_usd` (evaluated independently of reference matching; proposed test costs are excluded).
  - `total_abs_allocation_diff_usd`: sum of `|cand - ref|` across matched, missing, and additional placements.
- **D. Metric status accuracy:**
  - Separate accuracies and confusion counts (`expected->actual`, with missing reference entries recorded as `expected->__missing__`) for `primary.status`, `secondary.status`, `secondary.meets_limit` (`True`/`False`/`None`), and `comparisons_json[].status` (`analyzed`/`proposed`).
- **E. Metric value accuracy:**
  - Metric entry precision, recall, and F1; independent accuracy for `primary.{name, value, unit}` and `secondary.{name, value, unit, operator, limit}` over all `total_reference_entries` (omissions count as misses).
  - Worked-example extensions (`spend_usd`, `qualifying_outcomes`, `numerator`, `denominator`) are reported separately from documented contract fields.
- **F. Evidence ID matching:** Set-based micro precision, recall, and F1 over `evidence_refs_json[].source_id`, plus duplicate `source_id` and missing `detail` counts.
- **G. Comparison coverage:** Positive-case presence rate (`cand_positive` on `ref_positive` cases), overall P/R/F1, and separate `analyzed` vs. `proposed` P/R/F1, plus optional feasibility field accuracy (`estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline`).
- **H. Creative recommendation coverage:** Positive-case presence rate and variant-matched P/R/F1 reported separately from empty references.
- **I. Explanation structural completeness:** `nonempty_cases / N` (rejects empty or whitespace-only rationales; never grades by word count or text equality).
- **J. Semantic review status:** Explicitly tracked as `unreviewed_pending_independent_review` / `unverified_phase1` until independent review runs in later phases.

## 8. Matching Keys by Output Field

| Output Column | Matching Identity | Ambiguity Policy |
|---|---|---|
| `case_id` | Exact string `case_id` | Missing/duplicate/unexpected IDs flagged as batch errors |
| `allocations_json` | `(ad_variant_id, scope.scope_id)` | Duplicate keys flagged; order-insensitive |
| `unallocated_budget_usd` | Case scalar | Exact `Decimal` comparison + budget balance check |
| `decision_metrics_json` | Pass 1: `(ad_variant_id, scope.scope_id, primary.name, secondary.name)`. Pass 2 (remaining unique 1:1): `(ad_variant_id, scope.scope_id)` | Multiple unmatched entries sharing a placement emit `ambiguous_metric_match` (no positional pairing) |
| `creative_recommendations_json` | `ad_variant_id` (including `None` for new concepts) when 1:1 | Multiple entries sharing `ad_variant_id` emit `ambiguous_creative_match` |
| `comparisons_json` (`analyzed`) | Exact `comparison_id` | Duplicate `comparison_id`s flagged |
| `comparisons_json` (`proposed`) | Unique 1:1 when 1 proposed on each side; else unique normalized `(frozenset(arms), frozenset(varied))` | Remaining multi-item pairs emit `ambiguous_proposed_comparison_match` (never paired by array index) |
| `evidence_refs_json` | Set of `source_id` strings | Duplicate `source_id`s flagged; extra IDs not automatically called fabrications |
| `rationale` | Case scalar (4-point rubric scaffold) | Paraphrases pass structural check; semantic grading requires independent review |

## 9. Numerical Precision and Monetary Policy

- All candidate and reference JSON numeric cells are decoded with `parse_float=Decimal` (never passing through binary IEEE-754 floats) and non-finite constants (`NaN`, `Infinity`, `-Infinity`) are rejected at parse time.
- **Cent-level monetary policy (project engineering decision, not an official HackerRank scoring tolerance):** Monetary fields (`allocations_json[].allocation_usd`, `unallocated_budget_usd`, `comparisons_json[].estimated_cost_usd`, `available_for_test_usd`) must be finite, exact to the cent (`$0.01`, i.e., `dec == dec.quantize(Decimal("0.01"))`). Equivalent cent representations (`55`, `55.0`, `55.00`) match identically; sub-cent values (`55.001`, `55.0000000000000001`) are rejected structurally and never silently rounded into a match. Zero tolerance is applied to monetary exactness so a `$0.01` error is always detected.
- **Non-monetary measurements:** Metric `value` and `limit` fields in `decision_metrics_json` are **not** restricted to currency cent precision; they are compared with exact `Decimal` equality against the reference value without inventing an undocumented competition tolerance.
- Non-finite numbers (`NaN`, `Infinity`, `-Infinity`), booleans masquerading as numbers, and strings masquerading as numbers or booleans are rejected structurally.

## 10. Empty Arrays, `null`, and Measured Zeros

- **Empty arrays (`[]`) vs. missing cells:** `[]` is a valid empty array; `""` or missing cell fails structural validation. When both reference and candidate arrays are empty (`tp = fp = fn = 0`), P/R/F1 is reported as `None` (`N/A`) with `positive_support = 0` so empty rows never inflate positive-case performance.
- **Explicit `null` vs. absent key:** Removing a required key (e.g., omitting `secondary.meets_limit`) fails structural validation; providing `"meets_limit": null` is valid.
- **Measured `0` vs. `null`:** `0` / `0.0` is a measured zero (e.g., `0/30 = 0.0%` misrouting in `case_24`); `null` means undetermined/pending/unavailable. The scorer strictly enforces `0 != None`.
- **Zero funded placements:** `allocation_usd <= 0` is rejected in `allocations_json`.

## 11. Structural vs. Semantic Correctness

A structurally valid JSON row with legal statuses and a nonempty rationale is **not** automatically correct. Conversely, a paraphrased rationale or alternative creative phrasing is **not** automatically wrong merely because its prose differs from `sample_output.csv`. Four rationale rubric criteria (`goal_and_outcome`, `binding_constraint_or_alternative`, `budget_reconciliation`, `condition_for_change`) award 1 point each (or explicit `"N/A"` with a reason) only through independent review, never via word counts or string equality.

## 12. Worked-Answer Disagreement vs. Business-Rule Failure

Phase 1 compares candidate rows against worked sample outputs and checks structural/budget-balance invariants. A candidate allocation, extra evidence ID, or proposed test that differs from `sample_output.csv` is recorded as a **reference mismatch**, not automatically declared a business-rule violation or fabrication. Independent feasibility verification against SQLite scopes, limits, and cutoffs belongs to Phases 2–7.

## 13. Checks Implemented in Phase 1

- Strict CSV header, duplicate-header, and 1:1 sample pairing validation.
- Deterministic connected-component grouping, manifest freezing, SHA-256 input fingerprinting, and read-only verification.
- All 8 output columns validated for JSON shape, strict types, allowed enums, and monetary/balance arithmetic.
- Field-level diagnostic comparison against worked references with positive-support separation and aggregate-only hold-out mode.
- Development self-test with 3 positive controls (identity, order invariance, paraphrase) and 4 controlled corruptions (status, `$0.01` balanced allocation, evidence ID, whitespace rationale).

## 14. Checks Deferred to Later Phases

- Database existence of `evidence_refs_json[].source_id` (Phase 2).
- `reported_on <= as_of` and `effective_on <= as_of` cutoff compliance (Phase 2).
- Raw metric recalculation from SQLite snapshots and split-arm pooling (Phase 3).
- Independent feasibility checking of alternative allocations against eligibility, caps, and limits (Phase 4).
- Multimodal creative verification of timestamps, image details, and audio/copy claims (Phase 5).
- Agent tool-trace provenance replay and independent semantic review of rationales and causal claims (Phases 6–8).

## 15. Regression Rule

**Project-wide regression rule (PLAN.md Section 6):**

> A change that improves label or status accuracy while reducing allocation correctness, evidence support, creative/comparison coverage, or explanation quality does not automatically pass. Such a regression must be rejected and investigated.

Every reported iteration must record in `code/evaluation/metrics_history.md`:
1. What changed.
2. Why it changed.
3. Which measured failure motivated it.
4. The metric before.
5. The metric after.
6. Whether the change was retained or reverted.

## 16. How to Reproduce Verification and Self-Tests

Run from the repository root:

```bash
python code/evaluation/split.py --freeze --seed 20261213
python code/evaluation/split.py --verify --seed 20261213
python code/evaluation/score.py --self-test --split dev
python -m unittest discover -s code/tests -p "test_phase1*.py" -v
```
