import csv, sqlite3, re
from pathlib import Path
from collections import Counter, defaultdict
from datetime import date

DATASET = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\dataset")

def load_csv(name):
    with open(DATASET / name, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

def load_db(name, table):
    uri = f"file:{(DATASET / name).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"')]
    conn.close()
    return rows

scored = load_csv("marketing_requests.csv")
sample = load_csv("sample_marketing_requests.csv")
all_reqs = {r["case_id"]: r for r in scored + sample}
scopes = load_db("case_scopes.sqlite", "case_scopes")
scope_by_id = {s["scope_id"]: s for s in scopes}
ad_limits = load_db("ad_limits.sqlite", "ad_limits")
ads = load_db("ads.sqlite", "ads")
ads_by_id = {a["ad_id"]: a for a in ads}
deliveries = load_db("delivery_report.sqlite", "delivery_report")
deliv_by_id = {d["delivery_id"]: d for d in deliveries}
outcomes = load_db("outcome_reports.sqlite", "outcome_reports")
secondaries = load_db("secondary_reports.sqlite", "secondary_reports")
ab_tests = load_db("ab_tests.sqlite", "ab_tests")
vid_segs = load_db("video_segment_metrics.sqlite", "video_segment_metrics")

def check_dates(rows, col, label):
    vals = [r[col] for r in rows]
    nulls = sum(1 for v in vals if v is None or v == "")
    valid = []
    invalid = []
    for v in vals:
        if v is None or v == "": continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v)):
            try:
                date.fromisoformat(str(v))
                valid.append(str(v))
            except Exception:
                invalid.append(v)
        else:
            invalid.append(v)
    mn = min(valid) if valid else None
    mx = max(valid) if valid else None
    print(f"  {label:42s} total={len(vals):4d} null={nulls:4d} invalid={len(invalid):2d} range={mn} .. {mx}")

print("=== ALL DATE/TIME FIELDS ===")
check_dates(scored, "as_of", "marketing_requests.as_of")
check_dates(scored, "decision_deadline", "marketing_requests.decision_deadline")
check_dates(sample, "as_of", "sample_requests.as_of")
check_dates(sample, "decision_deadline", "sample_requests.decision_deadline")
check_dates(deliveries, "delivery_date", "delivery_report.delivery_date")
check_dates(outcomes, "reported_on", "outcome_reports.reported_on")
check_dates(outcomes, "settles_on", "outcome_reports.settles_on")
check_dates(secondaries, "reported_on", "secondary_reports.reported_on")
check_dates(secondaries, "settles_on", "secondary_reports.settles_on")
check_dates(ad_limits, "effective_on", "ad_limits.effective_on")
check_dates(ad_limits, "reported_on", "ad_limits.reported_on")
check_dates(ab_tests, "reported_on", "ab_tests.reported_on")
check_dates(vid_segs, "reported_on", "video_segment_metrics.reported_on")

# Map delivery_id -> linked case_id & as_of (None for peer)
def get_case_asof_for_deliv(did):
    d = deliv_by_id[did]
    cid = scope_by_id[d["scope_id"]]["case_id"]
    if cid is None:
        return None, None
    return cid, all_reqs[cid]["as_of"]

print("\n=== POST-CUTOFF (DATE > as_of) COUNTS ===")
# 1. Deliveries
d_after = [d for d in deliveries if (get_case_asof_for_deliv(d["delivery_id"])[1] or "9999-99-99") < d["delivery_date"]]
print(f"deliveries with delivery_date > as_of: {len(d_after)} / 2110 client deliveries")

# 2. Outcome reports
out_after_client = []
out_on_client = []
out_before_client = []
out_peer = []
for o in outcomes:
    cid, asof = get_case_asof_for_deliv(o["delivery_id"])
    if asof is None:
        out_peer.append(o)
    elif o["reported_on"] > asof:
        out_after_client.append((o, cid, asof))
    elif o["reported_on"] == asof:
        out_on_client.append((o, cid, asof))
    else:
        out_before_client.append((o, cid, asof))
print(f"outcome_reports (client={len(outcomes)-len(out_peer)}, peer={len(out_peer)}):")
print(f"  reported_on < as_of: {len(out_before_client)}, == as_of: {len(out_on_client)}, > as_of: {len(out_after_client)}")
print(f"  affected distinct cases (reported_on > as_of): {len({c for _,c,_ in out_after_client})}, distinct deliveries: {len({o['delivery_id'] for o,_,_ in out_after_client})}")
print(f"  sample cases with outcome reported_on > as_of: {sorted({c for _,c,_ in out_after_client if c in {r['case_id'] for r in sample}})}")

