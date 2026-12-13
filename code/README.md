# Are the Campaigns Working? — Codebase Guide

## Project Purpose

Offline evaluation foundation and future multi-phase agent workspace for the HackerRank Orchestrate December 2026 challenge (*Are the Campaigns Working?*). The final agent will recommend advertising budget allocations across 30 client campaigns using historical campaign databases and creative assets.

## Current Development Phase

**Phase 2 — Read-Only Evidence Layer & Offline Audit (Complete, awaiting planner review).**

Implemented in Phase 1:
- Strict sample input loader and cross-file validator (`code/evaluation/split.py`).
- Reproducible, connected-component grouped development/hold-out splitter and SHA-256 manifest verifier (`code/evaluation/split.py`, `code/evaluation/split.json`).
- Offline 8-column field-level scorer, explanation rubric scaffold, and in-memory self-test harness (`code/evaluation/score.py`).
- Automated `unittest` suite (`code/tests/test_phase1_*.py`), evaluation rubric (`code/evaluation/rubric.md`), and metrics ledger (`code/evaluation/metrics_history.md`).

Implemented in Phase 2:
- Strict read-only dataset loaders for CSV requests, Markdown briefs, 8 SQLite databases (`?mode=ro` via `Path.resolve().as_uri()`), and creative media / MP4 ISO BMFF timelines (`code/load/*.py`).
- Pure cutoff/effective-date predicates, case-scoped provenance index, and `EvidenceStore(dataset_dir).get_case(case_id)` (`code/context/{cutoff,provenance,case}.py`).
- Independent raw-input reconciler and single-case inspector (`code/evaluation/audit.py`) plus Phase 2 `unittest` suite (`code/tests/test_phase2_*.py`).

Planned for later phases (NOT implemented yet):
- Phase 3+: Metric/arm reconstruction, optimization, multimodal media grounding, runtime agent loop (`code/main.py`), runtime prompts (`code/prompts/`), and production `output.csv` generation.

## Supported Python Version

- Tested on **Python 3.13.2** (compatible with Python 3.11+ standard library only).

## Directory Responsibilities

```text
code/
  README.md                       # This guide
  requirements.txt                # Dependency specification (stdlib-only in Phase 1)
  .env.example                    # Planned API key names (empty; not required in Phase 1)
  main.py                         # Reserved for Phase 6 runtime entry point
  phase0/                         # Preserved Phase 0 read-only profiling scripts
  load/                           # Phase 2 read-only CSV, brief, SQLite, and media/MP4 loaders
  context/                        # Phase 2 cutoff predicates, case-scoped provenance, EvidenceStore
  evaluation/
    split.py                      # Sample validation, connected grouping, split freeze & verify
    split.json                    # Frozen 27/10 development/hold-out manifest
    score.py                      # Offline 8-column field-level scorer & self-test runner
    audit.py                      # Phase 2 independent all-inputs audit & single-case inspector
    rubric.md                     # Evaluation definitions, matching keys, and regression rule
    metrics_history.md            # Permanent development metrics ledger
    main.py                       # Reserved placeholder
    evaluation.md                 # Reserved for final scored evaluator report
    usage_report.md               # Reserved for final full-run token/cost report
  tests/
    test_phase1_split.py          # Grouping, splitting, freeze protection, and manifest tests
    test_phase1_validation.py     # CSV header, JSON shape, strict type, and null-vs-zero tests
    test_phase1_score.py          # Field-level scoring, corruption, and batch reliability tests
    test_phase2_load.py           # Phase 2 loader, CSV strictness, URI escaping, and media tests
    test_phase2_context.py        # Phase 2 cutoff, provenance, peer, and spend-integrity tests
    test_phase2_audit.py          # Phase 2 audit reconciliation, corruption, and smoke tests
```

## Required Input Files

All Phase 1 commands read from the repository's `dataset/` directory without modifying it:
- `dataset/sample_marketing_requests.csv` (37 sample requests)
- `dataset/sample_output.csv` (37 worked sample plans)
- `dataset/output.csv` (authoritative 8-column submission header)
- `dataset/output_json.md` (published JSON schema reference)

## Environment Setup

Run all commands below from the **repository root** (`hackerrank-orchestrate-december26/`).

### Create and Activate a Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### Install Dependencies

Phase 1 uses only the Python standard library; running `pip install` installs no third-party packages:
```bash
pip install -r code/requirements.txt
```

### Environment Configuration

No API key or `.env` file is required for Phase 1. Planned provider environment variable names for future phases are documented with empty values in `code/.env.example`.

## Implemented Phase 1 Commands

Run every command from the **repository root**:

### 1. Freeze (or confirm) the development/hold-out split
```bash
python code/evaluation/split.py --freeze --seed 20261213
```
- **Expected output:** Prints `Split action: FROZEN (created)` on first run or `FROZEN (unchanged identical manifest)` on repeated runs, the manifest SHA-256 (`ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf`), exact counts (`37` total, `27` development, `10` hold-out, `0` overlaps), coverage breakdown, and limitations. Exits `0`.
- **Generated file:** `code/evaluation/split.json`.

