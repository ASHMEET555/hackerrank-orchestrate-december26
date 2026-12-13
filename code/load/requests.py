"""Readers and validators for marketing request CSVs and campaign briefs.

Purpose:
    Load `marketing_requests.csv`, `sample_marketing_requests.csv`, and
    `campaign_briefs/*.md` without touching `sample_output.csv`, Phase 1 split
    artifacts, or Phase 0 reports.

Outputs:
    Typed dictionaries of `RequestRecord` (keyed by `case_id`) and `BriefRecord`
    (keyed by `campaign_id`).

Important invariants:
    - Exact `Decimal` parsing for numeric fields; measured `0` stays `Decimal("0")`
      while blank optional fields (`outcome_value_usd`, `incentive_cost_usd`) stay `None`.
    - Strict ISO-8601 `YYYY-MM-DD` date parsing with zero silent coercions.
    - Unique `case_id` across BOTH scored and sample request files.
    - Every campaign brief must contain exactly one unambiguous `campaign_id`
      and no duplicate brief may claim the same `campaign_id`.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .models import BriefRecord, EvidenceLoadError, RequestRecord

EXPECTED_REQUEST_HEADER: tuple[str, ...] = (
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

VALID_SECONDARY_OPERATORS: frozenset[str] = frozenset({"<=", ">="})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CAMPAIGN_ID_RE = re.compile(r"\bcampaign_\d+\b")


def parse_iso_date(raw: object, *, context: str) -> date:
    """Parse a strict ISO-8601 calendar date (`YYYY-MM-DD`), rejecting malformed strings."""
    if not isinstance(raw, str):
        raise EvidenceLoadError(f"{context}: expected ISO date string, got {type(raw).__name__}.")
    cleaned = raw.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise EvidenceLoadError(f"{context}: malformed ISO date {raw!r} (expected YYYY-MM-DD).")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise EvidenceLoadError(f"{context}: invalid calendar date {raw!r} ({exc}).") from exc


def parse_optional_iso_date(raw: object, *, context: str) -> date | None:
    """Parse an optional ISO date (`None` or empty string -> `None`)."""
    if raw is None:
        return None
    if isinstance(raw, str) and raw.strip() == "":
        return None
    return parse_iso_date(raw, context=context)


def parse_strict_decimal(
    raw: object,
    *,
    context: str,
    allow_empty: bool = False,
) -> Decimal | None:
    """Parse an exact finite `Decimal` without binary-float coercion.

    Preserves measured zero (`"0"` -> `Decimal("0")`) while returning `None`
    only when `allow_empty=True` and the field is absent/blank.
    """
    if raw is None:
        if allow_empty:
            return None
        raise EvidenceLoadError(f"{context}: missing required numeric value.")
    if isinstance(raw, bool):
        raise EvidenceLoadError(f"{context}: boolean {raw!r} is not a valid numeric value.")
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned == "":
            if allow_empty:
                return None
            raise EvidenceLoadError(f"{context}: empty required numeric value.")
        text = cleaned
    elif isinstance(raw, (int, float, Decimal)):
        text = str(raw)
    else:
        raise EvidenceLoadError(f"{context}: unsupported numeric type {type(raw).__name__}.")

    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise EvidenceLoadError(f"{context}: invalid numeric value {raw!r}.") from exc
    if not dec.is_finite():
        raise EvidenceLoadError(f"{context}: non-finite numeric value {raw!r} is not allowed.")
    return dec


def _read_request_csv(
    csv_path: Path,
    *,
    origin: str,
    seen_ids: dict[str, str],
) -> list[RequestRecord]:
    """Read and validate one request CSV (`scored` or `sample`) using `csv.reader`."""
    if not csv_path.is_file():
        raise EvidenceLoadError(f"Required request CSV not found: {csv_path.name}")

    # Bug fix (Phase 2 Step 2): csv.reader defaults to strict=False, which silently
    # accepted malformed CSV rows such as an unclosed quote in the final field.
    # Fix: enable strict=True and report csv.Error with exact file name and line_num.
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        try:
            rows = list(reader)
        except csv.Error as exc:
            raise EvidenceLoadError(
                f"{csv_path.name} line {reader.line_num}: malformed CSV ({exc})."
            ) from exc

    if not rows:
        raise EvidenceLoadError(f"{csv_path.name}: file is empty (missing header).")

    header = rows[0]
    dup_cols = sorted(col for col, cnt in Counter(header).items() if cnt > 1)
    if dup_cols:
        raise EvidenceLoadError(f"{csv_path.name}: duplicate header columns {dup_cols}.")
    if tuple(header) != EXPECTED_REQUEST_HEADER:
        raise EvidenceLoadError(
            f"{csv_path.name}: header mismatch; expected {list(EXPECTED_REQUEST_HEADER)}, got {header}."
        )

    records: list[RequestRecord] = []
    for line_num, raw_row in enumerate(rows[1:], start=2):
        if len(raw_row) != len(header):
            raise EvidenceLoadError(
                f"{csv_path.name} line {line_num}: expected {len(header)} fields, got {len(raw_row)}."
            )
        row = dict(zip(header, raw_row))
        ctx_prefix = f"{csv_path.name} line {line_num}"

        case_id = row["case_id"]
        if not case_id or case_id != case_id.strip():
            raise EvidenceLoadError(f"{ctx_prefix}: empty or whitespace-padded case_id {case_id!r}.")
        if case_id in seen_ids:
            raise EvidenceLoadError(
                f"{ctx_prefix}: duplicate case_id {case_id!r} (already seen in {seen_ids[case_id]})."
            )
        seen_ids[case_id] = f"{csv_path.name}:{line_num}"

        campaign_id = row["campaign_id"]
        if not campaign_id or campaign_id != campaign_id.strip():
            raise EvidenceLoadError(f"{ctx_prefix} ({case_id}): empty or malformed campaign_id.")

        question = row["question"]
        if not question.strip():
            raise EvidenceLoadError(f"{ctx_prefix} ({case_id}): empty question text.")

        as_of = parse_iso_date(row["as_of"], context=f"{ctx_prefix} ({case_id}).as_of")
        deadline = parse_iso_date(
            row["decision_deadline"], context=f"{ctx_prefix} ({case_id}).decision_deadline"
        )
        budget = parse_strict_decimal(
            row["budget_usd"], context=f"{ctx_prefix} ({case_id}).budget_usd", allow_empty=False
        )
        assert budget is not None
        if budget < Decimal("0"):
            raise EvidenceLoadError(f"{ctx_prefix} ({case_id}): negative budget_usd {budget}.")

        objective = row["objective"].strip()
        success_event = row["success_event"].strip()
        secondary_metric = row["secondary_metric"].strip()
        secondary_op = row["secondary_operator"].strip()
        if not objective or not success_event or not secondary_metric:
            raise EvidenceLoadError(
                f"{ctx_prefix} ({case_id}): objective, success_event, and secondary_metric must be nonempty."
            )
        if secondary_op not in VALID_SECONDARY_OPERATORS:
            raise EvidenceLoadError(
                f"{ctx_prefix} ({case_id}): unsupported secondary_operator {secondary_op!r}."
            )

        outcome_value = parse_strict_decimal(
            row["outcome_value_usd"],
            context=f"{ctx_prefix} ({case_id}).outcome_value_usd",
            allow_empty=True,
        )
        incentive_cost = parse_strict_decimal(
            row["incentive_cost_usd"],
            context=f"{ctx_prefix} ({case_id}).incentive_cost_usd",
            allow_empty=True,
        )
        sec_limit = parse_strict_decimal(
            row["secondary_limit_pct"],
            context=f"{ctx_prefix} ({case_id}).secondary_limit_pct",
            allow_empty=False,
        )
        assert sec_limit is not None

        records.append(
            RequestRecord(
                case_id=case_id,
                campaign_id=campaign_id,
                origin=origin,
                source_file=csv_path.name,
                row_number=line_num,
                question=question,
                as_of=as_of,
                decision_deadline=deadline,
                budget_usd=budget,
                objective=objective,
                success_event=success_event,
                outcome_value_usd=outcome_value,
                incentive_cost_usd=incentive_cost,
                secondary_metric=secondary_metric,
                secondary_operator=secondary_op,
                secondary_limit_pct=sec_limit,
                raw_fields=tuple((k, row[k]) for k in EXPECTED_REQUEST_HEADER),
            )
        )
    return records


def load_requests(dataset_dir: Path) -> dict[str, RequestRecord]:
    """Load and cross-validate all scored and sample requests from `dataset_dir`.

    Guarantees uniqueness of `case_id` across both CSVs and never reads
    `sample_output.csv` or any Phase 1 evaluation artifact.
    """
    seen_ids: dict[str, str] = {}
    all_records: list[RequestRecord] = []
    for filename, origin in (
        ("marketing_requests.csv", "scored"),
        ("sample_marketing_requests.csv", "sample"),
    ):
        all_records.extend(_read_request_csv(dataset_dir / filename, origin=origin, seen_ids=seen_ids))

    if not all_records:
        raise EvidenceLoadError("No marketing requests loaded from dataset directory.")
    return {rec.case_id: rec for rec in sorted(all_records, key=lambda r: r.case_id)}


def load_briefs(dataset_dir: Path) -> dict[str, BriefRecord]:
    """Load and index `campaign_briefs/*.md` by the campaign ID inside each brief.

    Rejects missing `campaign_briefs/` directory, briefs with zero or multiple
    distinct `campaign_id` tokens, and duplicate briefs claiming the same ID.
    """
    briefs_dir = dataset_dir / "campaign_briefs"
    if not briefs_dir.is_dir():
        raise EvidenceLoadError(f"Required campaign_briefs/ directory not found in {dataset_dir}.")

    md_files = sorted(p for p in briefs_dir.iterdir() if p.is_file() and p.suffix.lower() == ".md")
    if not md_files:
        raise EvidenceLoadError("campaign_briefs/ contains zero Markdown files.")

    briefs: dict[str, BriefRecord] = {}
    for brief_path in md_files:
        text = brief_path.read_text(encoding="utf-8")
        found_ids = sorted(set(_CAMPAIGN_ID_RE.findall(text)))
        rel_path = brief_path.relative_to(dataset_dir).as_posix()
        if len(found_ids) == 0:
            raise EvidenceLoadError(f"Brief {rel_path}: no campaign_id found in document.")
        if len(found_ids) > 1:
            raise EvidenceLoadError(
                f"Brief {rel_path}: ambiguous multiple campaign_ids found: {found_ids}."
            )
        cid = found_ids[0]
        if cid in briefs:
            raise EvidenceLoadError(
                f"Duplicate campaign brief for {cid}: {briefs[cid].relative_path} and {rel_path}."
            )
        first_nonempty = next((line.strip() for line in text.splitlines() if line.strip()), "")
        title = first_nonempty.lstrip("#").strip()
        briefs[cid] = BriefRecord(
            campaign_id=cid,
            relative_path=rel_path,
            title=title,
            text=text,
        )

    return dict(sorted(briefs.items()))
