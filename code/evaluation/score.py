"""Offline field-level evaluator and controlled self-test suite.

Purpose:
    Validate candidate campaign-plan outputs against the published 8-column
    schema (`dataset/output.csv` and `dataset/output_json.md`) and compare them
    field-by-field against worked sample references without calling any model
    API or reading competition SQLite databases.

Responsibility in the overall project:
    Implements Phase 1 Jobs C and D (offline field-level scorer, structured
    diagnostics, explanation rubric scaffold, and development-only positive
    controls plus four controlled corruption tests). Designed to be reused in
    later phases for batch evaluation over frozen development and hold-out splits.

Expected inputs:
    - Frozen split manifest (`code/evaluation/split.json`)
    - Sample requests (`dataset/sample_marketing_requests.csv`)
    - Worked sample outputs (`dataset/sample_output.csv`)
    - Output header template (`dataset/output.csv`)
    - Optional candidate CSV or in-memory candidate rows (for batch scoring)

Outputs:
    - Structured diagnostic report dictionary (and CLI summary) covering all
      eight output columns independently, with aggregate-only protection for
      hold-out evaluation and explicit separation of structural checks,
      reference-matching metrics, and unreviewed semantic properties.

Important invariants:
    - Monetary comparisons use exact `Decimal` arithmetic; a $0.01 discrepancy
      is never silently rounded into a match.
    - JSON types are strictly enforced: booleans are never accepted as numbers,
      numbers/strings are never accepted as booleans, `null` is never treated
      as `0`, and absent keys are distinct from explicit `null`.
    - Order-insensitive collections are matched by logical identity keys, never
      silently paired by array position when ambiguous.
    - Sparse positive categories (creative recommendations, comparisons) report
      positive-case support separately so empty arrays (`[]`) cannot inflate
      accuracy.
    - One malformed candidate row produces diagnostics without discarding the
      rest of the candidate batch; missing expected cases stay in denominators.

Intentional limitations:
    - Phase 1 does not query SQLite databases or media files. Therefore:
      dataset existence of evidence IDs, runtime retrieval provenance, cutoff
      compliance, business-rule feasibility of alternative plans, visual/audio
      creative grounding, causal validity of A/B comparisons, and semantic
      correctness of rationales are marked explicitly as unverified/unreviewed.
    - No official HackerRank scoring formula is published; this module emits
      independent diagnostic measures, never a fabricated competition score.
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

if __package__:
    from . import split as split_mod
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import split as split_mod

VALID_METRIC_STATUSES: frozenset[str] = frozenset(
    {"confirmed", "pending", "unavailable", "partial_window", "projected"}
)
VALID_SECONDARY_OPERATORS: frozenset[str] = frozenset({"<=", ">="})
VALID_COMPARISON_STATUSES: frozenset[str] = frozenset({"analyzed", "proposed"})
VALID_RATIONALE_CRITERIA: tuple[str, ...] = (
    "goal_and_outcome",
    "binding_constraint_or_alternative",
    "budget_reconciliation",
    "condition_for_change",
)
UNVERIFIED_PHASE1 = "unverified_phase1"
UNREVIEWED_SEMANTIC = "unreviewed_pending_independent_review"

# [FIX-2.2 / Phase 1 Review] Dedicated sentinel to distinguish absent keys from
# explicit JSON `null` (`None`) during field-level comparison so missing keys
# never receive credit for matching a reference `null`.
_MISSING = object()
_MISSING_LABEL = "<missing>"
_CENT_QUANTUM = Decimal("0.01")


def _json_safe(value: Any) -> Any:
    """Convert internal sentinel/Decimal values into JSON-serializable primitives.

    [FIX-2.3 / Phase 1 Review] Ensures diagnostic payloads remain serializable
    with standard `json.dumps` when `Decimal` values are decoded via `parse_float=Decimal`.
    """
    if value is _MISSING:
        return _MISSING_LABEL
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return value


@dataclass(frozen=True)
class Diagnostic:
    """Actionable failure or mismatch record for a single evaluated field."""

    case_id: str
    field: str
    nested_path: str
    expected: Any
    actual: Any
    category: str
    explanation: str


def is_strict_bool(value: Any) -> bool:
    """Return True only for genuine JSON booleans (rejects 0, 1, and strings)."""
    return isinstance(value, bool)


def is_strict_number(value: Any) -> bool:
    """Return True only for finite int/float/Decimal values (rejects bool, NaN, Inf, str).

    [FIX-2.3 / Phase 1 Review] Accepts exact `Decimal` decoded via `parse_float=Decimal`
    in addition to `int` and finite `float`.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def parse_json_decimal(value: Any) -> Decimal | None:
    """Convert a strict JSON number to exact `Decimal`, or None if invalid.

    [FIX-2.3 / Phase 1 Review] Preserves exact `Decimal` objects directly without
    passing through binary float conversion. Rejects booleans, strings, None,
    NaN, and infinities.
    """
    if not is_strict_number(value):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def is_cent_denominated(dec: Decimal) -> bool:
    """Return True iff `dec` is finite and exact to the cent ($0.01).

    [FIX-2.3 / Phase 1 Review] Project engineering policy (not an official
    HackerRank tolerance): 55, 55.0, and 55.00 are equivalent; sub-cent amounts
    such as 55.001 or 55.0000000000000001 are rejected for monetary fields.
    """
    if not dec.is_finite():
        return False
    try:
        return dec == dec.quantize(_CENT_QUANTUM)
    except InvalidOperation:
        return False


def parse_csv_decimal(raw: Any) -> Decimal | None:
    """Convert a CSV numeric scalar string to exact `Decimal`, or None if invalid."""
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        dec = Decimal(stripped)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _compute_prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    """Compute precision, recall, F1, and positive support honestly.

    When both reference and candidate sets are empty (`tp=fp=fn=0`), there are
    zero positive examples; precision/recall/F1 are reported as None (N/A)
    rather than 1.0 to avoid inflating metrics on empty-reference rows.
    """
    ref_support = tp + fn
    cand_support = tp + fp
    if ref_support == 0 and cand_support == 0:
        return {
            "precision": None,
            "recall": None,
            "f1": None,
            "tp": 0,
            "fp": 0,
            "fn": 0,
            "positive_support": 0,
            "both_empty": True,
        }
    precision = tp / cand_support if cand_support > 0 else 0.0
    recall = tp / ref_support if ref_support > 0 else 0.0
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else 0.0
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "positive_support": ref_support,
        "both_empty": False,
    }


def _safe_parse_json_cell(
    row: Mapping[str, Any],
    *,
    case_id: str,
    column: str,
    diagnostics: list[Diagnostic],
) -> list[dict[str, Any]] | None:
    """Parse one candidate `_json` cell, recording diagnostics instead of raising."""
    if column not in row or row[column] is None:
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field=column,
                nested_path="$",
                expected="JSON array of objects",
                actual=None,
                category="missing_field",
                explanation=f"Required column {column} is missing or None.",
            )
        )
        return None
    raw = row[column]
    if not isinstance(raw, str) or raw.strip() == "":
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field=column,
                nested_path="$",
                expected="JSON array of objects (use [] when empty)",
                actual=raw,
                category="empty_json_cell",
                explanation=f"Column {column} is empty; empty lists must be encoded as [].",
            )
        )
        return None
    # [FIX-2.3 / Phase 1 Review] Bug: `json.loads(raw)` decoded floats as binary IEEE-754
    # float (causing 55.0000000000000001 to collapse to 55.0) and accepted NaN/Infinity.
    # Fix: Decode floats with `parse_float=Decimal` and reject non-finite constants explicitly.
    non_finite_seen: list[str] = []

    def _reject_non_finite(constant: str) -> Any:
        non_finite_seen.append(constant)
        raise ValueError(f"Non-finite JSON constant {constant!r} is not allowed.")

    try:
        parsed = json.loads(raw, parse_float=Decimal, parse_constant=_reject_non_finite)
    except json.JSONDecodeError as exc:
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field=column,
                nested_path="$",
                expected="valid JSON array",
                actual=raw[:120],
                category="malformed_json",
                explanation=f"JSON parse error in {column}: {exc.msg} at pos {exc.pos}.",
            )
        )
        return None
    except ValueError:
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field=column,
                nested_path="$",
                expected="finite JSON numbers only",
                actual=non_finite_seen[0] if non_finite_seen else raw[:120],
                category="non_finite_json_constant",
                explanation=f"Non-finite JSON constant {non_finite_seen[0]!r} in {column} is not allowed.",
            )
        )
        return None

    if not isinstance(parsed, list):
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field=column,
                nested_path="$",
                expected="JSON array",
                actual=type(parsed).__name__,
                category="invalid_json_root_type",
                explanation=f"Column {column} must be a JSON array, got {type(parsed).__name__}.",
            )
        )
        return None

    valid_items: list[dict[str, Any]] = []
    all_objects = True
    for idx, elem in enumerate(parsed):
        if not isinstance(elem, dict):
            all_objects = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field=column,
                    nested_path=f"$[{idx}]",
                    expected="JSON object",
                    actual=type(elem).__name__,
                    category="invalid_json_element_type",
                    explanation=f"Element {idx} of {column} must be a JSON object.",
                )
            )
        else:
            valid_items.append(elem)
    return valid_items if all_objects else None


def _extract_scope_id(obj: Mapping[str, Any]) -> str | None:
    """Extract a nonempty string `scope.scope_id` from a placement object."""
    scope = obj.get("scope")
    if not isinstance(scope, dict):
        return None
    sid = scope.get("scope_id")
    if isinstance(sid, str) and sid.strip():
        return sid
    return None


def _validate_and_index_allocations(
    items: Sequence[Mapping[str, Any]],
    *,
    case_id: str,
    diagnostics: list[Diagnostic],
) -> tuple[dict[tuple[str, str], Decimal], bool, list[tuple[str, str]]]:
    """Validate `allocations_json` entries and index them by `(ad_variant_id, scope_id)`."""
    indexed: dict[tuple[str, str], Decimal] = {}
    duplicates: list[tuple[str, str]] = []
    valid = True

    for idx, item in enumerate(items):
        ad_id = item.get("ad_variant_id")
        scope_id = _extract_scope_id(item)
        raw_amt = item.get("allocation_usd")
        path = f"$[{idx}]"

        if not isinstance(ad_id, str) or not ad_id.strip():
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="allocations_json",
                    nested_path=f"{path}.ad_variant_id",
                    expected="nonempty string",
                    actual=ad_id,
                    category="invalid_field",
                    explanation="Allocation ad_variant_id must be a nonempty string.",
                )
            )
            continue

        if scope_id is None:
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="allocations_json",
                    nested_path=f"{path}.scope.scope_id",
                    expected="object with nonempty string scope_id",
                    actual=item.get("scope"),
                    category="invalid_field",
                    explanation="Allocation scope must contain nonempty string scope_id.",
                )
            )
            continue

        if "allocation_usd" not in item:
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="allocations_json",
                    nested_path=f"{path}.allocation_usd",
                    expected="positive finite number",
                    actual="<missing>",
                    category="missing_field",
                    explanation="Allocation is missing required allocation_usd.",
                )
            )
            continue

        dec_amt = parse_json_decimal(raw_amt)
        # [FIX-2.3 / Phase 1 Review] Enforce cent-level monetary precision on rollout
        # allocations so sub-cent values like 55.001 or 55.0000000000000001 fail validation.
        if dec_amt is None or dec_amt <= Decimal("0") or not is_cent_denominated(dec_amt):
            valid = False
            if dec_amt == Decimal("0"):
                reason = "Zero allocation must not appear as a funded placement."
            elif dec_amt is not None and dec_amt > Decimal("0") and not is_cent_denominated(dec_amt):
                reason = "allocation_usd must be cent-denominated (at most 2 decimal places)."
            else:
                reason = "allocation_usd must be a positive finite JSON number."
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="allocations_json",
                    nested_path=f"{path}.allocation_usd",
                    expected="> 0 finite cent-denominated JSON number",
                    actual=_json_safe(raw_amt),
                    category="invalid_monetary_value",
                    explanation=reason,
                )
            )
            continue

        key = (ad_id, scope_id)
        if key in indexed:
            valid = False
            duplicates.append(key)
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="allocations_json",
                    nested_path=path,
                    expected="unique (ad_variant_id, scope_id)",
                    actual=list(key),
                    category="duplicate_allocation_identity",
                    explanation=f"Duplicate funded placement identity {key}.",
                )
            )
        else:
            indexed[key] = dec_amt

    return indexed, valid, duplicates


