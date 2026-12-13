# Phase 0 · Are the Campaigns Working?

For each of 500 requests across 30 campaigns, decide which ads to fund, where and for how much, using only evidence available by `as_of`. Improve the client's primary result while respecting eligibility, spending limits and the secondary metric. Explain any money held back and what would change the decision. Evaluate how the agent reached each plan.

Source for all requirements below is [problem_statement.md](../problem_statement.md). Counts are published figures awaiting verification.

## Inputs in statement order

Paths are relative to `dataset/`. The statement identifies the scored input, evidence, development examples and format references. It gives no blanket requirement to open every file for every request.

| Path | Role |
|---|---|
| `marketing_requests.csv` | One plan per scored row, 500 expected |
| `sample_marketing_requests.csv` | 37 sample requests for developing evaluator checks |
| `sample_output.csv` | One worked plan per sample for those checks |
| `output.csv` | Supplied submission header |
| `campaign_briefs/` | Goal, audience, qualifying outcome, budget and deadline |
| `case_scopes.sqlite` | Client and peer markets, audiences and placements, with client eligibility and spend limits |
| `ad_limits.sqlite` | Ad spend or fulfillment limits |
| `ads.sqlite` | Client and competitor catalog, campaign links and media paths |
| `media/` | Creative assets linked from the catalog |
| `delivery_report.sqlite` | Segmented client and peer delivery, impressions, engagement and spend |
| `outcome_reports.sqlite` | Funnel and outcome snapshots, publication dates and measurement definitions |
| `secondary_reports.sqlite` | Secondary metrics, counts and review windows |
| `ab_tests.sqlite` | Completed designs and delivery assignments for both arms |
| `video_segment_metrics.sqlite` | Time ranges and engagement for selected video deliveries |
| `output_json.md` | Field guide linked under Required Output, with examples |

The agent must retrieve the brief, query performance and inspect decision-relevant creative details. Use `campaign_id` for the shared brief, `case_id` for scopes and `scope_id` for deliveries. Join deliveries to the catalog by `ad_id`, distinguish campaign and peer ads by `ad_source`, and match each delivery to its own reports by delivery ID.

## Submission and evaluation

Submit `output.csv` with one plan per scored request in these columns, in order.

| Column | Required content |
|---|---|
| `case_id` | Scored request ID |
| `allocations_json` | Ad ID, scope ID and USD amount for each funded placement |
| `unallocated_budget_usd` | Budget remaining after rollout allocations alone |
| `decision_metrics_json` | Primary and secondary metrics, their status and the secondary limit check |
| `creative_recommendations_json` | What to keep, edit or make, the element involved and supporting evidence |
| `comparisons_json` | Completed findings or proposed A/B designs, including arms, changes and constants |
| `evidence_refs_json` | Source IDs and what each supports |
| `rationale` | Brief explanation of fit to goal, budget and secondary limit |

Every `_json` cell is an array of objects. Use `[]` for no entries. Include forecasts, uncertainty bounds or test feasibility fields when requested.

Write and run a whole-agent evaluator using the sample requests and worked plans to develop checks. Include both reports in `code.zip`.

- `evaluation/evaluation.md` must give one verdict per scored `case_id`. Review evidence retrieval for the correct brief, scope and cutoff, metric calculations and creative support, test relevance and feasibility, and compliance with the objective, eligibility, budget and secondary limit.
- `evaluation/usage_report.md` must cover the final full run that produced the submitted CSV. Include providers, model names, calls, input and output tokens, total tokens and estimated total cost. Divide totals by requests for average tokens and estimated cost per request. Include per-model breakdowns and overall totals when multiple models are used.

Exclude credentials, API keys and sensitive configuration from all submission files. Official scoring formula, weights, matching rules and tolerances are **not stated**. The evaluator questions describe what entrants must check.

## Labels and unresolved cases

| Question | Statement |
|---|---|
| Which IDs are allowed? | Use the scored request's ID and the actual ad, scope and source IDs for the placements and evidence cited. |
| Allowed metric statuses and secondary check values? | not stated |
| Allowed creative action, tag or comparison labels? | not stated. Keep, edit, make, completed and proposed describe content. No literal enum is specified. |
| Allowed evaluator verdicts or overall case labels? | not stated |
| Missing evidence? | Leave unsupported spending unallocated. Explain what would change the plan. Recommend a future A/B test when more evidence would change the decision. A missing-value convention for individual metrics is not stated. |
| Adversarial inputs? | not stated |
| When to refuse? | not stated |
| When to escalate? | not stated |
| When to leave a case undecided? | not stated. One plan is required per scored row even when spending lacks support. |

## Traps visible in the wording

- A delivery before the cutoff can have results published later. Follow the funnel to the client's qualifying outcome and check the secondary review window. High engagement alone cannot justify funding a change.
- Delivery dimensions answer where to spend. Creative tags describe what viewers encountered. A call to action and its click count belong to different categories. Language comparisons require both copy language and audience language setting.
- Explain both arms of a completed comparison, changes in both metrics and the effect on the decision. Attribute a creative effect only when isolated with audience, placement and offer fixed. Multiple changes support a whole-ad comparison only.
- Peer ads can inspire ideas. Benchmark performance only with comparable goal, audience and measurement window.
- Cite the exact copy, image detail or original-video timestamp behind a creative decision. Give both window bounds when playback matters. A requested new creative needs a usable scene, copy and call to action as applicable, grounded in creative evidence and campaign results.
- A future test needs arms, fixed conditions and results on both metrics that would change the plan. When priced, compare both arms plus one-time fees with the post-rollout balance. Put the estimate in the comparison. Deduct only rollout spend. A result deadline includes delivery and reporting time.

## Questions for the profile

- Do file contents, headers, counts and sample pairings match the statement? Which IDs repeat, and where do links fail?
- What metric definitions, units, directions, denominators, budget balances and overlapping limits appear in the briefs and records?
- Which timestamps govern availability? How often are snapshots repeated, incomplete or published after the relevant cutoff?
- Which comparisons have both arms linked, and what varies between them? Which records distinguish peer goals, audiences and windows?
- Which media formats, languages, playback windows, missing assets and instruction-like passages occur?
- Which requests specify forecasts, bounds, prices, fees or deadlines? What exact keys, types, statuses, empty values and free text appear in worked plans and the guide?
