"""Read-only SQLite loaders and cross-table relational validation.

Purpose:
    Open all eight competition SQLite databases using read-only URI mode
    (`mode=ro`, `uri=True`), validate required columns, enforce primary-key
    uniqueness and logical foreign-key integrity, and assemble an immutable
    `RawDataset` without flattening child tables or multiplying delivery spend.

Important invariants:
    - Every SQLite connection is opened strictly read-only (`?mode=ro`) and
      closed immediately via `contextlib.closing` so zero SQLite side files
      (`-wal`, `-shm`, `-journal`) are created and connections remain bounded.
    - Every child table is kept as its own collection; spend is never joined
      into a Cartesian product across outcome/secondary/segment snapshots.
    - Client vs. peer identity is validated jointly across `case_scopes`, `ads`,
      and `delivery_report` (client scopes require `ad_source='campaign'` and
      campaign agreement; peer scopes require `case_id IS NULL` and `ad_source='peer'`).
    - All database text (including ad copy, CTAs, and reasons) is preserved
      literally as data.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from .media import resolve_ad_media_paths
from .models import (
    ABTestAssignment,
    AdLimitRecord,
    AdRecord,
    DeliveryRecord,
    EvidenceLoadError,
    MediaFileInfo,
    OutcomeSnapshot,
    RawDataset,
    ScopeRecord,
    SecondarySnapshot,
    VideoSegmentRecord,
)
from .requests import (
    load_briefs,
    load_requests,
    parse_iso_date,
    parse_optional_iso_date,
    parse_strict_decimal,
)

REQUIRED_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "case_scopes": (
        "scope_id",
        "case_id",
        "country",
        "region",
        "audience",
        "platform",
        "channel",
        "device",
        "os",
        "language",
        "age_band",
        "eligible",
        "max_spend_usd",
    ),
    "ads": ("ad_id", "campaign_id", "ad_copy", "cta", "media_path", "ad_source", "brand"),
    "delivery_report": (
        "delivery_id",
        "scope_id",
        "delivery_date",
        "impressions",
        "clicks",
        "interactions",
        "video_starts",
        "spend_usd",
        "ad_id",
    ),
    "outcome_reports": (
        "report_id",
        "delivery_id",
        "event",
        "stage",
        "count",
        "reported_on",
        "settles_on",
        "measurement_definition",
    ),
    "secondary_reports": (
        "report_id",
        "delivery_id",
        "metric",
        "numerator",
        "denominator",
        "window_days",
        "reported_on",
        "settles_on",
    ),
    "ad_limits": (
        "limit_id",
        "scope_id",
        "ad_id",
        "max_spend_usd",
        "remaining_capacity",
        "effective_on",
        "reported_on",
        "reason",
    ),
    "ab_tests": (
        "comparison_id",
        "arm_id",
        "delivery_id",
        "assignment_method",
        "changed_element",
        "held_fixed",
        "reported_on",
    ),
    "video_segment_metrics": (
        "segment_report_id",
        "delivery_id",
        "segment_start_ms",
        "segment_end_ms",
        "playbacks_at_start",
        "playbacks_at_end",
        "cta_clicks",
        "reported_on",
    ),
}


def open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite database strictly in read-only URI mode (`mode=ro`)."""
    if not db_path.is_file():
        raise EvidenceLoadError(f"Required SQLite database not found: {db_path.name}")
    # Bug fix (Phase 2 Step 2): building `file:{db_path.resolve().as_posix()}?mode=ro`
    # left `#` unescaped, causing SQLite URI parsing to treat `#...` as a fragment and
    # open the truncated prefix path instead. Fix: use Path.resolve().as_uri() first.
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fetch_table_rows(db_path: Path, table_name: str) -> list[dict[str, Any]]:
    """Validate schema and read all rows from one SQLite table, closing connection immediately."""
    required = REQUIRED_TABLE_COLUMNS[table_name]
    with closing(open_readonly_sqlite(db_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = ? AND name = ?",
                ("table", table_name),
            )
        }
        if table_name not in tables:
            raise EvidenceLoadError(f"{db_path.name}: expected table {table_name!r} not found.")

        pragma_rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
        actual_cols = {row[1] for row in pragma_rows}
        missing = [c for c in required if c not in actual_cols]
        if missing:
            raise EvidenceLoadError(
                f"{db_path.name}.{table_name}: missing required columns {missing}."
            )

        cols_sql = ", ".join(f'"{c}"' for c in required)
        rows = [dict(r) for r in conn.execute(f'SELECT {cols_sql} FROM "{table_name}"')]
    return rows


