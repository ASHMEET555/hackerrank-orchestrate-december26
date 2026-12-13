# Phase 4 targeted review fixes for steps 2 and 4

Fix only the issues below, update focused Phase 4 tests and metrics_history.md, append the actual turn to log.txt per AGENTS.md, run the gates and stop for review. Preserve dataset, frozen split and other phases. No API calls or submission output.

## 1. Bind quantities and claims to their real authority

In terms.py, _validate_numeric_value_in_quote only checks that a number appears somewhere in the quote. _validate_claim checks target IDs independently against case membership but does not bind the cited record to that target.

Confirmed on case_01 using a ClauseClaim of type signed_contribution, source ad-limit_01.reason, its full exact quote, USD value Decimal('55'), and target ad_13/scope_110. resolve_terms accepted the claim even though the source is the $55 spend approval for ad_12/scope_110. This both transfers authority to another ad and converts a spending cap into contribution.

Check source parent links against every applicable target. A placement-local record cannot authorize another placement or silently become case-wide through omitted targets. Validate quantity role, unit, qualifier and claim type against the quoted clause. Mere numeric occurrence is insufficient. Explicitly unresolved semantic interpretations must not authorize financial changes. Keep the later model interpretation interface but enforce independent numeric binding. Reject conflicting claims, fabricated dates and unsupported authority. Add separate negative regressions for wrong ad, scope, omitted target, cap-as-contribution and multiple different quantities in one valid quote. Include a correct signed-contribution positive control.

## 2. Preserve distinct binding resources and meaning in limits

_resolve_limit_group automatically supersedes all earlier rows by dates and coalesces equal cap/capacity ties while ignoring reason. Distinguish revisions from simultaneously binding resource constraints using their supported scope and supersession evidence. Equal numeric caps do not make contradictory signed contribution, booking or timing terms equivalent. Preserve and report ambiguity instead of choosing the lowest ID's reason. Add one independent concurrent-resource fixture and one equal-numbers/conflicting-reason fixture. Keep documented genuine revisions working.

## 3. Validate all forecast operands before arithmetic

Confirmed compute_reservation_forecast accepts historical_qualifying_outcomes=True, historical spend Decimal('1'), reservation_cents=100, contribution Decimal('2'), confirmed source and net_value objective. It produces one projected outcome and $1 net value.

Require non-boolean nonnegative integer historical outcomes, supported objectives, strict boolean policy flags and finite supported monetary values before calculation. Validate supplied operands even on unavailable-result branches. Apply the same strict input discipline to bounds, including requires_worst_case. Add invalid boolean/count/type tests and clean floor/incentive controls.

## 4. Correct evaluator coverage and negative controls

The independent brute-force enumerator currently uses whole-dollar increments. Keep that diagnostic if useful but add genuinely exhaustive small cent-grid instances with sub-dollar budgets, prices and caps. Report their denominator and require exact optima. Include fractional rates and tie cases. The 1000/1000 claim must identify the grid actually verified.

nc4 and nc5 change the fee/review input and observe production outputs. Those are useful sensitivity tests, but they do not show that an independent checker detects a corrupted result. nc6 compares a manually constructed inferior booking to the oracle outside the actual report-verification path. Add independent result verification and feed it corrupted fee, completion date and inferior-plan reports. Preserve the original raw inputs. Require an intended failure with field-specific reason and a clean positive control. Do not use production cost/calendar/optimization helpers to generate expected values.

The 537-case diagnostic invokes resolve_terms with no claims. Label its coverage as structured-input feasibility only. Count unresolved or unassessed prose obligations separately from mathematical violations. A funded diagnostic row must not be described as a fully supported real-data recommendation. No need to implement Phase 6 extraction here. Add the required development-only cited-term trace and show that financial text missing from structured fields remains explicitly pending semantic interpretation.

## 5. Acceptance

Run check_options.py --oracle 1000, all test_phase4*.py tests, complete test_phase*.py suite, split verification and git diff --check from repo root. Preserve all existing valid gates and require every new regression and corruption control to pass. Record actual before/after numbers, covered grids, controls, limits, zero API usage and unmeasured full-agent accuracy. Inspect untracked files directly. Return the changed files, exact command exits, one corrected citation trace, new negative controls and any remaining uncertainty. Stop before Phase 5.
