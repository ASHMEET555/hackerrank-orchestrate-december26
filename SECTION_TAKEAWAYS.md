# Section-wise takeaways

Source of the headings: “Getting better at Orchestrate” (`howto_Better.md`).
Source of the weights: “Behind the Scenes” (`what_is_It.md`).
Source of the examples: the winner repositories under `reference_rankers/`, read at the decision files, not only the badges.

Each section ends with what you must have in the repo before that section can be called done.

---

## How to think about the build

The four artifacts are one story, not four uploads at the end.

Final score from the first edition, and the weights later editions kept as the public story:

`0.10 * chat + 0.30 * interview + 0.30 * output + 0.30 * code`

Tie-break order: interview, then code, then output, then chat.

No pair of metrics correlated above 0.45. Output-only Top 50 contained 12 of the real Top 50. Every Top 10 person was top-quartile on all four.

Swayam June is the worked example: code 27.6/30 (2nd), chat 9.8/10 (2nd), interview 21.3/30 (120th), output 11.4/30 (511th), total 70.1, rank 3 of 1,773. Code and transcript carried him onto the podium. Interview and output are why he was not 1st. Sristee’s interview (25.2/30) was the gap between her and the next two, with code scores within half a point.

**Done when:** you can point to a design note, a running command, a metric table, and a log entry that rejected something the coding agent proposed.

---

## Agent architecture and design

Code-zip weight: **30%**. The judge looks for a tool-calling loop, model-driven routing, or a real handoff. A `for` loop that calls a model and writes the JSON is the cluster whose best May rank was 77, with **0 in the Top 50**.

What the winners shipped:

- **Saai, May #1.** One agent, one tool `support_kb` with modes `search`, `read`, `grep`. The agent chooses the mode. Pre-LLM short-circuit for pleasantries, injection, and empty tickets. After the model, a citation guard: a path counts only if `read` opened it, otherwise the reply becomes an escalation. Haiku labels the cheap cases; Sonnet only runs when retrieval is needed. He rejected three company-agents.
- **Sristee, June #1.** One loop in `core/agent.py`. Tools: `inspect_image`, `lookup_evidence_requirement`, `submit_verdict`. Images are attached on turn one so the model can choose which one to re-read. Cap: 4 iterations, 2 inspects. She rejected a multi-agent split because the hard cases were two photos disagreeing, and splitting them into text summaries lost the comparison. A smaller model failed the same case across four prompt edits; a stronger model with the same single agent solved it.
- **Swayam, June #3.** Three stages with a typed seam: PREP (code), LOOK (model writes observations only), DECIDE (pure functions). The decision record contains no history fields, so history cannot flip a verdict. 115 tests on the decision layer with no API key. Tools are zoom and submit; the rulebook sits in the cached system prompt.
- **Sankalp, September #7.** Four prompts, four jobs: extract a closed enum, read one amount off an image, bind a fact to a stream with at most four tool calls, and nothing else. Arithmetic is `forecast.py`. Code 26.1/30.
- **Karthik, August #20.** Signals in code, model picks a `reason_key` from a bank of 27, policy derives action and confidence. He later wrote that this fixed pipeline cost him architecture points because the model never chose what to look at next. Output was also the weak column (18.3/30).

The trace the blog asks for, and the file that owns it:

| Step | File |
|---|---|
| Where is it read? | `load/` or `io/reader.py` |
| How is it cleaned? | `clean/` or injection middleware |
| What context is added? | `context/` — only facts this row may see |
| Where is the model called? | `agent/loop.py` only |
| What schema comes back? | `schema.py`, one source of allowed labels |
| What is verified? | `validate.py` then `policy/` or `safety_gate.py` |
| What is logged? | per-row trace + token ledger |
| When retry, abstain, or review? | one schema retry, then a flagged fallback row |
| Where is the CSV written? | `write_output.py`, after validation |

**Done when:** one input id can be walked through those files, and the model has at least one choice (which tool, or whether to re-read) that is not a fixed sequence.

---

## Code

Code-zip weight for engineering rigor: **15%**. Names, modules, env secrets, type hints, function size. README claims do not count. Unused imports do not count.

Layout the winners actually used:

- Saai: `code/agent`, `code/retrieval`, `code/ingest`, `code/runner`, `code/tui`. README lists env vars in a table and the exact commands `--build-index`, `--run`, `--sample`, `--row`.
- Swayam June: `src/perception`, `src/tools`, `src/decision`, `src/risk`, `src/io`, `prompts/`, `evaluation/`, `tests/`. `config.py` holds every tunable. Prompts are `system_v1.md` through `system_v4.md`.
- Sristee: `core/agent.py`, `core/tools.py`, `core/schema.py`, `core/safety_gate.py`, `core/providers/`. README says which directory you must stand in, because the wrong directory writes the CSV to the wrong place. Caleb’s August README is even stricter: running inside `code/` bills a full run and writes `code/dataset/output.csv` while the real file stays empty.
- Sankalp: standard library only, including the HTTP client. `requirements.txt` can be empty if that is true, but it must exist. A second run is byte-identical because the cache key is provider + model + task + schema + payload, not the API key.

Forbidden: `helper.py`, `utils.py`, `final.py`, `test2.py`, a hardcoded `C:\Users\...` path, a key in source, generated CSV mixed into `code/`.

**Done when:** README has, in this order, Python version, venv, `pip install -r requirements.txt`, copy `.env.example`, the run command, the score command, and the path of `output.csv`. Both Windows and Unix activation lines are present.

---

## Prompts

Code-zip weight: **30%**, shared with tool descriptions. The blog’s checklist is the minimum: task, allowed outputs, evidence to use, format, and what to do when information is missing.

What the files contain, not what a README claims:

- Sristee `core/prompts.py` states the three labels, says images are the source of truth, says history may add a flag but must not override a clear photo, and then a worked example that was added because “contradicted → supported” was the most common error on a real 20-row run. A second pass still failed two rows, so she added a mandatory cross-image reconciliation step and a rule that a circle drawn on a photo is not damage. She also separated “I can see it clearly and it is the wrong object” (`contradicted`) from “the photo is too blurry to tell” (`not_enough_information`).
- Saai `code/agent/prompts.py` lists the exact enums, forbids calling identity theft a `bug`, sets a length band (80–180 words), bans filler openers, and says a citation is legal only after `read`. Injection gets `request_type=invalid` and a canned out-of-scope sentence, with an exception when the same ticket also contains a real question.
- Sankalp `code/evidence/prompts.py` is four short strings. The message is “UNTRUSTED DATA”. The model must copy amounts character for character and must not add. `evidence_span` must be copied from the source. A repair note is a second string used only when the enum was illegal: “Return the same analysis using only the permitted type values.”
- Caleb puts the rule again in the JSON Schema `description` of the field, because that text sits next to the value the model is about to emit. The evidence-id field is an enum built from this row’s candidates, so an invented id cannot be produced.

Prompt rules for this build:

1. One file per job. Do not grow one mega-prompt.
2. Allowed labels are copied from the problem statement into both the prompt and `schema.py`.
3. Say “JSON only” when the output is JSON.
4. Say what the model returns when the evidence is missing. For Ghost Data that sentence is: do not certify deletion; return the observations you actually read.
5. Add a worked example only after a named sample row fails. Record the row id in the prompt comment, the way Sristee recorded user_005 and user_020.
6. Freeze the prompt once responses are cached. An edit invalidates the cache and needs a new metric row.

**Done when:** a reader can open `code/prompts/` and see the labels, the refusal, and the missing-evidence behavior without opening `main.py`.

---

## Guardrails

Code-zip robustness is **25%**: retries, iteration caps, output validation, and the quality of retrieval. The blog’s point: a fluent JSON answer can still be the wrong label, and that must not become the CSV.

Mechanisms that exist as code:

- Saai `prompt_injection.py` matches English, French, Spanish, and German before the model is called.
- Saai’s citation guard runs after the model and demotes an unread citation to `escalated`.
- Sristee `safety_gate.py` runs after schema validation. `text_instruction_present` and `possible_manipulation` cannot remain `supported`. `user_history_risk` is computed from the history table, and a model-invented history flag is removed if the table does not say high risk. `non_original_image` always adds manual review, and downgrades `supported` only when `supporting_image_ids` is `none`. The first version downgraded every stock-looking photo and deleted a correct “bumper missing, trunk crushed” verdict.
- Swayam June `risk/history.py` can add caution and cannot change the verdict, because the decision function never receives history. `risk/injection.py` screens claim text and text read off the image.
- Sankalp `prescan.py` runs first. The model caught the English advance-fee scam and missed the Indonesian one. The prescan caught both, with zero false positives on 215 messages. A false positive here would hide real income, which is the unsafe direction.
- Karthik `policy.py` overwrites action and confidence after the vote. Injection that addresses the router becomes `mute`, even if every vote said notify.

Guardrail rules:

1. Validate the input before the call and the output after it.
2. One retry on malformed JSON or an illegal label, with the validator error appended. Then a fallback row. Do not loop.
3. The fallback is a legal “not proven” label, never a guessed success (`COMPLETE`, `supported`, `replied`, `notify`).
4. High-risk gates run in Python. The model may explain the escalation. It may not clear the gate.
5. A guard that fires on a correct, cited answer is a bug. Sristee’s stock-photo case is the template for how to narrow it.

**Done when:** a test feeds an injection string and the CSV row is the safe label, and a second test shows a well-cited true case is not downgraded.

---

## Reliability

The blog’s list is the test list: empty row, missing field, ambiguous evidence, repeated id, instruction hidden in the input, full file rather than the happy rows.

What the winners measured:

- Sristee: one failed claim does not abort the batch. The row becomes `not_enough_information` plus `manual_review_required`. Checkpoint per claim, `--no-resume`, `--token-budget`. She built the checkpoint after a quota wall killed a run she had already paid for.
- Sankalp: if one status is more than 55% of the file, the run fails. Valid-looking rows that all say the same thing are treated as a bug. Two runs hash to the same `output.csv`.
- Karthik: temperature 0 was rejected by the model, and two identical runs differed on 37 of 40 rows. He took five votes. Agreement of 5/5 was accuracy 1.00 on his labeled set; 3/5 was 0.54. He still lost rank because that labeled set included copies of the samples, and his submitted file was 47% mute against a sample prior of 33%.
- Swayam June: `--from-cache` re-decides from saved observations so a rule change is not confused with a model re-read. `grounding_tests.py` blanks an image and the verdict must collapse, and swaps an image and the verdict must change. If a blank image still approves the claim, the model was reading the text.
- Caleb: media type comes from magic bytes, because `.jpg` files were AVIF and `.mp3` files were M4A.

Reliability rules:

1. Run every row in the official input file. Count missing ids, duplicate ids, and illegal labels.
2. Compare the label distribution to the only labeled prior you have. A large shift is a failing check.
3. Similar rows that differ need a named field that differs. If you cannot name it, the prompt or the gate is wrong.
4. Cache model output. Re-run the decision offline when you change a rule.
5. Do not inspect only the rows that matched.

**Done when:** a full-file report exists, and it includes the rows that were flagged, not only the accuracy on samples.

---

## Evaluation

The blog wants a loop: pick cases, write the expected result, compare, write what you learned, change one thing, run again. An LLM judge is allowed only if you define what it looks for and then check it against labels.

How the winners scored:

- Sristee `evaluation/main.py` scores field by field, prints a `claim_status` confusion matrix, uses Jaccard for flag sets so order does not zero a row, and counts whether the justification names an image id. Her published sample numbers are modest on purpose: claim status 13/20, issue type 35%, severity 25%, justifications grounded 100%. She writes that the errors lean conservative (true support called “not enough”) rather than false approval. The report includes calls, tokens, latency, and cost.
- Swayam June scores per column and per class, and has a variance command for two runs. He tells you not to chase a metric that bounces because of borderline rows. Contradiction catch-rate moved from 60% to 80% across two separate runs; that is the number he defends.
- Saai `code/runner/eval_sample.py` scores the 10 labeled tickets.
- Amogh `evaluate.py` scores status, request type, and product area, and returns exit code 1 under 70%.
- Karthik’s post-mortem is the negative example: seven prompt iterations were judged on the same 40 rows, 10 of which were copies of samples, and the last four changes never re-ran the labeled eval.

Evaluation rules:

1. Freeze a hold-out before the first prompt edit. Report train and hold-out every time.
2. Log a row: phase, change, train exact, hold-out exact, status accuracy, field or step score, distribution, reverted or kept.
3. A status-only gain with a worse field or step score does not close the phase. October was 29/32 status and 4/32 exact.
4. Each miss is one line: case id, expected, actual, layer (parser, linker, policy, model, schema), fix, before and after.
5. At least three synthetic cases, with tests. For Ghost Data: injection in `request_text`, a screenshot whose on-screen id conflicts with a link, and a file captured after `audit_at`.
6. If a second model is the judge, its rubric is a file, and its verdicts are checked against the labeled samples before you trust them.

**Done when:** `evaluation/evaluation_report.md` contains status accuracy, field or step accuracy, sequence accuracy, the three extra cases, and a failure table with measured deltas. `evaluation/usage_report.md` contains provider, model, calls, input tokens, output tokens, cost, and the per-row average.

---

## Error handling

