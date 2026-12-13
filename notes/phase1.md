1. PHASE 1 CONTEXT AND IMPLEMENTATION SCOPE

Implement the offline evaluation foundation for
“Are the Campaigns Working?”

The eventual agent recommends advertising allocations
using campaign records and creative evidence. This phase
builds the scorer and freezes the evaluation split before
runtime prompt development.

The implementation requirements below are self-contained.
Begin implementation after these limited checks:

- Follow the applicable AGENTS.md instructions.
- Check Git status and list existing files under
  code/evaluation/ and code/tests/.
- Read existing files only when you will modify or reuse
  them. Preserve unrelated work.
- Inspect the sample CSV headers and representative JSON
  cells to confirm their actual structure.

Use these inputs directly:

- dataset/sample_marketing_requests.csv
- dataset/sample_output.csv
- dataset/output.csv
- dataset/output_json.md

Load all sample rows programmatically for validation and
splitting. Read the relevant field-guide section when
implementing a particular output check.

Do not reread the Phase 0 reports, historical winner
summaries, methodology documents, submission instructions,
full development transcript or Phase 0 scripts. Their
relevant requirements are incorporated into this brief.

Consult another file only when a specific implementation
question remains unanswered. Read the smallest relevant
section and identify any contradiction you discover.

Your deliverables are:

1. A reproducible development/hold-out split.
2. A frozen, fingerprinted split manifest.
3. An offline field-level scorer.
4. Positive controls and corruption tests.
5. Automated tests and accurate documentation.
6. Actual verification results in the metrics history
   and append-only development transcript.

Keep dataset/ unchanged. Make zero model API calls.
Create no runtime prompts or predictions.

Complete Phase 1, run its required checks and stop for
independent planner review.




============================================================
3. WHY THIS PHASE EXISTS
============================================================

We currently have:

- 500 scored marketing requests.
- 37 worked sample requests.
- 37 corresponding worked output rows.
- 30 campaigns.
- Eight required output columns.
- Five JSON output columns.

The existing Phase 0 profile identified important issues:

- 171 pairs of scored requests share identical non-ID
  request fields but contain different underlying records.

- All 270 sampled primary metric objects have confirmed
  status, even though additional statuses are supported.

- Only seven worked sample rows contain creative
  recommendations.

- Those same seven rows contain comparisons.

- Only two worked samples contain completed A/B tests.

- Several important scored-request scenarios have no
  corresponding worked example.

- A valid-looking source ID can accompany an unsupported
  or fabricated explanation.

- A good-looking allocation can still be supported by
  incorrect calculations or late evidence.

These findings mean ordinary accuracy alone will be an
insufficient evaluation metric.

We need a framework that measures each important component
independently and makes regressions visible.

The evaluation system must distinguish:

- A structurally valid answer.
- An answer matching the worked example.
- A numerically correct answer.
- An evidence-supported answer.
- A semantically useful answer.

These are different properties.

Phase 1 implements the evaluation components that can
already be measured without building the actual agent.

============================================================
4. STRICT PHASE BOUNDARIES
============================================================

YOU MAY IMPLEMENT:

- Sample loading for evaluation purposes.
- Sample identity and coverage validation.
- Output schema checks.
- JSON parsing and validation.
- Development and hold-out splitting.
- Duplicate and near-duplicate grouping.
- Field-level evaluation.
- Numerical output comparison.
- Evaluation diagnostics.
- Synthetic evaluator tests.
- Controlled corruption tests.
- Evaluation documentation.
- Development metrics history.

YOU MUST NOT IMPLEMENT:

- Production database retrieval.
- Campaign allocation logic.
- Marketing policy decisions.
- Historical snapshot reconstruction.
- A/B performance reconstruction.
- Model API calls.
- Model provider integrations.
- Runtime agent loops.
- Runtime tools.
- Multimedia extraction or inference.
- Runtime prompts.
- Production CSV generation.
- Predictions for the 500 scored cases.
- Submission packaging.

Do not create or edit files under code/prompts/.

The development/hold-out split must be frozen BEFORE
the first runtime prompt is authored.

Do not modify any files in dataset/.

Do not regenerate or modify the Phase 0 investigation.

Do not edit PLAN.md.

Do not edit the existing methodology documents.

Do not modify the competition's supplied output template.

Do not add hardcoded mappings from case IDs, filenames,
advertisements or campaigns to expected answers.

Do not make any paid API calls.

============================================================
5. PERMITTED FILE STRUCTURE
============================================================

