"""Phase 3 independent historical performance checker, dev comparator, and arm/peer auditor.

Purpose:
    Independently verify Phase 3 production outputs (`policy.metrics`,
    `policy.arms`, `policy.peers`) via two genuinely separate paths:
      1. Production path: `EvidenceStore.get_case(case_id)` -> `reconstruct_performance`,
         `reconstruct_arms`, `assess_peers`.
      2. Independent oracle path: direct read-only SQLite URI queries (`?mode=ro`
         via `Path.resolve().as_uri()`) and strict CSV reads without reusing
         production snapshot selection, pooling, arithmetic, or `context.cutoff`.

Inputs:
    - `dataset/` (read-only)
    - `code/evaluation/split.json` (verified against seed `20261213` before decoding
      any development worked answers; hold-out answers are NEVER decoded).

Outputs:
    Deterministic CLI report and structured dict for:
      - `--split dev`: complete development reference comparison (`27` cases, `196`
        metric entries, exact worked arithmetic, supporting fields, tri-state
        statuses and limit confusion counts).
      - `--audit-arms`: all-input (`537` cases) independent reconciliation of
        deliveries, placements, spend, secondary selection, `98` A/B comparisons
        (`196` arms, `210` assignments, `14` split arms, `4` cross-scope), and
        isolated peer visibility.
      - Built-in in-memory mutation control verifier proving checker independence.

Important invariants:
    - Never forms a raw many-to-many SQL join.
    - Cross-checks ACTUAL returned performance/arm/peer facts AND resolved
      provenance (never provenance alone).
    - Never decodes hold-out `sample_output.csv` rows.
    - Nonzero exit on any failed gate, missing coverage, unverified manifest,
      invalid split, or vacuous zero-row pass.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from context.case import CaseEvidence, EvidenceStore
from evaluation import split as split_mod
from policy.arms import CaseArmsReport, reconstruct_arms
from policy.metrics import CasePerformanceReport, reconstruct_performance
from policy.peers import CasePeersReport, assess_peers

EXPECTED_MANIFEST_SHA256 = "ff3769c5e3b4b58eb007215655620bdfad8c047c4374cb01dc1bf0c71806fecf"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _oracle_query(db_path: Path, sql: str) -> list[dict[str, Any]]:
    """Run an independent read-only SQLite query using a percent-encoded absolute file URI."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql)]


def _oracle_read_requests(dataset_dir: Path) -> dict[str, dict[str, str]]:
    """Independently read scored and sample marketing request CSVs using strict CSV parsing."""
    out: dict[str, dict[str, str]] = {}
    for fname in ("marketing_requests.csv", "sample_marketing_requests.csv"):
        path = dataset_dir / fname
        if fname == "sample_marketing_requests.csv" and not path.is_file():
            continue
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.reader(fh, strict=True)
            rows = list(reader)
        if not rows:
            raise ValueError(f"{fname}: empty request CSV.")
        header = rows[0]
        for raw_row in rows[1:]:
            row = dict(zip(header, raw_row))
            out[row["case_id"]] = row
    return out


def _oracle_round_half_even(value: Fraction, places: int = 2) -> Decimal:
    """Independent exact ties-to-even formatter in the oracle path."""
    scale = 10**places
    rounded = round(value * scale)
    quant = Decimal(1).scaleb(-places)
    return (Decimal(rounded) * quant).quantize(quant, rounding=ROUND_HALF_EVEN)


def _oracle_parse_decimal(text: str) -> Decimal | None:
    stripped = text.strip()
    if not stripped:
        return None
    return Decimal(stripped)


def _oracle_load_dev_references(
    dataset_dir: Path,
    dev_case_ids: set[str],
) -> dict[str, list[dict[str, Any]]]:
    """Decode ONLY development `decision_metrics_json` rows after strict `dev_case_ids` filtering.

    Hold-out rows are skipped before JSON parsing so held-out answers are never inspected.
    """
    sample_out_path = dataset_dir / "sample_output.csv"
    if not sample_out_path.is_file():
        raise FileNotFoundError(f"Missing required worked sample file: {sample_out_path}")

    dev_refs: dict[str, list[dict[str, Any]]] = {}
    with sample_out_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh, strict=True)
        rows = list(reader)
    if not rows:
        raise ValueError("sample_output.csv is empty.")
    header = rows[0]
    for raw_row in rows[1:]:
        row = dict(zip(header, raw_row))
        cid = row["case_id"]
        if cid not in dev_case_ids:
            # Strict hold-out isolation: never decode non-dev worked answers.
            continue
        if cid in dev_refs:
            raise ValueError(f"Duplicate development case_id {cid!r} in sample_output.csv.")
        parsed = json.loads(row["decision_metrics_json"], parse_float=Decimal)
        if not isinstance(parsed, list):
            raise ValueError(f"{cid}: decision_metrics_json is not a JSON list.")
        dev_refs[cid] = parsed
    return dev_refs


def _to_exact_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Unexpected bool where numeric Decimal expected: {value!r}")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    return Decimal(str(value))