### 2. Verify the frozen manifest without modifying it
```bash
python code/evaluation/split.py --verify --seed 20261213
```
- **Expected output:** Prints `Split action: VERIFIED`, matching manifest SHA-256, zero overlaps, and exits `0`. Exits nonzero if inputs drifted or `split.json` was tampered with.

### 3. Run scorer positive controls and controlled corruption tests
```bash
python code/evaluation/score.py --self-test --split dev
```
- **Expected output:** Prints JSON with `"all_passed": true`, `"api_calls": 0`, `"estimated_cost_usd": 0`, passing results for all 3 positive controls (identity, order invariance, paraphrase) and all 4 controlled corruptions (status, `$0.01` balanced allocation, unknown evidence ID, whitespace rationale), and exits `0`.

### 4. Run the Phase 1 automated test suite
```bash
python -m unittest discover -s code/tests -p "test_phase1*.py" -v
```
- **Expected output:** Discovers the Phase 1 tests and exits with `OK` and code `0` when they pass. See `code/evaluation/metrics_history.md` for recorded test counts.

### Optional: Score a future candidate CSV offline
```bash
python code/evaluation/score.py --candidate <path_to_candidate.csv> --split dev
```
(No candidate CSV is generated in Phases 1–2.)

## Implemented Phase 2 Commands

Run every command from the **repository root** (stdlib-only, zero API calls, read-only against `dataset/`):

### 1. Run the independent all-inputs evidence audit
```bash
python code/evaluation/audit.py --all-inputs
```
- **Expected output:** Prints `=== PHASE 2 ALL-INPUTS AUDIT: PASS ===`, expected vs observed counts across all `537` requests, `30` briefs, `88` media files, visible/late/future totals, reconciled historical spend (`$1,082,927.31`), peer visibility, and raw-record findings for the three Phase 0 caveats. Exits `0` with `0` leaks and `0` over-filtered cases.

### 2. Inspect a single case's cutoff-filtered evidence
```bash
python code/evaluation/audit.py --case-id case_01
```
- **Expected output:** Prints the structured `CaseEvidence` summary for `case_01` (eligible scopes, visible deliveries, active/future limits, comparisons, video segments, visible peers, flags, and authorized provenance IDs) and exits `0`.

### 3. Run the Phase 2 and combined Phase 1+2 test suites
```bash
python -m unittest discover -s code/tests -p "test_phase2*.py" -v
python -m unittest discover -s code/tests -p "test_phase*.py" -v
```
- **Expected output:** Exits with `OK` and code `0`. See `code/evaluation/metrics_history.md` for recorded test counts.

## Implemented Phase 5 Commands (Creative Evidence Grounding)

Phase 5 adds real local decoding (`Pillow` for full-pixel JPEG/PNG decoding, `PyAV`/`av` with bundled FFmpeg libraries for real MP4 video + audio stream probing and frame/WAV extraction), a versioned observation prompt (`code/prompts/observe.md`), a `google-genai` adapter pinned to `gemini-4-hydrogen` (`code/providers/gemini.py`), durable SHA-256 observation caching with cross-case citation rebinding (`code/providers/cache.py`), append-only usage/budget tracking (`code/providers/usage.py`), atomic checkpointing (`code/providers/checkpoint.py`), and `code/evaluation/media_pilot.py`.

### Decoder & Dependency Setup
Install tested Phase 5 dependencies inside your virtual environment:
```bash
pip install -r code/requirements.txt
```
(`PyAV` ships prebuilt FFmpeg libraries on Windows/Linux/macOS, so no separate system `ffmpeg` binary is required.)

### Safe API Key, Local Runtime & Budget Configuration
Never commit `.env` files, `models/`, or secrets. See `code/.env.example` for placeholder variable names. Phase 5 defaults to **local inference** (`MEDIA_PROVIDER=local`, `REASONING_PROVIDER=local`) using `llama.cpp` CUDA (`models/runtime/llama.cpp/llama-server.exe`) and CPU `INT8` `faster-whisper-small`, requiring zero external API keys or spend.

**Optional Cloud Overrides (Windows PowerShell):**
```powershell
$env:GEMINI_API_KEY = "<your-key>"
$env:MEDIA_EXTERNAL_ALLOWED = "true"
$env:MEDIA_PILOT_MAX_USD = "1.00"
```

### Phase 5 Commands
1. **Local structural media inventory (offline, zero API calls — 60 JPEGs, 28 MP4s, 594 segments):**
   ```bash
   python code/evaluation/media_pilot.py --inventory-only
   ```
2. **Verify local CUDA `llama-server.exe` and all 5 pinned model weights (`lfm3_vl`, `qwen3_vl`, `lfm3_audio`, `whisper_small`, `qwen3_reasoning`):**
   ```bash
   python code/evaluation/media_pilot.py --prepare-models --provider local
   ```
