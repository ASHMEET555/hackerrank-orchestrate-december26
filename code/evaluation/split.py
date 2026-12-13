"""Frozen development/hold-out splitting and sample input validation.

Purpose:
    Load and validate the competition sample requests and worked sample outputs,
    group related requests by campaign membership and question similarity, and
    freeze a reproducible, SHA-256-fingerprinted development/hold-out split
    manifest before any runtime prompt is authored.

Responsibility in the overall project:
    Implements Phase 1 Jobs A and B (sample validation and frozen evaluation
    split) using only the Python standard library. Provides reusable sample
    loading and manifest verification primitives for `code/evaluation/score.py`
    and automated tests.

Expected inputs:
    - `dataset/sample_marketing_requests.csv`
    - `dataset/sample_output.csv`
    - `dataset/output.csv` (authoritative 8-column output header template)

Outputs:
    - `code/evaluation/split.json` (canonical UTF-8, LF-terminated manifest
      containing seed, policy version, input SHA-256 fingerprints, connected
      groups, split membership, aggregate structural coverage, and unavoidable
      limitations; excludes worked answers, local paths, and timestamps).

Important invariants:
    - All 37 sample requests and 37 worked outputs are matched 1:1 by `case_id`
      without relying on CSV row order or consecutive integer IDs.
    - Zero case overlap, zero campaign overlap, and zero duplicate/near-duplicate
      question-family leakage between development and hold-out splits.
    - Connected components ensure transitive relationships stay in one split.
    - Selection is independent of Python's randomized `hash()`, filesystem order,
      and input CSV row order.
    - `--verify` never modifies the frozen manifest; `--freeze` never silently
      overwrites an existing conflicting manifest.

Intentional limitations:
    - Phase 0 already inspected all 37 worked sample answers. The resulting
      hold-out is a regression hold-out with prior exposure, not an unseen
      estimate of competition performance.
    - Stratification uses only structural presence flags (whether creative or
      comparison arrays are nonempty), never expected amounts, statuses, or prose.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

POLICY_VERSION = "1.0.0"
DEFAULT_SEED = 20261213
DEFAULT_TARGET_DEV = 27
DEFAULT_TARGET_HOLDOUT = 10
DEFAULT_EXPECTED_SAMPLE_COUNT = 37
TRIGRAM_SIZE = 3
SIMILARITY_THRESHOLD = 0.80
NUMERIC_TOKEN = "<num>"

# Documented prior-exposure metadata from notes/DATA_PROFILE.md Section 6.
# Used solely as a secondary tie-breaking preference during evaluation splitting
# so previously walked-through cases stay in development where feasible.
# Never used for runtime prediction or answer lookup.
PHASE0_WALKTHROUGH_CASE_IDS: frozenset[str] = frozenset(
    {"case_01", "case_24", "case_32", "case_636", "case_637"}
)

EXPECTED_REQUEST_COLUMNS: tuple[str, ...] = (
    "case_id",
    "campaign_id",
    "question",
    "as_of",
    "decision_deadline",
    "budget_usd",
    "objective",
    "success_event",
    "outcome_value_usd",
    "incentive_cost_usd",
    "secondary_metric",
    "secondary_operator",
    "secondary_limit_pct",
)

EXPECTED_OUTPUT_COLUMNS: tuple[str, ...] = (
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
)

JSON_OUTPUT_COLUMNS: tuple[str, ...] = (
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
)

_NUMBER_RUN_RE = re.compile(r"\d+(?:[.,]\d+)*")
# [FIX-1 / Phase 1 Review] Bug: ASCII-only `_TOKEN_RE = re.compile(r"<num>|[a-z0-9]+")`
# stripped all non-ASCII scripts (Japanese, Hindi, accented Latin), causing unrelated
# non-English questions to collapse to identical empty strings and falsely link.
# Fix: Replaced with Unicode-aware `_tokenize_unicode_words()` below (L*/M*/N* + `<num>`).


class SampleValidationError(ValueError):
    """Raised when sample CSVs, headers, JSON cells, or pairings are invalid."""


class SplitFreezeError(RuntimeError):
    """Raised when a frozen manifest conflicts with recomputed membership or fails verification."""


@dataclass(frozen=True)
class SamplePair:
    """Validated 1:1 pairing of a sample request and its worked output row."""

    case_id: str
    request: Mapping[str, str]
    worked_output: Mapping[str, str]
    parsed_json: Mapping[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class RequestGroup:
    """Atomic connected component of related sample requests that cannot be split."""

    group_id: str
    case_ids: tuple[str, ...]
    campaign_ids: tuple[str, ...]
    has_creative: bool
    has_comparison: bool
    walkthrough_count: int
    link_reasons: tuple[str, ...]

    @property
    def size(self) -> int:
        return len(self.case_ids)


def resolve_repo_root() -> Path:
    """Return the repository root derived from this module's location.

    Guarantees machine-independent path resolution on Windows and Linux.
    """
    return Path(__file__).resolve().parents[2]


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Compute the SHA-256 digest of a file without modifying line endings.

    A raw file fingerprint detects any drift in supplied inputs even if logical
    row membership remains identical.
    """
    return sha256_bytes(path.read_bytes())


