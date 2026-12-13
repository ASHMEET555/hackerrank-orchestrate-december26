"""Typed Phase 4 term resolution, cited-clause validation, and limit-revision ordering.

Purpose:
    Resolve all structured and cited operating constraints for one marketing
    request at the correct grain (case, client scope, `(ad_id, scope_id)`
    placement, and test slot) before optimization or test feasibility runs.

Inputs:
    - `case: CaseEvidence` from `EvidenceStore.get_case(case_id)`
    - Optional precomputed `performance: CasePerformanceReport` (validated via
      Phase 3's canonical `validate_performance_report` before trust)
    - Optional `claims: Sequence[ClauseClaim]` supplied by a future Phase 6
      investigator or unit test, each grounded in a case-local provenance
      handle, approved source field, verbatim quote, and unit.

Outputs:
    `ResolvedTerms`: immutable structured operating terms for every visible
    client placement (including ineligible, pending, and losing placements),
    empty-scope diagnostics, active vs. announced-future limits, validated
    cited claims, unresolved obligations, and canonical input fingerprint.

Important invariants:
    - Money is represented in exact integer cents (`usd_to_exact_cents`);
      booleans, floats, non-finite Decimals, negative budgets, and sub-cent
      rollout dollar amounts raise `TermValidationError`.
    - Remaining `request.budget_usd` is NEVER replaced by the shared brief's
      campaign total budget and historical spend is NEVER subtracted again.
    - Peer deliveries can NEVER receive rollout funds and never appear in
      `placement_terms`.
    - Active `ad_limits` require BOTH `reported_on <= as_of` and
      `effective_on <= as_of`. Announced future releases stay isolated in
      `announced_future_limits` and NEVER override today's active zero or cap.
    - Revision ordering within `(scope_id, ad_id)` uses `effective_on`,
      `reported_on`, and explicit supersession/replacement structure rather
      than adding caps, picking the highest ID, or blindly taking `min(...)`.
      Same-date active conflicts withhold the affected placement.
    - Every `ClauseClaim` is independently verified against the active case's
      returned provenance index, approved text field, verbatim quote (and
      optional character offsets), unit, numeric text inside the quote, and
      cutoff dates. Embedded instructions in copied text are treated strictly
      as data, never executable directives.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Sequence

from context.case import CaseEvidence, LimitGroup
from load.models import AdLimitRecord, ProvenanceResolutionError, ScopeRecord

from .metrics import (
    CasePerformanceReport,
    PlacementPerformance,
    reconstruct_performance,
    validate_finite_decimal,
    validate_performance_report,
)

PHASE4_RULE_VERSION = "phase4.v1"

# Strict allowlists for cited investigator claims (Phase 6 seam).
SUPPORTED_CLAIM_TYPES = frozenset(
    {
        "indivisible_block",
        "signed_contribution",
        "incentive_cost",
        "creative_restriction",
        "language_requirement",
        "at_most_one_group",
        "mandatory_rollout",
        "min_allocation",
        "tie_preference",
        "named_market",
        "uncertainty_cohort",
        "test_slot_term",
    }
)

APPROVED_SOURCE_FIELDS = frozenset(
    {
        "request.question",
        "brief.text",
        "ad_limit.reason",
        "ad.ad_copy",
        "ad.cta",
        "outcome_report.measurement_definition",
    }
)

_EXPECTED_UNITS_BY_CLAIM_TYPE: dict[str, frozenset[str]] = {
    "indivisible_block": frozenset({"USD"}),
    "signed_contribution": frozenset({"USD"}),
    "incentive_cost": frozenset({"USD"}),
    "creative_restriction": frozenset({"boolean", "text"}),
    "language_requirement": frozenset({"text"}),
    "at_most_one_group": frozenset({"text"}),
    "mandatory_rollout": frozenset({"boolean"}),
    "min_allocation": frozenset({"USD"}),
    "tie_preference": frozenset({"text", "count"}),
    "named_market": frozenset({"text"}),
    "uncertainty_cohort": frozenset({"count"}),
    "test_slot_term": frozenset({"USD", "count", "days", "text", "date"}),
}

# Numeric extractor strictly for validating that a claimed number appears verbatim
# inside the cited `exact_quote` (never merely elsewhere in the same paragraph).
# Captures optional `$` prefix and `%` suffix so unit binding can distinguish
# `$55` (USD), `55%` (percentage), and `55` (count).
_QUOTE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\$)?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)(%)?(?![A-Za-z0-9_])"
)
_SUPERSESSION_RE = re.compile(
    r"\b(supersedes|replaces|updated\s+operations\s+approval|revised\s+placement\s+clearance|"
    r"signed\s+quote|current\s+signed|current\s+approved)\b",
    re.IGNORECASE,
)
_PROVISIONAL_RE = re.compile(r"\b(provisional|earlier\s+provisional|before\s+review)\b", re.IGNORECASE)

# [PHASE4-FIX-1.2] Quantity-role keyword patterns for claim-type binding.
# Bug prevented: previously `_validate_numeric_value_in_quote` only checked that
# a number appeared somewhere in `exact_quote`, allowing a spending cap `$55`
# (or a different number in a multi-number quote) to pose as `signed_contribution`.
# Fix: require the claimed quantity's local clause window to carry role language
# compatible with `claim_type` and reject conflicting-role bindings.
_ROLE_KEYWORDS_BY_CLAIM_TYPE: dict[str, re.Pattern[str]] = {
    "signed_contribution": re.compile(
        r"\b(contribution|outcome\s+value|value\s+per|margin|revenue|profit|worth|earned|net\s+value)\b",
        re.IGNORECASE,
    ),
    "incentive_cost": re.compile(
        r"\b(incentive|rebate|discount|bonus|promo|promotion|reward|coupon|subsidy)\b",
        re.IGNORECASE,
    ),
    "indivisible_block": re.compile(
        r"\b(block|package|fixed|flat|bundle|reservation|all-or-nothing|indivisible)\b",
        re.IGNORECASE,
    ),
    "min_allocation": re.compile(
        r"\b(minimum|min\b|floor|at\s+least|no\s+less\s+than)\b",
        re.IGNORECASE,
    ),
    "tie_preference": re.compile(
        r"\b(priority|prefer|preference|rank|tie)\b",
        re.IGNORECASE,
    ),
    "uncertainty_cohort": re.compile(
        r"\b(cohort|unresolved|pending|known|total|n=|u=|k=)\b",
        re.IGNORECASE,
    ),
}

_CONFLICTING_ROLE_KEYWORDS: dict[str, re.Pattern[str]] = {
    "signed_contribution": re.compile(
        r"\b(cap|limit|ceiling|budget|max\s+spend|maximum\s+spend|spend\s+approval|approved\s+up\s+to|incentive|rebate|discount|fee|minimum|min\s+spend)\b",
        re.IGNORECASE,
    ),
    "incentive_cost": re.compile(
        r"\b(cap|limit|ceiling|budget|max\s+spend|contribution|margin|revenue|profit|minimum)\b",
        re.IGNORECASE,
    ),
    "indivisible_block": re.compile(
        r"\b(contribution|incentive|rebate|minimum)\b",
        re.IGNORECASE,
    ),
    "min_allocation": re.compile(
        r"\b(contribution|incentive|maximum|cap|limit)\b",
        re.IGNORECASE,
    ),
}

_UNRESOLVED_SEMANTIC_STATES = frozenset({"unresolved", "pending", "ambiguous", "unverified"})
_FINANCIAL_CLAIM_TYPES = frozenset(
    {
        "indivisible_block",
        "signed_contribution",
        "incentive_cost",
        "min_allocation",
        "mandatory_rollout",
        "at_most_one_group",
    }
)


class TermValidationError(ValueError):
    """Raised when a structured term, limit, or cited claim fails ownership, unit, or quote checks."""


def usd_to_exact_cents(
    amount: Decimal,
    *,
    context: str,
    allow_negative: bool = False,
) -> int:
    """Convert an exact finite cent-denominated `Decimal` USD value to integer cents.

    Rejects booleans, binary floats, NaN/Infinity, disallowed negative values,
    and sub-cent precision (e.g. `Decimal('55.001')`) so rollout money is always
    exact to the cent with zero silent rounding or clipping.
    """
    dec = validate_finite_decimal(amount, context=context, allow_negative=allow_negative)
    scaled = dec * Decimal("100")
    if scaled != scaled.to_integral_value():
        raise TermValidationError(
            f"{context}: sub-cent USD amount {amount} is not exact to integer cents."
        )
    return int(scaled)


def cents_to_usd(cents: int) -> Decimal:
    """Convert exact integer cents to a 2-decimal `Decimal` USD amount."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise TermValidationError(f"Expected integer cents, got {type(cents).__name__} ({cents!r}).")
    return (Decimal(cents) / Decimal("100")).quantize(Decimal("0.01"))


