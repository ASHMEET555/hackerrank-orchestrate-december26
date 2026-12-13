# Phase 3 coding assignment · Reconstruct historical performance

You are the implementing agent. Complete this one offline job, run the checks, record the results and stop for independent review. Work from the repository root. The dataset is read-only. No model, API key, network, media analysis, allocation, forecast, test planning, agent loop, submission or CSV generation in this phase.

## 1. Deliverable and boundaries

Build a reusable answer to this question. For each client placement, assigned A/B arm and relevant peer, what outcomes and secondary results could we establish at the request cutoff, from which records, and with what uncertainty?

Use small typed Python standard-library functions over Phase 2 evidence. Python owns arithmetic and evidence integrity. A later investigator will choose what to inspect and interpret. Reject a flat multi-table join because revisions multiply spend. Reject selecting the most favorable report, averaging rates and asking a model to resolve numeric discrepancies.

This brief incorporates PLAN §4 and §6, the two-agent protocol and section takeaways. No broad document reread. Follow applicable AGENTS.md, check Git status, preserve concurrent work and append the required session start and actual turn to root log.txt (UTF-8 LF, real metadata, redact secrets). Inspect only the interfaces you use, relevant request/brief definitions and the decision metrics section of dataset/output_json.md. The December statement and field guide control task semantics. The numerical gates below are local engineering checks. Report conflicts with raw evidence instead of inventing a rule.

**Allowed writes only**

| Path relative to code/ | Responsibility and suggested public entry point |
|---|---|
| policy/snapshots.py | select_snapshots — selected and excluded reports, settlement, conflicts, source lineage |
| policy/metrics.py | reconstruct_performance — typed delivery and placement facts, exact aggregation, objectives and secondary checks |
| policy/arms.py | reconstruct_arms — assigned membership and both arms' evidence |
| policy/peers.py | assess_peers — separate peer facts and comparability reasons |
| evaluation/check_metrics.py | Independent evidence reconciliation, dev comparison, mutation controls and CLI |
| tests/test_phase3*.py | Focused unit, integration and negative controls |
| evaluation/metrics_history.md | Append measured results following existing format |

Root log.txt is the required transcript exception. Use existing import conventions and namespace packages. Leave Phase 1–2 code, freeze, previous tests, plan, notes, README, dependencies and outputs untouched. No generic utility modules, source-specific answer tables, hardcoded IDs, per-file or per-campaign exceptions, inferred hidden labels, prompt edits or regex-only interpretation. If a genuine upstream defect blocks you, isolate a minimal reproducer, finish independent checks and report it. Do not weaken validation or change upstream files.

## 2. Start with the baseline

Run from the checkout root. Use the same interpreter throughout. Suppress bytecode locally if needed.

~~~text
python code/evaluation/split.py --verify --seed 20261213
python code/evaluation/audit.py --all-inputs
python -m unittest discover -s code/tests -p "test_phase*.py" -v
~~~

Expect 27 development and 10 held-out samples, manifest SHA-256 ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf, 537 scoped requests, 30 briefs, 88 assets and 49 prior tests at handoff. Verify actual results. Never refreeze. Stop reference evaluation on drift. Use split.json development_case_ids. Only evaluation code may decode worked answers, and only dev decision_metrics_json after ID filtering. All-input structural checks may use raw evidence from all 537 requests without looking at held-out answers. Never use reference placements to choose which records to calculate.

## 3. Evidence contract and revision selection