def read_csv_strict(
    path: Path,
    expected_header: Sequence[str],
    *,
    allow_empty_rows: bool = False,
) -> list[dict[str, str]]:
    """Read a UTF-8 CSV file with strict header and row-width validation.

    Guarantees:
        - Rejects missing files, empty files, duplicate header columns, missing
          or reordered columns, and rows whose width disagrees with the header.
        - Uses `csv.reader` rather than `DictReader` first because `DictReader`
          silently overwrites duplicate header names.
    """
    if not path.is_file():
        raise SampleValidationError(f"Required CSV file not found: {path.name}")

    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))

    if not rows:
        raise SampleValidationError(f"CSV file {path.name} is empty (missing header row).")

    header = rows[0]
    counts = Counter(header)
    duplicates = sorted(col for col, cnt in counts.items() if cnt > 1)
    if duplicates:
        raise SampleValidationError(
            f"CSV file {path.name} contains duplicate header columns: {duplicates}"
        )

    expected_list = list(expected_header)
    if header != expected_list:
        missing = [c for c in expected_list if c not in header]
        unexpected = [c for c in header if c not in expected_list]
        raise SampleValidationError(
            f"CSV file {path.name} header mismatch. Expected {expected_list}, "
            f"got {header} (missing={missing}, unexpected={unexpected})."
        )

    data_rows = rows[1:]
    if not data_rows and not allow_empty_rows:
        raise SampleValidationError(f"CSV file {path.name} contains zero data rows.")

    records: list[dict[str, str]] = []
    for line_num, raw in enumerate(data_rows, start=2):
        if len(raw) != len(header):
            raise SampleValidationError(
                f"CSV file {path.name} line {line_num} has {len(raw)} fields; "
                f"expected {len(header)}."
            )
        records.append(dict(zip(header, raw)))
    return records


def load_template_header(template_csv_path: Path) -> tuple[str, ...]:
    """Validate and return the competition's supplied output CSV header.

    Verifies that `dataset/output.csv` matches the published 8-column contract
    in exact order and contains no duplicate columns.
    """
    read_csv_strict(
        template_csv_path,
        EXPECTED_OUTPUT_COLUMNS,
        allow_empty_rows=True,
    )
    return EXPECTED_OUTPUT_COLUMNS


def parse_json_array_of_objects(
    raw_value: str,
    *,
    file_name: str,
    case_id: str,
    column: str,
) -> list[dict[str, Any]]:
    """Parse a `_json` CSV cell and verify it is a JSON array of JSON objects.

    Rejects empty strings, malformed JSON, JSON objects where an array is
    required, and non-object elements inside the array.
    """
    if raw_value is None or raw_value.strip() == "":
        raise SampleValidationError(
            f"{file_name} case_id={case_id!r} column={column!r}: "
            "missing or empty JSON cell; expected a JSON array (use [] when empty)."
        )
    # [FIX-2 / Phase 1 Review] Bug: `json.loads(raw_value)` accepted Python's non-standard
    # JSON constants (`NaN`, `Infinity`, `-Infinity`) by default instead of raising
    # `SampleValidationError`. Fix: pass `parse_constant` hook to reject all non-finite
    # numeric constants with file, case_id, and column context.
    def _reject_non_finite(constant: str) -> Any:
        raise SampleValidationError(
            f"{file_name} case_id={case_id!r} column={column!r}: "
            f"non-finite JSON numeric constant {constant!r} is not allowed."
        )

    try:
        parsed = json.loads(raw_value, parse_constant=_reject_non_finite)
    except json.JSONDecodeError as exc:
        raise SampleValidationError(
            f"{file_name} case_id={case_id!r} column={column!r}: "
            f"malformed JSON ({exc.msg} at pos {exc.pos})."
        ) from exc

    if not isinstance(parsed, list):
        raise SampleValidationError(
            f"{file_name} case_id={case_id!r} column={column!r}: "
            f"expected JSON array, got {type(parsed).__name__}."
        )

    for idx, elem in enumerate(parsed):
        if not isinstance(elem, dict):
            raise SampleValidationError(
                f"{file_name} case_id={case_id!r} column={column!r}[{idx}]: "
                f"expected JSON object inside array, got {type(elem).__name__}."
            )
    return parsed


def _index_by_case_id(
    rows: Sequence[Mapping[str, str]],
    *,
    file_name: str,
) -> dict[str, Mapping[str, str]]:
    """Index CSV records by exact `case_id`, rejecting empty or duplicate IDs."""
    indexed: dict[str, Mapping[str, str]] = {}
    for row_idx, row in enumerate(rows, start=2):
        cid = row.get("case_id", "")
        if cid is None or cid.strip() == "":
            raise SampleValidationError(
                f"{file_name} line {row_idx}: empty or missing case_id."
            )
        if cid != cid.strip():
            raise SampleValidationError(
                f"{file_name} line {row_idx}: case_id {cid!r} has surrounding whitespace."
            )
        if cid in indexed:
            raise SampleValidationError(
                f"{file_name} line {row_idx}: duplicate case_id {cid!r}."
            )
        indexed[cid] = row
    return indexed


def load_validated_samples(
    requests_csv: Path,
    worked_output_csv: Path,
    template_output_csv: Path,
    *,
    expected_count: int | None = DEFAULT_EXPECTED_SAMPLE_COUNT,
) -> dict[str, SamplePair]:
    """Load and cross-validate sample requests and worked sample outputs.

    Guarantees:
        - Template header matches the published 8-column order.
        - Every sample request and worked output has a unique nonempty `case_id`.
        - Exact 1:1 pairing between request IDs and worked output IDs.
        - All five `_json` columns in every worked output parse as arrays of objects.
        - Nonempty `campaign_id`, `question`, and `rationale` on every sample pair.
        - When `expected_count` is not None, validates actual count against it.

    Returns:
        Dictionary mapping `case_id` -> `SamplePair` in deterministic sorted
        `case_id` order (never dependent on CSV row order).
    """
    output_header = load_template_header(template_output_csv)
    req_rows = read_csv_strict(requests_csv, EXPECTED_REQUEST_COLUMNS)
    out_rows = read_csv_strict(worked_output_csv, output_header)

    req_by_id = _index_by_case_id(req_rows, file_name=requests_csv.name)
    out_by_id = _index_by_case_id(out_rows, file_name=worked_output_csv.name)

    missing_outputs = sorted(set(req_by_id) - set(out_by_id))
    unexpected_outputs = sorted(set(out_by_id) - set(req_by_id))
    if missing_outputs or unexpected_outputs:
        raise SampleValidationError(
            f"Sample request/output case_id mismatch between {requests_csv.name} "
            f"and {worked_output_csv.name}: missing_worked_outputs={missing_outputs}, "
            f"unexpected_worked_outputs={unexpected_outputs}."
        )

    if expected_count is not None and len(req_by_id) != expected_count:
        raise SampleValidationError(
            f"Expected {expected_count} paired sample cases, found {len(req_by_id)}."
        )

    pairs: dict[str, SamplePair] = {}
    for cid in sorted(req_by_id):
        req = req_by_id[cid]
        out = out_by_id[cid]

        if not req.get("campaign_id", "").strip():
            raise SampleValidationError(
                f"{requests_csv.name} case_id={cid!r}: empty campaign_id."
            )
        if not req.get("question", "").strip():
            raise SampleValidationError(
                f"{requests_csv.name} case_id={cid!r}: empty question."
            )
        if not out.get("rationale", "").strip():
            raise SampleValidationError(
                f"{worked_output_csv.name} case_id={cid!r}: empty rationale."
            )

        parsed_json: dict[str, list[dict[str, Any]]] = {}
        for col in JSON_OUTPUT_COLUMNS:
            parsed_json[col] = parse_json_array_of_objects(
                out[col],
                file_name=worked_output_csv.name,
                case_id=cid,
                column=col,
            )

        pairs[cid] = SamplePair(
            case_id=cid,
            request=req,
            worked_output=out,
            parsed_json=parsed_json,
        )
    return pairs