All implementation belongs under code/.

Create or update the following files as required:

code/
    README.md
    requirements.txt
    .env.example

    evaluation/
        split.py
        score.py
        split.json
        rubric.md
        metrics_history.md

    tests/
        test_phase1_split.py
        test_phase1_score.py
        test_phase1_validation.py

Use additional test_phase1*.py files only when they
provide a distinct testing responsibility.

Preserve existing files and existing work.

In particular:

- Preserve code/phase0/.
- Preserve code/main.py.
- Preserve code/evaluation/main.py.
- Reserve evaluation/evaluation.md and usage_report.md
  for their intended later purposes.

The shared root log.txt must be updated according to
AGENTS.md.

Do not create a competing transcript.

Use Python's standard library for this phase.

The current job does not require an external framework,
machine learning library, API SDK or database dependency.

Avoid unnecessary abstraction.

Do not create generic dumping-ground modules named:

- utils.py
- helper.py
- final.py
- test2.py
- utils2.py

If additional implementation files genuinely become
necessary, identify the specific reason and stay within
the approved architectural boundaries.

============================================================
6. ENGINEERING QUALITY REQUIREMENTS
============================================================

Treat this as a competition-quality production repository.

The source code will be reviewed directly.

A README claiming that something works is insufficient.

The implementation itself must demonstrate the behavior.

Follow these standards:

A. SOURCE ORGANIZATION

- Each module has one clearly defined responsibility.
- Keep file reading separate from pure comparison logic.
- Keep command-line handling separate from core functions.
- Prefer small, composable, named functions.
- Avoid one enormous procedural script.
- Avoid unnecessary classes and inheritance.
- Use meaningful domain-specific names.
- Use explicit types for public functions and data records.
- Use pathlib for filesystem operations.
- Resolve paths independently of the user's machine.
- Preserve compatibility with Windows and Linux.

B. MODULE DOCUMENTATION

Each implementation module should begin with a useful
module docstring explaining:

- Its purpose.
- Its responsibility in the overall project.
- Its expected inputs.
- Its outputs.
- Important invariants.
- Any intentional limitations.

C. FUNCTION DOCUMENTATION

Document public functions and non-obvious private functions.

Explain:

- What the function guarantees.
- What it receives.
- What it returns.
- Which invalid conditions it rejects.
- Important assumptions or edge cases.

D. COMMENTS

Write comments that explain engineering decisions.

Good comments explain:

- Why related requests must remain in one split.
- Why comparisons should be matched by identity.
- Why an empty array is different from a missing field.
- Why JSON null and numeric zero must remain different.
- Why an evidence ID match cannot prove semantic support.
- Why a stable digest is required for reproducibility.

Avoid comments that merely repeat the next line of code.

Keep documentation accurate and concise.

E. RELIABILITY

- No bare except clauses.
- No silently ignored parsing errors.
- No implicit conversion of missing values into zero.
- No silent dropping of duplicate rows.
- No unexplained magic numbers.
- No global mutable state affecting reproducibility.
- No absolute machine-specific paths.
- No secrets, API keys or sensitive configuration.
- No fake test results.
- No unused production dependencies.

Use precise error messages that identify the affected
file, case, field and failure condition where possible.

============================================================
7. JOB A — IMPLEMENT SAMPLE LOADING AND VALIDATION
============================================================

Implement the evaluation input handling needed to read:

- dataset/sample_marketing_requests.csv
- dataset/sample_output.csv
- dataset/output.csv
- dataset/output_json.md as the schema reference

Use a proper CSV parser.

Do not split CSV records using string splitting.

Validate the relationship between the sample requests
and worked sample outputs.

Verify:

1. Every sample request has a nonempty case_id.
2. Every worked sample has a nonempty case_id.
3. No duplicate case IDs exist within either file.
4. Every sample request has exactly one worked output.
5. No unexplained worked output exists.
6. The expected header is present in the correct order.
7. JSON fields can be parsed.
8. JSON fields contain arrays of objects.
9. Missing or malformed fields are reported explicitly.

The dataset currently contains 37 sample requests.

Compute this from the actual input and validate it against
the published expectation.

Do not construct the sample membership from a manually
written list of IDs.

Do not assume IDs are consecutive integers.

Do not rely on matching row order.

Use case_id as the identity.

If a supplied record disagrees with the documented
contract, report the discrepancy with exact evidence.

Do not silently repair supplied data.

============================================================
8. JOB B — IMPLEMENT THE FROZEN HOLD-OUT
============================================================

