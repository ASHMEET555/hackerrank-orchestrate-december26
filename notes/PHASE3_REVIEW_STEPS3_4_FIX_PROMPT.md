# Phase 3 review fixes · Steps 3 and 4

Complete these targeted fixes, document measured results and stop for review. Preserve the frozen split, read-only dataset and Phase 3 boundaries. No API calls, allocation implementation, submission or hardcoded case answers. Follow AGENTS.md logging. Changes may touch policy/arms.py, policy/peers.py, narrowly required shared Phase 3 validation, evaluation/check_metrics.py, relevant Phase 3 tests and metrics_history.md. Preserve existing passing behavior and unrelated work.

## 1. Validate supplied performance reports

reconstruct_arms and assess_peers currently trust optional performance. A real-data in-memory reproduction using case_412 and replace(perf, case_id='foreign') was accepted by reconstruct_arms. Validate case, campaign, cutoff, request metric definitions, exact delivery membership, identity and lineage before either consumer trusts precomputed results. Verify calculated operands and values or consume a safely validated canonical reconstruction. A same-case header alone cannot prove authenticity. Test foreign headers, omitted/extra deliveries, swapped source IDs and tampered values. Clean cached input must remain equivalent to a fresh reconstruction. Raise explicit errors. Keep validation reusable and avoid duplicating implementations.

## 2. Bring peer selection up to the repaired client rules

peers.py duplicates outcome/secondary selection and retains the defects repaired during Step 2. _select_peer_outcome_series coalesces same-date equal-count reports with contradictory full/partial definitions. assess_peers accepts a single visible secondary window without checking a horizon explicitly named by the requested metric. Fix both with category-aware shared selection where practical. Preserve peer-specific provenance. Add regressions for contradictory definitions and seven-day requests with only a three-day observation. Preserve observations while withholding unsupported full-window conclusions.

## 3. Make benchmark compatibility consistent with its evidence

_compare_peer_to_client_scope computes primary_benchmark_comparable without the measurement-window assessment. Ensure primary benchmarking establishes its own outcome measurement period and population compatibility. Secondary windows alone do not establish primary windows. Missing primary-window evidence must not become affirmative comparability. Avoid importing secondary requirements unrelated to the primary measure. Return measure-specific blocking reasons consistent with each boolean. Test aligned primary evidence, mismatched primary periods and unknown periods, independently from secondary compatibility.

## 4. Strengthen the independent peer audit

Confirmed reproduction from repository root, with imports from code:

    def corrupt(cid, case, performance):
        report = assess_peers(case, performance=performance)
        return replace(report, peers=tuple(
            replace(peer, spend_usd=Decimal('999999'), context_comparisons=())
            for peer in report.peers))

    audit_all_inputs_metrics_and_arms(
        Path('dataset'), store=EvidenceStore(Path('dataset')),
        peers_override=corrupt)

Observed passed=True and zero failures. The checker currently checks peer ID sets and missing-secondary flags without validating peer arithmetic or context coverage.

Independently derive each peer's expected visible reports, revision selection, operands, spend, event/metric/window, statuses, exact ratios, rounded values, limit check, supporting provenance and expected client-scope comparison membership from raw records. Detect duplicate peers, missing contexts and corrupt comparison flags/reasons. Verify duplicate multiplicity rather than sets alone. Do not call production selection or compatibility functions to generate expected values. When semantic alignment cannot be established independently, report that limit explicitly and enforce structural and conservative guardrails rather than claiming semantic correctness.

Add independent in-memory mutations for peer spend, outcome count/value, secondary value, selected report ID, missing/duplicate peer, removed context and unjustified comparability. Require a clean positive control and an intended failure for each mutation. Keep the existing five mutation controls. Make failures return nonzero through the CLI. Actual evidence facts and provenance must both be checked.

## 5. Maintainability and verification

Retain typed immutable results, exact arithmetic, source-specific errors and comments explaining invariants. Split long selector/comparison routines when needed to make each guard directly inspectable. Avoid cosmetic rewrites. Comments must describe behavior actually enforced by code. Do not claim all edge cases are covered or hidden-label accuracy is measured.

Run from repository root:

    python code/evaluation/split.py --verify --seed 20261213
    python code/evaluation/audit.py --all-inputs
    python code/evaluation/check_metrics.py --split dev --audit-arms --run-mutations
    python -m unittest discover -s code/tests -p "test_phase*.py" -v
    git diff --check

Preserve 196/196 dev entries, 98 comparisons, 196 arms, 210 assignments and all 14 split arms, zero duplicated spend, wrong secondary selection, late/foreign evidence or peer contamination. Record actual denominators for new peer checks, expected uncertainty, every mutation result and zero API usage. Existing suite has 62 tests at review. Add focused regression tests and report the new total. Review untracked files directly because normal git diff omits them. Return changed files, exact command exits, before/after reproductions, gate results and unresolved limitations. Stop before Phase 4.