def _validate_metric_entry(
    item: Mapping[str, Any],
    *,
    case_id: str,
    idx: int,
    diagnostics: list[Diagnostic],
) -> tuple[bool, tuple[str, str, str, str] | None]:
    """Validate one `decision_metrics_json` object against `output_json.md` types."""
    path = f"$[{idx}]"
    valid = True

    ad_id = item.get("ad_variant_id")
    scope_id = _extract_scope_id(item)
    if not isinstance(ad_id, str) or not ad_id.strip():
        valid = False
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"{path}.ad_variant_id",
                expected="nonempty string",
                actual=ad_id,
                category="invalid_field",
                explanation="Metric entry ad_variant_id must be a nonempty string.",
            )
        )
    if scope_id is None:
        valid = False
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"{path}.scope.scope_id",
                expected="object with nonempty string scope_id",
                actual=item.get("scope"),
                category="invalid_field",
                explanation="Metric entry scope must contain nonempty string scope_id.",
            )
        )

    primary = item.get("primary")
    secondary = item.get("secondary")
    p_name: str | None = None
    s_name: str | None = None

    if not isinstance(primary, dict):
        valid = False
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"{path}.primary",
                expected="JSON object",
                actual=primary,
                category="missing_or_invalid_nested_object",
                explanation="Metric entry must contain a primary object.",
            )
        )
    else:
        for req_key in ("name", "value", "unit", "status"):
            if req_key not in primary:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.primary.{req_key}",
                        expected="present key",
                        actual="<missing>",
                        category="missing_field",
                        explanation=f"primary.{req_key} is required (use null explicitly if unavailable).",
                    )
                )
        if "name" in primary:
            if isinstance(primary["name"], str) and primary["name"].strip():
                p_name = primary["name"]
            else:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.primary.name",
                        expected="nonempty string",
                        actual=primary["name"],
                        category="invalid_field",
                        explanation="primary.name must be a nonempty string.",
                    )
                )
        if "unit" in primary and not (isinstance(primary["unit"], str) and primary["unit"].strip()):
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.primary.unit",
                    expected="nonempty string",
                    actual=primary["unit"],
                    category="invalid_field",
                    explanation="primary.unit must be a nonempty string.",
                )
            )
        if "value" in primary and primary["value"] is not None:
            if parse_json_decimal(primary["value"]) is None:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.primary.value",
                        expected="finite JSON number or null",
                        actual=primary["value"],
                        category="invalid_numeric_type",
                        explanation="primary.value must be a finite JSON number or null.",
                    )
                )
        # [FIX-2.1 / Phase 1 Review] Bug: `primary["status"] not in VALID_METRIC_STATUSES`
        # crashed with TypeError on unhashable types (e.g., list/dict). Fix: validate `str` first.
        if "status" in primary and (
            not isinstance(primary["status"], str)
            or primary["status"] not in VALID_METRIC_STATUSES
        ):
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.primary.status",
                    expected=sorted(VALID_METRIC_STATUSES),
                    actual=_json_safe(primary["status"]),
                    category="invalid_status",
                    explanation=f"Unsupported primary.status {primary['status']!r}.",
                )
            )

    if not isinstance(secondary, dict):
        valid = False
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"{path}.secondary",
                expected="JSON object",
                actual=secondary,
                category="missing_or_invalid_nested_object",
                explanation="Metric entry must contain a secondary object.",
            )
        )
    else:
        for req_key in ("name", "value", "unit", "status", "operator", "limit", "meets_limit"):
            if req_key not in secondary:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.secondary.{req_key}",
                        expected="present key",
                        actual="<missing>",
                        category="missing_field",
                        explanation=f"secondary.{req_key} is required (use null explicitly when undetermined).",
                    )
                )
        if "name" in secondary:
            if isinstance(secondary["name"], str) and secondary["name"].strip():
                s_name = secondary["name"]
            else:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.secondary.name",
                        expected="nonempty string",
                        actual=secondary["name"],
                        category="invalid_field",
                        explanation="secondary.name must be a nonempty string.",
                    )
                )
        if "unit" in secondary and not (
            isinstance(secondary["unit"], str) and secondary["unit"].strip()
        ):
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.secondary.unit",
                    expected="nonempty string",
                    actual=secondary["unit"],
                    category="invalid_field",
                    explanation="secondary.unit must be a nonempty string.",
                )
            )
        if "value" in secondary and secondary["value"] is not None:
            if parse_json_decimal(secondary["value"]) is None:
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.secondary.value",
                        expected="finite JSON number or null",
                        actual=secondary["value"],
                        category="invalid_numeric_type",
                        explanation="secondary.value must be a finite JSON number or null.",
                    )
                )
        # [FIX-2.1 / Phase 1 Review] Guard set membership against unhashable types (list/dict).
        if "status" in secondary and (
            not isinstance(secondary["status"], str)
            or secondary["status"] not in VALID_METRIC_STATUSES
        ):
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.secondary.status",
                    expected=sorted(VALID_METRIC_STATUSES),
                    actual=_json_safe(secondary["status"]),
                    category="invalid_status",
                    explanation=f"Unsupported secondary.status {secondary['status']!r}.",
                )
            )
        if "operator" in secondary and (
            not isinstance(secondary["operator"], str)
            or secondary["operator"] not in VALID_SECONDARY_OPERATORS
        ):
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.secondary.operator",
                    expected=sorted(VALID_SECONDARY_OPERATORS),
                    actual=_json_safe(secondary["operator"]),
                    category="invalid_secondary_operator",
                    explanation=f"Unsupported secondary.operator {secondary['operator']!r}.",
                )
            )
        if "limit" in secondary and parse_json_decimal(secondary["limit"]) is None:
            valid = False
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"{path}.secondary.limit",
                    expected="finite JSON number",
                    actual=secondary["limit"],
                    category="invalid_numeric_type",
                    explanation="secondary.limit must be a finite JSON number.",
                )
            )
        if "meets_limit" in secondary:
            ml = secondary["meets_limit"]
            if ml is not None and not is_strict_bool(ml):
                valid = False
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"{path}.secondary.meets_limit",
                        expected="JSON boolean (true/false) or null",
                        actual=ml,
                        category="invalid_boolean_type",
                        explanation="meets_limit must be a strict JSON boolean or null (numeric 0/1 or strings rejected).",
                    )
                )

    key = (
        (ad_id, scope_id, p_name, s_name)
        if (isinstance(ad_id, str) and scope_id and p_name and s_name)
        else None
    )
    return valid, key


def _compare_optional_decimal(expected: Any, actual: Any) -> bool:
    """Compare two values that may be `None` or exact `Decimal`-convertible numbers.

    [FIX-2.2 / Phase 1 Review] Bug: Using `.get(key)` returned `None` for absent
    keys, allowing an absent field to match an explicit reference `null`.
    Fix: Reject `_MISSING` immediately; only explicitly supplied `None` matches `None`,
    and `None` never equals `0` (`0.0`).
    """
    if expected is _MISSING or actual is _MISSING:
        return False
    if expected is None and actual is None:
        return True
    if expected is None or actual is None:
        return False
    dec_e = parse_json_decimal(expected)
    dec_a = parse_json_decimal(actual)
    if dec_e is None or dec_a is None:
        return False
    return dec_e == dec_a