# Check pending (count is None / settles_on not None) vs cutoff
out_null_cnt = [o for o in outcomes if o["count"] is None]
out_settles = [o for o in outcomes if o["settles_on"] is not None]
print(f"  outcome count IS NULL: {len(out_null_cnt)}, settles_on IS NOT NULL: {len(out_settles)}, exact same rows? { {o['report_id'] for o in out_null_cnt} == {o['report_id'] for o in out_settles} }")
settles_rel = Counter()
for o in out_null_cnt:
    cid, asof = get_case_asof_for_deliv(o["delivery_id"])
    if asof is None: settles_rel["peer"] += 1
    elif o["reported_on"] > asof: settles_rel["reported_after_asof"] += 1
    elif o["settles_on"] > asof: settles_rel["reported<=asof & settles>asof"] += 1
    else: settles_rel["reported<=asof & settles<=asof"] += 1
print(f"  pending outcome_reports vs as_of: {dict(settles_rel)}")

# 3. Secondary reports
sec_after_client = []
sec_peer = []
for s in secondaries:
    cid, asof = get_case_asof_for_deliv(s["delivery_id"])
    if asof is None: sec_peer.append(s)
    elif s["reported_on"] > asof: sec_after_client.append((s, cid, asof))
print(f"\nsecondary_reports (client={len(secondaries)-len(sec_peer)}, peer={len(sec_peer)}):")
print(f"  reported_on > as_of: {len(sec_after_client)} rows across {len({c for _,c,_ in sec_after_client})} cases, {len({s['delivery_id'] for s,_,_ in sec_after_client})} deliveries")
print(f"  sample cases with secondary reported_on > as_of: {sorted({c for _,c,_ in sec_after_client if c in {r['case_id'] for r in sample}})}")
sec_null_num = [s for s in secondaries if s["numerator"] is None]
sec_settles = [s for s in secondaries if s["settles_on"] is not None]
print(f"  secondary numerator IS NULL: {len(sec_null_num)}, settles_on IS NOT NULL: {len(sec_settles)}, exact same? { {s['report_id'] for s in sec_null_num} == {s['report_id'] for s in sec_settles} }")
sec_rel = Counter()
for s in sec_null_num:
    cid, asof = get_case_asof_for_deliv(s["delivery_id"])
    if asof is None: sec_rel["peer"] += 1
    elif s["reported_on"] > asof: sec_rel["reported_after_asof"] += 1
    elif s["settles_on"] > asof: sec_rel["reported<=asof & settles>asof"] += 1
    else: sec_rel["reported<=asof & settles<=asof"] += 1
print(f"  pending secondary_reports vs as_of: {dict(sec_rel)}")

# 4. Ad limits
lim_rep_after = []
lim_eff_after = []
for l in ad_limits:
    cid = scope_by_id[l["scope_id"]]["case_id"]
    asof = all_reqs[cid]["as_of"]
    if l["reported_on"] > asof: lim_rep_after.append((l, cid, asof))
    if l["effective_on"] > asof: lim_eff_after.append((l, cid, asof))
print(f"\nad_limits (792):")
print(f"  reported_on > as_of: {len(lim_rep_after)} across {len({c for _,c,_ in lim_rep_after})} cases")
print(f"  effective_on > as_of: {len(lim_eff_after)} across {len({c for _,c,_ in lim_eff_after})} cases")

# Inspect multi-row ad_limits for same (scope_id, ad_id)
lim_groups = defaultdict(list)
for l in ad_limits:
    lim_groups[(l["scope_id"], l["ad_id"])].append(l)
multi_lim = {k: v for k, v in lim_groups.items() if len(v) > 1}
print(f"  (scope_id, ad_id) with >1 limit row: {len(multi_lim)}")
# Show 2 examples
for k in list(multi_lim.keys())[:2]:
    cid = scope_by_id[k[0]]["case_id"]
    print(f"  example {k} (case={cid}, as_of={all_reqs[cid]['as_of']}):")
    for row in sorted(multi_lim[k], key=lambda x: (x["reported_on"], x["effective_on"])):
        print(f"    {row['limit_id']} max=${row['max_spend_usd']} cap={row['remaining_capacity']} eff={row['effective_on']} rep={row['reported_on']} | {row['reason'][:80]}")

# Check if same-day ties exist in ad_limits, outcome_reports, secondary_reports
lim_ties = sum(1 for v in multi_lim.values() if len({r["reported_on"] for r in v}) < len(v))
print(f"  ad_limits multi-row with same-day reported_on tie: {lim_ties}")

# 5. AB tests & Video segments vs cutoff
ab_after = [a for a in ab_tests if (get_case_asof_for_deliv(a["delivery_id"])[1] or "9999-99-99") < a["reported_on"]]
vseg_after = [v for v in vid_segs if (get_case_asof_for_deliv(v["delivery_id"])[1] or "9999-99-99") < v["reported_on"]]
print(f"\nab_tests reported_on > as_of: {len(ab_after)} / {len(ab_tests)}")
print(f"video_segment_metrics reported_on > as_of: {len(vseg_after)} / {len(vid_segs)}")