def check_dev_references(
    dataset_dir: Path,
    manifest_path: Path,
    *,
    seed: int = 20261213,
    store: EvidenceStore | None = None,
    perf_override: Callable[[str, CaseEvidence], CasePerformanceReport] | None = None,
) -> dict[str, Any]:
    """Verify frozen manifest and compare reconstructed placements against dev `decision_metrics_json`.

    Never uses reference placements to choose which records to compute: computes
    the complete client placement view first, then matches strictly by
    `(case_id, ad_variant_id, scope_id, primary.name, secondary.name)`.
    """
    # 1. Verify frozen split manifest before decoding any dev answers.
    manifest_data, manifest_sha = split_mod.verify_split_manifest(
        manifest_path,
        dataset_dir / "sample_marketing_requests.csv",
        dataset_dir / "sample_output.csv",
        dataset_dir / "output.csv",
        seed=seed,
    )
    dev_ids = sorted(manifest_data["development_case_ids"])
    if not dev_ids:
        raise ValueError("Refusing vacuous dev evaluation: development_case_ids is empty.")

    dev_refs = _oracle_load_dev_references(dataset_dir, set(dev_ids))
    ev_store = store if store is not None else EvidenceStore(dataset_dir)

    failures: list[str] = []
    cases_covered = 0
    total_ref_entries = 0
    matched_entries = 0
    missing_ref_keys: list[tuple[str, str, str, str, str]] = []
    extra_cand_keys: list[tuple[str, str, str, str, str]] = []
    extra_ineligible_count = 0
    extra_eligible_count = 0
    wrong_name_diagnostics: list[str] = []

    # Separate arithmetic counters by objective and secondary type
    primary_counts: dict[str, list[int]] = {
        "cost_per_outcome": [0, 0],        # [exact, total]
        "net_value": [0, 0],
        "max_confirmed_outcomes": [0, 0],
    }
    sec_numeric_exact = 0
    sec_numeric_total = 0
    sec_pending_null_exact = 0
    sec_pending_null_total = 0

    # Supporting optional fields
    spend_exact = 0
    spend_total = 0
    qual_exact = 0
    qual_total = 0
    sec_num_den_exact = 0
    sec_num_den_total = 0

    # Status, unit, operator, limit, and tri-state meets_limit diagnostics
    p_status_counts: Counter[str] = Counter()
    p_status_exact = 0
    p_unit_exact = 0
    s_status_counts: Counter[str] = Counter()
    s_status_exact = 0
    s_unit_exact = 0
    s_op_exact = 0
    s_limit_exact = 0
    meets_ref_counts: Counter[Any] = Counter()
    meets_exact = 0
    meets_confusion: Counter[tuple[Any, Any]] = Counter()  # (ref, cand)

    for cid in dev_ids:
        if cid not in dev_refs:
            failures.append(f"{cid}: missing from sample_output.csv.")
            continue
        cases_covered += 1

        cv = ev_store.get_case(cid)
        perf = perf_override(cid, cv) if perf_override is not None else reconstruct_performance(cv)

        # Build candidate map keyed strictly by (case_id, ad_id, scope_id, primary.name, secondary.name)
        cand_by_full_key: dict[tuple[str, str, str, str, str], Any] = {}
        cand_by_placement: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
        for p in perf.placements:
            fkey = (cid, p.ad_id, p.scope_id, p.primary.name, p.secondary.name)
            if fkey in cand_by_full_key:
                failures.append(f"{cid}: duplicate candidate placement key {fkey}.")
                continue
            cand_by_full_key[fkey] = p
            cand_by_placement[(cid, p.ad_id, p.scope_id)].append(p)

        # Build reference map and reject duplicate/ambiguous reference keys
        ref_by_full_key: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        for idx, ref_obj in enumerate(dev_refs[cid]):
            total_ref_entries += 1
            ad_id = ref_obj["ad_variant_id"]
            scope_id = ref_obj["scope"]["scope_id"]
            p_name = ref_obj["primary"]["name"]
            s_name = ref_obj["secondary"]["name"]
            fkey = (cid, ad_id, scope_id, p_name, s_name)
            if fkey in ref_by_full_key:
                failures.append(f"{cid} entry[{idx}]: duplicate reference key {fkey}.")
                continue
            ref_by_full_key[fkey] = ref_obj

        # Compare key sets without positional pairing
        for fkey, ref_obj in sorted(ref_by_full_key.items()):
            cand_p = cand_by_full_key.get(fkey)
            if cand_p is None:
                missing_ref_keys.append(fkey)
                # Diagnose wrong names ONLY by unique placement (case_id, ad_id, scope_id)
                pl_matches = cand_by_placement.get(fkey[:3], [])
                if len(pl_matches) == 1:
                    cp = pl_matches[0]
                    wrong_name_diagnostics.append(
                        f"{cid} placement=({fkey[1]},{fkey[2]}): name mismatch "
                        f"ref=({fkey[3]},{fkey[4]}) vs cand=({cp.primary.name},{cp.secondary.name})"
                    )
                failures.append(f"{cid}: missing reference placement key {fkey}.")
                continue

            matched_entries += 1
            ref_p = ref_obj["primary"]
            ref_s = ref_obj["secondary"]

            # --- Primary metric comparison ---
            obj_name = ref_p["name"]
            if obj_name not in primary_counts:
                primary_counts[obj_name] = [0, 0]
            primary_counts[obj_name][1] += 1

            ref_p_val = _to_exact_decimal(ref_p["value"])
            cand_p_val = cand_p.primary.formatted_value
            if ref_p_val is None and cand_p_val is None:
                primary_counts[obj_name][0] += 1
            elif ref_p_val is not None and cand_p_val is not None and cand_p_val == ref_p_val:
                primary_counts[obj_name][0] += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) primary.{obj_name}: "
                    f"expected={ref_p_val} vs observed={cand_p_val} "
                    f"(spend={cand_p.total_spend_usd}, outcomes={cand_p.primary.qualifying_outcomes}, "
                    f"reports={cand_p.primary.selected_report_ids})."
                )

            p_status_counts[ref_p["status"]] += 1
            if cand_p.primary.status == ref_p["status"]:
                p_status_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) primary.status: "
                    f"expected={ref_p['status']!r} vs observed={cand_p.primary.status!r}."
                )
            if cand_p.primary.unit == ref_p["unit"]:
                p_unit_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) primary.unit: "
                    f"expected={ref_p['unit']!r} vs observed={cand_p.primary.unit!r}."
                )

            # --- Secondary metric comparison (separate numeric vs pending null) ---
            ref_s_val = _to_exact_decimal(ref_s["value"])
            cand_s_val = cand_p.secondary.formatted_value
            if ref_s["status"] == "pending" and ref_s_val is None:
                sec_pending_null_total += 1
                if cand_p.secondary.status == "pending" and cand_s_val is None:
                    sec_pending_null_exact += 1
                else:
                    failures.append(
                        f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary pending null: "
                        f"expected=(pending, None) vs observed=({cand_p.secondary.status}, {cand_s_val})."
                    )
            else:
                sec_numeric_total += 1
                if ref_s_val is not None and cand_s_val is not None and cand_s_val == ref_s_val:
                    sec_numeric_exact += 1
                else:
                    failures.append(
                        f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.value: "
                        f"expected={ref_s_val} vs observed={cand_s_val} "
                        f"(num={cand_p.secondary.numerator}, den={cand_p.secondary.denominator}, "
                        f"reports={cand_p.secondary.selected_report_ids})."
                    )

            s_status_counts[ref_s["status"]] += 1
            if cand_p.secondary.status == ref_s["status"]:
                s_status_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.status: "
                    f"expected={ref_s['status']!r} vs observed={cand_p.secondary.status!r}."
                )
            if cand_p.secondary.unit == ref_s["unit"]:
                s_unit_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.unit: "
                    f"expected={ref_s['unit']!r} vs observed={cand_p.secondary.unit!r}."
                )
            if cand_p.secondary.operator == ref_s["operator"]:
                s_op_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.operator: "
                    f"expected={ref_s['operator']!r} vs observed={cand_p.secondary.operator!r}."
                )
            ref_lim = _to_exact_decimal(ref_s["limit"])
            if ref_lim is not None and cand_p.secondary.limit_pct == ref_lim:
                s_limit_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.limit: "
                    f"expected={ref_lim} vs observed={cand_p.secondary.limit_pct}."
                )

            ref_meets = ref_s["meets_limit"]
            cand_meets = cand_p.secondary.meets_limit
            meets_ref_counts[ref_meets] += 1
            meets_confusion[(ref_meets, cand_meets)] += 1
            if cand_meets is ref_meets:
                meets_exact += 1
            else:
                failures.append(
                    f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary.meets_limit: "
                    f"expected={ref_meets!r} vs observed={cand_meets!r}."
                )

            # --- Optional supporting fields wherever present in reference ---
            if "spend_usd" in ref_obj:
                spend_total += 1
                ref_spend = _to_exact_decimal(ref_obj["spend_usd"])
                if ref_spend is not None and cand_p.total_spend_usd == ref_spend:
                    spend_exact += 1
                else:
                    failures.append(
                        f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) spend_usd: "
                        f"expected={ref_spend} vs observed={cand_p.total_spend_usd}."
                    )
            if "qualifying_outcomes" in ref_obj:
                qual_total += 1
                if cand_p.primary.qualifying_outcomes == ref_obj["qualifying_outcomes"]:
                    qual_exact += 1
                else:
                    failures.append(
                        f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) qualifying_outcomes: "
                        f"expected={ref_obj['qualifying_outcomes']!r} vs observed={cand_p.primary.qualifying_outcomes!r}."
                    )
            if "numerator" in ref_s or "denominator" in ref_s:
                sec_num_den_total += 1
                if (
                    cand_p.secondary.numerator == ref_s.get("numerator")
                    and cand_p.secondary.denominator == ref_s.get("denominator")
                ):
                    sec_num_den_exact += 1
                else:
                    failures.append(
                        f"{cid} ({cand_p.ad_id},{cand_p.scope_id}) secondary (numerator, denominator): "
                        f"expected=({ref_s.get('numerator')!r}, {ref_s.get('denominator')!r}) "
                        f"vs observed=({cand_p.secondary.numerator!r}, {cand_p.secondary.denominator!r})."
                    )

        # Track extra candidate placements separately (ineligible scopes are valid historical facts)
        for fkey, cp in sorted(cand_by_full_key.items()):
            if fkey not in ref_by_full_key:
                extra_cand_keys.append(fkey)
                if cp.scope_eligible:
                    extra_eligible_count += 1
                else:
                    extra_ineligible_count += 1

    if total_ref_entries == 0:
        failures.append("Vacuous dev check: 0 reference metric objects evaluated.")

    total_cand_entries = matched_entries + len(extra_cand_keys)
    recall = Fraction(matched_entries, total_ref_entries) if total_ref_entries else Fraction(0)
    precision_all = Fraction(matched_entries, total_cand_entries) if total_cand_entries else Fraction(0)
    eligible_cand_entries = matched_entries + extra_eligible_count
    precision_eligible = (
        Fraction(matched_entries, eligible_cand_entries) if eligible_cand_entries else Fraction(0)
    )

    passed = (
        len(failures) == 0
        and cases_covered == len(dev_ids)
        and matched_entries == total_ref_entries
        and total_ref_entries > 0
    )

    return {
        "passed": passed,
        "manifest_sha256": manifest_sha,
        "cases_covered": cases_covered,
        "cases_expected": len(dev_ids),
        "entries_matched": matched_entries,
        "entries_expected": total_ref_entries,
        "missing_keys_count": len(missing_ref_keys),
        "extra_keys_count": len(extra_cand_keys),
        "extra_eligible_count": extra_eligible_count,
        "extra_ineligible_count": extra_ineligible_count,
        "recall": float(recall),
        "precision_all_placements": float(precision_all),
        "precision_eligible_placements": float(precision_eligible),
        "wrong_name_diagnostics": wrong_name_diagnostics,
        "primary_exact_by_objective": {k: tuple(v) for k, v in primary_counts.items()},
        "secondary_numeric_exact": (sec_numeric_exact, sec_numeric_total),
        "secondary_pending_null_exact": (sec_pending_null_exact, sec_pending_null_total),
        "supporting_spend_exact": (spend_exact, spend_total),
        "supporting_qualifying_exact": (qual_exact, qual_total),
        "supporting_sec_num_den_exact": (sec_num_den_exact, sec_num_den_total),
        "primary_status_exact": (p_status_exact, matched_entries),
        "primary_status_ref_counts": dict(p_status_counts),
        "primary_unit_exact": (p_unit_exact, matched_entries),
        "secondary_status_exact": (s_status_exact, matched_entries),
        "secondary_status_ref_counts": dict(s_status_counts),
        "secondary_unit_exact": (s_unit_exact, matched_entries),
        "secondary_operator_exact": (s_op_exact, matched_entries),
        "secondary_limit_exact": (s_limit_exact, matched_entries),
        "meets_limit_exact": (meets_exact, matched_entries),
        "meets_limit_ref_counts": {str(k): v for k, v in meets_ref_counts.items()},
        "meets_limit_confusion": {f"{k[0]}->{k[1]}": v for k, v in sorted(meets_confusion.items(), key=lambda x: str(x[0]))},
        "failures": failures,
    }


def _oracle_select_latest_outcomes(
    rows: list[dict[str, Any]],
) -> tuple[str, tuple[str, ...], int | None]:
    """Independent oracle selection for one visible `(delivery_id, stage, event)` series."""
    if not rows:
        return "missing", (), None
    max_date = max(r["reported_on"] for r in rows)
    latest = sorted((r for r in rows if r["reported_on"] == max_date), key=lambda r: r["report_id"])
    payloads = {(r["count"], r["settles_on"]) for r in latest}
    if len(payloads) > 1:
        return "conflict", (), None
    chosen = latest[0]
    ids = tuple(r["report_id"] for r in latest)
    if chosen["count"] is None:
        return "pending", ids, None
    return "confirmed", ids, int(chosen["count"])


def _oracle_select_latest_secondaries(
    rows: list[dict[str, Any]],
) -> tuple[str, tuple[str, ...], int | None, int | None]:
    """Independent oracle selection for one visible `(delivery_id, metric, window_days)` series."""
    if not rows:
        return "missing", (), None, None
    max_date = max(r["reported_on"] for r in rows)
    latest = sorted((r for r in rows if r["reported_on"] == max_date), key=lambda r: r["report_id"])
    payloads = {(r["numerator"], r["denominator"], r["settles_on"]) for r in latest}
    if len(payloads) > 1:
        return "conflict", (), None, None
    chosen = latest[0]
    ids = tuple(r["report_id"] for r in latest)
    if chosen["numerator"] is None or chosen["denominator"] is None:
        return "pending", ids, chosen["numerator"], chosen["denominator"]
    return "confirmed", ids, int(chosen["numerator"]), int(chosen["denominator"])