def _score_decision_metrics(
    ref_items: Sequence[Mapping[str, Any]],
    cand_items: Sequence[Mapping[str, Any]],
    *,
    case_id: str,
    diagnostics: list[Diagnostic],
) -> dict[str, Any]:
    """Validate and score `decision_metrics_json` by placement and metric identity."""
    struct_valid = True
    cand_by_full: dict[tuple[str, str, str, str], Mapping[str, Any]] = {}
    cand_dup_keys: list[tuple[str, str, str, str]] = []
    cand_valid_list: list[tuple[tuple[str, str, str, str], Mapping[str, Any]]] = []

    for idx, item in enumerate(cand_items):
        ok, key = _validate_metric_entry(item, case_id=case_id, idx=idx, diagnostics=diagnostics)
        if not ok:
            struct_valid = False
        if key is not None:
            if key in cand_by_full:
                struct_valid = False
                cand_dup_keys.append(key)
                diagnostics.append(
                    Diagnostic(
                        case_id=case_id,
                        field="decision_metrics_json",
                        nested_path=f"$[{idx}]",
                        expected="unique (ad_variant_id, scope_id, primary.name, secondary.name)",
                        actual=list(key),
                        category="duplicate_metric_identity",
                        explanation=f"Duplicate decision_metrics identity {key}.",
                    )
                )
            else:
                cand_by_full[key] = item
                cand_valid_list.append((key, item))

    ref_by_full: dict[tuple[str, str, str, str], Mapping[str, Any]] = {}
    for item in ref_items:
        ad_id = str(item["ad_variant_id"])
        sid = str(item["scope"]["scope_id"])
        pn = str(item["primary"]["name"])
        sn = str(item["secondary"]["name"])
        ref_by_full[(ad_id, sid, pn, sn)] = item

    # Pass 1: exact 4-tuple match (ad_id, scope_id, primary.name, secondary.name).
    matched_pairs: list[tuple[tuple[str, str, str, str], Mapping[str, Any], Mapping[str, Any]]] = []
    unmatched_ref: dict[tuple[str, str, str, str], Mapping[str, Any]] = {}
    unmatched_cand: dict[tuple[str, str, str, str], Mapping[str, Any]] = dict(cand_by_full)

    for rkey, ritem in ref_by_full.items():
        if rkey in unmatched_cand:
            matched_pairs.append((rkey, ritem, unmatched_cand.pop(rkey)))
        else:
            unmatched_ref[rkey] = ritem

    # Pass 2: if an unmatched reference and candidate share a unique placement
    # `(ad_variant_id, scope_id)`, pair them so primary/secondary name errors
    # are diagnosed directly without positional guessing.
    ref_by_place: dict[tuple[str, str], list[tuple[tuple[str, str, str, str], Mapping[str, Any]]]] = defaultdict(list)
    cand_by_place: dict[tuple[str, str], list[tuple[tuple[str, str, str, str], Mapping[str, Any]]]] = defaultdict(list)
    for rk, rv in unmatched_ref.items():
        ref_by_place[(rk[0], rk[1])].append((rk, rv))
    for ck, cv in unmatched_cand.items():
        cand_by_place[(ck[0], ck[1])].append((ck, cv))

    ambiguous_placements: list[tuple[str, str]] = []
    for place in sorted(set(ref_by_place) & set(cand_by_place)):
        rlist = ref_by_place[place]
        clist = cand_by_place[place]
        if len(rlist) == 1 and len(clist) == 1:
            rk, rv = rlist[0]
            ck, cv = clist[0]
            matched_pairs.append((rk, rv, cv))
            del unmatched_ref[rk]
            del unmatched_cand[ck]
        else:
            ambiguous_placements.append(place)
            diagnostics.append(
                Diagnostic(
                    case_id=case_id,
                    field="decision_metrics_json",
                    nested_path=f"placement({place[0]},{place[1]})",
                    expected=[list(k) for k, _ in rlist],
                    actual=[list(k) for k, _ in clist],
                    category="ambiguous_metric_match",
                    explanation="Multiple unmatched metric entries share the same placement; refusing positional matching.",
                )
            )

    for rk in sorted(unmatched_ref):
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"entry({rk[0]},{rk[1]})",
                expected=list(rk),
                actual=None,
                category="missing_metric_entry",
                explanation=f"Missing expected metric entry {rk}.",
            )
        )
    for ck in sorted(unmatched_cand):
        diagnostics.append(
            Diagnostic(
                case_id=case_id,
                field="decision_metrics_json",
                nested_path=f"entry({ck[0]},{ck[1]})",
                expected=None,
                actual=list(ck),
                category="additional_metric_entry",
                explanation=f"Additional candidate metric entry {ck} not in worked reference.",
            )
        )

    # Denominator includes ALL reference entries so missing entries count as misses.
    total_ref = len(ref_by_full)
    counters: dict[str, int] = {
        "primary_name_correct": 0,
        "primary_value_correct": 0,
        "primary_unit_correct": 0,
        "primary_status_correct": 0,
        "secondary_name_correct": 0,
        "secondary_value_correct": 0,
        "secondary_unit_correct": 0,
        "secondary_status_correct": 0,
        "secondary_operator_correct": 0,
        "secondary_limit_correct": 0,
        "secondary_meets_limit_correct": 0,
        "extension_spend_usd_checked": 0,
        "extension_spend_usd_correct": 0,
        "extension_qualifying_outcomes_checked": 0,
        "extension_qualifying_outcomes_correct": 0,
        "extension_numerator_checked": 0,
        "extension_numerator_correct": 0,
        "extension_denominator_checked": 0,
        "extension_denominator_correct": 0,
    }
    primary_status_confusion: Counter[str] = Counter()
    secondary_status_confusion: Counter[str] = Counter()
    meets_limit_confusion: Counter[str] = Counter()

    for rk in sorted(unmatched_ref):
        ritem = unmatched_ref[rk]
        primary_status_confusion[f"{ritem['primary'].get('status')}->__missing__"] += 1
        secondary_status_confusion[f"{ritem['secondary'].get('status')}->__missing__"] += 1
        meets_limit_confusion[f"{ritem['secondary'].get('meets_limit')}->__missing__"] += 1

    for rk, ritem, citem in matched_pairs:
        rp = ritem["primary"]
        cp = citem.get("primary", {}) if isinstance(citem.get("primary"), dict) else {}
        rs = ritem["secondary"]
        cs = citem.get("secondary", {}) if isinstance(citem.get("secondary"), dict) else {}
        label = f"({rk[0]},{rk[1]})"

        # [FIX-2.2 / Phase 1 Review] Bug: `cp.get(...)` / `cs.get(...)` defaulted to None,
        # falsely crediting absent keys against explicit reference `null` values.
        # Fix: Fetch every required field with `_MISSING` sentinel so absent keys never
        # match explicit `null` and always count as misses in the denominator.
        c_p_name = cp.get("name", _MISSING)
        if c_p_name is not _MISSING and c_p_name == rp.get("name"):
            counters["primary_name_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.primary.name", _json_safe(rp.get("name")), _json_safe(c_p_name), "primary_name_mismatch", "Primary metric name differs from reference.")
            )
        c_p_val = cp.get("value", _MISSING)
        if _compare_optional_decimal(rp.get("value", _MISSING), c_p_val):
            counters["primary_value_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.primary.value", _json_safe(rp.get("value")), _json_safe(c_p_val), "primary_value_mismatch", "Primary metric value differs from reference (absent key, null, and 0 are distinct).")
            )
        c_p_unit = cp.get("unit", _MISSING)
        if c_p_unit is not _MISSING and c_p_unit == rp.get("unit"):
            counters["primary_unit_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.primary.unit", _json_safe(rp.get("unit")), _json_safe(c_p_unit), "primary_unit_mismatch", "Primary metric unit differs from reference.")
            )

        c_p_st = cp.get("status", _MISSING)
        primary_status_confusion[f"{rp.get('status')}->{_json_safe(c_p_st)}"] += 1
        if c_p_st is not _MISSING and c_p_st == rp.get("status"):
            counters["primary_status_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.primary.status", _json_safe(rp.get("status")), _json_safe(c_p_st), "primary_status_mismatch", "Primary metric status differs from reference.")
            )

        c_s_name = cs.get("name", _MISSING)
        if c_s_name is not _MISSING and c_s_name == rs.get("name"):
            counters["secondary_name_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.name", _json_safe(rs.get("name")), _json_safe(c_s_name), "secondary_name_mismatch", "Secondary metric name differs from reference.")
            )
        c_s_val = cs.get("value", _MISSING)
        if _compare_optional_decimal(rs.get("value", _MISSING), c_s_val):
            counters["secondary_value_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.value", _json_safe(rs.get("value")), _json_safe(c_s_val), "secondary_value_mismatch", "Secondary metric value differs from reference (absent key, null, and 0 are distinct).")
            )
        c_s_unit = cs.get("unit", _MISSING)
        if c_s_unit is not _MISSING and c_s_unit == rs.get("unit"):
            counters["secondary_unit_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.unit", _json_safe(rs.get("unit")), _json_safe(c_s_unit), "secondary_unit_mismatch", "Secondary metric unit differs from reference.")
            )

        c_s_st = cs.get("status", _MISSING)
        secondary_status_confusion[f"{rs.get('status')}->{_json_safe(c_s_st)}"] += 1
        if c_s_st is not _MISSING and c_s_st == rs.get("status"):
            counters["secondary_status_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.status", _json_safe(rs.get("status")), _json_safe(c_s_st), "secondary_status_mismatch", "Secondary metric status differs from reference.")
            )

        c_s_op = cs.get("operator", _MISSING)
        if c_s_op is not _MISSING and c_s_op == rs.get("operator"):
            counters["secondary_operator_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.operator", _json_safe(rs.get("operator")), _json_safe(c_s_op), "secondary_operator_mismatch", "Secondary operator differs from reference.")
            )
        c_s_lim = cs.get("limit", _MISSING)
        if _compare_optional_decimal(rs.get("limit", _MISSING), c_s_lim):
            counters["secondary_limit_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.limit", _json_safe(rs.get("limit")), _json_safe(c_s_lim), "secondary_limit_mismatch", "Secondary limit differs from reference.")
            )

        # Strict tri-state comparison (True / False / None); absent key (`_MISSING`)
        # never matches explicit `None`.
        r_ml = rs.get("meets_limit", _MISSING)
        c_ml = cs.get("meets_limit", _MISSING)
        meets_limit_confusion[f"{_json_safe(r_ml)}->{_json_safe(c_ml)}"] += 1
        if c_ml is not _MISSING and r_ml is not _MISSING and type(c_ml) is type(r_ml) and c_ml == r_ml:
            counters["secondary_meets_limit_correct"] += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "decision_metrics_json", f"{label}.secondary.meets_limit", _json_safe(r_ml), _json_safe(c_ml), "secondary_meets_limit_mismatch", "Secondary meets_limit differs from reference (absent key and null are distinct).")
            )

        # Worked-example extensions reported separately so undocumented fields
        # remain clearly distinguished from documented contract requirements.
        for ext_field in ("spend_usd", "qualifying_outcomes"):
            if ext_field in ritem and ext_field in citem:
                counters[f"extension_{ext_field}_checked"] += 1
                if _compare_optional_decimal(ritem[ext_field], citem[ext_field]):
                    counters[f"extension_{ext_field}_correct"] += 1
        for ext_field in ("numerator", "denominator"):
            if ext_field in rs and ext_field in cs:
                counters[f"extension_{ext_field}_checked"] += 1
                if _compare_optional_decimal(rs[ext_field], cs[ext_field]):
                    counters[f"extension_{ext_field}_correct"] += 1

    prf = _compute_prf(len(matched_pairs), len(unmatched_cand), len(unmatched_ref))
    return {
        "structural_valid": struct_valid,
        "entry_prf": prf,
        "total_reference_entries": total_ref,
        "matched_entries": len(matched_pairs),
        "missing_entries": [list(k) for k in sorted(unmatched_ref)],
        "additional_entries": [list(k) for k in sorted(unmatched_cand)],
        "duplicate_entries": [list(k) for k in cand_dup_keys],
        "ambiguous_placements": [list(p) for p in ambiguous_placements],
        "counters": counters,
        "primary_status_confusion": dict(sorted(primary_status_confusion.items())),
        "secondary_status_confusion": dict(sorted(secondary_status_confusion.items())),
        "meets_limit_confusion": dict(sorted(meets_limit_confusion.items())),
    }


def _score_creative_recommendations(
    ref_items: Sequence[Mapping[str, Any]],
    cand_items: Sequence[Mapping[str, Any]] | None,
    *,
    case_id: str,
    diagnostics: list[Diagnostic],
) -> dict[str, Any]:
    """Validate and score `creative_recommendations_json` without prose-equality bias."""
    # [FIX-2.4 / Phase 1 Review] Distinguish missing/invalid cell (`cand_items is None`)
    # from an explicitly submitted valid `[]` so missing cases cannot earn presence_match.
    cell_valid = cand_items is not None
    items_list = list(cand_items) if cand_items is not None else []
    struct_valid = cell_valid
    for idx, item in enumerate(items_list):
        path = f"$[{idx}]"
        if "ad_variant_id" not in item:
            struct_valid = False
            diagnostics.append(
                Diagnostic(case_id, "creative_recommendations_json", f"{path}.ad_variant_id", "string or null", "<missing>", "missing_field", "ad_variant_id key is required (use null for a new concept without a base variant).")
            )
        else:
            avid = item["ad_variant_id"]
            if avid is not None and (not isinstance(avid, str) or not avid.strip()):
                struct_valid = False
                diagnostics.append(
                    Diagnostic(case_id, "creative_recommendations_json", f"{path}.ad_variant_id", "nonempty string or null", _json_safe(avid), "invalid_field", "ad_variant_id must be a nonempty string or null.")
                )
        for req_text in ("element", "proposed_change"):
            val = item.get(req_text)
            if not isinstance(val, str) or not val.strip():
                struct_valid = False
                diagnostics.append(
                    Diagnostic(case_id, "creative_recommendations_json", f"{path}.{req_text}", "nonempty string", _json_safe(val), "missing_or_empty_field", f"creative_recommendations_json.{req_text} must be a nonempty string.")
                )
        if "reference" in item and item["reference"] is not None:
            if not isinstance(item["reference"], str) or not item["reference"].strip():
                struct_valid = False
                diagnostics.append(
                    Diagnostic(case_id, "creative_recommendations_json", f"{path}.reference", "nonempty string", _json_safe(item["reference"]), "invalid_field", "reference, when provided, must be a nonempty string.")
                )

    ref_positive = len(ref_items) > 0
    cand_positive = len(items_list) > 0
    presence_match = cell_valid and (ref_positive == cand_positive)

    if ref_positive and not cand_positive:
        diagnostics.append(
            Diagnostic(case_id, "creative_recommendations_json", "$", f"{len(ref_items)} recommendation(s)", "[]" if cell_valid else _MISSING_LABEL, "missing_creative_recommendation", "Worked reference includes creative recommendation(s) but candidate provided none.")
        )

    # Match by ad_variant_id when unambiguous (never silently pair ambiguous items by position).
    ref_by_ad: dict[str | None, list[Mapping[str, Any]]] = defaultdict(list)
    cand_by_ad: dict[str | None, list[Mapping[str, Any]]] = defaultdict(list)
    for item in ref_items:
        r_avid = item.get("ad_variant_id", _MISSING)
        if r_avid is None or (isinstance(r_avid, str) and r_avid.strip()):
            ref_by_ad[r_avid].append(item)
    # [FIX-2.1 & FIX-2.2 / Phase 1 Review] Bug: `cand_by_ad[item.get("ad_variant_id")]`
    # crashed with `TypeError: unhashable type: 'list'` when `ad_variant_id` was `[]`/`{}`,
    # and indexed absent keys under `None`. Fix: index only explicitly present valid keys.
    for item in items_list:
        if "ad_variant_id" not in item:
            continue
        c_avid = item["ad_variant_id"]
        if c_avid is None or (isinstance(c_avid, str) and c_avid.strip()):
            cand_by_ad[c_avid].append(item)

    matched = 0
    ambiguous = 0
    element_ok = 0
    change_ok = 0
    ref_needed = 0
    ref_present = 0
    for avid in set(ref_by_ad) & set(cand_by_ad):
        rlist = ref_by_ad[avid]
        clist = cand_by_ad[avid]
        if len(rlist) == 1 and len(clist) == 1:
            matched += 1
            r0, c0 = rlist[0], clist[0]
            if isinstance(c0.get("element"), str) and c0["element"].strip():
                element_ok += 1
            if isinstance(c0.get("proposed_change"), str) and c0["proposed_change"].strip():
                change_ok += 1
            if r0.get("reference"):
                ref_needed += 1
                if isinstance(c0.get("reference"), str) and c0["reference"].strip():
                    ref_present += 1
        else:
            ambiguous += 1
            diagnostics.append(
                Diagnostic(case_id, "creative_recommendations_json", f"ad_variant_id={avid}", len(rlist), len(clist), "ambiguous_creative_match", "Multiple creative entries share ad_variant_id; refusing positional matching.")
            )

    missing_cnt = max(0, len(ref_items) - matched)
    additional_cnt = max(0, len(items_list) - matched)

    return {
        "structural_valid": struct_valid,
        "ref_positive": ref_positive,
        "cand_positive": cand_positive,
        "presence_match": presence_match,
        "prf": _compute_prf(matched, additional_cnt, missing_cnt),
        "matched_by_variant": matched,
        "missing_count": missing_cnt,
        "additional_count": additional_cnt,
        "ambiguous_groups": ambiguous,
        "element_available": element_ok,
        "proposed_change_available": change_ok,
        "reference_needed": ref_needed,
        "reference_available": ref_present,
        "semantic_review_status": UNREVIEWED_SEMANTIC if (ref_positive or cand_positive) else "not_applicable_empty",
    }


