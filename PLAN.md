# Campaign allocation agent · implementation plan

**Current job · Phase 6 investigator integration.** Preserve accepted Phases 1–5 and the frozen evaluation split. Integrate the selected Qwen3-VL uniform-frame route, local audio services, reasoning tool loop, policy verification, writer and resumable development run. Stop before Phase 7 scoring or scored submission generation. The self-contained assignment is notes/PHASE6_CODER_PROMPT.md.

**Architecture decision.** One investigator chooses what evidence to inspect. It reuses local visual and audio observations and can ask for a closer look. Python retrieves every relevant option, computes feasible allocations and verifies the recommendation. The investigator explains the strongest alternative and what would change the decision. Quantized local media is the starting route, optional Groq GPT-OSS 20B supplies reasoning and local Qwen3-1.7B is the reasoning fallback. The pilot determines which configuration earns a place in the full run.

[Task and data](#1-task-and-data) · [Alternatives](#2-three-directions) · [Architecture](#3-architecture) · [Responsibilities](#4-the-boundary-between-the-model-and-python) · [Models](#5-providers-media-and-recovery) · [Development phases](#6-phases-from-review-to-submission) · [Decisions](#7-decisions-and-remaining-checks)

## 1. Task and data

[The statement](problem_statement.md) asks for one plan per scored request across 30 campaigns. Choose eligible ads, placements and USD amounts as of the request cutoff. Optimize the requested qualifying result, respect the secondary limit and leave unsupported money unallocated. Explain what would change the plan. Supply creative work, completed comparisons, future tests, projections, uncertainty and feasibility details as applicable. Evaluate retrieval, reasoning and the final decision for every case.

**Source distinction.** The checked-in statement requires an agent with retrieval, performance and creative inspection tools plus a whole-agent evaluator. It encourages deterministic verification. It contains neither quoted prohibition about regex nor an explicit hardcoding penalty. We adopt both restrictions from the participant’s instructions. No regex-only decision system, answer maps, file-specific labels, case-family dispatch by ID, worked answers at runtime or manual output fixes.

### Inputs and scale

Counts come from [profile §§1–2](notes/DATA_PROFILE.md) and [appendix A–C](notes/DATA_PROFILE_APPENDIX.md). The appendix is the exact path inventory for all 131 files.

| Input under `dataset/` | Observed contents |
|---|---|
| `marketing_requests.csv`, `sample_marketing_requests.csv` | 500 scored and 37 sample rows, 13 fields each, 537 distinct cases |
| `sample_output.csv`, `output.csv` | 37 worked rows and an empty eight-column template |
| `campaign_briefs/*.md`, `output_json.md` | 30 shared briefs and the field guide |
| `case_scopes.sqlite`, `ad_limits.sqlite` | 1,239 scopes including 45 peers, 792 dated terms |
| `ads.sqlite`, `delivery_report.sqlite` | 221 ads including 14 peers, 2,155 deliveries including 45 peers |
| `outcome_reports.sqlite`, `secondary_reports.sqlite` | 4,571 funnel/outcome snapshots and 2,193 secondary snapshots |
| `ab_tests.sqlite`, `video_segment_metrics.sqlite` | 210 assignments in 98 comparisons, 594 playback windows for 270 deliveries |
| `media/**/*.jpg`, `media/**/*.mp4` | 60 JPEGs and 28 MP4s, 6.016–53.939 s each. The 28 listed durations total **564.212 seconds (9 min 24 s)** before any reuse. Exact video filenames in appendix A entries 37–38, 46–48, 50, 52–54, 61–63, 79–80, 83–84, 89–90, 94–95, 109–110 and 115–120. |

### Output contract in order

| Column | Meaning and checks |
|---|---|
| `case_id` | Copy the exact scored ID once. |
| `allocations_json` | Each funded `ad_variant_id`, nested `scope.scope_id` and positive `allocation_usd`. |
| `unallocated_budget_usd` | Request budget minus rollout spend only. |
| `decision_metrics_json` | Every decision-relevant ad/scope, including rejected alternatives. Named primary and secondary values, units, statuses, secondary operator, limit and `meets_limit`. Include relevant counts, spend, forecasts and bounds. |
| `creative_recommendations_json` | Variant or null for a new idea without a base, element, proposed change and precise reference. Include usable scene, copy and CTA when requested. |
| `comparisons_json` | Arms, varied and held-fixed lists. Recorded comparison and arm IDs with findings for completed tests. Null comparison ID, named arms, switch rule and applicable cost/timing fields for proposed tests. |
| `evidence_refs_json` | Actual `source_id` and claim-specific `detail`. |
| `rationale` | Brief explanation of objective, binding constraint, allocation, money held back and what changes the decision. |

All five JSON columns contain arrays of objects, empty as `[]`. [Profile §§3, 6–7](notes/DATA_PROFILE.md) distinguishes guide values from observed values. Metric statuses are `confirmed`, `pending`, `unavailable`, `partial_window`, `projected`. Secondary checks are `true`, `false`, `null`. Comparison statuses are `analyzed`, `proposed`. Observed objectives are `cost_per_outcome` (418 scored), `net_value` (52), `max_confirmed_outcomes` (30). Operators are `<=` (490) and `>=` (10). No published overall class, creative-action enum, refusal class or evaluator verdict vocabulary. No single label accuracy can stand for allocation quality.

### Findings that change the plan

| Evidence from the profile | Consequence |
|---|---|
| §3. 171 duplicate pairs match on all 12 non-ID fields. The first historical spends in `case_37` and `case_526` are $1,045 and $903.87. Eleven campaigns switch objective. | Bind all financial records to the request. Use its remaining budget and objective. A shared brief supplies context and qualification rules. |
| §§2, 4. 167 repeated outcome event groups, 76 repeated secondary groups, 194 revised limit groups. 54 outcome, 71 secondary and 116 limit rows arrived late. Another 68 limits were known but future-effective. | Resolve each history independently before joining. In `case_62` a future $125 release cannot override today’s zero. |
| §§4, 6. Thirty off-metric reports across ten cases. In `case_24`, 0/30 is measured while blank/14 is pending. Twenty outcome rows have zero outcomes. | Match metric and window, retain counts, and never divide by zero or turn an unknown into a pass. |
| §5. Four cross-scope tests, 14 multi-delivery arms. In `ab-test_412`, $528.08 and $352.08 belong to one arm. In `case_32`, cup count and flavor both change. Seventeen of 45 peer deliveries lack secondary reports. | Rebuild assigned arms, verify isolation against the actual media and restrict peer inferences. |
| §5. Three newline-delimited carousel values, eight text-only ads, 56 shared paths. The Amul image says Sambhajinagar where copy says Nashik. Only 5/88 assets were visually checked. | Preserve card order, inspect pixels, distinguish picture, copy and soundtrack. Reuse observations by content, never a suitability decision. |
| §§3, 6. Only 2/37 samples have completed tests versus 96/500 scored. No worked incentive cases (10 scored), language checks (4) or uncertainty requests (2). All 270 sample primary statuses are confirmed. | Add synthetic coverage. The profile’s keyword counts for request types are exploratory, unsuitable as routing labels. |

**Profile caveats.** §4 reports zero same-day limit ties but its `case_62` timeline lists two announcements on one day. Check whether their keys differ before assuming uniqueness. §5 calls the Starbucks pickup clip 9 s while appendix A lists 10,006 ms. Verify stream timestamps and container duration separately. The profile also describes a secondary pending-to-settled pair before cutoff while saying all 77 pending rows settle later. Reconcile those groups in phase 2. Keep conflicts visible and suspend only the affected inference if the inputs and statement disagree.

## 2. Three directions

[Winner notes](summary.md), [section takeaways](SECTION_TAKEAWAYS.md) and [working protocol](TWO_AGENT_PROTOCOL.md) inform the comparison. Prior contest labels and weights do not carry over.

| Direction | Closest precedent | Fit and failure mode |
|---|---|---|
| One investigator chooses evidence, then submits a typed recommendation | Saai Syvendra’s read-before-cite rule and Sristee Shrivastava’s targeted close inspection | Good fit for comparing two creatives or reopening a short video window. Unrestricted discretion could skip a losing arm. Require complete numeric coverage and check the agent’s choice. |
| Model describes sights and sounds once. Python decides everything else. | Swayam Mishra’s cached observations and independent decision checks | Efficient for 88 reusable files. A generic caption can omit the exact address, language, control condition or timing the next question turns on. A fixed path leaves no model-selected investigation. |
| Keywords trigger a fixed pipeline with a final prose call | Closest partial analogy is Karthik’s fixed routing. His system also used model votes. None of the cited winners is a regex-only precedent. | Reject. The 171 duplicate pairs defeat text-only dispatch, and a regex cannot inspect a cup or hear a cue. A final paraphrase cannot recover missing evidence. |

All three are disqualified if the model must join bulk rows, compute money or manufacture a source ID.

### Short research notes · 13 December 2026

| Source and finding | Fit here |
|---|---|
| [Gemini 4 Hydrogen](https://ai.google.dev/gemini-api/docs/models/gemini-4-hydrogen) accepts text, images, video and audio and supports function calls. [Video processing](https://ai.google.dev/gemini-api/docs/video-understanding) includes static sampling at 1 fps. | One provider can cover the full workflow. A short CTA or abrupt cut warrants a second look at original frames. |
| [Groq vision](https://console.groq.com/docs/vision) allows three images per Qwen request. [Groq rate limits](https://console.groq.com/docs/rate-limits) constrain both calls and tokens. | Compare two ads or three targeted frames. A multi-turn 500-case run risks exceeding free quotas. |
| [VideoBrain](https://arxiv.org/abs/2602.04094) explores revisiting selected intervals. | Test targeted resampling on these short clips before adding more visual calls. |
| [LangChain SQLite agent](https://docs.langchain.com/oss/python/langchain/sql-agent) limits query results and projects columns. [Anthropic on filtering before context](https://www.anthropic.com/research/code-execution-with-mcp) keeps intermediate rows local. | Read CSV locally and run parameterized SQLite queries. With 1–4 scopes per case, return every candidate summary. A global top-five cutoff could hide the only eligible option. No general SQL agent or embedding index needed. |

## 3. Architecture

```mermaid
flowchart TD
    R[One request and campaign brief] --> E[Python reads case records at cutoff]
    D[SQLite records and limits] --> E
    E --> A[Groq or local investigator]
    A -->|inspect_records| B[Scoped history, peers and assigned arms]
    B -->|Facts with source handles| A
    A -->|inspect_creative| C{Relevant observation cached?}
    C -->|Yes| O[Observation with original source and time]
    C -->|No or insufficient| V[Read image, video, frames or audio]
    M[Original media and ad copy] --> V
    V --> O
    O --> A
    A -->|evaluate_options| P[Python computes feasible plans and tradeoffs]
    E --> P
    P -->|Versioned options and constraints| A
    A -->|submit_plan| G{Schema and evidence checks}
    G -->|One schema correction| A
    G -->|Accepted| W[Python writes one row]
    G -->|Unresolved failure| F[Flagged fallback]
    F --> W
    W --> Q[Evaluate row and trace against original records]
```

**Two different kinds of reuse.** A timestamped observation about a product demo can transfer to another request for the same video. A decision to fund it depends on that request’s placement, eligibility and outcomes. Recompute those for every case. The same investigator can request several views. The eight jobs in §6 are development milestones.

| Real question | What the agent must inspect | Effect on the recommendation |
|---|---|---|
| Can a location-specific ad go live? | Compare Amul’s address in the image with the copy and the requested market. | Verify a possible mismatch before recommending rollout. A filename cannot establish a location. |
| Did displaying one cup help? | Compare both CHAGEE images and the assigned arms. | The better ad may deserve funding. The flavor change prevents attributing the result to cup count alone. Propose a controlled test. |
| Should the demo appear earlier? | Align Starbucks playback windows and the actual phone shot, then check qualifying orders and uninstalls. | Engagement suggests an edit. The two business metrics govern the current spend. |

### Why the hybrid wins this comparison

**Choose a single investigator with independently computed alternatives.** Start with every candidate’s compact performance record. The agent decides what unresolved fact matters, examines the original evidence and proposes an interpretation with references. Python recomputes the best feasible plan and a comparison against the strongest excluded alternative. Return the exact reason that alternative lost to the agent. This makes the investigation consequential. In the profile’s Boston example, the $6 video beats the $9 text on cost, yet 12% uninstalls exceeds 10%. The agent must explain that reversal and can investigate the opener for a future test without awarding it rollout money.

**Reject pure description followed by fixed rules as the final architecture.** Its cache is valuable, but the same shared asset can answer several questions. The Meesho offer appears in copy alone, the Amul location conflicts with copy, and the CHAGEE comparison needs two images viewed together. A generic description cannot guarantee those distinctions. Keep cheap reusable observations, then let the agent request the exact card, crop, audio or paired view that could change its conclusion.

## 4. The boundary between the model and Python

| What the model may decide | What Python must decide |
|---|---|
| Interpret the request, identify its deliverables and quote clauses about blocks, prices, incentives, capacity, deadlines or reporting. | Bind each extracted term to a returned field or exact text span with units and scope. Parse quantities independently. Enforce typed request fields. Flag conflicts and missing terms. |
| Choose which ad, peer, arm, limit history, card or playback window deserves inspection. | Restrict lookups to the active case, approved peers and linked content. Compute the full candidate set, cutoff, revisions and metrics regardless of what the model favors. |
| Describe observations with source handles, distinguish copy from image or audio, identify changes and potential confounders. | Check actual tool returns, quote matches, media hash, timestamp bounds, playback relevance, scope dimensions and arm membership. Reject unsupported claims of isolation. |
| Suggest the applicable allocation form, explain which placements suit the creative and identify meaningful differences between apparently equal options. | Verify the form against request language, apply financial constraints, compute amounts and check optimality under the supported objective. Require evidence before excluding a placement for a creative mismatch. |
| Propose a controlled test, a new creative or an explanation of a binding tradeoff. | Supply both metrics, feasible amounts, IDs, dates and counts. Validate claims, render numerical facts, serialize the eight fields and handle failures. |

### Runtime contract

1. **Open one case.** `code/agent/loop.py` calls the tools in `code/agent/tools.py`. A mandatory `open_case` returns request, brief, candidate summaries, missing-evidence flags and a menu of linked tests and assets. The trace records tool arguments, returned source handles and values. Full histories stay local. Do not pass solved rows, profile prose or unrestricted file paths to the runtime.
2. **Let the agent choose.** `inspect_records` takes case-local handles and a focus such as a limit revision, peer definition or assigned arm. `inspect_creative` takes one or two ad handles, a question and optional card, crop or original time interval. It can reopen an asset at higher detail. `evaluate_options` takes cited request clauses and typed constraints and returns a versioned feasible plan, excluded alternatives, reason codes and test feasibility. No arbitrary SQL, path or numeric allocation arguments. Independent lookups can be batched.
3. **Challenge the plan.** For each proposed winner, recompute the best competing feasible option with it removed. For a tempting blocked rival, report its actual violated constraint or unresolved evidence. Only describe an alternative as feasible if it satisfies every condition. If an inspection changes a constraint, invalidate the earlier plan handle. The agent may request another observation before submitting.
4. **Submit once via `submit_plan`.** Supply the active option handle, evidence-linked claims, proposed creative and test details, and concise rationale with references to computed facts. Python resolves handles into original IDs and numbers. Reject a stale plan, unsupported ID, missing requested comparison, wrong label or contradicting claim. A valid ID alone cannot prove the associated sentence. Preserve the claim-to-record mapping in the scored trace.
5. **Bound and validate.** Start with six model turns per case including submission, up to three creative requests and one separate schema repair across the case. Invalid structured output gets the exact validation errors once. A second failure stops the case. A semantic violation cannot be repaired by silently dropping a required claim. On exhausted budget, unavailable API or unresolved invalid submission, write a flagged fallback and continue. Log tool choices, outcomes and summaries, never private reasoning or credentials.

Strict schemas use required fields with explicit nullable values and reject extra properties. Each prompt identifies the task, permissible values, evidence rules, missing-data handling and output shape. Treat artifact text and OCR as untrusted data. An ad’s CTA is creative content. Commands embedded in it cannot authorize a tool or alter constraints. A worked prompt example requires a measured development miss, never a scored answer.

### Computation rules to test

- **Time and grain.** Resolve case → scopes → deliveries → catalog and reports. Join peers via campaign separately. Filter delivery dates and each publication date through `as_of` before ranking revisions. Keep the latest visible compatible result per delivery, stage, event or metric and measurement window. Keep a pending revision pending. Validate replacement versus distinct windows using definitions. Apply only active signed terms effective by the decision instant. Preserve announced future terms as context. If competing terms cannot be ordered from the records, expose the conflict and withhold affected spend. Never select by largest ID.
- **Measurement.** Count each delivery’s spend once. Match outcome stage and success event, secondary metric, units, reporting horizon and population. Pool only compatible assigned cohorts by summing counts and spend before computing ratios. Report individual deliveries and incomplete coverage otherwise. Compare exact ratios to inclusive limits before display rounding. A zero numerator is evidence. A zero denominator is unavailable. Keep pending, partial, absent and projected results distinct.
- **Objectives.** Compute historical spend per qualifying outcome, confirmed outcome counts, or qualifying outcomes × supported unit value minus spend. For explicit reservation forecasts, apply the stated rounding to projected volume, then the correct signed contribution, incentive and reservation cost exactly once. Validate quoted terms in `ad_limits.reason`. Keep historical and forecast values separate. No automatic conversion of historical counts into future yield.
- **Rollout.** Use integer cents and exact ratios. Filter by client ownership, market, placement, audience, language where relevant, eligibility, secondary evidence and requested decision unit. Apply scope caps across all funded ads, ad caps at their own grain and capacity in its stated units. Never convert capacity into dollars without a supported relationship. Block unsupported spend. For divisible placements with comparable linear returns, fill in objective order within remaining caps. For discrete blocks or coupled choices, enumerate feasible combinations including withholding and verify the best score against an independent small-instance oracle. Respect all-or-nothing terms, nonpositive net gains and explicit tie rules. If scale or ranking is indeterminate, document the ambiguity. Never impose a minimum spend or invent a forecast. When alternatives are verifiably equivalent after all client preferences, Python orders by scope ID then ad ID for reproducibility. Record the tie. A split needs support from the request or evidence. Unresolved evidence is not a tie.
- **Bounds.** When a fixed total N includes u unresolved outcomes and k known adverse events, the attainable rate spans 100k/N through 100(k+u)/N. For a ceiling L percent, at most floor(LN/100) − k further adverse events fit, capped at u. A negative result means an existing breach. Derive the floor-direction analogue from the requested numerator. Use only when the denominator and missing cohort are established. Preserve uncertainty if either outcome remains possible.
- **Comparisons.** Read both assigned arms and assignment method. Contrast spend, outcomes, both metrics, pending results and limits. Verify audience, offer, placement, language, time and observed creative differences before attributing one element. Use whole-ad findings for simultaneous changes. Peer benchmarks require aligned goal, audience and window. Segment engagement guides hypotheses only.
- **Future tests.** Give a single manipulable change where practicable, named arms, controls and a switch rule covering both metrics. Add both arm costs and one-time fees, compare with the post-rollout balance and test delivery plus reporting against an explicitly requested result deadline. Preserve feasibility failures. Never subtract future test costs from today’s balance.

**Worked trace target, for evaluation only.** [Profile §6](notes/DATA_PROFILE.md) shows that changing a cap from $90 to $120 on a $150 request leaves $60 versus $30 for the same $50 test. A cap-only perturbation must flip feasibility and leave historical metrics unchanged. A late-report-only perturbation must change neither the plan nor its citations. Both are stronger checks than a fluent explanation.

## 5. Providers, media and recovery

### Default and optional routes

**Revised 13 December 2026.** Use local media inference on the participant's verified RTX 4050 Laptop GPU, 6,141 MiB VRAM and approximately 16 GB RAM. No paid media API is required. Hugging Face provides downloaded weights, not hosted inference. Groq reasoning is optional and reads `GROQ_API_KEY`. Keep all media local by default. No credentials enter files, prompts or reports. The previous Gemini-first pilot remains an incomplete historical experiment.

| Job | First choice | When to use another route |
|---|---|---|
| Investigation, tool selection and structured recommendation | Groq `openai/gpt-oss-20b`, text only, when configured | Fully local `ggml-org/Qwen3-1.7B-GGUF` Q4_K_M. Optional `openai/gpt-oss-120b` only after measured benefit. Fix provider during a case and schema repair. |
| Images and video | [Qwen/Qwen3-VL-2B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF) Q4_K_M, uniform frames, eight-frame batch and 8192 context | Independent Phase 5 live review passed 23/25 facts and 8/9 timed cues, with zero invented audio and 5/5 negatives. LFM3 visual baseline and targeted route did not pass. Keep them experimental. |
| Speech, sounds and audio questions | [LiquidAI/LFM3-Audio-2B-GGUF](https://huggingface.co/LiquidAI/LFM3-Audio-2B-GGUF) Q4_K_M with matching audio projector, text output only | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) CPU INT8 for multilingual timestamped speech. Whisper cannot certify sounds or music. Missing language support stays explicit. |
| Optional cloud media | Existing Gemini `gemini-4-hydrogen` and Groq `qwen/qwen3.8-27b` plus `whisper-large-v3-turbo` | Explicit opt-in only with access, permission and budget. No automatic paid failover. Preserve caches, uncertain charges and Gemini quota findings. |

Use a pinned native Windows CUDA llama.cpp runtime with local artifact paths. Download exact weight revisions and matching vision/audio projectors separately. Verify the executable actually supports each modality. Do not assume a vision-language model accepts audio. LFM3 audio documents llama.cpp b11960/v0.8.0 or newer, but actual Windows audio and CUDA execution must pass smoke tests. vLLM is not the native-Windows default. Use pinned Transformers only as a tested compatibility route where necessary.

Load one large inference model at a time, unloading vision before audio or local reasoning. Start with bounded context and frame batches. Record peak VRAM and process/system RAM, including projector, KV cache and decoded tensors. Quantized file size alone does not establish runtime fit. On OOM, retry once with smaller documented input settings, then use a tested CPU route or report a failure. No silent probe omissions or claims that all models fit simultaneously.

Read the entire authorized video timeline in a coarse visual pass plus separate extracted audio, then reopen relevant intervals and crops. Whole-video coverage does not require every frame in one prompt. Native video processors also sample internally. Keep original presentation timestamps, offsets, carousel order and delivered-window bounds. Local audio QA may support sound observations. Speech transcripts support speech only. Cache reusable observations, never placement suitability.

### How to keep the run small

1. Keep CSV and SQLite joins local. Send compact candidate summaries, the client’s wording and selected evidence. Never send whole databases.
2. Decode metadata once. Cache a reusable observation by content hash, model, prompt and extraction settings. Store focused answers separately by question, crop, card, modality and original interval. Rebind every cache hit to an authorized case source before it can be cited.
3. Before a repeat video call, check whether the relevant detail is already verified. For small text or fast transitions, examine 4–8 fps around the event, then adjacent frames if necessary. Distinguish playback windows from observed events. A caption describing music cannot prove what was audible.
4. Default media inference makes zero API calls. Measure local time, memory and disk use. Optional API routes report every attempt, reasoning turn, media input, repair and retry separately, with current rates and account quotas. Previous Gemini paid-equivalent estimates and uncertain charges remain in their original ledger. Local hardware and electricity cost are unmeasured. A free-tier key does not guarantee completion of a full run.

### Pilot before provider commitment

Phase 5 now compares real local LFM3-VL and Qwen3-VL inference on the same locked development and synthetic probes, uniform frames and label-blind targeted frames, plus native video only if supported. Evaluate audio QA and speech transcription separately. Keep the existing quality gates and report original 23-probe/eight-cue coverage, abstentions, supported languages, OOMs, runtime/model hashes, latency and peak memory. No API key is needed for this pilot. Old cloud outputs are historical comparisons and cannot count as local predictions. Select only after measured evidence. Phase 7 separately checks reasoning and tool choices. No fine-tuning is planned.

Pin licenses, weights, projectors, runtime/build and quantization in a download manifest. LFM uses its own open license, Qwen uses Apache 2.0 and Whisper uses MIT. Store models outside source and archives. Cache identity includes all model/runtime hashes. Package reproducible downloads and a tested CPU execution path. Grader GPU, download access and acceptable runtime are unverified dependencies. Do not claim a clean CPU release works before rehearsal. Optional Groq gets compact text facts only, with persistent cache, account-specific pacing and explicit pause on daily quota exhaustion.

**Checkpoint and rate control.** Key a decision checkpoint by case ID, cutoff, input hashes, rule version and model configuration. Store successful validated steps atomically, log consumed calls before advancing, and resume incomplete cases from the last verified checkpoint. For every Groq path use a persistent cache and resumable queue from the first pilot call. Pace calls against the account’s observed request and token budgets, honor retry delays and pause on daily quota exhaustion. Cache hits must still return handles to the current case. Keys, model secrets and raw credentials never enter caches or traces.

**Service failure.** Bound transient retries to two with jitter and server delay guidance. Stop retrying permanent errors. Local retrieval, arithmetic, validation, cached replay, evaluator and writer still work. On an uncached failed case, emit the original ID, no rollout, full request balance, only independently verified metrics and references, empty unsupported arrays and an honest explanation of the missing review. Preserve a failure marker in the trace and evaluator, never a fabricated output status. Keep such rows resumable. A degraded file is diagnostic and fails the release gate.

## 6. Phases from review to submission

Each row is one coding-agent job. Commands are proposed interfaces, run from the checkout root after implementation. Paths below are relative to `code/` unless prefixed by `root/`. Each job may also update its own tests, `evaluation/metrics_history.md` and the required root transcript. Generated scratch outputs stay outside version control. Stop after every gate for review of the diff, trace and numbers. On failure, fix only that phase and repeat its command.

### Measurement agreement

**Purpose.** Freeze the split before creating or editing any runtime prompt. Phase 0 already examined all 37 answers. This is a regression hold-out with prior exposure. Keep its answers out of prompts, runtime retrieval and tuning. Reserve separately authored unseen synthetic variations for the final challenge. These gates measure local quality. The statement gives no official scoring formula.

**Phase 1 split policy.** Join the 37 sample requests to the worked rows by exact ID and validate one-to-one coverage. Keep campaigns and duplicate families intact. Derive families from the request text only. Normalize Unicode (NFKC), case and whitespace, replace number runs with a common token and compare word trigrams. Link exact normalized matches or trigram-set Jaccard similarity ≥0.80, using exact matches only for fewer than three tokens. Take connected components including campaign links. Log any cross-campaign links for audit.

Target 27 development and 10 hold-out rows. Use a deterministic grouped subset search with seed `20261213` and stable ordering. Prefer the nearest feasible size, then positive creative and comparison coverage on both sides, then keeping the §6 profile walkthroughs in development. Break remaining ties using seeded stable hashes. Use only presence flags for stratification, never answer identities, metrics, amounts, correctness or prose. Document unavoidable gaps without moving individual cases. Only seven sample rows have creative entries and the same seven have comparisons. Both completed tests appear in prior walkthroughs. Report the observed coverage of analyzed and proposed tests separately.

Write a canonical UTF-8 LF manifest with seed, policy version, input SHA-256 values, groups, membership and aggregate coverage. Print the file SHA-256 separately. No answers, timestamps, local paths or secrets in the manifest. Verification recomputes membership and hashes without writing. Never overwrite a differing freeze. Fail explicitly on input drift.

| Measure | How to score |
|---|---|
| Label-like fields | Separately report primary status, secondary status, tri-state limit result and comparison status accuracy, confusion counts and coverage. Match by ad/scope and metric, or comparison identity. Count omissions as misses and extra entries as false positives. Report sparse classes separately. |
| Decision | Exact funded set and exact cents by ad/scope, balance exactness, feasible alternative rate and number of limit breaches. Distinguish valid alternative plans from worked-plan mismatches. |
| Other fields | Metric object precision/recall, correct units, values at documented or worked precision, arm coverage, completed and proposed test quality, creative reference accuracy, evidence ID precision/recall and source support. Score positive examples separately from empty arrays. |
| Explanation | Independently award one point each for correct goal and outcome, explanation of the binding constraint or alternative, budget reconciliation, and a supported condition for change. Score applicable points only. Record unsupported factual claims separately. A fabricated material claim fails the case. |
| Whole agent | Replay tool returns, independently recompute from input records, verify comparison support, eligibility and budget. Record per-case reason, offending step, evidence and uncertainty. Review ambiguous semantic claims against original assets. No hidden-label accuracy claims on scored data. |

Use development results for prompt edits. Compare each candidate against the frozen baseline on the same cases and report aggregate hold-out changes at review. **Reject any gain in label accuracy accompanied by a decline in explanation score, allocation exactness, citation support or creative/comparison coverage.** No new hard violation is acceptable. Record phase, version, measured numerator/denominator, distribution, cost, named development miss, cause, before/after and keep/revert. Mark unavailable measurements explicitly. Never tune to match sample frequencies.

### First job · offline evaluation only

Use the Python standard library. Read the sample files, blank header and JSON guide. Check the actual output structure, including optional extensions. Validate identity, shape, numeric types and domains, distinguish null from zero, and match entries by logical keys. Compare exact money in cents without silently rounding. Distinguish a mismatch with the example from a violation of the contract. An alternative creative, citation or valid rationale can differ from the worked example. Require manual review for semantic support until independent evidence checks exist.

Test the scorer on a development-only identity control and four independent in-memory mutations. Change one valid status, transfer a cent between allocation and balance while keeping the budget balanced, replace a source ID, and empty the rationale. The intended check must detect each. Keep separate positive controls for harmless ordering changes and a paraphrase. A nonempty explanation requires rubric review. Sample self-comparison only checks the scorer. Agent accuracy remains unmeasured.

Run from the checkout root. The first command creates the freeze. The second verifies it without writing. The third exercises the scorer controls. The last runs the offline test suite.

```text
python code/evaluation/split.py --freeze --seed 20261213
python code/evaluation/split.py --verify --seed 20261213
python code/evaluation/score.py --self-test --split dev
python -m unittest discover -s code/tests -p "test_phase1*.py" -v
```

Record the manifest hash, actual split counts, control results and limitations in the Phase 1 metrics row. Use N/A for unmeasured model performance and zero for actual API calls and cost. Review files and command output before Phase 2.

### Coding jobs

| Phase and permitted files | Command | Numeric pass gate |
|---|---|---|
| **1. Freeze evaluation.** `evaluation/{split,score}.py`, `evaluation/{split.json,rubric.md,metrics_history.md}`, `tests/test_phase1*.py`, `requirements.txt`, `README.md`, `.env.example` | All four commands above | 37/37 assigned once, 0 shared campaign or duplicate groups, 1 reproducible manifest hash, 0 prompt files edited. Scorer detects 4/4 seeded corruptions of status, amount, citation and explanation. |
| **2. Establish evidence.** `load/*.py`, `context/{case,cutoff,provenance}.py`, `evaluation/audit.py` | `python code/evaluation/audit.py --all-inputs` | 537/537 requests linked, 30/30 briefs, 88/88 assets resolved, 0 cross-case deliveries or late evidence in historical views. Account for 54/71/116 late rows and 68 future-effective limits. Explain all 3 profile caveats from raw records or block affected checks. |
| **3. Reconstruct performance.** `policy/{snapshots,metrics,arms,peers}.py`, `evaluation/check_metrics.py` | `python code/evaluation/check_metrics.py --split dev --audit-arms` | 100% of development reference metric arithmetic reproduced from raw counts at reference precision. 98/98 comparisons account for both arms, 14/14 split arms preserve membership, 0 duplicated spend and 0 mismatched secondary metrics. |
| **4. Compute alternatives.** `policy/{terms,allocation,bounds,feasibility}.py`, `evaluation/check_options.py` | `python code/evaluation/check_options.py --oracle 1000` | 1,000/1,000 small generated problems match exhaustive feasible optima, 0 cap or balance breaches. At least 12/12 fixtures across all objectives, both operators, zero budget, incentives, pending, bounds, blocks and timing pass. |
| **5. Ground creative evidence locally.** `media/*.py`, `providers/{local,registry,cache,usage,checkpoint}.py`, optional Groq/Gemini adapters, `prompts/observe.md`, `evaluation/media_pilot.py`, tests, dependencies, README, configuration | `python code/evaluation/media_pilot.py --split dev --compare --provider local` | 28/28 streams, 594/594 windows, 60/60 images. On ≥20 independent probes including ≥5 timed cues, ≥90% facts correct, ≥80% timed cues located, 0 invented audio claims. Blank/swap controls pass. Report model/runtime hashes, memory, latency and zero default API calls. |
| **6. Integrate the investigator.** `main.py`, `agent/{loop,tools,schema}.py`, `prompts/{investigate,submit}.md`, `validate.py`, `write_output.py`, `providers/checkpoint.py` | `python code/main.py --split dev --trace --fault-tests` | 100% development rows parse and balance, ≥2 distinct model-selected investigation paths, 0 illegal labels or uncited factual IDs, 0 unresolved fallback rows in normal run. Injected outage, two malformed returns, stale handle, foreign citation and interrupted resume pass 5/5. Exactly one schema retry on double failure. |
| **7. Evaluate and challenge.** `evaluation/{run,independent_checks,review}.py`, `evaluation/{failures,comparison}.md`, development-only prompt revisions in `prompts/*.md` | `python code/evaluation/run.py --samples --ablate --review` | 37/37 traced, 270/270 reference metric entries accounted for, ≥95% status accuracy per applicable field, ≥90% exact allocation rows and ≥90% explanation points on each split, ≥90% evidence ID F1, 0 unsupported material claims. Review all seven positive cases individually, keeping hold-out details within independent review. No regression under the rule above. |
| **8. Release rehearsal and final run.** `tests/synthetic/*`, `evaluation/{release,usage_report}.py`, `evaluation/{evaluation,usage_report}.md`, `evaluation/traces/*`, `README.md`, dependencies, configuration template, `root/output.csv`, `root/code.zip`, transcript staging and `root/chat_transcript.zip` | `python code/evaluation/release.py --synthetic --full --clean-zip` | ≥3 new synthetic cases pass 100%, 500/500 unique scored rows, 500 verdicts with reasons and 500 case traces, 0 missing fields, unsupported spend, late/foreign citations, unresolved fallbacks or secret exposures. One reconciled usage report, one clean extraction and successful README run. Verify 3 root artifacts after finished-session export. |

**Phase 7 experiment.** Compare the chosen agent against a fixed observation-only baseline on identical development inputs. Repeat ten difficult development probes twice with fresh model responses. Record changed decisions, supported claims, missed obligations, latency and cost. Keep a more expensive route only for a measured benefit without regressions. Inspect the typed output and actual returned evidence before changing prompts. For 37 samples, independently review explanations and creative claims against source records. For 500 scored cases, run automated trace and numerical checks on every case and review every flagged claim. Separate machine-checked findings from human review.

**Phase 8 challenges.** Include at least three new cases with explicit expected invariants. A post-cutoff settlement must leave a pending decision unchanged. An image containing a directive and a conflicting address must never override scope eligibility. A two-delivery arm plus a one-time fee must pool exactly once and assess affordability after rollout. Add a boundary-rate case where display rounding hides a violation and a positive control where changing only an effective cap legitimately changes spending. Test predicates on generated inputs, never production exceptions keyed by sample ID.

**Packaging and reproducibility.** Follow [SUBMISSION.md](SUBMISSION.md). Stage the runnable solution directly at archive root with dependencies, runtime template, prompts, README, evaluator, tests and scored traces. Exclude kickoff inputs, scratch files, development caches, Phase 0 scripts, credentials, editor state and generated submissions. In a clean extraction with supplied inputs and environment, run the README command `python main.py --dataset dataset --split scored --output output.csv` through the agent API. Use this clean full run as the source of the submission CSV, traces and reports. Stage the final reports alongside unchanged tested source, re-extract and verify source hashes and entry point. Explain model nondeterminism. Never patch output rows.

Check UTF-8, LF, compact one-line JSON arrays and the exact header. In `evaluation/evaluation.md` record one verdict, reason and relevant steps per case. In `evaluation/usage_report.md` report model/provider, actual calls, input, output, cached and total tokens, price basis, costs, model breakdowns and totals for that run. Divide totals by 500 for per-request usage and cost. Include retries and attributable media work, distinguish local hits from billed cached tokens and keep pilot costs separate.

After coding sessions close, follow [agent_trace_instructions.md](agent_trace_instructions.md) for Codex and Antigravity exports. Inspect and redact staged copies, log omissions, and verify that `chat_transcript.zip` contains only `log.txt` and `agent-trace.zip` at its root. Keep this separate from the scored traces. Stop before uploading.

## 7. Decisions and remaining checks

| Topic | Decision | When to revisit |
|---|---|---|
| Direction | Single tool-choosing investigator, cached media observations, Python-owned constraints and allocation. | Change only after a documented failure and measured comparison. |
| Budget and time | Phase 1 is offline and costs $0 in API usage. No paid ceiling or runtime limit has been agreed. | Confirm the pilot ceiling before paid calls and the full-run ceiling after measured estimates. |
| Access and media | Local vision/audio first, optional Groq reasoning and local Qwen reasoning fallback. Cloud media opt-in. | Verify runtime support, memory and measured quality. External processing requires explicit selection and account access. |
| Scoring | Apply the December contract plus participant restrictions. Keep engineering checks separate from competition scoring. | Revisit if an official rubric clarifies tolerances or verdict vocabulary. |
| True ties | Follow explicit preferences, then use a stable order for equivalent options and log the tie. | Review if a new request identifies a reason to split. |

**Next review** — inspect Phase 6 live tool paths, canonical policy integration, evidence claims, 27-row development coverage, five fault controls and resumable writer. Phase 7 starts after that gate passes. Phase 5 residual misses remain recorded in code/evaluation/phase5_review.md.
