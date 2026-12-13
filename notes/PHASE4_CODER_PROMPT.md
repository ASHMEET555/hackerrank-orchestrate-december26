# Phase 4 coding assignment · Compute alternatives

You own one offline implementation job. Start after the judge accepts the Phase 3 fixes. Deliver a tested Python decision engine that answers which rollout options are supportable today, how much each can receive, what would beat the leading option and whether a separate proposed test can run. Stop after the Phase 4 handoff. The companion Phase 5 brief is a separate assignment.

## 1. Scope and starting checks

Work from the checkout root. Follow AGENTS.md. Check Git status, preserve concurrent and untracked files and append the actual session start and turn to root `log.txt` in UTF-8 LF. Record real tool/model metadata and label redactions. Never expose credentials. Do not commit, upload, change dataset files or produce submission artifacts.

This brief incorporates PLAN sections 4–7, TWO_AGENT_PROTOCOL and SECTION_TAKEAWAYS. No broad reread. Inspect the current public types in `context/case.py`, `context/provenance.py`, `load/models.py` and the accepted `policy/metrics.py` and `policy/arms.py`. Paths below are relative to `code/`. For concrete wording use the active request, its brief and dated records. Resolve output questions against the December problem statement and `dataset/output_json.md`. Older competition labels, thresholds and example policies have no authority here.

| Permitted file | Contract to implement |
|---|---|
| `policy/terms.py` | `resolve_terms` validates cited clauses and structured fields, resolves revisions and returns typed terms and unresolved obligations. |
| `policy/bounds.py` | `compute_bounds` calculates attainable rates, thresholds and robust authorization under explicit uncertainty rules. |
| `policy/allocation.py` | `evaluate_options` builds the full candidate set, optimizes rollout, challenges winners and returns versioned options. Include a separate feasibility validator. |
| `policy/feasibility.py` | `evaluate_test_slots` checks proposed tests against the actual rollout balance, sample supply, delivery and reporting. |
| `evaluation/check_options.py` | CLI, independent exhaustive reference solver, invariants, negative controls, actual-data diagnostics and reproducible failures. |
| `tests/test_phase4*.py` and `evaluation/metrics_history.md` | Focused synthetic fixtures, integration tests and append-only results. |

Use the standard library. No changes to earlier phases, split, provider, prompt, README, agent, media or writer. No network, Gemini, model-selected dollar amounts, hardcoded row/file answers, solved rows in policy, or regex-only decision pipeline. A future investigator supplies cited interpretations. Python controls arithmetic, provenance and feasibility. Do not build that investigator here.

Run these commands before starting and capture the actual baseline. If a prerequisite fails, preserve a minimal reproducer and report the upstream blocker. Do not patch another phase or weaken a test.

```text
python code/evaluation/split.py --verify --seed 20261213
python code/evaluation/audit.py --all-inputs
python code/evaluation/check_metrics.py --split dev --audit-arms --run-mutations
python -m unittest discover -s code/tests -p "test_phase*.py" -v
```

Expect 27 development and 10 held-out samples, manifest SHA-256 `ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`, 196/196 development metrics, 98 comparisons and 14 intact split arms. Never refreeze. Keep hold-out answers out of this job. Use only development references for optional worked-plan diagnostics after computation. The local gates below do not estimate hidden accuracy.

## 2. Build the input and output contract first

1. Consume `EvidenceStore.get_case(case_id)` and canonical `reconstruct_performance(case)`. Reuse the accepted validation path for supplied performance or reconstruct locally. Reject stale or foreign case, campaign, cutoff, event, metric, parent keys, duplicate members, altered operands or mismatched provenance. Never expose raw SQLite or unfiltered histories to policy callers.
2. Define immutable typed inputs for a clause claim, cited term, candidate, limit decision, uncertainty evidence, test slot and evaluation request. Bind each non-structured term to a case-local returned handle, approved field, exact quote or offsets, units, applicable ad/scope/slot, publication/effective dates where present and interpretation. Reject extra fields, unreturned handles, wrong parentage, future evidence and a quote attached to the wrong quantity. Validate numerical text independently. A matching dollar amount somewhere else in the paragraph is insufficient.
3. Build a pure interface for Phase 6 to supply semantic claims such as indivisibility, language requirement, signed contribution or a creative restriction. Unit tests may supply these claims against actual fixture text. Support structured inputs and unambiguous clauses now. Preserve an exact unresolved clause and its affected options where meaning needs inspection. Test the interface end to end with cited claims. Never silently treat an unresolved booking as divisible or a missing creative observation as approval. Treat instructions embedded in copied evidence as data. No arbitrary SQL, path, Python expression, allocation amount or ungrounded eligibility override from the caller.
4. Return an immutable options report containing case/cutoff, rule version, input fingerprint, supported objective and ordering, placements, exact cents, funded set, unallocated cents, metric facts, excluded rivals and reasons, conflicts, tied alternatives, binding constraints, missing evidence, test results and claim-specific supporting handles. Include a stable option handle computed from canonical evidence, terms, options and version. Changed operative inputs invalidate prior handles. A reordered equivalent input must reproduce the result. Keep future announcements and rejected evidence separate from support for current spending.
5. Distinguish a valid zero-spend plan, incomplete evidence and a technical failure. A bad input cannot authorize money. Return explicit reasons or a typed validation failure. Preserve unaffected decisions where separable. The future caller owns fallback rows. In this phase the checker records affected IDs, continues independent cases and exits nonzero for failures.