def _validate_string_list(
    obj: Mapping[str, Any],
    key: str,
    *,
    case_id: str,
    path: str,
    require_nonempty: bool,
    diagnostics: list[Diagnostic],
) -> bool:
    val = obj.get(key)
    if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", f"{path}.{key}", "list of nonempty strings", val, "invalid_field", f"comparisons_json.{key} must be a list of nonempty strings.")
        )
        return False
    if require_nonempty and len(val) == 0:
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", f"{path}.{key}", "nonempty list of strings", val, "empty_required_list", f"comparisons_json.{key} must not be empty.")
        )
        return False
    return True


def _validate_comparison_entry(
    item: Mapping[str, Any],
    *,
    case_id: str,
    idx: int,
    diagnostics: list[Diagnostic],
) -> bool:
    """Validate one `comparisons_json` object against `output_json.md`."""
    path = f"$[{idx}]"
    valid = True
    status = item.get("status")
    # [FIX-2.1 / Phase 1 Review] Bug: `status not in VALID_COMPARISON_STATUSES`
    # crashed with TypeError on unhashable types (e.g., list/dict). Fix: validate `str` first.
    if not isinstance(status, str) or status not in VALID_COMPARISON_STATUSES:
        valid = False
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", f"{path}.status", sorted(VALID_COMPARISON_STATUSES), _json_safe(status), "invalid_comparison_status", f"Unsupported comparison status {status!r}.")
        )
    if "comparison_id" not in item:
        valid = False
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", f"{path}.comparison_id", "string (analyzed) or null (proposed)", "<missing>", "missing_field", "comparison_id key is required.")
        )
    else:
        cid_val = item["comparison_id"]
        if status == "analyzed" and (not isinstance(cid_val, str) or not cid_val.strip()):
            valid = False
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", f"{path}.comparison_id", "nonempty comparison_id string", _json_safe(cid_val), "invalid_field", "Analyzed comparisons must supply a recorded comparison_id.")
            )
        if status == "proposed" and cid_val is not None:
            valid = False
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", f"{path}.comparison_id", None, _json_safe(cid_val), "invalid_field", "Proposed comparisons must set comparison_id to null.")
            )

    if not _validate_string_list(item, "arms", case_id=case_id, path=path, require_nonempty=True, diagnostics=diagnostics):
        valid = False
    if not _validate_string_list(item, "varied", case_id=case_id, path=path, require_nonempty=True, diagnostics=diagnostics):
        valid = False
    if not _validate_string_list(item, "held_fixed", case_id=case_id, path=path, require_nonempty=True, diagnostics=diagnostics):
        valid = False

    if status == "analyzed":
        if not isinstance(item.get("finding"), str) or not item["finding"].strip():
            valid = False
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", f"{path}.finding", "nonempty string", _json_safe(item.get("finding")), "missing_or_empty_field", "Analyzed comparisons require a nonempty finding.")
            )
    elif status == "proposed":
        if not isinstance(item.get("decision_rule"), str) or not item["decision_rule"].strip():
            valid = False
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", f"{path}.decision_rule", "nonempty string", _json_safe(item.get("decision_rule")), "missing_or_empty_field", "Proposed comparisons require a nonempty decision_rule.")
            )
        for money_field in ("estimated_cost_usd", "available_for_test_usd"):
            if money_field in item:
                dec = parse_json_decimal(item[money_field])
                # [FIX-2.3 / Phase 1 Review] Enforce cent-level monetary precision on test cost fields.
                if dec is None or dec < Decimal("0") or not is_cent_denominated(dec):
                    valid = False
                    diagnostics.append(
                        Diagnostic(case_id, "comparisons_json", f"{path}.{money_field}", "nonnegative finite cent-denominated number", _json_safe(item[money_field]), "invalid_monetary_value", f"{money_field} must be a nonnegative finite cent-denominated JSON number.")
                    )
        for bool_field in ("fits_budget", "fits_deadline"):
            if bool_field in item and not is_strict_bool(item[bool_field]):
                valid = False
                diagnostics.append(
                    Diagnostic(case_id, "comparisons_json", f"{path}.{bool_field}", "strict JSON boolean", _json_safe(item[bool_field]), "invalid_boolean_type", f"{bool_field} must be a strict JSON boolean.")
                )
    return valid


def _proposed_signature(item: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """Normalized structural signature used only when disambiguating multiple proposed tests."""
    # [FIX-2.1 / Phase 1 Review] Guard against non-list `arms`/`varied` values before iteration.
    raw_arms = item.get("arms")
    raw_varied = item.get("varied")
    arms = frozenset(
        split_mod.normalize_question(a)[0]
        for a in (raw_arms if isinstance(raw_arms, list) else [])
        if isinstance(a, str)
    )
    varied = frozenset(
        split_mod.normalize_question(v)[0]
        for v in (raw_varied if isinstance(raw_varied, list) else [])
        if isinstance(v, str)
    )
    return arms, varied


def _score_comparisons(
    ref_items: Sequence[Mapping[str, Any]],
    cand_items: Sequence[Mapping[str, Any]] | None,
    *,
    case_id: str,
    diagnostics: list[Diagnostic],
) -> dict[str, Any]:
    """Validate and score `comparisons_json`, separating analyzed vs proposed tests."""
    # [FIX-2.4 / Phase 1 Review] Distinguish missing/invalid cell (`cand_items is None`)
    # from explicitly submitted valid `[]` so missing cases cannot earn presence_match.
    cell_valid = cand_items is not None
    items_list = list(cand_items) if cand_items is not None else []
    struct_valid = cell_valid
    for idx, item in enumerate(items_list):
        if not _validate_comparison_entry(item, case_id=case_id, idx=idx, diagnostics=diagnostics):
            struct_valid = False

    ref_analyzed = {
        item["comparison_id"]: item
        for item in ref_items
        if item.get("status") == "analyzed" and isinstance(item.get("comparison_id"), str)
    }
    ref_proposed = [item for item in ref_items if item.get("status") == "proposed"]

    cand_analyzed: dict[str, Mapping[str, Any]] = {}
    dup_analyzed: list[str] = []
    cand_proposed: list[Mapping[str, Any]] = []
    other_status_cand: list[Mapping[str, Any]] = []

    for idx, item in enumerate(items_list):
        st = item.get("status")
        cid_val = item.get("comparison_id")
        if st == "analyzed" and isinstance(cid_val, str) and cid_val.strip():
            if cid_val in cand_analyzed:
                struct_valid = False
                dup_analyzed.append(cid_val)
                diagnostics.append(
                    Diagnostic(case_id, "comparisons_json", f"$[{idx}].comparison_id", "unique comparison_id", cid_val, "duplicate_comparison_id", f"Duplicate analyzed comparison_id {cid_val!r}.")
                )
            else:
                cand_analyzed[cid_val] = item
        elif st == "proposed":
            cand_proposed.append(item)
        else:
            other_status_cand.append(item)

    status_confusion: Counter[str] = Counter()
    status_correct = 0
    analyzed_matched = 0
    analyzed_arms_match = 0
    analyzed_missing: list[str] = []
    analyzed_extra: list[str] = []

    for cid_val, ritem in sorted(ref_analyzed.items()):
        if cid_val in cand_analyzed:
            analyzed_matched += 1
            citem = cand_analyzed[cid_val]
            status_confusion["analyzed->analyzed"] += 1
            status_correct += 1
            # [FIX-2.1 / Phase 1 Review] Guard `arms` before `set()`/`sorted()` against
            # non-list or unhashable elements (e.g., `[[]]` or `None`).
            c_arms = citem.get("arms")
            r_arms = ritem.get("arms", [])
            if (
                isinstance(c_arms, list)
                and all(isinstance(x, str) for x in c_arms)
                and set(r_arms) == set(c_arms)
            ):
                analyzed_arms_match += 1
            else:
                diagnostics.append(
                    Diagnostic(case_id, "comparisons_json", f"comparison({cid_val}).arms", sorted(r_arms), _json_safe(c_arms), "comparison_arms_mismatch", "Analyzed comparison arms differ from reference.")
                )
        else:
            analyzed_missing.append(cid_val)
            status_confusion["analyzed->__missing__"] += 1
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", f"comparison({cid_val})", cid_val, None, "missing_analyzed_comparison", f"Missing completed comparison {cid_val!r}.")
            )

    for cid_val in sorted(set(cand_analyzed) - set(ref_analyzed)):
        analyzed_extra.append(cid_val)
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", f"comparison({cid_val})", None, cid_val, "additional_analyzed_comparison", f"Additional analyzed comparison {cid_val!r} not in reference.")
        )

    # Match proposed comparisons without silent positional pairing on ambiguous multi-item lists.
    proposed_matched_pairs: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    proposed_ambiguous = False
    proposed_missing_cnt = 0
    proposed_extra_cnt = 0

    if len(ref_proposed) == 1 and len(cand_proposed) == 1:
        proposed_matched_pairs.append((ref_proposed[0], cand_proposed[0]))
    elif len(ref_proposed) == 0:
        proposed_extra_cnt = len(cand_proposed)
    elif len(cand_proposed) == 0:
        proposed_missing_cnt = len(ref_proposed)
        diagnostics.append(
            Diagnostic(case_id, "comparisons_json", "proposed", f"{len(ref_proposed)} proposed comparison(s)", "[]", "missing_proposed_comparison", "Reference includes proposed comparison(s) omitted by candidate.")
        )
    else:
        ref_by_sig: dict[tuple[frozenset[str], frozenset[str]], list[Mapping[str, Any]]] = defaultdict(list)
        cand_by_sig: dict[tuple[frozenset[str], frozenset[str]], list[Mapping[str, Any]]] = defaultdict(list)
        for r in ref_proposed:
            ref_by_sig[_proposed_signature(r)].append(r)
        for c in cand_proposed:
            cand_by_sig[_proposed_signature(c)].append(c)

        matched_r_ids: set[int] = set()
        matched_c_ids: set[int] = set()
        for sig in set(ref_by_sig) & set(cand_by_sig):
            if len(ref_by_sig[sig]) == 1 and len(cand_by_sig[sig]) == 1:
                r0 = ref_by_sig[sig][0]
                c0 = cand_by_sig[sig][0]
                proposed_matched_pairs.append((r0, c0))
                matched_r_ids.add(id(r0))
                matched_c_ids.add(id(c0))

        rem_r = [r for r in ref_proposed if id(r) not in matched_r_ids]
        rem_c = [c for c in cand_proposed if id(c) not in matched_c_ids]
        if rem_r and rem_c:
            proposed_ambiguous = True
            diagnostics.append(
                Diagnostic(case_id, "comparisons_json", "proposed", len(rem_r), len(rem_c), "ambiguous_proposed_comparison_match", "Multiple proposed comparisons lack unique matching keys; refusing positional pairing.")
            )
        proposed_missing_cnt = len(rem_r)
        proposed_extra_cnt = len(rem_c)

    feasibility_checked = 0
    feasibility_correct = 0
    for ritem, citem in proposed_matched_pairs:
        status_confusion["proposed->proposed"] += 1
        status_correct += 1
        for field_name in ("estimated_cost_usd", "available_for_test_usd"):
            if field_name in ritem:
                feasibility_checked += 1
                cval = citem.get(field_name, _MISSING)
                if _compare_optional_decimal(ritem[field_name], cval):
                    feasibility_correct += 1
                else:
                    diagnostics.append(
                        Diagnostic(case_id, "comparisons_json", f"proposed.{field_name}", _json_safe(ritem[field_name]), _json_safe(cval), "test_feasibility_mismatch", f"Proposed test {field_name} differs from reference.")
                    )
        for bool_field in ("fits_budget", "fits_deadline"):
            if bool_field in ritem:
                feasibility_checked += 1
                cval = citem.get(bool_field, _MISSING)
                if is_strict_bool(cval) and cval == ritem[bool_field]:
                    feasibility_correct += 1
                else:
                    diagnostics.append(
                        Diagnostic(case_id, "comparisons_json", f"proposed.{bool_field}", _json_safe(ritem[bool_field]), _json_safe(cval), "test_feasibility_mismatch", f"Proposed test {bool_field} differs from reference.")
                    )

    for _ in range(proposed_missing_cnt):
        status_confusion["proposed->__missing__"] += 1

    total_ref = len(ref_items)
    total_tp = analyzed_matched + len(proposed_matched_pairs)
    total_fp = len(analyzed_extra) + proposed_extra_cnt + len(other_status_cand)
    total_fn = len(analyzed_missing) + proposed_missing_cnt

    return {
        "structural_valid": struct_valid,
        "ref_positive": total_ref > 0,
        "cand_positive": len(items_list) > 0,
        "presence_match": cell_valid and ((total_ref > 0) == (len(items_list) > 0)),
        "prf": _compute_prf(total_tp, total_fp, total_fn),
        "analyzed_prf": _compute_prf(analyzed_matched, len(analyzed_extra), len(analyzed_missing)),
        "proposed_prf": _compute_prf(len(proposed_matched_pairs), proposed_extra_cnt, proposed_missing_cnt),
        "status_correct": status_correct,
        "status_total": total_ref,
        "status_confusion": dict(sorted(status_confusion.items())),
        "analyzed_arms_exact": analyzed_arms_match,
        "analyzed_missing": analyzed_missing,
        "analyzed_additional": analyzed_extra,
        "duplicate_analyzed_ids": dup_analyzed,
        "proposed_ambiguous": proposed_ambiguous,
        "feasibility_checked": feasibility_checked,
        "feasibility_correct": feasibility_correct,
        "causal_validity_status": UNREVIEWED_SEMANTIC if (total_ref > 0 or len(items_list) > 0) else "not_applicable_empty",
    }