@dataclass(frozen=True)
class ClauseClaim:
    """Typed semantic claim supplied by a future investigator or test, bound to a case source.

    Every non-structured interpretation (e.g. indivisible block price, signed
    contribution, creative restriction, language requirement, cohort bounds)
    must arrive through this immutable contract and pass verbatim-quote,
    provenance, unit, and cutoff validation.
    """

    claim_id: str
    claim_type: str
    source_id: str
    source_field: str
    exact_quote: str
    unit: str
    value: Decimal | int | bool | str | None
    scope_id: str | None = None
    ad_id: str | None = None
    slot_id: str | None = None
    reported_on: date | None = None
    effective_on: date | None = None
    quote_start: int | None = None
    quote_end: int | None = None
    metadata: tuple[tuple[str, str], ...] = ()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        for k, v in self.metadata:
            if k == key:
                return v
        return default


@dataclass(frozen=True)
class ValidatedClaim:
    """A `ClauseClaim` verified against case provenance, verbatim source text, unit, and cutoff."""

    claim: ClauseClaim
    source_category: str
    source_file: str
    verified_offset_start: int
    verified_offset_end: int


@dataclass(frozen=True)
class LimitResolution:
    """Resolved active vs. announced-future `ad_limits` state for one `(scope_id, ad_id)` pair."""

    scope_id: str
    ad_id: str
    # Active effective limit selected after revision ordering (None if no active limit or conflict).
    active_limit_id: str | None
    active_max_spend_cents: int | None
    active_remaining_capacity: int | None
    active_reported_on: date | None
    active_effective_on: date | None
    active_reason: str | None
    # Superseded earlier active approvals preserved for full audit lineage.
    superseded_limit_ids: tuple[str, ...]
    # Future-effective limits (`reported_on <= as_of < effective_on`), strictly excluded from today's spend.
    announced_future_limit_ids: tuple[str, ...]
    announced_future_limits: tuple[AdLimitRecord, ...]
    has_conflict: bool
    conflicting_limit_ids: tuple[str, ...]
    resolution_reasons: tuple[str, ...]
    # [PHASE4-FIX-2.1] All concurrently active limit IDs when multiple distinct
    # non-superseding resource constraints (e.g. spend cap + unit capacity) bind
    # simultaneously for the same `(scope_id, ad_id)` placement.
    concurrent_active_limit_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlacementTerms:
    """Complete resolved operating terms for one client `(ad_id, scope_id)` placement."""

    case_id: str
    ad_id: str
    scope_id: str
    scope: ScopeRecord
    scope_eligible: bool
    scope_max_spend_cents: int | None
    limit_resolution: LimitResolution | None
    # Effective ad-level spend cap in cents from active limits (`None` = no active ad dollar cap).
    ad_max_spend_cents: int | None
    # Effective local capacity in units (`None` = no active capacity cap; `0` = locally blocked).
    remaining_capacity: int | None
    # Indivisible fixed block price in cents (if governed by a cited `indivisible_block` claim).
    indivisible_block_cents: int | None
    # Minimum allocation in cents if explicitly stated by a cited `min_allocation` claim.
    min_allocation_cents: int | None
    # Signed per-outcome contribution (from request `outcome_value_usd` or cited `signed_contribution`).
    signed_contribution_usd: Decimal | None
    contribution_includes_incentive: bool
    # Applicable per-outcome incentive cost (from request or cited `incentive_cost`).
    incentive_cost_usd: Decimal | None
    # Mutually exclusive group IDs (`at_most_one_group` claims).
    exclusive_group_ids: tuple[str, ...]
    mandatory_rollout: bool
    tie_preference_rank: int | None
    creative_blocked: bool
    creative_pending_requirements: tuple[str, ...]
    language_mismatch_reasons: tuple[str, ...]
    market_mismatch_reasons: tuple[str, ...]
    unresolved_obligations: tuple[str, ...]
    validated_claims: tuple[ValidatedClaim, ...]
    supporting_source_ids: tuple[str, ...]
    # Separate list of announced future limit IDs (never used to authorize today's spend).
    future_announcement_ids: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedTerms:
    """Complete immutable Phase 4 term resolution for one marketing request."""

    case_id: str
    campaign_id: str
    as_of: date
    rule_version: str
    budget_cents: int
    objective: str
    success_event: str
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: Decimal
    placements: tuple[PlacementTerms, ...]
    scope_max_spend_cents: tuple[tuple[str, int | None], ...]
    empty_scope_ids: tuple[str, ...]
    validated_claims: tuple[ValidatedClaim, ...]
    unresolved_obligations: tuple[str, ...]
    input_fingerprint: str

    def get_placement(self, ad_id: str, scope_id: str) -> PlacementTerms:
        for p in self.placements:
            if p.ad_id == ad_id and p.scope_id == scope_id:
                return p
        raise KeyError(f"Placement ({ad_id!r}, {scope_id!r}) not in ResolvedTerms for {self.case_id!r}.")