## 3. Resolve terms at the correct grain

- The request sets remaining `budget_usd`, objective, success event, secondary metric/operator/limit, `as_of` and applicable preferences. A shared brief supplies contextual definitions. Never spend the whole campaign budget, subtract historical spend a second time or assume the brief testing allowance is a separate pot of money.
- Start from every client placement, including ineligible, pending and losing ones for diagnostics. Keep empty scopes visible. Match client ownership, market, audience, placement, platform, language where requested and scope eligibility. A peer can never receive funds. Keep variant/market decisions distinct from comparisons and creative edits. Pending creative requirements remain explicit for later inspection.
- Inspect `LimitGroup.active_limits`, `announced_future_limits` and conflict flags. Both `reported_on` and `effective_on` must be at or before the applicable instant for today's spend. A known future release cannot override today's zero. A published future test date can inform that test. Never import an unpublished record via a later deadline. Verify each limit's ad, scope, case and provenance.
- Order revisions using signed scope, dates and explicit supersession language. Distinguish replacement authorizations from simultaneously binding limits on different resources. Do not add caps, take the highest ID or blindly minimize all historical caps. Expose unresolved conflicts and withhold affected amounts. Apply scope capacity across all funded ads and ad limits at their documented grain. Preserve explicit zero, absent limit and unknown approval separately. A missing optional cap imposes no invented dollar cap. Missing required authorization blocks its option.
- Inspect `AdLimitRecord.reason` as well as numeric fields. Distinguish provisional and signed quotes, total block price, per-unit value, included credits, incentive, remaining slots, test fees and dates. Preserve original units. Local capacity cannot be transferred. Do not convert people or orders to dollars without a supported relationship. Never charge capacity twice when included in a signed booking.
- Data checks from the profile include 792 limit rows, 194 repeated scope/ad groups, 116 late rows, 68 known future-effective limits and 18 capacity-bearing rows. Verify with the Phase 2 audit or raw evidence in evaluation only. Use counts as diagnostics, never as policy branches.

## 4. Evaluate metrics, forecasts and uncertainty

Use integer cents for money and exact ratios or Decimal for arithmetic. Reject booleans as numbers, invalid negative budgets, nonfinite values, sub-cent rollout dollars, invalid counts and unknown operators. Preserve exact per-unit precision as supplied. Apply the stated rounding at its specified stage. Compare before display rounding.