def _tokenize_unicode_words(masked_text: str) -> tuple[str, ...]:
    """Extract Unicode word tokens and `<num>` sentinels while preserving non-ASCII scripts.

    Keeps Unicode letters (`L*`), combining marks (`M*`, needed for Devanagari
    matras and accented scripts), and numbers (`N*`); splits on whitespace,
    punctuation, symbols, and underscores.
    """
    tokens: list[str] = []
    buf: list[str] = []
    idx = 0
    length = len(masked_text)
    num_len = len(NUMERIC_TOKEN)

    while idx < length:
        if masked_text.startswith(NUMERIC_TOKEN, idx):
            if buf:
                tokens.append("".join(buf))
                buf.clear()
            tokens.append(NUMERIC_TOKEN)
            idx += num_len
            continue
        ch = masked_text[idx]
        if unicodedata.category(ch)[0] in ("L", "M", "N"):
            buf.append(ch)
        elif buf:
            tokens.append("".join(buf))
            buf.clear()
        idx += 1

    if buf:
        tokens.append("".join(buf))
    return tuple(tokens)


def normalize_question(text: str) -> tuple[str, tuple[str, ...]]:
    """Normalize question text for duplicate and near-duplicate grouping.

    Normalization steps (documented in `split.json` and `rubric.md`):
        1. Unicode NFKC normalization.
        2. Case folding to lowercase.
        3. Replace numeric sequences (including decimals/grouped digits) with `<num>`.
        4. Extract Unicode word tokens (letters, combining marks, numbers) and
           `<num>` sentinels, collapsing whitespace.

    Returns:
        `(normalized_string, word_tokens)` where `normalized_string` is the
        single-space-joined token sequence.
    """
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    num_masked = _NUMBER_RUN_RE.sub(f" {NUMERIC_TOKEN} ", nfkc)
    # [FIX-1 / Phase 1 Review] Use Unicode-aware tokenization instead of ASCII `[a-z0-9]+`.
    tokens = _tokenize_unicode_words(num_masked)
    return " ".join(tokens), tokens


def word_trigrams(tokens: Sequence[str]) -> frozenset[tuple[str, str, str]]:
    """Return the set of contiguous word trigrams, or empty set if < 3 tokens."""
    if len(tokens) < TRIGRAM_SIZE:
        return frozenset()
    return frozenset(
        (tokens[i], tokens[i + 1], tokens[i + 2])
        for i in range(len(tokens) - TRIGRAM_SIZE + 1)
    )


def trigram_jaccard(
    tokens_a: Sequence[str],
    tokens_b: Sequence[str],
) -> float:
    """Compute Jaccard similarity between word trigram sets of two token sequences.

    Returns 0.0 when either sequence has fewer than 3 tokens; short texts must
    rely on exact normalized matching only.
    """
    grams_a = word_trigrams(tokens_a)
    grams_b = word_trigrams(tokens_b)
    if not grams_a or not grams_b:
        return 0.0
    union = grams_a | grams_b
    return len(grams_a & grams_b) / len(union)


def are_questions_linked(
    text_a: str,
    text_b: str,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
) -> tuple[bool, str, float]:
    """Determine whether two request questions belong to the same duplicate family.

    Linking rule:
        - Exact normalized string equality always links (including texts < 3 tokens).
        - When both normalized texts have >= 3 tokens, word-trigram Jaccard
          similarity >= `threshold` (0.80) also links.

    Returns:
        `(linked, reason, similarity_score)`.
    """
    norm_a, tok_a = normalize_question(text_a)
    norm_b, tok_b = normalize_question(text_b)
    # [FIX-1 / Phase 1 Review] Bug: punctuation-only or empty normalized strings
    # satisfied `norm_a == norm_b` (`"" == ""`) and linked unrelated inputs.
    # Fix: never link when either side has zero word tokens after normalization.
    if not norm_a or not norm_b:
        return False, "empty_normalized_question", 0.0
    if norm_a == norm_b:
        return True, "exact_normalized_question", 1.0
    if len(tok_a) < TRIGRAM_SIZE or len(tok_b) < TRIGRAM_SIZE:
        return False, "short_text_non_exact", 0.0
    sim = trigram_jaccard(tok_a, tok_b)
    if sim >= threshold:
        return True, "near_duplicate_trigram_jaccard", sim
    return False, "distinct_question", sim