def _score_evidence_refs(
    ref_items: Sequence[Mapping[str, Any]],
    cand_items: Sequence[Mapping[str, Any]],
    *,
    case_id: str,
    diagnostics: list[Diagnostic],
) -> dict[str, Any]:
    """Validate and compare `evidence_refs_json` as sets of `source_id`s.

    Why an evidence ID match cannot prove semantic support:
        Matching a `source_id` against the worked answer verifies only ID
        overlap. Dataset existence, runtime retrieval, cutoff compliance, and
        whether `detail` truthfully reflects the record require Phase 2+ checks
        and are reported explicitly as unverified in Phase 1.
    """
    struct_valid = True
    cand_ids_list: list[str] = []
    missing_detail_count = 0

    for idx, item in enumerate(cand_items):
        path = f"$[{idx}]"
        sid = item.get("source_id")
        detail = item.get("detail")
        if not isinstance(sid, str) or not sid.strip():
            struct_valid = False
            diagnostics.append(
                Diagnostic(case_id, "evidence_refs_json", f"{path}.source_id", "nonempty string", sid, "missing_or_empty_field", "Evidence reference requires a nonempty source_id.")
            )
        else:
            cand_ids_list.append(sid)
        if not isinstance(detail, str) or not detail.strip():
            struct_valid = False
            missing_detail_count += 1
            diagnostics.append(
                Diagnostic(case_id, "evidence_refs_json", f"{path}.detail", "nonempty string", detail, "missing_evidence_detail", "Evidence reference requires a nonempty detail note.")
            )

    id_counts = Counter(cand_ids_list)
    duplicate_ids = sorted(k for k, v in id_counts.items() if v > 1)
    if duplicate_ids:
        diagnostics.append(
            Diagnostic(case_id, "evidence_refs_json", "source_id", "unique source_ids", duplicate_ids, "duplicate_evidence_ref", f"Repeated evidence source_id(s): {duplicate_ids}.")
        )

    ref_set = {item["source_id"] for item in ref_items if isinstance(item.get("source_id"), str)}
    cand_set = set(cand_ids_list)

    tp_ids = sorted(ref_set & cand_set)
    missing_ids = sorted(ref_set - cand_set)
    additional_ids = sorted(cand_set - ref_set)

    if missing_ids:
        diagnostics.append(
            Diagnostic(case_id, "evidence_refs_json", "source_id", missing_ids, None, "missing_evidence_ids", f"Missing worked reference source_id(s): {missing_ids}.")
        )
    if additional_ids:
        # Note: additional source IDs are NOT automatically declared fabrications
        # because a legitimate extra record may have been omitted by the worked example.
        diagnostics.append(
            Diagnostic(case_id, "evidence_refs_json", "source_id", None, additional_ids, "additional_evidence_ids", f"Additional source_id(s) not in worked reference (existence/support unverified in Phase 1): {additional_ids}.")
        )

    return {
        "structural_valid": struct_valid,
        "prf": _compute_prf(len(tp_ids), len(additional_ids), len(missing_ids)),
        "matched_ids": tp_ids,
        "missing_ids": missing_ids,
        "additional_ids": additional_ids,
        "duplicate_ids": duplicate_ids,
        "missing_detail_count": missing_detail_count,
        "verification_boundaries": {
            "matches_worked_reference_ids": "measured_phase1",
            "exists_in_dataset": UNVERIFIED_PHASE1,
            "retrieved_by_agent": UNVERIFIED_PHASE1,
            "available_by_cutoff": UNVERIFIED_PHASE1,
            "supports_accompanying_claim": UNVERIFIED_PHASE1,
        },
    }