File:

code/evaluation/split.py

The purpose is to prevent accidental evaluation leakage
and preserve a stable regression set throughout development.

TARGET:

Development rows: 27
Hold-out rows: 10
Seed: 20261213

Implement the split policy in PLAN.md Section 6.

STEP 1 — GROUP RELATED REQUESTS

Construct groups using request metadata and question text.

Requests from the same campaign must remain together.

Identify exact duplicate and near-duplicate questions
using the approved normalization policy.

Normalize:

- Unicode using NFKC.
- Letter case.
- Whitespace.
- Numeric sequences using a common replacement token.

Construct word trigram sets.

Calculate Jaccard similarity between trigram sets.

Link requests when:

- Their normalized questions are identical, or
- Trigram Jaccard similarity is at least 0.80.

For texts containing fewer than three tokens, use exact
normalized matching only.

Combine these links with campaign membership.

Use connected components so that indirect relationships
cannot leak across splits.

For example, if A is related to B and B is related to C,
all three must remain together.

STEP 2 — SELECT GROUPS

Choose complete groups using a reproducible selection
procedure.

Use the following priorities, in order:

1. Preserve group integrity.
2. Achieve the closest feasible split to 27/10.
3. Represent creative-positive and comparison-positive
   samples on both sides where feasible.
4. Prefer keeping previously discussed Phase 0
   walkthrough examples in development where feasible.
5. Resolve remaining ties deterministically using the
   approved seed and stable hashes.

The already-discussed walkthrough cases are identified
in notes/DATA_PROFILE.md Section 6.

These may be used solely as documented prior-exposure
metadata for evaluation splitting.

They must never become runtime prediction rules.

Use only structural presence flags from worked answers
for the limited coverage stratification.

Do not use expected allocations, numerical targets,
correctness, prose, status outcomes or business decisions
to optimize the split.

Use a computationally reasonable grouped selection
algorithm. Avoid brute-forcing billions of combinations.

If an exact split is impossible, report:

- The nearest feasible split.
- The grouping constraint causing the difference.
- The resulting coverage limitations.

Never break related groups merely to achieve a preferred
row count.

STEP 3 — WRITE THE FROZEN MANIFEST

File:

code/evaluation/split.json

Include sufficient metadata for independent reproduction:

- Split policy version.
- Seed.
- Normalization policy and similarity threshold.
- Input file names.
- SHA-256 input fingerprints.
- Development case IDs.
- Hold-out case IDs.
- Group memberships.
- Development and hold-out counts.
- Campaign counts.
- Aggregate structural coverage.
- Any unavoidable coverage limitations.

Do not include:

- Worked answers.
- Expected numerical allocations.
- Expected conclusions.
- Sensitive information.
- Absolute filesystem paths.
- Unstable timestamps.
- Machine-dependent values.

Serialize deterministically using UTF-8 and LF endings.

Print the resulting SHA-256 manifest digest separately.

STEP 4 — FREEZE PROTECTION

Implement:

python code/evaluation/split.py --freeze --seed 20261213

The first successful freeze writes the manifest.

A repeated identical freeze must produce an identical result
without changing the established membership.

A conflicting freeze must fail clearly instead of silently
overwriting the existing split.

Implement:

python code/evaluation/split.py --verify --seed 20261213

Verification must recompute the expected membership,
check input fingerprints and confirm manifest integrity
without writing or modifying the frozen manifest.

A verification failure must return a nonzero exit code.

The split must not depend on Python's randomized hash(),
filesystem enumeration order or CSV row order.

If the input order changes, membership should remain stable.
A changed raw input fingerprint must still be reported.

STEP 5 — REPORT COVERAGE

For development and hold-out, report:

- Request count.
- Campaign count.
- Objective distribution.
- Secondary operator distribution.
- Creative recommendation presence.
- Comparison presence.
- Analyzed comparison presence.
- Proposed comparison presence.
- Empty allocation coverage.
- Available metric status distributions.

Report sparse or missing categories honestly.

Do not move cases after reviewing evaluation results.

IMPORTANT LIMITATION:

Phase 0 has already examined all 37 worked answers.

This hold-out is a regression hold-out with prior exposure.

Do not describe it as a completely unseen or independent
estimate of competition performance.

============================================================
9. JOB C — IMPLEMENT THE FIELD-LEVEL SCORER
============================================================

File:

code/evaluation/score.py

Build a reusable offline scoring component.

It must be capable of comparing a candidate answer against
a corresponding worked sample answer.