# 6. Snapshot revisions in outcome_reports and secondary_reports!
print("\n=== SNAPSHOT REVISIONS (MULTI-ROW FOR SAME DELIVERY + EVENT/METRIC) ===")
out_ev_groups = defaultdict(list)
for o in outcomes:
    out_ev_groups[(o["delivery_id"], o["event"])].append(o)
multi_out = {k: v for k, v in out_ev_groups.items() if len(v) > 1}
print(f"outcome_reports (delivery_id, event) with >1 row: {len(multi_out)}")
out_rev_patterns = Counter()
for k, v in multi_out.items():
    cid, asof = get_case_asof_for_deliv(k[0])
    sv = sorted(v, key=lambda x: x["reported_on"])
    n_le = sum(1 for r in sv if asof and r["reported_on"] <= asof)
    n_gt = sum(1 for r in sv if asof and r["reported_on"] > asof)
    has_null = any(r["count"] is None for r in sv)
    same_day = len({r["reported_on"] for r in sv}) < len(sv)
    counts = [r["count"] for r in sv]
    out_rev_patterns[(len(sv), n_le, n_gt, has_null, same_day)] += 1
print("  patterns (total, <=as_of, >as_of, has_null, same_day_tie):", dict(out_rev_patterns))
# Show 3 examples of multi_out
for k in list(multi_out.keys())[:3]:
    cid, asof = get_case_asof_for_deliv(k[0])
    print(f"  ex {k} (case={cid}, as_of={asof}):")
    for r in sorted(multi_out[k], key=lambda x: x["reported_on"]):
        print(f"    {r['report_id']} stage={r['stage']} count={r['count']} rep={r['reported_on']} settles={r['settles_on']}")

sec_m_groups = defaultdict(list)
for s in secondaries:
    sec_m_groups[(s["delivery_id"], s["metric"])].append(s)
multi_sec = {k: v for k, v in sec_m_groups.items() if len(v) > 1}
print(f"\nsecondary_reports (delivery_id, metric) with >1 row: {len(multi_sec)}")
sec_rev_patterns = Counter()
for k, v in multi_sec.items():
    cid, asof = get_case_asof_for_deliv(k[0])
    sv = sorted(v, key=lambda x: x["reported_on"])
    n_le = sum(1 for r in sv if asof and r["reported_on"] <= asof)
    n_gt = sum(1 for r in sv if asof and r["reported_on"] > asof)
    has_null = any(r["numerator"] is None for r in sv)
    same_day = len({r["reported_on"] for r in sv}) < len(sv)
    sec_rev_patterns[(len(sv), n_le, n_gt, has_null, same_day)] += 1
print("  patterns (total, <=as_of, >as_of, has_null, same_day_tie):", dict(sec_rev_patterns))
for k in list(multi_sec.keys())[:3]:
    cid, asof = get_case_asof_for_deliv(k[0])
    print(f"  ex {k} (case={cid}, as_of={asof}):")
    for r in sorted(multi_sec[k], key=lambda x: x["reported_on"]):
        print(f"    {r['report_id']} num={r['numerator']} den={r['denominator']} win={r['window_days']}d rep={r['reported_on']} settles={r['settles_on']}")

# 7. Zero denominators, zero counts, funnel anomalies
print("\n=== ZERO DENOMINATORS, ZERO COUNTS, & ANOMALOUS TOTALS ===")
print(f"outcome_reports count == 0: {sum(1 for o in outcomes if o['count'] == 0)} (stage breakdown: {Counter(o['stage'] for o in outcomes if o['count'] == 0)})")
print(f"secondary_reports denominator == 0: {sum(1 for s in secondaries if s['denominator'] == 0)}")
print(f"secondary_reports numerator == 0: {sum(1 for s in secondaries if s['numerator'] == 0)}")
print(f"secondary_reports numerator > denominator: {sum(1 for s in secondaries if s['numerator'] is not None and s['numerator'] > s['denominator'])}")
print(f"delivery_report spend_usd <= 0: {sum(1 for d in deliveries if d['spend_usd'] <= 0)}")
print(f"delivery_report impressions <= 0: {sum(1 for d in deliveries if d['impressions'] <= 0)}")
print(f"delivery_report clicks > impressions: {sum(1 for d in deliveries if d['clicks'] > d['impressions'])}")
print(f"delivery_report clicks == 0: {sum(1 for d in deliveries if d['clicks'] == 0)}")
print(f"video_segment_metrics playbacks_at_start == 0: {sum(1 for v in vid_segs if v['playbacks_at_start'] == 0)}")
print(f"video_segment_metrics playbacks_at_end > playbacks_at_start: {sum(1 for v in vid_segs if v['playbacks_at_end'] > v['playbacks_at_start'])}")
print(f"video_segment_metrics segment_end_ms <= segment_start_ms: {sum(1 for v in vid_segs if v['segment_end_ms'] <= v['segment_start_ms'])}")
print(f"secondary_reports window_days dist: {Counter(s['window_days'] for s in secondaries)}")
