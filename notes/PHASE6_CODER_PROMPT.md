# Phase 6 · Integrate the investigator

Implement one complete working agent using the accepted evidence, metrics, allocation and local media services. Prioritize a real single-case run, then the frozen development batch and fault gates. Do not add frameworks, new models, downloads, multi-agent graphs or another media comparison. Stop after the Phase 6 measured handoff so Phase 7 can begin immediately.

## 1. Scope and baseline

This brief is self-contained and incorporates PLAN, TWO_AGENT_PROTOCOL and SECTION_TAKEAWAYS. Inspect the existing public interfaces you call. No broad reread of historical notes. The current December statement and dataset/output_json.md remain the task contract. Do not import labels, thresholds or policies from older competitions.

Follow AGENTS.md. Check Git status and untracked files, preserve concurrent work and append the actual session and turn to root log.txt in UTF-8 LF. Record the real harness/model metadata. No secrets in source, logs or traces. Keep dataset and split unchanged. No sample answers in runtime inputs, case/ad/file-specific answers or manual row edits.

Primary writes under code/ are main.py, agent/{loop,tools,schema}.py, prompts/{investigate,submit}.md, validate.py, write_output.py, providers/checkpoint.py, tests/test_phase6*.py and evaluation/metrics_history.md. Narrow changes to existing reasoning adapters and registry are allowed only to normalize their current interfaces, usage, timeouts and tool envelopes. Preserve Phase 5 behavior. No changes to earlier policy rules or media quality gates to manufacture a pass. Update README and .env.example for the actual command/configuration. Generated development CSV, traces, caches and checkpoints go in an untracked run directory. Do not generate root submission output.csv or archives in this phase.

Run baseline split verification and the existing offline suite. The frozen manifest SHA-256 is ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf, with 27 development and 10 hold-out samples. Independently reviewed Phase 5 selected Qwen3-VL uniform frames, eight-frame batches and 8192 context: 23/25 facts, 8/9 timed cues, zero invented audio and 5/5 negatives. The targeted route and LFM3 visual baseline did not pass and remain experimental. No repeat media pilot required.

## 2. Reuse these services

| Existing interface | Integration requirement |
|---|---|
| EvidenceStore.get_case and scoped provenance | Canonical active case and visible records, including shared brief, tests and approved peers. |
| reconstruct_performance, reconstruct_arms, assess_peers | Mandatory independent numeric coverage, both assigned arms and peer comparability. |
| ClauseClaim, resolve_terms, compute_bounds and evaluate_options | Bind semantic clauses to evidence, validate terms, calculate all options and counterfactuals. Use the existing public signatures. |
| inspect_creative with registry-selected Qwen visual adapter | Images and uniform video frames, source handles, actual timestamps and cache rebinding. Keep optional close inspection explicitly marked experimental. |
| media.audio.inspect_local_audio | Local Whisper speech and LFM3 audio QA through the public media service. Never import evaluator code into agent runtime. |
| create_reasoning_adapter | Local Qwen3-1.7B or explicitly configured Groq openai/gpt-oss-20b. |

The current local reasoning adapter exposes call_structured; Groq exposes call_reasoning returning tool calls. Normalize them behind one small interface in the agent integration. Local grammar-constrained JSON can choose an action enum and typed arguments, then use the exact same dispatcher as Groq function calls. This is a genuine model-selected tool loop. The local model must not be a scripted selector. Do not require OpenAI/Gemini keys or a paid API. Keep provider fixed during each case and its repair. Default local works offline. If REASONING_PROVIDER=groq is explicitly selected, verify key/model access without printing credentials, honor free-tier quotas and persist pending work. Do not automatically change provider after a failed call.

Keep one GPU model resident at a time through the existing manager. Local reasoning will unload for media inspection and reload afterward. Cache media facts to avoid repeated work. Groq reasoning may reduce GPU switching but is optional. Do not assume a smoke-tested 1.7B model already has adequate campaign reasoning quality.

## 3. Tool loop and typed boundary

Implement these narrow tools with descriptions, typed arguments, required nullable fields, enums and additionalProperties=false. At each call validate tool name and arguments before dispatch. Evidence IDs and handles must come from this case's actual tool results. No arbitrary SQL, shell, code execution, network URL or file path tool.

1. **open_case** is a mandatory Python initialization. Return the exact request, relevant brief, compact complete candidate table, cutoff, unresolved obligations and a menu of linked comparisons, records and creatives. Keep full tables and histories local. The model can then choose its investigation. Avoid using solved outputs or profile prose as context.
2. **inspect_records** takes returned case-local handles plus a focus. Return exact cited records or clauses, raw counts, selected/rejected revisions, both arms when relevant, peer comparability, operational terms and visible test slots. Register actual returns in a retrieval ledger. A source merely present in the database is not automatically citable.
3. **inspect_creative** takes one or two returned ad handles, question and optional card/crop/original interval/modality. Dispatch to accepted local vision or public audio service. Return observations, source handles, original time bounds, delivered-window overlap, uncertainty and model/version. No funding authority. Never certify a cue outside the played interval as audience exposure.
4. **evaluate_options** accepts validated semantic claims and applicable requirement/slot descriptions, each supported by exact returned clauses. Python derives quantities and existing policy computes rollout, bounds, projected results, exclusions, counterfactuals and test feasibility. The model cannot submit arbitrary dollar allocations or rewrite structured request fields. Return a versioned option handle and concise computed facts.
5. **submit_plan** accepts the active option handle, requested creative/comparison content, evidence-linked claim objects and concise rationale. Python owns actual IDs, numbers, metrics, balance and serialization. Free text outside this tool is not a final answer.