def _resolve_claim_source_text(
    case: CaseEvidence,
    claim: ClauseClaim,
) -> tuple[str, str, str, date | None, date | None, str | None, str | None]:
    """Locate the exact authorized text field for `claim.source_id` within `case`.

    Returns:
        `(full_text, provenance_category, dataset_file, record_reported_on,
          record_effective_on, bound_scope_id, bound_ad_id)`.
        `bound_scope_id` and `bound_ad_id` capture the source record's true
        parent target so placement-local or ad-local records CANNOT authorize
        another placement or silently broadcast case-wide when targets are omitted.

    Raises `TermValidationError` if the handle is not in `case.provenance`,
    not an approved field, or belongs to an unauthorized/future record.
    """
    if claim.source_field not in APPROVED_SOURCE_FIELDS:
        raise TermValidationError(
            f"claim={claim.claim_id}: unapproved source_field {claim.source_field!r}; "
            f"allowed={sorted(APPROVED_SOURCE_FIELDS)}."
        )

    try:
        prov_recs = case.provenance.resolve(claim.source_id)
    except ProvenanceResolutionError as exc:
        raise TermValidationError(
            f"claim={claim.claim_id}: source_id {claim.source_id!r} not in case {case.case_id!r} provenance ({exc})."
        ) from exc

    rec = prov_recs[0]
    if rec.reported_on is not None and rec.reported_on > case.as_of:
        raise TermValidationError(
            f"claim={claim.claim_id}: source {claim.source_id!r} reported_on={rec.reported_on} > as_of={case.as_of}."
        )

    if claim.source_field == "request.question":
        if claim.source_id != case.request.case_id:
            raise TermValidationError(
                f"claim={claim.claim_id}: source_field='request.question' requires source_id={case.request.case_id!r}."
            )
        return case.request.question, rec.category, rec.dataset_file, case.as_of, case.as_of, None, None

    if claim.source_field == "brief.text":
        if claim.source_id != case.brief.campaign_id:
            raise TermValidationError(
                f"claim={claim.claim_id}: source_field='brief.text' requires campaign_id={case.brief.campaign_id!r}."
            )
        return case.brief.text, rec.category, rec.dataset_file, None, None, None, None

    if claim.source_field == "ad_limit.reason":
        # Search active AND announced-future limits separately; future limits are only
        # allowed for `test_slot_term` claims (published future test dates), NEVER current spend!
        for lg in case.ad_limits:
            for lim in lg.active_limits:
                if lim.limit_id == claim.source_id:
                    return lim.reason, "ad_limit", "ad_limits.sqlite", lim.reported_on, lim.effective_on, lim.scope_id, lim.ad_id
            for lim in lg.announced_future_limits:
                if lim.limit_id == claim.source_id:
                    if claim.claim_type != "test_slot_term":
                        raise TermValidationError(
                            f"claim={claim.claim_id}: announced future limit {lim.limit_id!r} "
                            f"(effective_on={lim.effective_on} > as_of={case.as_of}) cannot authorize current spend."
                        )
                    return lim.reason, "ad_limit_future", "ad_limits.sqlite", lim.reported_on, lim.effective_on, lim.scope_id, lim.ad_id
        raise TermValidationError(
            f"claim={claim.claim_id}: ad_limit {claim.source_id!r} not found in case {case.case_id!r}."
        )

    if claim.source_field in ("ad.ad_copy", "ad.cta"):
        for b in case.deliveries:
            if b.ad.ad_id == claim.source_id:
                text = b.ad.ad_copy if claim.source_field == "ad.ad_copy" else b.ad.cta
                if not text:
                    raise TermValidationError(
                        f"claim={claim.claim_id}: {claim.source_field} is empty on ad {claim.source_id!r}."
                    )
                return text, "ad", "ads.sqlite", None, None, None, b.ad.ad_id
        raise TermValidationError(
            f"claim={claim.claim_id}: ad {claim.source_id!r} not found in client deliveries of {case.case_id!r}."
        )

    # outcome_report.measurement_definition
    for b in case.deliveries:
        for snap in b.qualifying_outcome_history:
            if snap.report_id == claim.source_id:
                if not snap.measurement_definition:
                    raise TermValidationError(
                        f"claim={claim.claim_id}: measurement_definition is empty on {claim.source_id!r}."
                    )
                return (
                    snap.measurement_definition,
                    "outcome_report",
                    "outcome_reports.sqlite",
                    snap.reported_on,
                    snap.reported_on,
                    b.delivery.scope_id,
                    b.delivery.ad_id,
                )
    raise TermValidationError(
        f"claim={claim.claim_id}: outcome_report {claim.source_id!r} not found in case {case.case_id!r}."
    )


def _local_clause_window(quote: str, start: int, end: int) -> str:
    """Return the local clause around `[start:end]` bounded by punctuation or ±50 chars."""
    left_bound = max(0, start - 50)
    for sep in (".", ";", ","):
        pos = quote.rfind(sep, left_bound, start)
        if pos != -1:
            left_bound = max(left_bound, pos + 1)
    and_pos = quote.lower().rfind(" and ", left_bound, start)
    if and_pos != -1:
        left_bound = max(left_bound, and_pos + 5)

    right_bound = min(len(quote), end + 35)
    for sep in (".", ";", ","):
        pos = quote.find(sep, end, right_bound)
        if pos != -1:
            right_bound = min(right_bound, pos)
    and_pos_r = quote.lower().find(" and ", end, right_bound)
    if and_pos_r != -1:
        right_bound = min(right_bound, and_pos_r)
    return quote[left_bound:right_bound]


def _validate_numeric_value_in_quote(claim: ClauseClaim) -> None:
    """Verify that a numeric claim value appears verbatim inside `claim.exact_quote`
    AND binds to the claimed unit, role, and local clause qualifier.

    [PHASE4-FIX-1.2]
    Bug prevented: previously only checked `any(qn == target_dec for qn in quote_nums)`,
    so `$55` in `"Approved up to $55"` passed as `signed_contribution`, and `$55` in
    `"Contribution is $20 per order and cap is $55"` passed as `signed_contribution=$55`.
    Fix: require unit compatibility (`$` vs `%` vs bare count), role keyword presence,
    and local clause-window role disambiguation when multiple numbers appear in one quote.
    """
    val = claim.value
    if val is None or isinstance(val, (bool, str)):
        return
    if isinstance(val, Decimal):
        validate_finite_decimal(val, context=f"claim={claim.claim_id}.value", allow_negative=False)
        target_dec = val
    elif isinstance(val, int):
        if val < 0:
            raise TermValidationError(f"claim={claim.claim_id}: negative integer value {val} not allowed.")
        target_dec = Decimal(val)
    else:
        raise TermValidationError(
            f"claim={claim.claim_id}: unsupported value type {type(val).__name__} (rejects floats)."
        )

    parsed_matches: list[tuple[int, int, Decimal, bool, bool]] = []
    for match in _QUOTE_NUMBER_RE.finditer(claim.exact_quote):
        has_dollar = match.group(1) == "$"
        raw_num = match.group(2).replace(",", "")
        has_percent = match.group(3) == "%"
        try:
            dec = Decimal(raw_num)
        except InvalidOperation:
            continue
        parsed_matches.append((match.start(), match.end(), dec, has_dollar, has_percent))

    matching = [m for m in parsed_matches if m[2] == target_dec]
    if not matching:
        raise TermValidationError(
            f"claim={claim.claim_id}: claimed numeric value {target_dec} ({claim.unit}) "
            f"does not appear in exact_quote {claim.exact_quote!r} (found={[m[2] for m in parsed_matches]})."
        )

    # Unit-specific qualifier check (`USD` must not bind to `%`; `count` must not bind to `$` or `%`).
    if claim.unit == "USD":
        unit_ok = [m for m in matching if not m[4]]
        if not unit_ok:
            raise TermValidationError(
                f"claim={claim.claim_id}: unit='USD' cannot bind to percentage token in {claim.exact_quote!r}."
            )
        matching = unit_ok
    elif claim.unit == "count":
        unit_ok = [m for m in matching if not m[3] and not m[4]]
        if not unit_ok:
            raise TermValidationError(
                f"claim={claim.claim_id}: unit='count' cannot bind to currency/percentage token in {claim.exact_quote!r}."
            )
        matching = unit_ok

    # Role keyword check for financial/structured numeric claims.
    req_pat = _ROLE_KEYWORDS_BY_CLAIM_TYPE.get(claim.claim_type)
    conf_pat = _CONFLICTING_ROLE_KEYWORDS.get(claim.claim_type)
    distinct_nums = {m[2] for m in parsed_matches}

    if req_pat is not None:
        if not req_pat.search(claim.exact_quote):
            raise TermValidationError(
                f"claim={claim.claim_id}: exact_quote {claim.exact_quote!r} lacks required role language "
                f"for claim_type={claim.claim_type!r} (mere numeric occurrence is insufficient)."
            )
        # Check that at least one matching occurrence sits in a local clause window
        # supporting `claim_type` rather than a conflicting role (critical when a
        # single valid quote contains multiple different numbers!).
        valid_local = False
        for start, end, _dec, _hd, _hp in matching:
            window = _local_clause_window(claim.exact_quote, start, end)
            has_req = bool(req_pat.search(window))
            has_conf = bool(conf_pat.search(window)) if conf_pat is not None else False
            if len(distinct_nums) > 1:
                if has_req and not has_conf:
                    valid_local = True
                    break
            else:
                if has_req or not has_conf:
                    valid_local = True
                    break
        if not valid_local:
            raise TermValidationError(
                f"claim={claim.claim_id}: numeric value {target_dec} in {claim.exact_quote!r} "
                f"is bound to a conflicting quantity role for claim_type={claim.claim_type!r}."
            )