def _oracle_reconcile_case_peers(
    cid: str,
    asof: str,
    req_row: dict[str, str],
    cv: CaseEvidence,
    peers_rep: CasePeersReport,
    oracle_vis_peers: dict[str, dict[str, Any]],
    ind_scopes: dict[str, dict[str, Any]],
    ind_ads: dict[str, dict[str, Any]],
    outs_by_deliv: dict[str, list[dict[str, Any]]],
    secs_by_deliv: dict[str, list[dict[str, Any]]],
    client_vis_delivs: dict[str, dict[str, Any]],
    failures: list[str],
) -> dict[str, int]:
    """Independently reconcile peer deliveries, arithmetic, provenance, and context guardrails.

    Never calls production `policy.peers` or `policy.snapshots` functions.
    Enforces conservative structural guardrails on comparability flags while
    explicitly noting that semantic prose equivalence is not judged by the oracle.
    """
    req_event = req_row["success_event"]
    req_sec_metric = req_row["secondary_metric"]
    req_op = req_row["secondary_operator"]
    req_lim = Decimal(req_row["secondary_limit_pct"])
    req_obj = req_row["objective"]
    req_ov = _oracle_parse_decimal(req_row["outcome_value_usd"])

    stats = {
        "peers_checked": 0,
        "peer_arithmetic_exact": 0,
        "peer_provenance_ok": 0,
        "peer_contexts_checked": 0,
        "peer_context_guardrails_ok": 0,
        "late_or_foreign_errors": 0,
        "duplicated_spend_errors": 0,
        "mismatched_secondary_errors": 0,
        "peer_missing_sec": 0,
    }

    obs_peer_dids = [p.delivery_id for p in peers_rep.peers]
    if len(obs_peer_dids) != len(set(obs_peer_dids)):
        stats["duplicated_spend_errors"] += 1
        failures.append(f"{cid}: duplicate peer delivery_id in CasePeersReport.peers.")
    if Counter(obs_peer_dids) != Counter(oracle_vis_peers.keys()):
        leaked = set(obs_peer_dids) - set(oracle_vis_peers.keys())
        stats["late_or_foreign_errors"] += len(leaked)
        failures.append(
            f"{cid}: peer delivery multiset mismatch expected={sorted(oracle_vis_peers)} vs observed={sorted(obs_peer_dids)}."
        )
        return stats

    client_scope_ids = sorted(s.scope_id for s in cv.client_scopes)
    # Derive client outcome definitions & secondary windows per scope from raw oracle tables
    client_defs_by_scope: dict[str, set[str]] = defaultdict(set)
    client_wins_by_scope: dict[str, set[int]] = defaultdict(set)
    for drow in client_vis_delivs.values():
        sc_id = drow["scope_id"]
        vis_o = [
            o for o in outs_by_deliv.get(drow["delivery_id"], ())
            if o["reported_on"] <= asof and o["stage"] == "outcome" and o["event"] == req_event
        ]
        if vis_o:
            max_d = max(o["reported_on"] for o in vis_o)
            for o in vis_o:
                if o["reported_on"] == max_d and o["measurement_definition"]:
                    client_defs_by_scope[sc_id].add(o["measurement_definition"])
        vis_s = [
            s for s in secs_by_deliv.get(drow["delivery_id"], ())
            if s["reported_on"] <= asof and s["metric"] == req_sec_metric
        ]
        for s in vis_s:
            client_wins_by_scope[sc_id].add(int(s["window_days"]))

    for p in peers_rep.peers:
        stats["peers_checked"] += 1
        pid = p.delivery_id
        drow = oracle_vis_peers[pid]
        prow_sc = ind_scopes[drow["scope_id"]]
        prow_ad = ind_ads[drow["ad_id"]]
        peer_ok = True

        # 1. Spend & raw delivery fields
        exp_spend = Decimal(str(drow["spend_usd"]))
        if p.spend_usd != exp_spend or p.scope_id != drow["scope_id"] or p.ad_id != drow["ad_id"]:
            stats["duplicated_spend_errors"] += 1
            peer_ok = False
            failures.append(
                f"{cid} peer={pid}: spend/parent mismatch expected=(${exp_spend},{drow['scope_id']},{drow['ad_id']}) "
                f"vs observed=(${p.spend_usd},{p.scope_id},{p.ad_id})."
            )
        if prow_sc["case_id"] is not None or prow_ad["ad_source"] != "peer":
            stats["late_or_foreign_errors"] += 1
            peer_ok = False
            failures.append(f"{cid} peer={pid}: non-peer scope/ad leaked into peers.")

        # 2. Oracle primary outcome selection & arithmetic
        vis_po = [
            o for o in outs_by_deliv.get(pid, ())
            if o["reported_on"] <= asof and o["stage"] == "outcome" and o["event"] == req_event
        ]
        po_stat, po_ids, po_cnt = _oracle_select_latest_outcomes(vis_po)
        if po_stat == "missing":
            exp_po_status = "unavailable"
            exp_po_fmt: Decimal | None = None
        elif po_stat in ("pending", "conflict"):
            exp_po_status = "pending" if po_stat == "pending" else "unavailable"
            exp_po_fmt = None
        elif req_obj == "cost_per_outcome":
            if po_cnt == 0:
                exp_po_status = "unavailable"
                exp_po_fmt = None
            else:
                exp_po_status = "confirmed"
                exp_po_fmt = _oracle_round_half_even(Fraction(exp_spend) / Fraction(po_cnt), 2)
        elif req_obj == "max_confirmed_outcomes":
            exp_po_status = "confirmed"
            exp_po_fmt = Decimal(po_cnt)
        elif req_obj == "net_value":
            if req_ov is None:
                exp_po_status = "unavailable"
                exp_po_fmt = None
            else:
                exp_po_status = "confirmed"
                exp_po_fmt = _oracle_round_half_even(Fraction(po_cnt) * Fraction(req_ov) - Fraction(exp_spend), 2)
        else:
            exp_po_status = "unavailable"
            exp_po_fmt = None

        obs_p = p.primary_for_request_event
        if (
            obs_p.selected_report_ids != po_ids
            or obs_p.qualifying_outcomes != po_cnt
            or obs_p.status != exp_po_status
            or obs_p.formatted_value != exp_po_fmt
        ):
            peer_ok = False
            failures.append(
                f"{cid} peer={pid}: primary mismatch expected=({po_ids},{po_cnt},{exp_po_status},{exp_po_fmt}) "
                f"vs observed=({obs_p.selected_report_ids},{obs_p.qualifying_outcomes},{obs_p.status},{obs_p.formatted_value})."
            )

        # 3. Oracle secondary selection, missing flag & arithmetic
        vis_all_ps = [s for s in secs_by_deliv.get(pid, ()) if s["reported_on"] <= asof]
        exp_missing_sec = len(vis_all_ps) == 0
        if exp_missing_sec:
            stats["peer_missing_sec"] += 1
        if p.missing_secondary_report != exp_missing_sec:
            stats["mismatched_secondary_errors"] += 1
            peer_ok = False
            failures.append(
                f"{cid} peer={pid}: missing_secondary_report expected={exp_missing_sec} vs observed={p.missing_secondary_report}."
            )

        vis_match_ps = [s for s in vis_all_ps if s["metric"] == req_sec_metric]
        ps_wins = sorted({int(s["window_days"]) for s in vis_match_ps})
        obs_s = p.secondary_for_request_metric
        if len(ps_wins) == 1:
            ps_win = ps_wins[0]
            ps_stat, ps_ids, ps_num, ps_den = _oracle_select_latest_secondaries(vis_match_ps)
            if ps_stat == "confirmed" and ps_num is not None and ps_den is not None and ps_den > 0:
                exp_sf = Fraction(100 * ps_num, ps_den)
                exp_sv = _oracle_round_half_even(exp_sf, 2)
                exp_sm = (exp_sf <= Fraction(req_lim)) if req_op == "<=" else (exp_sf >= Fraction(req_lim))
            else:
                exp_sv = None
                exp_sm = None
            if (
                obs_s.selected_report_ids != ps_ids
                or obs_s.numerator != ps_num
                or obs_s.denominator != ps_den
                or obs_s.window_days != ps_win
                or obs_s.formatted_value != exp_sv
                or obs_s.meets_limit is not exp_sm
            ):
                stats["mismatched_secondary_errors"] += 1
                peer_ok = False
                failures.append(
                    f"{cid} peer={pid}: secondary mismatch expected=({ps_ids},{ps_num}/{ps_den},{ps_win}d,{exp_sv},{exp_sm}) "
                    f"vs observed=({obs_s.selected_report_ids},{obs_s.numerator}/{obs_s.denominator},{obs_s.window_days}d,{obs_s.formatted_value},{obs_s.meets_limit})."
                )
        elif len(ps_wins) == 0 and (obs_s.selected_report_ids or obs_s.formatted_value is not None or obs_s.meets_limit is not None):
            stats["mismatched_secondary_errors"] += 1
            peer_ok = False
            failures.append(f"{cid} peer={pid}: expected unavailable secondary, got {obs_s}.")

        if peer_ok:
            stats["peer_arithmetic_exact"] += 1

        # 4. Supporting provenance verification (every returned report & peer entity must resolve in provenance)
        prov_ok = True
        for rid in obs_p.selected_report_ids:
            if not cv.provenance.contains(rid, category="peer_outcome_report"):
                prov_ok = False
                stats["late_or_foreign_errors"] += 1
                failures.append(f"{cid} peer={pid}: selected outcome {rid!r} missing from peer provenance.")
        for rid in obs_s.selected_report_ids:
            if not cv.provenance.contains(rid, category="peer_secondary_report"):
                prov_ok = False
                stats["late_or_foreign_errors"] += 1
                failures.append(f"{cid} peer={pid}: selected secondary {rid!r} missing from peer provenance.")
        for sid in p.supporting_source_ids:
            if not cv.provenance.contains(sid):
                prov_ok = False
                stats["late_or_foreign_errors"] += 1
                failures.append(f"{cid} peer={pid}: supporting_source_id {sid!r} missing from provenance.")
        if prov_ok:
            stats["peer_provenance_ok"] += 1

        # 5. Context comparison membership & conservative structural guardrails
        obs_ctx_ids = [c.client_scope_id for c in p.context_comparisons]
        if Counter(obs_ctx_ids) != Counter(client_scope_ids):
            failures.append(
                f"{cid} peer={pid}: context_comparisons scope mismatch expected={client_scope_ids} vs observed={obs_ctx_ids}."
            )
            continue

        for ctx in p.context_comparisons:
            stats["peer_contexts_checked"] += 1
            csc = ind_scopes[ctx.client_scope_id]
            targeting_match = all(
                prow_sc[f] == csc[f]
                for f in ("country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band")
            )
            ctx_ok = True
            if ctx.primary_benchmark_comparable:
                # Conservative structural guardrail: cannot claim primary comparable unless confirmed,
                # targeting matches, and both peer & client have non-empty outcome definitions.
                if exp_po_status != "confirmed" or not targeting_match:
                    ctx_ok = False
                    failures.append(
                        f"{cid} peer={pid} scope={ctx.client_scope_id}: unjustified primary_benchmark_comparable=True "
                        f"(status={exp_po_status}, targeting_match={targeting_match})."
                    )
                elif not obs_p.measurement_definitions or not client_defs_by_scope.get(ctx.client_scope_id):
                    ctx_ok = False
                    failures.append(
                        f"{cid} peer={pid} scope={ctx.client_scope_id}: primary_benchmark_comparable=True without both outcome definitions."
                    )
            else:
                if not ctx.blocking_reasons:
                    ctx_ok = False
                    failures.append(
                        f"{cid} peer={pid} scope={ctx.client_scope_id}: primary_benchmark_comparable=False with empty blocking_reasons."
                    )

            if ctx.secondary_benchmark_comparable:
                cwins = client_wins_by_scope.get(ctx.client_scope_id, set())
                if obs_s.status != "confirmed" or not targeting_match or len(cwins) != 1 or obs_s.window_days not in cwins:
                    ctx_ok = False
                    failures.append(
                        f"{cid} peer={pid} scope={ctx.client_scope_id}: unjustified secondary_benchmark_comparable=True."
                    )
            else:
                if not ctx.blocking_reasons:
                    ctx_ok = False
                    failures.append(
                        f"{cid} peer={pid} scope={ctx.client_scope_id}: secondary_benchmark_comparable=False with empty blocking_reasons."
                    )

            if ctx_ok:
                stats["peer_context_guardrails_ok"] += 1

    return stats