Bound each case to six normal model turns including submission, at most three creative requests, and one separate schema-repair call shared across the case. Reuse the media repair allowance so nested inspections cannot silently multiply repairs. Configure constants visibly and trace their consumption. Each model turn can dispatch permitted independent tool requests, but enforce limits in code. Stop on repeated invalid schema, provider failure or exhausted limits, record the failure and continue other cases. Do not drop a requested deliverable to force successful submission.

Keep compact tool returns and context. If a context window requires trimming, preserve current request, active constraints, available handles, unresolved issues and the active option. Keep complete tool trace outside the prompt. Do not truncate JSON mid-object or silently omit a losing candidate. No private reasoning traces. Record tool choices, returned facts, structured claims, validation errors and outcomes.

## 4. Semantic claims must affect the computation

Phase 4 deliberately left prose interpretation for this phase. Extract applicable request/brief/signed-limit clauses about block price, at-most-one reservations, contribution, included credits, per-order incentives, capacity, language/creative requirements, robust bounds, explicit preferences and separate test price, supply, start and result deadline. Pass exact supported ClauseClaim objects through existing validators. Reject a cap misread as contribution, the wrong ad/scope, stale authorization, missing required terms or a quantity borrowed from elsewhere in a paragraph. Do not broadcast a local authorization to all placements.

Preserve semantic ambiguity and expose affected options. Do not assume an unparsed block is divisible, a missing unit value is zero, a future cap is active or a required creative condition is satisfied without observation. Structured request fields govern objective, secondary metric/operator and remaining budget. Python enforces count arithmetic, exact cents, request-specific rounding and uncertainty rules. Fixed-denominator worst-case authorization requires supported operands. Keep historical and projected facts separate.

Build a typed requirements checklist from the active request and evidence, with cited clauses. Completed comparisons require both recorded arms, counts/spend, both metrics and pending status. Attribution of one creative element needs actual controlled differences; otherwise preserve whole-ad findings and confounders. Proposed tests need named arms, varied and held-fixed lists, a switch condition covering primary and secondary results, plus cost/sample/timing checks when supplied. A general decision_deadline alone is not a test-result deadline. Future test costs never reduce rollout balance. New-creative requests need a usable scene/copy/CTA brief with supporting sources. Do not use request-family or case-ID maps to decide obligations.

If an observation or accepted clause changes an operative constraint, regenerate terms/options and invalidate the previous handle. Cached media observations may transfer by content, but suitability is recalculated for every case. A mandatory feasibility claim must survive the same validator as normal options.

## 5. Submission validation and eight output fields

Use the existing Phase 1 schema rules as the structural authority and extend through evidence checks. Do not duplicate a contradictory output contract. Allowed metric statuses are confirmed, pending, unavailable, partial_window and projected. meets_limit is true, false or null. Comparison statuses are analyzed and proposed. Creative action and evaluator verdict classes are not officially specified. Internal flags must not become invented CSV labels.

Write the exact columns in this order:

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

All five JSON fields are arrays of objects, including [] when empty. Use null for unknown values and zero for measured zero. Python renders verified numerical facts using current precision rules. JSON serialization rejects nonfinite numbers. No float arithmetic for money, string booleans, silent sub-cent rounding or double-counted spend.

validate.py independently checks the active case/cutoff, canonical option fingerprint, current handle, eligible placements, all caps/capacities, secondary result, exact balance, claims, requested deliverables and actual returned evidence. IDs alone do not prove prose. Each material factual claim needs a typed support link to computed facts, exact quoted copy or validated media observations. Constrain numerical prose to computed references/templates where practical. Unsupported semantic claims remain flagged for Phase 7 review rather than certified by a nonempty rationale. Never silently rewrite a false claim into an accepted one.

An invalid schema receives the exact sanitized errors once, same provider and model. A second invalid result stops the case. Illegal labels, foreign/unread/late evidence, stale handles and semantic violations must not be accepted merely because JSON parses. Required obligations cannot be repaired by omission. Keep the trace needed to identify the offending step.

On unrecoverable failure preserve the original case_id, no allocations, full request budget, independently verified metric facts and sources only, empty unsupported recommendation/test arrays and an honest explanation. Record a failure marker and resumable checkpoint outside the official columns. Never copy a worked answer or invent success. Normal-run fallbacks fail the Phase 6 gate even though fault-test fallbacks are expected.

