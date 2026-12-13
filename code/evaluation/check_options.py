"""Phase 4 independent exhaustive oracle, negative controls, and all-input term diagnostics.

Purpose:
    Independently prove the exactness and constraint integrity of Phase 4
    (`policy/terms.py`, `policy/bounds.py`, `policy/allocation.py`,
    `policy/feasibility.py`) via:
      1. A reproducible 1,000-instance exhaustive brute-force reference oracle
         (`--oracle 1000`, default seed `20261213`) written directly from raw
         fixture specifications without reusing production solver, constraint,
         tie, or scoring helpers.
      2. Six targeted negative controls (1-cent imbalance, shared-cap breach
         while balanced, funding a blocked option, doubling a test fee,
         omitting review time, substituting a feasible inferior booking).
      3. A read-only diagnostic across all 537 competition requests reporting
         structured term coverage, unresolved obligations, and zero cap/balance
         breaches (never decoding hold-out answers).
      4. A development-only worked trace on `case_01` for diagnostic review.

Inputs:
    Read-only `dataset/` and `code/evaluation/split.json` (dev IDs only for the
    worked trace; hold-out answers are never decoded).

Outputs:
    Deterministic CLI summary and exit code `0` iff 1,000/1,000 exhaustive
    optima match, all 6 negative controls are caught, and zero cap/balance
    breaches occur across all 537 inputs. Nonzero exit on any failure, zero or
    invalid `--oracle` count, or exception.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from context.case import (
    CaseEvidence,
    ClientDeliveryBundle,
    EvidenceStore,
    LimitGroup,
)
from context.provenance import CaseProvenanceIndex, ProvenanceRecord
from load.models import (
    AdLimitRecord,
    AdRecord,
    BriefRecord,
    DeliveryRecord,
    OutcomeSnapshot,
    RequestRecord,
    ScopeRecord,
    SecondarySnapshot,
)
from policy.allocation import (
    AllocationLine,
    evaluate_options,
    validate_allocation_plan,
)
from policy.feasibility import (
    TestFeasibilityReport,
    TestSlotSpec,
    TestSlotVerdict,
    evaluate_test_slots,
)
from policy.terms import ClauseClaim, ResolvedTerms, resolve_terms

DEFAULT_SEED = 20261213
ORACLE_FAMILIES = (
    "divisible_shared_caps",
    "indivisible_blocks_greedy_trap",
    "mixed_exclusive_and_mandatory",
    "true_ties_and_preferences",
    "uncertainty_and_exclusions",
    "empty_and_zero_budget",
)


@dataclass(frozen=True)
class _OracleItemSpec:
    """Raw fixture specification for one placement in a generated oracle instance."""

    ad_id: str
    scope_id: str
    scope_eligible: bool
    hist_spend_usd: int
    hist_outcomes: int
    sec_num: int | None
    sec_den: int
    sec_pending_u: int | None = None
    sec_pending_k: int | None = None
    ad_cap_usd: int | None = None
    rem_cap_units: int | None = None
    block_usd: int | None = None
    min_alloc_usd: int | None = None
    exclusive_group: str | None = None
    mandatory: bool = False
    tie_pref: int | None = None
    creative_blocked: bool = False


@dataclass(frozen=True)
class _OracleInstanceSpec:
    """Complete raw specification for one small bounded exhaustive oracle instance."""

    index: int
    family: str
    objective: str
    budget_usd: int
    outcome_value_usd: int | None
    incentive_usd: int | None
    secondary_operator: str
    secondary_limit_pct: int
    scope_caps_usd: dict[str, int | None]
    items: tuple[_OracleItemSpec, ...]


def _build_case_and_claims_from_spec(spec: _OracleInstanceSpec) -> tuple[CaseEvidence, list[ClauseClaim]]:
    """Construct a valid in-memory `CaseEvidence` + cited `ClauseClaim` list from raw spec."""
    cid = f"oracle_{spec.index:04d}"
    camp = "campaign_01"
    as_of = date(2026, 6, 10)
    deadline = date(2026, 6, 14)

    # Build question text containing all cited clauses verbatim so ClauseClaim verification passes cleanly.
    q_parts = [f"Oracle instance {spec.index} ({spec.family})."]
    claims: list[ClauseClaim] = []
    for idx, it in enumerate(spec.items):
        if it.block_usd is not None:
            clause = f"Placement ({it.ad_id},{it.scope_id}) requires fixed block ${it.block_usd}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_blk_{idx}",
                    claim_type="indivisible_block",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="USD",
                    value=Decimal(it.block_usd),
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.min_alloc_usd is not None:
            clause = f"Placement ({it.ad_id},{it.scope_id}) minimum spend ${it.min_alloc_usd}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_min_{idx}",
                    claim_type="min_allocation",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="USD",
                    value=Decimal(it.min_alloc_usd),
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.exclusive_group is not None:
            clause = f"Placement ({it.ad_id},{it.scope_id}) belongs to exclusive group {it.exclusive_group}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_ex_{idx}",
                    claim_type="at_most_one_group",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="text",
                    value=it.exclusive_group,
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.mandatory:
            clause = f"Placement ({it.ad_id},{it.scope_id}) is mandatory rollout."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_man_{idx}",
                    claim_type="mandatory_rollout",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="boolean",
                    value=True,
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.tie_pref is not None:
            clause = f"Placement ({it.ad_id},{it.scope_id}) tie preference priority {it.tie_pref}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_pref_{idx}",
                    claim_type="tie_preference",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="count",
                    value=it.tie_pref,
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.creative_blocked:
            clause = f"Placement ({it.ad_id},{it.scope_id}) creative restricted."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_cr_{idx}",
                    claim_type="creative_restriction",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="boolean",
                    value=True,
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                )
            )
        if it.sec_pending_u is not None and it.sec_pending_k is not None:
            clause = (
                f"Placement ({it.ad_id},{it.scope_id}) cohort N={it.sec_den}, "
                f"unresolved u={it.sec_pending_u}, known k={it.sec_pending_k}."
            )
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"cl_unc_{idx}",
                    claim_type="uncertainty_cohort",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="count",
                    value=it.sec_pending_u,
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                    metadata=(
                        ("denominator_n", str(it.sec_den)),
                        ("unresolved_u", str(it.sec_pending_u)),
                        ("known_events_k", str(it.sec_pending_k)),
                        ("requires_worst_case", "true"),
                    ),
                )
            )

    question = " ".join(q_parts)
    req = RequestRecord(
        case_id=cid,
        campaign_id=camp,
        origin="scored",
        source_file="oracle_synthetic.csv",
        row_number=spec.index + 2,
        question=question,
        as_of=as_of,
        decision_deadline=deadline,
        budget_usd=Decimal(spec.budget_usd),
        objective=spec.objective,
        success_event="order",
        outcome_value_usd=Decimal(spec.outcome_value_usd) if spec.outcome_value_usd is not None else None,
        incentive_cost_usd=Decimal(spec.incentive_usd) if spec.incentive_usd is not None else None,
        secondary_metric="sec_rate",
        secondary_operator=spec.secondary_operator,
        secondary_limit_pct=Decimal(spec.secondary_limit_pct),
        raw_fields=(),
    )
    brief = BriefRecord(campaign_id=camp, relative_path="campaign_briefs/o.md", title="Oracle", text=f"# O\n`{camp}`\n")

    prov_recs: list[ProvenanceRecord] = [
        ProvenanceRecord(cid, f"request:{cid}", "request", "oracle.csv", "requests", (cid,), ()),
        ProvenanceRecord(camp, f"brief:{camp}", "brief", "o.md", "brief", (camp,), (("case_id", cid),)),
    ]

    scopes_by_id: dict[str, ScopeRecord] = {}
    for sid, cap in sorted(spec.scope_caps_usd.items()):
        elig = 1 if any(it.scope_id == sid and it.scope_eligible for it in spec.items) else 0
        sc = ScopeRecord(
            scope_id=sid,
            case_id=cid,
            country="US",
            region="Boston",
            audience="adults",
            platform="Facebook",
            channel="feed",
            device="mobile",
            os="iOS",
            language="en-US",
            age_band="18+",
            eligible=elig,
            max_spend_usd=Decimal(cap) if cap is not None else None,
            is_peer=False,
        )
        scopes_by_id[sid] = sc
        prov_recs.append(
            ProvenanceRecord(sid, f"scope:{sid}", "scope", "case_scopes.sqlite", "case_scopes", (sid,), (("case_id", cid),))
        )

    bundles: list[ClientDeliveryBundle] = []
    limit_groups: list[LimitGroup] = []
    seen_ads: set[str] = set()

    for idx, it in enumerate(spec.items):
        did = f"d_{spec.index}_{idx}"
        oid = f"o_{spec.index}_{idx}"
        sid_rep = f"s_{spec.index}_{idx}"
        sc = scopes_by_id[it.scope_id]
        ad = AdRecord(
            ad_id=it.ad_id,
            campaign_id=camp,
            ad_copy="Ad copy",
            cta="Shop",
            raw_media_path="",
            media_assets=(),
            is_text_only=True,
            ad_source="campaign",
            brand="BrandO",
        )
        if it.ad_id not in seen_ads:
            seen_ads.add(it.ad_id)
            prov_recs.append(
                ProvenanceRecord(it.ad_id, f"ad:{it.ad_id}", "ad", "ads.sqlite", "ads", (it.ad_id,), (("case_id", cid),))
            )

        deliv = DeliveryRecord(
            delivery_id=did,
            scope_id=it.scope_id,
            ad_id=it.ad_id,
            delivery_date=date(2026, 6, 5),
            impressions=1000,
            clicks=50,
            interactions=60,
            video_starts=None,
            spend_usd=Decimal(it.hist_spend_usd),
        )
        out_snap = OutcomeSnapshot(
            report_id=oid,
            delivery_id=did,
            event="order",
            stage="outcome",
            count=it.hist_outcomes,
            reported_on=date(2026, 6, 8),
            settles_on=None,
            measurement_definition=None,
        )
        sec_snap = SecondarySnapshot(
            report_id=sid_rep,
            delivery_id=did,
            metric="sec_rate",
            numerator=it.sec_num,
            denominator=it.sec_den,
            window_days=7,
            reported_on=date(2026, 6, 9),
            settles_on=date(2026, 6, 15) if it.sec_num is None else None,
        )
        prov_recs.append(
            ProvenanceRecord(
                did, f"delivery:{did}", "delivery", "delivery_report.sqlite", "delivery_report",
                (did,), (("case_id", cid), ("scope_id", it.scope_id), ("ad_id", it.ad_id)),
                delivery_date=deliv.delivery_date,
            )
        )
        prov_recs.append(
            ProvenanceRecord(
                oid, f"outcome_report:{oid}", "outcome_report", "outcome_reports.sqlite", "outcome_reports",
                (oid,), (("delivery_id", did),), reported_on=out_snap.reported_on,
            )
        )
        prov_recs.append(
            ProvenanceRecord(
                sid_rep, f"secondary_report:{sid_rep}", "secondary_report", "secondary_reports.sqlite", "secondary_reports",
                (sid_rep,), (("delivery_id", did),), reported_on=sec_snap.reported_on,
            )
        )
        bundles.append(
            ClientDeliveryBundle(
                delivery=deliv,
                scope=sc,
                ad=ad,
                qualifying_outcome_history=(out_snap,),
                funnel_outcome_histories=(),
                other_outcome_histories=(),
                requested_secondary_histories=((7, (sec_snap,)),),
                other_secondary_histories=(),
                video_segments=(),
            )
        )
        if it.ad_cap_usd is not None or it.rem_cap_units is not None:
            lid = f"lim_{spec.index}_{idx}"
            lim = AdLimitRecord(
                limit_id=lid,
                scope_id=it.scope_id,
                ad_id=it.ad_id,
                max_spend_usd=Decimal(it.ad_cap_usd) if it.ad_cap_usd is not None else None,
                remaining_capacity=it.rem_cap_units,
                effective_on=as_of,
                reported_on=as_of,
                reason="Active placement limit.",
            )
            limit_groups.append(
                LimitGroup(
                    scope_id=it.scope_id,
                    ad_id=it.ad_id,
                    active_limits=(lim,),
                    announced_future_limits=(),
                    has_same_day_publication_tie=False,
                    has_unresolved_conflict=False,
                )
            )
            prov_recs.append(
                ProvenanceRecord(
                    lid, f"ad_limit:{lid}", "ad_limit", "ad_limits.sqlite", "ad_limits",
                    (lid,), (("case_id", cid), ("scope_id", it.scope_id), ("ad_id", it.ad_id)),
                    reported_on=as_of, effective_on=as_of,
                )
            )

    case = CaseEvidence(
        case_id=cid,
        request=req,
        brief=brief,
        as_of=as_of,
        client_scopes=tuple(scopes_by_id.values()),
        eligible_scope_ids=tuple(sorted(s.scope_id for s in scopes_by_id.values() if s.eligible == 1)),
        ineligible_scope_ids=tuple(sorted(s.scope_id for s in scopes_by_id.values() if s.eligible != 1)),
        empty_scope_ids=(),
        deliveries=tuple(bundles),
        ad_limits=tuple(limit_groups),
        comparisons=(),
        peer_deliveries=(),
        provenance=CaseProvenanceIndex(cid, prov_recs),
        flags=(),
    )
    return case, claims


def _independent_oracle_solve(
    spec: _OracleInstanceSpec,
    *,
    excluded_pair: tuple[str, str] | None = None,
) -> tuple[dict[tuple[str, str], int], Fraction]:
    """Completely independent brute-force enumerator over integer-dollar grid (`$1 = 100c`).

    Written directly from raw `_OracleInstanceSpec` without importing ANY
    production constraint, scoring, tie, or solver function.
    """
    items = [it for it in spec.items if (it.ad_id, it.scope_id) != excluded_pair]

    # Step 1: Independently determine per-item eligibility and exact objective contribution per dollar
    def _item_eligible_and_rate(it: _OracleItemSpec) -> tuple[bool, Fraction | None, Fraction | None]:
        if not it.scope_eligible or it.creative_blocked:
            return False, None, None
        sc_cap = spec.scope_caps_usd[it.scope_id]
        if sc_cap is not None and sc_cap == 0:
            return False, None, None
        if it.ad_cap_usd is not None and it.ad_cap_usd == 0:
            return False, None, None
        if it.rem_cap_units is not None and it.rem_cap_units == 0:
            return False, None, None

        # Independent secondary check (exact Fraction)
        lim_f = Fraction(spec.secondary_limit_pct, 1)
        if it.sec_num is not None:
            if it.sec_den <= 0:
                return False, None, None
            rate = Fraction(100 * it.sec_num, it.sec_den)
            passes = (rate <= lim_f) if spec.secondary_operator == "<=" else (rate >= lim_f)
            if not passes:
                return False, None, None
        elif it.sec_pending_u is not None and it.sec_pending_k is not None and it.sec_den > 0:
            # Independent worst-case fixed-cohort check
            if spec.secondary_operator == "<=":
                wc = Fraction(100 * (it.sec_pending_k + it.sec_pending_u), it.sec_den)
                if not (wc <= lim_f):
                    return False, None, None
            else:
                wc = Fraction(100 * it.sec_pending_k, it.sec_den)
                if not (wc >= lim_f):
                    return False, None, None
        else:
            return False, None, None

        # Independent primary rate / block forecast
        if it.hist_spend_usd <= 0:
            return False, None, None
        if it.block_usd is not None:
            if it.block_usd > spec.budget_usd:
                return False, None, None
            if sc_cap is not None and it.block_usd > sc_cap:
                return False, None, None
            if it.ad_cap_usd is not None and it.block_usd > it.ad_cap_usd:
                return False, None, None
            proj_q = (Fraction(it.block_usd * it.hist_outcomes, it.hist_spend_usd)).__floor__()
            if spec.objective == "net_value":
                if spec.outcome_value_usd is None:
                    return False, None, None
                eff_v = spec.outcome_value_usd - (spec.incentive_usd or 0)
                nv = Fraction(proj_q * eff_v - it.block_usd, 1)
                if nv <= 0 and not it.mandatory:
                    return False, None, None
                return True, None, nv
            if proj_q <= 0:
                return False, None, None
            return True, None, Fraction(proj_q, 1)

        if spec.objective in ("cost_per_outcome", "max_confirmed_outcomes"):
            if it.hist_outcomes <= 0:
                return False, None, None
            return True, Fraction(it.hist_outcomes, it.hist_spend_usd), None

        if spec.outcome_value_usd is None:
            return False, None, None
        eff_v = spec.outcome_value_usd - (spec.incentive_usd or 0)
        nv_rate = Fraction(it.hist_outcomes * eff_v - it.hist_spend_usd, it.hist_spend_usd)
        if nv_rate <= 0 and not it.mandatory:
            return False, None, None
        return True, nv_rate, None

    item_info = [_item_eligible_and_rate(it) for it in items]
    # If any mandatory item is ineligible -> no feasible positive plan
    if any(it.mandatory and not info[0] for it, info in zip(items, item_info)):
        return {}, Fraction(0)

    # Step 2: Build domain of permitted integer-dollar values for each item and enumerate ALL vectors!
    domains: list[list[int]] = []
    for it, (elig, div_rate, blk_val) in zip(items, item_info):
        if not elig:
            domains.append([0])
            continue
        sc_cap = spec.scope_caps_usd[it.scope_id]
        hi = spec.budget_usd
        if sc_cap is not None:
            hi = min(hi, sc_cap)
        if it.ad_cap_usd is not None:
            hi = min(hi, it.ad_cap_usd)
        if it.block_usd is not None:
            dom = [it.block_usd] if it.mandatory else [0, it.block_usd]
            domains.append([v for v in dom if v <= hi])
        else:
            lo = it.min_alloc_usd if it.min_alloc_usd is not None else 1
            pos = list(range(lo, hi + 1))
            domains.append(pos if it.mandatory else [0] + pos)

    best_vec: tuple[int, ...] | None = None
    best_obj: Fraction | None = None
    best_spend = spec.budget_usd + 1
    best_tkey: tuple[tuple[int, int, str, str], ...] = ()

    for vec in itertools.product(*domains):
        tot_spend = sum(vec)
        if tot_spend > spec.budget_usd:
            continue
        # Check shared scope caps & exclusive groups
        sc_spend: dict[str, int] = defaultdict(int)
        used_groups: set[str] = set()
        valid = True
        obj = Fraction(0)
        tkey_list: list[tuple[int, int, str, str, int]] = []
        for val, it, (elig, div_rate, blk_val) in zip(vec, items, item_info):
            if val == 0:
                continue
            sc_spend[it.scope_id] += val
            sc_cap = spec.scope_caps_usd[it.scope_id]
            if sc_cap is not None and sc_spend[it.scope_id] > sc_cap:
                valid = False
                break
            if it.exclusive_group is not None:
                if it.exclusive_group in used_groups:
                    valid = False
                    break
                used_groups.add(it.exclusive_group)
            if it.block_usd is not None:
                assert blk_val is not None
                obj += blk_val
            else:
                assert div_rate is not None
                obj += Fraction(val) * div_rate
            pf = 0 if it.tie_pref is not None else 1
            pv = it.tie_pref if it.tie_pref is not None else 0
            tkey_list.append((pf, pv, it.scope_id, it.ad_id, -val))

        if not valid:
            continue
        # Canonical tie rule: higher preference rank / earlier (scope_id, ad_id) gets more dollars first.
        tkey = tuple(sorted(tkey_list))
        if best_obj is None or obj > best_obj:
            best_obj = obj
            best_vec = vec
            best_spend = tot_spend
            best_tkey = tkey
        elif obj == best_obj:
            if tot_spend < best_spend or (tot_spend == best_spend and tkey < best_tkey):
                best_vec = vec
                best_spend = tot_spend
                best_tkey = tkey

    if best_vec is None or best_obj is None:
        return {}, Fraction(0)
    out = {
        (it.ad_id, it.scope_id): val * 100
        for val, it in zip(best_vec, items)
        if val > 0
    }
    return out, best_obj


def _generate_oracle_instance(idx: int, rng: random.Random) -> _OracleInstanceSpec:
    """Generate one deterministic bounded instance across the 6 required oracle families."""
    family = ORACLE_FAMILIES[idx % len(ORACLE_FAMILIES)]
    obj = rng.choice(("cost_per_outcome", "max_confirmed_outcomes", "net_value"))
    op = rng.choice(("<=", ">="))
    lim = rng.choice((10, 20)) if op == "<=" else rng.choice((70, 80))
    ov = rng.choice((4, 6, 8)) if obj == "net_value" else None
    inc = rng.choice((None, 1)) if obj == "net_value" else None

    if family == "empty_and_zero_budget":
        budget = 0 if idx % 2 == 0 else rng.randint(4, 8)
        items = (
            _OracleItemSpec("ad_1", "sc_inelig", False if budget > 0 else True, 10, 5, 1, 20),
            _OracleItemSpec("ad_2", "sc_1", True, 10, 5, 19 if op == "<=" else 1, 20),
        )
        return _OracleInstanceSpec(idx, family, obj, budget, ov, inc, op, lim, {"sc_inelig": 8, "sc_1": 8}, items)

    if family == "indivisible_blocks_greedy_trap":
        budget = rng.choice((6, 7, 8))
        # Classic greedy-trap structure: two smaller blocks vs one larger block
        items = (
            _OracleItemSpec("ad_1", "sc_1", True, 5, rng.randint(4, 6), 1 if op == "<=" else 19, 20, block_usd=5),
            _OracleItemSpec("ad_2", "sc_1", True, 3, rng.randint(3, 5), 1 if op == "<=" else 19, 20, block_usd=3),
            _OracleItemSpec("ad_3", "sc_2", True, 3, rng.randint(3, 5), 1 if op == "<=" else 19, 20, block_usd=3),
        )
        return _OracleInstanceSpec(idx, family, obj, budget, ov, inc, op, lim, {"sc_1": 6, "sc_2": 6}, items)

    if family == "mixed_exclusive_and_mandatory":
        budget = rng.randint(6, 9)
        items = (
            _OracleItemSpec("ad_1", "sc_1", True, 4, rng.randint(2, 5), 1 if op == "<=" else 19, 20, block_usd=3, exclusive_group="g1"),
            _OracleItemSpec("ad_2", "sc_1", True, 4, rng.randint(2, 5), 1 if op == "<=" else 19, 20, block_usd=4, exclusive_group="g1"),
            _OracleItemSpec("ad_3", "sc_2", True, 4, rng.randint(2, 5), 1 if op == "<=" else 19, 20, min_alloc_usd=2, ad_cap_usd=4),
        )
        return _OracleInstanceSpec(idx, family, obj, budget, ov, inc, op, lim, {"sc_1": 5, "sc_2": 5}, items)

    if family == "true_ties_and_preferences":
        budget = rng.randint(3, 6)
        q_tie = rng.randint(3, 5)
        use_pref = (idx // len(ORACLE_FAMILIES)) % 2 == 0
        items = (
            _OracleItemSpec("ad_1", "sc_1", True, 4, q_tie, 1 if op == "<=" else 19, 20, ad_cap_usd=4, tie_pref=(2 if use_pref else None)),
            _OracleItemSpec("ad_2", "sc_2", True, 4, q_tie, 1 if op == "<=" else 19, 20, ad_cap_usd=4, tie_pref=(1 if use_pref else None)),
            _OracleItemSpec("ad_3", "sc_1", True, 4, max(1, q_tie - 1), 1 if op == "<=" else 19, 20, ad_cap_usd=4),
        )
        return _OracleInstanceSpec(idx, family, obj, budget, ov, inc, op, lim, {"sc_1": 5, "sc_2": 5}, items)

    if family == "uncertainty_and_exclusions":
        budget = rng.randint(5, 8)
        # Fixed cohort N=20, u=2; guaranteed vs indeterminate vs blocked
        k_guar = 0 if op == "<=" else 18
        k_indet = 2 if op == "<=" else 15
        items = (
            _OracleItemSpec("ad_1", "sc_1", True, 4, rng.randint(3, 6), None, 20, sec_pending_u=2, sec_pending_k=k_guar, ad_cap_usd=4),
            _OracleItemSpec("ad_2", "sc_1", True, 4, rng.randint(4, 7), None, 20, sec_pending_u=2, sec_pending_k=k_indet, ad_cap_usd=4),
            _OracleItemSpec("ad_3", "sc_2", True, 4, rng.randint(3, 6), 1 if op == "<=" else 19, 20, rem_cap_units=0),
            _OracleItemSpec("ad_4", "sc_2", True, 4, rng.randint(2, 5), 1 if op == "<=" else 19, 20, ad_cap_usd=4),
        )
        return _OracleInstanceSpec(idx, family, obj, budget, ov, inc, op, lim, {"sc_1": 5, "sc_2": 5}, items)

    # Default: divisible_shared_caps
    budget = rng.randint(5, 9)
    items = (
        _OracleItemSpec("ad_1", "sc_1", True, rng.choice((4, 5)), rng.randint(2, 6), 1 if op == "<=" else 19, 20, ad_cap_usd=rng.choice((3, 4, None))),
        _OracleItemSpec("ad_2", "sc_1", True, rng.choice((4, 5)), rng.randint(2, 6), 1 if op == "<=" else 19, 20, ad_cap_usd=rng.choice((3, 4, None))),
        _OracleItemSpec("ad_3", "sc_2", True, rng.choice((4, 5)), rng.randint(2, 6), 1 if op == "<=" else 19, 20, ad_cap_usd=rng.choice((3, 4, None))),
    )
    return _OracleInstanceSpec(
        idx, family, obj, budget, ov, inc, op, lim, {"sc_1": rng.randint(3, 6), "sc_2": rng.randint(3, 6)}, items
    )


def run_exhaustive_oracle(
    count: int = 1000,
    *,
    seed: int = DEFAULT_SEED,
    replay_index: int | None = None,
) -> dict[str, Any]:
    """Run `count` independent exhaustive brute-force comparisons against `evaluate_options`."""
    if count <= 0:
        raise ValueError(f"--oracle count must be positive, got {count}.")

    rng = random.Random(seed)
    family_counts: Counter[str] = Counter()
    matched = 0
    positive_optima = 0
    empty_optima = 0
    counterfactuals_checked = 0
    failures: list[str] = []

    indices = range(count)
    for idx in indices:
        spec = _generate_oracle_instance(idx, rng)
        if replay_index is not None and idx != replay_index:
            continue
        family_counts[spec.family] += 1

        try:
            case, claims = _build_case_and_claims_from_spec(spec)
            prod = evaluate_options(case, claims=claims)
            oracle_alloc, oracle_obj = _independent_oracle_solve(spec)
        except Exception as exc:
            failures.append(f"idx={idx} ({spec.family}): exception {exc!r}")
            continue

        prod_alloc = {(a.ad_id, a.scope_id): a.allocation_cents for a in prod.allocations}
        if not prod.validation.valid:
            failures.append(f"idx={idx} ({spec.family}): prod validation failed {prod.validation.violations}")
            continue
        if sum(prod_alloc.values()) + prod.unallocated_cents != spec.budget_usd * 100:
            failures.append(f"idx={idx} ({spec.family}): budget balance breach.")
            continue
        if prod.objective_value_exact != oracle_obj or prod_alloc != oracle_alloc:
            failures.append(
                f"idx={idx} ({spec.family}, obj={spec.objective}): mismatch "
                f"oracle=({oracle_alloc}, obj={oracle_obj}) vs prod=({prod_alloc}, obj={prod.objective_value_exact})"
            )
            continue

        # Verify every counterfactual winner challenge independently
        cf_ok = True
        for cf in prod.counterfactuals:
            counterfactuals_checked += 1
            cf_oracle_alloc, cf_oracle_obj = _independent_oracle_solve(
                spec, excluded_pair=(cf.removed_ad_id, cf.removed_scope_id)
            )
            cf_prod_alloc = {(a.ad_id, a.scope_id): a.allocation_cents for a in cf.alternative_allocations}
            if cf.alternative_objective_exact != cf_oracle_obj or cf_prod_alloc != cf_oracle_alloc:
                cf_ok = False
                failures.append(
                    f"idx={idx} ({spec.family}) counterfactual removing ({cf.removed_ad_id},{cf.removed_scope_id}): "
                    f"oracle=({cf_oracle_alloc},{cf_oracle_obj}) vs prod=({cf_prod_alloc},{cf.alternative_objective_exact})"
                )
                break
        if not cf_ok:
            continue

        matched += 1
        if prod_alloc:
            positive_optima += 1
        else:
            empty_optima += 1

    target = 1 if replay_index is not None else count
    return {
        "passed": len(failures) == 0 and matched == target and (replay_index is not None or (positive_optima > 0 and empty_optima > 0)),
        "grid_step_cents": 100,
        "seed": seed,
        "target_count": target,
        "matched": matched,
        "positive_optima": positive_optima,
        "empty_optima": empty_optima,
        "counterfactuals_checked": counterfactuals_checked,
        "family_counts": dict(sorted(family_counts.items())),
        "failures": failures,
    }


def _build_cent_grid_case_and_claims(
    *,
    idx: int,
    budget_cents: int,
    objective: str,
    scope_caps_cents: dict[str, int | None],
    items: tuple[dict[str, Any], ...],
) -> tuple[CaseEvidence, list[ClauseClaim]]:
    """Build an in-memory `CaseEvidence` with sub-dollar cent-denominated amounts."""
    cid = f"cent_{idx:04d}"
    camp = "campaign_01"
    as_of = date(2026, 6, 10)
    deadline = date(2026, 6, 14)

    q_parts = [f"Cent-grid instance {idx}."]
    claims: list[ClauseClaim] = []
    for i, it in enumerate(items):
        if it.get("block_cents") is not None:
            blk_usd = (Decimal(it["block_cents"]) / Decimal("100")).quantize(Decimal("0.01"))
            clause = f"Placement ({it['ad_id']},{it['scope_id']}) requires fixed block ${blk_usd}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"c_blk_{i}",
                    claim_type="indivisible_block",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="USD",
                    value=blk_usd,
                    scope_id=it["scope_id"],
                    ad_id=it["ad_id"],
                )
            )
        if it.get("tie_pref") is not None:
            clause = f"Placement ({it['ad_id']},{it['scope_id']}) tie preference priority {it['tie_pref']}."
            q_parts.append(clause)
            claims.append(
                ClauseClaim(
                    claim_id=f"c_pref_{i}",
                    claim_type="tie_preference",
                    source_id=cid,
                    source_field="request.question",
                    exact_quote=clause,
                    unit="count",
                    value=it["tie_pref"],
                    scope_id=it["scope_id"],
                    ad_id=it["ad_id"],
                )
            )

    req = RequestRecord(
        case_id=cid,
        campaign_id=camp,
        origin="scored",
        source_file="cent_grid.csv",
        row_number=idx + 2,
        question=" ".join(q_parts),
        as_of=as_of,
        decision_deadline=deadline,
        budget_usd=(Decimal(budget_cents) / Decimal("100")).quantize(Decimal("0.01")),
        objective=objective,
        success_event="order",
        outcome_value_usd=Decimal("0.20") if objective == "net_value" else None,
        incentive_cost_usd=Decimal("0.05") if objective == "net_value" else None,
        secondary_metric="sec_rate",
        secondary_operator="<=",
        secondary_limit_pct=Decimal("10"),
        raw_fields=(),
    )
    brief = BriefRecord(campaign_id=camp, relative_path="campaign_briefs/c.md", title="Cent", text=f"# C\n`{camp}`\n")
    prov_recs: list[ProvenanceRecord] = [
        ProvenanceRecord(cid, f"request:{cid}", "request", "cent.csv", "requests", (cid,), ()),
        ProvenanceRecord(camp, f"brief:{camp}", "brief", "c.md", "brief", (camp,), (("case_id", cid),)),
    ]

    scopes_by_id: dict[str, ScopeRecord] = {}
    for sid, cap_c in sorted(scope_caps_cents.items()):
        sc = ScopeRecord(
            scope_id=sid,
            case_id=cid,
            country="US",
            region="Boston",
            audience="adults",
            platform="Facebook",
            channel="feed",
            device="mobile",
            os="iOS",
            language="en-US",
            age_band="18+",
            eligible=1,
            max_spend_usd=(Decimal(cap_c) / Decimal("100")).quantize(Decimal("0.01")) if cap_c is not None else None,
            is_peer=False,
        )
        scopes_by_id[sid] = sc
        prov_recs.append(ProvenanceRecord(sid, f"scope:{sid}", "scope", "case_scopes.sqlite", "case_scopes", (sid,), (("case_id", cid),)))

    bundles: list[ClientDeliveryBundle] = []
    limit_groups: list[LimitGroup] = []
    seen_ads: set[str] = set()
    for i, it in enumerate(items):
        did = f"cd_{idx}_{i}"
        oid = f"co_{idx}_{i}"
        sid_rep = f"cs_{idx}_{i}"
        ad = AdRecord(it["ad_id"], camp, "Ad copy", "Shop", "", (), True, "campaign", "BrandC")
        if it["ad_id"] not in seen_ads:
            seen_ads.add(it["ad_id"])
            prov_recs.append(ProvenanceRecord(it["ad_id"], f"ad:{it['ad_id']}", "ad", "ads.sqlite", "ads", (it["ad_id"],), (("case_id", cid),)))
        deliv = DeliveryRecord(
            did, it["scope_id"], it["ad_id"], date(2026, 6, 5), 100, 10, 10, None,
            (Decimal(it["hist_spend_cents"]) / Decimal("100")).quantize(Decimal("0.01")),
        )
        out_snap = OutcomeSnapshot(oid, did, "order", "outcome", it["hist_outcomes"], date(2026, 6, 8), None, None)
        sec_snap = SecondarySnapshot(sid_rep, did, "sec_rate", 1, 20, 7, date(2026, 6, 9), None)
        prov_recs.extend([
            ProvenanceRecord(did, f"delivery:{did}", "delivery", "delivery_report.sqlite", "delivery_report", (did,), (("case_id", cid), ("scope_id", it["scope_id"]), ("ad_id", it["ad_id"])), delivery_date=deliv.delivery_date),
            ProvenanceRecord(oid, f"outcome_report:{oid}", "outcome_report", "outcome_reports.sqlite", "outcome_reports", (oid,), (("delivery_id", did),), reported_on=out_snap.reported_on),
            ProvenanceRecord(sid_rep, f"secondary_report:{sid_rep}", "secondary_report", "secondary_reports.sqlite", "secondary_reports", (sid_rep,), (("delivery_id", did),), reported_on=sec_snap.reported_on),
        ])
        bundles.append(ClientDeliveryBundle(deliv, scopes_by_id[it["scope_id"]], ad, (out_snap,), (), (), ((7, (sec_snap,)),), (), ()))
        if it.get("ad_cap_cents") is not None:
            lid = f"clim_{idx}_{i}"
            lim = AdLimitRecord(lid, it["scope_id"], it["ad_id"], (Decimal(it["ad_cap_cents"]) / Decimal("100")).quantize(Decimal("0.01")), None, as_of, as_of, "Active cent cap.")
            limit_groups.append(LimitGroup(it["scope_id"], it["ad_id"], (lim,), (), False, False))
            prov_recs.append(ProvenanceRecord(lid, f"ad_limit:{lid}", "ad_limit", "ad_limits.sqlite", "ad_limits", (lid,), (("case_id", cid), ("scope_id", it["scope_id"]), ("ad_id", it["ad_id"])), reported_on=as_of, effective_on=as_of))

    case = CaseEvidence(
        case_id=cid, request=req, brief=brief, as_of=as_of,
        client_scopes=tuple(scopes_by_id.values()),
        eligible_scope_ids=tuple(sorted(scopes_by_id.keys())),
        ineligible_scope_ids=(), empty_scope_ids=(),
        deliveries=tuple(bundles), ad_limits=tuple(limit_groups),
        comparisons=(), peer_deliveries=(),
        provenance=CaseProvenanceIndex(cid, prov_recs), flags=(),
    )
    return case, claims


def run_exhaustive_cent_grid_oracle(
    count: int = 120,
    *,
    seed: int = DEFAULT_SEED + 1,
) -> dict[str, Any]:
    """[PHASE4-FIX-4.1] Genuinely exhaustive 1-cent-grid brute-force oracle (`grid_step_cents=1`).

    Bug prevented: previously the 1,000-instance oracle only stepped in `$1` (`100c`)
    increments, leaving sub-dollar budgets, caps, fractional cent-yields, and
    cent-level ties unverified by an independent brute-force enumerator.
    Fix: enumerate EVERY integer-cent vector on small sub-dollar budgets (`8c..20c`),
    sub-dollar caps/blocks (`4c..15c`), fractional rates, and true ties.
    """
    rng = random.Random(seed)
    matched = 0
    failures: list[str] = []

    for idx in range(count):
        objective = rng.choice(("cost_per_outcome", "max_confirmed_outcomes", "net_value"))
        budget_cents = rng.randint(10, 18)
        sc1_cap = rng.randint(8, 14)
        sc2_cap = rng.randint(8, 14)

        if idx % 3 == 0:
            # Sub-dollar indivisible block + fractional divisible complement
            items = (
                {"ad_id": "ad_1", "scope_id": "sc_1", "hist_spend_cents": 7, "hist_outcomes": rng.randint(2, 4), "block_cents": rng.randint(7, 10), "ad_cap_cents": None, "tie_pref": None},
                {"ad_id": "ad_2", "scope_id": "sc_1", "hist_spend_cents": 5, "hist_outcomes": rng.randint(1, 3), "block_cents": None, "ad_cap_cents": rng.randint(6, 10), "tie_pref": None},
                {"ad_id": "ad_3", "scope_id": "sc_2", "hist_spend_cents": 9, "hist_outcomes": rng.randint(2, 5), "block_cents": None, "ad_cap_cents": rng.randint(6, 10), "tie_pref": None},
            )
        elif idx % 3 == 1:
            # True cent-level tie with preference priority
            q_tie = rng.randint(2, 4)
            items = (
                {"ad_id": "ad_1", "scope_id": "sc_1", "hist_spend_cents": 8, "hist_outcomes": q_tie, "block_cents": None, "ad_cap_cents": 10, "tie_pref": 2},
                {"ad_id": "ad_2", "scope_id": "sc_2", "hist_spend_cents": 8, "hist_outcomes": q_tie, "block_cents": None, "ad_cap_cents": 10, "tie_pref": 1},
            )
        else:
            # Fractional rates with shared scope cap in cents
            items = (
                {"ad_id": "ad_1", "scope_id": "sc_1", "hist_spend_cents": rng.choice((7, 9, 11)), "hist_outcomes": rng.randint(2, 4), "block_cents": None, "ad_cap_cents": rng.randint(6, 12), "tie_pref": None},
                {"ad_id": "ad_2", "scope_id": "sc_1", "hist_spend_cents": rng.choice((7, 9, 11)), "hist_outcomes": rng.randint(2, 4), "block_cents": None, "ad_cap_cents": rng.randint(6, 12), "tie_pref": None},
            )

        scope_caps = {"sc_1": sc1_cap, "sc_2": sc2_cap} if len(items) > 2 or items[1]["scope_id"] == "sc_2" else {"sc_1": sc1_cap}
        case, claims = _build_cent_grid_case_and_claims(
            idx=idx, budget_cents=budget_cents, objective=objective, scope_caps_cents=scope_caps, items=items
        )
        prod = evaluate_options(case, claims=claims)
        prod_alloc = {(a.ad_id, a.scope_id): a.allocation_cents for a in prod.allocations}

        # Independent exhaustive 1-cent brute-force enumerator
        domains: list[list[int]] = []
        item_rates: list[tuple[Fraction | None, Fraction | None]] = []
        for it in items:
            hi = min(budget_cents, scope_caps[it["scope_id"]] or budget_cents, it["ad_cap_cents"] or budget_cents)
            if it["block_cents"] is not None:
                blk = it["block_cents"]
                pq = (Fraction(blk * it["hist_outcomes"], it["hist_spend_cents"])).__floor__()
                if objective == "net_value":
                    # contribution=$0.20 (20c), incentive=$0.05 (5c) -> 15c/outcome
                    bv = Fraction(pq * 15 - blk, 100)
                else:
                    bv = Fraction(pq, 1)
                elig = blk <= hi and bv > 0
                domains.append([0, blk] if elig else [0])
                item_rates.append((None, bv if elig else Fraction(0)))
            else:
                if objective == "net_value":
                    # Rate per cent = (hist_outcomes * 15 - hist_spend_cents) / (hist_spend_cents * 100)
                    dr = Fraction(it["hist_outcomes"] * 15 - it["hist_spend_cents"], it["hist_spend_cents"] * 100)
                else:
                    dr = Fraction(it["hist_outcomes"], it["hist_spend_cents"])
                elig = dr > 0
                domains.append(list(range(0, hi + 1)) if elig else [0])
                item_rates.append((dr if elig else Fraction(0), None))

        best_vec: tuple[int, ...] | None = None
        best_obj: Fraction | None = None
        best_spend = budget_cents + 1
        best_tkey: tuple[tuple[int, int, str, str, int], ...] = ()

        for vec in itertools.product(*domains):
            tot_c = sum(vec)
            if tot_c > budget_cents:
                continue
            sc_tot: dict[str, int] = defaultdict(int)
            valid = True
            obj = Fraction(0)
            tk: list[tuple[int, int, str, str, int]] = []
            for vc, it, (dr, bv) in zip(vec, items, item_rates):
                if vc == 0:
                    continue
                sc_tot[it["scope_id"]] += vc
                if sc_tot[it["scope_id"]] > (scope_caps[it["scope_id"]] or budget_cents):
                    valid = False
                    break
                if it["block_cents"] is not None:
                    assert bv is not None
                    obj += bv
                else:
                    assert dr is not None
                    obj += Fraction(vc) * dr
                pf = 0 if it["tie_pref"] is not None else 1
                pv = it["tie_pref"] if it["tie_pref"] is not None else 0
                tk.append((pf, pv, it["scope_id"], it["ad_id"], -vc))
            if not valid:
                continue
            tkey = tuple(sorted(tk))
            if best_obj is None or obj > best_obj or (obj == best_obj and (tot_c < best_spend or (tot_c == best_spend and tkey < best_tkey))):
                best_obj = obj
                best_vec = vec
                best_spend = tot_c
                best_tkey = tkey

        oracle_alloc = {(it["ad_id"], it["scope_id"]): vc for vc, it in zip(best_vec or (), items) if vc > 0}
        if prod.objective_value_exact != best_obj or prod_alloc != oracle_alloc or not prod.validation.valid:
            failures.append(
                f"cent_idx={idx}: oracle=({oracle_alloc},{best_obj}) vs prod=({prod_alloc},{prod.objective_value_exact})"
            )
        else:
            matched += 1

    return {
        "passed": len(failures) == 0 and matched == count,
        "grid_step_cents": 1,
        "seed": seed,
        "target_count": count,
        "matched": matched,
        "failures": failures,
    }


def _independent_verify_test_slot_report(
    *,
    as_of: date,
    available_budget_cents: int,
    specs: list[TestSlotSpec],
    report: TestFeasibilityReport,
) -> list[str]:
    """[PHASE4-FIX-4.2] Independent verifier for `TestFeasibilityReport` without using `feasibility.py`."""
    errors: list[str] = []
    if len(report.slots) != len(specs):
        errors.append(f"slot_count_mismatch:expected={len(specs)}_got={len(report.slots)}")
        return errors
    for spec, verdict in zip(specs, report.slots):
        if spec.unit_price_cents is not None:
            expected_cost = (
                spec.unit_price_cents * len(spec.arm_names) + spec.one_time_fees_cents + spec.additional_charges_cents
                if spec.pricing_mode == "per_arm"
                else spec.unit_price_cents + spec.one_time_fees_cents + spec.additional_charges_cents
            )
            if verdict.estimated_cost_cents != expected_cost:
                errors.append(f"test_cost_mismatch:{spec.slot_id}:expected={expected_cost}_got={verdict.estimated_cost_cents}")
            expected_fits_budget = expected_cost <= available_budget_cents
            if verdict.fits_budget is not expected_fits_budget:
                errors.append(f"test_fits_budget_mismatch:{spec.slot_id}:expected={expected_fits_budget}_got={verdict.fits_budget}")

        if spec.date_ambiguity_reason is not None:
            if verdict.executable:
                errors.append(f"test_ambiguous_date_marked_executable:{spec.slot_id}")
            continue

        deliv_days: int | None = None
        if spec.arm_min_recipients:
            total_req = sum(spec.arm_min_recipients)
            if total_req == 0:
                deliv_days = 0
            elif spec.scheduling_mode == "shared_throughput" and spec.shared_daily_throughput:
                deliv_days = math.ceil(total_req / spec.shared_daily_throughput)
            elif spec.daily_throughput_per_arm and all(t > 0 for m, t in zip(spec.arm_min_recipients, spec.daily_throughput_per_arm) if m > 0):
                arm_days = [0 if m == 0 else math.ceil(m / t) for m, t in zip(spec.arm_min_recipients, spec.daily_throughput_per_arm)]
                deliv_days = max(arm_days) if spec.scheduling_mode == "parallel" else sum(arm_days)

        if deliv_days is not None:
            base_start = max(as_of, spec.earliest_start_date) if spec.earliest_start_date is not None else as_of
            start_dt = base_start + timedelta(days=spec.start_clearance_days)
            offset = max(0, deliv_days - 1) if (spec.day_zero_inclusive and deliv_days > 0) else deliv_days
            expected_comp = start_dt + timedelta(days=offset + spec.review_window_days)
            if verdict.estimated_completion_date != expected_comp:
                errors.append(
                    f"test_completion_date_mismatch:{spec.slot_id}:expected={expected_comp}_got={verdict.estimated_completion_date}"
                )
            if spec.test_result_deadline is not None:
                exp_fd = expected_comp <= spec.test_result_deadline
                if verdict.fits_deadline is not exp_fd:
                    errors.append(f"test_fits_deadline_mismatch:{spec.slot_id}:expected={exp_fd}_got={verdict.fits_deadline}")
        elif spec.test_result_deadline is not None and verdict.executable:
            errors.append(f"test_unknown_timing_marked_executable:{spec.slot_id}")
    return errors


def _independent_verify_allocation_report(
    *,
    terms: ResolvedTerms,
    report: Any,
    oracle_alloc: dict[tuple[str, str], int],
    oracle_obj: Fraction,
) -> list[str]:
    """[PHASE4-FIX-4.2] Independent verifier checking balance, caps, eligibility, AND optimality."""
    errors: list[str] = []
    alloc_map = {(a.ad_id, a.scope_id): a.allocation_cents for a in report.allocations}
    if sum(alloc_map.values()) + report.unallocated_cents != terms.budget_cents:
        errors.append("budget_imbalance")
    by_pair = {(p.ad_id, p.scope_id): p for p in terms.placements}
    sc_totals: dict[str, int] = defaultdict(int)
    for (aid, sid), cents in alloc_map.items():
        pt = by_pair.get((aid, sid))
        if pt is None or not pt.scope_eligible or pt.creative_blocked:
            errors.append(f"funded_blocked_or_ineligible:({aid},{sid})")
        sc_totals[sid] += cents
    for sid, cap in terms.scope_max_spend_cents:
        if cap is not None and sc_totals[sid] > cap:
            errors.append(f"exceeds_shared_scope_cap:{sid}")
    if report.objective_value_exact < oracle_obj or (
        report.objective_value_exact == oracle_obj and alloc_map != oracle_alloc
    ):
        errors.append(f"suboptimal_objective_or_inferior_booking:expected_obj={oracle_obj}_got={report.objective_value_exact}")
    return errors


def run_negative_controls() -> dict[str, Any]:
    """Run all 6 required Phase 4 negative controls; each must fail its exact intended check."""
    # Construct a clean base spec with 2 eligible ads in sc_1 (shared cap $5) + 1 blocked ad in sc_2
    base_spec = _OracleInstanceSpec(
        index=9999,
        family="negative_control_base",
        objective="cost_per_outcome",
        budget_usd=6,
        outcome_value_usd=None,
        incentive_usd=None,
        secondary_operator="<=",
        secondary_limit_pct=10,
        scope_caps_usd={"sc_1": 5, "sc_2": 5},
        items=(
            _OracleItemSpec("ad_1", "sc_1", True, 4, 8, 1, 20, ad_cap_usd=4),   # CPO $0.50 (best)
            _OracleItemSpec("ad_2", "sc_1", True, 4, 4, 1, 20, ad_cap_usd=4),   # CPO $1.00 (feasible inferior)
            _OracleItemSpec("ad_3", "sc_2", False, 4, 16, 1, 20, ad_cap_usd=4), # ineligible (blocked)
        ),
    )
    case, claims = _build_case_and_claims_from_spec(base_spec)
    terms = resolve_terms(case, claims=claims)
    clean_rep = evaluate_options(case, terms=terms, claims=claims)
    assert clean_rep.validation.valid and len(clean_rep.allocations) == 2

    # 1. Perturb valid result by 1 cent -> budget imbalance caught
    p1_lines = (
        replace(clean_rep.allocations[0], allocation_cents=clean_rep.allocations[0].allocation_cents + 1),
        clean_rep.allocations[1],
    )
    nc1 = validate_allocation_plan(terms, clean_rep.candidates, p1_lines, clean_rep.unallocated_cents)

    # 2. Exceed shared scope cap ($4 + $2 = $6 > $5) while budget-balanced ($6 + $0 = $6)
    p2_lines = (
        replace(clean_rep.allocations[0], allocation_cents=400),
        replace(clean_rep.allocations[1], allocation_cents=200),
    )
    nc2 = validate_allocation_plan(terms, clean_rep.candidates, p2_lines, 0)

    # 3. Fund a blocked/ineligible option (ad_3, sc_2)
    p3_lines = (
        AllocationLine("ad_3", "sc_2", 300, Decimal("3.00"), (), ()),
    )
    nc3 = validate_allocation_plan(terms, clean_rep.candidates, p3_lines, 300)

    # [PHASE4-FIX-4.2] Preserve original raw inputs and feed corrupted REPORTS into
    # independent result verifiers, requiring clean positive controls to pass and
    # each corrupted report to fail with a field-specific reason.
    slot_base = TestSlotSpec(
        slot_id="slot_nc",
        arm_names=("ctrl", "trt"),
        pricing_mode="per_arm",
        unit_price_cents=2000,
        one_time_fees_cents=1000,
        arm_min_recipients=(100, 100),
        total_available_unique_recipients=300,
        daily_throughput_per_arm=(50, 50),
        review_window_days=3,
        test_result_deadline=date(2026, 6, 14),
    )
    clean_slot_rep = evaluate_test_slots(case, 5500, [slot_base])
    clean_slot_errors = _independent_verify_test_slot_report(
        as_of=case.as_of, available_budget_cents=5500, specs=[slot_base], report=clean_slot_rep
    )

    # 4. Feed a corrupted TestFeasibilityReport where the one-time fee was doubled ($50 -> $60)
    corrupt_doubled_verdict = replace(
        clean_slot_rep.slots[0],
        estimated_cost_cents=6000,
        estimated_cost_usd=Decimal("60.00"),
        fits_budget=False,
    )
    corrupt_doubled_rep = replace(clean_slot_rep, slots=(corrupt_doubled_verdict,))
    nc4_errors = _independent_verify_test_slot_report(
        as_of=case.as_of, available_budget_cents=5500, specs=[slot_base], report=corrupt_doubled_rep
    )

    # 5. Feed a corrupted TestFeasibilityReport where review_window_days was omitted (2026-06-15 -> 2026-06-12)
    corrupt_no_review_verdict = replace(
        clean_slot_rep.slots[0],
        estimated_completion_date=date(2026, 6, 12),
        fits_deadline=True,
        executable=True,
    )
    corrupt_no_review_rep = replace(clean_slot_rep, slots=(corrupt_no_review_verdict,))
    nc5_errors = _independent_verify_test_slot_report(
        as_of=case.as_of, available_budget_cents=5500, specs=[slot_base], report=corrupt_no_review_rep
    )

    # 6. Feed a corrupted OptionEvaluationReport with a feasible but inferior booking ($4 on ad_2, $1 on ad_1)
    oracle_alloc, oracle_obj = _independent_oracle_solve(base_spec)
    clean_alloc_errors = _independent_verify_allocation_report(
        terms=terms, report=clean_rep, oracle_alloc=oracle_alloc, oracle_obj=oracle_obj
    )
    inferior_lines = (
        AllocationLine("ad_1", "sc_1", 100, Decimal("1.00"), (), ()),
        AllocationLine("ad_2", "sc_1", 400, Decimal("4.00"), (), ()),
    )
    corrupt_inferior_rep = replace(
        clean_rep,
        allocations=inferior_lines,
        unallocated_cents=100,
        unallocated_usd=Decimal("1.00"),
        objective_value_exact=Fraction(6, 1),
    )
    nc6_errors = _independent_verify_allocation_report(
        terms=terms, report=corrupt_inferior_rep, oracle_alloc=oracle_alloc, oracle_obj=oracle_obj
    )

    controls = {
        "clean_positive_control": {
            "caught": (len(clean_slot_errors) == 0 and len(clean_alloc_errors) == 0),
            "slot_errors": clean_slot_errors,
            "alloc_errors": clean_alloc_errors,
        },
        "nc1_one_cent_perturbation": {"caught": (not nc1.valid) and any("budget_imbalance" in v for v in nc1.violations), "violations": nc1.violations},
        "nc2_shared_cap_breach_while_balanced": {"caught": (not nc2.valid) and any("exceeds_shared_scope_cap" in v for v in nc2.violations), "violations": nc2.violations},
        "nc3_fund_blocked_option": {"caught": (not nc3.valid) and any("funded_blocked_or_ineligible" in v for v in nc3.violations), "violations": nc3.violations},
        "nc4_corrupted_double_one_time_fee": {"caught": any("test_cost_mismatch" in e for e in nc4_errors), "errors": nc4_errors},
        "nc5_corrupted_omit_review_window": {"caught": any("test_completion_date_mismatch" in e for e in nc5_errors), "errors": nc5_errors},
        "nc6_corrupted_inferior_booking": {"caught": any("suboptimal_objective_or_inferior_booking" in e for e in nc6_errors), "errors": nc6_errors},
    }
    return {"all_passed": all(c["caught"] for c in controls.values()), "controls": controls}


def run_real_dataset_diagnostic(dataset_dir: Path) -> dict[str, Any]:
    """[PHASE4-FIX-4.3] Run read-only structured-input feasibility diagnostics over all 537 requests.

    NOTE: Invokes `resolve_terms(cv)` with NO prose `ClauseClaim`s (`claims=()`).
    Therefore this measures structured-input feasibility and mathematical
    invariant compliance ONLY — NOT full real-data recommendations. Unextracted
    prose obligations (e.g. `net_value` requests missing structured contribution
    or request/brief text requiring Phase 6 semantic extraction) are counted
    separately from mathematical/cap/balance violations.
    """
    store = EvidenceStore(dataset_dir)
    status_counts: Counter[str] = Counter()
    structured_unresolved_cases = 0
    unassessed_prose_cases = 0
    conflict_cases = 0
    validation_breaches = 0
    total_active_limits = 0
    total_future_limits = 0
    total_capacity_limits = 0
    dev_case_01_trace: dict[str, Any] | None = None
    dev_cited_term_trace: dict[str, Any] | None = None

    for cid in store.case_ids:
        cv = store.get_case(cid)
        terms = resolve_terms(cv)
        rep = evaluate_options(cv, terms=terms)
        status_counts[rep.plan_status] += 1
        if rep.missing_evidence:
            structured_unresolved_cases += 1
        if cv.request.question.strip() or cv.brief.text.strip():
            unassessed_prose_cases += 1
        if rep.conflicts:
            conflict_cases += 1
        if not rep.validation.valid:
            validation_breaches += 1
        for pt in terms.placements:
            if pt.limit_resolution is not None:
                if pt.limit_resolution.active_limit_id is not None:
                    total_active_limits += 1
                total_future_limits += len(pt.limit_resolution.announced_future_limit_ids)
                if pt.limit_resolution.active_remaining_capacity is not None:
                    total_capacity_limits += 1
        if cid == "case_01":
            dev_case_01_trace = {
                "case_id": cid,
                "budget_usd": str(rep.budget_usd),
                "allocations": [(a.ad_id, a.scope_id, str(a.allocation_usd), list(a.binding_constraints)) for a in rep.allocations],
                "unallocated_usd": str(rep.unallocated_usd),
                "excluded_rivals": [(r.ad_id, r.scope_id, list(r.blocking_reasons)) for r in rep.excluded_rivals],
                "counterfactuals": [cf.summary for cf in rep.counterfactuals],
                "option_handle": rep.option_handle[:16],
            }
            # Development-only cited-term trace: show (a) a structured-only net_value case
            # remains pending semantic interpretation when claims=(), and (b) a valid
            # cited ClauseClaim on case_01 binds cleanly to its exact source & target.
            lim_01 = next(
                lim
                for lg in cv.ad_limits
                for lim in lg.active_limits
                if lim.scope_id == "scope_110" and lim.ad_id == "ad_12"
            )
            cited_claim = ClauseClaim(
                claim_id="dev_trace_min_cap",
                claim_type="min_allocation",
                source_id=lim_01.limit_id,
                source_field="ad_limit.reason",
                exact_quote=lim_01.reason,
                unit="USD",
                value=Decimal("55"),
                scope_id="scope_110",
                ad_id="ad_12",
                reported_on=lim_01.reported_on,
                effective_on=lim_01.effective_on,
            ) if "minimum" in lim_01.reason.lower() or "at least" in lim_01.reason.lower() else ClauseClaim(
                claim_id="dev_trace_creative_check",
                claim_type="creative_restriction",
                source_id=lim_01.limit_id,
                source_field="ad_limit.reason",
                exact_quote=lim_01.reason,
                unit="boolean",
                value=False,
                scope_id="scope_110",
                ad_id="ad_12",
                reported_on=lim_01.reported_on,
                effective_on=lim_01.effective_on,
                metadata=(("status", "cleared"),),
            )
            cited_terms = resolve_terms(cv, claims=[cited_claim])
            dev_cited_term_trace = {
                "cited_case_id": "case_01",
                "claim_id": cited_claim.claim_id,
                "source_id": cited_claim.source_id,
                "bound_target": (cited_claim.ad_id, cited_claim.scope_id),
                "verified_offsets": (
                    cited_terms.validated_claims[0].verified_offset_start,
                    cited_terms.validated_claims[0].verified_offset_end,
                ),
            }
        if dev_cited_term_trace is not None and "pending_net_value_case" not in dev_cited_term_trace and rep.missing_evidence:
            dev_cited_term_trace["pending_net_value_case"] = {
                "case_id": cid,
                "plan_status": rep.plan_status,
                "missing_evidence": list(rep.missing_evidence[:2]),
                "prose_status": "pending_semantic_interpretation_no_claims_supplied",
            }

    return {
        "passed": validation_breaches == 0 and len(store.case_ids) == 537,
        "scope": "structured_input_feasibility_only",
        "requests_checked": len(store.case_ids),
        "plan_status_distribution": dict(status_counts),
        "cases_with_structured_unresolved_terms": structured_unresolved_cases,
        "cases_with_unassessed_prose_obligations": unassessed_prose_cases,
        "cases_with_limit_conflicts": conflict_cases,
        "mathematical_validation_breaches": validation_breaches,
        "active_limit_placements": total_active_limits,
        "announced_future_limit_refs": total_future_limits,
        "active_capacity_bearing_placements": total_capacity_limits,
        "dev_case_01_trace": dev_case_01_trace,
        "dev_cited_term_trace": dev_cited_term_trace,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 4 independent exhaustive oracle, controls, and diagnostics.")
    parser.add_argument("--oracle", type=int, required=True, help="Number of exhaustive oracle instances (e.g. 1000).")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"Deterministic RNG seed (default: {DEFAULT_SEED}).")
    parser.add_argument("--replay-index", type=int, default=None, help="Replay one specific oracle instance index.")
    parser.add_argument("--dataset-dir", type=Path, default=None, help="Override dataset/ path.")
    parser.add_argument("--skip-real-diag", action="store_true", help="Skip all-537 real-dataset diagnostic.")
    args = parser.parse_args(argv)

    if args.oracle <= 0:
        print(f"ERROR: --oracle must be positive, got {args.oracle}.", file=sys.stderr)
        return 1

    try:
        oracle_rep = run_exhaustive_oracle(args.oracle, seed=args.seed, replay_index=args.replay_index)
        cent_rep = run_exhaustive_cent_grid_oracle(120, seed=args.seed + 1)
        print(f"=== PHASE 4 EXHAUSTIVE ORACLE ($1 GRID): {'PASS' if oracle_rep['passed'] else 'FAIL'} ===")
        print(
            f"GridStep=${oracle_rep['grid_step_cents']/100:.2f} | Seed={oracle_rep['seed']} | "
            f"matched={oracle_rep['matched']}/{oracle_rep['target_count']} | "
            f"positive_optima={oracle_rep['positive_optima']} | empty_optima={oracle_rep['empty_optima']} | "
            f"counterfactuals_checked={oracle_rep['counterfactuals_checked']}"
        )
        print(f"Family counts: {oracle_rep['family_counts']}")
        print(f"=== PHASE 4 EXHAUSTIVE ORACLE (1-CENT GRID): {'PASS' if cent_rep['passed'] else 'FAIL'} ===")
        print(
            f"GridStep=${cent_rep['grid_step_cents']/100:.2f} | Seed={cent_rep['seed']} | "
            f"matched={cent_rep['matched']}/{cent_rep['target_count']}"
        )
        if oracle_rep["failures"] or cent_rep["failures"]:
            for f in (oracle_rep["failures"] + cent_rep["failures"])[:10]:
                print(f"  - {f}")

        nc_rep = run_negative_controls()
        print(f"=== PHASE 4 NEGATIVE CONTROLS: {'PASS' if nc_rep['all_passed'] else 'FAIL'} ===")
        for k, v in nc_rep["controls"].items():
            print(f"  {k}: caught={v['caught']}")

        overall_ok = oracle_rep["passed"] and cent_rep["passed"] and nc_rep["all_passed"]

        if not args.skip_real_diag:
            ds_dir = args.dataset_dir if args.dataset_dir is not None else Path(__file__).resolve().parents[2] / "dataset"
            real_rep = run_real_dataset_diagnostic(ds_dir)
            print(f"=== PHASE 4 REAL-DATASET DIAGNOSTIC (537 CASES, {real_rep['scope']}): {'PASS' if real_rep['passed'] else 'FAIL'} ===")
            print(
                f"Requests={real_rep['requests_checked']} | status_dist={real_rep['plan_status_distribution']} | "
                f"structured_unresolved={real_rep['cases_with_structured_unresolved_terms']} | "
                f"unassessed_prose_cases={real_rep['cases_with_unassessed_prose_obligations']} | "
                f"conflicts={real_rep['cases_with_limit_conflicts']} | "
                f"math_breaches={real_rep['mathematical_validation_breaches']}"
            )
            print(
                f"Structured limits: active_placements={real_rep['active_limit_placements']} | "
                f"future_refs={real_rep['announced_future_limit_refs']} | "
                f"capacity_bearing={real_rep['active_capacity_bearing_placements']}"
            )
            print(f"Dev trace case_01: {real_rep['dev_case_01_trace']}")
            print(f"Dev cited-term trace: {real_rep['dev_cited_term_trace']}")
            overall_ok = overall_ok and real_rep["passed"]
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