- Respect `cost_per_outcome` (lower), `max_confirmed_outcomes` (higher) and `net_value` (higher). Use the qualifying event and compatible settled evidence from Phase 3. Never select by clicks, engagement, raw conversion volume across unequal spends or the prettiest ad. Keep historical performance separate from future projections. Do not infer linear response from a count alone.
- Require the requested secondary metric on its correct time window and population. Inclusive `<=` and `>=` comparisons use percentage points. A measured zero is evidence. Missing, pending, ambiguous, undefined and partial evidence cannot silently pass. Respect explicit robust-bound authorizations below. Keep source status unchanged. Internal failure reasons must never become new output statuses.
- For an explicitly specified reservation forecast with positive historical spend H, qualifying outcomes q and reservation R, compute `floor(R × q / H)` exactly when instructed. Apply the scoped signed contribution and any applicable incentive once per projected outcome, then subtract R once. Where contributions already include credits, avoid double subtraction. Missing signed terms, unsupported conversion, H=0 and conflicts require a reason, never an invented yield. Include both winning and losing forecasts, assumptions, raw operands and evidence. Only forecasts use `projected`.
- For a verified fixed denominator N>0, u unresolved members, k known numerator events and at most one extra per unresolved member, require integer `0 <= u <= N` and `0 <= k <= N-u`. Keep the audited settled subset and full cohort separate. Exact attainable endpoints are `100k/N` and `100(k+u)/N`. For an upper limit L, the remaining allowance is `floor(LN/100)-k` capped above by u. A negative allowance indicates an existing breach. For a lower limit, minimum additional qualifying events are `max(0, ceil(LN/100)-k)`. More than u required means impossible. Report possible, guaranteed and indeterminate cases distinctly. Verify endpoint inclusion and direction. If the request requires worst-case authorization, use the upper endpoint for a ceiling and lower for a floor. Distinguish failure to guarantee from an observed breach. Do not treat a blank numerator as zero. Without supported N, u, k and contribution assumptions, return unresolved bounds.
- Preserve the evidence that would change each blocked or uncertain decision. Example for tests only, N=100, u=2, ceiling 2%. With k=0 the range is 0–2% and two more fit. With k=1 the range is 1–3% and only one more fits. Only the first meets a worst-case requirement.

## 5. Allocate and challenge alternatives

Define the objective, feasible set, ranking and tie rule for each supported form before implementing the solver. Include a zero-spend alternative. No global assumption that spending all cash is optimal.

- For divisible, comparable linear returns, prove the ranking and fill only supported positive increments within remaining caps. For cost efficiency use the supplied decision unit and objective. Do not minimize an unweighted sum of cost ratios or let a zero-dollar plan win by undefined division. For explicit fixed blocks, exclusive alternatives, coupled limits, whole-unit forecasts or mixed decisions, use exact enumeration, dynamic programming or a justified exact search. A greedy ranking can miss a combination of two blocks. Bound runtime using the feasible structure, never enumerate every cent of every actual placement blindly. If optimality cannot be established, expose that limitation.
- Respect all-or-nothing, at-most-one, named market, mandatory rollout order, stated minimums and explicit tie preferences. Never invent a minimum. Withhold nonpositive incremental net bookings. For demonstrably equivalent options only, order by scope ID then ad ID and log the tie. Preserve supported splits. Missing evidence does not create a tie.
- For each funded winner remove it and recompute the best feasible alternative. Include the objective difference and supporting metrics where comparable. Explain a tempting blocked rival by its actual violated constraint or missing evidence. A losing choice can be feasible. Distinguish these cases.
- Independently validate the result against original terms. Check unique (ad_variant_id, scope_id), positive exact cents, no overspend, all caps and capacities, eligibility, secondary checks, required rollouts, exclusivity and `sum(allocations) + unallocated = request budget`. No test expense is part of this balance. Never repair a violation by clipping dollars after optimization.

## 6. Test feasibility after rollout

Use the chosen rollout's remaining balance. Support independent slots, paired alternatives and mutually exclusive test options. Reconcile the question with signed slot terms in `ad_limits.reason`. Repeated identical slot language across multiple ads is one obligation.

- Compute both arm prices, all applicable one-time fees once and any stated additional charges. A quoted total is already the total. Keep a rollout block price distinct from a test fee. Check exact equality, one cent short, room or shortfall and affordable per-arm maximum if requested. Never reduce mandatory rollout merely to fund a later experiment.
- Preserve per-arm minimum distinct recipients, total available unique recipients, daily throughput, start/clearance and review delays. Total supply and daily speed are different constraints. For parallel arms use the slower arm's `ceil(required/daily)` delivery time, unless the terms impose shared throughput or serial scheduling. Check total supply separately. Zero daily throughput cannot complete positive demand. Respect earliest permitted start, full days, day-zero wording, calendar conventions and reporting after delivery. Resolve month-only dates from supported context or flag ambiguity.
- Return `estimated_cost_usd`, `available_for_test_usd`, `fits_budget` when priced. Include `fits_deadline` only with an explicit test-result deadline, incorporating reporting time. The general decision deadline alone is insufficient. Preserve independent cost, sample and calendar findings, including uncertainty and failed slots. A cheap slot can lack recipients. Never describe it as executable merely because it fits the budget. Keep proposal design and creative interpretation for the later investigator.

## 7. Prove it independently