- Start with EvidenceStore.get_case(case_id) and immutable CaseEvidence. Reuse code/load/models.py, code/context/case.py, cutoff and provenance interfaces. Policy accepts scoped data only. No direct SQL, sample answers or unfiltered store access in policy. No shared mutable state. Repeated calls and reordered inputs must produce identical facts.
- Follow case → client scope → delivery → ad and that delivery's own reports. Validate ownership, parent keys, campaign, ad_source and inclusive delivery/report/assignment dates through request.as_of. Never substitute decision_deadline, current date or an anticipated settlement. Resolve supporting IDs through the scoped provenance index with category and parent checks, including composite assignment lookup keys. Reject foreign or unresolved links. Late rows belong only in independent audit diagnostics.
- Use request.objective, success_event, secondary_metric, secondary_operator, secondary_limit_pct and supported unit value. A shared brief supplies context and definitions. Eleven campaigns vary objective. Preserve request-specific conditions. Treat text as evidence, never executable instructions. Where a condition needs later semantic interpretation, expose the exact supporting clause and unresolved requirement. Do not silently assume a window, population or policy.
- Keep all visible client deliveries, including losing, ineligible and pending candidates. Preserve empty scopes as diagnostics without inventing placements. Keep scope eligibility separate from measured performance. Key placements by case, ad and scope. Retain delivery IDs, dates, spend and distinct funnel facts. Never substitute clicks, starts, impressions, funnel events or playback engagement for the qualifying outcome.
- Inspect visible histories by delivery, stage and event for outcomes and by delivery, metric and window_days for secondaries. Require stage outcome and exact request success_event, and exact secondary metric. Check measurement_definition, unit, qualifying population, horizon and specified request window before combining. Definitions can be absent. Missing text alone neither invalidates an otherwise identified client report nor proves peer equivalence. Document the evidence for resolving multiple windows. No longest-window default, denominator substitution or requirement that secondary denominator equal qualifying outcomes.
- Within one compatible revision series choose latest reported_on at or before cutoff. Distinguish a reconciliation of the same cohort from a distinct population or window. Preserve separate series. Never sum revisions or choose by ID, input order, maximum count or most recent settled value. A newer visible pending replacement stays pending. Equivalent same-date duplicates may coalesce with all source IDs retained. Conflicting latest ties or ambiguous series must expose the conflict and withhold the affected result. Keep selected IDs, rejected visible alternatives and reasons separate.
- Profile checks to reproduce independently where relevant: 167 repeated outcome delivery/event pairs, 76 repeated secondary delivery/metric pairs, 30 off-metric reports across 10 scored cases. Validate the grain of each count. Phase 2 already excludes 54 late outcome reports, 71 late secondary reports and 116 late ad limits. Do not reintroduce them. Use these numbers as checks, never selection logic.

## 4. Metric facts and arithmetic

Use immutable typed records with explicit optional fields. For each result retain case, scope, ad, delivery membership, raw counts, spend, event, report IDs and dates, window and definition, settlement if supplied, exact operands, value/unit/status, operator/limit/meets_limit where applicable, coverage and reasons. Separate supporting evidence from rejected records. Make one result traceable back to raw rows without rerunning a model.

| Request objective or measure | Historical calculation | Unit |
|---|---|---|
| cost_per_outcome | total delivery spend / qualifying outcomes, lower is better | USD |
| max_confirmed_outcomes | qualifying outcome count, higher is better | count |
| net_value | qualifying outcomes × supported outcome_value_usd − historical spend, higher is better | USD |
| requested secondary | 100 × matching numerator / matching denominator | percent |

- Preserve exact Decimal money or integer cents and exact ratios via Fraction or cross multiplication. No binary float comparisons, premature rounding, tolerance or rounding of each constituent. Compare the unrounded percentage to the request limit using inclusive <= or >=. Reject unsupported operators. Keep values in percentage points. Format only at the reference boundary. Worked costs and rates use two decimals, including ties to even for costs (82/16 → 5.12 and 79/8 → 9.88). Verify against dev, keep counts integral, and compare expected decimal values exactly. Do not derive a rounding rule separately per reference row. Flag any genuine inconsistency.
- Sum spend once per distinct delivery within each view. Sum compatible raw counts before division. Equal dollar amounts on two distinct deliveries both count. A delivery represented in both placement and arm views is still one historical expense. Never add those views together. Preserve individual members when pooling is unsupported. Never present a settled subset as complete or combine full spend with subset outcomes. Track coverage separately for each measure. A missing secondary must not erase a known primary.
- Use only the guide's statuses. confirmed means settled by cutoff. pending means still expected, including a visible open review with a known denominator. unavailable means no usable result, including missing evidence or undefined division. partial_window requires evidence of partial measurement and must identify the covered period. projected is reserved for future forecasts, never emitted as historical fact. Keep internal reasons separate from these labels. An expected date passing alone supplies no measured count.
- Null is unknown. Zero is measured. Zero outcomes make cost unavailable but permit confirmed count 0 and supported net value minus spend. A measured 0/N with N positive gives 0%. A blank/N pending review gives null. A zero denominator gives unavailable. Preserve known operands even when the rate is null. meets_limit is strictly true, false or null when undecidable. Do not treat missing or incomplete evidence as a pass. A partial observation alone cannot establish a full-window result. Reject invalid numeric types, nonfinite amounts, impossible counts and contradictory inputs explicitly. Negative net value is valid.
- Do not invent unit value, default missing fields to zero or reuse budget as historical spend. Preserve reservation, incentive, capacity and bounds inputs for later use when relevant. Phase 4 owns signed terms, projected volume, incentive deductions, allocation and feasibility. No forecast masquerading as historical performance.

