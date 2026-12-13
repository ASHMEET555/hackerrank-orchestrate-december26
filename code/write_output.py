"""Atomic canonical-order CSV output writer for Phase 6 (`write_output.py`).

Important invariants:
    - Enforces the exact 8-column header order from `dataset/output_json.md`.
    - Enforces exact 1-to-1 unique coverage matching `expected_case_ids` in
      canonical input order (no duplicate rows, no missing cases, no extras).
    - Validates every JSON cell before publishing; never leaves a half-written
      file (writes to a sibling temp file, fsyncs, and atomically `os.replace`s).
"""

from __future__ import annotations

import csv
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent.render import OUTPUT_COLUMNS


class OutputWriteError(ValueError):
    """Raised when candidate rows fail header, coverage, or JSON checks before publish."""


def _verify_json_array_of_objects(raw: str, *, case_id: str, col: str) -> None:
    def _reject_const(tok: str) -> Any:
        raise ValueError(f"non-finite JSON constant {tok!r}")

    try:
        parsed = json.loads(raw, parse_float=Decimal, parse_constant=_reject_const)
    except Exception as exc:
        raise OutputWriteError(f"case={case_id} {col}: invalid JSON ({exc}).") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, dict) for x in parsed):
        raise OutputWriteError(f"case={case_id} {col}: must be JSON array of objects.")


def write_output_csv(
    output_path: Path,
    rows_by_case_id: Mapping[str, Mapping[str, str]],
    expected_case_ids: Sequence[str],
) -> Path:
    """Atomically publish a validated 8-column CSV in exact `expected_case_ids` order."""
    if len(set(expected_case_ids)) != len(expected_case_ids):
        raise OutputWriteError("expected_case_ids contains duplicate case IDs.")

    missing = [cid for cid in expected_case_ids if cid not in rows_by_case_id]
    extra = [cid for cid in rows_by_case_id if cid not in set(expected_case_ids)]
    if missing:
        raise OutputWriteError(f"Missing rows for {len(missing)} case(s): {missing[:5]}")
    if extra:
        raise OutputWriteError(f"Unexpected extra rows for {len(extra)} case(s): {extra[:5]}")

    ordered_rows: list[dict[str, str]] = []
    json_cols = (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    )
    for cid in expected_case_ids:
        row = rows_by_case_id[cid]
        if row.get("case_id") != cid:
            raise OutputWriteError(f"Row key {cid!r} disagrees with row['case_id']={row.get('case_id')!r}.")
        for col in OUTPUT_COLUMNS:
            if col not in row or not isinstance(row[col], str):
                raise OutputWriteError(f"case={cid}: missing or non-string column {col!r}.")
        for jcol in json_cols:
            _verify_json_array_of_objects(row[jcol], case_id=cid, col=jcol)
        ordered_rows.append({col: row[col] for col in OUTPUT_COLUMNS})

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_out_", suffix=".csv", dir=str(output_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(OUTPUT_COLUMNS), lineterminator="\n")
            writer.writeheader()
            for r in ordered_rows:
                writer.writerow(r)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, output_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return output_path
