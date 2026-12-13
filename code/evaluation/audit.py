"""Offline Phase 2 evidence audit, independent reconciliation, and single-case inspector.

Purpose:
    Exercise `EvidenceStore(dataset_dir)` across all requests (`--all-inputs`)
    or inspect a compact summary of one case (`--case-id <id>`). Independently
    reconciles every case view against raw CSVs, Markdown briefs, SQLite tables,
    and media files using simple direct queries without reusing `cutoff.py`
    predicates, so faulty visibility or join logic is caught independently.

Expected inputs:
    Read-only access to `dataset/` (or a temporary test fixture directory).
    Never reads `sample_output.csv`, `split.json`, or Phase 0 reports.

Outputs:
    Structured console report showing expected vs. observed baseline counts,
    leakage/over-filtering checks, delivery spend reconciliation, peer visibility
    statistics, and generalized raw-record findings for the three Phase 0 caveats.
    Returns exit code 0 iff all mandatory checks pass; nonzero otherwise.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from context.case import CaseEvidence, EvidenceStore
from load.media import probe_mp4_timeline
from load.models import EvidenceLoadError, UnknownCaseError


# Phase 0 comparison baselines for the real competition dataset (audit targets
# ONLY; never used as runtime filters or hardcoded return values).
COMPETITION_BASELINES: dict[str, int] = {
    "scored_requests": 500,
    "sample_requests": 37,
    "total_requests": 537,
    "briefs": 30,
    "scopes_total": 1239,
    "scopes_client": 1194,
    "scopes_peer": 45,
    "empty_ineligible_scopes": 3,
    "ads_total": 221,
    "ads_campaign": 207,
    "ads_peer": 14,
    "deliveries_total": 2155,
    "deliveries_client": 2110,
    "deliveries_peer": 45,
    "repeated_scope_ad_pairs": 10,
    "outcome_reports_raw": 4571,
    "secondary_reports_raw": 2193,
    "ad_limits_raw": 792,
    "late_client_outcomes": 54,
    "late_client_outcome_cases": 53,
    "late_client_secondaries": 71,
    "late_client_secondary_cases": 42,
    "late_client_limits": 116,
    "late_client_limit_cases": 74,
    "announced_future_limits": 68,
    "off_metric_secondary_rows": 30,
    "off_metric_secondary_cases": 10,
    "ab_assignments_raw": 210,
    "ab_comparisons_raw": 98,
    "ab_multi_delivery_arm_comps": 14,
    "ab_cross_scope_comps": 4,
    "media_files_unique": 88,
    "media_jpegs": 60,
    "media_mp4s": 28,
    "text_only_ads": 8,
    "unique_multiline_media_paths": 3,
    "video_segments_raw": 594,
    "video_segment_deliveries": 270,
}


def _resolve_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _independent_query(db_path: Path, sql: str) -> list[dict[str, Any]]:
    """Run an independent read-only SQL query directly against SQLite (no loader reuse)."""
    # Bug fix (Phase 2 Step 2): percent-encode `#` and other URI-reserved characters
    # via Path.resolve().as_uri() before appending `?mode=ro`.
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql)]


def _independent_read_requests(dataset_dir: Path) -> dict[str, dict[str, str]]:
    """Independently read scored and sample request CSVs for reconciliation."""
    out: dict[str, dict[str, str]] = {}
    for fname in ("marketing_requests.csv", "sample_marketing_requests.csv"):
        with (dataset_dir / fname).open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                out[row["case_id"]] = row
    return out


def _investigate_discrepancies(
    dataset_dir: Path,
    raw_reqs: dict[str, dict[str, str]],
    raw_scopes: dict[str, dict[str, Any]],
    raw_ads: dict[str, dict[str, Any]],
    raw_delivs: dict[str, dict[str, Any]],
    raw_limits: list[dict[str, Any]],
    raw_secs: list[dict[str, Any]],
    raw_segs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Resolve the three Phase 0 caveats directly from raw tables and binary MP4 headers."""
    # 1. Generalized ad_limits same-day publication tie audit + case_62 trace
    by_sal_day: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for row in raw_limits:
        by_sal_day[(row["scope_id"], row["ad_id"], row["reported_on"])].append(row["limit_id"])
    same_day_ties = {k: sorted(v) for k, v in by_sal_day.items() if len(v) > 1}

    case62_limits = []
    for row in raw_limits:
        owner = raw_scopes[row["scope_id"]]["case_id"]
        if owner == "case_62":
            case62_limits.append(
                {
                    "limit_id": row["limit_id"],
                    "scope_id": row["scope_id"],
                    "ad_id": row["ad_id"],
                    "reported_on": row["reported_on"],
                    "effective_on": row["effective_on"],
                    "max_spend_usd": row["max_spend_usd"],
                    "remaining_capacity": row["remaining_capacity"],
                    "as_of": raw_reqs["case_62"]["as_of"],
                }
            )
    case62_limits.sort(key=lambda x: (x["reported_on"], x["effective_on"], x["limit_id"]))

    # 2. Generalized MP4 container vs track timeline check across all MP4 assets
    mp4_mismatches: list[dict[str, Any]] = []
    seg_exceeds_video_track: list[dict[str, Any]] = []
    mp4_info_by_rel: dict[str, Any] = {}
    media_root = dataset_dir / "media"
    if media_root.is_dir():
        for mp4_path in sorted(media_root.rglob("*.mp4")):
            rel = mp4_path.relative_to(dataset_dir).as_posix()
            info = probe_mp4_timeline(mp4_path)
            mp4_info_by_rel[rel] = info
            if info and info.video_track_duration_ms is not None:
                if info.container_duration_ms != info.video_track_duration_ms:
                    mp4_mismatches.append(
                        {
                            "media_path": rel,
                            "container_mvhd_ms": info.container_duration_ms,
                            "video_tkhd_ms": info.video_track_duration_ms,
                            "video_mdhd_ms": info.video_media_duration_ms,
                            "video_elst_offset_ms": info.video_elst_media_offset_ms,
                            "audio_tkhd_ms": info.audio_track_duration_ms,
                            "audio_mdhd_ms": info.audio_media_duration_ms,
                            "audio_elst_offset_ms": info.audio_elst_media_offset_ms,
                        }
                    )

    for seg in raw_segs:
        ad = raw_ads[raw_delivs[seg["delivery_id"]]["ad_id"]]
        for line in ad["media_path"].splitlines():
            rel = line.strip()
            info = mp4_info_by_rel.get(rel)
            if info and info.video_track_duration_ms is not None:
                if seg["segment_end_ms"] > info.video_track_duration_ms:
                    seg_exceeds_video_track.append(
                        {
                            "segment_report_id": seg["segment_report_id"],
                            "delivery_id": seg["delivery_id"],
                            "ad_id": ad["ad_id"],
                            "media_path": rel,
                            "segment_end_ms": seg["segment_end_ms"],
                            "video_tkhd_ms": info.video_track_duration_ms,
                            "container_mvhd_ms": info.container_duration_ms,
                        }
                    )

    # 3. Generalized secondary_reports pending-history audit grouped by (delivery, metric, window)
    by_dmw: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in raw_secs:
        by_dmw[(row["delivery_id"], row["metric"], row["window_days"])].append(row)

    pending_settlement_timing: Counter[str] = Counter()
    pending_to_settled_pre_cutoff: list[dict[str, Any]] = []
    counterexamples: list[dict[str, Any]] = []

    for (did, metric, win), rows in sorted(by_dmw.items()):
        cid = raw_scopes[raw_delivs[did]["scope_id"]]["case_id"]
        asof = raw_reqs[cid]["as_of"] if cid else None
        pends = [r for r in rows if r["numerator"] is None]
        non_nulls = [r for r in rows if r["numerator"] is not None]

        for p in pends:
            if asof is None:
                pending_settlement_timing["peer"] += 1
            elif p["settles_on"] < asof:
                pending_settlement_timing["settles_before_as_of"] += 1
            elif p["settles_on"] == asof:
                pending_settlement_timing["settles_on_as_of"] += 1
            else:
                pending_settlement_timing["settles_after_as_of"] += 1

            later_settled_le = [
                n
                for n in non_nulls
                if asof is not None
                and n["reported_on"] <= asof
                and n["reported_on"] >= p["reported_on"]
            ]
            if later_settled_le:
                pending_to_settled_pre_cutoff.append(
                    {
                        "case_id": cid,
                        "as_of": asof,
                        "delivery_id": did,
                        "metric": metric,
                        "window_days": win,
                        "pending_report": p["report_id"],
                        "settled_reports": [n["report_id"] for n in later_settled_le],
                    }
                )

        # Collect nearest counterexamples where >=2 visible snapshots exist and >=1 is pending.
        vis_rows = [r for r in rows if asof is not None and r["reported_on"] <= asof]
        if len(vis_rows) >= 2 and any(r["numerator"] is None for r in vis_rows):
            counterexamples.append(
                {
                    "case_id": cid,
                    "as_of": asof,
                    "delivery_id": did,
                    "metric": metric,
                    "window_days": win,
                    "all_snapshots": [
                        {
                            "report_id": r["report_id"],
                            "numerator": r["numerator"],
                            "denominator": r["denominator"],
                            "reported_on": r["reported_on"],
                            "settles_on": r["settles_on"],
                        }
                        for r in sorted(rows, key=lambda x: (x["reported_on"], x["report_id"]))
                    ],
                }
            )

    return {
        "discrepancy_1_limit_dates": {
            "full_table_same_day_ties": len(same_day_ties),
            "case_62_limits": case62_limits,
        },
        "discrepancy_2_mp4_timelines": {
            "mp4_container_vs_video_track_mismatches": mp4_mismatches,
            "segments_exceeding_video_track_but_within_container": seg_exceeds_video_track,
        },
        "discrepancy_3_pending_secondaries": {
            "pending_settlement_timing": dict(sorted(pending_settlement_timing.items())),
            "pending_to_settled_by_cutoff_count": len(pending_to_settled_pre_cutoff),
            "pending_to_settled_examples": pending_to_settled_pre_cutoff,
            "multi_visible_with_pending_counterexamples": counterexamples,
        },
    }