def evaluate_rationale_rubric(
    scores: Mapping[str, Any] | None = None,
    reasons: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build or validate the 4-criterion explanation review rubric record.

    Each criterion accepts:
        - `1` (criterion satisfied)
        - `0` (criterion failed)
        - `"N/A"` (explicitly non-applicable, requires a nonempty reason)
        - `None` (unreviewed; default in Phase 1 offline execution)
    """
    scores = scores or {}
    reasons = reasons or {}
    criteria: dict[str, dict[str, Any]] = {}
    earned = 0
    applicable = 0
    reviewed = 0

    for name in VALID_RATIONALE_CRITERIA:
        val = scores.get(name)
        reason = reasons.get(name, "")
        if val is None:
            criteria[name] = {
                "score": None,
                "status": "unreviewed",
                "reason": reason or "Pending independent semantic review.",
            }
        elif val == "N/A":
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(f"Non-applicable rubric criterion {name!r} requires a reason.")
            criteria[name] = {"score": "N/A", "status": "not_applicable", "reason": reason}
        elif isinstance(val, int) and not isinstance(val, bool) and val in (0, 1):
            reviewed += 1
            applicable += 1
            earned += val
            criteria[name] = {"score": val, "status": "reviewed", "reason": reason}
        else:
            raise ValueError(f"Invalid score {val!r} for rubric criterion {name!r}.")

    return {
        "criteria": criteria,
        "earned_points": earned if reviewed > 0 else None,
        "applicable_points": applicable if reviewed > 0 else None,
        "review_status": "reviewed" if reviewed == applicable and reviewed > 0 else UNREVIEWED_SEMANTIC,
    }


def score_case(
    candidate_row: Mapping[str, Any],
    reference_pair: split_mod.SamplePair,
) -> dict[str, Any]:
    """Score one candidate output row against its corresponding worked sample pair.

    Guarantees:
        - Evaluates all eight output columns independently.
        - Never raises on malformed candidate values; emits actionable
          `Diagnostic` objects instead so batch scoring remains resilient.
        - Keeps structural validity, budget arithmetic balance, reference
          matching, and unreviewed semantic properties strictly separated.
    """
    case_id = reference_pair.case_id
    diagnostics: list[Diagnostic] = []
    request_budget = parse_csv_decimal(reference_pair.request["budget_usd"])
    ref_unalloc = parse_csv_decimal(reference_pair.worked_output["unallocated_budget_usd"])

    # 1. case_id identity check
    cand_cid = candidate_row.get("case_id")
    case_id_match = isinstance(cand_cid, str) and cand_cid == case_id
    if not case_id_match:
        diagnostics.append(
            Diagnostic(case_id, "case_id", "$", case_id, cand_cid, "case_id_mismatch", "Candidate case_id does not match expected case_id.")
        )

    # Parse all five JSON columns safely.
    parsed_cand: dict[str, list[dict[str, Any]] | None] = {}
    json_parse_valid = True
    for col in split_mod.JSON_OUTPUT_COLUMNS:
        parsed_cand[col] = _safe_parse_json_cell(
            candidate_row, case_id=case_id, column=col, diagnostics=diagnostics
        )
        if parsed_cand[col] is None:
            json_parse_valid = False

    # [FIX-2.3 / Phase 1 Review] Re-parse reference JSON cells with `parse_float=Decimal`
    # when raw JSON strings are available so reference monetary values preserve exact
    # decimal precision without binary float loss.
    ref_parsed: dict[str, list[dict[str, Any]]] = {}
    for col in split_mod.JSON_OUTPUT_COLUMNS:
        raw_ref = reference_pair.worked_output.get(col)
        if isinstance(raw_ref, str) and raw_ref.strip():
            ref_parsed[col] = json.loads(raw_ref, parse_float=Decimal)
        else:
            ref_parsed[col] = reference_pair.parsed_json[col]

    # 2. allocations_json
    ref_alloc_diag: list[Diagnostic] = []
    ref_allocs, _, _ = _validate_and_index_allocations(
        ref_parsed["allocations_json"],
        case_id=case_id,
        diagnostics=ref_alloc_diag,
    )

    if parsed_cand["allocations_json"] is not None:
        cand_allocs, alloc_struct_valid, dup_allocs = _validate_and_index_allocations(
            parsed_cand["allocations_json"],
            case_id=case_id,
            diagnostics=diagnostics,
        )
    else:
        cand_allocs, alloc_struct_valid, dup_allocs = {}, False, []

    ref_keys = set(ref_allocs)
    cand_keys = set(cand_allocs)
    missing_places = sorted(ref_keys - cand_keys)
    extra_places = sorted(cand_keys - ref_keys)
    common_places = sorted(ref_keys & cand_keys)
    # [FIX-2.4 / Phase 1 Review] Bug: `set_exact` was `(ref_keys == cand_keys) and not dup_allocs`
    # without requiring `alloc_struct_valid`, allowing missing cases or invalid JSON cells
    # to earn `set_exact = True` on empty-allocation references (`[]`).
    # Fix: Require an explicitly submitted, structurally valid `allocations_json` cell.
    set_exact = alloc_struct_valid and (ref_keys == cand_keys) and (len(dup_allocs) == 0)

    for key in missing_places:
        diagnostics.append(
            Diagnostic(case_id, "allocations_json", f"placement({key[0]},{key[1]})", str(ref_allocs[key]), None, "missing_funded_placement", f"Missing funded placement {key}.")
        )
    for key in extra_places:
        diagnostics.append(
            Diagnostic(case_id, "allocations_json", f"placement({key[0]},{key[1]})", None, str(cand_allocs[key]), "additional_funded_placement", f"Additional funded placement {key} differs from worked example (feasibility unverified in Phase 1).")
        )

    amount_exact_count = 0
    total_abs_diff = Decimal("0")
    for key in common_places:
        diff = abs(cand_allocs[key] - ref_allocs[key])
        total_abs_diff += diff
        if diff == Decimal("0"):
            amount_exact_count += 1
        else:
            diagnostics.append(
                Diagnostic(case_id, "allocations_json", f"placement({key[0]},{key[1]}).allocation_usd", str(ref_allocs[key]), str(cand_allocs[key]), "allocation_amount_mismatch", f"Monetary difference of ${diff} on placement {key} (differs from worked example).")
            )
    for key in missing_places:
        total_abs_diff += ref_allocs[key]
    for key in extra_places:
        total_abs_diff += cand_allocs[key]

    alloc_exact = (
        alloc_struct_valid
        and set_exact
        and (amount_exact_count == len(ref_keys))
        and total_abs_diff == Decimal("0")
    )
    alloc_sum = sum(cand_allocs.values(), Decimal("0"))

    alloc_result = {
        "structural_valid": alloc_struct_valid,
        "set_exact": set_exact,
        "exact_match": alloc_exact,
        "prf": _compute_prf(len(common_places), len(extra_places), len(missing_places)),
        "missing_placements": [list(k) for k in missing_places],
        "additional_placements": [list(k) for k in extra_places],
        "duplicate_placements": [list(k) for k in dup_allocs],
        "amount_exact_count": amount_exact_count,
        "amount_reference_total": len(ref_keys),
        "abs_monetary_diff_usd": str(total_abs_diff),
        "candidate_rollout_sum_usd": str(alloc_sum),
        "independent_feasibility_status": UNVERIFIED_PHASE1,
    }

    # 3. unallocated_budget_usd (rollout allocations + unallocated == request budget)
    cand_unalloc_raw = candidate_row.get("unallocated_budget_usd")
    cand_unalloc = parse_csv_decimal(
        str(cand_unalloc_raw) if is_strict_number(cand_unalloc_raw) else cand_unalloc_raw
    )
    # [FIX-2.3 / Phase 1 Review] Enforce cent-level monetary precision on unallocated_budget_usd.
    unalloc_valid = (
        cand_unalloc is not None
        and cand_unalloc >= Decimal("0")
        and is_cent_denominated(cand_unalloc)
    )
    if not unalloc_valid:
        diagnostics.append(
            Diagnostic(case_id, "unallocated_budget_usd", "$", ">= 0 finite cent-denominated decimal", _json_safe(cand_unalloc_raw), "invalid_monetary_value", "unallocated_budget_usd must be a finite nonnegative cent-denominated monetary value.")
        )

    unalloc_exact = (
        unalloc_valid and ref_unalloc is not None and cand_unalloc == ref_unalloc
    )
    unalloc_diff = (
        abs(cand_unalloc - ref_unalloc)
        if (unalloc_valid and ref_unalloc is not None and cand_unalloc is not None)
        else None
    )
    if unalloc_valid and not unalloc_exact and ref_unalloc is not None:
        diagnostics.append(
            Diagnostic(case_id, "unallocated_budget_usd", "$", str(ref_unalloc), str(cand_unalloc), "unallocated_budget_mismatch", f"unallocated_budget_usd differs from worked reference by ${unalloc_diff}.")
        )

    budget_balanced = (
        alloc_struct_valid
        and unalloc_valid
        and request_budget is not None
        and cand_unalloc is not None
        and (alloc_sum + cand_unalloc == request_budget)
    )
    if alloc_struct_valid and unalloc_valid and not budget_balanced:
        diagnostics.append(
            Diagnostic(case_id, "unallocated_budget_usd", "budget_balance", str(request_budget), str(alloc_sum + (cand_unalloc or Decimal("0"))), "budget_balance_mismatch", "sum(rollout allocations) + unallocated_budget_usd does not equal request budget_usd.")
        )

    unalloc_result = {
        "structural_valid": unalloc_valid,
        "exact_match": unalloc_exact,
        "budget_balanced": budget_balanced,
        "abs_diff_usd": str(unalloc_diff) if unalloc_diff is not None else None,
    }

    # 4. decision_metrics_json
    metrics_result = _score_decision_metrics(
        ref_parsed["decision_metrics_json"],
        parsed_cand["decision_metrics_json"] or [],
        case_id=case_id,
        diagnostics=diagnostics,
    )
    if parsed_cand["decision_metrics_json"] is None:
        metrics_result["structural_valid"] = False

    # 5. creative_recommendations_json
    # [FIX-2.4 / Phase 1 Review] Pass parsed cell directly (including None) so missing/invalid
    # cells are distinguished from valid explicit `[]`.
    creative_result = _score_creative_recommendations(
        ref_parsed["creative_recommendations_json"],
        parsed_cand["creative_recommendations_json"],
        case_id=case_id,
        diagnostics=diagnostics,
    )

    # 6. comparisons_json
    comparisons_result = _score_comparisons(
        ref_parsed["comparisons_json"],
        parsed_cand["comparisons_json"],
        case_id=case_id,
        diagnostics=diagnostics,
    )

    # 7. evidence_refs_json
    evidence_result = _score_evidence_refs(
        ref_parsed["evidence_refs_json"],
        parsed_cand["evidence_refs_json"] or [],
        case_id=case_id,
        diagnostics=diagnostics,
    )
    if parsed_cand["evidence_refs_json"] is None:
        evidence_result["structural_valid"] = False

    # 8. rationale (structural check only; never grade by word count or text equality)
    raw_rationale = candidate_row.get("rationale")
    rationale_valid = isinstance(raw_rationale, str) and raw_rationale.strip() != ""
    if not rationale_valid:
        diagnostics.append(
            Diagnostic(case_id, "rationale", "$", "nonempty text explanation", raw_rationale, "empty_rationale", "Rationale is missing, non-string, or whitespace-only.")
        )
    rationale_result = {
        "structural_valid": rationale_valid,
        "rubric": evaluate_rationale_rubric(),
        "semantic_review_status": UNREVIEWED_SEMANTIC,
    }

    overall_structural_valid = (
        case_id_match
        and json_parse_valid
        and alloc_result["structural_valid"]
        and unalloc_result["structural_valid"]
        and metrics_result["structural_valid"]
        and creative_result["structural_valid"]
        and comparisons_result["structural_valid"]
        and evidence_result["structural_valid"]
        and rationale_result["structural_valid"]
    )

    return {
        "case_id": case_id,
        "structural_valid": overall_structural_valid,
        "case_id_match": case_id_match,
        "allocations": alloc_result,
        "unallocated_budget": unalloc_result,
        "decision_metrics": metrics_result,
        "creative_recommendations": creative_result,
        "comparisons": comparisons_result,
        "evidence_refs": evidence_result,
        "rationale": rationale_result,
        # [FIX-2.3 / Phase 1 Review] Guarantee every diagnostic payload is JSON-serializable
        # even when exact `Decimal` objects were decoded via `parse_float=Decimal`.
        "diagnostics": [
            {
                **asdict(d),
                "expected": _json_safe(d.expected),
                "actual": _json_safe(d.actual),
            }
            for d in diagnostics
        ],
    }


def load_candidate_csv_resilient(
    candidate_csv: Path,
) -> tuple[list[dict[str, Any]], list[Diagnostic]]:
    """Read a candidate CSV while reporting header/width issues without silently dropping rows."""
    diagnostics: list[Diagnostic] = []
    if not candidate_csv.is_file():
        raise split_mod.SampleValidationError(f"Candidate CSV not found: {candidate_csv.name}")

    with candidate_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))

    if not rows:
        raise split_mod.SampleValidationError(f"Candidate CSV {candidate_csv.name} is empty.")

    header = rows[0]
    dup_cols = sorted(c for c, n in Counter(header).items() if n > 1)
    if dup_cols:
        raise split_mod.SampleValidationError(
            f"Candidate CSV {candidate_csv.name} has duplicate header columns: {dup_cols}"
        )
    expected = list(split_mod.EXPECTED_OUTPUT_COLUMNS)
    if header != expected:
        raise split_mod.SampleValidationError(
            f"Candidate CSV {candidate_csv.name} header mismatch: expected {expected}, got {header}"
        )

    records: list[dict[str, Any]] = []
    for line_num, raw in enumerate(rows[1:], start=2):
        if len(raw) != len(header):
            cid_guess = raw[0] if raw else f"<line_{line_num}>"
            diagnostics.append(
                Diagnostic(
                    case_id=cid_guess,
                    field="csv_row",
                    nested_path=f"line:{line_num}",
                    expected=len(header),
                    actual=len(raw),
                    category="malformed_csv_row_width",
                    explanation=f"Line {line_num} has {len(raw)} fields; expected {len(header)}.",
                )
            )
            padded = (raw + [""] * len(header))[: len(header)]
            records.append(dict(zip(header, padded)))
        else:
            records.append(dict(zip(header, raw)))
    return records, diagnostics


def score_batch(
    candidate_rows: Sequence[Mapping[str, Any]],
    reference_pairs: Mapping[str, split_mod.SamplePair],
    *,
    expected_case_ids: Sequence[str],
    split_name: str = "dev",
    aggregate_only: bool | None = None,
) -> dict[str, Any]:
    """Evaluate a batch of candidate rows against expected cases in a split.

    Hold-out protection:
        When `split_name == "holdout"` and `aggregate_only` is not explicitly
        overridden, per-case details and expected reference values are withheld
        from the returned payload so routine diagnostics stay aggregate-only.
    """
    if aggregate_only is None:
        aggregate_only = split_name == "holdout"

    expected_set = set(expected_case_ids)
    batch_diagnostics: list[Diagnostic] = []

    by_id: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    empty_id_rows = 0
    for idx, row in enumerate(candidate_rows):
        cid = row.get("case_id")
        if not isinstance(cid, str) or not cid.strip():
            empty_id_rows += 1
            batch_diagnostics.append(
                Diagnostic(f"<row_{idx}>", "case_id", "$", "nonempty case_id", cid, "missing_case_id", "Candidate row has empty or missing case_id.")
            )
        else:
            by_id[cid].append(row)

    duplicate_case_ids = sorted(cid for cid, rows in by_id.items() if len(rows) > 1)
    for cid in duplicate_case_ids:
        batch_diagnostics.append(
            Diagnostic(cid, "case_id", "$", "unique case_id", len(by_id[cid]), "duplicate_case_id", f"Candidate batch contains {len(by_id[cid])} rows for {cid}.")
        )

    missing_case_ids = sorted(expected_set - set(by_id))
    unexpected_case_ids = sorted(set(by_id) - expected_set)
    for cid in missing_case_ids:
        batch_diagnostics.append(
            Diagnostic(cid, "case_id", "$", cid, None, "missing_case_id", f"Expected case {cid} is missing from candidate batch.")
        )
    for cid in unexpected_case_ids:
        batch_diagnostics.append(
            Diagnostic(cid, "case_id", "$", None, cid, "unexpected_case_id", f"Candidate case {cid} is not in split {split_name!r}.")
        )

    case_results: dict[str, dict[str, Any]] = {}
    for cid in sorted(expected_case_ids):
        ref_pair = reference_pairs[cid]
        if cid in by_id:
            res = score_case(by_id[cid][0], ref_pair)
            if cid in duplicate_case_ids:
                res["structural_valid"] = False
            case_results[cid] = res
        else:
            # Missing cases stay in the denominator by scoring an empty placeholder.
            empty_row = {col: "" for col in split_mod.EXPECTED_OUTPUT_COLUMNS}
            res = score_case(empty_row, ref_pair)
            res["missing_from_candidate"] = True
            case_results[cid] = res

    # Aggregate measures A-J across all expected cases.
    n_cases = len(expected_case_ids)
    struct_valid_cases = sum(1 for r in case_results.values() if r["structural_valid"])
    alloc_exact_cases = sum(1 for r in case_results.values() if r["allocations"]["exact_match"])
    alloc_set_exact_cases = sum(1 for r in case_results.values() if r["allocations"]["set_exact"])
    unalloc_exact_cases = sum(1 for r in case_results.values() if r["unallocated_budget"]["exact_match"])
    budget_balanced_cases = sum(1 for r in case_results.values() if r["unallocated_budget"]["budget_balanced"])
    rationale_valid_cases = sum(1 for r in case_results.values() if r["rationale"]["structural_valid"])

    # Placement micro P/R/F1 & monetary accuracy
    p_tp = sum(r["allocations"]["prf"]["tp"] for r in case_results.values())
    p_fp = sum(r["allocations"]["prf"]["fp"] for r in case_results.values())
    p_fn = sum(r["allocations"]["prf"]["fn"] for r in case_results.values())
    amt_exact = sum(r["allocations"]["amount_exact_count"] for r in case_results.values())
    amt_total = sum(r["allocations"]["amount_reference_total"] for r in case_results.values())
    total_abs_money_diff = sum(
        (Decimal(r["allocations"]["abs_monetary_diff_usd"]) for r in case_results.values()),
        Decimal("0"),
    )

    # Decision metrics micro aggregates
    m_tp = sum(r["decision_metrics"]["entry_prf"]["tp"] for r in case_results.values())
    m_fp = sum(r["decision_metrics"]["entry_prf"]["fp"] for r in case_results.values())
    m_fn = sum(r["decision_metrics"]["entry_prf"]["fn"] for r in case_results.values())
    m_ref_total = sum(r["decision_metrics"]["total_reference_entries"] for r in case_results.values())

    agg_m_counters: Counter[str] = Counter()
    agg_p_conf: Counter[str] = Counter()
    agg_s_conf: Counter[str] = Counter()
    agg_ml_conf: Counter[str] = Counter()
    for r in case_results.values():
        agg_m_counters.update(r["decision_metrics"]["counters"])
        agg_p_conf.update(r["decision_metrics"]["primary_status_confusion"])
        agg_s_conf.update(r["decision_metrics"]["secondary_status_confusion"])
        agg_ml_conf.update(r["decision_metrics"]["meets_limit_confusion"])

    def _ratio(num: int, den: int) -> float | None:
        return (num / den) if den > 0 else None

    # Evidence micro P/R/F1
    ev_tp = sum(r["evidence_refs"]["prf"]["tp"] for r in case_results.values())
    ev_fp = sum(r["evidence_refs"]["prf"]["fp"] for r in case_results.values())
    ev_fn = sum(r["evidence_refs"]["prf"]["fn"] for r in case_results.values())

    # Creative positive-only vs overall
    cr_pos_cases = [r for r in case_results.values() if r["creative_recommendations"]["ref_positive"]]
    cr_tp = sum(r["creative_recommendations"]["prf"]["tp"] for r in case_results.values())
    cr_fp = sum(r["creative_recommendations"]["prf"]["fp"] for r in case_results.values())
    cr_fn = sum(r["creative_recommendations"]["prf"]["fn"] for r in case_results.values())

    # Comparison positive-only vs overall & status accuracy
    cm_pos_cases = [r for r in case_results.values() if r["comparisons"]["ref_positive"]]
    cm_tp = sum(r["comparisons"]["prf"]["tp"] for r in case_results.values())
    cm_fp = sum(r["comparisons"]["prf"]["fp"] for r in case_results.values())
    cm_fn = sum(r["comparisons"]["prf"]["fn"] for r in case_results.values())
    cm_an_tp = sum(r["comparisons"]["analyzed_prf"]["tp"] for r in case_results.values())
    cm_an_fp = sum(r["comparisons"]["analyzed_prf"]["fp"] for r in case_results.values())
    cm_an_fn = sum(r["comparisons"]["analyzed_prf"]["fn"] for r in case_results.values())
    cm_pr_tp = sum(r["comparisons"]["proposed_prf"]["tp"] for r in case_results.values())
    cm_pr_fp = sum(r["comparisons"]["proposed_prf"]["fp"] for r in case_results.values())
    cm_pr_fn = sum(r["comparisons"]["proposed_prf"]["fn"] for r in case_results.values())
    cm_st_ok = sum(r["comparisons"]["status_correct"] for r in case_results.values())
    cm_st_tot = sum(r["comparisons"]["status_total"] for r in case_results.values())
    # [FIX-3.3 / Phase 1 Review] Aggregate comparison feasibility fields across the batch
    # so batch summaries and the strengthened identity control verify all feasibility checks.
    cm_feas_chk = sum(r["comparisons"]["feasibility_checked"] for r in case_results.values())
    cm_feas_ok = sum(r["comparisons"]["feasibility_correct"] for r in case_results.values())
    agg_cm_conf: Counter[str] = Counter()
    for r in case_results.values():
        agg_cm_conf.update(r["comparisons"]["status_confusion"])

    summary = {
        "split": split_name,
        "aggregate_only": aggregate_only,
        "batch_coverage": {
            "expected_cases": n_cases,
            "present_expected_cases": n_cases - len(missing_case_ids),
            "missing_case_ids": missing_case_ids if not aggregate_only else len(missing_case_ids),
            "unexpected_case_ids": unexpected_case_ids if not aggregate_only else len(unexpected_case_ids),
            "duplicate_case_ids": duplicate_case_ids if not aggregate_only else len(duplicate_case_ids),
            "empty_id_rows": empty_id_rows,
        },
        "measures": {
            "A_structural_validity": {
                "valid_cases": struct_valid_cases,
                "total_cases": n_cases,
                "rate": _ratio(struct_valid_cases, n_cases),
            },
            "B_allocation_exactness": {
                "exact_cases": alloc_exact_cases,
                "set_exact_cases": alloc_set_exact_cases,
                "total_cases": n_cases,
                "exact_rate": _ratio(alloc_exact_cases, n_cases),
                "placement_prf": _compute_prf(p_tp, p_fp, p_fn),
            },
            "C_monetary_accuracy": {
                "allocation_amount_exact": amt_exact,
                "allocation_amount_total": amt_total,
                "allocation_amount_rate": _ratio(amt_exact, amt_total),
                "unallocated_exact_cases": unalloc_exact_cases,
                "budget_balanced_cases": budget_balanced_cases,
                "total_cases": n_cases,
                "total_abs_allocation_diff_usd": str(total_abs_money_diff),
            },
            "D_metric_status_accuracy": {
                "primary_status": {
                    "correct": agg_m_counters["primary_status_correct"],
                    "total": m_ref_total,
                    "rate": _ratio(agg_m_counters["primary_status_correct"], m_ref_total),
                    "confusion": dict(sorted(agg_p_conf.items())),
                },
                "secondary_status": {
                    "correct": agg_m_counters["secondary_status_correct"],
                    "total": m_ref_total,
                    "rate": _ratio(agg_m_counters["secondary_status_correct"], m_ref_total),
                    "confusion": dict(sorted(agg_s_conf.items())),
                },
                "secondary_meets_limit": {
                    "correct": agg_m_counters["secondary_meets_limit_correct"],
                    "total": m_ref_total,
                    "rate": _ratio(agg_m_counters["secondary_meets_limit_correct"], m_ref_total),
                    "confusion": dict(sorted(agg_ml_conf.items())),
                },
                "comparison_status": {
                    "correct": cm_st_ok,
                    "total": cm_st_tot,
                    "rate": _ratio(cm_st_ok, cm_st_tot),
                    "confusion": dict(sorted(agg_cm_conf.items())),
                },
            },
            "E_metric_value_accuracy": {
                "entry_prf": _compute_prf(m_tp, m_fp, m_fn),
                "primary_name_rate": _ratio(agg_m_counters["primary_name_correct"], m_ref_total),
                "primary_value_rate": _ratio(agg_m_counters["primary_value_correct"], m_ref_total),
                "primary_unit_rate": _ratio(agg_m_counters["primary_unit_correct"], m_ref_total),
                "secondary_name_rate": _ratio(agg_m_counters["secondary_name_correct"], m_ref_total),
                "secondary_value_rate": _ratio(agg_m_counters["secondary_value_correct"], m_ref_total),
                "secondary_unit_rate": _ratio(agg_m_counters["secondary_unit_correct"], m_ref_total),
                "secondary_operator_rate": _ratio(agg_m_counters["secondary_operator_correct"], m_ref_total),
                "secondary_limit_rate": _ratio(agg_m_counters["secondary_limit_correct"], m_ref_total),
                "reference_extensions": {
                    "spend_usd_exact": agg_m_counters["extension_spend_usd_correct"],
                    "spend_usd_checked": agg_m_counters["extension_spend_usd_checked"],
                    "qualifying_outcomes_exact": agg_m_counters["extension_qualifying_outcomes_correct"],
                    "qualifying_outcomes_checked": agg_m_counters["extension_qualifying_outcomes_checked"],
                    "numerator_exact": agg_m_counters["extension_numerator_correct"],
                    "numerator_checked": agg_m_counters["extension_numerator_checked"],
                    "denominator_exact": agg_m_counters["extension_denominator_correct"],
                    "denominator_checked": agg_m_counters["extension_denominator_checked"],
                },
            },
            "F_evidence_id_matching": {
                "micro_prf": _compute_prf(ev_tp, ev_fp, ev_fn),
                "dataset_existence": UNVERIFIED_PHASE1,
                "cutoff_compliance": UNVERIFIED_PHASE1,
                "semantic_support": UNVERIFIED_PHASE1,
            },
            "G_comparison_coverage": {
                "positive_reference_cases": len(cm_pos_cases),
                "positive_presence_matched": sum(
                    1 for r in cm_pos_cases if r["comparisons"]["cand_positive"]
                ),
                "overall_prf": _compute_prf(cm_tp, cm_fp, cm_fn),
                "analyzed_prf": _compute_prf(cm_an_tp, cm_an_fp, cm_an_fn),
                "proposed_prf": _compute_prf(cm_pr_tp, cm_pr_fp, cm_pr_fn),
                "feasibility_checked": cm_feas_chk,
                "feasibility_correct": cm_feas_ok,
                "feasibility_rate": _ratio(cm_feas_ok, cm_feas_chk),
            },
            "H_creative_recommendation_coverage": {
                "positive_reference_cases": len(cr_pos_cases),
                "positive_presence_matched": sum(
                    1 for r in cr_pos_cases if r["creative_recommendations"]["cand_positive"]
                ),
                "overall_prf": _compute_prf(cr_tp, cr_fp, cr_fn),
            },
            "I_explanation_completeness": {
                "nonempty_cases": rationale_valid_cases,
                "total_cases": n_cases,
                "rate": _ratio(rationale_valid_cases, n_cases),
            },
            "J_semantic_review_status": {
                "rationale_review": UNREVIEWED_SEMANTIC,
                "creative_review": UNREVIEWED_SEMANTIC,
                "comparison_causal_review": UNREVIEWED_SEMANTIC,
                "evidence_claim_support": UNVERIFIED_PHASE1,
            },
        },
        "batch_diagnostics_count": len(batch_diagnostics),
    }

    if not aggregate_only:
        summary["batch_diagnostics"] = [
            {
                **asdict(d),
                "expected": _json_safe(d.expected),
                "actual": _json_safe(d.actual),
            }
            for d in batch_diagnostics
        ]
        summary["cases"] = case_results
    return summary


def _make_candidate_copy(pair: split_mod.SamplePair) -> dict[str, str]:
    """Create an isolated in-memory mutable copy of a reference output row."""
    return copy.deepcopy(dict(pair.worked_output))


def run_self_test(
    dataset_dir: Path,
    manifest_path: Path,
    *,
    split_name: str = "dev",
    seed: int = split_mod.DEFAULT_SEED,
) -> tuple[bool, dict[str, Any]]:
    """Run Phase 1 Job D positive controls and four controlled corruption tests.

    Selects suitable development examples programmatically from the frozen
    split (never hardcoding case IDs or expected answers) and executes normal
    scoring logic on isolated deep copies in memory.
    """
    requests_csv = dataset_dir / "sample_marketing_requests.csv"
    worked_output_csv = dataset_dir / "sample_output.csv"
    template_output_csv = dataset_dir / "output.csv"

    manifest, manifest_sha = split_mod.verify_split_manifest(
        manifest_path,
        requests_csv,
        worked_output_csv,
        template_output_csv,
        seed=seed,
    )
    samples = split_mod.load_validated_samples(
        requests_csv, worked_output_csv, template_output_csv
    )

    if split_name == "dev":
        target_ids = list(manifest["development_case_ids"])
    elif split_name == "holdout":
        target_ids = list(manifest["holdout_case_ids"])
    else:
        raise ValueError(f"Unsupported split_name {split_name!r}; expected 'dev' or 'holdout'.")

    # Programmatic example selection for mutations and controls.
    dev_pairs = [samples[cid] for cid in target_ids]
    multi_item_pair = next(
        p
        for p in dev_pairs
        if len(p.parsed_json["allocations_json"]) >= 2
        and len(p.parsed_json["decision_metrics_json"]) >= 2
        and len(p.parsed_json["evidence_refs_json"]) >= 2
    )
    alloc_pair = next(
        p
        for p in dev_pairs
        if len(p.parsed_json["allocations_json"]) >= 1
        and Decimal(str(p.parsed_json["allocations_json"][0]["allocation_usd"])) >= Decimal("1")
    )

    results: dict[str, dict[str, Any]] = {}

    # CONTROL 1 — IDENTITY (all dev rows vs isolated deep copies of themselves)
    identity_rows = [_make_candidate_copy(samples[cid]) for cid in target_ids]
    identity_report = score_batch(
        identity_rows, samples, expected_case_ids=target_ids, split_name=split_name
    )
    m = identity_report["measures"]

    # [FIX-3.4 / Phase 1 Review] Strengthened identity control: verify ALL applicable
    # exact-reference measures (including primary/secondary values, secondary limits,
    # comparison/creative coverage, and feasibility fields) while respecting N/A when
    # positive support is zero and keeping semantic review strictly unreviewed.
    def _prf_perfect_or_na(prf_obj: Mapping[str, Any]) -> bool:
        if prf_obj["positive_support"] == 0:
            return prf_obj["f1"] is None and prf_obj["both_empty"] is True
        return prf_obj["f1"] == 1.0

    def _rate_perfect_or_na(rate: float | None, total: int) -> bool:
        return (rate is None) if total == 0 else (rate == 1.0)

    c1_pass = (
        m["A_structural_validity"]["rate"] == 1.0
        and m["B_allocation_exactness"]["exact_rate"] == 1.0
        and m["B_allocation_exactness"]["set_exact_cases"] == len(target_ids)
        and _prf_perfect_or_na(m["B_allocation_exactness"]["placement_prf"])
        and _rate_perfect_or_na(
            m["C_monetary_accuracy"]["allocation_amount_rate"],
            m["C_monetary_accuracy"]["allocation_amount_total"],
        )
        and m["C_monetary_accuracy"]["unallocated_exact_cases"] == len(target_ids)
        and m["C_monetary_accuracy"]["budget_balanced_cases"] == len(target_ids)
        and m["C_monetary_accuracy"]["total_abs_allocation_diff_usd"] == "0"
        and m["D_metric_status_accuracy"]["primary_status"]["rate"] == 1.0
        and m["D_metric_status_accuracy"]["secondary_status"]["rate"] == 1.0
        and m["D_metric_status_accuracy"]["secondary_meets_limit"]["rate"] == 1.0
        and _rate_perfect_or_na(
            m["D_metric_status_accuracy"]["comparison_status"]["rate"],
            m["D_metric_status_accuracy"]["comparison_status"]["total"],
        )
        and _prf_perfect_or_na(m["E_metric_value_accuracy"]["entry_prf"])
        and m["E_metric_value_accuracy"]["primary_name_rate"] == 1.0
        and m["E_metric_value_accuracy"]["primary_value_rate"] == 1.0
        and m["E_metric_value_accuracy"]["primary_unit_rate"] == 1.0
        and m["E_metric_value_accuracy"]["secondary_name_rate"] == 1.0
        and m["E_metric_value_accuracy"]["secondary_value_rate"] == 1.0
        and m["E_metric_value_accuracy"]["secondary_unit_rate"] == 1.0
        and m["E_metric_value_accuracy"]["secondary_operator_rate"] == 1.0
        and m["E_metric_value_accuracy"]["secondary_limit_rate"] == 1.0
        and m["F_evidence_id_matching"]["micro_prf"]["f1"] == 1.0
        and m["G_comparison_coverage"]["positive_presence_matched"]
        == m["G_comparison_coverage"]["positive_reference_cases"]
        and _prf_perfect_or_na(m["G_comparison_coverage"]["overall_prf"])
        and _prf_perfect_or_na(m["G_comparison_coverage"]["analyzed_prf"])
        and _prf_perfect_or_na(m["G_comparison_coverage"]["proposed_prf"])
        and _rate_perfect_or_na(
            m["G_comparison_coverage"]["feasibility_rate"],
            m["G_comparison_coverage"]["feasibility_checked"],
        )
        and m["H_creative_recommendation_coverage"]["positive_presence_matched"]
        == m["H_creative_recommendation_coverage"]["positive_reference_cases"]
        and _prf_perfect_or_na(m["H_creative_recommendation_coverage"]["overall_prf"])
        and m["I_explanation_completeness"]["rate"] == 1.0
        and m["J_semantic_review_status"]["rationale_review"] == UNREVIEWED_SEMANTIC
        and m["J_semantic_review_status"]["creative_review"] == UNREVIEWED_SEMANTIC
        and m["J_semantic_review_status"]["comparison_causal_review"] == UNREVIEWED_SEMANTIC
        and m["J_semantic_review_status"]["evidence_claim_support"] == UNVERIFIED_PHASE1
    )
    results["control_1_identity"] = {
        "label": "SCORER IDENTITY CONTROL (NOT MODEL ACCURACY)",
        "passed": c1_pass,
        "cases_checked": len(target_ids),
        "structural_valid_rate": m["A_structural_validity"]["rate"],
        "allocation_exact_rate": m["B_allocation_exactness"]["exact_rate"],
        "primary_value_rate": m["E_metric_value_accuracy"]["primary_value_rate"],
        "secondary_limit_rate": m["E_metric_value_accuracy"]["secondary_limit_rate"],
        "comparison_f1": m["G_comparison_coverage"]["overall_prf"]["f1"],
        "comparison_feasibility_rate": m["G_comparison_coverage"]["feasibility_rate"],
        "creative_f1": m["H_creative_recommendation_coverage"]["overall_prf"]["f1"],
        "evidence_f1": m["F_evidence_id_matching"]["micro_prf"]["f1"],
        "semantic_status": m["J_semantic_review_status"]["rationale_review"],
    }

    # CONTROL 2 — ORDER INVARIANCE (reverse order-insensitive arrays on multi-item case)
    reordered = _make_candidate_copy(multi_item_pair)
    for col in ("allocations_json", "decision_metrics_json", "evidence_refs_json", "comparisons_json"):
        arr = json.loads(reordered[col])
        arr.reverse()
        reordered[col] = json.dumps(arr, separators=(",", ":"))
    base_single = score_case(_make_candidate_copy(multi_item_pair), multi_item_pair)
    reord_single = score_case(reordered, multi_item_pair)
    c2_pass = (
        reord_single["structural_valid"] is True
        and reord_single["allocations"]["exact_match"] == base_single["allocations"]["exact_match"]
        and reord_single["decision_metrics"]["counters"] == base_single["decision_metrics"]["counters"]
        and reord_single["evidence_refs"]["prf"] == base_single["evidence_refs"]["prf"]
        and reord_single["comparisons"]["prf"] == base_single["comparisons"]["prf"]
        and len(reord_single["diagnostics"]) == 0
    )
    results["control_2_order_invariance"] = {
        "passed": c2_pass,
        "target_case_id": multi_item_pair.case_id,
        "diagnostics_count": len(reord_single["diagnostics"]),
    }

    # CONTROL 3 — PARAPHRASE (independent synthetic paraphrase must not fail structural check)
    paraphrased = _make_candidate_copy(multi_item_pair)
    paraphrased["rationale"] = (
        "Synthetic paraphrase for scorer control: allocate remaining funds to eligible "
        "placements that satisfy the secondary guardrail and hold back constrained spend."
    )
    para_single = score_case(paraphrased, multi_item_pair)
    c3_pass = (
        para_single["rationale"]["structural_valid"] is True
        and para_single["rationale"]["semantic_review_status"] == UNREVIEWED_SEMANTIC
        and len(para_single["diagnostics"]) == 0
    )
    results["control_3_paraphrase"] = {
        "passed": c3_pass,
        "target_case_id": multi_item_pair.case_id,
        "rationale_structural_valid": para_single["rationale"]["structural_valid"],
        "semantic_review_status": para_single["rationale"]["semantic_review_status"],
    }

    # NEGATIVE TEST 1 — STATUS CORRUPTION (valid status -> another syntactically valid status)
    bad_status = _make_candidate_copy(multi_item_pair)
    dm_list = json.loads(bad_status["decision_metrics_json"])
    orig_status = dm_list[0]["primary"]["status"]
    alt_status = "pending" if orig_status != "pending" else "confirmed"
    dm_list[0]["primary"]["status"] = alt_status
    bad_status["decision_metrics_json"] = json.dumps(dm_list, separators=(",", ":"))
    n1_res = score_case(bad_status, multi_item_pair)
    n1_cats = {d["category"] for d in n1_res["diagnostics"]}
    n1_pass = (
        n1_res["structural_valid"] is True
        and "primary_status_mismatch" in n1_cats
        and n1_res["decision_metrics"]["counters"]["primary_status_correct"]
        == n1_res["decision_metrics"]["total_reference_entries"] - 1
    )
    results["negative_1_status_corruption"] = {
        "passed": n1_pass,
        "target_case_id": multi_item_pair.case_id,
        "mutation": f"primary.status: {orig_status} -> {alt_status}",
        "structural_valid": n1_res["structural_valid"],
        "diagnostic_categories": sorted(n1_cats),
    }

    # NEGATIVE TEST 2 — ALLOCATION CORRUPTION ($0.01 transfer preserving budget balance)
    bad_alloc = _make_candidate_copy(alloc_pair)
    al_list = json.loads(bad_alloc["allocations_json"])
    orig_amt = Decimal(str(al_list[0]["allocation_usd"]))
    orig_unalloc = Decimal(bad_alloc["unallocated_budget_usd"].strip())
    al_list[0]["allocation_usd"] = float(orig_amt - Decimal("0.01"))
    bad_alloc["allocations_json"] = json.dumps(al_list, separators=(",", ":"))
    bad_alloc["unallocated_budget_usd"] = str(orig_unalloc + Decimal("0.01"))
    n2_res = score_case(bad_alloc, alloc_pair)
    n2_cats = {d["category"] for d in n2_res["diagnostics"]}
    n2_pass = (
        n2_res["unallocated_budget"]["budget_balanced"] is True
        and n2_res["allocations"]["exact_match"] is False
        and n2_res["allocations"]["abs_monetary_diff_usd"] == "0.01"
        and "allocation_amount_mismatch" in n2_cats
        and "unallocated_budget_mismatch" in n2_cats
    )
    results["negative_2_allocation_corruption"] = {
        "passed": n2_pass,
        "target_case_id": alloc_pair.case_id,
        "mutation": "transferred $0.01 from allocation[0] to unallocated_budget_usd",
        "budget_balanced": n2_res["unallocated_budget"]["budget_balanced"],
        "allocation_exact_match": n2_res["allocations"]["exact_match"],
        "abs_monetary_diff_usd": n2_res["allocations"]["abs_monetary_diff_usd"],
        "diagnostic_categories": sorted(n2_cats),
    }

    # NEGATIVE TEST 3 — EVIDENCE CORRUPTION (replace 1 source_id with synthetic unknown ID)
    bad_ev = _make_candidate_copy(multi_item_pair)
    ev_list = json.loads(bad_ev["evidence_refs_json"])
    replaced_id = ev_list[0]["source_id"]
    synthetic_id = "synthetic-unknown-ref_999999"
    ev_list[0]["source_id"] = synthetic_id
    bad_ev["evidence_refs_json"] = json.dumps(ev_list, separators=(",", ":"))
    n3_res = score_case(bad_ev, multi_item_pair)
    n3_cats = {d["category"] for d in n3_res["diagnostics"]}
    n3_pass = (
        replaced_id in n3_res["evidence_refs"]["missing_ids"]
        and synthetic_id in n3_res["evidence_refs"]["additional_ids"]
        and "missing_evidence_ids" in n3_cats
        and "additional_evidence_ids" in n3_cats
        and n3_res["evidence_refs"]["verification_boundaries"]["exists_in_dataset"]
        == UNVERIFIED_PHASE1
    )
    results["negative_3_evidence_corruption"] = {
        "passed": n3_pass,
        "target_case_id": multi_item_pair.case_id,
        "mutation": f"source_id: {replaced_id} -> {synthetic_id}",
        "missing_ids": n3_res["evidence_refs"]["missing_ids"],
        "additional_ids": n3_res["evidence_refs"]["additional_ids"],
        "exists_in_dataset_status": n3_res["evidence_refs"]["verification_boundaries"]["exists_in_dataset"],
    }

    # NEGATIVE TEST 4 — EXPLANATION CORRUPTION (replace rationale with whitespace)
    bad_rat = _make_candidate_copy(multi_item_pair)
    bad_rat["rationale"] = "   \t\n  "
    n4_res = score_case(bad_rat, multi_item_pair)
    n4_cats = {d["category"] for d in n4_res["diagnostics"]}
    n4_pass = (
        n4_res["rationale"]["structural_valid"] is False
        and n4_res["structural_valid"] is False
        and "empty_rationale" in n4_cats
    )
    results["negative_4_explanation_corruption"] = {
        "passed": n4_pass,
        "target_case_id": multi_item_pair.case_id,
        "mutation": "rationale -> whitespace",
        "rationale_structural_valid": n4_res["rationale"]["structural_valid"],
        "diagnostic_categories": sorted(n4_cats),
    }

    all_passed = all(entry["passed"] for entry in results.values())
    payload = {
        "mode": "scorer_self_test",
        "split": split_name,
        "manifest_sha256": manifest_sha,
        "api_calls": 0,
        "estimated_cost_usd": 0,
        "all_passed": all_passed,
        "controls_and_corruptions": results,
    }
    return all_passed, payload


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline Phase 1 field-level scorer and self-test runner."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--self-test",
        action="store_true",
        help="Run scorer positive controls and 4 controlled corruption tests in memory.",
    )
    mode.add_argument(
        "--candidate",
        type=Path,
        help="Score a candidate CSV file against the frozen split references.",
    )
    parser.add_argument(
        "--split",
        choices=("dev", "holdout"),
        default="dev",
        help="Evaluation split from code/evaluation/split.json (default: dev).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=split_mod.DEFAULT_SEED,
        help=f"Seed expected by split.json verification (default: {split_mod.DEFAULT_SEED}).",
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
        help="Optional override for split.json path.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for scorer self-tests and offline batch scoring."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    repo_root = split_mod.resolve_repo_root()
    dataset_dir = args.dataset_dir if args.dataset_dir is not None else (repo_root / "dataset")
    manifest_path = (
        args.manifest
        if args.manifest is not None
        else (repo_root / "code" / "evaluation" / "split.json")
    )

    try:
        if args.self_test:
            ok, payload = run_self_test(
                dataset_dir, manifest_path, split_name=args.split, seed=args.seed
            )
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0 if ok else 1

        manifest, _ = split_mod.verify_split_manifest(
            manifest_path,
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
            seed=args.seed,
        )
        samples = split_mod.load_validated_samples(
            dataset_dir / "sample_marketing_requests.csv",
            dataset_dir / "sample_output.csv",
            dataset_dir / "output.csv",
        )
        expected_ids = (
            manifest["development_case_ids"]
            if args.split == "dev"
            else manifest["holdout_case_ids"]
        )
        cand_rows, read_diags = load_candidate_csv_resilient(args.candidate)
        report = score_batch(
            cand_rows,
            samples,
            expected_case_ids=expected_ids,
            split_name=args.split,
        )
        report["csv_read_diagnostics_count"] = len(read_diags)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except (split_mod.SampleValidationError, split_mod.SplitFreezeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
