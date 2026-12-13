"""Public case-scoped evidence store and deterministic case assembly.

Purpose:
    Provide the primary Phase 2 entry point `EvidenceStore(dataset_dir)` and
    `store.get_case(case_id) -> CaseEvidence`. Assembles all historical
    evidence visible by `request.as_of` for one case with zero shared mutable
    state, zero duplicate spend, and strict client/peer/cutoff isolation.

Inputs:
    `dataset_dir`: path to a dataset directory (competition `dataset/` or a
    temporary test fixture). Never reads `sample_output.csv`, `split.json`, or
    Phase 0/1 evaluation files.

Outputs:
    Immutable `CaseEvidence` object containing request, brief, scopes, visible
    client deliveries with child histories, active vs. announced-future limits,
    comparisons, campaign-scoped peers, case-local provenance index, and
    structured missing-data / ambiguity / brief-difference flags.

Important invariants:
    - Every visible client delivery appears EXACTLY ONCE in `CaseEvidence.deliveries`
      so downstream code can sum `delivery.spend_usd` without join multiplication.
    - Child histories (outcome snapshots, secondary snapshots, video segments,
      ad limits, comparison arms) are grouped separately by logical keys and
      ordered deterministically without collapsing revisions or computing metrics.
    - Post-cutoff rows (`delivery_date > as_of` or `reported_on > as_of`) never
      enter `CaseEvidence` or `CaseProvenanceIndex`.
    - Peer deliveries are isolated in `CaseEvidence.peer_deliveries`, matched
      only by `ad.campaign_id == request.campaign_id`, and filtered by `request.as_of`.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from load.models import (
    ABTestAssignment,
    AdLimitRecord,
    AdRecord,
    BriefRecord,
    DeliveryRecord,
    OutcomeSnapshot,
    RawDataset,
    RequestRecord,
    ScopeRecord,
    SecondarySnapshot,
    UnknownCaseError,
    VideoSegmentRecord,
)
from load.sqlite_store import load_raw_dataset

from .cutoff import (
    check_delivery_visibility,
    check_limit_status,
    check_report_visibility,
    is_pending_snapshot,
)
from .provenance import CaseProvenanceIndex, ProvenanceRecord

_BRIEF_BUDGET_RE = re.compile(r"Total budget\*\*\s*USD\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


@dataclass(frozen=True)
class ClientDeliveryBundle:
    """One visible client delivery with its linked ad and cutoff-filtered child histories.

    Each `delivery_id` appears exactly once per case so delivery spend is never
    multiplied across child snapshot tables.
    """

    delivery: DeliveryRecord
    scope: ScopeRecord
    ad: AdRecord
    qualifying_outcome_history: tuple[OutcomeSnapshot, ...]
    funnel_outcome_histories: tuple[tuple[str, tuple[OutcomeSnapshot, ...]], ...]
    other_outcome_histories: tuple[tuple[str, tuple[OutcomeSnapshot, ...]], ...]
    requested_secondary_histories: tuple[tuple[int, tuple[SecondarySnapshot, ...]], ...]
    other_secondary_histories: tuple[tuple[tuple[str, int], tuple[SecondarySnapshot, ...]], ...]
    video_segments: tuple[VideoSegmentRecord, ...]


@dataclass(frozen=True)
class LimitGroup:
    """Visible `ad_limits` for one `(scope_id, ad_id)` pair, splitting active vs future approvals."""

    scope_id: str
    ad_id: str
    active_limits: tuple[AdLimitRecord, ...]
    announced_future_limits: tuple[AdLimitRecord, ...]
    has_same_day_publication_tie: bool
    has_unresolved_conflict: bool


@dataclass(frozen=True)
class ComparisonArmBundle:
    """One arm of a completed comparison preserving multi-delivery membership without pooling."""

    arm_id: str
    assignments: tuple[ABTestAssignment, ...]
    delivery_ids: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonBundle:
    """One visible completed A/B comparison linked strictly to visible deliveries in this case."""

    comparison_id: str
    reported_on: date
    arms: tuple[ComparisonArmBundle, ...]
    scope_ids: tuple[str, ...]
    spans_multiple_scopes: bool
    has_multi_delivery_arm: bool


@dataclass(frozen=True)
class PeerDeliveryBundle:
    """One campaign-matched peer delivery filtered against the active request's `as_of` cutoff."""

    delivery: DeliveryRecord
    scope: ScopeRecord
    ad: AdRecord
    outcome_histories: tuple[tuple[tuple[str, str], tuple[OutcomeSnapshot, ...]], ...]
    secondary_histories: tuple[tuple[tuple[str, int], tuple[SecondarySnapshot, ...]], ...]
    missing_secondary_report: bool