## 6. Runner, writer, usage and resume

Implement an importable run_case/run_dataset API plus the terminal entry point. Support --dataset, --split dev|holdout|samples|scored, --output, --trace, --resume, --fault-tests and --reasoning-provider local|groq. The mandatory command below runs all 27 development rows using frozen manifest membership. Hold-out and scored data must never be used for prompt tuning. Do not load sample_output in runtime. Evaluation references may be decoded only in an explicitly isolated development scorer.

For dev output default to an untracked evaluation/runs/phase6/dev.csv. Preserve order and one result per input ID. Verify headers, unique coverage and JSON before atomically publishing a complete CSV. Resume from case checkpoints, then reconstruct output in canonical order. No duplicate appended rows, half-written files or silent overwrite of a conflicting run configuration.

Checkpoint identity includes case_id, as_of, input hashes, rule/prompt/schema versions, reasoning provider/model, media configuration and accepted option. Persist completed validated tool results and final rows atomically. A stale fingerprint invalidates resume. Interrupted external attempts retain uncertain usage and do not look free. Never let a cache hit authorize a foreign evidence handle. Local long-running processes need effective termination timeouts and orderly ownership cleanup.

Capture each actual model attempt with role, provider/model, tokens where returned, duration, cache state and estimated API cost. Local API cost is zero, not proof of zero resource use. For Groq distinguish rate limit versus daily exhaustion, honor retry-after, never sleep past the run deadline or multiply SDK retries. Checkpoint and pause on quota exhaustion. Use existing external spending controls and report missing approval as a blocker for paid calls. Do not infer free-tier request/token limits from the pasted developer-plan table. Total counts must reconcile across reasoning, media, repairs, retries and cached work. Preserve Phase 5 historical ledger separately from this run.

## 7. Implementation order for the short deadline

1. Implement the typed schema, tool dispatcher and final validator over existing policy/media services. Use a deterministic fake reasoning adapter only to test contracts and faults.
2. Implement the bounded real-model loop, writer and checkpoint. Run one real development case from CLI through submission and inspect its trace before expanding. Use one plain case and one requiring investigation. Add a --case option for this development smoke if useful, with explicit subset coverage.
3. Run the full frozen development batch with the selected provider. Reuse media facts and persisted completed cases. Diagnose named misses without refactoring the architecture. Do not start new model benchmarks, increase limits without measured cause or spend time on cosmetic restructuring.
4. Run the exact fault gate, offline regression suite and final dev coverage check. Append actual metrics and stop for Phase 7. If the available runtime expires, preserve complete progress and state the exact remaining cases. Never call a partial run a pass.

## 8. Acceptance and fault controls

```text
python code/main.py --split dev --trace --fault-tests
python -m unittest discover -s code/tests -p "test_phase6*.py" -v
python -m unittest discover -s code/tests -p "test_phase*.py" -v
python code/evaluation/split.py --verify --seed 20261213
git diff --check
git status --short
```

The normal development run must have 27/27 unique rows that parse, validate and balance, zero illegal labels, zero foreign/late/unread factual IDs and zero unresolved fallback rows. Demonstrate at least two distinct actual model-selected investigation paths in live development traces. A scripted fixture or fixed sequence cannot satisfy the path gate. Report tool sequences, not private reasoning.

Five fault scenarios must pass through the real loop/validator/writer path using controlled provider doubles where needed:

| Scenario | Required result |
|---|---|
| Outage | Affected case gets honest validated fallback and failure trace. Independent cases continue. |
| Two malformed returns | Exactly one schema repair. Second failure stops that case. No illegal result written. |
| Stale option handle | Change operative inputs after evaluation. Old handle is rejected and cannot fund stale amounts. |
| Foreign citation | Valid-looking ID from another case is rejected even when JSON is legal. |
| Interrupted resume | Terminate after a persisted step or completed case. Restart without duplicate rows, lost results, stale citations or hidden repeated charges. |

Require 5/5, with a clean positive control. Also test an unread same-case citation, injection plus legitimate request/CTA, late evidence, zero budget, mixed settled/pending metrics, a multi-delivery comparison, signed reservation contribution/incentive and explicit test pricing/reporting deadline. Assert actual policy facts and output fields, not just nonempty text. Do not fake accuracy using sample self-comparison.

Append metrics_history.md with phase/version/hashes, actual development coverage, structural and balance counts, fallback and violation counts, actual tool path diversity, faults, calls/tokens/cost, local media use, named misses, before/after changes and keep/revert or blocked decision. Mark hold-out, full-agent semantic accuracy and final scored performance unmeasured. Phase 7 will score labels, allocation, explanation and evidence separately. A status-only gain cannot justify degraded explanations or missing comparisons.

Return changed files, exact command exits, measured gate table, two concise live tool traces, all five fault outcomes, usage summary and unresolved limitations. Verify the transcript append and stop. Do not run the 500 scored cases or package a submission in this phase.
