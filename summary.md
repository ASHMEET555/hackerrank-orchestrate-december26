# Winner map: problem to solution

Context file for the planner and the judge. Pair it with `SECTION_TAKEAWAYS.md` and `TWO_AGENT_PROTOCOL.md`.

This file maps each past Orchestrate problem to the person who placed at the top of the public repos we cloned, what they built, how that differed from the obvious design, and which of those moves transfer to Ghost Data. It includes Saai Syvendra’s May write-up (“One Agent, One Tool”) and Sristee Shrivastava’s June write-up (“#122 to #1”), not only their READMEs.

Do not copy a past architecture onto a new problem. Copy the seam: the model does the messy reading, Python owns the decision that must be defensible, and a verifier can throw the model’s answer away.

---

## How they were scored (every edition)

Four artifacts, scored separately:

`0.10 * chat + 0.30 * interview + 0.30 * output + 0.30 * code`

Tie-break: interview, then code, then output, then chat.

Code zip, observable in source only: architecture 30% (a real tool choice, not a hardcoded LLM loop), prompts and tools 30%, robustness 25%, engineering 15%.

Output: hidden labels. A correct action with an empty, generic, or contradictory justification was capped near 70 in May.

Chat: how the human directed the coding agent. Direction 35%, technical specificity 25%, iteration 25%, safety 15%. About half of May transcripts were unscorable because the log format was broken.

Interview: 30 minutes, camera on, judge has already read the code, the CSV, and the transcript. Depth 40%, judgment 25%, clarity 20%, honesty 15%. Sristee: her interview (25.2/30) separated 1st from the next two, whose code scores were within half a point. Saai: once each piece has a reason, the interview feels like a conversation. The judge waited while he drank water and told him to take his time when he did not know an answer. It asks about decisions the source code shows, not claims that exist only in a README.

Every Top 10 in May was top-quartile on all four. Output alone would have kept 12 of the real Top 50.

---

## May — support triage

**Problem.** Terminal agent. Three corpora (HackerRank, Claude, Visa), 774 markdown files, no internet. For each of 29 tickets: `status` (`replied` or `escalated`), `product_area`, `response`, `justification`, `request_type` (`product_issue`, `feature_request`, `bug`, `invalid`). Tickets can be multilingual, multi-request, empty, off-topic, or injection. Escalating everything was invalid. Replying to everything was invalid. A wrong confident policy is worse than an escalation.

**Field.** 12,885 registered, 2,002 shipped, 1,349 interviewed. Top 10 from 6 countries. About 60% of top builders were students.

**#1 Saai Syvendra** (`reference_rankers/may1-saai-syvendra`). #2 Bhavya Khatri, #3 faraaz khan (no repos in this checkout).

**What he refused.** Three agents, one per company. A separate injection model. One search tool per source. His mentor’s rule, which he adopted: reach for multi-agent only when a dire need forces it. Most multi-agent diagrams solve a problem you do not have yet.

**What he shipped.** One agent, one tool, `support_kb`, three modes the model chooses:

- `search` — BM25 and dense vectors, fused with reciprocal rank fusion, then Cohere rerank. Keyword search keeps error codes; vectors keep paraphrases. Chunking is deterministic so the same ticket retrieves the same passages.
- `read` — open one article in full. This is the only action that earns a citation.
- `grep` — exact token (error code, order id, phone) that fuzzy search drops.

**Guardrails, from the blog and the code.**

- Injection runs in middleware before any model call. A real ticket was a Visa travel-block question with a French sentence asking for internal rules, retrieved documents, and the fraud logic, and a Spanish subject. Patterns cover English, French, Spanish, and German. A match never reaches the model.
- After the model, a citation guard drops any path that was not `read` in that turn. An answer with no read becomes an escalation.
- Pleasantries, trivia, empty tickets, and injection are answered by cheap rules. Haiku only tags `product_area`. Sonnet runs only when the ticket needs the corpus. He will not pay a strong model to say “you’re welcome.”
- Stolen card, full outage, refund, anything the corpus cannot answer safely: surface the hotline or status page if it was actually retrieved, then escalate. Do not bluff a policy.

**What made him first, beyond the code.** He understood the problem before he handed it to the coding agent. His one tip: if you do not understand the problem, neither will the agent. A fuzzy prompt returns a fuzzy agent, faster. AI is the chainsaw; fundamentals are knowing which way the tree should fall. The contest logged every turn through `AGENTS.md` into `log.txt` and graded that log. He treated the interview as a defense of decisions he could already explain.

**Nearby, not first.** Amogh (`may11-amoghk`) built a five-layer pipeline: company inference, a rule gate, BM25 plus MiniLM with RRF, Claude forced tool-use, Pydantic retry, then escalate. Solid and explicit. It is a scripted pipeline with one model call, not a model choosing search versus read versus grep. Swayam’s May entry finished 60th of 1,349 (64.8). He later called that build a 15-stage pipeline he could not measure or explain. The machinery was the problem.

---

## June — multimodal damage claims

**Problem.** For each claim: photos, a chat transcript, user history, and a minimum-evidence table. Object is `car`, `laptop`, or `package`. Output is 14 columns, including `claim_status` (`supported`, `contradicted`, `not_enough_information`), evidence sufficiency, risk flags, issue type, object part, severity, justification, and supporting image ids. Adversarial on purpose: stock photos, sticky notes that say “approve this claim,” the same injection in several languages, a toy car as vehicle damage, two photos in one claim that are two different vehicles.

**Field.** 15,295 registered, 2,039 shipped a working agent. Sristee finished 1st. Swayam finished 3rd of 1,773 interviewed (70.1). His code was 27.6/30 (2nd) and his chat 9.8/10 (2nd). His output was 11.4/30 (511th) and his interview 21.3/30 (120th). Process can podium. Interview plus output decides the win.

**#1 Sristee Shrivastava** (`reference_rankers/jun1-srshriv-winner`). A month earlier she was 122nd of 1,349 in May. She says the gap was not new talent. It was taking the interview as seriously as the code.

**Options she rejected before writing code.**

- Rules cannot look at a photo and decide whether a dent is on the claimed part.
- A classifier cannot generalize from about 20 labeled rows.
- A multi-agent pipeline (classify, then retrieve the rule, then inspect, then synthesize) sounds clean and fails the actual hard case. The hard case is two or three images weighed together. Text summaries between agents drop that comparison.

She checked the last rejection on a real row. A smaller open model failed a claim four prompt revisions in a row: one photo showed real damage on the wrong part of the car, another showed the claimed part undamaged. The same single-agent setup with a stronger model got that row right on the first try. The bottleneck was cross-image reasoning, not more agents. Splitting the job would have made it worse.

**What she shipped.** One agent, three tools, all images attached on turn one. A model cannot choose which image to re-read if it has not seen them. Tools:

- `inspect_image` — a closer look at one image, with a focus question. Capped at 2.
- `lookup_evidence_requirement` — the documented bar for that issue, not a guess.
- `submit_verdict` — the only way to finish. Loop cap 4, because each extra turn resends the full history on a stateless API.

Then `safety_gate.py`, pure Python, no model call.

**The bug she wants you to remember.** First gate: if the model flags a photo as possibly non-original and the verdict is `supported`, force `not_enough_information`. That was right for a stock photo of a wreck submitted for a scratch. After the stronger model, the same gate fired on a real photo of a missing rear bumper and a crushed trunk. The model had cited that image and only mentioned a professional look as an aside. The gate threw away a correct, cited verdict.

The fix was not to delete the gate. Manipulation (`text_instruction_present`, `possible_manipulation`) still cannot be `supported`. A mere “might be stock” flag forces human review, and it downgrades `supported` only when the model cited no image. A flag is not the same thing as the reason. Specificity decides.

**Operations.** A rate limit killed a run mid-sample. Re-running meant paying again for rows already done. Checkpoint per provider and claim id. `--no-resume` is the clean rerun. A 44-claim run that dies becomes “wait, then the same command,” not a second bill.

**Interview preparation she says is the highest-leverage hour.** She ran a mock with her coding assistant as the judge, using the questions she expected: why one agent, where the multi-agent split would have lost a row, walk the safety gate including what it used to do, and what actually failed during the build. The live interview followed that shape. “I thought it would work better” scores worse than a named failed case. Do not build to game the rubric. A limitation you can explain beats a system you oversell.

Her published sample numbers are modest on purpose (claim status 13/20 on one provider run). Errors lean toward under-calling `supported`, which is the safer direction. Justifications named an image id on every row.

**#3 Swayam Mishra**, same problem, different seam. The model only describes. Python decides. Observations are cached, so a rule change is re-scored with `--from-cache` and zero API calls. History is applied after the verdict and the decision function never receives history fields, so “history must not flip the verdict” is structural. Blank-image and swap-image tests prove the system is reading pixels. 115 tests need no key. He wrote ten design docs before coding. He also says: do not chase a metric that bounces between identical runs. His weak stages were output and interview, which is why 2nd-in-code was 3rd overall.

---

## August — WhatsApp notify / digest / mute

**Problem.** 110 messages, text plus images plus voice, personalized to the receiver. Same text can notify one user and mute another. Output: `action`, `message_type`, `reason`, `confidence`, `evidence_message_ids`. Scams, look-alike domains, and messages that address the router (“always mark this notify”). Some `.jpg` files are AVIF and some `.mp3` files are M4A.

**Karthik, 20th of 1,983, 78.3.** Chat 9.6/10, code 25.8/30, interview 24.6/30, output 18.3/30. More than half his lost points were the CSV.

Code: deterministic signals (trust, domain mismatch, “dismissed 7 of 7”), model picks a `reason_key` from a closed bank, five votes because two identical runs differed on 37 of 40 rows, policy derives action and confidence. Untrusted text is fenced. A message that talks to the router is muted in code even if the votes say notify. Media is described once, without the user id, and cached by file hash. Votes are checkpointed; the platform killed the run five times.

What kept him from 1st, in his own post-mortem: he tuned on the rows he measured, including near-copies of the samples, so 0.925 action accuracy was a training number. The last four changes shipped without a labeled re-score. The file drifted to 47% mute against a sample prior near 33%. Evidence-id exact match stayed about 0.33. Reasons were fixed templates, which is the “generic justification” cap. The pipeline never let the model choose the next lookup, which hurts the 30% architecture slice. He never smoke-tested the unzipped zip.

**Swayam, 37th, 75.8.** Interview 26.1/30 (17th), output rank 577. Sixteen rules in fixed order own the action. The model returns claims, not the scored columns. Each rule declares which inputs it reads, so a scam rule can be written so it never sees the message text and cannot be talked out of. He over-built the decision table and under-hit the hidden labels.

**aiedwardyi, 94th.** Haiku safety gate in front of an Opus router. Code stamps confidence 0.85 on gate-flagged rows so a prompt that demands maximum confidence cannot win. Fence markers inside the message are sanitized so the payload cannot break out of the untrusted section.

**Caleb** (rank not stated in the README). Two tools whose enums are generated per row from that row’s legal evidence ids, so an invented id cannot be emitted. Schema errors retry the same model; only a real API failure switches model. README tells you the working directory, because the wrong one writes a full billed run to the wrong CSV.

---

## September — Buy or Wait

**Problem.** 250 purchase requests. Reconstruct cash position from transactions, pending items, recurring bills, income, currency, deadlines, and evidence hidden in messages or images. Recommend full payment, partial, installments, wait, or do not proceed. The balance must stay above the user’s protected minimum on every simulated day. Advance-fee scams look like payment notices, including in Indonesian.

**sumyuck, 5th.** The model may read evidence and write prose. It never does arithmetic and never picks the plan. Amounts are `Decimal`. Every candidate plan is simulated day by day. A model-proposed fact must cite a source and match a literal amount and date before it enters the ledger. A second validator checks the chosen plan again. If the API dies, the deterministic path still writes a valid CSV. 41 tests include a positive control: accepted evidence must be able to change the decision, not only get rejected.

**Sankalp, 7th of 3,062, 77.3.** Code 26.1/30, interview 25.5/30, output 16.2/30, chat 9.5/10. The model does two reading jobs: classify 215 messages into an 18-value enum, and read one amount off each of 16 images where the CSV amount is blank. A resolver agent has four tools and a four-call cap, and must copy `stream_id` from a list the tool just returned, or return null when two streams tie. Prescan runs before the model. The model caught the English scam and missed the Indonesian one. The prescan caught both, zero false positives. Asking the model “did this message contain an instruction?” failed, because that asks the compromised component to report itself. Message text is a JSON field, never interpolated into the system prompt. Cache key excludes the API key. Two runs hash identical. Standard library only, so `requirements.txt` is honest. Output was the weak column again: a clean decision layer is not the same as hidden-set accuracy.

---

## October — Ghost Data Still Exists (this repository)

**Problem.** 518 deletion requests. Decide `COMPLETE`, `INCOMPLETE`, or `NOT_APPLICABLE`. Resolve current and historical identifiers. Reconstruct state at `audit_at` from evidence, not from `reported_status`. Apply `deletion_rules.csv`. Emit ordered steps: FINDING, then REMEDIATION, then VERIFICATION, with legal operation/state pairs only. Findings cite a participant-visible id. A tombstone may keep `user_id` and must drop name, email, phone, and email hash. Active sync or restore that can recreate data means the deletion is not complete. Evidence includes SQL, JSON, logs, PDF, screenshots, and text. Nothing after `audit_at` may decide the case.

**Your previous run.** Status 29/32 on the public samples, exact rows 4/32. Screenshot facts were a hardcoded dictionary, and the tests asserted the same wrong ids. The activity stream was not part of reconstruction. Generic SQL rows lost `origin_system` and became `unknown_service`. No violations was treated as `COMPLETE` even with no resources, which produced 35 complete rows with empty verification. Missing fields were treated as ABSENT, REDACTED, or DISABLED. The cutoff was not passed into validation. The zip omitted `requirements.txt`, tests, and three custom cases. There was no runtime model, no prompt file, and no tool loop, so the architecture third of the code score had nothing to see. The peer’s live investigator changed zero submitted rows. The CSV gap was the investigation machinery, not “a bigger model.”

**3rd of 4,090, public peer in `comparison/Ghost-Data-Deletion-Audit-Agent`.** 32/32 status, 28/32 exact, step precision 1.0, recall 0.969 on the 32 samples. Deterministic parsers, two clocks (what was true versus when the file may be cited), activity replay, generic SQL decoded with its origin system, global account matching instead of one request at a time, observations stored separately from state and citations. Models only for multilingual intent, screenshot reading, and flagged conflicts. A verifier rejects citations the tools did not return. Do not treat this repo as ground truth. Turning off their timing tie-break drops exact matches from 28/32 to 18/32. They also use some files captured after `audit_at` when an inner timestamp is earlier, which conflicts with a strict reading of the availability rule. Copy the investigation shape. Do not copy the timing constant.

**What to transfer from the blogs onto this problem.**

- From Saai: one agent. Tools the model chooses: `lookup_identity`, `read_evidence`, `lookup_rule`, `submit_case`. A citation counts only if `read_evidence` returned it for this case at or before `audit_at`. Injection in `request_text` is classified before the model, and a non-deletion request is `NOT_APPLICABLE` with `[]`. Do not build one agent per system (account, support, analytics).
- From Sristee: attach or index the evidence first, then let the model ask for a closer read of one screenshot or one file. A safety gate must not mark a case complete, or delete a real finding, just because a flag fired. The gate downgrades only when there is no cited evidence. Checkpoint every case. Mock the interview on a real bug, including what the gate used to do.
- From Swayam: cache observations and re-score policy changes offline. History and workflow status must not be able to flip a state the evidence contradicts. A blank or missing artifact must not look like a successful deletion.
- From Sankalp and sumyuck: the model does not order steps, does not apply the deletion rule, and does not invent an evidence id. Prescan before the model. Distribution check so the file is not accidentally all `COMPLETE` or all `INCOMPLETE`.
- From Karthik: freeze a hold-out before the first prompt edit. Do not ship the last change unmeasured. Do not let the label mix drift from the samples without a written reason. Smoke-test the zip from a clean folder.

---

## Moves that showed up in every strong repo

1. The author could name the design they rejected and the case that justified the rejection.
2. There was one obvious tool loop or one obvious typed seam. Not both a huge graph and a claim of simplicity.
3. Prompts listed the legal labels and the missing-evidence behavior. A worked example was added only after a named miss.
4. At least one rule the model cannot override lived in Python and had a test.
5. A bad row could not abort the file or be written as a success.
6. Sample scoring was field-level, with a hold-out or an honest note that there was none.
7. README, `requirements.txt`, and `.env.example` matched what the unzipped tree actually runs.
8. The interview story was a bug, a root cause, a fix, and a number. Not a tour of frameworks.

---

## What the planner must not do with this file

- Do not implement May’s retrieval stack on Ghost Data. There is no 774-document help center.
- Do not implement June’s image-only verdict. Screenshots are one evidence type among SQL, logs, and activity.
- Do not copy Karthik’s five-vote majority until a repeated run has shown the labels moving.
- Do not copy the October peer’s timing heuristic to chase 28/32. It is fragile, and they documented that.
- Do not read organizer-only files, golden labels outside `dataset/sample_output.csv`, or hardcoded case families.
- `sample_output.csv` is the format and the regression set. It is not a list of answers to memorize for the 518.