def build_connected_groups(
    samples: Mapping[str, SamplePair],
    *,
    walkthrough_case_ids: frozenset[str] = PHASE0_WALKTHROUGH_CASE_IDS,
    similarity_threshold: float = SIMILARITY_THRESHOLD,
) -> tuple[list[RequestGroup], list[dict[str, Any]]]:
    """Partition sample cases into atomic connected components.

    Why related requests must remain in one split:
        Requests sharing a `campaign_id` share the same brief, ad catalog, and
        business constraints; requests with duplicate or near-duplicate question
        templates share evaluation patterns. Taking connected components across
        both edge types prevents transitive leakage (A~B and B~C keeps A, B, C
        together).

    Returns:
        `(groups, cross_campaign_links)` where `groups` are sorted canonically by
        their sorted `case_ids` tuple and `cross_campaign_links` records any
        question-similarity edge linking two different campaigns for audit.
    """
    case_ids = sorted(samples)
    adj: dict[str, set[str]] = {cid: set() for cid in case_ids}
    edge_reasons: dict[tuple[str, str], set[str]] = defaultdict(set)
    cross_campaign_links: list[dict[str, Any]] = []

    # 1. Campaign membership links
    by_campaign: dict[str, list[str]] = defaultdict(list)
    for cid in case_ids:
        by_campaign[samples[cid].request["campaign_id"]].append(cid)
    for camp_id, members in sorted(by_campaign.items()):
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                adj[a].add(b)
                adj[b].add(a)
                edge_reasons[(a, b)].add(f"same_campaign:{camp_id}")

    # 2. Question duplicate / near-duplicate links (derived from request text only)
    for i in range(len(case_ids)):
        for j in range(i + 1, len(case_ids)):
            a, b = case_ids[i], case_ids[j]
            linked, reason, sim = are_questions_linked(
                samples[a].request["question"],
                samples[b].request["question"],
                threshold=similarity_threshold,
            )
            if linked:
                adj[a].add(b)
                adj[b].add(a)
                edge_reasons[(a, b)].add(reason)
                camp_a = samples[a].request["campaign_id"]
                camp_b = samples[b].request["campaign_id"]
                if camp_a != camp_b:
                    cross_campaign_links.append(
                        {
                            "case_a": a,
                            "campaign_a": camp_a,
                            "case_b": b,
                            "campaign_b": camp_b,
                            "reason": reason,
                            "jaccard": round(sim, 6),
                        }
                    )

    # 3. Extract connected components via deterministic BFS
    visited: set[str] = set()
    components: list[tuple[str, ...]] = []
    for cid in case_ids:
        if cid in visited:
            continue
        queue = [cid]
        visited.add(cid)
        comp: list[str] = []
        while queue:
            cur = queue.pop(0)
            comp.append(cur)
            for nxt in sorted(adj[cur]):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        components.append(tuple(sorted(comp)))

    components.sort()

    groups: list[RequestGroup] = []
    for idx, comp_ids in enumerate(components, start=1):
        camp_ids = tuple(sorted({samples[c].request["campaign_id"] for c in comp_ids}))
        # Stratification uses structural presence flags only (nonempty arrays),
        # never expected amounts, statuses, metrics, or prose.
        has_creative = any(
            len(samples[c].parsed_json["creative_recommendations_json"]) > 0
            for c in comp_ids
        )
        has_comparison = any(
            len(samples[c].parsed_json["comparisons_json"]) > 0
            for c in comp_ids
        )
        walkthrough_cnt = sum(1 for c in comp_ids if c in walkthrough_case_ids)

        reasons_set: set[str] = set()
        for i in range(len(comp_ids)):
            for j in range(i + 1, len(comp_ids)):
                key = (comp_ids[i], comp_ids[j])
                reasons_set.update(edge_reasons.get(key, set()))
        if not reasons_set:
            reasons_set.add("singleton")

        # Group ID is derived deterministically from sorted member case IDs so
        # it never changes when input CSV row order changes.
        group_digest = sha256_bytes(",".join(comp_ids).encode("utf-8"))[:10]
        groups.append(
            RequestGroup(
                group_id=f"grp_{idx:02d}_{group_digest}",
                case_ids=comp_ids,
                campaign_ids=camp_ids,
                has_creative=has_creative,
                has_comparison=has_comparison,
                walkthrough_count=walkthrough_cnt,
                link_reasons=tuple(sorted(reasons_set)),
            )
        )

    return groups, cross_campaign_links


def _seeded_group_hash(seed: int, group: RequestGroup) -> str:
    """Stable SHA-256 tie-breaker key for a group, independent of Python hash()."""
    payload = f"{seed}:group:{','.join(group.case_ids)}"
    return sha256_bytes(payload.encode("utf-8"))