It must also support future batch evaluation across a
specified development or hold-out split.

There is no production candidate output yet.

Use in-memory controlled examples and the development
self-test described later.

Do not generate predictions.

The scorer must return structured diagnostic information,
not only a single percentage.

Validate and evaluate all eight output columns.

------------------------------------------------------------
9.1 CASE ID
------------------------------------------------------------

Check:

- Presence.
- Exact identity.
- Missing IDs.
- Unexpected IDs.
- Duplicate IDs.
- Batch coverage.

A missing or duplicate case is a structural failure.

------------------------------------------------------------
9.2 ALLOCATIONS_JSON
------------------------------------------------------------

Match allocations by:

(ad_variant_id, scope.scope_id)

Do not rely on array ordering.

Measure separately:

- Correct funded placement set.
- Missing placements.
- Additional placements.
- Placement precision, recall and F1.
- Allocation amount accuracy.
- Absolute monetary difference.
- Exact allocation match.

Use Decimal or integer cents for monetary comparisons.

Reject non-finite, invalid or negative monetary values.

A zero allocation should not appear as a funded placement.

Do not silently round an invalid amount into a match.

Detect duplicate allocation identities.

Do not assume that a different allocation is automatically
a rule violation. Record whether it differs from the
worked answer and leave independent feasibility verification
to the appropriate later phase.

------------------------------------------------------------
9.3 UNALLOCATED_BUDGET_USD
------------------------------------------------------------

Check:

- Valid numeric value.
- Nonnegative amount.
- Exact match with the worked answer.
- Arithmetic balance against the request's budget.

The known invariant is:

sum(rollout allocations) + unallocated budget
    equals request budget.

Future proposed test cost is excluded from this calculation.

Report balance consistency separately from reference
matching.

------------------------------------------------------------
9.4 DECISION_METRICS_JSON
------------------------------------------------------------

Match metric entries by placement identity and relevant
metric names.

Compare primary and secondary fields independently.

Report:

- Metric entry precision and recall.
- Primary metric name accuracy.
- Primary metric value accuracy.
- Primary unit accuracy.
- Primary status accuracy.
- Secondary metric name accuracy.
- Secondary metric value accuracy.
- Secondary unit accuracy.
- Secondary status accuracy.
- Secondary operator accuracy.
- Secondary limit accuracy.
- Secondary meets_limit accuracy.
- Missing and additional metric entries.

The supported metric statuses from output_json.md are:

confirmed
pending
unavailable
partial_window
projected

The secondary meets_limit field can be:

true
false
null

Respect JSON types.

Do not allow numeric 0 or 1 to masquerade as JSON booleans.

Do not treat null as zero.

Do not treat an absent field as equivalent to an explicitly
provided null field.

Do not treat a pending observation as confirmed.

Include confusion counts for status fields where applicable.

Treat reference-only extensions such as spend_usd,
qualifying_outcomes, numerator and denominator as separately
reported fields when present.

Distinguish documented requirements from conventions
observed in worked examples.

Use documented or reference display precision for diagnostic
numeric comparison.

Do not invent an official scoring tolerance.

Record the chosen comparison policy in rubric.md.

------------------------------------------------------------
9.5 CREATIVE_RECOMMENDATIONS_JSON
------------------------------------------------------------

Evaluate:

- Presence or absence.
- Missing and additional recommendations.
- Variant identity where applicable.
- Creative element availability.
- Proposed change availability.
- Reference availability where relevant.
- Structural completeness.

A new creative without a base variant can legitimately
have a null ad_variant_id.

Do not assume every recommendation must reference an
existing advertisement.

Do not use exact prose equality as the definition of
creative correctness.

Do not use keyword similarity as proof of factual support.

Record items requiring semantic or multimedia review as
such.

Visual correctness, timestamp accuracy and semantic support
will receive deeper verification in later phases.

------------------------------------------------------------
9.6 COMPARISONS_JSON
------------------------------------------------------------

Supported comparison statuses:

analyzed
proposed

For completed comparisons:

- Check comparison_id.
- Check arm identity where applicable.
- Check the presence of varied and held_fixed.
- Check the availability of a finding.
- Report missing and additional comparisons.

For proposed comparisons:

- Check that comparison_id is null.
- Check arm definitions.
- Check varied and held_fixed.
- Check for a decision_rule.
- Compare documented feasibility fields when available.

Match analyzed comparisons by comparison_id.

For proposed comparisons without an ID, avoid silently
matching ambiguous records based only on their position.