def audit_all_inputs_metrics_and_arms(
    dataset_dir: Path,
    *,
    check_competition_baselines: bool = True,
    store: EvidenceStore | None = None,
    perf_override: Callable[[str, CaseEvidence], CasePerformanceReport] | None = None,
    arms_override: Callable[[str, CaseEvidence, CasePerformanceReport], CaseArmsReport] | None = None,
    peers_override: Callable[[str, CaseEvidence, CasePerformanceReport], CasePeersReport] | None = None,
) -> dict[str, Any]:
    """Independently reconcile Phase 3 performance, A/B arms, and peers across ALL requests.

    Uses raw evidence only (never reads `sample_output.csv`). Cross-checks actual
    returned values, member lists, spend totals, and resolved provenance against
    an independent SQLite/CSV oracle.
    """
    ev_store = store if store is not None else EvidenceStore(dataset_dir)

    # 1. Independent raw reads via encoded read-only SQLite URIs (zero many-to-many joins)
    ind_reqs = _oracle_read_requests(dataset_dir)
    ind_scopes = {r["scope_id"]: r for r in _oracle_query(dataset_dir / "case_scopes.sqlite", "SELECT * FROM case_scopes")}
    ind_ads = {r["ad_id"]: r for r in _oracle_query(dataset_dir / "ads.sqlite", "SELECT * FROM ads")}
    ind_delivs = {r["delivery_id"]: r for r in _oracle_query(dataset_dir / "delivery_report.sqlite", "SELECT * FROM delivery_report")}
    ind_outs = _oracle_query(dataset_dir / "outcome_reports.sqlite", "SELECT * FROM outcome_reports")
    ind_secs = _oracle_query(dataset_dir / "secondary_reports.sqlite", "SELECT * FROM secondary_reports")
    ind_abs = _oracle_query(dataset_dir / "ab_tests.sqlite", "SELECT * FROM ab_tests")

    if not ind_reqs:
        raise ValueError("Refusing vacuous all-inputs audit: 0 requests loaded.")

    # Pre-index raw tables separately by delivery_id / case_id / campaign_id (no Cartesian join)
    delivs_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    peer_delivs_by_camp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in ind_delivs.values():
        sc = ind_scopes[d["scope_id"]]
        if sc["case_id"] is None:
            peer_delivs_by_camp[ind_ads[d["ad_id"]]["campaign_id"]].append(d)
        else:
            delivs_by_case[sc["case_id"]].append(d)

    outs_by_deliv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in ind_outs:
        outs_by_deliv[o["delivery_id"]].append(o)

    secs_by_deliv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in ind_secs:
        secs_by_deliv[s["delivery_id"]].append(s)

    abs_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ab in ind_abs:
        sc = ind_scopes[ind_delivs[ab["delivery_id"]]["scope_id"]]
        if sc["case_id"] is not None:
            abs_by_case[sc["case_id"]].append(ab)

    # Raw profile grain checks (computed independently, never used as selection logic)
    raw_repeated_out_de = sum(
        1 for c in Counter((o["delivery_id"], o["event"]) for o in ind_outs).values() if c > 1
    )
    raw_repeated_sec_dm = sum(
        1 for c in Counter((s["delivery_id"], s["metric"]) for s in ind_secs).values() if c > 1
    )
    raw_off_metric_rows = 0
    raw_off_metric_cases: set[str] = set()
    for s in ind_secs:
        cid = ind_scopes[ind_delivs[s["delivery_id"]]["scope_id"]]["case_id"]
        if cid is not None and s["metric"] != ind_reqs[cid]["secondary_metric"]:
            raw_off_metric_rows += 1
            raw_off_metric_cases.add(cid)

    unique_peer_dids = [did for did, d in ind_delivs.items() if ind_scopes[d["scope_id"]]["case_id"] is None]
    raw_peers_missing_sec = sum(1 for did in unique_peer_dids if not secs_by_deliv.get(did))

    # 2. Reconcile EVERY request's actual returned performance, arms, and peers against oracle
    failures: list[str] = []
    total_comparisons = 0
    comparisons_with_both_arms = 0
    total_arms = 0
    total_assignments = 0
    split_arms_intact = 0
    cross_scope_comparisons = 0
    cross_scope_pooling_withheld = 0
    duplicated_spend_errors = 0
    mismatched_secondary_errors = 0
    late_or_foreign_errors = 0
    peer_contamination_errors = 0

    status_tallies = {
        "delivery_primary": Counter(),
        "delivery_secondary": Counter(),
        "placement_primary": Counter(),
        "placement_secondary": Counter(),
        "arm_primary": Counter(),
        "arm_secondary": Counter(),
    }
    excluded_off_metric_visible = 0
    excluded_superseded_outcomes = 0
    excluded_superseded_secondaries = 0
    non_poolable_arms = 0
    peer_appearances_total = 0
    peer_cases_with_peers = 0
    peer_appearances_missing_sec = 0
    peers_checked_total = 0
    peer_arithmetic_exact_total = 0
    peer_provenance_ok_total = 0
    peer_contexts_checked_total = 0
    peer_context_guardrails_ok_total = 0

    ab_test_412_diag: dict[str, Any] | None = None
    global_oracle_spend = Decimal("0")
    global_returned_spend = Decimal("0")

    for cid in sorted(ind_reqs.keys()):
        req_row = ind_reqs[cid]
        asof = req_row["as_of"]
        camp_id = req_row["campaign_id"]
        req_event = req_row["success_event"]
        req_sec_metric = req_row["secondary_metric"]
        req_op = req_row["secondary_operator"]
        req_lim = Decimal(req_row["secondary_limit_pct"])
        req_obj = req_row["objective"]
        req_ov = _oracle_parse_decimal(req_row["outcome_value_usd"])

        cv = ev_store.get_case(cid)
        perf = perf_override(cid, cv) if perf_override is not None else reconstruct_performance(cv)
        # When `perf_override` is active (mutation testing), pass canonical perf to arms/peers
        # so Fix 1's supplied-performance validator does not abort before the checker audits `perf`.
        clean_perf_for_consumers = reconstruct_performance(cv) if perf_override is not None else perf
        arms_rep = (
            arms_override(cid, cv, clean_perf_for_consumers)
            if arms_override is not None
            else reconstruct_arms(cv, performance=clean_perf_for_consumers)
        )
        peers_rep = (
            peers_override(cid, cv, clean_perf_for_consumers)
            if peers_override is not None
            else assess_peers(cv, performance=clean_perf_for_consumers)
        )

        # --- Oracle visible client deliveries & per-delivery snapshots ---
        vis_delivs = {
            d["delivery_id"]: d
            for d in delivs_by_case.get(cid, ())
            if d["delivery_date"] <= asof
        }
        exp_case_spend = sum((Decimal(str(d["spend_usd"])) for d in vis_delivs.values()), Decimal("0"))
        global_oracle_spend += exp_case_spend
        global_returned_spend += perf.total_client_spend_usd

        # Check peer contamination in client deliveries & placements
        peer_id_set = set(unique_peer_dids)
        for dp in perf.deliveries:
            if dp.delivery_id in peer_id_set:
                peer_contamination_errors += 1
                failures.append(f"{cid}: peer delivery {dp.delivery_id} leaked into client deliveries.")
        for pl in perf.placements:
            if any(did in peer_id_set for did in pl.delivery_ids):
                peer_contamination_errors += 1
                failures.append(f"{cid}: peer delivery leaked into placement ({pl.ad_id}, {pl.scope_id}).")

        # Check delivery multiset & unique spend
        obs_dids = [dp.delivery_id for dp in perf.deliveries]
        if len(obs_dids) != len(set(obs_dids)):
            duplicated_spend_errors += 1
            failures.append(f"{cid}: duplicate delivery_id in CasePerformanceReport.deliveries.")
        if set(obs_dids) != set(vis_delivs.keys()):
            late_or_foreign_errors += len(set(obs_dids) - set(vis_delivs.keys()))
            failures.append(
                f"{cid}: delivery set mismatch expected={sorted(vis_delivs)} vs observed={sorted(obs_dids)}."
            )
        if perf.total_client_spend_usd != exp_case_spend:
            duplicated_spend_errors += 1
            failures.append(
                f"{cid}: total_client_spend_usd mismatch expected=${exp_case_spend} vs observed=${perf.total_client_spend_usd}."
            )

        # Reconcile every delivery's selected IDs, counts, spend, and secondary selection
        oracle_deliv_q: dict[str, tuple[str, tuple[str, ...], int | None]] = {}
        oracle_deliv_s: dict[str, tuple[str, tuple[str, ...], int | None, int | None, int | None]] = {}
        dp_by_id = {dp.delivery_id: dp for dp in perf.deliveries}

        for did, drow in sorted(vis_delivs.items()):
            vis_q_rows = [
                o
                for o in outs_by_deliv.get(did, ())
                if o["reported_on"] <= asof and o["stage"] == "outcome" and o["event"] == req_event
            ]
            q_stat, q_ids, q_cnt = _oracle_select_latest_outcomes(vis_q_rows)
            oracle_deliv_q[did] = (q_stat, q_ids, q_cnt)

            vis_s_rows = [
                s
                for s in secs_by_deliv.get(did, ())
                if s["reported_on"] <= asof and s["metric"] == req_sec_metric
            ]
            wins = sorted({int(s["window_days"]) for s in vis_s_rows})
            if len(wins) == 0:
                oracle_deliv_s[did] = ("missing", (), None, None, None)
            elif len(wins) == 1:
                w = wins[0]
                s_stat, s_ids, s_num, s_den = _oracle_select_latest_secondaries(
                    [s for s in vis_s_rows if int(s["window_days"]) == w]
                )
                oracle_deliv_s[did] = (s_stat, s_ids, s_num, s_den, w)
            else:
                oracle_deliv_s[did] = ("ambiguous_window", (), None, None, None)

            dp = dp_by_id.get(did)
            if dp is None:
                continue
            status_tallies["delivery_primary"][dp.primary.status] += 1
            status_tallies["delivery_secondary"][dp.secondary.status] += 1
            for rej in dp.rejected_snapshots:
                if rej.reason == "off_metric_secondary":
                    excluded_off_metric_visible += 1
                elif rej.reason == "superseded_by_later_revision":
                    if rej.category == "outcome_report":
                        excluded_superseded_outcomes += 1
                    elif rej.category == "secondary_report":
                        excluded_superseded_secondaries += 1

            # Verify delivery spend & selected outcome report IDs + count
            exp_d_spend = Decimal(str(drow["spend_usd"]))
            if dp.spend_usd != exp_d_spend:
                duplicated_spend_errors += 1
                failures.append(f"{cid} {did}: spend mismatch expected=${exp_d_spend} vs observed=${dp.spend_usd}.")
            if dp.primary.selected_report_ids != q_ids or dp.primary.qualifying_outcomes != q_cnt:
                failures.append(
                    f"{cid} {did}: qualifying outcome mismatch expected=({q_ids},{q_cnt}) "
                    f"vs observed=({dp.primary.selected_report_ids},{dp.primary.qualifying_outcomes})."
                )
            # Verify delivery secondary selected IDs, operands, window, and unrounded limit check
            os_stat, os_ids, os_num, os_den, os_win = oracle_deliv_s[did]
            if (
                dp.secondary.selected_report_ids != os_ids
                or dp.secondary.numerator != os_num
                or dp.secondary.denominator != os_den
                or dp.secondary.window_days != os_win
            ):
                mismatched_secondary_errors += 1
                failures.append(
                    f"{cid} {did}: secondary selection mismatch "
                    f"expected=({os_ids},{os_num}/{os_den},{os_win}d) "
                    f"vs observed=({dp.secondary.selected_report_ids},{dp.secondary.numerator}/{dp.secondary.denominator},{dp.secondary.window_days}d)."
                )
            if os_stat == "confirmed" and os_num is not None and os_den is not None and os_den > 0:
                exp_sec_frac = Fraction(100 * os_num, os_den)
                exp_sec_fmt = _oracle_round_half_even(exp_sec_frac, 2)
                exp_meets = (exp_sec_frac <= Fraction(req_lim)) if req_op == "<=" else (exp_sec_frac >= Fraction(req_lim))
                if dp.secondary.formatted_value != exp_sec_fmt or dp.secondary.meets_limit is not exp_meets:
                    mismatched_secondary_errors += 1
                    failures.append(
                        f"{cid} {did}: secondary arithmetic/limit mismatch "
                        f"expected=({exp_sec_fmt},{exp_meets}) vs observed=({dp.secondary.formatted_value},{dp.secondary.meets_limit})."
                    )

            # Verify every supporting source ID resolves in scoped provenance
            for sid in dp.supporting_source_ids:
                if not cv.provenance.contains(sid):
                    late_or_foreign_errors += 1
                    failures.append(f"{cid} {did}: supporting_source_id {sid!r} not in case provenance.")

        # --- Reconcile placements (spend once per delivery, pooled operands) ---
        oracle_pl_delivs: dict[tuple[str, str], list[str]] = defaultdict(list)
        for did, drow in vis_delivs.items():
            oracle_pl_delivs[(drow["ad_id"], drow["scope_id"])].append(did)

        obs_pl_map = {(p.ad_id, p.scope_id): p for p in perf.placements}
        if set(obs_pl_map.keys()) != set(oracle_pl_delivs.keys()):
            failures.append(
                f"{cid}: placement keys mismatch expected={sorted(oracle_pl_delivs)} vs observed={sorted(obs_pl_map)}."
            )
        pl_spend_sum = sum((p.total_spend_usd for p in perf.placements), Decimal("0"))
        if pl_spend_sum != exp_case_spend:
            duplicated_spend_errors += 1
            failures.append(
                f"{cid}: sum of placement spends (${pl_spend_sum}) != unique delivery spend (${exp_case_spend})."
            )

        for pair_key, exp_dids in sorted(oracle_pl_delivs.items()):
            pl = obs_pl_map.get(pair_key)
            if pl is None:
                continue
            status_tallies["placement_primary"][pl.primary.status] += 1
            status_tallies["placement_secondary"][pl.secondary.status] += 1
            if Counter(pl.delivery_ids) != Counter(exp_dids):
                failures.append(f"{cid} placement={pair_key}: delivery_ids mismatch.")
            exp_pl_spend = sum((Decimal(str(vis_delivs[d]["spend_usd"])) for d in exp_dids), Decimal("0"))
            if pl.total_spend_usd != exp_pl_spend:
                duplicated_spend_errors += 1
                failures.append(
                    f"{cid} placement={pair_key}: spend expected=${exp_pl_spend} vs observed=${pl.total_spend_usd}."
                )
            # Reconcile pooled primary arithmetic when all member deliveries are settled
            if all(oracle_deliv_q[d][0] == "confirmed" for d in exp_dids):
                tot_q = sum(int(oracle_deliv_q[d][2]) for d in exp_dids)
                if pl.primary.qualifying_outcomes != tot_q:
                    failures.append(f"{cid} placement={pair_key}: pooled qualifying outcomes mismatch.")
                if req_obj == "cost_per_outcome" and tot_q > 0:
                    exp_v = _oracle_round_half_even(Fraction(exp_pl_spend) / Fraction(tot_q), 2)
                    if pl.primary.formatted_value != exp_v:
                        failures.append(f"{cid} placement={pair_key}: pooled CPO expected={exp_v} vs observed={pl.primary.formatted_value}.")
                elif req_obj == "max_confirmed_outcomes":
                    if pl.primary.formatted_value != Decimal(tot_q):
                        failures.append(f"{cid} placement={pair_key}: pooled count mismatch.")
                elif req_obj == "net_value" and req_ov is not None:
                    exp_v = _oracle_round_half_even(Fraction(tot_q) * Fraction(req_ov) - Fraction(exp_pl_spend), 2)
                    if pl.primary.formatted_value != exp_v:
                        failures.append(f"{cid} placement={pair_key}: pooled net_value expected={exp_v} vs observed={pl.primary.formatted_value}.")

            # Reconcile pooled secondary arithmetic when all members share one window and are settled
            mem_wins = {oracle_deliv_s[d][4] for d in exp_dids}
            if len(mem_wins) == 1 and None not in mem_wins and all(oracle_deliv_s[d][0] == "confirmed" for d in exp_dids):
                tot_num = sum(int(oracle_deliv_s[d][2]) for d in exp_dids)
                tot_den = sum(int(oracle_deliv_s[d][3]) for d in exp_dids)
                if tot_den > 0:
                    exp_sf = Fraction(100 * tot_num, tot_den)
                    exp_sv = _oracle_round_half_even(exp_sf, 2)
                    exp_sm = (exp_sf <= Fraction(req_lim)) if req_op == "<=" else (exp_sf >= Fraction(req_lim))
                    if (
                        pl.secondary.numerator != tot_num
                        or pl.secondary.denominator != tot_den
                        or pl.secondary.formatted_value != exp_sv
                        or pl.secondary.meets_limit is not exp_sm
                    ):
                        mismatched_secondary_errors += 1
                        failures.append(
                            f"{cid} placement={pair_key}: pooled secondary mismatch "
                            f"expected=({tot_num}/{tot_den},{exp_sv},{exp_sm}) "
                            f"vs observed=({pl.secondary.numerator}/{pl.secondary.denominator},{pl.secondary.formatted_value},{pl.secondary.meets_limit})."
                        )

        # --- Reconcile A/B comparisons & assignments in BOTH directions (actual members + provenance) ---
        oracle_vis_abs = [
            ab
            for ab in abs_by_case.get(cid, ())
            if ab["delivery_id"] in vis_delivs and ab["reported_on"] <= asof
        ]
        oracle_comp_triples: dict[str, Counter[tuple[str, str, str]]] = defaultdict(Counter)
        for ab in oracle_vis_abs:
            oracle_comp_triples[ab["comparison_id"]][(ab["comparison_id"], ab["arm_id"], ab["delivery_id"])] += 1

        obs_comp_map = {c.comparison_id: c for c in arms_rep.comparisons}
        if set(obs_comp_map.keys()) != set(oracle_comp_triples.keys()):
            failures.append(
                f"{cid}: comparison_id set mismatch expected={sorted(oracle_comp_triples)} vs observed={sorted(obs_comp_map)}."
            )

        for comp_id, exp_triple_counts in sorted(oracle_comp_triples.items()):
            comp = obs_comp_map.get(comp_id)
            if comp is None:
                continue
            total_comparisons += 1
            if len(comp.arms) == 2:
                comparisons_with_both_arms += 1
            total_arms += len(comp.arms)

            # Check actual returned arm member triples (with multiplicities) vs oracle
            obs_arm_member_triples = Counter(
                (comp.comparison_id, arm.arm_id, did)
                for arm in comp.arms
                for did in arm.delivery_ids
            )
            obs_assignment_triples = Counter(
                (a.comparison_id, a.arm_id, a.delivery_id)
                for arm in comp.arms
                for a in arm.assignments
            )
            obs_prov_triples = Counter(
                r.primary_key
                for r in cv.provenance.records
                if r.category == "ab_test" and r.source_id == comp_id
            )
            total_assignments += sum(obs_arm_member_triples.values())

            if obs_arm_member_triples != exp_triple_counts:
                failures.append(
                    f"{cid} {comp_id}: actual arm member triples mismatch "
                    f"expected={dict(exp_triple_counts)} vs observed={dict(obs_arm_member_triples)}."
                )
            if obs_assignment_triples != exp_triple_counts:
                failures.append(
                    f"{cid} {comp_id}: assignment triples mismatch "
                    f"expected={dict(exp_triple_counts)} vs observed={dict(obs_assignment_triples)}."
                )
            if obs_prov_triples != exp_triple_counts:
                failures.append(
                    f"{cid} {comp_id}: provenance ab_test triples mismatch "
                    f"expected={dict(exp_triple_counts)} vs observed={dict(obs_prov_triples)}."
                )

            exp_comp_scopes = sorted({vis_delivs[t[2]]["scope_id"] for t in exp_triple_counts})
            if len(exp_comp_scopes) > 1:
                cross_scope_comparisons += 1
                if not comp.spans_multiple_scopes:
                    failures.append(f"{cid} {comp_id}: failed to flag spans_multiple_scopes=True.")

            # Reconcile every arm's spend, member list, pooling flag, and pooled arithmetic
            oracle_arm_dids: dict[str, list[str]] = defaultdict(list)
            for _, arm_id, did in exp_triple_counts.elements():
                oracle_arm_dids[arm_id].append(did)

            for arm in comp.arms:
                status_tallies["arm_primary"][arm.primary.status] += 1
                status_tallies["arm_secondary"][arm.secondary.status] += 1
                exp_a_dids = oracle_arm_dids.get(arm.arm_id, [])
                if Counter(arm.delivery_ids) != Counter(exp_a_dids) or Counter(m.delivery_id for m in arm.member_metrics) != Counter(exp_a_dids):
                    failures.append(
                        f"{cid} {comp_id} {arm.arm_id}: member list mismatch expected={sorted(exp_a_dids)} vs observed={list(arm.delivery_ids)}."
                    )
                if any(did in peer_id_set for did in arm.delivery_ids):
                    peer_contamination_errors += 1
                    failures.append(f"{cid} {comp_id} {arm.arm_id}: peer delivery contaminated A/B arm.")

                exp_arm_spend = sum((Decimal(str(vis_delivs[d]["spend_usd"])) for d in set(exp_a_dids)), Decimal("0"))
                if arm.total_assigned_spend_usd != exp_arm_spend:
                    duplicated_spend_errors += 1
                    failures.append(
                        f"{cid} {comp_id} {arm.arm_id}: arm spend mismatch expected=${exp_arm_spend} vs observed=${arm.total_assigned_spend_usd}."
                    )

                exp_arm_scopes = {vis_delivs[d]["scope_id"] for d in exp_a_dids}
                if len(exp_a_dids) > 1:
                    if Counter(arm.delivery_ids) == Counter(exp_a_dids) and arm.total_assigned_spend_usd == exp_arm_spend:
                        split_arms_intact += 1
                if len(exp_arm_scopes) > 1:
                    non_poolable_arms += 1
                    if arm.pooling_supported:
                        failures.append(f"{cid} {comp_id} {arm.arm_id}: cross-scope arm must not report pooling_supported=True.")
                    else:
                        cross_scope_pooling_withheld += 1
                elif arm.pooling_supported and all(oracle_deliv_q[d][0] == "confirmed" for d in exp_a_dids):
                    tot_q = sum(int(oracle_deliv_q[d][2]) for d in exp_a_dids)
                    if arm.primary.qualifying_outcomes != tot_q:
                        failures.append(f"{cid} {comp_id} {arm.arm_id}: pooled arm qualifying outcomes mismatch.")
                    if req_obj == "cost_per_outcome" and tot_q > 0:
                        exp_v = _oracle_round_half_even(Fraction(exp_arm_spend) / Fraction(tot_q), 2)
                        if arm.primary.formatted_value != exp_v:
                            failures.append(f"{cid} {comp_id} {arm.arm_id}: pooled arm CPO expected={exp_v} vs observed={arm.primary.formatted_value}.")
                if arm.pooling_supported:
                    arm_wins = {oracle_deliv_s[d][4] for d in exp_a_dids}
                    if len(arm_wins) == 1 and None not in arm_wins and all(oracle_deliv_s[d][0] == "confirmed" for d in exp_a_dids):
                        tot_n = sum(int(oracle_deliv_s[d][2]) for d in exp_a_dids)
                        tot_d = sum(int(oracle_deliv_s[d][3]) for d in exp_a_dids)
                        if tot_d > 0:
                            exp_sf = Fraction(100 * tot_n, tot_d)
                            exp_sv = _oracle_round_half_even(exp_sf, 2)
                            exp_sm = (exp_sf <= Fraction(req_lim)) if req_op == "<=" else (exp_sf >= Fraction(req_lim))
                            if arm.secondary.formatted_value != exp_sv or arm.secondary.meets_limit is not exp_sm:
                                mismatched_secondary_errors += 1
                                failures.append(f"{cid} {comp_id} {arm.arm_id}: pooled arm secondary mismatch.")

            # Read-only diagnostic capture for ab-test_412 (never used as selection logic)
            if comp_id == "ab-test_412":
                ab_test_412_diag = {
                    "case_id": cid,
                    "comparison_id": comp_id,
                    "arms": [
                        {
                            "arm_id": a.arm_id,
                            "delivery_ids": list(a.delivery_ids),
                            "member_spends": [str(m.spend_usd) for m in a.member_metrics],
                            "total_assigned_spend_usd": str(a.total_assigned_spend_usd),
                            "qualifying_outcomes": a.primary.qualifying_outcomes,
                            "primary_formatted": str(a.primary.formatted_value),
                            "secondary_num_den": f"{a.secondary.numerator}/{a.secondary.denominator}",
                            "secondary_formatted": str(a.secondary.formatted_value),
                            "meets_limit": a.secondary.meets_limit,
                            "pooling_supported": a.pooling_supported,
                        }
                        for a in comp.arms
                    ],
                }

        # --- Reconcile isolated peer deliveries, arithmetic, provenance, and context guardrails ---
        oracle_vis_peers = {
            d["delivery_id"]: d
            for d in peer_delivs_by_camp.get(camp_id, ())
            if d["delivery_date"] <= asof
        }
        if peers_rep.peers:
            peer_cases_with_peers += 1
            peer_appearances_total += len(peers_rep.peers)
        p_stats = _oracle_reconcile_case_peers(
            cid,
            asof,
            req_row,
            cv,
            peers_rep,
            oracle_vis_peers,
            ind_scopes,
            ind_ads,
            outs_by_deliv,
            secs_by_deliv,
            vis_delivs,
            failures,
        )
        peers_checked_total += p_stats["peers_checked"]
        peer_arithmetic_exact_total += p_stats["peer_arithmetic_exact"]
        peer_provenance_ok_total += p_stats["peer_provenance_ok"]
        peer_contexts_checked_total += p_stats["peer_contexts_checked"]
        peer_context_guardrails_ok_total += p_stats["peer_context_guardrails_ok"]
        peer_appearances_missing_sec += p_stats["peer_missing_sec"]
        late_or_foreign_errors += p_stats["late_or_foreign_errors"]
        duplicated_spend_errors += p_stats["duplicated_spend_errors"]
        mismatched_secondary_errors += p_stats["mismatched_secondary_errors"]

    # Competition baseline gates (all-inputs)
    baseline_checks: dict[str, tuple[int, int]] = {
        "requests_total": (537, len(ind_reqs)),
        "comparisons_total": (98, total_comparisons),
        "comparisons_both_arms": (98, comparisons_with_both_arms),
        "arms_total": (196, total_arms),
        "assignments_total": (210, total_assignments),
        "split_arms_intact": (14, split_arms_intact),
        "cross_scope_comparisons": (4, cross_scope_comparisons),
        "cross_scope_pooling_withheld": (4, cross_scope_pooling_withheld),
        "raw_repeated_outcome_deliv_event": (167, raw_repeated_out_de),
        "raw_repeated_secondary_deliv_metric": (76, raw_repeated_sec_dm),
        "raw_off_metric_secondary_rows": (30, raw_off_metric_rows),
        "raw_off_metric_secondary_cases": (10, len(raw_off_metric_cases)),
        "unique_peer_deliveries": (45, len(unique_peer_dids)),
        "raw_peers_missing_secondary": (17, raw_peers_missing_sec),
    }
    if check_competition_baselines:
        for k, (exp_v, obs_v) in baseline_checks.items():
            if exp_v != obs_v:
                failures.append(f"Baseline gate {k}: expected={exp_v}, observed={obs_v}.")

    if global_returned_spend != global_oracle_spend:
        duplicated_spend_errors += 1
        failures.append(
            f"Global spend mismatch: oracle=${global_oracle_spend} vs returned=${global_returned_spend}."
        )

    passed = (
        len(failures) == 0
        and duplicated_spend_errors == 0
        and mismatched_secondary_errors == 0
        and late_or_foreign_errors == 0
        and peer_contamination_errors == 0
    )

    return {
        "passed": passed,
        "requests_checked": len(ind_reqs),
        "global_client_spend_usd": str(global_returned_spend),
        "baselines": {k: {"expected": e, "observed": o, "ok": e == o} for k, (e, o) in baseline_checks.items()},
        "integrity": {
            "duplicated_spend_errors": duplicated_spend_errors,
            "mismatched_secondary_errors": mismatched_secondary_errors,
            "late_or_foreign_errors": late_or_foreign_errors,
            "peer_contamination_errors": peer_contamination_errors,
        },
        "exclusions_and_states": {
            "excluded_off_metric_visible": excluded_off_metric_visible,
            "excluded_superseded_outcomes": excluded_superseded_outcomes,
            "excluded_superseded_secondaries": excluded_superseded_secondaries,
            "non_poolable_arms": non_poolable_arms,
            "peer_cases_with_peers": peer_cases_with_peers,
            "peer_appearances_total": peer_appearances_total,
            "peer_appearances_missing_secondary": peer_appearances_missing_sec,
            "status_tallies": {k: dict(v) for k, v in status_tallies.items()},
        },
        "peer_checks": {
            "peers_checked": peers_checked_total,
            "peer_arithmetic_exact": peer_arithmetic_exact_total,
            "peer_provenance_ok": peer_provenance_ok_total,
            "peer_contexts_checked": peer_contexts_checked_total,
            "peer_context_guardrails_ok": peer_context_guardrails_ok_total,
            "semantic_limitation": "Oracle enforces structural/targeting/window/definition-presence guardrails; prose semantic equivalence is not claimed.",
        },
        "ab_test_412_diagnostic": ab_test_412_diag,
        "failures": failures,
    }