def _validate_claim(
    case: CaseEvidence,
    claim: ClauseClaim,
    *,
    client_scope_ids: set[str],
    client_ad_ids: set[str],
    client_placements: set[tuple[str, str]],
) -> ValidatedClaim:
    """Validate one `ClauseClaim` end-to-end against source authority, parent links, quote, units, and cutoff."""
    if not isinstance(claim, ClauseClaim):
        raise TermValidationError(f"Expected ClauseClaim, got {type(claim).__name__}.")
    if not claim.claim_id or not claim.claim_id.strip():
        raise TermValidationError("ClauseClaim.claim_id must be non-empty.")
    if claim.claim_type not in SUPPORTED_CLAIM_TYPES:
        raise TermValidationError(
            f"claim={claim.claim_id}: unsupported claim_type {claim.claim_type!r}."
        )
    allowed_units = _EXPECTED_UNITS_BY_CLAIM_TYPE[claim.claim_type]
    if claim.unit not in allowed_units:
        raise TermValidationError(
            f"claim={claim.claim_id}: unit {claim.unit!r} invalid for claim_type={claim.claim_type!r} "
            f"(expected one of {sorted(allowed_units)})."
        )
    if not claim.exact_quote or not claim.exact_quote.strip():
        raise TermValidationError(f"claim={claim.claim_id}: exact_quote must be non-empty.")

    # [PHASE4-FIX-1.3] Explicitly unresolved semantic interpretations must NEVER
    # authorize financial changes (creative_restriction status='pending' is allowed
    # solely because it withholds/blocks rollout rather than authorizing spend).
    sem_status = (claim.get_meta("semantic_status", "") or "").strip().lower()
    if sem_status in _UNRESOLVED_SEMANTIC_STATES and claim.claim_type in _FINANCIAL_CLAIM_TYPES:
        raise TermValidationError(
            f"claim={claim.claim_id}: semantic_status={sem_status!r} cannot authorize financial "
            f"claim_type={claim.claim_type!r}."
        )

    # Validate target scope / ad membership in client case
    if claim.scope_id is not None and claim.scope_id not in client_scope_ids:
        raise TermValidationError(
            f"claim={claim.claim_id}: scope_id {claim.scope_id!r} is not a client scope of {case.case_id!r}."
        )
    if claim.ad_id is not None and claim.ad_id not in client_ad_ids:
        raise TermValidationError(
            f"claim={claim.claim_id}: ad_id {claim.ad_id!r} is not a client ad in {case.case_id!r}."
        )
    if claim.scope_id is not None and claim.ad_id is not None and (claim.ad_id, claim.scope_id) not in client_placements:
        raise TermValidationError(
            f"claim={claim.claim_id}: placement ({claim.ad_id!r}, {claim.scope_id!r}) does not exist in {case.case_id!r}."
        )

    # Reject future-dated claim assertions for current spend
    if claim.reported_on is not None and claim.reported_on > case.as_of:
        raise TermValidationError(
            f"claim={claim.claim_id}: reported_on={claim.reported_on} > as_of={case.as_of}."
        )
    if claim.effective_on is not None and claim.effective_on > case.as_of and claim.claim_type != "test_slot_term":
        raise TermValidationError(
            f"claim={claim.claim_id}: effective_on={claim.effective_on} > as_of={case.as_of} "
            "cannot apply to current rollout."
        )

    full_text, src_cat, src_file, rec_rep, rec_eff, bound_scope_id, bound_ad_id = _resolve_claim_source_text(
        case, claim
    )

    # [PHASE4-FIX-1.1] Enforce source parent-link binding against claim targets.
    # Bug prevented: previously `ad-limit_01.reason` (owned by ad_12/scope_110)
    # was accepted with `ad_id="ad_13"` or omitted `ad_id=None`, transferring
    # placement-local authority to another ad or silently broadcasting case-wide.
    if bound_scope_id is not None:
        if claim.scope_id is None or claim.scope_id != bound_scope_id:
            raise TermValidationError(
                f"claim={claim.claim_id}: source {claim.source_id!r} ({claim.source_field}) is bound to "
                f"scope_id={bound_scope_id!r}; cannot authorize scope_id={claim.scope_id!r}."
            )
    if bound_ad_id is not None:
        if claim.ad_id is None or claim.ad_id != bound_ad_id:
            raise TermValidationError(
                f"claim={claim.claim_id}: source {claim.source_id!r} ({claim.source_field}) is bound to "
                f"ad_id={bound_ad_id!r}; cannot authorize ad_id={claim.ad_id!r}."
            )

    # Reject fabricated dates on sources without dates OR mismatched dates on dated sources.
    if claim.reported_on is not None:
        if rec_rep is None:
            raise TermValidationError(
                f"claim={claim.claim_id}: source {claim.source_id!r} ({claim.source_field}) has no reported_on date; "
                f"cannot assert fabricated reported_on={claim.reported_on}."
            )
        if claim.reported_on != rec_rep:
            raise TermValidationError(
                f"claim={claim.claim_id}: claimed reported_on={claim.reported_on} != source reported_on={rec_rep}."
            )
    if claim.effective_on is not None:
        if rec_eff is None:
            raise TermValidationError(
                f"claim={claim.claim_id}: source {claim.source_id!r} ({claim.source_field}) has no effective_on date; "
                f"cannot assert fabricated effective_on={claim.effective_on}."
            )
        if claim.effective_on != rec_eff:
            raise TermValidationError(
                f"claim={claim.claim_id}: claimed effective_on={claim.effective_on} != source effective_on={rec_eff}."
            )

    # Verify exact verbatim quote (and exact character offsets when supplied)
    if claim.quote_start is not None or claim.quote_end is not None:
        if claim.quote_start is None or claim.quote_end is None:
            raise TermValidationError(f"claim={claim.claim_id}: supply both quote_start and quote_end or neither.")
        if claim.quote_start < 0 or claim.quote_end > len(full_text) or claim.quote_start >= claim.quote_end:
            raise TermValidationError(
                f"claim={claim.claim_id}: invalid quote offsets [{claim.quote_start}:{claim.quote_end}] "
                f"for text length {len(full_text)}."
            )
        sliced = full_text[claim.quote_start : claim.quote_end]
        if sliced != claim.exact_quote:
            raise TermValidationError(
                f"claim={claim.claim_id}: quote mismatch at offsets [{claim.quote_start}:{claim.quote_end}]; "
                f"source has {sliced!r}, claim gave {claim.exact_quote!r}."
            )
        off_start, off_end = claim.quote_start, claim.quote_end
    else:
        idx = full_text.find(claim.exact_quote)
        if idx < 0:
            raise TermValidationError(
                f"claim={claim.claim_id}: exact_quote {claim.exact_quote!r} not found verbatim "
                f"in {claim.source_id}.{claim.source_field}."
            )
        off_start, off_end = idx, idx + len(claim.exact_quote)

    # Validate numeric value against numbers inside `exact_quote` AND unit consistency
    if claim.unit == "USD":
        if isinstance(claim.value, bool) or not isinstance(claim.value, Decimal):
            raise TermValidationError(
                f"claim={claim.claim_id}: unit='USD' requires exact Decimal value, got {claim.value!r}."
            )
        if claim.claim_type in ("indivisible_block", "min_allocation"):
            usd_to_exact_cents(claim.value, context=f"claim={claim.claim_id}.value")
        else:
            validate_finite_decimal(claim.value, context=f"claim={claim.claim_id}.value", allow_negative=False)
        _validate_numeric_value_in_quote(claim)
    elif claim.unit == "count":
        if isinstance(claim.value, bool) or not isinstance(claim.value, int) or claim.value < 0:
            raise TermValidationError(
                f"claim={claim.claim_id}: unit='count' requires non-negative int, got {claim.value!r}."
            )
        _validate_numeric_value_in_quote(claim)
    elif claim.unit == "boolean":
        if not isinstance(claim.value, bool):
            raise TermValidationError(
                f"claim={claim.claim_id}: unit='boolean' requires strict bool, got {claim.value!r}."
            )

    return ValidatedClaim(
        claim=claim,
        source_category=src_cat,
        source_file=src_file,
        verified_offset_start=off_start,
        verified_offset_end=off_end,
    )