## 5. Rebuild comparisons and peers

**arms.py**

1. Reconstruct each visible comparison from its assigned (comparison_id, arm_id, delivery_id) triples. Join to the exact case delivery, never all rows sharing the ad or scope. Preserve assignment_method, changed_element, held_fixed, reported_on, ad/scope membership and delivery-level evidence. Verify both arms and detect duplicate triples, overlapping assignments across arms of the same test, missing members, inconsistent metadata and foreign links. Keep incomplete designs explicit without importing future data.
2. Audit 98 comparisons, 196 arms, 210 assignments, 14 multi-delivery arms and 4 cross-scope comparisons. Preserve distinct scopes. One arm of ab-test_412 has $528.08 + $352.08 = $880.16. Use this only as a read-only diagnostic. Verify every member, including same-ad unassigned distractors in tests.
3. Supply both arms' spend, qualifying counts, primary, secondary, limit result and coverage. Pool only compatible disjoint assigned cohorts, summing operands first. Show differing denominators and unresolved members. Compare direction only with a named baseline and compatible evidence. Keep observed dimension differences separate from declared controls, including audience, placement, offer, dates and language. Copy language and audience setting are separate. Unknown creative details stay unverified. Do not credit a single element, infer causality, choose a winner or propose a new test here.

**peers.py**

Use only case.peer_deliveries linked by campaign and cutoff, with peer provenance and peer ad_source. Peer scopes can lack case_id. Never merge them into client totals, eligible placements or assigned arms. Distinguish 45 unique peer deliveries from appearances across cases. Seventeen lack secondary reports in the raw data. Recompute cutoff-specific availability. Compare against a specific client context. Give explicit per-dimension evidence and reasons for goal/event definition, audience, measurement window, population and metric compatibility. A shared campaign alone is insufficient. Missing alignment means no quantitative benchmark for that measure. A peer can still inspire a later creative review. Never infer a secondary pass or borrow a client's denominator. Test a comparable peer, each mismatch and absent evidence.

## 6. Independent checker and acceptance gates

Implement this exact root command.

~~~text
python code/evaluation/check_metrics.py --split dev --audit-arms
~~~

Use two paths. The production path computes facts from Phase 2 evidence. The checker independently derives expected membership and arithmetic from read-only original records using separate grouping, visibility checks and calculations. Reuse validated raw types where practical, never production selection, pooling or arithmetic to build the oracle. Cross-check actual returned facts and their provenance, not provenance alone. Protect SQLite paths with encoded absolute file URIs and mode=ro if reading directly. Never form a raw many-to-many join. Keep CLI output concise, deterministic and actionable. Nonzero exit for failed gates, missing coverage, invalid split, unverified freeze or checker errors. No vacuous pass on zero rows.

**Development references.** Calculate the complete client placement view first. Match by case_id, ad_variant_id, scope.scope_id, primary.name and secondary.name. Diagnose wrong names by unique placement only, never positional pairing. Reject duplicate or ambiguous keys. Report missing and extra keys separately, with precision and recall. An additional supported historical placement is not automatically a bad recommendation. Never drop a reference from a denominator. Check optional fields wherever present. Report these observed development controls with actual numerators and denominators.

| Check | Expected on the frozen dev split |
|---|---|
| Cases and metric objects covered | 27/27 and 196/196 |
| Primary values | 170 cost, 16 net value, 10 confirmed-count entries, all exact |
| Secondary values | 150 numeric exact and 46 pending nulls, counted separately |
| Supporting fields | 192 spend and 192 qualifying counts, 4 secondary numerator and denominator pairs |
| Status and limit diagnostics | 196 confirmed primaries, 150 confirmed and 46 pending secondaries, 81 true, 69 false, 46 null limit results |