def run_mutation_controls(
    dataset_dir: Path,
    manifest_path: Path,
    *,
    seed: int = 20261213,
) -> dict[str, Any]:
    """Prove checker independence via 1 clean positive control + 5 in-memory result mutations.

    Mutates ACTUAL returned `CasePerformanceReport` / `CaseArmsReport` objects
    in memory while leaving `dataset/`, `split.json`, and `CaseEvidence.provenance`
    completely untouched. Every mutation MUST fail its intended check.
    """
    store = EvidenceStore(dataset_dir)

    # Positive control: unmutated production path must PASS both dev and all-inputs checks.
    clean_dev = check_dev_references(dataset_dir, manifest_path, seed=seed, store=store)
    clean_all = audit_all_inputs_metrics_and_arms(dataset_dir, check_competition_baselines=True, store=store)

    # Mutation 1: Remove one split-arm member (delivery_537 from ab-test_412 arm_02) while provenance stays intact.
    def mut_remove_split_member(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CaseArmsReport:
        rep = reconstruct_arms(cv, performance=perf)
        if cid != "case_412":
            return rep
        new_comps = []
        for c in rep.comparisons:
            if c.comparison_id == "ab-test_412":
                new_arms = []
                for a in c.arms:
                    if a.arm_id == "arm_02":
                        trimmed_m = tuple(m for m in a.member_metrics if m.delivery_id != "delivery_537")
                        trimmed_d = tuple(d for d in a.delivery_ids if d != "delivery_537")
                        new_arms.append(replace(a, delivery_ids=trimmed_d, member_metrics=trimmed_m))
                    else:
                        new_arms.append(a)
                new_comps.append(replace(c, arms=tuple(new_arms)))
            else:
                new_comps.append(c)
        return replace(rep, comparisons=tuple(new_comps))

    m1 = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, arms_override=mut_remove_split_member
    )

    # Mutation 2: Duplicate spend on a dev placement that also carries spend_usd in dev references.
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    dev_refs = _oracle_load_dev_references(dataset_dir, set(manifest_data["development_case_ids"]))
    spend_target: tuple[str, str, str] | None = None
    for cid_cand in sorted(dev_refs):
        for entry in dev_refs[cid_cand]:
            if "spend_usd" in entry:
                spend_target = (cid_cand, entry["ad_variant_id"], entry["scope"]["scope_id"])
                break
        if spend_target is not None:
            break
    assert spend_target is not None, "Expected at least one dev reference entry with spend_usd."

    def mut_duplicate_spend(cid: str, cv: CaseEvidence) -> CasePerformanceReport:
        rep = reconstruct_performance(cv)
        if cid != spend_target[0]:
            return rep
        new_pls = []
        for p in rep.placements:
            if p.ad_id == spend_target[1] and p.scope_id == spend_target[2]:
                new_pls.append(replace(p, total_spend_usd=p.total_spend_usd * Decimal("2")))
            else:
                new_pls.append(p)
        return replace(rep, placements=tuple(new_pls))

    m2_dev = check_dev_references(dataset_dir, manifest_path, seed=seed, store=store, perf_override=mut_duplicate_spend)
    m2_all = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, perf_override=mut_duplicate_spend
    )

    # Mutation 3: Select wrong secondary snapshot/value on case_01 delivery_01.
    def mut_wrong_secondary(cid: str, cv: CaseEvidence) -> CasePerformanceReport:
        rep = reconstruct_performance(cv)
        if cid != "case_01":
            return rep
        new_delivs = []
        for dp in rep.deliveries:
            if dp.delivery_id == "delivery_01":
                bad_sec = replace(dp.secondary, selected_report_ids=("secondary-report_999999",), formatted_value=Decimal("99.99"))
                new_delivs.append(replace(dp, secondary=bad_sec))
            else:
                new_delivs.append(dp)
        return replace(rep, deliveries=tuple(new_delivs))

    m3_all = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, perf_override=mut_wrong_secondary
    )

    # Mutation 4: Flip a secondary meets_limit result on case_01 (ad_12, scope_110: True -> False).
    def mut_flip_limit(cid: str, cv: CaseEvidence) -> CasePerformanceReport:
        rep = reconstruct_performance(cv)
        if cid != "case_01":
            return rep
        new_pls = []
        for p in rep.placements:
            if p.ad_id == "ad_12" and p.scope_id == "scope_110":
                bad_sec = replace(p.secondary, meets_limit=not p.secondary.meets_limit)
                new_pls.append(replace(p, secondary=bad_sec))
            else:
                new_pls.append(p)
        return replace(rep, placements=tuple(new_pls))

    m4_dev = check_dev_references(dataset_dir, manifest_path, seed=seed, store=store, perf_override=mut_flip_limit)

    # Mutation 5: Alter a primary metric value by $0.01 on case_01 (ad_12, scope_110).
    def mut_alter_metric(cid: str, cv: CaseEvidence) -> CasePerformanceReport:
        rep = reconstruct_performance(cv)
        if cid != "case_01":
            return rep
        new_pls = []
        for p in rep.placements:
            if p.ad_id == "ad_12" and p.scope_id == "scope_110":
                bad_pri = replace(p.primary, formatted_value=p.primary.formatted_value + Decimal("0.01"))
                new_pls.append(replace(p, primary=bad_pri))
            else:
                new_pls.append(p)
        return replace(rep, placements=tuple(new_pls))

    m5_dev = check_dev_references(dataset_dir, manifest_path, seed=seed, store=store, perf_override=mut_alter_metric)

    # --- Peer mutation controls (Mutations 6-12) ---
    # Target case_01 peer delivery_724 (has settled outcome AND settled secondary on case_01).
    def mut_peer_spend(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(p, spend_usd=Decimal("999999")) if p.delivery_id == "delivery_724" else p
                for p in rep.peers
            ),
        )

    m6_peer_spend = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_spend
    )

    def mut_peer_outcome(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(
                    p,
                    primary_for_request_event=replace(
                        p.primary_for_request_event,
                        qualifying_outcomes=999,
                        formatted_value=Decimal("999.99"),
                    ),
                )
                if p.delivery_id == "delivery_724"
                else p
                for p in rep.peers
            ),
        )

    m7_peer_out = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_outcome
    )

    def mut_peer_secondary(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(
                    p,
                    secondary_for_request_metric=replace(
                        p.secondary_for_request_metric,
                        formatted_value=Decimal("99.99"),
                    ),
                )
                if p.delivery_id == "delivery_724"
                else p
                for p in rep.peers
            ),
        )

    m8_peer_sec = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_secondary
    )

    def mut_peer_report_id(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(
                    p,
                    primary_for_request_event=replace(
                        p.primary_for_request_event,
                        selected_report_ids=("peer-fake-report_999",),
                    ),
                )
                if p.delivery_id == "delivery_724"
                else p
                for p in rep.peers
            ),
        )

    m9_peer_rep = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_report_id
    )

    def mut_peer_duplicate(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01" or not rep.peers:
            return rep
        return replace(rep, peers=rep.peers + (rep.peers[0],))

    m10_peer_dup = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_duplicate
    )

    def mut_peer_removed_ctx(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(p, context_comparisons=()) if p.delivery_id == "delivery_724" else p
                for p in rep.peers
            ),
        )

    m11_peer_ctx = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_removed_ctx
    )

    def mut_peer_unjustified_comp(cid: str, cv: CaseEvidence, perf: CasePerformanceReport) -> CasePeersReport:
        rep = assess_peers(cv, performance=perf)
        if cid != "case_01":
            return rep
        return replace(
            rep,
            peers=tuple(
                replace(
                    p,
                    context_comparisons=tuple(
                        replace(c, primary_benchmark_comparable=True)
                        for c in p.context_comparisons
                    ),
                )
                if p.delivery_id == "delivery_724"
                else p
                for p in rep.peers
            ),
        )

    m12_peer_comp = audit_all_inputs_metrics_and_arms(
        dataset_dir, check_competition_baselines=True, store=store, peers_override=mut_peer_unjustified_comp
    )

    results = {
        "clean_positive_control": {
            "passed": clean_dev["passed"] and clean_all["passed"],
            "dev_passed": clean_dev["passed"],
            "all_inputs_passed": clean_all["passed"],
        },
        "mutation_1_remove_split_member_intact_provenance": {
            "caught": (not m1["passed"]) and any("ab-test_412" in f and "member" in f for f in m1["failures"]),
            "failure_sample": m1["failures"][:2],
        },
        "mutation_2_duplicate_spend": {
            "caught": (not m2_dev["passed"]) and (not m2_all["passed"]) and m2_all["integrity"]["duplicated_spend_errors"] > 0,
            "failure_sample": m2_all["failures"][:2],
        },
        "mutation_3_wrong_secondary_selection": {
            "caught": (not m3_all["passed"]) and m3_all["integrity"]["mismatched_secondary_errors"] > 0,
            "failure_sample": m3_all["failures"][:2],
        },
        "mutation_4_flip_meets_limit": {
            "caught": (not m4_dev["passed"]) and any("meets_limit" in f for f in m4_dev["failures"]),
            "failure_sample": m4_dev["failures"][:2],
        },
        "mutation_5_alter_metric_value": {
            "caught": (not m5_dev["passed"]) and any("primary.cost_per_outcome" in f for f in m5_dev["failures"]),
            "failure_sample": m5_dev["failures"][:2],
        },
        "mutation_6_peer_spend": {
            "caught": (not m6_peer_spend["passed"]) and any("peer=delivery_724: spend" in f for f in m6_peer_spend["failures"]),
            "failure_sample": m6_peer_spend["failures"][:2],
        },
        "mutation_7_peer_outcome_count_or_value": {
            "caught": (not m7_peer_out["passed"]) and any("peer=delivery_724: primary" in f for f in m7_peer_out["failures"]),
            "failure_sample": m7_peer_out["failures"][:2],
        },
        "mutation_8_peer_secondary_value": {
            "caught": (not m8_peer_sec["passed"]) and any("peer=delivery_724: secondary" in f for f in m8_peer_sec["failures"]),
            "failure_sample": m8_peer_sec["failures"][:2],
        },
        "mutation_9_peer_selected_report_id": {
            "caught": (not m9_peer_rep["passed"]) and any("peer-fake-report_999" in f for f in m9_peer_rep["failures"]),
            "failure_sample": m9_peer_rep["failures"][:2],
        },
        "mutation_10_peer_missing_or_duplicate": {
            "caught": (not m10_peer_dup["passed"]) and any("duplicate peer delivery_id" in f for f in m10_peer_dup["failures"]),
            "failure_sample": m10_peer_dup["failures"][:2],
        },
        "mutation_11_peer_removed_context": {
            "caught": (not m11_peer_ctx["passed"]) and any("context_comparisons scope mismatch" in f for f in m11_peer_ctx["failures"]),
            "failure_sample": m11_peer_ctx["failures"][:2],
        },
        "mutation_12_peer_unjustified_comparability": {
            "caught": (not m12_peer_comp["passed"]) and any("unjustified primary_benchmark_comparable=True" in f for f in m12_peer_comp["failures"]),
            "failure_sample": m12_peer_comp["failures"][:2],
        },
    }
    all_ok = results["clean_positive_control"]["passed"] and all(
        results[k]["caught"]
        for k in (
            "mutation_1_remove_split_member_intact_provenance",
            "mutation_2_duplicate_spend",
            "mutation_3_wrong_secondary_selection",
            "mutation_4_flip_meets_limit",
            "mutation_5_alter_metric_value",
            "mutation_6_peer_spend",
            "mutation_7_peer_outcome_count_or_value",
            "mutation_8_peer_secondary_value",
            "mutation_9_peer_selected_report_id",
            "mutation_10_peer_missing_or_duplicate",
            "mutation_11_peer_removed_context",
            "mutation_12_peer_unjustified_comparability",
        )
    )
    return {"all_passed": all_ok, "controls": results}