3. **Run live uncached local smoke test (image OCR, video cue, Whisper ASR, silent abstention, `Qwen3-1.7B` JSON):**
   ```bash
   python code/evaluation/media_pilot.py --smoke --provider local
   ```
4. **Verify and hash the locked 25-probe evaluation manifest (`phase5.probes.v3`):**
   ```bash
   python code/evaluation/media_pilot.py --prepare-manifest
   ```
5. **Run local multi-model pilot comparison (`lfm3_vl` vs `qwen3_vl` + `faster-whisper-small` + `lfm3_audio`):**
   ```bash
   python code/evaluation/media_pilot.py --split dev --compare --provider local
   ```
6. **Run Phase 5 offline tests (zero credentials, GPU, or network required):**
   ```bash
   python -m unittest discover -s code/tests -p "test_phase5*.py" -v
   ```

### Phase 6 Commands (Investigator Agent)
1. **Run 27-case frozen development batch with traces and 5-scenario fault controls (local `Qwen3-1.7B` + `Qwen3-VL-2B`, zero API spend):**
   ```bash
   python code/main.py --split dev --trace --fault-tests
   ```
   - Supports `--case <case_id>` for single-case smoke tests, `--resume` to reuse validated case checkpoints, `--output <path>`, and `--reasoning-provider local|groq`.
   - Default dev output: `code/evaluation/runs/phase6/dev.csv` (untracked; never writes root `output.csv`).
2. **Run Phase 6 offline contract & fault tests:**
   ```bash
   python -m unittest discover -s code/tests -p "test_phase6*.py" -v
   ```

### Phase 7 Commands (Independent Evaluation, Ablations & Review)
1. **Run end-to-end sample evaluation, deterministic ablations, and review packet generation (offline over saved runs):**
   ```bash
   python code/evaluation/run.py --samples --ablate --review
   ```
   - Outputs `code/evaluation/failures.md`, `code/evaluation/comparison.md`, and `code/evaluation/review_packet.md`.
2. **Run Phase 7 independent negative/positive control tests:**
   ```bash
   python -m unittest discover -s code/tests -p "test_phase7*.py" -v
   ```

## Known Limitations

- **Prior exposure:** All 37 worked sample rows were inspected in Phase 0; the 10-case hold-out is a regression hold-out, not an unseen benchmark.
- **Sparse hold-out classes:** The frozen hold-out has `0` completed (`analyzed`) A/B comparisons, `0` `net_value`/`max_confirmed_outcomes` cases, and `0` empty-allocation cases because those sparse categories reside in development groups.
- **Unverified properties in Phase 1:** Database existence of evidence IDs, cutoff compliance, raw metric recalculation, independent plan feasibility, visual/video creative grounding, causal A/B validity, and semantic rationale grading are explicitly marked unverified/unreviewed until Phases 2–7.

## Troubleshooting

### Selected Phase 5 route after independent live review

Use `qwen3_vl` with `uniform_frames`, eight-frame batches and an 8192-token context. The actual reviewed run achieved 23/25 facts (92%), 8/9 timed cues (88.9%), zero invented audio claims and 5/5 negatives, with sampled GPU usage up to 2627 MiB. Targeted inspection remains experimental because two responses were truncated and its aggregate did not pass. LFM3 visual baseline also did not pass. These are development pilot measurements, not full-agent accuracy.

```text
python code/evaluation/media_pilot.py --split dev --compare --provider local --local-candidates qwen3_vl --local-routes uniform_frames
python code/evaluation/media_pilot.py --split dev --compare --provider local --local-candidates qwen3_vl --local-routes uniform_frames --replay code/evaluation/.local_pilot_cache/obs_cache
```

Replay never starts a visual or audio model on a missing entry. Missing entries stay incomplete. Local audio inference is available to the agent through `media.audio.inspect_local_audio`, independently of evaluator imports. API usage is zero. Prompt and extraction versions invalidate older observations. Cache replay latency and VRAM figures of zero do not describe cold inference.

- **`Refusing to overwrite conflicting frozen manifest`:** An existing `code/evaluation/split.json` differs from the recomputed split (different seed, policy, or modified input CSV). Do not overwrite silently; inspect `git status` and input SHA-256 hashes.
- **`Input fingerprint drift detected`:** One of `dataset/sample_marketing_requests.csv`, `dataset/sample_output.csv`, or `dataset/output.csv` was modified (including line-ending changes). Restore the unmodified kickoff file.
- **`SampleValidationError: duplicate header columns` or `header mismatch`:** Ensure the CSV matches the exact 8-column header in `dataset/output.csv` or 13-column request header with no repeated column names.
- **`malformed_json` / `invalid_boolean_type` / `invalid_monetary_value`:** All `_json` columns must be JSON arrays of objects (`[]` when empty), booleans must be strict `true`/`false` (not `0`/`1`/`"true"`), and funded `allocation_usd` must be strictly positive finite JSON numbers.