Use explicit matching rules and report unresolved ambiguity.

Measure comparison status accuracy separately.

Do not claim that an experiment is causally valid merely
because all the JSON fields exist.

------------------------------------------------------------
9.7 EVIDENCE_REFS_JSON
------------------------------------------------------------

Compare source IDs as sets.

Measure:

- Evidence ID precision.
- Evidence ID recall.
- Evidence ID F1.
- Missing reference IDs.
- Additional reference IDs.
- Missing evidence detail.
- Repeated references where applicable.

Do not treat every additional legitimate source as a
fabrication simply because the worked answer omitted it.

Keep these properties distinct:

1. Matches a worked evidence ID.
2. Exists in the underlying dataset.
3. Was retrieved by the runtime agent.
4. Was available by the historical cutoff.
5. Actually supports the accompanying claim.

Phase 1 can directly measure the first property and
structural completeness.

The remaining evidence checks are responsibilities for
later phases.

Mark them as unverified where applicable.

Never report them as passed without checking them.

------------------------------------------------------------
9.8 RATIONALE
------------------------------------------------------------

Check that the rationale is present, textual and nonempty.

Implement a separate explanation review rubric.

The rubric awards one point for each applicable criterion:

1. Correct client goal and qualifying outcome.
2. Explanation of the binding constraint or meaningful
   alternative.
3. Correct budget reconciliation.
4. Supported condition that would change the decision.

Allow explicitly non-applicable criteria with a reason.

Do not assume longer explanations are better.

Do not grade correctness by counting words.

Do not require identical wording to the worked answer.

Do not classify a paraphrase as incorrect solely because
its text differs.

Empty or whitespace-only explanations must fail the
structural check.

A nonempty explanation is not automatically correct.

Semantic correctness must remain unreviewed until evaluated
by an appropriate independent review process.

============================================================
10. SCORING DESIGN AND HONEST REPORTING
============================================================

Do not create a fake official HackerRank score.

No official December scoring formula is currently available
in the supplied task statement.

Implement separate diagnostic measures for:

A. Structural validity.
B. Allocation exactness.
C. Monetary accuracy.
D. Metric status accuracy.
E. Metric value accuracy.
F. Evidence ID precision, recall and F1.
G. Comparison coverage.
H. Creative recommendation coverage.
I. Explanation completeness.
J. Semantic review status.

Define:

- Numerator.
- Denominator.
- Matching identity.
- Treatment of missing entries.
- Treatment of additional entries.
- Treatment of empty references.
- Treatment of unavailable values.
- Treatment of genuinely inapplicable checks.

Record these definitions in rubric.md.

Avoid inflated metrics.

For example, 30 of the 37 worked samples have no creative
recommendation entries.

A candidate returning [] for every creative field must not
appear successful just because many references are empty.

Report positive-case performance separately.

If two empty sets provide no meaningful positive examples,
record the corresponding measure as N/A with support count
zero where appropriate.

Do not allow missing candidate entries to disappear from
the evaluation denominator.

Do not silently match records using array position.

If matching is ambiguous, report the ambiguity.

For every failure, support an actionable diagnostic record
containing the relevant information:

- case_id
- Output field
- Nested field path
- Expected value where appropriate
- Actual value
- Failure category
- Concise explanation

Keep hold-out feedback aggregate-only during development.
Do not expose worked hold-out answers through routine
diagnostics.

============================================================
11. JOB D — IMPLEMENT SCORER SELF-TESTS
============================================================

Implement the following command:

python code/evaluation/score.py --self-test --split dev

This command tests the scorer itself.

It must not call an AI model or create a submission file.

Use the already frozen development split.

Select suitable development examples programmatically.

Do not hardcode a particular case's expected answer into
production evaluation logic.

Perform the following tests using independent deep copies
or equivalent isolated in-memory records.

CONTROL 1 — IDENTITY

Compare a valid development reference with itself.

All applicable structural and exact-reference checks
must pass.

Semantic checks without an independent review must remain
unreviewed.

Label this explicitly as a scorer identity control.

It is not model accuracy.

CONTROL 2 — ORDER INVARIANCE

Reorder allocations, evidence references and other
order-insensitive collections.

Confirm that logically identical collections receive the
same score.

Preserve ordering where the task makes it meaningful.

CONTROL 3 — PARAPHRASE

Use a synthetic or independently written equivalent
rationale.

Confirm that the scorer does not declare the explanation
incorrect based on text inequality.

Semantic review should remain separate.