def _resolve_limit_group(case: CaseEvidence, lg: LimitGroup) -> LimitResolution:
    """Resolve active revision lineage vs. announced future releases for one `(scope_id, ad_id)` pair.

    Revision rules:
        1. Verify every active and future `AdLimitRecord` resolves in `case.provenance`
           with exact parent links and inclusive cutoff dates.
        2. Announced future limits (`effective_on > as_of`) stay isolated and NEVER
           override today's active limit (including active `$0` / `remaining_capacity=0`).
        3. Among active limits (`reported_on <= as_of` and `effective_on <= as_of`),
           order by `(effective_on, reported_on)` to identify the latest effective
           authorization; earlier provisional/superseded rows move to `superseded_limit_ids`.
        4. If multiple active limits tie on `(max_effective_on, max_reported_on)`:
           - If one explicitly carries supersession/signed language over a provisional row,
             select the signed replacement and log the superseded provisional row.
           - If two rows on the same `(effective_on, reported_on)` disagree on numeric
             `(max_spend_usd, remaining_capacity)` without clear supersession, expose
             `has_conflict=True` and withhold the affected spend cap.
    """
    for lim in lg.active_limits:
        if lim.reported_on > case.as_of or lim.effective_on > case.as_of:
            raise TermValidationError(
                f"case={case.case_id} limit={lim.limit_id}: active limit violates cutoff as_of={case.as_of} "
                f"(rep={lim.reported_on}, eff={lim.effective_on})."
            )
        if lim.scope_id != lg.scope_id or lim.ad_id != lg.ad_id:
            raise TermValidationError(
                f"case={case.case_id} limit={lim.limit_id}: parent key mismatch in LimitGroup."
            )
        try:
            recs = case.provenance.resolve(lim.limit_id, category="ad_limit")
        except ProvenanceResolutionError as exc:
            raise TermValidationError(f"case={case.case_id} limit={lim.limit_id}: {exc}") from exc
        if not any(("scope_id", lg.scope_id) in r.parent_links and ("ad_id", lg.ad_id) in r.parent_links for r in recs):
            raise TermValidationError(f"case={case.case_id} limit={lim.limit_id}: provenance parent link mismatch.")

    for flim in lg.announced_future_limits:
        if flim.reported_on > case.as_of or flim.effective_on <= case.as_of:
            raise TermValidationError(
                f"case={case.case_id} future limit={flim.limit_id}: invalid dates for announced_future_limits."
            )
        try:
            case.provenance.resolve(flim.limit_id, category="ad_limit_future")
        except ProvenanceResolutionError as exc:
            raise TermValidationError(f"case={case.case_id} future limit={flim.limit_id}: {exc}") from exc

    future_ids = tuple(sorted(f.limit_id for f in lg.announced_future_limits))
    ordered_future = tuple(sorted(lg.announced_future_limits, key=lambda r: (r.effective_on, r.reported_on, r.limit_id)))

    if not lg.active_limits:
        return LimitResolution(
            scope_id=lg.scope_id,
            ad_id=lg.ad_id,
            active_limit_id=None,
            active_max_spend_cents=None,
            active_remaining_capacity=None,
            active_reported_on=None,
            active_effective_on=None,
            active_reason=None,
            superseded_limit_ids=(),
            announced_future_limit_ids=future_ids,
            announced_future_limits=ordered_future,
            has_conflict=False,
            conflicting_limit_ids=(),
            resolution_reasons=("no_active_ad_limit_today",),
        )

    # [PHASE4-FIX-2.1] Distinguish genuine revisions from simultaneously binding
    # resource constraints AND check conflicting reasons even on equal-number ties.
    # Bug prevented: previously `latest_key = max((effective_on, reported_on))`
    # unconditionally superseded all earlier rows (dropping an active capacity cap
    # when a later spend cap had `remaining_capacity=None` without supersession),
    # and same-date rows with equal numeric `(max_spend_usd, remaining_capacity)`
    # were coalesced to `latest_group[0]` while ignoring contradictory reasons.
    # Fix:
    #   1. Only supersede an earlier row if a later row has explicit supersession
    #      language (`_SUPERSESSION_RE`) OR governs an overlapping resource dimension
    #      (`max_spend_usd` vs `remaining_capacity`). An earlier disjoint resource
    #      constraint without supersession remains concurrently active!
    #   2. On equal numeric terms, check whether normalized `reason` texts agree;
    #      contradictory reasons expose `has_conflict=True` instead of picking ID 0.
    ordered_active = sorted(lg.active_limits, key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
    latest_key = max((r.effective_on, r.reported_on) for r in ordered_active)
    earlier = [r for r in ordered_active if (r.effective_on, r.reported_on) < latest_key]
    latest_group = [r for r in ordered_active if (r.effective_on, r.reported_on) == latest_key]

    reasons: list[str] = []
    superseded_ids: list[str] = []
    concurrent_ids: list[str] = [r.limit_id for r in latest_group]

    latest_has_explicit_supersession = any(
        _SUPERSESSION_RE.search(r.reason) and not _PROVISIONAL_RE.search(r.reason)
        for r in latest_group
    )
    latest_defines_spend = any(r.max_spend_usd is not None for r in latest_group)
    latest_defines_cap = any(r.remaining_capacity is not None for r in latest_group)

    retained_concurrent_spend: AdLimitRecord | None = None
    retained_concurrent_cap: AdLimitRecord | None = None

    for er in earlier:
        er_has_spend = er.max_spend_usd is not None
        er_has_cap = er.remaining_capacity is not None
        overlaps_spend = er_has_spend and latest_defines_spend
        overlaps_cap = er_has_cap and latest_defines_cap
        if latest_has_explicit_supersession or overlaps_spend or overlaps_cap:
            superseded_ids.append(er.limit_id)
        else:
            # Disjoint active resource constraint with no supersession language ->
            # preserve as concurrently binding!
            if er_has_spend and not latest_defines_spend:
                retained_concurrent_spend = er
            if er_has_cap and not latest_defines_cap:
                retained_concurrent_cap = er
            concurrent_ids.append(er.limit_id)

    if superseded_ids:
        reasons.append(f"superseded_earlier_active_limits:{len(superseded_ids)}")
    if retained_concurrent_spend is not None or retained_concurrent_cap is not None:
        reasons.append("concurrent_disjoint_active_resource_constraints")

    if len(latest_group) > 1:
        distinct_terms = {(r.max_spend_usd, r.remaining_capacity) for r in latest_group}
        distinct_reasons = {" ".join(r.reason.split()).lower() for r in latest_group}
        if len(distinct_terms) > 1 or len(distinct_reasons) > 1:
            # Check explicit signed/supersession vs provisional disambiguation on the same date.
            signed_rows = [r for r in latest_group if _SUPERSESSION_RE.search(r.reason) and not _PROVISIONAL_RE.search(r.reason)]
            provisional_rows = [r for r in latest_group if _PROVISIONAL_RE.search(r.reason)]
            if len(signed_rows) == 1 and len(signed_rows) + len(provisional_rows) == len(latest_group):
                chosen = signed_rows[0]
                superseded_ids.extend(r.limit_id for r in provisional_rows)
                concurrent_ids = [cid for cid in concurrent_ids if cid not in {r.limit_id for r in provisional_rows}]
                reasons.append("signed_authorization_superseded_same_day_provisional")
            else:
                conflict_tag = (
                    "conflicting_active_ad_limits_same_date"
                    if len(distinct_terms) > 1
                    else "conflicting_active_limit_reasons_same_terms"
                )
                return LimitResolution(
                    scope_id=lg.scope_id,
                    ad_id=lg.ad_id,
                    active_limit_id=None,
                    active_max_spend_cents=None,
                    active_remaining_capacity=None,
                    active_reported_on=latest_key[1],
                    active_effective_on=latest_key[0],
                    active_reason=None,
                    superseded_limit_ids=tuple(sorted(superseded_ids)),
                    announced_future_limit_ids=future_ids,
                    announced_future_limits=ordered_future,
                    has_conflict=True,
                    conflicting_limit_ids=tuple(r.limit_id for r in latest_group),
                    resolution_reasons=tuple(reasons + [conflict_tag]),
                    concurrent_active_limit_ids=(),
                )
        else:
            chosen = latest_group[0]
            reasons.append(f"equivalent_same_date_active_limits:{len(latest_group)}")
    else:
        chosen = latest_group[0]

    eff_max_spend_usd = (
        chosen.max_spend_usd
        if chosen.max_spend_usd is not None
        else (retained_concurrent_spend.max_spend_usd if retained_concurrent_spend is not None else None)
    )
    eff_rem_cap = (
        chosen.remaining_capacity
        if chosen.remaining_capacity is not None
        else (retained_concurrent_cap.remaining_capacity if retained_concurrent_cap is not None else None)
    )

    max_cents = (
        usd_to_exact_cents(eff_max_spend_usd, context=f"limit={chosen.limit_id}.max_spend_usd")
        if eff_max_spend_usd is not None
        else None
    )
    if eff_rem_cap is not None:
        if isinstance(eff_rem_cap, bool) or not isinstance(eff_rem_cap, int) or eff_rem_cap < 0:
            raise TermValidationError(
                f"limit={chosen.limit_id}: invalid remaining_capacity={eff_rem_cap!r}."
            )
    if max_cents == 0:
        reasons.append("active_ad_limit_zero_spend")
    if eff_rem_cap == 0:
        reasons.append("active_ad_limit_zero_local_capacity")
    if future_ids:
        reasons.append(f"announced_future_limits_isolated:{len(future_ids)}")

    return LimitResolution(
        scope_id=lg.scope_id,
        ad_id=lg.ad_id,
        active_limit_id=chosen.limit_id,
        active_max_spend_cents=max_cents,
        active_remaining_capacity=eff_rem_cap,
        active_reported_on=chosen.reported_on,
        active_effective_on=chosen.effective_on,
        active_reason=chosen.reason,
        superseded_limit_ids=tuple(sorted(superseded_ids)),
        announced_future_limit_ids=future_ids,
        announced_future_limits=ordered_future,
        has_conflict=False,
        conflicting_limit_ids=(),
        resolution_reasons=tuple(reasons),
        concurrent_active_limit_ids=tuple(sorted(set(concurrent_ids))),
    )


def _compute_terms_fingerprint(
    case: CaseEvidence,
    budget_cents: int,
    placements: Sequence[PlacementTerms],
    claims: Sequence[ValidatedClaim],
) -> str:
    """Compute a deterministic SHA-256 fingerprint over all operative evidence and resolved terms."""
    payload = {
        "rule_version": PHASE4_RULE_VERSION,
        "case_id": case.case_id,
        "campaign_id": case.request.campaign_id,
        "as_of": case.as_of.isoformat(),
        "budget_cents": budget_cents,
        "objective": case.request.objective,
        "success_event": case.request.success_event,
        "secondary_metric": case.request.secondary_metric,
        "secondary_operator": case.request.secondary_operator,
        "secondary_limit_pct": str(case.request.secondary_limit_pct),
        "placements": [
            {
                "ad_id": p.ad_id,
                "scope_id": p.scope_id,
                "eligible": p.scope_eligible,
                "scope_max_cents": p.scope_max_spend_cents,
                "ad_max_cents": p.ad_max_spend_cents,
                "remaining_capacity": p.remaining_capacity,
                "block_cents": p.indivisible_block_cents,
                "min_cents": p.min_allocation_cents,
                "contribution": str(p.signed_contribution_usd) if p.signed_contribution_usd is not None else None,
                "inc_incl": p.contribution_includes_incentive,
                "incentive": str(p.incentive_cost_usd) if p.incentive_cost_usd is not None else None,
                "exclusive_groups": list(p.exclusive_group_ids),
                "mandatory": p.mandatory_rollout,
                "tie_pref": p.tie_preference_rank,
                "creative_blocked": p.creative_blocked,
                "creative_pending": list(p.creative_pending_requirements),
                "unresolved": list(p.unresolved_obligations),
                "sources": list(p.supporting_source_ids),
            }
            for p in placements
        ],
        "claims": [
            {
                "id": vc.claim.claim_id,
                "type": vc.claim.claim_type,
                "src": vc.claim.source_id,
                "field": vc.claim.source_field,
                "quote": vc.claim.exact_quote,
                "unit": vc.claim.unit,
                "val": str(vc.claim.value),
                "scope": vc.claim.scope_id,
                "ad": vc.claim.ad_id,
                "slot": vc.claim.slot_id,
                "meta": list(vc.claim.metadata),
            }
            for vc in sorted(claims, key=lambda c: c.claim.claim_id)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_terms(
    case: CaseEvidence,
    *,
    performance: CasePerformanceReport | None = None,
    claims: Sequence[ClauseClaim] = (),
) -> ResolvedTerms:
    """Resolve structured and cited operating terms for every client placement in `case`.

    Public entry point for `code/policy/terms.py`. Pure and deterministic:
    reordering input claims or underlying snapshots produces identical terms
    and an identical `input_fingerprint`.
    """
    perf = (
        validate_performance_report(case, performance)
        if performance is not None
        else reconstruct_performance(case)
    )
    req = case.request
    budget_cents = usd_to_exact_cents(req.budget_usd, context=f"case={case.case_id}.budget_usd")

    # Validate client scopes and compute scope-level spend caps (`None` = no invented cap).
    scope_cap_map: dict[str, int | None] = {}
    client_scope_ids: set[str] = set()
    for sc in sorted(case.client_scopes, key=lambda s: s.scope_id):
        if sc.is_peer or sc.case_id != case.case_id:
            raise TermValidationError(f"case={case.case_id}: foreign or peer scope {sc.scope_id!r} in client_scopes.")
        client_scope_ids.add(sc.scope_id)
        scope_cap_map[sc.scope_id] = (
            usd_to_exact_cents(sc.max_spend_usd, context=f"scope={sc.scope_id}.max_spend_usd")
            if sc.max_spend_usd is not None
            else None
        )

    client_ad_ids = {p.ad_id for p in perf.placements}
    client_placements = {(p.ad_id, p.scope_id) for p in perf.placements}

    # Validate every cited ClauseClaim against provenance, parent binding, quote, unit, and cutoff.
    seen_claim_ids: set[str] = set()
    validated_claims: list[ValidatedClaim] = []
    for cl in sorted(claims, key=lambda c: c.claim_id):
        if cl.claim_id in seen_claim_ids:
            raise TermValidationError(f"case={case.case_id}: duplicate claim_id {cl.claim_id!r}.")
        seen_claim_ids.add(cl.claim_id)
        validated_claims.append(
            _validate_claim(
                case,
                cl,
                client_scope_ids=client_scope_ids,
                client_ad_ids=client_ad_ids,
                client_placements=client_placements,
            )
        )

    # Resolve every LimitGroup for `(scope_id, ad_id)` pairs.
    limit_res_by_pair: dict[tuple[str, str], LimitResolution] = {}
    for lg in sorted(case.ad_limits, key=lambda g: (g.scope_id, g.ad_id)):
        if lg.scope_id not in client_scope_ids:
            raise TermValidationError(f"case={case.case_id}: LimitGroup scope {lg.scope_id!r} not in client_scopes.")
        limit_res_by_pair[(lg.scope_id, lg.ad_id)] = _resolve_limit_group(case, lg)

    # Global (case-level) language/market claims
    case_language_claims = [
        vc for vc in validated_claims if vc.claim.claim_type == "language_requirement" and vc.claim.scope_id is None
    ]
    case_market_claims = [
        vc for vc in validated_claims if vc.claim.claim_type == "named_market" and vc.claim.scope_id is None
    ]

    case_unresolved: list[str] = []
    placement_terms_list: list[PlacementTerms] = []

    for pl in sorted(perf.placements, key=lambda p: (p.scope_id, p.ad_id)):
        lg_res = limit_res_by_pair.get((pl.scope_id, pl.ad_id))

        # Collect claims targeting this placement (exact match or broadcast to scope/ad/case).
        pl_claims = [
            vc
            for vc in validated_claims
            if vc.claim.claim_type != "test_slot_term"
            and (vc.claim.scope_id is None or vc.claim.scope_id == pl.scope_id)
            and (vc.claim.ad_id is None or vc.claim.ad_id == pl.ad_id)
        ]

        block_cents: int | None = None
        min_alloc_cents: int | None = None
        signed_contrib: Decimal | None = req.outcome_value_usd
        contrib_incl_inc = False
        incentive_usd: Decimal | None = req.incentive_cost_usd
        excl_groups: list[str] = []
        mandatory = False
        tie_pref: int | None = None
        creative_blocked = False
        creative_pending: list[str] = []
        lang_mismatches: list[str] = []
        mkt_mismatches: list[str] = []
        pl_unresolved: list[str] = []

        if lg_res is not None and lg_res.has_conflict:
            pl_unresolved.append(f"conflicting_active_ad_limits:{list(lg_res.conflicting_limit_ids)}")

        for vc in pl_claims:
            cl = vc.claim
            if cl.claim_type == "indivisible_block":
                bc = usd_to_exact_cents(cl.value, context=f"claim={cl.claim_id}")  # type: ignore[arg-type]
                if block_cents is not None and block_cents != bc:
                    pl_unresolved.append(f"conflicting_indivisible_block_prices:{block_cents}_vs_{bc}")
                else:
                    block_cents = bc
            elif cl.claim_type == "min_allocation":
                mc = usd_to_exact_cents(cl.value, context=f"claim={cl.claim_id}")  # type: ignore[arg-type]
                min_alloc_cents = max(min_alloc_cents, mc) if min_alloc_cents is not None else mc
            elif cl.claim_type == "signed_contribution":
                sc_val = cl.value  # validated finite Decimal
                # [PHASE4-FIX-1.4] Reject/withhold conflicting signed_contribution claims
                # regardless of whether `req.outcome_value_usd` was already set.
                if signed_contrib is not None and signed_contrib != sc_val:
                    prev_sc = signed_contrib
                    signed_contrib = None
                    pl_unresolved.append(f"conflicting_signed_contributions:{prev_sc}_vs_{sc_val}")
                else:
                    signed_contrib = sc_val  # type: ignore[assignment]
                    contrib_incl_inc = (cl.get_meta("includes_incentive", "false") or "").lower() == "true"
            elif cl.claim_type == "incentive_cost":
                if incentive_usd is not None and incentive_usd != cl.value:
                    prev_inc = incentive_usd
                    incentive_usd = None
                    pl_unresolved.append(f"conflicting_incentive_costs:{prev_inc}_vs_{cl.value}")
                else:
                    incentive_usd = cl.value  # type: ignore[assignment]
            elif cl.claim_type == "at_most_one_group":
                gid = str(cl.value)
                if gid not in excl_groups:
                    excl_groups.append(gid)
            elif cl.claim_type == "mandatory_rollout":
                if cl.value is True:
                    mandatory = True
            elif cl.claim_type == "tie_preference":
                if isinstance(cl.value, int):
                    tie_pref = cl.value
                else:
                    tie_pref = int(cl.get_meta("priority", "0") or "0")
            elif cl.claim_type == "creative_restriction":
                status_meta = (cl.get_meta("status", "blocked") or "blocked").lower()
                if status_meta == "pending":
                    creative_pending.append(f"pending_creative_inspection:{cl.claim_id}:{cl.value}")
                    pl_unresolved.append(f"pending_creative_requirement:{cl.claim_id}")
                elif cl.value is True or status_meta == "blocked":
                    creative_blocked = True

        # Check language requirements against scope.language (copy language remains separate & unverified in Phase 4).
        for vc in case_language_claims + [
            c for c in pl_claims if c.claim.claim_type == "language_requirement" and c.claim.scope_id == pl.scope_id
        ]:
            req_lang = str(vc.claim.value).strip().lower()
            sc_lang = (pl.scope.language or "").strip().lower()
            if not sc_lang:
                pl_unresolved.append(f"unspecified_scope_language_for_requirement:{vc.claim.value}")
            elif req_lang not in sc_lang and sc_lang not in req_lang:
                lang_mismatches.append(f"scope_language_mismatch:required={vc.claim.value},actual={pl.scope.language}")

        # Check named market requirements against scope.region / scope.country.
        for vc in case_market_claims + [
            c for c in pl_claims if c.claim.claim_type == "named_market" and c.claim.scope_id == pl.scope_id
        ]:
            req_mkt = str(vc.claim.value).strip().lower()
            if req_mkt not in pl.scope.region.strip().lower() and req_mkt not in pl.scope.country.strip().lower():
                mkt_mismatches.append(f"market_mismatch:required={vc.claim.value},actual={pl.scope.country}/{pl.scope.region}")

        if req.objective == "net_value" and signed_contrib is None:
            pl_unresolved.append("missing_signed_contribution_for_net_value")

        ad_cap_cents = lg_res.active_max_spend_cents if lg_res is not None else None
        rem_cap = lg_res.active_remaining_capacity if lg_res is not None else None
        future_ids = lg_res.announced_future_limit_ids if lg_res is not None else ()

        supp_ids = set(pl.supporting_source_ids)
        if lg_res is not None:
            for alid in lg_res.concurrent_active_limit_ids:
                supp_ids.add(alid)
            if lg_res.active_limit_id is not None:
                supp_ids.add(lg_res.active_limit_id)
        for vc in pl_claims:
            supp_ids.add(vc.claim.source_id)
        # Keep announced future limit IDs strictly OUT of current spend supporting_source_ids!
        supp_ids.difference_update(future_ids)

        if pl_unresolved:
            for u in pl_unresolved:
                case_unresolved.append(f"({pl.ad_id},{pl.scope_id}):{u}")

        placement_terms_list.append(
            PlacementTerms(
                case_id=case.case_id,
                ad_id=pl.ad_id,
                scope_id=pl.scope_id,
                scope=pl.scope,
                scope_eligible=pl.scope_eligible,
                scope_max_spend_cents=scope_cap_map[pl.scope_id],
                limit_resolution=lg_res,
                ad_max_spend_cents=ad_cap_cents,
                remaining_capacity=rem_cap,
                indivisible_block_cents=block_cents,
                min_allocation_cents=min_alloc_cents,
                signed_contribution_usd=signed_contrib,
                contribution_includes_incentive=contrib_incl_inc,
                incentive_cost_usd=incentive_usd,
                exclusive_group_ids=tuple(sorted(excl_groups)),
                mandatory_rollout=mandatory,
                tie_preference_rank=tie_pref,
                creative_blocked=creative_blocked,
                creative_pending_requirements=tuple(creative_pending),
                language_mismatch_reasons=tuple(dict.fromkeys(lang_mismatches)),
                market_mismatch_reasons=tuple(dict.fromkeys(mkt_mismatches)),
                unresolved_obligations=tuple(dict.fromkeys(pl_unresolved)),
                validated_claims=tuple(pl_claims),
                supporting_source_ids=tuple(sorted(supp_ids)),
                future_announcement_ids=future_ids,
            )
        )

    placements_tuple = tuple(placement_terms_list)
    validated_tuple = tuple(validated_claims)
    fingerprint = _compute_terms_fingerprint(case, budget_cents, placements_tuple, validated_tuple)

    return ResolvedTerms(
        case_id=case.case_id,
        campaign_id=req.campaign_id,
        as_of=case.as_of,
        rule_version=PHASE4_RULE_VERSION,
        budget_cents=budget_cents,
        objective=req.objective,
        success_event=req.success_event,
        secondary_metric=req.secondary_metric,
        secondary_operator=req.secondary_operator,
        secondary_limit_pct=req.secondary_limit_pct,
        placements=placements_tuple,
        scope_max_spend_cents=tuple(sorted(scope_cap_map.items())),
        empty_scope_ids=tuple(sorted(case.empty_scope_ids)),
        validated_claims=validated_tuple,
        unresolved_obligations=tuple(dict.fromkeys(case_unresolved)),
        input_fingerprint=fingerprint,
    )


def validate_resolved_terms(
    case: CaseEvidence,
    terms: ResolvedTerms,
    *,
    performance: CasePerformanceReport | None = None,
    claims: Sequence[ClauseClaim] | None = None,
) -> ResolvedTerms:
    """[PHASE4-STEP3-1] Independently verify a caller-supplied `ResolvedTerms` against `case`.

    Bug prevented: previously `evaluate_options` only checked `terms.case_id` and
    `terms.as_of`, trusting tampered `budget_cents`, `objective`, `ad_max_spend_cents`,
    `placements`, `validated_claims`, or stale/altered `input_fingerprint`.
    Fix: re-derive canonical `ResolvedTerms` from `case` (and validated `performance`)
    and require exact equality across every operative field, claim, placement,
    source lineage, and canonical SHA-256 `input_fingerprint`.
    """
    if not isinstance(terms, ResolvedTerms):
        raise TermValidationError(f"Expected ResolvedTerms, got {type(terms).__name__}.")
    raw_claims: Sequence[ClauseClaim] = (
        claims if claims is not None else tuple(vc.claim for vc in terms.validated_claims)
    )
    expected = resolve_terms(case, performance=performance, claims=raw_claims)
    if terms != expected:
        raise TermValidationError(
            f"case={case.case_id}: supplied ResolvedTerms does not match canonical case terms "
            f"(budget={terms.budget_cents} vs {expected.budget_cents}, "
            f"objective={terms.objective!r} vs {expected.objective!r}, "
            f"fingerprint={terms.input_fingerprint[:12]} vs {expected.input_fingerprint[:12]})."
        )
    return terms