def _require_nonempty_str(val: Any, *, context: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise EvidenceLoadError(f"{context}: expected nonempty string, got {val!r}.")
    return val


def _optional_int(val: Any, *, context: str, allow_none: bool) -> int | None:
    if val is None:
        if allow_none:
            return None
        raise EvidenceLoadError(f"{context}: missing required integer.")
    if isinstance(val, bool) or not isinstance(val, int):
        raise EvidenceLoadError(f"{context}: expected integer, got {val!r}.")
    return val


def load_raw_dataset(dataset_dir: Path) -> RawDataset:
    """Load and validate all Phase 2 inputs from `dataset_dir` in read-only mode.

    Raises:
        `EvidenceLoadError` or `MediaValidationError` with exact file/key context
        on duplicate primary keys, missing parent links, cross-campaign delivery
        mismatches, invalid peer linkage, broken/escaped media paths, or invalid
        video segment bounds.
    """
    requests = load_requests(dataset_dir)
    briefs = load_briefs(dataset_dir)

    # Every request's campaign_id must resolve to a loaded campaign brief.
    for cid, req in requests.items():
        if req.campaign_id not in briefs:
            raise EvidenceLoadError(
                f"Request {cid}: campaign_id {req.campaign_id!r} has no matching brief in campaign_briefs/."
            )

    # 1. case_scopes.sqlite
    scopes: dict[str, ScopeRecord] = {}
    for idx, row in enumerate(_fetch_table_rows(dataset_dir / "case_scopes.sqlite", "case_scopes"), 1):
        ctx = f"case_scopes.sqlite row {idx}"
        scope_id = _require_nonempty_str(row["scope_id"], context=f"{ctx}.scope_id")
        if scope_id in scopes:
            raise EvidenceLoadError(f"{ctx}: duplicate scope_id {scope_id!r}.")
        case_id = row["case_id"]
        is_peer = case_id is None
        if not is_peer:
            case_id = _require_nonempty_str(case_id, context=f"{ctx}.case_id")
            if case_id not in requests:
                raise EvidenceLoadError(
                    f"{ctx} ({scope_id}): dangling client case_id {case_id!r} not in requests."
                )
        eligible = _optional_int(row["eligible"], context=f"{ctx} ({scope_id}).eligible", allow_none=True)
        if not is_peer and eligible not in (0, 1):
            raise EvidenceLoadError(
                f"{ctx} ({scope_id}): client scope must have eligible in (0, 1), got {eligible!r}."
            )
        if is_peer and eligible is not None:
            raise EvidenceLoadError(
                f"{ctx} ({scope_id}): peer scope (case_id IS NULL) has unexpected eligible={eligible!r}."
            )
        max_spend = parse_strict_decimal(
            row["max_spend_usd"], context=f"{ctx} ({scope_id}).max_spend_usd", allow_empty=True
        )
        scopes[scope_id] = ScopeRecord(
            scope_id=scope_id,
            case_id=case_id,
            country=_require_nonempty_str(row["country"], context=f"{ctx} ({scope_id}).country"),
            region=row["region"] if isinstance(row["region"], str) else "",
            audience=_require_nonempty_str(row["audience"], context=f"{ctx} ({scope_id}).audience"),
            platform=_require_nonempty_str(row["platform"], context=f"{ctx} ({scope_id}).platform"),
            channel=_require_nonempty_str(row["channel"], context=f"{ctx} ({scope_id}).channel"),
            device=row["device"] if isinstance(row["device"], str) else "",
            os=row["os"] if isinstance(row["os"], str) else "",
            language=row["language"] if isinstance(row["language"], str) else None,
            age_band=row["age_band"] if isinstance(row["age_band"], str) else "",
            eligible=eligible,
            max_spend_usd=max_spend,
            is_peer=is_peer,
        )

    # 2. ads.sqlite + media/ verification
    media_cache: dict[str, MediaFileInfo] = {}
    multiline_paths: set[str] = set()
    ads: dict[str, AdRecord] = {}
    for idx, row in enumerate(_fetch_table_rows(dataset_dir / "ads.sqlite", "ads"), 1):
        ctx = f"ads.sqlite row {idx}"
        ad_id = _require_nonempty_str(row["ad_id"], context=f"{ctx}.ad_id")
        if ad_id in ads:
            raise EvidenceLoadError(f"{ctx}: duplicate ad_id {ad_id!r}.")
        campaign_id = _require_nonempty_str(row["campaign_id"], context=f"{ctx} ({ad_id}).campaign_id")
        if campaign_id not in briefs:
            raise EvidenceLoadError(
                f"{ctx} ({ad_id}): campaign_id {campaign_id!r} has no matching brief."
            )
        ad_source = _require_nonempty_str(row["ad_source"], context=f"{ctx} ({ad_id}).ad_source")
        if ad_source not in ("campaign", "peer"):
            raise EvidenceLoadError(f"{ctx} ({ad_id}): unsupported ad_source {ad_source!r}.")
        raw_media = row["media_path"]
        if not isinstance(raw_media, str):
            raise EvidenceLoadError(f"{ctx} ({ad_id}): media_path must be string, got {type(raw_media).__name__}.")
        if len(raw_media.splitlines()) > 1:
            multiline_paths.add(raw_media)

        media_assets = resolve_ad_media_paths(
            dataset_dir, raw_media, ad_id=ad_id, cache=media_cache
        )
        ads[ad_id] = AdRecord(
            ad_id=ad_id,
            campaign_id=campaign_id,
            ad_copy=row["ad_copy"] if isinstance(row["ad_copy"], str) else None,
            cta=row["cta"] if isinstance(row["cta"], str) else None,
            raw_media_path=raw_media,
            media_assets=media_assets,
            is_text_only=(raw_media == ""),
            ad_source=ad_source,
            brand=_require_nonempty_str(row["brand"], context=f"{ctx} ({ad_id}).brand"),
        )

    # 3. delivery_report.sqlite
    deliveries: dict[str, DeliveryRecord] = {}
    for idx, row in enumerate(
        _fetch_table_rows(dataset_dir / "delivery_report.sqlite", "delivery_report"), 1
    ):
        ctx = f"delivery_report.sqlite row {idx}"
        delivery_id = _require_nonempty_str(row["delivery_id"], context=f"{ctx}.delivery_id")
        if delivery_id in deliveries:
            raise EvidenceLoadError(f"{ctx}: duplicate delivery_id {delivery_id!r}.")
        scope_id = _require_nonempty_str(row["scope_id"], context=f"{ctx} ({delivery_id}).scope_id")
        ad_id = _require_nonempty_str(row["ad_id"], context=f"{ctx} ({delivery_id}).ad_id")
        if scope_id not in scopes:
            raise EvidenceLoadError(
                f"{ctx} ({delivery_id}): dangling scope_id {scope_id!r} not in case_scopes."
            )
        if ad_id not in ads:
            raise EvidenceLoadError(
                f"{ctx} ({delivery_id}): dangling ad_id {ad_id!r} not in ads."
            )

        scope = scopes[scope_id]
        ad = ads[ad_id]
        # Peer status must agree between case_scopes (case_id IS NULL) and ads (ad_source='peer').
        if scope.is_peer and ad.ad_source != "peer":
            raise EvidenceLoadError(
                f"{ctx} ({delivery_id}): peer scope {scope_id} linked to non-peer ad {ad_id} ({ad.ad_source})."
            )
        if not scope.is_peer and ad.ad_source != "campaign":
            raise EvidenceLoadError(
                f"{ctx} ({delivery_id}): client scope {scope_id} linked to peer ad {ad_id}."
            )
        if not scope.is_peer:
            assert scope.case_id is not None
            req_camp = requests[scope.case_id].campaign_id
            if ad.campaign_id != req_camp:
                raise EvidenceLoadError(
                    f"{ctx} ({delivery_id}): campaign mismatch between case {scope.case_id} "
                    f"({req_camp}) and ad {ad_id} ({ad.campaign_id})."
                )

        spend = parse_strict_decimal(
            row["spend_usd"], context=f"{ctx} ({delivery_id}).spend_usd", allow_empty=False
        )
        assert spend is not None
        deliveries[delivery_id] = DeliveryRecord(
            delivery_id=delivery_id,
            scope_id=scope_id,
            ad_id=ad_id,
            delivery_date=parse_iso_date(row["delivery_date"], context=f"{ctx} ({delivery_id}).delivery_date"),
            impressions=_optional_int(row["impressions"], context=f"{ctx} ({delivery_id}).impressions", allow_none=False) or 0,
            clicks=_optional_int(row["clicks"], context=f"{ctx} ({delivery_id}).clicks", allow_none=False) or 0,
            interactions=_optional_int(row["interactions"], context=f"{ctx} ({delivery_id}).interactions", allow_none=True),
            video_starts=_optional_int(row["video_starts"], context=f"{ctx} ({delivery_id}).video_starts", allow_none=True),
            spend_usd=spend,
        )

    # 4. outcome_reports.sqlite
    seen_out_ids: set[str] = set()
    outcome_list: list[OutcomeSnapshot] = []
    for idx, row in enumerate(
        _fetch_table_rows(dataset_dir / "outcome_reports.sqlite", "outcome_reports"), 1
    ):
        ctx = f"outcome_reports.sqlite row {idx}"
        report_id = _require_nonempty_str(row["report_id"], context=f"{ctx}.report_id")
        if report_id in seen_out_ids:
            raise EvidenceLoadError(f"{ctx}: duplicate outcome report_id {report_id!r}.")
        seen_out_ids.add(report_id)
        delivery_id = _require_nonempty_str(row["delivery_id"], context=f"{ctx} ({report_id}).delivery_id")
        if delivery_id not in deliveries:
            raise EvidenceLoadError(
                f"{ctx} ({report_id}): dangling delivery_id {delivery_id!r} not in delivery_report."
            )
        stage = _require_nonempty_str(row["stage"], context=f"{ctx} ({report_id}).stage")
        if stage not in ("funnel", "outcome"):
            raise EvidenceLoadError(f"{ctx} ({report_id}): unsupported stage {stage!r}.")
        outcome_list.append(
            OutcomeSnapshot(
                report_id=report_id,
                delivery_id=delivery_id,
                event=_require_nonempty_str(row["event"], context=f"{ctx} ({report_id}).event"),
                stage=stage,
                count=_optional_int(row["count"], context=f"{ctx} ({report_id}).count", allow_none=True),
                reported_on=parse_iso_date(row["reported_on"], context=f"{ctx} ({report_id}).reported_on"),
                settles_on=parse_optional_iso_date(row["settles_on"], context=f"{ctx} ({report_id}).settles_on"),
                measurement_definition=(
                    row["measurement_definition"]
                    if isinstance(row["measurement_definition"], str)
                    else None
                ),
            )
        )

    # 5. secondary_reports.sqlite
    seen_sec_ids: set[str] = set()
    secondary_list: list[SecondarySnapshot] = []
    for idx, row in enumerate(
        _fetch_table_rows(dataset_dir / "secondary_reports.sqlite", "secondary_reports"), 1
    ):
        ctx = f"secondary_reports.sqlite row {idx}"
        report_id = _require_nonempty_str(row["report_id"], context=f"{ctx}.report_id")
        if report_id in seen_sec_ids:
            raise EvidenceLoadError(f"{ctx}: duplicate secondary report_id {report_id!r}.")
        seen_sec_ids.add(report_id)
        delivery_id = _require_nonempty_str(row["delivery_id"], context=f"{ctx} ({report_id}).delivery_id")
        if delivery_id not in deliveries:
            raise EvidenceLoadError(
                f"{ctx} ({report_id}): dangling delivery_id {delivery_id!r} not in delivery_report."
            )
        win_days = _optional_int(row["window_days"], context=f"{ctx} ({report_id}).window_days", allow_none=False)
        assert win_days is not None
        secondary_list.append(
            SecondarySnapshot(
                report_id=report_id,
                delivery_id=delivery_id,
                metric=_require_nonempty_str(row["metric"], context=f"{ctx} ({report_id}).metric"),
                numerator=_optional_int(row["numerator"], context=f"{ctx} ({report_id}).numerator", allow_none=True),
                denominator=_optional_int(row["denominator"], context=f"{ctx} ({report_id}).denominator", allow_none=True),
                window_days=win_days,
                reported_on=parse_iso_date(row["reported_on"], context=f"{ctx} ({report_id}).reported_on"),
                settles_on=parse_optional_iso_date(row["settles_on"], context=f"{ctx} ({report_id}).settles_on"),
            )
        )

    # 6. ad_limits.sqlite
    seen_lim_ids: set[str] = set()
    limit_list: list[AdLimitRecord] = []
    for idx, row in enumerate(_fetch_table_rows(dataset_dir / "ad_limits.sqlite", "ad_limits"), 1):
        ctx = f"ad_limits.sqlite row {idx}"
        limit_id = _require_nonempty_str(row["limit_id"], context=f"{ctx}.limit_id")
        if limit_id in seen_lim_ids:
            raise EvidenceLoadError(f"{ctx}: duplicate limit_id {limit_id!r}.")
        seen_lim_ids.add(limit_id)
        scope_id = _require_nonempty_str(row["scope_id"], context=f"{ctx} ({limit_id}).scope_id")
        ad_id = _require_nonempty_str(row["ad_id"], context=f"{ctx} ({limit_id}).ad_id")
        if scope_id not in scopes:
            raise EvidenceLoadError(f"{ctx} ({limit_id}): dangling scope_id {scope_id!r}.")
        if ad_id not in ads:
            raise EvidenceLoadError(f"{ctx} ({limit_id}): dangling ad_id {ad_id!r}.")
        if scopes[scope_id].is_peer or ads[ad_id].ad_source != "campaign":
            raise EvidenceLoadError(
                f"{ctx} ({limit_id}): ad_limits must reference client scope and campaign ad."
            )
        limit_list.append(
            AdLimitRecord(
                limit_id=limit_id,
                scope_id=scope_id,
                ad_id=ad_id,
                max_spend_usd=parse_strict_decimal(
                    row["max_spend_usd"], context=f"{ctx} ({limit_id}).max_spend_usd", allow_empty=True
                ),
                # Preserve measured zero capacity (`0`) distinctly from unknown (`None`).
                remaining_capacity=_optional_int(
                    row["remaining_capacity"], context=f"{ctx} ({limit_id}).remaining_capacity", allow_none=True
                ),
                effective_on=parse_iso_date(row["effective_on"], context=f"{ctx} ({limit_id}).effective_on"),
                reported_on=parse_iso_date(row["reported_on"], context=f"{ctx} ({limit_id}).reported_on"),
                reason=_require_nonempty_str(row["reason"], context=f"{ctx} ({limit_id}).reason"),
            )
        )

    # 7. ab_tests.sqlite
    seen_ab_keys: set[tuple[str, str, str]] = set()
    ab_cases: dict[str, set[str | None]] = defaultdict(set)
    ab_list: list[ABTestAssignment] = []
    for idx, row in enumerate(_fetch_table_rows(dataset_dir / "ab_tests.sqlite", "ab_tests"), 1):
        ctx = f"ab_tests.sqlite row {idx}"
        comp_id = _require_nonempty_str(row["comparison_id"], context=f"{ctx}.comparison_id")
        arm_id = _require_nonempty_str(row["arm_id"], context=f"{ctx} ({comp_id}).arm_id")
        delivery_id = _require_nonempty_str(row["delivery_id"], context=f"{ctx} ({comp_id}).delivery_id")
        comp_key = (comp_id, arm_id, delivery_id)
        if comp_key in seen_ab_keys:
            raise EvidenceLoadError(f"{ctx}: duplicate ab_tests composite key {comp_key}.")
        seen_ab_keys.add(comp_key)
        if delivery_id not in deliveries:
            raise EvidenceLoadError(f"{ctx} ({comp_id}): dangling delivery_id {delivery_id!r}.")
        owner_case = scopes[deliveries[delivery_id].scope_id].case_id
        ab_cases[comp_id].add(owner_case)
        ab_list.append(
            ABTestAssignment(
                comparison_id=comp_id,
                arm_id=arm_id,
                delivery_id=delivery_id,
                assignment_method=_require_nonempty_str(
                    row["assignment_method"], context=f"{ctx} ({comp_id}).assignment_method"
                ),
                changed_element=_require_nonempty_str(
                    row["changed_element"], context=f"{ctx} ({comp_id}).changed_element"
                ),
                held_fixed=_require_nonempty_str(
                    row["held_fixed"], context=f"{ctx} ({comp_id}).held_fixed"
                ),
                reported_on=parse_iso_date(row["reported_on"], context=f"{ctx} ({comp_id}).reported_on"),
            )
        )
    # Verify every comparison belongs to exactly one client case (no peer or cross-case leakage).
    for comp_id, owners in sorted(ab_cases.items()):
        if None in owners or len(owners) != 1:
            raise EvidenceLoadError(
                f"ab_tests.sqlite ({comp_id}): members span invalid case owners {sorted(str(x) for x in owners)}."
            )

    # 8. video_segment_metrics.sqlite
    seen_seg_ids: set[str] = set()
    seg_list: list[VideoSegmentRecord] = []
    for idx, row in enumerate(
        _fetch_table_rows(dataset_dir / "video_segment_metrics.sqlite", "video_segment_metrics"), 1
    ):
        ctx = f"video_segment_metrics.sqlite row {idx}"
        seg_id = _require_nonempty_str(row["segment_report_id"], context=f"{ctx}.segment_report_id")
        if seg_id in seen_seg_ids:
            raise EvidenceLoadError(f"{ctx}: duplicate segment_report_id {seg_id!r}.")
        seen_seg_ids.add(seg_id)
        delivery_id = _require_nonempty_str(row["delivery_id"], context=f"{ctx} ({seg_id}).delivery_id")
        if delivery_id not in deliveries:
            raise EvidenceLoadError(f"{ctx} ({seg_id}): dangling delivery_id {delivery_id!r}.")
        linked_ad = ads[deliveries[delivery_id].ad_id]
        if not any(a.file_info.detected_format == "mp4" for a in linked_ad.media_assets):
            raise EvidenceLoadError(
                f"{ctx} ({seg_id}): delivery {delivery_id} links to non-video ad {linked_ad.ad_id}."
            )
        start_ms = _optional_int(row["segment_start_ms"], context=f"{ctx} ({seg_id}).segment_start_ms", allow_none=False)
        end_ms = _optional_int(row["segment_end_ms"], context=f"{ctx} ({seg_id}).segment_end_ms", allow_none=False)
        assert start_ms is not None and end_ms is not None
        if start_ms < 0 or end_ms <= start_ms:
            raise EvidenceLoadError(
                f"{ctx} ({seg_id}): invalid segment bounds [{start_ms}, {end_ms}] ms."
            )
        seg_list.append(
            VideoSegmentRecord(
                segment_report_id=seg_id,
                delivery_id=delivery_id,
                segment_start_ms=start_ms,
                segment_end_ms=end_ms,
                playbacks_at_start=_optional_int(row["playbacks_at_start"], context=f"{ctx} ({seg_id}).playbacks_at_start", allow_none=False) or 0,
                playbacks_at_end=_optional_int(row["playbacks_at_end"], context=f"{ctx} ({seg_id}).playbacks_at_end", allow_none=False) or 0,
                cta_clicks=_optional_int(row["cta_clicks"], context=f"{ctx} ({seg_id}).cta_clicks", allow_none=False) or 0,
                reported_on=parse_iso_date(row["reported_on"], context=f"{ctx} ({seg_id}).reported_on"),
            )
        )

    return RawDataset(
        requests=requests,
        briefs=briefs,
        scopes=dict(sorted(scopes.items())),
        ads=dict(sorted(ads.items())),
        deliveries=dict(sorted(deliveries.items())),
        outcome_reports=tuple(outcome_list),
        secondary_reports=tuple(secondary_list),
        ad_limits=tuple(limit_list),
        ab_tests=tuple(ab_list),
        video_segments=tuple(seg_list),
        media_files=dict(sorted(media_cache.items())),
        unique_multiline_media_paths=tuple(sorted(multiline_paths)),
    )