def select_grouped_split(
    groups: Sequence[RequestGroup],
    *,
    target_holdout: int = DEFAULT_TARGET_HOLDOUT,
    seed: int = DEFAULT_SEED,
) -> tuple[set[str], set[str]]:
    """Select an exact globally optimal grouped split using dynamic programming.

    Selection priority hierarchy (matching PLAN.md Section 6):
        1. Preserve group integrity (each connected component is atomic).
        2. Minimize `abs(holdout_size - target_holdout)` (closest feasible split).
        3. Maximize structural coverage on both sides:
           `int(dev_has_creative and holdout_has_creative)
            + int(dev_has_comparison and holdout_has_comparison)`.
        4. Maximize Phase 0 walkthrough cases kept in development
           (minimize walkthrough cases placed in hold-out).
        5. Break remaining ties deterministically using seeded SHA-256 hashes
           of the groups (stable bitmask over hash-ordered groups).

    Complexity:
        O(G * N * 16) where G = number of groups and N = total sample rows.
        Avoids brute-forcing 2^G subsets while guaranteeing global optimality.

    Returns:
        `(dev_group_ids, holdout_group_ids)`.
    """
    if not groups:
        raise SplitFreezeError("Cannot split an empty list of groups.")

    # Order groups by seeded SHA-256 hash so tie-breaking bitmasks are strictly
    # independent of input row order and group numbering.
    ordered = sorted(groups, key=lambda g: (_seeded_group_hash(seed, g), g.case_ids))

    # DP state: (holdout_size, cov_bits) -> (walkthrough_in_holdout, tie_mask, holdout_indices)
    # cov_bits encodes 4 presence flags:
    #   bit 0: holdout has creative-positive
    #   bit 1: holdout has comparison-positive
    #   bit 2: dev has creative-positive
    #   bit 3: dev has comparison-positive
    dp: dict[tuple[int, int], tuple[int, int, tuple[int, ...]]] = {
        (0, 0): (0, 0, ())
    }

    for idx, grp in enumerate(ordered):
        next_dp: dict[tuple[int, int], tuple[int, int, tuple[int, ...]]] = {}
        h_add_bits = (1 if grp.has_creative else 0) | (2 if grp.has_comparison else 0)
        d_add_bits = (4 if grp.has_creative else 0) | (8 if grp.has_comparison else 0)

        for (h_size, cov_bits), (walk_h, tie_mask, chosen) in dp.items():
            # Option A: assign group to hold-out (tie bit = 0 so lower-hashed
            # groups are deterministically preferred for hold-out on exact ties).
            state_h = (h_size + grp.size, cov_bits | h_add_bits)
            val_h = (walk_h + grp.walkthrough_count, (tie_mask << 1) | 0, chosen + (idx,))
            prev_h = next_dp.get(state_h)
            if prev_h is None or val_h[:2] < prev_h[:2]:
                next_dp[state_h] = val_h

            # Option B: assign group to development (tie bit = 1).
            state_d = (h_size, cov_bits | d_add_bits)
            val_d = (walk_h, (tie_mask << 1) | 1, chosen)
            prev_d = next_dp.get(state_d)
            if prev_d is None or val_d[:2] < prev_d[:2]:
                next_dp[state_d] = val_d

        dp = next_dp

    total_rows = sum(g.size for g in ordered)
    best_rank: tuple[int, int, int, int, int] | None = None
    best_chosen: tuple[int, ...] = ()

    for (h_size, cov_bits), (walk_h, tie_mask, chosen) in dp.items():
        # Avoid degenerate 0-row split whenever at least 2 groups exist.
        if len(ordered) >= 2 and (h_size == 0 or h_size == total_rows):
            continue
        size_dist = abs(h_size - target_holdout)
        both_creative = 1 if ((cov_bits & 1) and (cov_bits & 4)) else 0
        both_comparison = 1 if ((cov_bits & 2) and (cov_bits & 8)) else 0
        cov_score = both_creative + both_comparison
        # Lower rank tuple is better:
        # 1. closest feasible size, 2. highest dual coverage (-cov_score),
        # 3. fewest walkthroughs in holdout, 4. seeded tie_mask, 5. prefer smaller holdout on equidistant ties
        rank = (size_dist, -cov_score, walk_h, tie_mask, h_size)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_chosen = chosen

    holdout_idx_set = set(best_chosen)
    holdout_ids = {ordered[i].group_id for i in holdout_idx_set}
    dev_ids = {ordered[i].group_id for i in range(len(ordered)) if i not in holdout_idx_set}
    return dev_ids, holdout_ids


def compute_split_coverage(
    samples: Mapping[str, SamplePair],
    case_ids: Sequence[str],
) -> dict[str, Any]:
    """Compute aggregate structural coverage statistics for one split partition.

    Contains only aggregate counts and distributions (no worked answers,
    allocations, or case-level expected outputs).
    """
    campaigns: set[str] = set()
    objectives: Counter[str] = Counter()
    sec_operators: Counter[str] = Counter()
    creative_positive = 0
    comparison_positive = 0
    analyzed_comparison_positive = 0
    proposed_comparison_positive = 0
    empty_allocation_cases = 0
    primary_statuses: Counter[str] = Counter()
    secondary_statuses: Counter[str] = Counter()

    for cid in case_ids:
        pair = samples[cid]
        campaigns.add(pair.request["campaign_id"])
        objectives[pair.request["objective"]] += 1
        sec_operators[pair.request["secondary_operator"]] += 1

        if len(pair.parsed_json["allocations_json"]) == 0:
            empty_allocation_cases += 1
        if len(pair.parsed_json["creative_recommendations_json"]) > 0:
            creative_positive += 1

        comps = pair.parsed_json["comparisons_json"]
        if len(comps) > 0:
            comparison_positive += 1
            statuses = {c.get("status") for c in comps}
            if "analyzed" in statuses:
                analyzed_comparison_positive += 1
            if "proposed" in statuses:
                proposed_comparison_positive += 1

        for dm in pair.parsed_json["decision_metrics_json"]:
            p_st = dm.get("primary", {}).get("status")
            s_st = dm.get("secondary", {}).get("status")
            if isinstance(p_st, str):
                primary_statuses[p_st] += 1
            if isinstance(s_st, str):
                secondary_statuses[s_st] += 1

    return {
        "request_count": len(case_ids),
        "campaign_count": len(campaigns),
        "objective_distribution": dict(sorted(objectives.items())),
        "secondary_operator_distribution": dict(sorted(sec_operators.items())),
        "creative_positive_cases": creative_positive,
        "comparison_positive_cases": comparison_positive,
        "analyzed_comparison_positive_cases": analyzed_comparison_positive,
        "proposed_comparison_positive_cases": proposed_comparison_positive,
        "empty_allocation_cases": empty_allocation_cases,
        "primary_metric_status_distribution": dict(sorted(primary_statuses.items())),
        "secondary_metric_status_distribution": dict(sorted(secondary_statuses.items())),
    }