def _print_dev_summary(rep: dict[str, Any]) -> None:
    print(f"=== PHASE 3 DEV REFERENCE CHECK: {'PASS' if rep['passed'] else 'FAIL'} ===")
    print(f"Manifest SHA-256: {rep['manifest_sha256']}")
    print(
        f"Coverage: cases={rep['cases_covered']}/{rep['cases_expected']} | "
        f"metric_objects={rep['entries_matched']}/{rep['entries_expected']} | "
        f"missing={rep['missing_keys_count']} | extra={rep['extra_keys_count']} "
        f"(eligible={rep['extra_eligible_count']}, ineligible={rep['extra_ineligible_count']})"
    )
    print(
        f"Placement P/R: recall={rep['recall']:.4f} | "
        f"precision_all={rep['precision_all_placements']:.4f} | "
        f"precision_eligible={rep['precision_eligible_placements']:.4f}"
    )
    po = rep["primary_exact_by_objective"]
    print(
        f"Primary exact: cost_per_outcome={po['cost_per_outcome'][0]}/{po['cost_per_outcome'][1]} | "
        f"net_value={po['net_value'][0]}/{po['net_value'][1]} | "
        f"max_confirmed_outcomes={po['max_confirmed_outcomes'][0]}/{po['max_confirmed_outcomes'][1]}"
    )
    print(
        f"Secondary exact: numeric={rep['secondary_numeric_exact'][0]}/{rep['secondary_numeric_exact'][1]} | "
        f"pending_null={rep['secondary_pending_null_exact'][0]}/{rep['secondary_pending_null_exact'][1]}"
    )
    print(
        f"Supporting fields: spend={rep['supporting_spend_exact'][0]}/{rep['supporting_spend_exact'][1]} | "
        f"qualifying_outcomes={rep['supporting_qualifying_exact'][0]}/{rep['supporting_qualifying_exact'][1]} | "
        f"sec_num_den={rep['supporting_sec_num_den_exact'][0]}/{rep['supporting_sec_num_den_exact'][1]}"
    )
    print(
        f"Status/Limit exact: primary_status={rep['primary_status_exact'][0]}/{rep['primary_status_exact'][1]} "
        f"{rep['primary_status_ref_counts']} | "
        f"secondary_status={rep['secondary_status_exact'][0]}/{rep['secondary_status_exact'][1]} "
        f"{rep['secondary_status_ref_counts']}"
    )
    print(
        f"Units/Op/Limit/Meets: p_unit={rep['primary_unit_exact'][0]}/{rep['primary_unit_exact'][1]} | "
        f"s_unit={rep['secondary_unit_exact'][0]}/{rep['secondary_unit_exact'][1]} | "
        f"op={rep['secondary_operator_exact'][0]}/{rep['secondary_operator_exact'][1]} | "
        f"limit={rep['secondary_limit_exact'][0]}/{rep['secondary_limit_exact'][1]} | "
        f"meets_limit={rep['meets_limit_exact'][0]}/{rep['meets_limit_exact'][1]} "
        f"confusion={rep['meets_limit_confusion']}"
    )
    if rep["failures"]:
        print(f"DEV FAILURES ({len(rep['failures'])}):")
        for f in rep["failures"][:20]:
            print(f"  - {f}")