NEGATIVE TEST 1 — STATUS CORRUPTION

Change a valid metric status to a different allowed status.

The scorer must detect a reference status mismatch even
though the new label is syntactically legal.

NEGATIVE TEST 2 — ALLOCATION CORRUPTION

Change a funded allocation by $0.01.

Adjust the unallocated balance in the opposite direction
so that the overall budget remains balanced.

The scorer must detect the incorrect allocation amount
while preserving the budget-balance pass.

NEGATIVE TEST 3 — EVIDENCE CORRUPTION

Replace a genuine evidence ID with a synthetic unknown ID.

The scorer must detect the evidence-set difference and
report missing and additional IDs.

Do not claim database nonexistence unless independently
verified.

NEGATIVE TEST 4 — EXPLANATION CORRUPTION

Replace a valid rationale with an empty string or
whitespace.

The structural explanation check must fail.

Required result:

- All positive controls behave as intended.
- All four independent corruptions are detected.
- Each corruption triggers the intended diagnostic.
- No supplied reference file is modified.
- No production prediction is created.

Do not implement a self-test that merely recognizes
the synthetic mutation values.

The test must exercise the normal comparison logic.

============================================================
12. JOB E — AUTOMATED TEST SUITE
============================================================

Use Python unittest.

Tests must exercise actual behavior.

Where possible, use temporary directories and small,
synthetic fixtures independent of the competition data.

Include tests covering the following conditions.

SPLIT TESTS

- Reproducibility with the same seed.
- Stable membership after input row reordering.
- Zero case overlap.
- Zero campaign overlap.
- Zero duplicate-family leakage.
- Transitive grouping.
- Near-duplicate threshold boundaries.
- Short-text handling.
- Duplicate case ID rejection.
- Missing worked row rejection.
- Unexpected worked row rejection.
- Closest feasible split when exact size is impossible.
- Refusal to overwrite a conflicting frozen manifest.
- Detection of changed input fingerprints.
- Detection of manipulated manifest membership.

SCHEMA AND TYPE TESTS

- Malformed JSON.
- JSON object where an array is required.
- Non-object elements inside an array.
- Missing required columns.
- Duplicate header fields.
- Missing nested fields.
- Invalid status.
- Invalid secondary operator.
- Invalid comparison status.
- String pretending to be a boolean.
- Numeric value pretending to be a boolean.
- Null versus zero.
- Empty arrays.
- Null creative variant for a new concept.
- Invalid monetary values.
- Non-finite numbers.

SCORING TESTS

- Correct identity comparison.
- Reordered collections.
- One-cent monetary difference.
- Balanced but incorrect allocation.
- Missing funded placement.
- Additional funded placement.
- Duplicate funded placement.
- Missing metric entry.
- Additional metric entry.
- Confirmed versus pending status.
- Measured zero versus unavailable value.
- Evidence precision and recall.
- Unknown evidence reference.
- Missing rationale.
- Paraphrased rationale.
- Empty-reference behavior.
- Duplicate evidence handling.
- Missing comparison.
- Missing creative recommendation.
- Ambiguous proposed comparison matching.

RELIABILITY TESTS

- All tests run without an API key.
- Invalid inputs produce useful diagnostics.
- One malformed candidate row is reported without silently
  discarding the rest of the candidate batch.
- Missing expected cases remain visible in the results.
- Verification does not modify the frozen manifest.
- Evaluation does not modify dataset inputs.

Do not create meaningless tests merely to increase the
test count.

Prefer behavior-based tests over tests that repeat the
implementation.

Use independently constructed expected results for
numerical examples.

A bug in the implementation must be capable of causing
a test failure.

============================================================
13. JOB F — EVALUATION DOCUMENTATION
============================================================

Create:

code/evaluation/rubric.md

The document must explain:

1. Why evaluation is frozen before prompt development.
2. How development and hold-out membership is constructed.
3. How leakage is prevented.
4. What prior exposure from Phase 0 means.
5. Actual split composition.
6. Sparse categories and coverage limitations.
7. Each metric and its mathematical definition.
8. Matching keys for each output field.
9. Numerical precision and monetary policy.
10. Empty arrays, nulls and measured zeros.
11. Structural versus semantic correctness.
12. Worked-answer disagreement versus business-rule failure.
13. Which checks are implemented now.
14. Which checks remain for later phases.
15. What constitutes a regression.
16. How to reproduce verification and self-tests.

Document this project-wide regression rule:

A change that improves label or status accuracy while
reducing allocation correctness, evidence support,
creative/comparison coverage or explanation quality
does not automatically pass.