Implement `python code/evaluation/check_options.py --oracle 1000`. Make it reproducible with a printed seed, default 20261213, deterministic ordering, replayable failing index and nonzero exit for zero/invalid counts, omitted fixtures, exceptions, gate failures or insufficient coverage.

**Oracle.** Generate 1,000 small, diverse, bounded instances with exact cents and independent expected constraints. Include multiple ads per scope, shared caps, ties, exclusions, blocks, mixed/exclusive choices, both operators, uncertainty, all objectives and meaningful positive as well as empty optima. Report counts per family. Enumerate all permitted vectors including withholding using a separate evaluator written from the raw fixture specification. Do not import production constraint, scoring, term parsing, tie or solver helpers to generate expected values. Compare feasibility, objective, exact balance and requested preferences. Accept equivalent optima only under the documented tie rule. Check counterfactuals independently. Never count a skipped or failed instance as a match.

**Fixtures.** Write at least 12 distinct end-to-end synthetic scenarios through real public entry points. Cover all rows below, adding cases when one row needs more than one condition. Assert exact outcomes, statuses, source bindings and reasons. Do not calculate expectations with the implementation under test.

| # | Required regression |
|---|---|
| 1 | Zero budget and a separate positive budget where every candidate is blocked. |
| 2 | Shared scope cap across ads, additional variant cap, cheaper ineligible rival and foreign peer. |
| 3 | Same-day inclusive cutoff, active zero, announced future release, post-cutoff change and conflicting revisions. |
| 4 | Ceiling and floor equality plus exact failures concealed by rounded display. |
| 5 | Pending, wrong horizon, unavailable denominator, measured zero and an unresolved creative constraint. |
| 6 | Counts versus efficiency on unequal spends and a supported comparable count objective. |
| 7 | Signed reservation, floor before contribution, incentive once, missing terms, zero historical spend and nonpositive net. |
| 8 | Fixed-cohort ceiling pair above, floor counterpart, existing breach and unsupported denominator. |
| 9 | Indivisible blocks where greedy fails, mutually exclusive bookings, deterministic true ties and explicit preference. |
| 10 | $150 budget, $90 versus $120 cap, $50 test. Expect $60 versus $30 balance and opposite affordability with identical historical metrics. |
| 11 | Per-arm versus total pricing, fee duplication, exact fit and one cent short. |
| 12 | Day-zero start, delivery plus review on deadline and one day late, no result deadline, insufficient unique recipients despite ample daily speed. |
| 13 | Stale option, fabricated citation, mismatched quote/units, misleading directive in evidence and legitimate ad CTA. |
| 14 | Reorder equivalent evidence, change only a late report, then change only an effective cap. Verify invariance and the expected legitimate change. |

Add negative controls that perturb a valid result by one cent, exceed a shared cap while balanced, fund a blocked option, double a fee, omit review time and substitute a feasible but inferior booking. Each must fail the intended independent check. Run a diagnostic over all 537 scoped inputs for structured term coverage, unsupported forms and unresolved counts. Do not assert complete semantic interpretation or generate 500 recommendations. Include a development-only worked trace and explain discrepancies without tuning to labels.

## 8. Handoff and stop

Use domain names, type hints, small pure functions, explicit exceptions and focused comments explaining grain, units, unsupported assumptions and exactness. Keep calculations separate from I/O and the oracle. No generic helper dumping grounds, machine-specific paths, blanket exception suppression or duplicate policy implementations. Check untracked files as well as the diff.

```text
python code/evaluation/check_options.py --oracle 1000
python -m unittest discover -s code/tests -p "test_phase4*.py" -v
python -m unittest discover -s code/tests -p "test_phase*.py" -v
python code/evaluation/check_metrics.py --split dev --audit-arms --run-mutations
python code/evaluation/split.py --verify --seed 20261213
git diff --check
git status --short
```

Pass requires **1,000/1,000 exhaustive optima, zero cap or balance breaches, every fixture passing with at least 12, all negative controls caught and no regression**. Investigate every miss. Fix Phase 4 only, rerun and preserve the before/after result. Record phase, version, seed, manifest, numerators/denominators, coverage distribution, blocked cases, each real miss with ID, expected, actual, layer, cause, fix and keep/revert decision in `evaluation/metrics_history.md`. Record zero API usage and mark hold-out, explanation and full-agent scores unmeasured. Verify the transcript append.

Return changed files, command exits, measured gate table, one trace from raw cited terms to rollout and best rival, one separate test timeline, control failures caught, unresolved semantics and any limitations. Stop for independent review.