def _print_all_inputs_summary(rep: dict[str, Any]) -> None:
    print(f"=== PHASE 3 ALL-INPUTS & ARMS AUDIT: {'PASS' if rep['passed'] else 'FAIL'} ===")
    print(
        f"Requests checked={rep['requests_checked']} | "
        f"reconciled_global_client_spend=${rep['global_client_spend_usd']}"
    )
    for k, info in rep["baselines"].items():
        tag = "OK" if info["ok"] else "MISMATCH"
        print(f"  {k:<36} expected={info['expected']:>4}  observed={info['observed']:>4}  [{tag}]")
    integ = rep["integrity"]
    print(
        f"Integrity: duplicated_spend={integ['duplicated_spend_errors']} | "
        f"mismatched_secondary={integ['mismatched_secondary_errors']} | "
        f"late_or_foreign={integ['late_or_foreign_errors']} | "
        f"peer_contamination={integ['peer_contamination_errors']}"
    )
    ex = rep["exclusions_and_states"]
    print(
        f"Exclusions & States: off_metric_visible={ex['excluded_off_metric_visible']} | "
        f"superseded_outcomes={ex['excluded_superseded_outcomes']} | "
        f"superseded_secondaries={ex['excluded_superseded_secondaries']} | "
        f"non_poolable_arms={ex['non_poolable_arms']}"
    )
    pc = rep["peer_checks"]
    print(
        f"Peer visibility: cases_with_peers={ex['peer_cases_with_peers']} | "
        f"appearances={ex['peer_appearances_total']} | "
        f"missing_secondary_appearances={ex['peer_appearances_missing_secondary']}"
    )
    print(
        f"Peer checks: peers={pc['peer_arithmetic_exact']}/{pc['peers_checked']} arithmetic_exact | "
        f"provenance={pc['peer_provenance_ok']}/{pc['peers_checked']} | "
        f"contexts={pc['peer_context_guardrails_ok']}/{pc['peer_contexts_checked']} | "
        f"note={pc['semantic_limitation']}"
    )
    print(f"Status tallies: {ex['status_tallies']}")
    if rep["ab_test_412_diagnostic"]:
        print(f"Diagnostic ab-test_412: {rep['ab_test_412_diagnostic']}")
    if rep["failures"]:
        print(f"ALL-INPUTS FAILURES ({len(rep['failures'])}):")
        for f in rep["failures"][:20]:
            print(f"  - {f}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 3 independent historical performance, dev reference, and A/B arm checker."
    )
    parser.add_argument(
        "--split",
        choices=("dev",),
        required=True,
        help="Target split for reference checks (only 'dev' is permitted; hold-out answers are never decoded).",
    )
    parser.add_argument(
        "--audit-arms",
        action="store_true",
        help="Also run all-input (537 cases) independent evidence, A/B arm, and peer reconciliation.",
    )
    parser.add_argument(
        "--run-mutations",
        action="store_true",
        help="Run built-in in-memory mutation controls proving checker independence.",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=None,
        help="Override dataset directory (defaults to <repo>/dataset).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Override frozen split.json path (defaults to <repo>/code/evaluation/split.json).",
    )
    parser.add_argument("--seed", type=int, default=20261213, help="Expected split seed (default: 20261213).")
    args = parser.parse_args(argv)

    root = _repo_root()
    dataset_dir = args.dataset_dir if args.dataset_dir is not None else root / "dataset"
    manifest_path = args.manifest if args.manifest is not None else root / "code" / "evaluation" / "split.json"

    try:
        store = EvidenceStore(dataset_dir)
        dev_rep = check_dev_references(dataset_dir, manifest_path, seed=args.seed, store=store)
        _print_dev_summary(dev_rep)
        overall_ok = dev_rep["passed"]

        if args.audit_arms:
            all_rep = audit_all_inputs_metrics_and_arms(
                dataset_dir, check_competition_baselines=True, store=store
            )
            _print_all_inputs_summary(all_rep)
            overall_ok = overall_ok and all_rep["passed"]

        if args.run_mutations:
            mut_rep = run_mutation_controls(dataset_dir, manifest_path, seed=args.seed)
            print(f"=== PHASE 3 MUTATION CONTROLS: {'PASS' if mut_rep['all_passed'] else 'FAIL'} ===")
            for k, v in mut_rep["controls"].items():
                print(f"  {k}: {v}")
            overall_ok = overall_ok and mut_rep["all_passed"]
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
