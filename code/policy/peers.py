"""Pure peer performance reconstruction and per-dimension comparability checks.

Purpose:
    Reconstruct visible campaign-matched peer deliveries separately from client
    placements and assigned A/B arms, and evaluate explicit per-dimension
    comparability against each specific client scope context in the case.

Inputs:
    `case: CaseEvidence` and optional precomputed `CasePerformanceReport`.
    Consumes ONLY `case.peer_deliveries` and `case.client_scopes`; zero direct
    SQL, zero contamination of client spend, placements, or A/B arms.

Outputs:
    `CasePeersReport`: immutable per-peer facts (`PeerPerformance`) and
    per-client-context comparability assessments (`PeerContextComparison`).

Important invariants:
    - Strict isolation: every peer must have `scope.is_peer == True`,
      `scope.case_id is None`, `ad.ad_source == "peer"`, `ad.campaign_id == request.campaign_id`,
      `delivery_date <= as_of`, and valid peer provenance entries (`peer_delivery`,
      `peer_scope`, `peer_ad`, `peer_outcome_report`, `peer_secondary_report`).
    - Peer facts NEVER enter client spend totals, eligible placements, or A/B arms.
    - Recomputes cutoff-specific availability from visible peer snapshots; never
      infers a secondary pass when secondary reports are missing and never borrows
      a client's denominator.
    - Shared campaign alone is NEVER sufficient for quantitative benchmarking.
      Each comparison evaluates explicit dimensions (`goal_event`, `audience`,
      `secondary_metric`, `measurement_window`, `population_and_scope`) with
      machine-readable alignment status and reasons.
    - Non-comparable peers withhold quantitative benchmark flags while still
      marking `creative_inspiration_available=True` for later creative review.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from context.case import CaseEvidence, PeerDeliveryBundle
from context.provenance import CaseProvenanceIndex
from load.models import OutcomeSnapshot, ProvenanceResolutionError, ScopeRecord, SecondarySnapshot

from .metrics import (
    CasePerformanceReport,
    PrimaryMetricResult,
    SecondaryMetricResult,
    compute_primary_from_operands,
    compute_secondary_from_operands,
    reconstruct_performance,
    validate_finite_decimal,
    validate_performance_report,
)
from .snapshots import (
    OutcomeSeriesSelection,
    RejectedSnapshot,
    SecondarySeriesSelection,
    _extract_metric_declared_window_days,
    extract_definition_periods,
    resolve_secondary_window,
    select_outcome_series,
    select_secondary_series,
)


class PeerIntegrityError(ValueError):
    """Raised when a peer delivery violates peer-isolation, campaign, cutoff, or provenance rules."""


@dataclass(frozen=True)
class PeerDimensionAssessment:
    """Explicit alignment verdict for one comparability dimension against a client scope."""

    dimension: str  # goal_event | audience | secondary_metric | measurement_window | population_and_scope
    aligned: bool
    status: str  # aligned | mismatched | missing_evidence | needs_definition_review
    peer_value: str
    client_value: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PeerContextComparison:
    """Comparability of one peer delivery against one specific client scope context."""

    peer_delivery_id: str
    client_scope_id: str
    client_scope_eligible: bool
    dimensions: tuple[PeerDimensionAssessment, ...]
    primary_benchmark_comparable: bool
    secondary_benchmark_comparable: bool
    blocking_reasons: tuple[str, ...]
    creative_inspiration_available: bool
    primary_blocking_reasons: tuple[str, ...] = ()
    secondary_blocking_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class PeerPerformance:
    """Complete isolated historical facts for one visible campaign-matched peer delivery."""

    case_id: str
    campaign_id: str
    delivery_id: str
    scope_id: str
    ad_id: str
    brand: str
    delivery_date: date
    spend_usd: Decimal
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    scope: ScopeRecord
    primary_for_request_event: PrimaryMetricResult
    peer_own_outcome_events: tuple[tuple[str, int | None, str | None], ...]
    secondary_for_request_metric: SecondaryMetricResult
    peer_own_secondary_metrics: tuple[tuple[str, int, int | None, int | None], ...]
    missing_secondary_report: bool
    has_media_assets: bool
    ad_copy_present: bool
    creative_inspiration_available: bool
    context_comparisons: tuple[PeerContextComparison, ...]
    supporting_source_ids: tuple[str, ...]
    rejected_snapshots: tuple[RejectedSnapshot, ...]


@dataclass(frozen=True)
class CasePeersReport:
    """Complete immutable Phase 3 peer assessment report for one marketing request."""

    case_id: str
    campaign_id: str
    as_of: date
    peers: tuple[PeerPerformance, ...]
    visible_peer_delivery_count: int
    peers_missing_secondary_count: int


def _verify_peer_provenance(
    provenance: CaseProvenanceIndex,
    *,
    case_id: str,
    source_id: str,
    category: str,
    expected_parent: tuple[str, str] | None = None,
) -> None:
    try:
        recs = provenance.resolve(source_id, category=category)
    except ProvenanceResolutionError as exc:
        raise PeerIntegrityError(
            f"case={case_id} peer source_id={source_id!r} category={category!r}: "
            f"failed scoped peer provenance resolution ({exc})."
        ) from exc
    if expected_parent is not None and not any(expected_parent in r.parent_links for r in recs):
        raise PeerIntegrityError(
            f"case={case_id} peer source_id={source_id!r} category={category!r}: "
            f"missing expected parent link {expected_parent!r}."
        )


def _compare_peer_to_client_scope(
    peer: PeerDeliveryBundle,
    *,
    peer_primary: PrimaryMetricResult,
    peer_own_events: tuple[tuple[str, int | None, str | None], ...],
    peer_secondary: SecondaryMetricResult,
    peer_own_secondaries: tuple[tuple[str, int, int | None, int | None], ...],
    client_scope: ScopeRecord,
    client_window_days: tuple[int, ...],
    client_outcome_definitions: tuple[str, ...],
    request_event: str,
    request_secondary_metric: str,
    creative_inspiration: bool,
) -> PeerContextComparison:
    """Evaluate per-dimension comparability of one peer delivery against one client scope."""
    dimensions: list[PeerDimensionAssessment] = []
    primary_blocking: list[str] = []
    secondary_blocking: list[str] = []

    # 1. Goal / event definition comparability (primary only)
    if peer_primary.status == "confirmed":
        peer_defs = peer_primary.measurement_definitions
        if peer_defs and client_outcome_definitions and set(peer_defs) == set(client_outcome_definitions):
            ev_dim = PeerDimensionAssessment(
                dimension="goal_event",
                aligned=True,
                status="aligned",
                peer_value=f"{request_event} ({'; '.join(peer_defs)})",
                client_value=f"{request_event} ({'; '.join(client_outcome_definitions)})",
                reasons=("exact_event_and_definition_match",),
            )
        elif not peer_defs or not client_outcome_definitions:
            ev_dim = PeerDimensionAssessment(
                dimension="goal_event",
                aligned=False,
                status="needs_definition_review",
                peer_value=f"{request_event} (defs={list(peer_defs) or ['<absent>']})",
                client_value=f"{request_event} (defs={list(client_outcome_definitions) or ['<absent>']})",
                reasons=("event_name_matches_but_definition_equivalence_unproven",),
            )
            primary_blocking.append("goal_event:definition_equivalence_unproven")
        else:
            ev_dim = PeerDimensionAssessment(
                dimension="goal_event",
                aligned=False,
                status="needs_definition_review",
                peer_value=f"{request_event} ({'; '.join(peer_defs)})",
                client_value=f"{request_event} ({'; '.join(client_outcome_definitions)})",
                reasons=("event_name_matches_but_definitions_differ",),
            )
            primary_blocking.append("goal_event:measurement_definitions_differ")
    elif peer_primary.status == "pending":
        ev_dim = PeerDimensionAssessment(
            dimension="goal_event",
            aligned=False,
            status="missing_evidence",
            peer_value=f"{request_event} (pending)",
            client_value=request_event,
            reasons=("peer_matching_outcome_pending",),
        )
        primary_blocking.append("goal_event:peer_outcome_pending")
    else:
        own_ev_names = [ev for ev, _, _ in peer_own_events]
        ev_dim = PeerDimensionAssessment(
            dimension="goal_event",
            aligned=False,
            status="mismatched" if own_ev_names else "missing_evidence",
            peer_value=",".join(own_ev_names) if own_ev_names else "<no_outcome_report>",
            client_value=request_event,
            reasons=("peer_outcome_event_mismatch_or_missing",),
        )
        primary_blocking.append("goal_event:peer_event_mismatch_or_missing")
    dimensions.append(ev_dim)

    # 1b. Primary outcome measurement period (independent of secondary windows!)
    # Bug fix (Phase 3 Steps 3-4 Review #3): primary_benchmark_comparable must establish
    # its own outcome measurement period; secondary windows alone never establish primary periods,
    # and missing primary-period evidence cannot become affirmative comparability.
    peer_pri_periods = extract_definition_periods(peer_primary.measurement_definitions)
    client_pri_periods = extract_definition_periods(client_outcome_definitions)
    if peer_pri_periods and client_pri_periods:
        if peer_pri_periods == client_pri_periods:
            pri_period_dim = PeerDimensionAssessment(
                dimension="primary_measurement_period",
                aligned=True,
                status="aligned",
                peer_value=",".join(peer_pri_periods),
                client_value=",".join(client_pri_periods),
                reasons=("explicit_primary_outcome_periods_match",),
            )
        else:
            pri_period_dim = PeerDimensionAssessment(
                dimension="primary_measurement_period",
                aligned=False,
                status="mismatched",
                peer_value=",".join(peer_pri_periods),
                client_value=",".join(client_pri_periods),
                reasons=(f"primary_period_mismatch:peer={list(peer_pri_periods)}_vs_client={list(client_pri_periods)}",),
            )
            primary_blocking.append(
                f"primary_measurement_period:peer_{list(peer_pri_periods)}_vs_client_{list(client_pri_periods)}"
            )
    else:
        pri_period_dim = PeerDimensionAssessment(
            dimension="primary_measurement_period",
            aligned=False,
            status="missing_evidence",
            peer_value=",".join(peer_pri_periods) if peer_pri_periods else "<unspecified>",
            client_value=",".join(client_pri_periods) if client_pri_periods else "<unspecified>",
            reasons=("primary_outcome_measurement_period_unknown_or_missing",),
        )
        primary_blocking.append("primary_measurement_period:unknown_or_missing")
    dimensions.append(pri_period_dim)

    # 2. Audience & targeting comparability
    aud_fields = (
        ("country", peer.scope.country, client_scope.country),
        ("region", peer.scope.region, client_scope.region),
        ("audience", peer.scope.audience, client_scope.audience),
        ("platform", peer.scope.platform, client_scope.platform),
        ("channel", peer.scope.channel, client_scope.channel),
        ("device", peer.scope.device, client_scope.device),
        ("os", peer.scope.os, client_scope.os),
        ("language", peer.scope.language, client_scope.language),
        ("age_band", peer.scope.age_band, client_scope.age_band),
    )
    aud_diffs = [f"{name}:{pv}!={cv}" for name, pv, cv in aud_fields if pv != cv]
    if not aud_diffs:
        aud_dim = PeerDimensionAssessment(
            dimension="audience",
            aligned=True,
            status="aligned",
            peer_value=f"{peer.scope.country}/{peer.scope.region}/{peer.scope.audience}/{peer.scope.platform}/{peer.scope.channel}",
            client_value=f"{client_scope.country}/{client_scope.region}/{client_scope.audience}/{client_scope.platform}/{client_scope.channel}",
            reasons=("all_targeting_dimensions_match",),
        )
    else:
        aud_dim = PeerDimensionAssessment(
            dimension="audience",
            aligned=False,
            status="mismatched",
            peer_value=f"{peer.scope.country}/{peer.scope.region}/{peer.scope.audience}",
            client_value=f"{client_scope.country}/{client_scope.region}/{client_scope.audience}",
            reasons=tuple(f"targeting_diff:{d}" for d in aud_diffs),
        )
        aud_reason = f"audience:targeting_mismatch({','.join(name for name, pv, cv in aud_fields if pv != cv)})"
        primary_blocking.append(aud_reason)
        secondary_blocking.append(aud_reason)
    dimensions.append(aud_dim)

    # 3. Secondary metric comparability (secondary only)
    if peer_secondary.status == "confirmed":
        sec_dim = PeerDimensionAssessment(
            dimension="secondary_metric",
            aligned=True,
            status="aligned",
            peer_value=f"{request_secondary_metric} ({peer_secondary.numerator}/{peer_secondary.denominator})",
            client_value=request_secondary_metric,
            reasons=("exact_secondary_metric_settled",),
        )
    elif peer_secondary.status == "pending":
        sec_dim = PeerDimensionAssessment(
            dimension="secondary_metric",
            aligned=False,
            status="missing_evidence",
            peer_value=f"{request_secondary_metric} (pending)",
            client_value=request_secondary_metric,
            reasons=("peer_secondary_pending",),
        )
        secondary_blocking.append("secondary_metric:peer_secondary_pending")
    elif peer_secondary.status == "partial_window":
        sec_dim = PeerDimensionAssessment(
            dimension="secondary_metric",
            aligned=False,
            status="missing_evidence",
            peer_value=f"{request_secondary_metric} (partial_window:{peer_secondary.window_days}d)",
            client_value=request_secondary_metric,
            reasons=("peer_secondary_shorter_partial_window",),
        )
        secondary_blocking.append("secondary_metric:peer_secondary_shorter_partial_window")
    else:
        own_sec_names = sorted({m for m, _, _, _ in peer_own_secondaries})
        sec_dim = PeerDimensionAssessment(
            dimension="secondary_metric",
            aligned=False,
            status="mismatched" if own_sec_names else "missing_evidence",
            peer_value=",".join(own_sec_names) if own_sec_names else "<missing_secondary_report>",
            client_value=request_secondary_metric,
            reasons=("peer_secondary_mismatch_or_missing",),
        )
        secondary_blocking.append("secondary_metric:peer_secondary_mismatch_or_missing")
    dimensions.append(sec_dim)

    # 4. Secondary measurement window comparability (secondary only)
    peer_win = peer_secondary.window_days
    if peer_win is None:
        win_dim = PeerDimensionAssessment(
            dimension="measurement_window",
            aligned=False,
            status="missing_evidence",
            peer_value="<no_matching_secondary_window>",
            client_value=",".join(f"{w}d" for w in client_window_days) if client_window_days else "<unspecified>",
            reasons=("peer_secondary_window_missing",),
        )
        secondary_blocking.append("measurement_window:peer_window_missing")
    elif not client_window_days:
        win_dim = PeerDimensionAssessment(
            dimension="measurement_window",
            aligned=False,
            status="missing_evidence",
            peer_value=f"{peer_win}d",
            client_value="<client_window_unspecified>",
            reasons=("client_secondary_window_missing_for_scope",),
        )
        secondary_blocking.append("measurement_window:client_window_unspecified")
    elif len(client_window_days) == 1 and client_window_days[0] == peer_win:
        win_dim = PeerDimensionAssessment(
            dimension="measurement_window",
            aligned=True,
            status="aligned",
            peer_value=f"{peer_win}d",
            client_value=f"{client_window_days[0]}d",
            reasons=("exact_window_days_match",),
        )
    else:
        win_dim = PeerDimensionAssessment(
            dimension="measurement_window",
            aligned=False,
            status="mismatched",
            peer_value=f"{peer_win}d",
            client_value=",".join(f"{w}d" for w in client_window_days),
            reasons=(f"window_days_mismatch:peer={peer_win}d_vs_client={list(client_window_days)}",),
        )
        secondary_blocking.append(f"measurement_window:peer_{peer_win}d_vs_client_{list(client_window_days)}")
    dimensions.append(win_dim)

    # 5. Population & external peer brand context
    pop_reasons: list[str] = [f"external_peer_brand:{peer.ad.brand}"]
    pop_aligned = aud_dim.aligned
    if not pop_aligned:
        pop_reasons.append("different_audience_or_market_population")
    pop_dim = PeerDimensionAssessment(
        dimension="population_and_scope",
        aligned=pop_aligned,
        status="aligned" if pop_aligned else "mismatched",
        peer_value=f"peer_scope:{peer.scope.scope_id}(brand={peer.ad.brand})",
        client_value=f"client_scope:{client_scope.scope_id}(eligible={client_scope.eligible == 1})",
        reasons=tuple(pop_reasons),
    )
    dimensions.append(pop_dim)

    # Quantitative benchmarking requires ALL measure-specific dimensions aligned.
    primary_comparable = (
        ev_dim.aligned
        and pri_period_dim.aligned
        and aud_dim.aligned
        and pop_dim.aligned
        and peer_primary.status == "confirmed"
    )
    secondary_comparable = (
        sec_dim.aligned
        and win_dim.aligned
        and aud_dim.aligned
        and pop_dim.aligned
        and peer_secondary.status == "confirmed"
    )
    combined_blocking = tuple(dict.fromkeys([*primary_blocking, *secondary_blocking]))

    return PeerContextComparison(
        peer_delivery_id=peer.delivery.delivery_id,
        client_scope_id=client_scope.scope_id,
        client_scope_eligible=client_scope.eligible == 1,
        dimensions=tuple(dimensions),
        primary_benchmark_comparable=primary_comparable,
        secondary_benchmark_comparable=secondary_comparable,
        blocking_reasons=combined_blocking,
        creative_inspiration_available=creative_inspiration,
        primary_blocking_reasons=tuple(primary_blocking),
        secondary_blocking_reasons=tuple(secondary_blocking),
    )


def assess_peers(
    case: CaseEvidence,
    *,
    performance: CasePerformanceReport | None = None,
) -> CasePeersReport:
    """Reconstruct isolated peer facts and compare each peer against each client scope context.

    Public entry point for `code/policy/peers.py`. Pure and deterministic.
    """
    # Bug fix (Phase 3 Steps 3-4 Review #1): validate supplied CasePerformanceReport
    # against canonical reconstruction before trusting cached performance in assess_peers.
    perf = validate_performance_report(case, performance) if performance is not None else reconstruct_performance(case)
    req = case.request
    metric_win_days, metric_win_ev = _extract_metric_declared_window_days(req.secondary_metric)

    # Precompute client scope secondary windows and qualifying outcome definitions for comparability checks.
    client_windows_by_scope: dict[str, tuple[int, ...]] = {}
    client_defs_by_scope: dict[str, tuple[str, ...]] = {}
    for sc in case.client_scopes:
        sc_delivs = [dp for dp in perf.deliveries if dp.scope_id == sc.scope_id]
        client_windows_by_scope[sc.scope_id] = tuple(
            sorted({dp.secondary.window_days for dp in sc_delivs if dp.secondary.window_days is not None})
        )
        client_defs_by_scope[sc.scope_id] = tuple(
            sorted({d for dp in sc_delivs for d in dp.primary.measurement_definitions})
        )

    ordered_peers = sorted(
        case.peer_deliveries,
        key=lambda p: (p.delivery.delivery_date, p.delivery.delivery_id),
    )
    ordered_client_scopes = tuple(sorted(case.client_scopes, key=lambda s: s.scope_id))

    peer_perfs: list[PeerPerformance] = []
    seen_peer_dids: set[str] = set()

    for peer in ordered_peers:
        d = peer.delivery
        sc = peer.scope
        ad = peer.ad
        if d.delivery_id in seen_peer_dids:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: duplicate peer delivery in CaseEvidence."
            )
        seen_peer_dids.add(d.delivery_id)

        # Strict peer isolation & provenance verification
        if not sc.is_peer or sc.case_id is not None:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: "
                f"non-peer scope {sc.scope_id!r} (is_peer={sc.is_peer}, case_id={sc.case_id!r}) in peer_deliveries."
            )
        if ad.ad_source != "peer":
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: "
                f"expected ad_source='peer', got {ad.ad_source!r}."
            )
        if ad.campaign_id != req.campaign_id:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: "
                f"foreign peer campaign {ad.campaign_id!r} != {req.campaign_id!r}."
            )
        if d.delivery_date > case.as_of:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: "
                f"late peer delivery (delivery_date={d.delivery_date} > as_of={case.as_of})."
            )
        if d.scope_id != sc.scope_id or d.ad_id != ad.ad_id:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: broken parent scope/ad link."
            )

        _verify_peer_provenance(case.provenance, case_id=case.case_id, source_id=sc.scope_id, category="peer_scope")
        # Phase 2 registers peer ads under category='ad' with metadata ('ad_source', 'peer').
        try:
            ad_prov_recs = case.provenance.resolve(ad.ad_id, category="ad")
        except ProvenanceResolutionError as exc:
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: ad {ad.ad_id!r} failed provenance resolution ({exc})."
            ) from exc
        if not any(("ad_source", "peer") in r.metadata for r in ad_prov_recs):
            raise PeerIntegrityError(
                f"case={case.case_id} peer_delivery={d.delivery_id}: ad {ad.ad_id!r} provenance lacks ('ad_source', 'peer')."
            )
        _verify_peer_provenance(
            case.provenance,
            case_id=case.case_id,
            source_id=d.delivery_id,
            category="peer_delivery",
            expected_parent=("scope_id", sc.scope_id),
        )

        spend_usd = validate_finite_decimal(
            d.spend_usd,
            context=f"case={case.case_id} peer_delivery={d.delivery_id}.spend_usd",
            allow_negative=False,
        )

        # Bug fix (Phase 3 Steps 3-4 Review #2): removed duplicated _select_peer_outcome_series
        # (which coalesced contradictory same-date full/partial definitions); now reuses shared
        # category-aware select_outcome_series with peer_outcome_report provenance.
        rejected_all: list[RejectedSnapshot] = []
        matching_out_sel: OutcomeSeriesSelection | None = None
        peer_own_outcomes: list[tuple[str, int | None, str | None]] = []
        for (stage, event), snaps in sorted(peer.outcome_histories, key=lambda kv: kv[0]):
            sel = select_outcome_series(
                snaps,
                case_id=case.case_id,
                delivery_id=d.delivery_id,
                stage=stage,
                event=event,
                as_of=case.as_of,
                provenance=case.provenance,
                provenance_category="peer_outcome_report",
                error_cls=PeerIntegrityError,
            )
            rejected_all.extend(sel.rejected_alternatives)
            if stage == "outcome":
                peer_own_outcomes.append((event, sel.selected_count, sel.measurement_definition))
                if event == req.success_event:
                    matching_out_sel = sel

        status_map = {
            "confirmed": "confirmed",
            "pending": "pending",
            "partial_window": "partial_window",
            "missing": "unavailable",
            "conflict": "unavailable",
        }
        if matching_out_sel is None:
            peer_primary = compute_primary_from_operands(
                objective=req.objective,
                event=req.success_event,
                spend_usd=spend_usd,
                qualifying_outcomes=None,
                outcome_value_usd=req.outcome_value_usd,
                incentive_cost_usd=req.incentive_cost_usd,
                source_status="unavailable",
                selected_report_ids=(),
                selected_reported_dates=(),
                settles_on_dates=(),
                measurement_definitions=(),
                covered_period=None,
                delivery_count=1,
                settled_delivery_count=0,
                pending_delivery_count=0,
                unavailable_delivery_count=1,
                rejected_report_ids=(),
                base_reasons=("peer_missing_matching_success_event",),
                context=f"case={case.case_id} peer_delivery={d.delivery_id}.primary",
            )
        else:
            peer_primary = compute_primary_from_operands(
                objective=req.objective,
                event=req.success_event,
                spend_usd=spend_usd,
                qualifying_outcomes=matching_out_sel.selected_count,
                outcome_value_usd=req.outcome_value_usd,
                incentive_cost_usd=req.incentive_cost_usd,
                source_status=status_map[matching_out_sel.settlement_status],
                selected_report_ids=matching_out_sel.selected_report_ids,
                selected_reported_dates=(
                    (matching_out_sel.selected_reported_on,) if matching_out_sel.selected_reported_on else ()
                ),
                settles_on_dates=(
                    (matching_out_sel.selected_settles_on,) if matching_out_sel.selected_settles_on else ()
                ),
                measurement_definitions=(
                    (matching_out_sel.measurement_definition,) if matching_out_sel.measurement_definition else ()
                ),
                covered_period=matching_out_sel.partial_window_period,
                delivery_count=1,
                settled_delivery_count=1 if matching_out_sel.settlement_status == "confirmed" else 0,
                pending_delivery_count=1 if matching_out_sel.settlement_status == "pending" else 0,
                unavailable_delivery_count=1 if matching_out_sel.settlement_status in ("missing", "conflict") else 0,
                rejected_report_ids=tuple(sorted(r.report_id for r in matching_out_sel.rejected_alternatives)),
                base_reasons=matching_out_sel.reasons,
                context=f"case={case.case_id} peer_delivery={d.delivery_id}.primary",
            )

        # Bug fix (Phase 3 Steps 3-4 Review #2): removed duplicated _select_peer_secondary_series
        # and unvalidated single-window acceptance; now reuses shared select_secondary_series +
        # resolve_secondary_window with peer_secondary_report provenance, preserving shorter
        # observations (e.g. 3d for a 7d metric) as partial_window with meets_limit=None.
        matching_sec_sels: list[SecondarySeriesSelection] = []
        peer_own_secs: list[tuple[str, int, int | None, int | None]] = []
        for (metric, win_days), snaps in sorted(peer.secondary_histories, key=lambda kv: kv[0]):
            s_sel = select_secondary_series(
                snaps,
                case_id=case.case_id,
                delivery_id=d.delivery_id,
                metric=metric,
                window_days=win_days,
                as_of=case.as_of,
                provenance=case.provenance,
                provenance_category="peer_secondary_report",
                error_cls=PeerIntegrityError,
            )
            rejected_all.extend(s_sel.rejected_alternatives)
            peer_own_secs.append((metric, win_days, s_sel.selected_numerator, s_sel.selected_denominator))
            if metric == req.secondary_metric:
                matching_sec_sels.append(s_sel)

        (
            chosen_peer_sec,
            shorter_peer_obs,
            peer_win_ev_str,
            _peer_win_ambig,
            rejected_peer_wins,
            peer_sec_reasons,
        ) = resolve_secondary_window(
            matching_sec_sels,
            delivery_id=d.delivery_id,
            secondary_metric=req.secondary_metric,
            metric_window_days=metric_win_days,
            metric_window_evidence=metric_win_ev,
            as_of=case.as_of,
            provenance_category="peer_secondary_report",
        )
        rejected_all.extend(rejected_peer_wins)
        if len(matching_sec_sels) == 0 and peer_own_secs:
            peer_sec_reasons = ["peer_off_metric_secondary_only"]
        peer_win_ev = (peer_win_ev_str,) if peer_win_ev_str else ()

        if chosen_peer_sec is None and shorter_peer_obs is not None:
            peer_secondary = compute_secondary_from_operands(
                metric_name=req.secondary_metric,
                operator=req.secondary_operator,
                limit_pct=req.secondary_limit_pct,
                numerator=shorter_peer_obs.selected_numerator,
                denominator=shorter_peer_obs.selected_denominator,
                window_days=shorter_peer_obs.window_days,
                source_status="partial_window",
                selected_report_ids=shorter_peer_obs.selected_report_ids,
                selected_reported_dates=(
                    (shorter_peer_obs.selected_reported_on,) if shorter_peer_obs.selected_reported_on else ()
                ),
                settles_on_dates=(
                    (shorter_peer_obs.selected_settles_on,) if shorter_peer_obs.selected_settles_on else ()
                ),
                window_resolution_evidence=peer_win_ev,
                delivery_count=1,
                settled_delivery_count=0,
                pending_delivery_count=1 if shorter_peer_obs.settlement_status == "pending" else 0,
                unavailable_delivery_count=0,
                rejected_report_ids=tuple(sorted(r.report_id for r in shorter_peer_obs.rejected_alternatives)),
                base_reasons=list(peer_sec_reasons) + list(shorter_peer_obs.reasons),
                context=f"case={case.case_id} peer_delivery={d.delivery_id}.secondary",
            )
        elif chosen_peer_sec is None:
            peer_secondary = compute_secondary_from_operands(
                metric_name=req.secondary_metric,
                operator=req.secondary_operator,
                limit_pct=req.secondary_limit_pct,
                numerator=None,
                denominator=None,
                window_days=None,
                source_status="unavailable",
                selected_report_ids=(),
                selected_reported_dates=(),
                settles_on_dates=(),
                window_resolution_evidence=(),
                delivery_count=1,
                settled_delivery_count=0,
                pending_delivery_count=0,
                unavailable_delivery_count=1,
                rejected_report_ids=tuple(sorted(r.report_id for r in rejected_peer_wins)),
                base_reasons=peer_sec_reasons,
                context=f"case={case.case_id} peer_delivery={d.delivery_id}.secondary",
            )
        else:
            peer_secondary = compute_secondary_from_operands(
                metric_name=req.secondary_metric,
                operator=req.secondary_operator,
                limit_pct=req.secondary_limit_pct,
                numerator=chosen_peer_sec.selected_numerator,
                denominator=chosen_peer_sec.selected_denominator,
                window_days=chosen_peer_sec.window_days,
                source_status=status_map[chosen_peer_sec.settlement_status],
                selected_report_ids=chosen_peer_sec.selected_report_ids,
                selected_reported_dates=(
                    (chosen_peer_sec.selected_reported_on,) if chosen_peer_sec.selected_reported_on else ()
                ),
                settles_on_dates=(
                    (chosen_peer_sec.selected_settles_on,) if chosen_peer_sec.selected_settles_on else ()
                ),
                window_resolution_evidence=peer_win_ev,
                delivery_count=1,
                settled_delivery_count=1 if chosen_peer_sec.settlement_status == "confirmed" else 0,
                pending_delivery_count=1 if chosen_peer_sec.settlement_status == "pending" else 0,
                unavailable_delivery_count=1 if chosen_peer_sec.settlement_status in ("missing", "conflict") else 0,
                rejected_report_ids=tuple(sorted(r.report_id for r in chosen_peer_sec.rejected_alternatives)),
                base_reasons=chosen_peer_sec.reasons,
                context=f"case={case.case_id} peer_delivery={d.delivery_id}.secondary",
            )

        has_media = len(ad.media_assets) > 0
        has_copy = bool(ad.ad_copy and ad.ad_copy.strip())
        creative_inspiration = has_media or has_copy

        ctx_comparisons = tuple(
            _compare_peer_to_client_scope(
                peer,
                peer_primary=peer_primary,
                peer_own_events=tuple(peer_own_outcomes),
                peer_secondary=peer_secondary,
                peer_own_secondaries=tuple(peer_own_secs),
                client_scope=c_scope,
                client_window_days=client_windows_by_scope[c_scope.scope_id],
                client_outcome_definitions=client_defs_by_scope[c_scope.scope_id],
                request_event=req.success_event,
                request_secondary_metric=req.secondary_metric,
                creative_inspiration=creative_inspiration,
            )
            for c_scope in ordered_client_scopes
        )

        # Cutoff-specific secondary availability: True when zero visible peer secondary reports exist by as_of.
        missing_sec_by_cutoff = len(peer_own_secs) == 0
        supporting_ids = tuple(
            sorted(
                {
                    sc.scope_id,
                    ad.ad_id,
                    d.delivery_id,
                    *peer_primary.selected_report_ids,
                    *peer_secondary.selected_report_ids,
                }
            )
        )

        peer_perfs.append(
            PeerPerformance(
                case_id=case.case_id,
                campaign_id=req.campaign_id,
                delivery_id=d.delivery_id,
                scope_id=sc.scope_id,
                ad_id=ad.ad_id,
                brand=ad.brand,
                delivery_date=d.delivery_date,
                spend_usd=spend_usd,
                impressions=d.impressions,
                clicks=d.clicks,
                interactions=d.interactions,
                video_starts=d.video_starts,
                scope=sc,
                primary_for_request_event=peer_primary,
                peer_own_outcome_events=tuple(peer_own_outcomes),
                secondary_for_request_metric=peer_secondary,
                peer_own_secondary_metrics=tuple(peer_own_secs),
                missing_secondary_report=missing_sec_by_cutoff,
                has_media_assets=has_media,
                ad_copy_present=has_copy,
                creative_inspiration_available=creative_inspiration,
                context_comparisons=ctx_comparisons,
                supporting_source_ids=supporting_ids,
                rejected_snapshots=tuple(rejected_all),
            )
        )

    peers_tuple = tuple(peer_perfs)
    return CasePeersReport(
        case_id=case.case_id,
        campaign_id=req.campaign_id,
        as_of=case.as_of,
        peers=peers_tuple,
        visible_peer_delivery_count=len(peers_tuple),
        peers_missing_secondary_count=sum(1 for p in peers_tuple if p.missing_secondary_report),
    )
