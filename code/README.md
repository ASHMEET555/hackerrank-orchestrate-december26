# Are the Campaigns Working? — Codebase Guide

## Project Purpose

Offline evaluation foundation and future multi-phase agent workspace for the HackerRank Orchestrate December 2026 challenge (*Are the Campaigns Working?*). The final agent will recommend advertising budget allocations across 30 client campaigns using historical campaign databases and creative assets.

## Current Development Phase

**Phase 1 — Offline Evaluation Foundation (Complete, awaiting planner review).**

Implemented in Phase 1:
- Strict sample input loader and cross-file validator (`code/evaluation/split.py`).
- Reproducible, connected-component grouped development/hold-out splitter and SHA-256 manifest verifier (`code/evaluation/split.py`, `code/evaluation/split.json`).
- Offline 8-column field-level scorer, explanation rubric scaffold, and in-memory self-test harness (`code/evaluation/score.py`).
- Automated `unittest` suite (`code/tests/test_phase1_*.py`), evaluation rubric (`code/evaluation/rubric.md`), and metrics ledger (`code/evaluation/metrics_history.md`).

Planned for later phases (NOT implemented yet):
- Phase 2+: SQLite evidence retrieval, cutoff filtering, metric/arm reconstruction, optimization, multimodal media grounding, runtime agent loop (`code/main.py`), runtime prompts (`code/prompts/`), and production `output.csv` generation.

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
  evaluation/
    split.py                      # Sample validation, connected grouping, split freeze & verify
    split.json                    # Frozen 27/10 development/hold-out manifest
    score.py                      # Offline 8-column field-level scorer & self-test runner
    rubric.md                     # Evaluation definitions, matching keys, and regression rule
    metrics_history.md            # Permanent development metrics ledger
    main.py                       # Reserved placeholder
    evaluation.md                 # Reserved for final scored evaluator report
    usage_report.md               # Reserved for final full-run token/cost report
  tests/
    test_phase1_split.py          # Grouping, splitting, freeze protection, and manifest tests
    test_phase1_validation.py     # CSV header, JSON shape, strict type, and null-vs-zero tests
    test_phase1_score.py          # Field-level scoring, corruption, and batch reliability tests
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
(No candidate CSV is generated in Phase 1.)

## Known Limitations

- **Prior exposure:** All 37 worked sample rows were inspected in Phase 0; the 10-case hold-out is a regression hold-out, not an unseen benchmark.
- **Sparse hold-out classes:** The frozen hold-out has `0` completed (`analyzed`) A/B comparisons, `0` `net_value`/`max_confirmed_outcomes` cases, and `0` empty-allocation cases because those sparse categories reside in development groups.
- **Unverified properties in Phase 1:** Database existence of evidence IDs, cutoff compliance, raw metric recalculation, independent plan feasibility, visual/video creative grounding, causal A/B validity, and semantic rationale grading are explicitly marked unverified/unreviewed until Phases 2–7.

## Troubleshooting

- **`Refusing to overwrite conflicting frozen manifest`:** An existing `code/evaluation/split.json` differs from the recomputed split (different seed, policy, or modified input CSV). Do not overwrite silently; inspect `git status` and input SHA-256 hashes.
- **`Input fingerprint drift detected`:** One of `dataset/sample_marketing_requests.csv`, `dataset/sample_output.csv`, or `dataset/output.csv` was modified (including line-ending changes). Restore the unmodified kickoff file.
- **`SampleValidationError: duplicate header columns` or `header mismatch`:** Ensure the CSV matches the exact 8-column header in `dataset/output.csv` or 13-column request header with no repeated column names.
- **`malformed_json` / `invalid_boolean_type` / `invalid_monetary_value`:** All `_json` columns must be JSON arrays of objects (`[]` when empty), booleans must be strict `true`/`false` (not `0`/`1`/`"true"`), and funded `allocation_usd` must be strictly positive finite JSON numbers.