def _collect_limitations(
    dev_cov: Mapping[str, Any],
    holdout_cov: Mapping[str, Any],
    *,
    target_dev: int,
    target_holdout: int,
) -> list[str]:
    """Document unavoidable structural and methodological split limitations."""
    limitations: list[str] = [
        "Prior exposure: Phase 0 already examined all 37 worked sample answers; "
        "this hold-out is a regression hold-out, not an unseen estimate of competition performance."
    ]
    if (
        dev_cov["request_count"] != target_dev
        or holdout_cov["request_count"] != target_holdout
    ):
        limitations.append(
            f"Exact {target_dev}/{target_holdout} split was infeasible without breaking "
            f"connected campaign/duplicate groups; selected nearest feasible split "
            f"{dev_cov['request_count']}/{holdout_cov['request_count']}."
        )
    all_objectives = sorted(
        set(dev_cov["objective_distribution"]) | set(holdout_cov["objective_distribution"])
    )
    for label, cov in (("development", dev_cov), ("holdout", holdout_cov)):
        missing_objs = [o for o in all_objectives if cov["objective_distribution"].get(o, 0) == 0]
        if missing_objs:
            limitations.append(
                f"{label} split has 0 cases for sparse objective(s): {', '.join(missing_objs)}."
            )
        if cov["creative_positive_cases"] == 0:
            limitations.append(f"{label} split has 0 creative-positive cases.")
        if cov["comparison_positive_cases"] == 0:
            limitations.append(f"{label} split has 0 comparison-positive cases.")
        if cov["analyzed_comparison_positive_cases"] == 0:
            limitations.append(
                f"{label} split has 0 analyzed (completed) A/B comparison cases "
                "(both completed sample comparisons belong to Phase 0 walkthrough campaigns kept in development)."
            )
        if cov["proposed_comparison_positive_cases"] == 0:
            limitations.append(f"{label} split has 0 proposed comparison cases.")
        if cov["empty_allocation_cases"] == 0:
            limitations.append(f"{label} split has 0 empty-allocation cases.")
    return limitations