Under PLAN.md, such a regression must be rejected and
investigated.

Every reported improvement must identify:

- What changed.
- Why it changed.
- Which measured failure motivated it.
- The metric before.
- The metric after.
- Whether the change was retained or reverted.

Do not invent evaluation results for a model that has
not been implemented.

============================================================
14. JOB G — README AND REPRODUCIBILITY
============================================================

Update code/README.md.

The README must accurately reflect what exists at the
end of Phase 1.

Include:

- Project purpose.
- Current development phase.
- Supported Python version.
- Directory responsibilities.
- Required input files.
- Working directory for every command.
- Virtual environment creation.
- Windows activation instructions.
- Linux/macOS activation instructions.
- Dependency installation.
- Environment configuration.
- Split creation command.
- Split verification command.
- Scorer self-test command.
- Automated test command.
- Expected output of each command.
- Generated file locations.
- Known limitations.
- Troubleshooting for common validation failures.

Clearly distinguish implemented commands from future
planned functionality.

Do not document a nonexistent production run command
as working.

Create code/requirements.txt.

If this phase uses only the standard library, state that
in a comment and avoid unnecessary dependencies.

Create code/.env.example.

Document the planned provider environment variable names
with empty values only.

GEMINI_API_KEY=
GROQ_API_KEY=

State clearly that no API key is required for Phase 1.

Do not create or modify a real .env file.

Do not inspect, print or record credential values.

============================================================
15. JOB H — DEVELOPMENT METRICS HISTORY
============================================================

Create or append to:

code/evaluation/metrics_history.md

This is a permanent engineering record.

Use a structure compatible with TWO_AGENT_PROTOCOL.md.

Include at minimum:

- Timestamp.
- Phase.
- Change.
- Development exact match.
- Hold-out exact match.
- Status accuracy.
- Field-level precision, recall or F1.
- Distribution.
- Test results.
- API calls.
- Estimated cost.
- Decision and notes.

For Phase 1 record the actual:

- Development size.
- Hold-out size.
- Campaign overlap.
- Duplicate-group overlap.
- Manifest SHA-256.
- Number of automated tests.
- Number of passing and failing tests.
- Positive-control results.
- Four corruption-test results.
- API calls and API cost.

Since no production model exists yet:

- Agent development accuracy = N/A.
- Agent hold-out accuracy = N/A.
- Actual agent field-level performance = N/A.
- API calls = 0.
- API cost = $0.

Do not report self-comparison as 100% agent accuracy.

Do not fabricate metric improvements.

If a test fails during implementation, document the actual
problem, correction and final measured outcome.

Use real timestamps and real results.

============================================================
16. JOB I — DEVELOPMENT TRANSCRIPT
============================================================

Follow AGENTS.md precisely.

Use the existing top-level log.txt.

The transcript must remain append-only.

Preserve earlier entries.

Use UTF-8 with LF line endings.

If this is a new coding session, append the required
session-start record.

Append the actual user turn using the required four
plain-text section labels:

User Prompt:
Agent Response Summary:
Actions:
Context:

Use the real tool and runtime model identifiers when
available.

If unavailable, document that they are unavailable.

Include:

- The requested phase.
- Files inspected.
- Important implementation decisions.
- Commands executed.
- Actual verification outcomes.
- Failed tests or unexpected conditions.
- Corrections.
- Remaining limitations.
- Confirmation that Phase 2 was not started.

Do not fabricate development activity.

Do not include credentials, private reasoning or secrets.

Verify the transcript entry after writing it.

Keep the transcript out of version control.

============================================================
17. MANDATORY EXECUTION COMMANDS
============================================================

After implementation, run the following commands from
the repository root.

COMMAND 1

python code/evaluation/split.py --freeze --seed 20261213

COMMAND 2

python code/evaluation/split.py --verify --seed 20261213

COMMAND 3

python code/evaluation/score.py --self-test --split dev

COMMAND 4

python -m unittest discover -s code/tests -p "test_phase1*.py" -v

Use the equivalent supported Python launcher if required
by the Windows environment.

Record the exact command actually executed.

Also verify:

- Repeated freeze stability.
- Manifest digest stability.
- Existing dataset integrity.
- Git status for unintended modifications.
- No generated submission CSV.
- No runtime prompt changes.
- No API usage.
- No secrets in newly created files.

If a command fails:

