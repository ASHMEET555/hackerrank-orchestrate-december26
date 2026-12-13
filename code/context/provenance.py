"""Case-scoped source provenance records and resolution index.

Purpose:
    Maintain exact lineage from every visible fact in a `CaseEvidence` view
    back to its dataset-relative source file, table/document, primary key,
    parent links, and calendar dates, while enforcing strict case scoping.

Important invariants:
    - Only visible records belonging to the active case (plus campaign-matched,
      cutoff-filtered peer records) are indexed.
    - Foreign client IDs, post-cutoff records, and unknown IDs raise
      `ProvenanceResolutionError` even if they exist in the global store.
    - Internal lookup keys (`lookup_key`) remain distinct from published
      `source_id`s so multi-assignment comparisons (`ab-test_01`) and shared
      media files referenced by multiple ads preserve every authorized link.
    - Provenance index membership alone proves availability within the case;
      it never proves that a downstream claim or rationale is truthful.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Iterable

from load.models import ProvenanceResolutionError


@dataclass(frozen=True)
class ProvenanceRecord:
    """Exact lineage metadata for one authorized visible source within a case."""

    source_id: str
    lookup_key: str
    category: str
    dataset_file: str
    table_or_doc: str
    primary_key: tuple[str, ...]
    parent_links: tuple[tuple[str, str], ...]
    delivery_date: date | None = None
    reported_on: date | None = None
    effective_on: date | None = None
    metadata: tuple[tuple[str, str], ...] = ()


class CaseProvenanceIndex:
    """Immutable case-local source resolver.

    Rejects foreign client records, hidden post-cutoff records, and unknown IDs.
    Supports optional category filtering so callers can verify both identity
    and evidence category.
    """

    def __init__(self, case_id: str, records: Iterable[ProvenanceRecord]) -> None:
        self._case_id = case_id
        by_source: dict[str, list[ProvenanceRecord]] = defaultdict(list)
        by_lookup: dict[str, ProvenanceRecord] = {}

        ordered = sorted(records, key=lambda r: (r.category, r.source_id, r.lookup_key))
        for rec in ordered:
            if rec.lookup_key in by_lookup:
                raise ValueError(
                    f"CaseProvenanceIndex ({case_id}): duplicate internal lookup_key {rec.lookup_key!r}."
                )
            by_lookup[rec.lookup_key] = rec
            by_source[rec.source_id].append(rec)

        self._records: tuple[ProvenanceRecord, ...] = tuple(ordered)
        self._by_source: dict[str, tuple[ProvenanceRecord, ...]] = {
            k: tuple(v) for k, v in sorted(by_source.items())
        }
        self._by_lookup: dict[str, ProvenanceRecord] = dict(sorted(by_lookup.items()))

    @property
    def case_id(self) -> str:
        return self._case_id

    @property
    def records(self) -> tuple[ProvenanceRecord, ...]:
        return self._records

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(self._by_source.keys())

    def contains(self, source_id: str, *, category: str | None = None) -> bool:
        """Return True iff `source_id` is visible in this case (and matches `category` if given)."""
        entries = self._by_source.get(source_id)
        if not entries:
            return False
        if category is None:
            return True
        return any(e.category == category for e in entries)

    def resolve(
        self,
        source_id: str,
        *,
        category: str | None = None,
    ) -> tuple[ProvenanceRecord, ...]:
        """Resolve an authorized published `source_id` within the active case.

        Raises `ProvenanceResolutionError` when `source_id` is absent, foreign,
        hidden after `as_of`, or present only under a different category.
        """
        entries = self._by_source.get(source_id)
        if not entries:
            raise ProvenanceResolutionError(
                f"Source ID {source_id!r} is not accessible in case {self._case_id!r} "
                "(unknown, foreign client record, or excluded after as_of cutoff)."
            )
        if category is not None:
            filtered = tuple(e for e in entries if e.category == category)
            if not filtered:
                actual_cats = sorted({e.category for e in entries})
                raise ProvenanceResolutionError(
                    f"Source ID {source_id!r} in case {self._case_id!r} exists under "
                    f"category {actual_cats}, not requested category {category!r}."
                )
            return filtered
        return entries

    def resolve_lookup_key(self, lookup_key: str) -> ProvenanceRecord:
        """Resolve one exact internal record key (e.g., a specific comparison arm or card)."""
        rec = self._by_lookup.get(lookup_key)
        if rec is None:
            raise ProvenanceResolutionError(
                f"Internal lookup_key {lookup_key!r} is not accessible in case {self._case_id!r}."
            )
        return rec

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CaseProvenanceIndex):
            return NotImplemented
        return self._case_id == other._case_id and self._records == other._records
