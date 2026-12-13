"""Versioned Gemini pricing, explicit permission/budget gates, and append-only usage ledger.

Purpose:
    Enforce Phase 5 cost and permission invariants BEFORE every external call:
      - `MEDIA_EXTERNAL_ALLOWED` must be explicitly truthy (`"1"`, `"true"`, `"yes"`)
        before any network call to an external provider. An API key alone NEVER
        establishes consent or budget.
      - `MEDIA_PILOT_MAX_USD` sets a hard spending ceiling (exact `Decimal` USD)
        checked BEFORE each attempt using worst-case estimated attempt cost plus
        already-recorded spend (including retries, repairs, and uncertain charges).
      - Append-only JSONL usage ledger records every attempt (live calls, retries,
        repairs, local cache hits, and interrupted uncertain-charge calls) without
        double counting.
      - Versioned `gemini-4-hydrogen` standard pricing:
          - Input: `$1.50` / 1M tokens
          - Output (including thinking tokens): `$7.50` / 1M tokens
          - Implicit cached input: `$0.075` / 1M tokens
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PRICING_VERSION = "gemini-4-hydrogen-standard-2026-12"

# Exact Decimal rates per 1,000,000 tokens for Gemini 4 Hydrogen standard tier.
_MODEL_RATES_PER_MILLION: dict[str, dict[str, Decimal]] = {
    "gemini-4-hydrogen": {
        "input": Decimal("1.50"),
        "output": Decimal("7.50"),
        "cached_input": Decimal("0.075"),
    },
}


class ExternalPermissionError(PermissionError):
    """Raised when external media processing is attempted without explicit consent."""


class BudgetExceededError(RuntimeError):
    """Raised when a planned external call would exceed the approved USD ceiling."""


def is_external_media_allowed(explicit_flag: bool | None = None) -> bool:
    """Return True iff explicit consent is enabled via flag or `MEDIA_EXTERNAL_ALLOWED`."""
    if explicit_flag is not None:
        return bool(explicit_flag)
    raw = (os.environ.get("MEDIA_EXTERNAL_ALLOWED") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def get_pilot_budget_ceiling_usd(explicit_max_usd: Decimal | None = None) -> Decimal | None:
    """Return approved pilot USD ceiling from explicit override or `MEDIA_PILOT_MAX_USD`."""
    if explicit_max_usd is not None:
        if explicit_max_usd < Decimal("0"):
            raise ValueError(f"MEDIA_PILOT_MAX_USD must be non-negative, got {explicit_max_usd}.")
        return explicit_max_usd
    raw = (os.environ.get("MEDIA_PILOT_MAX_USD") or "").strip()
    if not raw:
        return None
    try:
        dec = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid MEDIA_PILOT_MAX_USD value: {raw!r}.") from exc
    if not dec.is_finite() or dec < Decimal("0"):
        raise ValueError(f"MEDIA_PILOT_MAX_USD must be a finite non-negative number, got {raw!r}.")
    return dec


def estimate_gemini_cost_usd(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    thinking_tokens: int = 0,
    cached_input_tokens: int = 0,
) -> Decimal:
    """Calculate exact paid-equivalent USD cost for Gemini 4 Hydrogen without double counting.

    Note: `cached_input_tokens` are billed at `$0.075/1M` instead of `$1.50/1M`;
    non-cached input tokens are `max(0, input_tokens - cached_input_tokens)`.
    `output_tokens` + `thinking_tokens` are billed at `$7.50/1M`.
    """
    rates = _MODEL_RATES_PER_MILLION.get(model)
    if rates is None:
        raise ValueError(f"No versioned pricing table for model {model!r}.")
    million = Decimal("1000000")
    non_cached_in = max(0, input_tokens - cached_input_tokens)
    cost = (
        (Decimal(non_cached_in) * rates["input"] / million)
        + (Decimal(max(0, cached_input_tokens)) * rates["cached_input"] / million)
        + (Decimal(max(0, output_tokens) + max(0, thinking_tokens)) * rates["output"] / million)
    )
    return cost.quantize(Decimal("0.000001"))


@dataclass(frozen=True)
class UsageRecord:
    """Single durable usage/cost event for a live call, retry, repair, cache hit, or uncertain call."""

    timestamp_utc: str
    attempt_id: str
    provider: str
    model_requested: str
    model_returned: str | None
    route: str
    status: str  # "ok" | "cache_hit" | "repair_ok" | "failed_validation" | "error" | "uncertain_charge"
    latency_ms: int
    modalities: tuple[str, ...]
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    cached_input_tokens: int | None
    total_tokens: int | None
    pricing_basis: str  # "paid_equivalent_estimate" | "local_cache_hit" | "unavailable_billing_fields" | "uncertain_charge"
    estimated_usd: str  # exact Decimal string
    probe_id: str | None = None
    case_id: str | None = None
    error_class: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["modalities"] = list(self.modalities)
        return d


class UsageLedger:
    """Append-only JSONL usage ledger with pre-call permission and budget enforcement."""

    def __init__(
        self,
        ledger_path: Path | None = None,
        *,
        external_allowed: bool | None = None,
        max_usd: Decimal | None = None,
    ) -> None:
        self.ledger_path = ledger_path
        self.external_allowed = external_allowed
        self.max_usd = max_usd
        self._records: list[UsageRecord] = []
        self._seen_attempt_ids: set[str] = set()
        if ledger_path is not None and ledger_path.is_file():
            self._load_existing(ledger_path)

    def _load_existing(self, path: Path) -> None:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            aid = obj["attempt_id"]
            if aid in self._seen_attempt_ids:
                continue
            self._seen_attempt_ids.add(aid)
            self._records.append(
                UsageRecord(
                    timestamp_utc=obj["timestamp_utc"],
                    attempt_id=aid,
                    provider=obj["provider"],
                    model_requested=obj["model_requested"],
                    model_returned=obj.get("model_returned"),
                    route=obj["route"],
                    status=obj["status"],
                    latency_ms=int(obj["latency_ms"]),
                    modalities=tuple(obj.get("modalities", ())),
                    input_tokens=obj.get("input_tokens"),
                    output_tokens=obj.get("output_tokens"),
                    thinking_tokens=obj.get("thinking_tokens"),
                    cached_input_tokens=obj.get("cached_input_tokens"),
                    total_tokens=obj.get("total_tokens"),
                    pricing_basis=obj["pricing_basis"],
                    estimated_usd=str(obj["estimated_usd"]),
                    probe_id=obj.get("probe_id"),
                    case_id=obj.get("case_id"),
                    error_class=obj.get("error_class"),
                )
            )

    @property
    def records(self) -> tuple[UsageRecord, ...]:
        return tuple(self._records)

    @property
    def total_estimated_usd(self) -> Decimal:
        total = Decimal("0")
        for r in self._records:
            total += Decimal(r.estimated_usd)
        return total.quantize(Decimal("0.000001"))

    def check_before_external_call(self, *, worst_case_attempt_usd: Decimal) -> None:
        """Enforce explicit permission and USD ceiling BEFORE sending any external request."""
        if not is_external_media_allowed(self.external_allowed):
            raise ExternalPermissionError(
                "External media processing blocked: set MEDIA_EXTERNAL_ALLOWED=true (or explicit consent) "
                "after confirming media data handling."
            )
        ceiling = get_pilot_budget_ceiling_usd(self.max_usd)
        if ceiling is None:
            raise BudgetExceededError(
                "External media processing blocked: MEDIA_PILOT_MAX_USD is unset. "
                "Obtain an explicit approved USD ceiling before paid calls."
            )
        projected = self.total_estimated_usd + worst_case_attempt_usd
        if projected > ceiling:
            raise BudgetExceededError(
                f"Budget ceiling reached: spent=${self.total_estimated_usd} + "
                f"worst_case_attempt=${worst_case_attempt_usd} = ${projected} > max=${ceiling}."
            )

    def append(self, record: UsageRecord) -> None:
        """Append one usage record durably (deduplicated by `attempt_id` to prevent double counting)."""
        if record.attempt_id in self._seen_attempt_ids:
            return
        self._seen_attempt_ids.add(record.attempt_id)
        self._records.append(record)
        if self.ledger_path is not None:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")
                fh.flush()

    def summary(self) -> dict[str, Any]:
        """Return reconciled usage totals by status and route without double counting."""
        live_calls = sum(1 for r in self._records if r.status != "cache_hit")
        cache_hits = sum(1 for r in self._records if r.status == "cache_hit")
        in_tok = sum(r.input_tokens or 0 for r in self._records if r.status != "cache_hit")
        out_tok = sum(r.output_tokens or 0 for r in self._records if r.status != "cache_hit")
        think_tok = sum(r.thinking_tokens or 0 for r in self._records if r.status != "cache_hit")
        cached_tok = sum(r.cached_input_tokens or 0 for r in self._records if r.status != "cache_hit")
        return {
            "pricing_version": PRICING_VERSION,
            "total_records": len(self._records),
            "live_calls": live_calls,
            "cache_hits": cache_hits,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "thinking_tokens": think_tok,
            "cached_input_tokens": cached_tok,
            "total_estimated_usd": str(self.total_estimated_usd),
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