1. Read the actual error.
2. Diagnose the underlying cause.
3. Correct the implementation within Phase 1 scope.
4. Rerun the failing check.
5. Rerun the relevant regression tests.
6. Record the correction and outcome.

Do not weaken an acceptance criterion to achieve a pass.

Do not change a supplied sample to make a test pass.

============================================================
18. PHASE 1 ACCEPTANCE GATE
============================================================

Phase 1 is ready for planner review only when:

[ ] All 37 sample requests are accounted for.

[ ] All 37 worked sample rows are accounted for.

[ ] Every sample appears in exactly one split.

[ ] Development and hold-out overlap is zero.

[ ] Campaign overlap is zero.

[ ] Duplicate-family leakage is zero.

[ ] The target 27/10 split is achieved or the nearest
    feasible alternative is rigorously documented.

[ ] The frozen manifest is reproducible.

[ ] Manifest SHA-256 is recorded.

[ ] Conflicting freezes are rejected.

[ ] All eight output columns have evaluation coverage.

[ ] All five JSON columns have structural checks.

[ ] Status, numerical, allocation, evidence and explanation
    checks are independently measurable.

[ ] All positive controls behave correctly.

[ ] All 4/4 controlled corruptions are detected.

[ ] All automated tests pass.

[ ] Evaluation limitations are explicitly documented.

[ ] README matches actual execution.

[ ] requirements.txt is accurate.

[ ] .env.example contains no credentials.

[ ] metrics_history.md contains a real Phase 1 entry.

[ ] log.txt has been correctly appended.

[ ] No original dataset files were modified.

[ ] No runtime prompts have been created or edited.

[ ] No model API calls were made.

[ ] No production predictions were generated.

[ ] No later phase has been implemented.

If any requirement remains unresolved, report it honestly.

Do not claim completion merely because the scripts run.

============================================================
19. REQUIRED FINAL RESPONSE TO THE PLANNER
============================================================

Once the work is complete, provide a structured report
in the following order.

1. PHASE 1 IMPLEMENTATION SUMMARY

Explain what was implemented and why.

2. FILES CREATED OR MODIFIED

Provide a table containing:

File | Responsibility | Important design decision

3. FROZEN SPLIT REPORT

Provide:

- Total samples.
- Development count.
- Hold-out count.
- Campaign counts.
- Campaign overlap.
- Duplicate-group overlap.
- Coverage distribution.
- Manifest SHA-256.
- Any limitations.

4. SCORER CAPABILITIES

Explain which checks are operational for each of the
eight output columns.

Clearly identify checks deferred to later phases.

5. CONTROLLED CORRUPTION RESULTS

Provide a table containing:

Test | Expected behavior | Actual behavior | Result

Include all four negative tests and the positive controls.

6. AUTOMATED TEST REPORT

Provide:

- Commands executed.
- Total tests.
- Passed tests.
- Failed tests.
- Skipped tests.
- Relevant execution output.

7. ENGINEERING DECISIONS

Explain the main decisions in simple language, including:

- Why campaigns are grouped.
- Why exact CSV row matching is insufficient.
- Why monetary comparisons require precise arithmetic.
- Why evidence ID matching cannot prove factual support.
- Why Phase 0 exposure limits hold-out independence.

8. PROBLEMS DISCOVERED AND CORRECTED

List actual problems encountered, their causes and fixes.

Do not invent a bug to make this section look impressive.

9. LIMITATIONS AND OPEN QUESTIONS

List remaining uncertainties and what cannot yet be
verified.

10. PHASE GATE CHECKLIST

Report every acceptance criterion as:

PASS
FAIL
or BLOCKED

Support each result with a file, test or measured value.

11. METRICS HISTORY ENTRY

Show the actual Phase 1 row written to metrics_history.md.

12. REPRODUCTION COMMANDS

Provide the exact commands the planner can execute to
independently verify the implementation.

============================================================
20. FINAL STOP CONDITION
============================================================

You have authorization to implement and verify Phase 1.

Do not proceed into Phase 2.

Do not design additional architecture.

Do not implement the database retrieval engine.

Do not begin model experimentation.

Do not create runtime prompts.

Do not produce output.csv.

Do not modify the planner's decisions.

Complete this phase carefully.

The planner will independently inspect the source code,
frozen manifest, tests, diagnostics and metrics history.

Your summary alone will not constitute acceptance.

End your response with:

"PHASE 1 IMPLEMENTED — AWAITING INDEPENDENT PLANNER REVIEW"

Use that statement only if the implementation is actually
complete. Otherwise identify the specific blocker and
remaining work.