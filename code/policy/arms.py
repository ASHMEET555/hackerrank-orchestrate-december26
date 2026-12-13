"""Pure reconstruction of completed A/B comparisons from assigned delivery triples.

Purpose:
    Rebuild every visible completed A/B comparison in `CaseEvidence.comparisons`
    strictly from its assigned `(comparison_id, arm_id, delivery_id)` triples,
    supplying both arms' exact spend, qualifying counts, primary/secondary
    performance, limit status, coverage, pooling compatibility, and observed vs.
    declared dimension differences without inferring causality or picking a winner.

Inputs:
    `case: CaseEvidence` and optional precomputed `CasePerformanceReport`.
    Pure stdlib over scoped Phase 2/3 objects; zero direct SQL, zero global store.

Outputs:
    `CaseArmsReport`: immutable comparison reconstructions (`ComparisonPerformance`)
    and per-arm bundles (`ArmPerformance`) with complete member lineage and
    structural integrity diagnostics.

Important invariants:
    - Joins strictly on assigned `(comparison_id, arm_id, delivery_id)` triples;
      never pulls unassigned deliveries sharing the same `ad_id` or `scope_id`
      (unassigned distractors are listed separately as diagnostics).
    - Every assigned triple is verified against `case.provenance.resolve_lookup_key`
      with composite key `ab_test:{comparison_id}:{arm_id}:{delivery_id}` and
      inclusive `reported_on <= case.as_of`.
    - Detects duplicate triples, cross-arm delivery overlap, missing arms
      (`< 2` arms), missing/unresolved deliveries, and cross-scope arms.
    - Pools multi-delivery arms ONLY when cohorts are structurally compatible
      (disjoint assigned deliveries, single scope, single ad, compatible windows,
      and full coverage), summing raw spend and raw counts before division.
      Cross-scope arms (`len(scope_ids) > 1`) preserve individual members and
      exact `total_assigned_spend_usd` while withholding pooled rates.
    - Observed dimension differences (audience, placement, channel, dates,
      language, spend, etc.) are reported separately from declared `held_fixed` /
      `changed_element` text. Copy language vs. audience language and visual/video
      creative details remain explicitly unverified here.
    - Never credits a single creative element, infers causality, selects a winner,
      or proposes a new test.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from context.case import CaseEvidence, ClientDeliveryBundle, ComparisonArmBundle, ComparisonBundle
from load.models import ABTestAssignment, ProvenanceResolutionError

from .metrics import (
    CasePerformanceReport,
    DeliveryPerformance,
    PrimaryMetricResult,
    SecondaryMetricResult,
    aggregate_member_deliveries,
    fraction_to_worked_decimal,
    reconstruct_performance,
    validate_performance_report,
)


class ArmIntegrityError(ValueError):
    """Raised when an A/B comparison references a foreign, late, or unverified delivery/assignment."""


@dataclass(frozen=True)
class ArmPerformance:
    """Exact historical performance and lineage for one arm of a completed A/B comparison."""

    comparison_id: str
    arm_id: str
    assignments: tuple[ABTestAssignment, ...]
    delivery_ids: tuple[str, ...]
    ad_ids: tuple[str, ...]
    scope_ids: tuple[str, ...]
    delivery_dates: tuple[date, ...]
    member_metrics: tuple[DeliveryPerformance, ...]
    total_assigned_spend_usd: Decimal
    pooling_supported: bool
    pooling_reasons: tuple[str, ...]
    primary: PrimaryMetricResult
    secondary: SecondaryMetricResult
    assignment_methods: tuple[str, ...]
    changed_elements: tuple[str, ...]
    held_fixed_clauses: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]
    assignment_lookup_keys: tuple[str, ...]


@dataclass(frozen=True)
class ObservedDimensionComparison:
    """Factual comparison of observable structured dimensions across arms, separate from declared prose."""

    dimension: str
    values_by_arm: tuple[tuple[str, tuple[str, ...]], ...]
    differs_across_arms: bool


@dataclass(frozen=True)
class DirectionalComparison:
    """Purely descriptive numeric direction relative to a named baseline arm (never causal)."""

    available: bool
    baseline_arm_id: str | None
    compared_arm_id: str | None
    objective: str
    direction: str  # "lower" | "higher" | "equal" | "unavailable"
    exact_delta: Fraction | None
    formatted_delta: Decimal | None
    baseline_meets_secondary_limit: bool | None
    compared_meets_secondary_limit: bool | None
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonPerformance:
    """Complete reconstructed evidence for one visible A/B comparison."""

    case_id: str
    comparison_id: str
    reported_on: date
    arms: tuple[ArmPerformance, ...]
    assigned_triples: tuple[tuple[str, str, str], ...]
    scope_ids: tuple[str, ...]
    spans_multiple_scopes: bool
    has_multi_delivery_arm: bool
    design_complete: bool
    design_issues: tuple[str, ...]
    metadata_variations: tuple[str, ...]
    unassigned_same_ad_or_scope_deliveries: tuple[str, ...]
    observed_dimensions: tuple[ObservedDimensionComparison, ...]
    declared_changed_elements: tuple[tuple[str, tuple[str, ...]], ...]
    declared_held_fixed: tuple[tuple[str, tuple[str, ...]], ...]
    declared_assignment_methods: tuple[tuple[str, tuple[str, ...]], ...]
    directional_summary: DirectionalComparison
    unverified_notes: tuple[str, ...]
    supporting_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class CaseArmsReport:
    """Complete immutable Phase 3 A/B comparison reconstruction for one marketing request."""

    case_id: str
    as_of: date
    comparisons: tuple[ComparisonPerformance, ...]
    total_comparisons: int
    total_arms: int
    total_assignments: int

    def get_comparison(self, comparison_id: str) -> ComparisonPerformance:
        for comp in self.comparisons:
            if comp.comparison_id == comparison_id:
                return comp
        raise KeyError(f"Comparison {comparison_id!r} not in CaseArmsReport for {self.case_id!r}.")


def _build_observed_dimensions(
    arms: tuple[ArmPerformance, ...],
    bundle_by_id: dict[str, ClientDeliveryBundle],
) -> tuple[ObservedDimensionComparison, ...]:
    """Compare observable structured scope, delivery, and catalog dimensions across arms."""
    specs: tuple[tuple[str, object], ...] = (
        ("scope_id", lambda b: b.scope.scope_id),
        ("country", lambda b: b.scope.country),
        ("region", lambda b: b.scope.region),
        ("audience", lambda b: b.scope.audience),
        ("platform", lambda b: b.scope.platform),
        ("channel", lambda b: b.scope.channel),
        ("device", lambda b: b.scope.device),
        ("os", lambda b: b.scope.os),
        ("scope_language", lambda b: b.scope.language or "<unspecified>"),
        ("age_band", lambda b: b.scope.age_band),
        ("ad_id", lambda b: b.ad.ad_id),
        ("delivery_date", lambda b: b.delivery.delivery_date.isoformat()),
        ("cta", lambda b: b.ad.cta or "<none>"),
        ("media_paths", lambda b: b.ad.raw_media_path or "<text_only>"),
    )

    out: list[ObservedDimensionComparison] = []
    for dim_name, getter in specs:
        per_arm: list[tuple[str, tuple[str, ...]]] = []
        distinct_arm_sets: list[tuple[str, ...]] = []
        for arm in arms:
            vals = tuple(sorted({str(getter(bundle_by_id[did])) for did in arm.delivery_ids if did in bundle_by_id}))
            per_arm.append((arm.arm_id, vals))
            distinct_arm_sets.append(vals)
        differs = len(set(distinct_arm_sets)) > 1
        out.append(
            ObservedDimensionComparison(
                dimension=dim_name,
                values_by_arm=tuple(per_arm),
                differs_across_arms=differs,
            )
        )

    # Also compare total assigned arm spend separately as an observed dimension.
    spend_by_arm = tuple((arm.arm_id, (str(arm.total_assigned_spend_usd),)) for arm in arms)
    spend_differs = len({vals for _, vals in spend_by_arm}) > 1
    out.append(
        ObservedDimensionComparison(
            dimension="total_assigned_spend_usd",
            values_by_arm=spend_by_arm,
            differs_across_arms=spend_differs,
        )
    )
    return tuple(out)


def _build_directional_summary(
    arms: tuple[ArmPerformance, ...],
    *,
    objective: str,
    design_complete: bool,
    design_issues: tuple[str, ...],
) -> DirectionalComparison:
    """Report factual direction only when both arms are compatible, settled, and design-complete."""
    if not design_complete or len(arms) != 2:
        return DirectionalComparison(
            available=False,
            baseline_arm_id=arms[0].arm_id if arms else None,
            compared_arm_id=arms[1].arm_id if len(arms) > 1 else None,
            objective=objective,
            direction="unavailable",
            exact_delta=None,
            formatted_delta=None,
            baseline_meets_secondary_limit=arms[0].secondary.meets_limit if arms else None,
            compared_meets_secondary_limit=arms[1].secondary.meets_limit if len(arms) > 1 else None,
            reasons=design_issues or ("requires_exactly_two_complete_arms",),
        )

    base_arm, cmp_arm = arms[0], arms[1]
    reasons: list[str] = []
    if not base_arm.pooling_supported or not cmp_arm.pooling_supported:
        reasons.append("pooling_unsupported_on_one_or_both_arms")
    if base_arm.primary.status != "confirmed" or cmp_arm.primary.status != "confirmed":
        reasons.append(
            f"primary_not_confirmed:baseline={base_arm.primary.status},compared={cmp_arm.primary.status}"
        )

    if reasons or base_arm.primary.exact_value is None or cmp_arm.primary.exact_value is None:
        return DirectionalComparison(
            available=False,
            baseline_arm_id=base_arm.arm_id,
            compared_arm_id=cmp_arm.arm_id,
            objective=objective,
            direction="unavailable",
            exact_delta=None,
            formatted_delta=None,
            baseline_meets_secondary_limit=base_arm.secondary.meets_limit,
            compared_meets_secondary_limit=cmp_arm.secondary.meets_limit,
            reasons=tuple(reasons),
        )

    delta = cmp_arm.primary.exact_value - base_arm.primary.exact_value
    if delta < 0:
        direction = "lower"
    elif delta > 0:
        direction = "higher"
    else:
        direction = "equal"

    fmt_delta = (
        Decimal(int(delta))
        if objective == "max_confirmed_outcomes" and delta.denominator == 1
        else fraction_to_worked_decimal(delta, places=2)
    )
    return DirectionalComparison(
        available=True,
        baseline_arm_id=base_arm.arm_id,
        compared_arm_id=cmp_arm.arm_id,
        objective=objective,
        direction=direction,
        exact_delta=delta,
        formatted_delta=fmt_delta,
        baseline_meets_secondary_limit=base_arm.secondary.meets_limit,
        compared_meets_secondary_limit=cmp_arm.secondary.meets_limit,
        reasons=(f"descriptive_delta_relative_to:{base_arm.arm_id}",),
    )


def _reconstruct_one_comparison(
    case: CaseEvidence,
    comp: ComparisonBundle,
    perf: CasePerformanceReport,
    bundle_by_id: dict[str, ClientDeliveryBundle],
    deliv_perf_by_id: dict[str, DeliveryPerformance],
) -> ComparisonPerformance:
    """Validate and reconstruct one visible comparison from its assigned triples."""
    req = case.request
    design_issues: list[str] = []
    metadata_variations: list[str] = []
    seen_triples: Counter[tuple[str, str, str]] = Counter()
    delivery_to_arms: dict[str, list[str]] = {}

    # 1. Validate every assignment row against cutoff, case deliveries, and composite provenance key.
    ordered_arms_in: tuple[ComparisonArmBundle, ...] = tuple(sorted(comp.arms, key=lambda a: a.arm_id))
    for arm_in in ordered_arms_in:
        if not arm_in.assignments:
            design_issues.append(f"empty_arm:{arm_in.arm_id}")
        for asgn in arm_in.assignments:
            if asgn.comparison_id != comp.comparison_id or asgn.arm_id != arm_in.arm_id:
                raise ArmIntegrityError(
                    f"case={case.case_id} comparison={comp.comparison_id} arm={arm_in.arm_id}: "
                    f"assignment key mismatch ({asgn.comparison_id!r}, {asgn.arm_id!r})."
                )
            if asgn.reported_on > case.as_of:
                raise ArmIntegrityError(
                    f"case={case.case_id} comparison={comp.comparison_id} arm={arm_in.arm_id} "
                    f"delivery={asgn.delivery_id}: late assignment (reported_on={asgn.reported_on} > as_of={case.as_of})."
                )
            lookup_key = f"ab_test:{asgn.comparison_id}:{asgn.arm_id}:{asgn.delivery_id}"
            try:
                prec = case.provenance.resolve_lookup_key(lookup_key)
            except ProvenanceResolutionError as exc:
                raise ArmIntegrityError(
                    f"case={case.case_id} comparison={comp.comparison_id}: "
                    f"unverified assignment lookup_key {lookup_key!r} ({exc})."
                ) from exc
            if prec.category != "ab_test" or prec.primary_key != (
                asgn.comparison_id,
                asgn.arm_id,
                asgn.delivery_id,
            ):
                raise ArmIntegrityError(
                    f"case={case.case_id} comparison={comp.comparison_id}: "
                    f"provenance mismatch for {lookup_key!r} (actual pk={prec.primary_key!r})."
                )
            if asgn.delivery_id not in deliv_perf_by_id:
                raise ArmIntegrityError(
                    f"case={case.case_id} comparison={comp.comparison_id} arm={arm_in.arm_id}: "
                    f"assigned delivery {asgn.delivery_id!r} missing from visible case deliveries."
                )

            triple = (asgn.comparison_id, asgn.arm_id, asgn.delivery_id)
            seen_triples[triple] += 1
            delivery_to_arms.setdefault(asgn.delivery_id, []).append(arm_in.arm_id)

    duplicate_triples = sorted(t for t, c in seen_triples.items() if c > 1)
    if duplicate_triples:
        design_issues.append(f"duplicate_assignments:{duplicate_triples}")

    overlapping_deliveries = sorted(
        did for did, arm_list in delivery_to_arms.items() if len(set(arm_list)) > 1
    )
    if overlapping_deliveries:
        design_issues.append(f"cross_arm_delivery_overlap:{overlapping_deliveries}")

    if len(ordered_arms_in) < 2:
        design_issues.append(f"incomplete_arm_count:{len(ordered_arms_in)}")

    # Check reported_on consistency across assignments of the same comparison.
    all_rep_dates = sorted({a.reported_on for arm in ordered_arms_in for a in arm.assignments})
    if len(all_rep_dates) > 1:
        metadata_variations.append(f"differing_assignment_reported_on:{[d.isoformat() for d in all_rep_dates]}")

    # 2. Reconstruct each arm strictly from its assigned distinct deliveries.
    arm_perfs: list[ArmPerformance] = []
    all_assigned_dids: set[str] = set()
    all_assigned_ads: set[str] = set()
    all_assigned_scopes: set[str] = set()

    for arm_in in ordered_arms_in:
        ordered_asgns = tuple(sorted(arm_in.assignments, key=lambda a: (a.delivery_id, a.reported_on)))
        # Deduplicate only after recording duplicate_triples in design_issues so spend is never multiplied.
        distinct_dids = tuple(
            sorted(
                {a.delivery_id for a in ordered_asgns},
                key=lambda did: (deliv_perf_by_id[did].delivery_date, did),
            )
        )
        members = tuple(deliv_perf_by_id[did] for did in distinct_dids)
        arm_scope_ids = tuple(sorted({m.scope_id for m in members}))
        arm_ad_ids = tuple(sorted({m.ad_id for m in members}))
        arm_dates = tuple(m.delivery_date for m in members)

        all_assigned_dids.update(distinct_dids)
        all_assigned_ads.update(arm_ad_ids)
        all_assigned_scopes.update(arm_scope_ids)

        # Structural pooling compatibility checks for multi-delivery arms.
        pooling_reasons: list[str] = []
        arm_has_dup = any(t[1] == arm_in.arm_id for t in duplicate_triples)
        arm_has_overlap = any(did in overlapping_deliveries for did in distinct_dids)
        if arm_has_dup:
            pooling_reasons.append("duplicate_assignment_in_arm")
        if arm_has_overlap:
            pooling_reasons.append("delivery_shared_across_multiple_arms")
        if len(arm_scope_ids) > 1:
            pooling_reasons.append("arm_spans_multiple_scopes")
        if len(arm_ad_ids) > 1:
            pooling_reasons.append("arm_spans_multiple_ads")

        pooling_supported = len(pooling_reasons) == 0
        if len(members) > 1 and pooling_supported:
            pooling_reasons.append(f"compatible_disjoint_assigned_cohorts:{len(members)}")

        total_spend, arm_primary, arm_secondary = aggregate_member_deliveries(
            members,
            objective=req.objective,
            event=req.success_event,
            outcome_value_usd=req.outcome_value_usd,
            incentive_cost_usd=req.incentive_cost_usd,
            secondary_metric=req.secondary_metric,
            secondary_operator=req.secondary_operator,
            secondary_limit_pct=req.secondary_limit_pct,
            context=f"case={case.case_id} comparison={comp.comparison_id} arm={arm_in.arm_id}",
            pooling_allowed=pooling_supported,
            pooling_block_reasons=pooling_reasons if not pooling_supported else (),
        )

        # Preserve every distinct metadata string per arm without collapsing subtle differences.
        methods = tuple(dict.fromkeys(a.assignment_method for a in ordered_asgns))
        changed = tuple(dict.fromkeys(a.changed_element for a in ordered_asgns))
        fixed = tuple(dict.fromkeys(a.held_fixed for a in ordered_asgns))
        if len(methods) > 1:
            metadata_variations.append(f"within_arm_assignment_method_clauses:{arm_in.arm_id}:{len(methods)}")

        arm_lookup_keys = tuple(
            sorted({f"ab_test:{a.comparison_id}:{a.arm_id}:{a.delivery_id}" for a in ordered_asgns})
        )
        arm_sources = tuple(
            sorted(
                {comp.comparison_id}
                | {sid for m in members for sid in m.supporting_source_ids}
            )
        )

        arm_perfs.append(
            ArmPerformance(
                comparison_id=comp.comparison_id,
                arm_id=arm_in.arm_id,
                assignments=ordered_asgns,
                delivery_ids=distinct_dids,
                ad_ids=arm_ad_ids,
                scope_ids=arm_scope_ids,
                delivery_dates=arm_dates,
                member_metrics=members,
                total_assigned_spend_usd=total_spend,
                pooling_supported=pooling_supported,
                pooling_reasons=tuple(pooling_reasons),
                primary=arm_primary,
                secondary=arm_secondary,
                assignment_methods=methods,
                changed_elements=changed,
                held_fixed_clauses=fixed,
                supporting_source_ids=arm_sources,
                assignment_lookup_keys=arm_lookup_keys,
            )
        )

    arms_tuple = tuple(arm_perfs)
    comp_scopes = tuple(sorted(all_assigned_scopes))
    spans_multi_scopes = len(comp_scopes) > 1
    has_multi_deliv = any(len(a.delivery_ids) > 1 for a in arms_tuple)

    # Identify any visible client deliveries sharing an ad or scope with this comparison
    # that were NOT assigned to any arm (proves distractors were kept out of arms).
    unassigned_distractors = tuple(
        sorted(
            dp.delivery_id
            for dp in perf.deliveries
            if dp.delivery_id not in all_assigned_dids
            and (dp.ad_id in all_assigned_ads or dp.scope_id in all_assigned_scopes)
        )
    )

    observed_dims = _build_observed_dimensions(arms_tuple, bundle_by_id)
    design_complete = len(design_issues) == 0 and len(arms_tuple) >= 2
    directional = _build_directional_summary(
        arms_tuple,
        objective=req.objective,
        design_complete=design_complete,
        design_issues=tuple(design_issues),
    )

    unverified_notes = (
        "copy_language_separate_from_scope_language_unverified_in_phase3",
        "visual_and_video_creative_details_unverified_in_phase3",
        "causal_attribution_and_winner_selection_deferred_beyond_phase3",
    )

    all_triples = tuple(sorted(seen_triples.keys()))
    comp_sources = tuple(
        sorted({comp.comparison_id} | {sid for arm in arms_tuple for sid in arm.supporting_source_ids})
    )

    return ComparisonPerformance(
        case_id=case.case_id,
        comparison_id=comp.comparison_id,
        reported_on=comp.reported_on,
        arms=arms_tuple,
        assigned_triples=all_triples,
        scope_ids=comp_scopes,
        spans_multiple_scopes=spans_multi_scopes,
        has_multi_delivery_arm=has_multi_deliv,
        design_complete=design_complete,
        design_issues=tuple(design_issues),
        metadata_variations=tuple(metadata_variations),
        unassigned_same_ad_or_scope_deliveries=unassigned_distractors,
        observed_dimensions=observed_dims,
        declared_changed_elements=tuple((a.arm_id, a.changed_elements) for a in arms_tuple),
        declared_held_fixed=tuple((a.arm_id, a.held_fixed_clauses) for a in arms_tuple),
        declared_assignment_methods=tuple((a.arm_id, a.assignment_methods) for a in arms_tuple),
        directional_summary=directional,
        unverified_notes=unverified_notes,
        supporting_source_ids=comp_sources,
    )


def reconstruct_arms(
    case: CaseEvidence,
    *,
    performance: CasePerformanceReport | None = None,
) -> CaseArmsReport:
    """Reconstruct all visible A/B comparisons strictly from assigned triples in `case`.

    Public entry point for `code/policy/arms.py`. Pure and deterministic.
    """
    # Bug fix (Phase 3 Steps 3-4 Review #1): validate supplied CasePerformanceReport
    # against canonical reconstruction before trusting cached performance in reconstruct_arms.
    perf = validate_performance_report(case, performance) if performance is not None else reconstruct_performance(case)
    bundle_by_id = {b.delivery.delivery_id: b for b in case.deliveries}
    deliv_perf_by_id = {dp.delivery_id: dp for dp in perf.deliveries}

    reconstructed: list[ComparisonPerformance] = []
    for comp in sorted(case.comparisons, key=lambda c: (c.reported_on, c.comparison_id)):
        reconstructed.append(
            _reconstruct_one_comparison(case, comp, perf, bundle_by_id, deliv_perf_by_id)
        )

    comps_tuple = tuple(reconstructed)
    return CaseArmsReport(
        case_id=case.case_id,
        as_of=case.as_of,
        comparisons=comps_tuple,
        total_comparisons=len(comps_tuple),
        total_arms=sum(len(c.arms) for c in comps_tuple),
        total_assignments=sum(len(a.assignments) for c in comps_tuple for a in c.arms),
    )