Report names, units, operator, limit, statuses, tri-state confusion counts and coverage independently from numeric accuracy. Strictly distinguish false, zero and null. Require 100% of applicable reference arithmetic at worked precision. Investigate every discrepancy, including label or field regressions. Do not adjust truth to reproduce a questionable example. Report unresolved conflicts as blocked with source records and separate the arithmetic gate from semantic diagnostics.

**All-input evidence.** Independently verify actual selected IDs, dates, event, metric, compatible windows, parentage, unique spend and per-view member sets across the 537 contexts. Compare raw assignment sets to returned arm members and resolved provenance in both directions, including multiplicities. Reconcile spend per member and pooled totals. Require 98/98 comparisons with both arms, 14/14 split arms intact, 210/210 assignments, zero duplicated spend, zero mismatched secondary selections, zero late or foreign evidence and zero peer contamination. Account for excluded, pending, unavailable, ambiguous and non-poolable records explicitly. Missing evidence is a data state. Silently missing a required record is a failure. No accuracy claims on hidden answers.

## 7. Tests that must catch wrong implementations

Write focused offline unittest cases with small invented records, including at least three complete synthetic scenarios. Use existing fixture conventions. Exercise the real entry points. Include positive controls for harmless input permutations and repeated calls. Cover these risks in addition to the real-data gate.

- Cutoff equality versus one day late, hidden parent, later favorable revision, newer pending replacement, changed ID order, same-date conflict, duplicate equivalent reports, distinct windows and misleading funnel counts.
- Both inclusive operators at equality and on either side where display rounding hides the difference. Zero spend with positive outcomes, zero outcomes for each objective, missing value, negative net, 0/N, blank/N, zero denominator, partial review, mismatched event/metric and invalid numeric inputs.
- Unequal denominators where a mean of percentages gives a different answer. Two equal-spend deliveries and several revisions. Split arm, cross-scope comparison, unassigned delivery on the same ad, missing arm, duplicate assignment and incomplete coverage.
- Foreign peer, incompatible window or audience, missing peer secondary, empty scope, ineligible placement, and same campaign with different request objectives or limits. Change only a future record and prove all historical results and supporting IDs stay identical.
- Prove checker independence with in-memory mutations of actual results. Remove a split member while leaving provenance intact, duplicate spend, select a wrong secondary, flip a limit result and alter a metric value. Each mutation must fail its intended check. Include a clean positive control. Never edit the dataset or frozen files.

## 8. Engineering and handoff

Keep policy pure and evaluator separate. Use descriptive domain names, explicit types, immutable records, small single-purpose functions and short module docstrings explaining purpose, inputs, outputs and invariants. Comment the reasons behind revision grain, cutoff, units, rounding, missingness and pooling. Avoid boilerplate comments, hidden globals, swallowed exceptions, broad silent fallbacks, absolute machine paths, copied task rules from older competitions and unused scaffolding. Make errors identify case, placement or arm, field, expected, actual and source IDs. Preserve unrelated files.

Run the final checks and review the diff and new files yourself.

~~~text
python code/evaluation/split.py --verify --seed 20261213
python code/evaluation/audit.py --all-inputs
python code/evaluation/check_metrics.py --split dev --audit-arms
python -m unittest discover -s code/tests -p "test_phase3*.py" -v
python -m unittest discover -s code/tests -p "test_phase*.py" -v
git diff --check
git status --short
~~~

Fix only Phase 3 failures and rerun affected commands plus the complete gate. Record genuine failures before and after, without inventing a failure or tuning to the distribution. Append a metrics_history.md row with phase/version, manifest hash, actual denominators, arithmetic, fields, statuses, arm and peer coverage, exclusions, mutation results, regressions, keep/revert or blocked decision. Record zero model calls, tokens and cost. Mark hold-out performance, final allocation, explanation quality and agent accuracy unmeasured. Log the actual prompt, actions, results and limitations per AGENTS.md. Verify the append.

Return only the changed files, exact commands and exit results, measured gate table, one development trace from request through selected and excluded IDs to arithmetic and limit check, one split-arm reconciliation, and any unresolved failures with reproducer and cause. Distinguish synthetic controls from real misses. Stop for review. Do not proceed to Phase 4.