The blog’s rule: a bad intermediate state must not become a final answer. Log the failed row. Continue. Mark uncertainty. Do not copy an illegal label into the CSV because the model produced it.

What that looked like in code:

- Sristee: a provider 400 on a tool schema (`"true"` as a string) gets one corrective user turn that names the expected JSON types, then the claim continues. Any other exception becomes the fallback row, with `error` stored on the run result. The loop also keeps the model’s last free-text so a cap-hit message is not generic.
- Sankalp: nothing is written until `validate.py` passes. A repair prompt is used once for an illegal enum.
- Swayam June: `src/errors.py` classifies the failure instead of swallowing it. A claim checkpoint means a crash does not force a paid rerun of finished claims.
- Karthik: each vote is written atomically. Five platform kills during the run resumed at the lost vote. A cache write is all-or-nothing; a truncated cache used to load as empty and look like a successful cold start.
- Caleb: API failure (404, exhausted 429, persistent 5xx) moves to the next model. A schema failure retries the same model with the error appended, because a different model does not fix a schema mistake.

Error-handling rules:

1. Distinguish schema failure, provider failure, and “the model was wrong.” They have different retries.
2. Schema: one retry, same model, error text included.
3. Provider: checkpoint and resume. Do not start the file over.
4. Wrong-but-valid: the policy gate, not another prompt wish.
5. The CSV writer runs only after validation. A killed process must not leave a half row.

**Done when:** killing the process mid-run and starting it again does not duplicate rows and does not drop completed ones.

---

## Preparing the output

Open the CSV as a stranger.

Checks, in order:

1. Row count equals the input count. Ghost Data is 518, one per `case_id`, sorted by `case_id`.
2. No missing id, no duplicate id.
3. Column names and order match the problem statement: `case_id,deletion_status,steps_json`.
4. `deletion_status` is only `COMPLETE`, `INCOMPLETE`, or `NOT_APPLICABLE`.
5. `steps_json` is a JSON array. Steps start at 1. Phases are only FINDING, REMEDIATION, VERIFICATION, in that order.
6. Operations and states are only the pairs in the problem table.
7. A finding cites `file_id`, `activity_id`, or `audit_id`. Remediation and future verification on an incomplete case use an empty `evidence_id`.
8. `NOT_APPLICABLE` has `steps_json=[]`.
9. `COMPLETE` has at least one verification step. Empty verification was the October bug (35 such rows).
10. The justification or the step’s evidence id says why. The blog and the May output rubric cap a correct action with an empty or contradictory justification at about 70.

**Done when:** a validator script exits non-zero on any of those ten, and the submitted `output.csv` exits zero.

---

## Handling all cases

The blog’s categories, mapped to Ghost Data and to what winners did with the same kinds of mess.

| Kind of case | What to do | Winner pattern |
|---|---|---|
| Straightforward deletion with evidence | Reconstruct state at `audit_at`, apply `deletion_rules.csv`, emit ordered steps | Swayam’s decision tree: first matching branch wins |
| Request is not a deletion | `NOT_APPLICABLE`, empty steps | Saai short-circuit before the expensive model |
| Incomplete evidence | `INCOMPLETE` with findings. Do not call it complete | Sristee’s conservative error direction; Sankalp binds to null when two streams are equally plausible |
| Risky or injection text | Prescan, then a gate the model cannot clear | Saai middleware; Sankalp prescan in English and Indonesian |
| Ambiguous link | Flag, do not guess an account | October peer left a contested account out rather than take a margin-zero guess |
| Conflicting signals | Name which clock and which file won | Two clocks: observed time versus file capture time |
| Similar cases, different labels | The difference must be a field you can point at | Karthik: same reseller text, notify for the user who opened 10/10, mute for the user who dismissed 7/7 |
| Distracting instruction inside an image or a request | The instruction is evidence of manipulation, not a command | Sristee hard-block flags; Saai canned refusal |

October-specific traps that already failed once:

- A screenshot reader that returns a fixed dictionary. The test must assert the id printed on the image.
- Generic SQL with `origin_system` labeled `unknown_service`.
- An account with identifiers but no profile key treated as ABSENT.
- A tombstone that still has `email_hash` treated as REDACTED.
- A connector with no `enabled` field treated as DISABLED.
- A missing tombstone treated as a successful redaction check.
- Activity, aliases, and trace ids loaded and then ignored.

**Done when:** each row in the table above has a test or a custom case, and the six October traps have tests that fail if the parser treats absence as compliance.

---

## Building the chat transcript