@dataclass(frozen=True)
class CaseEvidence:
    """Complete immutable, cutoff-filtered evidence package for one marketing request."""

    case_id: str
    request: RequestRecord
    brief: BriefRecord
    as_of: date
    client_scopes: tuple[ScopeRecord, ...]
    eligible_scope_ids: tuple[str, ...]
    ineligible_scope_ids: tuple[str, ...]
    empty_scope_ids: tuple[str, ...]
    deliveries: tuple[ClientDeliveryBundle, ...]
    ad_limits: tuple[LimitGroup, ...]
    comparisons: tuple[ComparisonBundle, ...]
    peer_deliveries: tuple[PeerDeliveryBundle, ...]
    provenance: CaseProvenanceIndex
    flags: tuple[str, ...]


def _detect_brief_differences(request: RequestRecord, brief: BriefRecord) -> list[str]:
    """Note traceable differences between request constraints and the shared campaign brief."""
    notes: list[str] = []
    match = _BRIEF_BUDGET_RE.search(brief.text)
    if match:
        brief_total = Decimal(match.group(1))
        if request.budget_usd != brief_total:
            notes.append(
                f"brief_vs_request_budget:request_remaining=${request.budget_usd}_vs_brief_total=${brief_total}"
            )
    return notes


class EvidenceStore:
    """Read-only evidence store indexed once per dataset directory.

    Usage:
        `store = EvidenceStore(Path("dataset"))`
        `case = store.get_case("case_01")`

    Invariants:
        - Loads and validates all raw inputs once using read-only SQLite URIs
          with immediately closed connections.
        - `get_case(case_id)` builds a fresh immutable `CaseEvidence` from
          immutable internal indexes; calling `get_case(A)`, `get_case(B)`,
          `get_case(A)` always returns equal objects with zero shared mutable state.
        - Never loads `sample_output.csv` or Phase 1 evaluation artifacts.
    """

    def __init__(self, dataset_dir: Path | str) -> None:
        self._dataset_dir = Path(dataset_dir).resolve()
        self._raw: RawDataset = load_raw_dataset(self._dataset_dir)

        # Build immutable read-only lookup indexes once so single-case and
        # 537-case audit lookups avoid repeated table scans.
        scopes_by_case: dict[str, list[ScopeRecord]] = defaultdict(list)
        peer_scopes: list[ScopeRecord] = []
        for scope in self._raw.scopes.values():
            if scope.is_peer:
                peer_scopes.append(scope)
            else:
                assert scope.case_id is not None
                scopes_by_case[scope.case_id].append(scope)

        self._scopes_by_case: dict[str, tuple[ScopeRecord, ...]] = {
            cid: tuple(sorted(rows, key=lambda s: s.scope_id))
            for cid, rows in scopes_by_case.items()
        }

        delivs_by_scope: dict[str, list[DeliveryRecord]] = defaultdict(list)
        peer_delivs_by_campaign: dict[str, list[DeliveryRecord]] = defaultdict(list)
        for deliv in self._raw.deliveries.values():
            scope = self._raw.scopes[deliv.scope_id]
            ad = self._raw.ads[deliv.ad_id]
            if scope.is_peer:
                peer_delivs_by_campaign[ad.campaign_id].append(deliv)
            else:
                delivs_by_scope[deliv.scope_id].append(deliv)

        self._delivs_by_scope: dict[str, tuple[DeliveryRecord, ...]] = {
            sid: tuple(sorted(rows, key=lambda d: (d.delivery_date, d.delivery_id)))
            for sid, rows in delivs_by_scope.items()
        }
        self._peer_delivs_by_campaign: dict[str, tuple[DeliveryRecord, ...]] = {
            camp: tuple(sorted(rows, key=lambda d: (d.delivery_date, d.delivery_id)))
            for camp, rows in peer_delivs_by_campaign.items()
        }

        out_by_deliv: dict[str, list[OutcomeSnapshot]] = defaultdict(list)
        for out in self._raw.outcome_reports:
            out_by_deliv[out.delivery_id].append(out)
        self._outcomes_by_delivery: dict[str, tuple[OutcomeSnapshot, ...]] = {
            did: tuple(sorted(rows, key=lambda r: (r.reported_on, r.report_id)))
            for did, rows in out_by_deliv.items()
        }

        sec_by_deliv: dict[str, list[SecondarySnapshot]] = defaultdict(list)
        for sec in self._raw.secondary_reports:
            sec_by_deliv[sec.delivery_id].append(sec)
        self._secondaries_by_delivery: dict[str, tuple[SecondarySnapshot, ...]] = {
            did: tuple(sorted(rows, key=lambda r: (r.reported_on, r.report_id)))
            for did, rows in sec_by_deliv.items()
        }

        lim_by_scope: dict[str, list[AdLimitRecord]] = defaultdict(list)
        for lim in self._raw.ad_limits:
            lim_by_scope[lim.scope_id].append(lim)
        self._limits_by_scope: dict[str, tuple[AdLimitRecord, ...]] = {
            sid: tuple(sorted(rows, key=lambda r: (r.ad_id, r.reported_on, r.effective_on, r.limit_id)))
            for sid, rows in lim_by_scope.items()
        }

        ab_by_deliv: dict[str, list[ABTestAssignment]] = defaultdict(list)
        for ab in self._raw.ab_tests:
            ab_by_deliv[ab.delivery_id].append(ab)
        self._ab_by_delivery: dict[str, tuple[ABTestAssignment, ...]] = {
            did: tuple(sorted(rows, key=lambda r: (r.comparison_id, r.arm_id, r.delivery_id)))
            for did, rows in ab_by_deliv.items()
        }

        seg_by_deliv: dict[str, list[VideoSegmentRecord]] = defaultdict(list)
        for seg in self._raw.video_segments:
            seg_by_deliv[seg.delivery_id].append(seg)
        self._segments_by_delivery: dict[str, tuple[VideoSegmentRecord, ...]] = {
            did: tuple(
                sorted(rows, key=lambda r: (r.segment_start_ms, r.segment_end_ms, r.segment_report_id))
            )
            for did, rows in seg_by_deliv.items()
        }

    @property
    def dataset_dir(self) -> Path:
        return self._dataset_dir

    @property
    def raw_dataset(self) -> RawDataset:
        """Internal raw dataset accessor intended for offline audit reconciliation only."""
        return self._raw

    @property
    def case_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._raw.requests.keys()))

    def get_case(self, case_id: str) -> CaseEvidence:
        """Assemble the cutoff-filtered, case-scoped evidence view for `case_id`.

        Raises `UnknownCaseError` if `case_id` is not present in the dataset.
        """
        if case_id not in self._raw.requests:
            raise UnknownCaseError(f"Unknown case_id: {case_id!r}.")

        req = self._raw.requests[case_id]
        brief = self._raw.briefs[req.campaign_id]
        as_of = req.as_of
        prov: list[ProvenanceRecord] = []
        flags: list[str] = _detect_brief_differences(req, brief)

        # Request and brief provenance
        prov.append(
            ProvenanceRecord(
                source_id=req.case_id,
                lookup_key=f"request:{req.case_id}",
                category="request",
                dataset_file=req.source_file,
                table_or_doc=req.source_file,
                primary_key=(req.case_id,),
                parent_links=(("campaign_id", req.campaign_id),),
                metadata=(("origin", req.origin), ("row_number", str(req.row_number))),
            )
        )
        prov.append(
            ProvenanceRecord(
                source_id=brief.campaign_id,
                lookup_key=f"brief:{brief.campaign_id}",
                category="brief",
                dataset_file=brief.relative_path,
                table_or_doc="campaign_brief",
                primary_key=(brief.campaign_id,),
                parent_links=(("case_id", req.case_id),),
            )
        )

        # Client scopes (preserve eligible, ineligible, and empty scopes)
        client_scopes = self._scopes_by_case.get(case_id, ())
        eligible_ids = tuple(s.scope_id for s in client_scopes if s.eligible == 1)
        ineligible_ids = tuple(s.scope_id for s in client_scopes if s.eligible == 0)

        for scope in client_scopes:
            prov.append(
                ProvenanceRecord(
                    source_id=scope.scope_id,
                    lookup_key=f"scope:{scope.scope_id}",
                    category="scope",
                    dataset_file="case_scopes.sqlite",
                    table_or_doc="case_scopes",
                    primary_key=(scope.scope_id,),
                    parent_links=(("case_id", case_id),),
                    metadata=(("eligible", str(scope.eligible)), ("region", scope.region)),
                )
            )

        # Visible client deliveries (each delivery_id appears ONCE -> prevents spend multiplication)
        delivery_bundles: list[ClientDeliveryBundle] = []
        visible_delivery_ids: set[str] = set()
        visible_delivs_by_scope: dict[str, int] = defaultdict(int)
        indexed_ads: set[str] = set()
        indexed_media_keys: set[str] = set()
        visible_ab_assignments: list[ABTestAssignment] = []

        for scope in client_scopes:
            for deliv in self._delivs_by_scope.get(scope.scope_id, ()):
                d_dec = check_delivery_visibility(deliv.delivery_date, as_of)
                if not d_dec.visible:
                    continue

                visible_delivery_ids.add(deliv.delivery_id)
                visible_delivs_by_scope[scope.scope_id] += 1
                ad = self._raw.ads[deliv.ad_id]

                prov.append(
                    ProvenanceRecord(
                        source_id=deliv.delivery_id,
                        lookup_key=f"delivery:{deliv.delivery_id}",
                        category="delivery",
                        dataset_file="delivery_report.sqlite",
                        table_or_doc="delivery_report",
                        primary_key=(deliv.delivery_id,),
                        parent_links=(
                            ("case_id", case_id),
                            ("scope_id", scope.scope_id),
                            ("ad_id", ad.ad_id),
                        ),
                        delivery_date=deliv.delivery_date,
                    )
                )

                if ad.ad_id not in indexed_ads:
                    indexed_ads.add(ad.ad_id)
                    prov.append(
                        ProvenanceRecord(
                            source_id=ad.ad_id,
                            lookup_key=f"ad:{ad.ad_id}",
                            category="ad",
                            dataset_file="ads.sqlite",
                            table_or_doc="ads",
                            primary_key=(ad.ad_id,),
                            parent_links=(("campaign_id", ad.campaign_id), ("case_id", case_id)),
                            metadata=(("ad_source", ad.ad_source), ("brand", ad.brand)),
                        )
                    )
                    for asset in ad.media_assets:
                        m_key = f"media:{ad.ad_id}:card_{asset.card_index}:{asset.file_info.relative_path}"
                        if m_key not in indexed_media_keys:
                            indexed_media_keys.add(m_key)
                            prov.append(
                                ProvenanceRecord(
                                    source_id=asset.file_info.relative_path,
                                    lookup_key=m_key,
                                    category="media_asset",
                                    dataset_file=asset.file_info.relative_path,
                                    table_or_doc="media",
                                    primary_key=(asset.file_info.relative_path,),
                                    parent_links=(("ad_id", ad.ad_id), ("case_id", case_id)),
                                    metadata=(
                                        ("card_index", str(asset.card_index)),
                                        ("format", asset.file_info.detected_format),
                                    ),
                                )
                            )

                # Outcome reports filtered by reported_on <= as_of (parent delivery is visible)
                qualifying_outs: list[OutcomeSnapshot] = []
                funnel_map: dict[str, list[OutcomeSnapshot]] = defaultdict(list)
                other_out_map: dict[str, list[OutcomeSnapshot]] = defaultdict(list)
                for out in self._outcomes_by_delivery.get(deliv.delivery_id, ()):
                    o_dec = check_report_visibility(out.reported_on, as_of, parent_visible=True)
                    if not o_dec.visible:
                        continue
                    if out.stage == "outcome" and out.event == req.success_event:
                        qualifying_outs.append(out)
                        if is_pending_snapshot(out.count, out.settles_on):
                            flags.append(
                                f"pending_outcome:{deliv.delivery_id}:{out.report_id}:settles_{out.settles_on}"
                            )
                    elif out.stage == "funnel":
                        funnel_map[out.event].append(out)
                    else:
                        other_out_map[out.event].append(out)

                    prov.append(
                        ProvenanceRecord(
                            source_id=out.report_id,
                            lookup_key=f"outcome_report:{out.report_id}",
                            category="outcome_report",
                            dataset_file="outcome_reports.sqlite",
                            table_or_doc="outcome_reports",
                            primary_key=(out.report_id,),
                            parent_links=(("delivery_id", deliv.delivery_id), ("case_id", case_id)),
                            reported_on=out.reported_on,
                            metadata=(
                                ("stage", out.stage),
                                ("event", out.event),
                                ("is_qualifying_event", str(out.stage == "outcome" and out.event == req.success_event)),
                            ),
                        )
                    )

                if not qualifying_outs:
                    flags.append(f"missing_qualifying_outcome:{deliv.delivery_id}")

                # Secondary reports: separate requested metric from off-metric rows,
                # preserving distinct review window lengths (`window_days`) for Phase 3.
                req_sec_map: dict[int, list[SecondarySnapshot]] = defaultdict(list)
                other_sec_map: dict[tuple[str, int], list[SecondarySnapshot]] = defaultdict(list)
                for sec in self._secondaries_by_delivery.get(deliv.delivery_id, ()):
                    s_dec = check_report_visibility(sec.reported_on, as_of, parent_visible=True)
                    if not s_dec.visible:
                        continue
                    is_req_metric = sec.metric == req.secondary_metric
                    if is_req_metric:
                        req_sec_map[sec.window_days].append(sec)
                        if is_pending_snapshot(sec.numerator, sec.settles_on):
                            flags.append(
                                f"pending_secondary:{deliv.delivery_id}:{sec.report_id}:settles_{sec.settles_on}"
                            )
                    else:
                        other_sec_map[(sec.metric, sec.window_days)].append(sec)
                        flags.append(
                            f"off_metric_secondary:{deliv.delivery_id}:{sec.report_id}:{sec.metric}"
                        )

                    prov.append(
                        ProvenanceRecord(
                            source_id=sec.report_id,
                            lookup_key=f"secondary_report:{sec.report_id}",
                            category="secondary_report",
                            dataset_file="secondary_reports.sqlite",
                            table_or_doc="secondary_reports",
                            primary_key=(sec.report_id,),
                            parent_links=(("delivery_id", deliv.delivery_id), ("case_id", case_id)),
                            reported_on=sec.reported_on,
                            metadata=(
                                ("metric", sec.metric),
                                ("window_days", str(sec.window_days)),
                                ("is_requested_metric", str(is_req_metric)),
                            ),
                        )
                    )

                if not req_sec_map:
                    flags.append(f"missing_requested_secondary:{deliv.delivery_id}")

                # Video segments filtered by reported_on <= as_of (segment bounds remain relative to original video)
                vis_segs: list[VideoSegmentRecord] = []
                for seg in self._segments_by_delivery.get(deliv.delivery_id, ()):
                    v_dec = check_report_visibility(seg.reported_on, as_of, parent_visible=True)
                    if not v_dec.visible:
                        continue
                    vis_segs.append(seg)
                    prov.append(
                        ProvenanceRecord(
                            source_id=seg.segment_report_id,
                            lookup_key=f"video_segment:{seg.segment_report_id}",
                            category="video_segment",
                            dataset_file="video_segment_metrics.sqlite",
                            table_or_doc="video_segment_metrics",
                            primary_key=(seg.segment_report_id,),
                            parent_links=(
                                ("delivery_id", deliv.delivery_id),
                                ("ad_id", ad.ad_id),
                                ("case_id", case_id),
                            ),
                            reported_on=seg.reported_on,
                            metadata=(("segment_bounds_ms", f"{seg.segment_start_ms}-{seg.segment_end_ms}"),),
                        )
                    )

                # Collect visible A/B assignments linked to this visible delivery
                for ab in self._ab_by_delivery.get(deliv.delivery_id, ()):
                    a_dec = check_report_visibility(ab.reported_on, as_of, parent_visible=True)
                    if not a_dec.visible:
                        continue
                    visible_ab_assignments.append(ab)

                delivery_bundles.append(
                    ClientDeliveryBundle(
                        delivery=deliv,
                        scope=scope,
                        ad=ad,
                        qualifying_outcome_history=tuple(qualifying_outs),
                        funnel_outcome_histories=tuple(
                            (ev, tuple(rows)) for ev, rows in sorted(funnel_map.items())
                        ),
                        other_outcome_histories=tuple(
                            (ev, tuple(rows)) for ev, rows in sorted(other_out_map.items())
                        ),
                        requested_secondary_histories=tuple(
                            (win, tuple(rows)) for win, rows in sorted(req_sec_map.items())
                        ),
                        other_secondary_histories=tuple(
                            (key, tuple(rows)) for key, rows in sorted(other_sec_map.items())
                        ),
                        video_segments=tuple(vis_segs),
                    )
                )

        empty_scope_ids = tuple(
            s.scope_id for s in client_scopes if visible_delivs_by_scope.get(s.scope_id, 0) == 0
        )
        for sid in empty_scope_ids:
            flags.append(f"empty_scope_no_visible_deliveries:{sid}")

        # Ad limits grouped by (scope_id, ad_id), strictly separating active vs future-effective
        lim_active_map: dict[tuple[str, str], list[AdLimitRecord]] = defaultdict(list)
        lim_future_map: dict[tuple[str, str], list[AdLimitRecord]] = defaultdict(list)
        for scope in client_scopes:
            for lim in self._limits_by_scope.get(scope.scope_id, ()):
                l_dec = check_limit_status(lim.reported_on, lim.effective_on, as_of)
                if not l_dec.visible:
                    continue
                pair_key = (lim.scope_id, lim.ad_id)
                if l_dec.active_effective:
                    lim_active_map[pair_key].append(lim)
                    cat = "ad_limit"
                else:
                    lim_future_map[pair_key].append(lim)
                    cat = "ad_limit_future"
                    flags.append(
                        f"announced_future_limit:{lim.limit_id}:{lim.scope_id}:{lim.ad_id}:eff_{lim.effective_on}"
                    )
                prov.append(
                    ProvenanceRecord(
                        source_id=lim.limit_id,
                        lookup_key=f"{cat}:{lim.limit_id}",
                        category=cat,
                        dataset_file="ad_limits.sqlite",
                        table_or_doc="ad_limits",
                        primary_key=(lim.limit_id,),
                        parent_links=(
                            ("case_id", case_id),
                            ("scope_id", lim.scope_id),
                            ("ad_id", lim.ad_id),
                        ),
                        reported_on=lim.reported_on,
                        effective_on=lim.effective_on,
                        metadata=(("status", l_dec.reason),),
                    )
                )

        limit_groups: list[LimitGroup] = []
        for pair_key in sorted(set(lim_active_map) | set(lim_future_map)):
            actives = tuple(
                sorted(lim_active_map.get(pair_key, ()), key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
            )
            futures = tuple(
                sorted(lim_future_map.get(pair_key, ()), key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
            )
            all_vis = actives + futures
            same_day_tie = len({r.reported_on for r in all_vis}) < len(all_vis)
            active_same_eff_tie = len({(r.effective_on, r.reported_on) for r in actives}) < len(actives)
            if same_day_tie:
                flags.append(f"ad_limit_same_day_tie:{pair_key[0]}:{pair_key[1]}")
            limit_groups.append(
                LimitGroup(
                    scope_id=pair_key[0],
                    ad_id=pair_key[1],
                    active_limits=actives,
                    announced_future_limits=futures,
                    has_same_day_publication_tie=same_day_tie,
                    has_unresolved_conflict=active_same_eff_tie,
                )
            )

        # Comparisons grouped by comparison_id -> arm_id (preserving multi-delivery arms without pooling)
        ab_by_comp: dict[str, list[ABTestAssignment]] = defaultdict(list)
        for ab in visible_ab_assignments:
            ab_by_comp[ab.comparison_id].append(ab)
            prov.append(
                ProvenanceRecord(
                    source_id=ab.comparison_id,
                    lookup_key=f"ab_test:{ab.comparison_id}:{ab.arm_id}:{ab.delivery_id}",
                    category="ab_test",
                    dataset_file="ab_tests.sqlite",
                    table_or_doc="ab_tests",
                    primary_key=(ab.comparison_id, ab.arm_id, ab.delivery_id),
                    parent_links=(("case_id", case_id), ("delivery_id", ab.delivery_id)),
                    reported_on=ab.reported_on,
                    metadata=(("arm_id", ab.arm_id),),
                )
            )

        comparisons: list[ComparisonBundle] = []
        for comp_id, rows in sorted(ab_by_comp.items()):
            arms_map: dict[str, list[ABTestAssignment]] = defaultdict(list)
            for r in rows:
                arms_map[r.arm_id].append(r)
            arm_bundles = tuple(
                ComparisonArmBundle(
                    arm_id=arm_id,
                    assignments=tuple(sorted(arows, key=lambda x: x.delivery_id)),
                    delivery_ids=tuple(sorted(x.delivery_id for x in arows)),
                )
                for arm_id, arows in sorted(arms_map.items())
            )
            comp_scopes = tuple(sorted({self._raw.deliveries[r.delivery_id].scope_id for r in rows}))
            comparisons.append(
                ComparisonBundle(
                    comparison_id=comp_id,
                    reported_on=max(r.reported_on for r in rows),
                    arms=arm_bundles,
                    scope_ids=comp_scopes,
                    spans_multiple_scopes=len(comp_scopes) > 1,
                    has_multi_delivery_arm=any(len(a.delivery_ids) > 1 for a in arm_bundles),
                )
            )

        # Distinct peer collection: restricted to req.campaign_id AND filtered against req.as_of
        peer_bundles: list[PeerDeliveryBundle] = []
        for p_deliv in self._peer_delivs_by_campaign.get(req.campaign_id, ()):
            pd_dec = check_delivery_visibility(p_deliv.delivery_date, as_of)
            if not pd_dec.visible:
                continue
            p_scope = self._raw.scopes[p_deliv.scope_id]
            p_ad = self._raw.ads[p_deliv.ad_id]

            prov.append(
                ProvenanceRecord(
                    source_id=p_scope.scope_id,
                    lookup_key=f"peer_scope:{p_scope.scope_id}",
                    category="peer_scope",
                    dataset_file="case_scopes.sqlite",
                    table_or_doc="case_scopes",
                    primary_key=(p_scope.scope_id,),
                    parent_links=(("campaign_id", req.campaign_id), ("case_id", case_id)),
                )
            )
            prov.append(
                ProvenanceRecord(
                    source_id=p_deliv.delivery_id,
                    lookup_key=f"peer_delivery:{p_deliv.delivery_id}",
                    category="peer_delivery",
                    dataset_file="delivery_report.sqlite",
                    table_or_doc="delivery_report",
                    primary_key=(p_deliv.delivery_id,),
                    parent_links=(
                        ("campaign_id", req.campaign_id),
                        ("scope_id", p_scope.scope_id),
                        ("ad_id", p_ad.ad_id),
                    ),
                    delivery_date=p_deliv.delivery_date,
                )
            )
            if p_ad.ad_id not in indexed_ads:
                indexed_ads.add(p_ad.ad_id)
                prov.append(
                    ProvenanceRecord(
                        source_id=p_ad.ad_id,
                        lookup_key=f"ad:{p_ad.ad_id}",
                        category="ad",
                        dataset_file="ads.sqlite",
                        table_or_doc="ads",
                        primary_key=(p_ad.ad_id,),
                        parent_links=(("campaign_id", p_ad.campaign_id), ("case_id", case_id)),
                        metadata=(("ad_source", p_ad.ad_source), ("brand", p_ad.brand)),
                    )
                )
                for asset in p_ad.media_assets:
                    m_key = f"media:{p_ad.ad_id}:card_{asset.card_index}:{asset.file_info.relative_path}"
                    if m_key not in indexed_media_keys:
                        indexed_media_keys.add(m_key)
                        prov.append(
                            ProvenanceRecord(
                                source_id=asset.file_info.relative_path,
                                lookup_key=m_key,
                                category="media_asset",
                                dataset_file=asset.file_info.relative_path,
                                table_or_doc="media",
                                primary_key=(asset.file_info.relative_path,),
                                parent_links=(("ad_id", p_ad.ad_id), ("case_id", case_id)),
                                metadata=(
                                    ("card_index", str(asset.card_index)),
                                    ("format", asset.file_info.detected_format),
                                ),
                            )
                        )

            p_out_map: dict[tuple[str, str], list[OutcomeSnapshot]] = defaultdict(list)
            for out in self._outcomes_by_delivery.get(p_deliv.delivery_id, ()):
                if check_report_visibility(out.reported_on, as_of, parent_visible=True).visible:
                    p_out_map[(out.stage, out.event)].append(out)
                    prov.append(
                        ProvenanceRecord(
                            source_id=out.report_id,
                            lookup_key=f"peer_outcome_report:{out.report_id}",
                            category="peer_outcome_report",
                            dataset_file="outcome_reports.sqlite",
                            table_or_doc="outcome_reports",
                            primary_key=(out.report_id,),
                            parent_links=(("delivery_id", p_deliv.delivery_id), ("campaign_id", req.campaign_id)),
                            reported_on=out.reported_on,
                            metadata=(("stage", out.stage), ("event", out.event)),
                        )
                    )

            p_sec_map: dict[tuple[str, int], list[SecondarySnapshot]] = defaultdict(list)
            for sec in self._secondaries_by_delivery.get(p_deliv.delivery_id, ()):
                if check_report_visibility(sec.reported_on, as_of, parent_visible=True).visible:
                    p_sec_map[(sec.metric, sec.window_days)].append(sec)
                    prov.append(
                        ProvenanceRecord(
                            source_id=sec.report_id,
                            lookup_key=f"peer_secondary_report:{sec.report_id}",
                            category="peer_secondary_report",
                            dataset_file="secondary_reports.sqlite",
                            table_or_doc="secondary_reports",
                            primary_key=(sec.report_id,),
                            parent_links=(("delivery_id", p_deliv.delivery_id), ("campaign_id", req.campaign_id)),
                            reported_on=sec.reported_on,
                            metadata=(("metric", sec.metric), ("window_days", str(sec.window_days))),
                        )
                    )

            missing_peer_sec = len(p_sec_map) == 0
            if missing_peer_sec:
                flags.append(f"peer_missing_secondary:{p_deliv.delivery_id}")

            peer_bundles.append(
                PeerDeliveryBundle(
                    delivery=p_deliv,
                    scope=p_scope,
                    ad=p_ad,
                    outcome_histories=tuple((k, tuple(v)) for k, v in sorted(p_out_map.items())),
                    secondary_histories=tuple((k, tuple(v)) for k, v in sorted(p_sec_map.items())),
                    missing_secondary_report=missing_peer_sec,
                )
            )

        return CaseEvidence(
            case_id=case_id,
            request=req,
            brief=brief,
            as_of=as_of,
            client_scopes=client_scopes,
            eligible_scope_ids=eligible_ids,
            ineligible_scope_ids=ineligible_ids,
            empty_scope_ids=empty_scope_ids,
            deliveries=tuple(
                sorted(delivery_bundles, key=lambda b: (b.scope.scope_id, b.delivery.delivery_date, b.delivery.delivery_id))
            ),
            ad_limits=tuple(limit_groups),
            comparisons=tuple(comparisons),
            peer_deliveries=tuple(peer_bundles),
            provenance=CaseProvenanceIndex(case_id, prov),
            flags=tuple(sorted(set(flags))),
        )