def audit_all_inputs(
    dataset_dir: Path,
    *,
    check_competition_baselines: bool = True,
) -> dict[str, Any]:
    """Run the full Phase 2 audit and independent reconciliation on `dataset_dir`.

    Returns a structured report dict containing observed counts, expected
    baselines (when enabled), independent reconciliation failures, peer stats,
    and discrepancy findings. `report["passed"]` is True iff zero mandatory
    integrity failures occurred.
    """
    failures: list[str] = []
    store = EvidenceStore(dataset_dir)
    raw = store.raw_dataset

    # Independent raw reads (intentionally separate from EvidenceStore & cutoff.py)
    ind_reqs = _independent_read_requests(dataset_dir)
    ind_scopes = {r["scope_id"]: r for r in _independent_query(dataset_dir / "case_scopes.sqlite", "SELECT * FROM case_scopes")}
    ind_ads = {r["ad_id"]: r for r in _independent_query(dataset_dir / "ads.sqlite", "SELECT * FROM ads")}
    ind_delivs = {r["delivery_id"]: r for r in _independent_query(dataset_dir / "delivery_report.sqlite", "SELECT * FROM delivery_report")}
    ind_outs = _independent_query(dataset_dir / "outcome_reports.sqlite", "SELECT * FROM outcome_reports")
    ind_secs = _independent_query(dataset_dir / "secondary_reports.sqlite", "SELECT * FROM secondary_reports")
    ind_lims = _independent_query(dataset_dir / "ad_limits.sqlite", "SELECT * FROM ad_limits")
    ind_abs = _independent_query(dataset_dir / "ab_tests.sqlite", "SELECT * FROM ab_tests")
    ind_segs = _independent_query(dataset_dir / "video_segment_metrics.sqlite", "SELECT * FROM video_segment_metrics")

    # Independent per-case expected visible IDs & exclusion tallies (raw string date comparison)
    exp_deliv_ids_by_case: dict[str, list[str]] = defaultdict(list)
    exp_out_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_sec_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_active_lim_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_future_lim_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_ab_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_ab_assignments_by_case: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
    exp_seg_ids_by_case: dict[str, set[str]] = defaultdict(set)
    exp_client_spend_total = Decimal("0")

    # Independent raw peer indexes (by campaign_id / delivery_id) for per-case peer reconciliation
    raw_peer_delivs_by_camp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    raw_peer_outs_by_deliv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    raw_peer_secs_by_deliv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in ind_delivs.values():
        if ind_scopes[d["scope_id"]]["case_id"] is None:
            raw_peer_delivs_by_camp[ind_ads[d["ad_id"]]["campaign_id"]].append(d)
    for o in ind_outs:
        if ind_scopes[ind_delivs[o["delivery_id"]]["scope_id"]]["case_id"] is None:
            raw_peer_outs_by_deliv[o["delivery_id"]].append(o)
    for s in ind_secs:
        if ind_scopes[ind_delivs[s["delivery_id"]]["scope_id"]]["case_id"] is None:
            raw_peer_secs_by_deliv[s["delivery_id"]].append(s)

    late_client_deliv_ids: set[str] = set()
    late_client_outs: list[tuple[str, str]] = []
    late_client_secs: list[tuple[str, str]] = []
    late_client_lims: list[tuple[str, str]] = []
    future_eff_lims: list[tuple[str, str]] = []
    off_metric_secs: list[tuple[str, str]] = []

    for d in ind_delivs.values():
        cid = ind_scopes[d["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if d["delivery_date"] <= asof:
            exp_deliv_ids_by_case[cid].append(d["delivery_id"])
            exp_client_spend_total += Decimal(str(d["spend_usd"]))
        else:
            late_client_deliv_ids.add(d["delivery_id"])

    for o in ind_outs:
        did = o["delivery_id"]
        cid = ind_scopes[ind_delivs[did]["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if did in late_client_deliv_ids or o["reported_on"] > asof:
            late_client_outs.append((cid, o["report_id"]))
        else:
            exp_out_ids_by_case[cid].add(o["report_id"])

    for s in ind_secs:
        did = s["delivery_id"]
        cid = ind_scopes[ind_delivs[did]["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if s["metric"] != ind_reqs[cid]["secondary_metric"]:
            off_metric_secs.append((cid, s["report_id"]))
        if did in late_client_deliv_ids or s["reported_on"] > asof:
            late_client_secs.append((cid, s["report_id"]))
        else:
            exp_sec_ids_by_case[cid].add(s["report_id"])

    for lim in ind_lims:
        cid = ind_scopes[lim["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if lim["reported_on"] > asof:
            late_client_lims.append((cid, lim["limit_id"]))
        elif lim["effective_on"] > asof:
            future_eff_lims.append((cid, lim["limit_id"]))
            exp_future_lim_ids_by_case[cid].add(lim["limit_id"])
        else:
            exp_active_lim_ids_by_case[cid].add(lim["limit_id"])

    for ab in ind_abs:
        did = ab["delivery_id"]
        cid = ind_scopes[ind_delivs[did]["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if did not in late_client_deliv_ids and ab["reported_on"] <= asof:
            exp_ab_ids_by_case[cid].add(ab["comparison_id"])
            exp_ab_assignments_by_case[cid].add((ab["comparison_id"], ab["arm_id"], ab["delivery_id"]))

    for seg in ind_segs:
        did = seg["delivery_id"]
        cid = ind_scopes[ind_delivs[did]["scope_id"]]["case_id"]
        if cid is None:
            continue
        asof = ind_reqs[cid]["as_of"]
        if did not in late_client_deliv_ids and seg["reported_on"] <= asof:
            exp_seg_ids_by_case[cid].add(seg["segment_report_id"])

    # Exercise EvidenceStore.get_case() for EVERY request and reconcile against independent expectations.
    returned_client_deliv_ids: list[str] = []
    returned_client_spend_total = Decimal("0")
    visible_client_outcomes_total = 0
    visible_client_secondaries_total = 0
    visible_active_limits_total = 0
    visible_future_limits_total = 0
    peer_case_appearances = 0
    peer_cases_with_visible_peers = 0
    peer_deliveries_missing_secondary_appearances = 0

    foreign_or_late_leaks = 0
    over_filtered_cases = 0

    for cid in store.case_ids:
        case_view = store.get_case(cid)
        asof_str = case_view.as_of.isoformat()

        # 1. Verify delivery multiset (catches duplicate spend, missing deliveries, foreign deliveries)
        obs_dids = [b.delivery.delivery_id for b in case_view.deliveries]
        if len(obs_dids) != len(set(obs_dids)):
            failures.append(f"{cid}: duplicate client delivery_id returned in CaseEvidence.deliveries.")
        returned_client_deliv_ids.extend(obs_dids)
        returned_client_spend_total += sum((b.delivery.spend_usd for b in case_view.deliveries), Decimal("0"))

        if sorted(obs_dids) != sorted(exp_deliv_ids_by_case[cid]):
            failures.append(
                f"{cid}: delivery_id mismatch (expected={sorted(exp_deliv_ids_by_case[cid])}, observed={sorted(obs_dids)})."
            )

        # 2. Verify outcome/secondary/limit/ab/segment visible ID sets (detects BOTH leakage and over-filtering)
        obs_out_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "outcome_report"
        }
        obs_sec_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "secondary_report"
        }
        obs_act_lim_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "ad_limit"
        }
        obs_fut_lim_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "ad_limit_future"
        }
        obs_ab_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "ab_test"
        }
        obs_seg_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "video_segment"
        }

        visible_client_outcomes_total += len(obs_out_ids)
        visible_client_secondaries_total += len(obs_sec_ids)
        visible_active_limits_total += len(obs_act_lim_ids)
        visible_future_limits_total += len(obs_fut_lim_ids)

        for label, exp_set, obs_set in (
            ("outcome_report", exp_out_ids_by_case[cid], obs_out_ids),
            ("secondary_report", exp_sec_ids_by_case[cid], obs_sec_ids),
            ("ad_limit_active", exp_active_lim_ids_by_case[cid], obs_act_lim_ids),
            ("ad_limit_future", exp_future_lim_ids_by_case[cid], obs_fut_lim_ids),
            ("ab_test", exp_ab_ids_by_case[cid], obs_ab_ids),
            ("video_segment", exp_seg_ids_by_case[cid], obs_seg_ids),
        ):
            leaked = obs_set - exp_set
            missing = exp_set - obs_set
            if leaked:
                foreign_or_late_leaks += len(leaked)
                failures.append(f"{cid}: {label} LEAKED unexpected/late IDs: {sorted(leaked)}")
            if missing:
                over_filtered_cases += 1
                failures.append(f"{cid}: {label} OVER-FILTERED expected visible IDs: {sorted(missing)}")

        # 3. Compare A/B assignments by (comparison_id, arm_id, delivery_id) in BOTH case view and provenance
        # (Phase 2 review fix: checking only comparison_id in provenance missed dropped arm assignments
        # when provenance remained intact or when another arm of the same comparison survived.)
        obs_view_ab_assignments_list = [
            (comp.comparison_id, arm.arm_id, did)
            for comp in case_view.comparisons
            for arm in comp.arms
            for did in arm.delivery_ids
        ]
        if len(obs_view_ab_assignments_list) != len(set(obs_view_ab_assignments_list)):
            failures.append(f"{cid}: duplicate (comparison_id, arm_id, delivery_id) in CaseEvidence.comparisons.")
        obs_view_ab_assignments = set(obs_view_ab_assignments_list)
        obs_prov_ab_assignments = {
            r.primary_key for r in case_view.provenance.records if r.category == "ab_test"
        }
        for label, obs_ab_set in (
            ("ab_assignment_view", obs_view_ab_assignments),
            ("ab_assignment_provenance", obs_prov_ab_assignments),
        ):
            leaked_ab = obs_ab_set - exp_ab_assignments_by_case[cid]
            missing_ab = exp_ab_assignments_by_case[cid] - obs_ab_set
            if leaked_ab:
                foreign_or_late_leaks += len(leaked_ab)
                failures.append(f"{cid}: {label} LEAKED unexpected/late assignments: {sorted(leaked_ab)}")
            if missing_ab:
                over_filtered_cases += 1
                failures.append(f"{cid}: {label} OVER-FILTERED expected assignments: {sorted(missing_ab)}")

        # 4. Independently derive expected peer deliveries & reports by campaign and cutoff,
        # and reconcile against BOTH CaseEvidence.peer_deliveries and CaseEvidence.provenance.
        camp_id = ind_reqs[cid]["campaign_id"]
        exp_peer_deliv_ids = {
            d["delivery_id"]
            for d in raw_peer_delivs_by_camp.get(camp_id, ())
            if d["delivery_date"] <= asof_str
        }
        exp_peer_out_ids = {
            o["report_id"]
            for pdid in exp_peer_deliv_ids
            for o in raw_peer_outs_by_deliv.get(pdid, ())
            if o["reported_on"] <= asof_str
        }
        exp_peer_sec_ids = {
            s["report_id"]
            for pdid in exp_peer_deliv_ids
            for s in raw_peer_secs_by_deliv.get(pdid, ())
            if s["reported_on"] <= asof_str
        }

        obs_view_peer_deliv_list = [p.delivery.delivery_id for p in case_view.peer_deliveries]
        if len(obs_view_peer_deliv_list) != len(set(obs_view_peer_deliv_list)):
            failures.append(f"{cid}: duplicate peer delivery_id in CaseEvidence.peer_deliveries.")
        obs_view_peer_deliv_ids = set(obs_view_peer_deliv_list)
        obs_view_peer_out_ids = {
            o.report_id
            for p in case_view.peer_deliveries
            for _, hist in p.outcome_histories
            for o in hist
        }
        obs_view_peer_sec_ids = {
            s.report_id
            for p in case_view.peer_deliveries
            for _, hist in p.secondary_histories
            for s in hist
        }

        obs_prov_peer_deliv_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "peer_delivery"
        }
        obs_prov_peer_out_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "peer_outcome_report"
        }
        obs_prov_peer_sec_ids = {
            r.source_id for r in case_view.provenance.records if r.category == "peer_secondary_report"
        }

        for label, exp_set, obs_set in (
            ("peer_delivery_view", exp_peer_deliv_ids, obs_view_peer_deliv_ids),
            ("peer_outcome_view", exp_peer_out_ids, obs_view_peer_out_ids),
            ("peer_secondary_view", exp_peer_sec_ids, obs_view_peer_sec_ids),
            ("peer_delivery_provenance", exp_peer_deliv_ids, obs_prov_peer_deliv_ids),
            ("peer_outcome_provenance", exp_peer_out_ids, obs_prov_peer_out_ids),
            ("peer_secondary_provenance", exp_peer_sec_ids, obs_prov_peer_sec_ids),
        ):
            leaked_p = obs_set - exp_set
            missing_p = exp_set - obs_set
            if leaked_p:
                foreign_or_late_leaks += len(leaked_p)
                failures.append(f"{cid}: {label} LEAKED unexpected/late IDs: {sorted(leaked_p)}")
            if missing_p:
                over_filtered_cases += 1
                failures.append(f"{cid}: {label} OVER-FILTERED expected visible IDs: {sorted(missing_p)}")

        # 5. Verify every provenance record date respects as_of
        for prec in case_view.provenance.records:
            if prec.delivery_date is not None and prec.delivery_date.isoformat() > asof_str:
                foreign_or_late_leaks += 1
                failures.append(f"{cid}: provenance exposed late delivery_date {prec.source_id} ({prec.delivery_date}).")
            if prec.reported_on is not None and prec.reported_on.isoformat() > asof_str:
                foreign_or_late_leaks += 1
                failures.append(f"{cid}: provenance exposed late reported_on {prec.source_id} ({prec.reported_on}).")

        # 6. Track peer case appearances separately from raw peer rows
        if case_view.peer_deliveries:
            peer_cases_with_visible_peers += 1
            peer_case_appearances += len(case_view.peer_deliveries)
            peer_deliveries_missing_secondary_appearances += sum(
                1 for p in case_view.peer_deliveries if p.missing_secondary_report
            )

    if returned_client_spend_total != exp_client_spend_total:
        failures.append(
            f"Client spend reconciliation mismatch: returned=${returned_client_spend_total} vs independent=${exp_client_spend_total}."
        )
    if Counter(returned_client_deliv_ids) != Counter(
        did for dids in exp_deliv_ids_by_case.values() for did in dids
    ):
        failures.append("Global visible client delivery_id multiset mismatch.")

    # Compute structural counts independently
    scope_deliv_counts = Counter(d["scope_id"] for d in ind_delivs.values())
    empty_ineligible_scopes = sorted(
        sid for sid, s in ind_scopes.items() if s["case_id"] is not None and s["eligible"] == 0 and scope_deliv_counts[sid] == 0
    )
    sa_counts = Counter((d["scope_id"], d["ad_id"]) for d in ind_delivs.values())
    repeated_sa_pairs = sum(1 for c in sa_counts.values() if c > 1)

    ab_by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ab in ind_abs:
        ab_by_comp[ab["comparison_id"]].append(ab)
    ab_multi_arm = sum(
        1
        for rows in ab_by_comp.values()
        if any(cnt > 1 for cnt in Counter(r["arm_id"] for r in rows).values())
    )
    ab_cross_scope = sum(
        1
        for rows in ab_by_comp.values()
        if len({ind_delivs[r["delivery_id"]]["scope_id"] for r in rows}) > 1
    )

    # Media disk inventory vs referenced files
    disk_media_files = sorted(
        p.relative_to(dataset_dir).as_posix()
        for p in (dataset_dir / "media").rglob("*")
        if p.is_file()
    )
    unreferenced_disk_media = sorted(set(disk_media_files) - set(raw.media_files))
    if unreferenced_disk_media:
        failures.append(f"Unreferenced media files on disk: {unreferenced_disk_media}")
    ad_to_file_links = sum(len(a.media_assets) for a in raw.ads.values())

    observed: dict[str, int] = {
        "scored_requests": sum(1 for r in raw.requests.values() if r.origin == "scored"),
        "sample_requests": sum(1 for r in raw.requests.values() if r.origin == "sample"),
        "total_requests": len(raw.requests),
        "briefs": len(raw.briefs),
        "scopes_total": len(raw.scopes),
        "scopes_client": sum(1 for s in raw.scopes.values() if not s.is_peer),
        "scopes_peer": sum(1 for s in raw.scopes.values() if s.is_peer),
        "empty_ineligible_scopes": len(empty_ineligible_scopes),
        "ads_total": len(raw.ads),
        "ads_campaign": sum(1 for a in raw.ads.values() if a.ad_source == "campaign"),
        "ads_peer": sum(1 for a in raw.ads.values() if a.ad_source == "peer"),
        "deliveries_total": len(raw.deliveries),
        "deliveries_client": sum(1 for d in raw.deliveries.values() if not raw.scopes[d.scope_id].is_peer),
        "deliveries_peer": sum(1 for d in raw.deliveries.values() if raw.scopes[d.scope_id].is_peer),
        "repeated_scope_ad_pairs": repeated_sa_pairs,
        "outcome_reports_raw": len(raw.outcome_reports),
        "secondary_reports_raw": len(raw.secondary_reports),
        "ad_limits_raw": len(raw.ad_limits),
        "late_client_outcomes": len(late_client_outs),
        "late_client_outcome_cases": len({c for c, _ in late_client_outs}),
        "late_client_secondaries": len(late_client_secs),
        "late_client_secondary_cases": len({c for c, _ in late_client_secs}),
        "late_client_limits": len(late_client_lims),
        "late_client_limit_cases": len({c for c, _ in late_client_lims}),
        "announced_future_limits": len(future_eff_lims),
        "off_metric_secondary_rows": len(off_metric_secs),
        "off_metric_secondary_cases": len({c for c, _ in off_metric_secs}),
        "ab_assignments_raw": len(raw.ab_tests),
        "ab_comparisons_raw": len(ab_by_comp),
        "ab_multi_delivery_arm_comps": ab_multi_arm,
        "ab_cross_scope_comps": ab_cross_scope,
        "media_files_unique": len(raw.media_files),
        "media_jpegs": sum(1 for m in raw.media_files.values() if m.detected_format == "jpeg"),
        "media_mp4s": sum(1 for m in raw.media_files.values() if m.detected_format == "mp4"),
        "text_only_ads": sum(1 for a in raw.ads.values() if a.is_text_only),
        "unique_multiline_media_paths": len(raw.unique_multiline_media_paths),
        "video_segments_raw": len(raw.video_segments),
        "video_segment_deliveries": len({s.delivery_id for s in raw.video_segments}),
    }

    baseline_mismatches: list[str] = []
    if check_competition_baselines:
        for key, expected_val in COMPETITION_BASELINES.items():
            if observed[key] != expected_val:
                baseline_mismatches.append(f"{key}: expected={expected_val}, observed={observed[key]}")
                failures.append(f"Baseline mismatch on {key}: expected={expected_val}, observed={observed[key]}")

    discrepancies = _investigate_discrepancies(
        dataset_dir, ind_reqs, ind_scopes, ind_ads, ind_delivs, ind_lims, ind_secs, ind_segs
    )

    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "baseline_mismatches": baseline_mismatches,
        "observed_counts": observed,
        "visible_client_totals": {
            "visible_client_deliveries": len(returned_client_deliv_ids),
            "visible_client_spend_usd": str(returned_client_spend_total),
            "visible_client_outcomes": visible_client_outcomes_total,
            "visible_client_secondaries": visible_client_secondaries_total,
            "visible_active_ad_limits": visible_active_limits_total,
            "visible_announced_future_limits": visible_future_limits_total,
            "ad_to_file_media_links": ad_to_file_links,
        },
        "peer_visibility": {
            "raw_peer_deliveries": observed["deliveries_peer"],
            "raw_peer_outcome_rows": sum(
                1 for o in ind_outs if ind_scopes[ind_delivs[o["delivery_id"]]["scope_id"]]["case_id"] is None
            ),
            "raw_peer_secondary_rows": sum(
                1 for s in ind_secs if ind_scopes[ind_delivs[s["delivery_id"]]["scope_id"]]["case_id"] is None
            ),
            "cases_with_visible_peers": peer_cases_with_visible_peers,
            "total_case_peer_delivery_appearances": peer_case_appearances,
            "peer_appearances_missing_secondary": peer_deliveries_missing_secondary_appearances,
        },
        "integrity": {
            "foreign_or_late_leaks": foreign_or_late_leaks,
            "over_filtered_cases": over_filtered_cases,
            "empty_ineligible_scope_ids": empty_ineligible_scopes,
        },
        "discrepancies": discrepancies,
    }


def format_case_summary(case: CaseEvidence) -> str:
    """Format a compact, readable single-case evidence trace for terminal review."""
    req = case.request
    lines = [
        f"=== CASE SUMMARY: {case.case_id} ({req.origin}) ===",
        f"Campaign: {req.campaign_id} | Brief: {case.brief.relative_path} ({case.brief.title})",
        f"Cutoff (as_of): {case.as_of.isoformat()} | Decision deadline: {req.decision_deadline.isoformat()}",
        (
            f"Budget: ${req.budget_usd} | Objective: {req.objective} | "
            f"Qualifying event: {req.success_event}"
        ),
        (
            f"Secondary guardrail: {req.secondary_metric} {req.secondary_operator} "
            f"{req.secondary_limit_pct}% | outcome_value={req.outcome_value_usd} | incentive={req.incentive_cost_usd}"
        ),
        f"Client scopes ({len(case.client_scopes)}): eligible={list(case.eligible_scope_ids)} | ineligible={list(case.ineligible_scope_ids)} | empty={list(case.empty_scope_ids)}",
    ]

    for scope in case.client_scopes:
        cap_str = f"${scope.max_spend_usd}" if scope.max_spend_usd is not None else "uncapped"
        lines.append(
            f"  Scope {scope.scope_id}: eligible={scope.eligible} cap={cap_str} "
            f"{scope.country}/{scope.region} | {scope.platform}/{scope.channel} | lang={scope.language}"
        )

    lines.append(f"Visible client deliveries ({len(case.deliveries)}):")
    for b in case.deliveries:
        d = b.delivery
        media_desc = (
            "text-only"
            if b.ad.is_text_only
            else ", ".join(f"card{a.card_index}:{a.file_info.relative_path}" for a in b.ad.media_assets)
        )
        lines.append(
            f"  {d.delivery_id} (scope={b.scope.scope_id}, ad={b.ad.ad_id}, date={d.delivery_date}, spend=${d.spend_usd}, media={media_desc})"
        )
        for o in b.qualifying_outcome_history:
            lines.append(
                f"    outcome[qualifying]: {o.report_id} count={o.count} rep={o.reported_on} settles={o.settles_on}"
            )
        for ev, rows in b.funnel_outcome_histories:
            for o in rows:
                lines.append(
                    f"    outcome[funnel:{ev}]: {o.report_id} count={o.count} rep={o.reported_on}"
                )
        for win, rows in b.requested_secondary_histories:
            for s in rows:
                lines.append(
                    f"    secondary[requested,{win}d]: {s.report_id} {s.numerator}/{s.denominator} rep={s.reported_on} settles={s.settles_on}"
                )
        for (met, win), rows in b.other_secondary_histories:
            for s in rows:
                lines.append(
                    f"    secondary[off-metric:{met},{win}d]: {s.report_id} {s.numerator}/{s.denominator} rep={s.reported_on}"
                )
        if b.video_segments:
            segs_txt = ", ".join(
                f"{sg.segment_report_id}[{sg.segment_start_ms}-{sg.segment_end_ms}ms,clicks={sg.cta_clicks}]"
                for sg in b.video_segments
            )
            lines.append(f"    video_segments ({len(b.video_segments)}): {segs_txt}")

    if case.ad_limits:
        lines.append(f"Visible ad limits ({len(case.ad_limits)} scope/ad groups):")
        for lg in case.ad_limits:
            for lim in lg.active_limits:
                lines.append(
                    f"  ACTIVE {lim.limit_id} ({lg.scope_id}, {lg.ad_id}): max=${lim.max_spend_usd} cap={lim.remaining_capacity} eff={lim.effective_on} rep={lim.reported_on}"
                )
            for lim in lg.announced_future_limits:
                lines.append(
                    f"  FUTURE {lim.limit_id} ({lg.scope_id}, {lg.ad_id}): max=${lim.max_spend_usd} cap={lim.remaining_capacity} eff={lim.effective_on} rep={lim.reported_on}"
                )

    if case.comparisons:
        lines.append(f"Visible comparisons ({len(case.comparisons)}):")
        for cmp in case.comparisons:
            arm_desc = ", ".join(f"{a.arm_id}={list(a.delivery_ids)}" for a in cmp.arms)
            lines.append(
                f"  {cmp.comparison_id} (rep={cmp.reported_on}, cross_scope={cmp.spans_multiple_scopes}, multi_deliv_arm={cmp.has_multi_delivery_arm}): {arm_desc}"
            )

    lines.append(f"Visible campaign peer deliveries: {len(case.peer_deliveries)}")
    if case.flags:
        lines.append(f"Flags ({len(case.flags)}): {', '.join(case.flags)}")
    lines.append(
        f"Authorized provenance source_ids ({len(case.provenance.source_ids)}): {', '.join(case.provenance.source_ids)}"
    )
    return "\n".join(lines)


def format_audit_report(report: dict[str, Any]) -> str:
    """Format the full `--all-inputs` audit report concisely for terminal output."""
    obs = report["observed_counts"]
    vis = report["visible_client_totals"]
    peer = report["peer_visibility"]
    integ = report["integrity"]
    disc = report["discrepancies"]

    lines = [
        f"=== PHASE 2 ALL-INPUTS AUDIT: {'PASS' if report['passed'] else 'FAIL'} ===",
        "Expected vs Observed Counts:",
    ]
    for key, exp in COMPETITION_BASELINES.items():
        val = obs[key]
        mark = "OK" if val == exp else "MISMATCH"
        lines.append(f"  {key:34s} expected={exp:5d}  observed={val:5d}  [{mark}]")

    lines.extend(
        [
            "Visible Client Totals & Join Integrity:",
            f"  visible_client_deliveries={vis['visible_client_deliveries']} | reconciled_spend=${vis['visible_client_spend_usd']}",
            f"  visible_client_outcomes={vis['visible_client_outcomes']} | visible_client_secondaries={vis['visible_client_secondaries']}",
            f"  visible_active_limits={vis['visible_active_ad_limits']} | visible_future_limits={vis['visible_announced_future_limits']}",
            f"  unique_media_files={obs['media_files_unique']} | total_ad_to_file_links={vis['ad_to_file_media_links']}",
            f"  foreign_or_late_leaks={integ['foreign_or_late_leaks']} | over_filtered_cases={integ['over_filtered_cases']} | empty_ineligible_scopes={integ['empty_ineligible_scope_ids']}",
            "Peer Visibility (distinct from raw peer totals):",
            f"  raw_peer_deliveries={peer['raw_peer_deliveries']} | raw_peer_outcomes={peer['raw_peer_outcome_rows']} | raw_peer_secondaries={peer['raw_peer_secondary_rows']}",
            f"  cases_with_visible_peers={peer['cases_with_visible_peers']} | total_case_peer_appearances={peer['total_case_peer_delivery_appearances']} | missing_secondary_appearances={peer['peer_appearances_missing_secondary']}",
            "Discrepancy 1 (ad_limits publication dates & same-day ties):",
            f"  full_table_same_day_ties={disc['discrepancy_1_limit_dates']['full_table_same_day_ties']}",
        ]
    )
    for item in disc["discrepancy_1_limit_dates"]["case_62_limits"]:
        lines.append(f"  case_62: {item}")

    lines.append("Discrepancy 2 (MP4 container vs video/audio track timelines):")
    for mm in disc["discrepancy_2_mp4_timelines"]["mp4_container_vs_video_track_mismatches"][:5]:
        lines.append(f"  mp4_mismatch: {mm}")
    lines.append(
        f"  total_mp4_container_vs_video_mismatches={len(disc['discrepancy_2_mp4_timelines']['mp4_container_vs_video_track_mismatches'])}"
    )
    lines.append(
        f"  segments_exceeding_video_track={disc['discrepancy_2_mp4_timelines']['segments_exceeding_video_track_but_within_container']}"
    )

    d3 = disc["discrepancy_3_pending_secondaries"]
    lines.extend(
        [
            "Discrepancy 3 (secondary_reports pending histories):",
            f"  pending_settlement_timing={d3['pending_settlement_timing']}",
            f"  pending_to_settled_by_cutoff_count={d3['pending_to_settled_by_cutoff_count']}",
            f"  multi_visible_with_pending_counterexamples={d3['multi_visible_with_pending_counterexamples']}",
        ]
    )

    if report["failures"]:
        lines.append(f"Failures ({len(report['failures'])}):")
        for f in report["failures"][:20]:
            lines.append(f"  - {f}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Phase 2 evidence layer audit and single-case inspector."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--all-inputs",
        action="store_true",
        help="Audit and independently reconcile all requests, SQLite tables, briefs, and media.",
    )
    mode.add_argument(
        "--case-id",
        type=str,
        help="Inspect a compact summary of one case_id through EvidenceStore.",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=None,
        help="Optional override for dataset/ directory.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    dataset_dir = args.dataset_dir if args.dataset_dir is not None else (_resolve_repo_root() / "dataset")

    try:
        if args.case_id is not None:
            store = EvidenceStore(dataset_dir)
            case_view = store.get_case(args.case_id)
            print(format_case_summary(case_view))
            return 0

        report = audit_all_inputs(dataset_dir, check_competition_baselines=True)
        print(format_audit_report(report))
        return 0 if report["passed"] else 1
    except (EvidenceLoadError, UnknownCaseError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