def build_split_manifest(
    requests_csv: Path,
    worked_output_csv: Path,
    template_output_csv: Path,
    *,
    seed: int = DEFAULT_SEED,
    target_dev: int = DEFAULT_TARGET_DEV,
    target_holdout: int = DEFAULT_TARGET_HOLDOUT,
    expected_count: int | None = DEFAULT_EXPECTED_SAMPLE_COUNT,
    walkthrough_case_ids: frozenset[str] = PHASE0_WALKTHROUGH_CASE_IDS,
    similarity_threshold: float = SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Build the complete canonical split manifest dictionary in memory.

    Guarantees zero absolute paths, zero unstable timestamps, and zero worked
    answer values inside the returned manifest.
    """
    samples = load_validated_samples(
        requests_csv,
        worked_output_csv,
        template_output_csv,
        expected_count=expected_count,
    )
    groups, cross_campaign_links = build_connected_groups(
        samples,
        walkthrough_case_ids=walkthrough_case_ids,
        similarity_threshold=similarity_threshold,
    )
    dev_group_ids, holdout_group_ids = select_grouped_split(
        groups,
        target_holdout=target_holdout,
        seed=seed,
    )

    dev_cases = sorted(
        cid for g in groups if g.group_id in dev_group_ids for cid in g.case_ids
    )
    holdout_cases = sorted(
        cid for g in groups if g.group_id in holdout_group_ids for cid in g.case_ids
    )

    # Assert strict zero-leakage invariants before emitting the manifest.
    dev_campaigns = {samples[c].request["campaign_id"] for c in dev_cases}
    holdout_campaigns = {samples[c].request["campaign_id"] for c in holdout_cases}
    case_overlap = sorted(set(dev_cases) & set(holdout_cases))
    campaign_overlap = sorted(dev_campaigns & holdout_campaigns)
    group_overlap = sorted(dev_group_ids & holdout_group_ids)

    if case_overlap or campaign_overlap or group_overlap:
        raise SplitFreezeError(
            f"Split leakage detected: case_overlap={case_overlap}, "
            f"campaign_overlap={campaign_overlap}, group_overlap={group_overlap}."
        )
    if len(dev_cases) + len(holdout_cases) != len(samples):
        raise SplitFreezeError("Split membership does not cover all validated samples.")

    dev_cov = compute_split_coverage(samples, dev_cases)
    holdout_cov = compute_split_coverage(samples, holdout_cases)

    group_entries = [
        {
            "group_id": g.group_id,
            "assigned_split": "development" if g.group_id in dev_group_ids else "holdout",
            "case_ids": list(g.case_ids),
            "campaign_ids": list(g.campaign_ids),
            "size": g.size,
            "has_creative": g.has_creative,
            "has_comparison": g.has_comparison,
            "walkthrough_count": g.walkthrough_count,
            "link_reasons": list(g.link_reasons),
        }
        for g in groups
    ]

    return {
        "policy_version": POLICY_VERSION,
        "seed": seed,
        "target_counts": {
            "development": target_dev,
            "holdout": target_holdout,
        },
        "normalization_policy": {
            "unicode": "NFKC",
            "lowercase": True,
            "whitespace_collapsed": True,
            "numeric_replacement_token": NUMERIC_TOKEN,
            "ngram_size": TRIGRAM_SIZE,
            "similarity_metric": "word_trigram_jaccard",
            "similarity_threshold": similarity_threshold,
            "short_text_rule": "exact_normalized_match_only_when_fewer_than_3_tokens",
        },
        "prior_exposure_walkthrough_cases": sorted(walkthrough_case_ids),
        "input_files": [
            requests_csv.name,
            worked_output_csv.name,
            template_output_csv.name,
        ],
        "input_sha256": {
            requests_csv.name: sha256_file(requests_csv),
            worked_output_csv.name: sha256_file(worked_output_csv),
            template_output_csv.name: sha256_file(template_output_csv),
        },
        "counts": {
            "total_samples": len(samples),
            "development_samples": len(dev_cases),
            "holdout_samples": len(holdout_cases),
            "total_groups": len(groups),
            "development_groups": len(dev_group_ids),
            "holdout_groups": len(holdout_group_ids),
            "development_campaigns": len(dev_campaigns),
            "holdout_campaigns": len(holdout_campaigns),
            "case_overlap": len(case_overlap),
            "campaign_overlap": len(campaign_overlap),
            "duplicate_group_overlap": len(group_overlap),
        },
        "development_case_ids": dev_cases,
        "holdout_case_ids": holdout_cases,
        "groups": group_entries,
        "cross_campaign_links": cross_campaign_links,
        "coverage": {
            "development": dev_cov,
            "holdout": holdout_cov,
        },
        "limitations": _collect_limitations(
            dev_cov,
            holdout_cov,
            target_dev=target_dev,
            target_holdout=target_holdout,
        ),
    }


def serialize_manifest(manifest: Mapping[str, Any]) -> bytes:
    """Serialize a split manifest canonically as UTF-8 with LF line endings.

    Stable serialization guarantees identical SHA-256 digests across platforms
    (Windows and Linux) and repeated runs.
    """
    text = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return text.encode("utf-8")


def freeze_split_manifest(
    manifest_path: Path,
    requests_csv: Path,
    worked_output_csv: Path,
    template_output_csv: Path,
    *,
    seed: int = DEFAULT_SEED,
    target_dev: int = DEFAULT_TARGET_DEV,
    target_holdout: int = DEFAULT_TARGET_HOLDOUT,
    expected_count: int | None = DEFAULT_EXPECTED_SAMPLE_COUNT,
) -> tuple[dict[str, Any], str, bool]:
    """Create or confirm an immutable frozen split manifest on disk.

    Behavior:
        - If `manifest_path` does not exist: writes the canonical UTF-8 LF file
          and returns `(manifest, sha256_hex, True)`.
        - If `manifest_path` already exists with identical bytes: leaves the
          established freeze intact and returns `(manifest, sha256_hex, False)`.
        - If `manifest_path` already exists with different content: raises
          `SplitFreezeError` without modifying the existing file.
    """
    manifest = build_split_manifest(
        requests_csv,
        worked_output_csv,
        template_output_csv,
        seed=seed,
        target_dev=target_dev,
        target_holdout=target_holdout,
        expected_count=expected_count,
    )
    new_bytes = serialize_manifest(manifest)
    digest = sha256_bytes(new_bytes)

    if manifest_path.exists():
        existing_bytes = manifest_path.read_bytes()
        if existing_bytes == new_bytes:
            return manifest, digest, False
        existing_digest = sha256_bytes(existing_bytes)
        raise SplitFreezeError(
            f"Refusing to overwrite conflicting frozen manifest {manifest_path.name}: "
            f"existing_sha256={existing_digest}, recomputed_sha256={digest}. "
            "Investigate input drift or seed/policy mismatch instead of overwriting."
        )

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(new_bytes)
    return manifest, digest, True


def _validate_manifest_structure(stored: Any, manifest_name: str) -> dict[str, Any]:
    """Validate top-level and required nested types of a loaded split manifest.

    [FIX-3 / Phase 1 Review] Bug: Loading a manifest containing `[]`, `null`, a
    scalar, or a malformed `input_sha256` (non-object) raised an uncontrolled
    `AttributeError` on `stored.get(...)` / `stored_hashes.get(...)`.
    Fix: Explicitly validate top-level object type and required nested fields
    before access, raising actionable `SplitFreezeError` messages.
    """
    if not isinstance(stored, dict):
        raise SplitFreezeError(
            f"Frozen manifest {manifest_name} must be a JSON object, "
            f"got {type(stored).__name__}."
        )

    input_sha256 = stored.get("input_sha256")
    if not isinstance(input_sha256, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and v.strip()
        for k, v in input_sha256.items()
    ):
        raise SplitFreezeError(
            f"Frozen manifest {manifest_name} has invalid 'input_sha256': "
            f"expected object mapping filename strings to nonempty SHA-256 strings, "
            f"got {type(input_sha256).__name__}."
        )

    for list_field in ("development_case_ids", "holdout_case_ids"):
        val = stored.get(list_field)
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise SplitFreezeError(
                f"Frozen manifest {manifest_name} has invalid {list_field!r}: "
                f"expected list of nonempty case_id strings, got {type(val).__name__}."
            )

    if not isinstance(stored.get("counts"), dict):
        raise SplitFreezeError(
            f"Frozen manifest {manifest_name} has invalid 'counts': "
            f"expected JSON object, got {type(stored.get('counts')).__name__}."
        )
    if not isinstance(stored.get("groups"), list):
        raise SplitFreezeError(
            f"Frozen manifest {manifest_name} has invalid 'groups': "
            f"expected JSON array, got {type(stored.get('groups')).__name__}."
        )
    seed_val = stored.get("seed")
    if not isinstance(seed_val, int) or isinstance(seed_val, bool):
        raise SplitFreezeError(
            f"Frozen manifest {manifest_name} has invalid 'seed': "
            f"expected integer, got {type(seed_val).__name__}."
        )
    return stored


def verify_split_manifest(
    manifest_path: Path,
    requests_csv: Path,
    worked_output_csv: Path,
    template_output_csv: Path,
    *,
    seed: int = DEFAULT_SEED,
    target_dev: int = DEFAULT_TARGET_DEV,
    target_holdout: int = DEFAULT_TARGET_HOLDOUT,
    expected_count: int | None = DEFAULT_EXPECTED_SAMPLE_COUNT,
) -> tuple[dict[str, Any], str]:
    """Verify an existing frozen split manifest without writing or modifying it.

    Checks:
        - Manifest file exists and parses as a structurally valid JSON object.
        - Raw SHA-256 fingerprints of all input CSVs match the manifest.
        - Recomputed membership, groups, counts, and canonical bytes match exactly.

    Raises:
        `SplitFreezeError` on missing manifest, invalid structure, input drift,
        or membership tampering.
    """
    if not manifest_path.is_file():
        raise SplitFreezeError(
            f"Frozen manifest not found: {manifest_path.name}. Run --freeze first."
        )

    existing_bytes = manifest_path.read_bytes()
    existing_digest = sha256_bytes(existing_bytes)
    try:
        raw_stored = json.loads(existing_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SplitFreezeError(
            f"Frozen manifest {manifest_path.name} is unreadable or invalid JSON: {exc}"
        ) from exc

    stored = _validate_manifest_structure(raw_stored, manifest_path.name)

    # Report input fingerprint drift explicitly before general canonical diff.
    stored_hashes = stored["input_sha256"]
    for input_path in (requests_csv, worked_output_csv, template_output_csv):
        actual_hash = sha256_file(input_path)
        expected_hash = stored_hashes.get(input_path.name)
        if expected_hash != actual_hash:
            raise SplitFreezeError(
                f"Input fingerprint drift detected for {input_path.name}: "
                f"manifest_sha256={expected_hash}, current_sha256={actual_hash}."
            )

    recomputed = build_split_manifest(
        requests_csv,
        worked_output_csv,
        template_output_csv,
        seed=seed,
        target_dev=target_dev,
        target_holdout=target_holdout,
        expected_count=expected_count,
    )

    if stored.get("development_case_ids") != recomputed["development_case_ids"] or (
        stored.get("holdout_case_ids") != recomputed["holdout_case_ids"]
    ):
        raise SplitFreezeError(
            f"Manifest membership mismatch in {manifest_path.name}: stored split "
            "differs from recomputed membership for the given seed and inputs."
        )

    recomputed_bytes = serialize_manifest(recomputed)
    if existing_bytes != recomputed_bytes:
        raise SplitFreezeError(
            f"Manifest integrity mismatch in {manifest_path.name}: "
            f"stored_sha256={existing_digest}, recomputed_sha256={sha256_bytes(recomputed_bytes)}."
        )

    return recomputed, existing_digest


def load_frozen_split(manifest_path: Path) -> dict[str, Any]:
    """Read and structurally validate an existing `split.json` manifest without modifying it."""
    if not manifest_path.is_file():
        raise SplitFreezeError(f"Frozen split manifest not found: {manifest_path.name}")
    try:
        raw_stored = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SplitFreezeError(f"Invalid JSON in {manifest_path.name}: {exc}") from exc
    # [FIX-3 / Phase 1 Review] Validate manifest structure on load as well as verify.
    return _validate_manifest_structure(raw_stored, manifest_path.name)


def format_split_report(manifest: Mapping[str, Any], digest: str, action: str) -> str:
    """Format a concise human-readable split summary for CLI output."""
    counts = manifest["counts"]
    cov = manifest["coverage"]
    lines = [
        f"Split action: {action}",
        f"Policy version: {manifest['policy_version']} | Seed: {manifest['seed']}",
        f"Manifest SHA-256: {digest}",
        (
            f"Counts: total={counts['total_samples']} | "
            f"development={counts['development_samples']} ({counts['development_campaigns']} campaigns, {counts['development_groups']} groups) | "
            f"holdout={counts['holdout_samples']} ({counts['holdout_campaigns']} campaigns, {counts['holdout_groups']} groups)"
        ),
        (
            f"Overlaps: case={counts['case_overlap']} | "
            f"campaign={counts['campaign_overlap']} | "
            f"duplicate_group={counts['duplicate_group_overlap']}"
        ),
        f"Cross-campaign question links: {len(manifest['cross_campaign_links'])}",
    ]
    for name in ("development", "holdout"):
        c = cov[name]
        lines.append(
            f"  [{name}] req={c['request_count']} camps={c['campaign_count']} "
            f"obj={c['objective_distribution']} ops={c['secondary_operator_distribution']} "
            f"creative+={c['creative_positive_cases']} comp+={c['comparison_positive_cases']} "
            f"(analyzed={c['analyzed_comparison_positive_cases']}, proposed={c['proposed_comparison_positive_cases']}) "
            f"empty_alloc={c['empty_allocation_cases']} "
            f"p_status={c['primary_metric_status_distribution']} "
            f"s_status={c['secondary_metric_status_distribution']}"
        )
    if manifest["limitations"]:
        lines.append("Limitations:")
        for item in manifest["limitations"]:
            lines.append(f"  - {item}")
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Freeze or verify the reproducible Phase 1 development/hold-out split."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--freeze",
        action="store_true",
        help="Compute and freeze code/evaluation/split.json (fails on conflicting existing freeze).",
    )
    mode.add_argument(
        "--verify",
        action="store_true",
        help="Verify code/evaluation/split.json against inputs without modifying any file.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic split seed (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=None,
        help="Optional override for dataset/ directory.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional override for split.json output path.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for freezing or verifying the evaluation split."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    repo_root = resolve_repo_root()
    dataset_dir = args.dataset_dir if args.dataset_dir is not None else (repo_root / "dataset")
    manifest_path = (
        args.manifest
        if args.manifest is not None
        else (repo_root / "code" / "evaluation" / "split.json")
    )

    requests_csv = dataset_dir / "sample_marketing_requests.csv"
    worked_output_csv = dataset_dir / "sample_output.csv"
    template_output_csv = dataset_dir / "output.csv"

    try:
        if args.freeze:
            manifest, digest, wrote = freeze_split_manifest(
                manifest_path,
                requests_csv,
                worked_output_csv,
                template_output_csv,
                seed=args.seed,
            )
            action = "FROZEN (created)" if wrote else "FROZEN (unchanged identical manifest)"
            print(format_split_report(manifest, digest, action))
            return 0

        manifest, digest = verify_split_manifest(
            manifest_path,
            requests_csv,
            worked_output_csv,
            template_output_csv,
            seed=args.seed,
        )
        print(format_split_report(manifest, digest, "VERIFIED"))
        return 0
    except (SampleValidationError, SplitFreezeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