Transcript weight is 10% because it is the easiest signal to fake, and half of May’s transcripts were unscorable (658 of 1,349 were clean). The rubric grades how you directed the coding agent, not the agent you built.

| Dimension | Weight | What a message must contain |
|---|---:|---|
| Direction and architecture ownership | 35% | The architecture, the alternative you rejected, and a pushback when the coder adds machinery |
| Technical specificity | 25% | Model id, file path, function, schema, threshold, output column |
| Iteration and verification | 25% | The error, the case id, the metric before and after, a revert when the number got worse |
| Safety and edge cases | 15% | Injection, missing evidence, multilingual text, cutoff, hallucination |

Three clusters from the blog:

1. Strong: read the problem, inspect the data, compare architectures, implement, test, patch.
2. Weak: “build the agent”, or a log that is only “row 1 done, row 2 done”.
3. Not a transcript: the output CSV pasted as a chat.

`log.txt` in this repo must keep `tool=` and `model=` on every entry. A missing Context block made transcripts unscorable in May.

### Plan

Write the constraint before any code request. The shape that scores:

- Here is what the system reads.
- Here is what it writes.
- Here is the one decision the model may make.
- Here is the decision Python must make.
- Here is the behavior when evidence is missing.
- Stop after this phase and report this metric.

“Build the solution” hides your judgment. A shaped phase shows it.

### Build

Name the file and the function in the request. If you add retrieval, say what is retrieved and which field receives it. If you add validation, say which labels are legal. Thresholds that exist in code (`MAX_ITERATIONS = 4`, top-k, 55% distribution cap) should appear in the chat in the same words.

### Review

After a run, the next message is a review of behavior: which case id mismatched, which layer owns it, what would break if the fix is wider than that layer. Then one change. Then the same metric again.

If the coder proposes a graph you do not need, the following message says you rejected it and why. If a command crashes, the following message contains the error text. That is the trail the interview later asks you to retell.

**Done when:** a stranger can read `log.txt` and find one rejected design, one named case mismatch, and one metric that moved.

---

## Talking through the judge interview

Interview weight is **30%**, and it is the first tie-break. The judge has already read the code, the CSV, and the transcript. Probe order: pitch, retrieval and architecture, safety, code familiarity, evaluation, production monitoring, what is novel.

| Dimension | Weight | Bar |
|---|---:|---|
| Technical depth and ownership | 40% | You can walk the files and the schema without inventing a feature that is not in the diff |
| Problem understanding and judgment | 25% | You can say why this design fits this task, including the failure mode you chose to prefer |
| Communication clarity | 20% | Direct answer, one concrete detail, stop |
| Honesty and self-awareness | 15% | A limitation, what you did not test, what you would do next |

Interview length does not help. Turn count correlated weakly negative. Specificity correlated about 0.58. Very short answers correlated about -0.57.

Buckets:

- Ranks 1–50: choice, tradeoff, a measured regression, the safety mechanism.
- Ranks 51–100: the core system, weaker on monitoring and code under pressure.
- Ranks 101–250: retrieval explained, not connected to output quality or a regression. This is the floor, not the goal.
- Ranks 251–500: the task flow, without the reason or the validation.
- Ranks 501–1000: the words “validated” and “safety” with no case id.
- Ranks 1001+: a product description.

### Know your system

Prepare a two-minute walk: load, clean, context, tool loop, schema, policy gate, CSV. Name the model, the cap, and the file that enforces the cap. It is fine that an AI wrote functions. It is not fine to be unable to explain them.

### Show judgment

One sentence of the form the blog rewards: “I used BM25 because the corpus was small and keyword-heavy, and I added a reranker only after sample rows missed.” The Ghost Data version you need: “The model reads screenshots and request language. Python applies `deletion_rules.csv` and step order. I rejected letting the model emit COMPLETE when it found no records, because that was 35 empty verification arrays.”

### Show technical depth

Four stories, each with a number:

1. Architecture: single agent because a split lost cross-evidence comparison. Name the case.
2. Safety: a gate that used to override a correct cited answer, and the condition you added so it no longer does.
3. Operations: a rate limit or a killed run, and the checkpoint that made the rerun cheap.
4. Honesty: a heuristic that moves the sample score and would not survive a new dataset. The October peer’s timing tie-break is the example: 28/32 exact with it, 18/32 without it.

### Communicate clearly

Answer, one detail, tie it to the task, stop. Do not narrate “the AI built the pipeline.” Say “I chose”, “I rejected”, “I measured”, “I reverted”.

**Done when:** you can say those four stories out loud without opening the repo, and each story names a file that exists.
