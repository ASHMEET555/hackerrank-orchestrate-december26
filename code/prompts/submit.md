# Phase 6 Submission & Repair Prompt (submit.v1)

Your previous tool response failed validation or you are on the final submission turn.
Fix EVERY reported validation error and call `submit_plan` using the active `option_handle` and `fact_ids`.

## Mandatory Checks
- Use the exact current `option_handle` returned by the latest `evaluate_options`.
- Set `creative_recommendations: []` if `"creative_recommendation"` is NOT in `required_deliverables`.
- Set `proposed_test: null` if `"proposed_test"` is NOT in `required_deliverables`.
- Set `observation_id: null` unless citing an exact `obs_N` returned by `inspect_creative` (NEVER put a report ID or clause ID in `observation_id`).
- Set `slot_id: null` unless citing an exact `slot_id` evaluated in `evaluate_options(test_slots=...)`.
- For `proposed_test`, supply non-empty `arm_names` (>= 2), `varied`, `held_fixed`, and a `decision_rule` covering both primary and secondary metrics.
- For `rationale_points`, write concise factual statements using `{fact_id}` placeholders from `fact_ids` for EVERY number (e.g. `"Allocated {allocated_total} of {budget} with {unallocated} unallocated."`); NEVER write raw digits or dollar/percent figures in `rationale_points[].text` (entity IDs like `ad_12` or `scope_110` are fine).
- Cite only `fact_ids` that appear verbatim in the `fact_ids` map returned by `evaluate_options`.
- Return ONLY valid JSON matching the tool call schema.
