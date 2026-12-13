import csv, json, sqlite3, re
from pathlib import Path
from collections import Counter, defaultdict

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

sample_req = {r["case_id"]: r for r in load_csv("sample_marketing_requests.csv")}
sample_out = load_csv("sample_output.csv")
scopes = {s["scope_id"]: s for s in load_db("case_scopes.sqlite", "case_scopes")}
ads = {a["ad_id"]: a for a in load_db("ads.sqlite", "ads")}
deliveries = {d["delivery_id"]: d for d in load_db("delivery_report.sqlite", "delivery_report")}
outcomes = {o["report_id"]: o for o in load_db("outcome_reports.sqlite", "outcome_reports")}
secondaries = {s["report_id"]: s for s in load_db("secondary_reports.sqlite", "secondary_reports")}
ad_limits = {l["limit_id"]: l for l in load_db("ad_limits.sqlite", "ad_limits")}
ab_tests_rows = load_db("ab_tests.sqlite", "ab_tests")
ab_comp_ids = {r["comparison_id"] for r in ab_tests_rows}
vid_segs = {v["segment_report_id"]: v for v in load_db("video_segment_metrics.sqlite", "video_segment_metrics")}
brief_ids = {f"campaign_{i:02d}" for i in range(1, 31)}
brief_files = {p.name for p in (DATASET / "campaign_briefs").glob("*.md")}
all_valid_ids = set(sample_req) | set(scopes) | set(ads) | set(deliveries) | set(outcomes) | set(secondaries) | set(ad_limits) | ab_comp_ids | set(vid_segs) | brief_ids | brief_files | {f"campaign_briefs/{f}" for f in brief_files}

json_cols = ["allocations_json", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json"]

print("=== 1. SAMPLE_OUTPUT JSON PARSING & STRUCTURE ===")
parse_errors = 0
empty_counts = Counter()
key_sets = defaultdict(Counter)
item_counts = defaultdict(list)

# Specific label collectors
dm_primary_names = Counter()
dm_primary_units = Counter()
dm_primary_statuses = Counter()
dm_sec_statuses = Counter()
dm_sec_ops = Counter()
dm_sec_meets = Counter()
dm_sec_units = Counter()
cr_elements = Counter()
cr_null_ad = 0
cr_keys = Counter()
cmp_statuses = Counter()
cmp_keys_by_status = defaultdict(Counter)
ev_id_prefixes = Counter()
ev_unknown_ids = []
budget_mismatches = []

for row in sample_out:
    cid = row["case_id"]
    req = sample_req[cid]
    bud = float(req["budget_usd"])
    unalloc = float(row["unallocated_budget_usd"])
    
    parsed = {}
    for col in json_cols:
        try:
            obj = json.loads(row[col])
            parsed[col] = obj
            if not isinstance(obj, list):
                print(f"  NON-LIST in {cid}.{col}: {type(obj)}")
        except Exception as e:
            parse_errors += 1
            print(f"  PARSE ERROR in {cid}.{col}: {e}")
            parsed[col] = []
        if len(parsed[col]) == 0:
            empty_counts[col] += 1
        item_counts[col].append(len(parsed[col]))
        for it in parsed[col]:
            if isinstance(it, dict):
                key_sets[col][tuple(sorted(it.keys()))] += 1

    # Budget balance check
    alloc_sum = sum(float(x.get("allocation_usd", 0)) for x in parsed["allocations_json"])
    if abs((alloc_sum + unalloc) - bud) > 1e-6:
        budget_mismatches.append((cid, bud, alloc_sum, unalloc))

    # decision_metrics_json
    for dm in parsed["decision_metrics_json"]:
        p = dm.get("primary", {})
        s = dm.get("secondary", {})
        dm_primary_names[p.get("name")] += 1
        dm_primary_units[p.get("unit")] += 1
        dm_primary_statuses[p.get("status")] += 1
        dm_sec_statuses[s.get("status")] += 1
        dm_sec_ops[s.get("operator")] += 1
        dm_sec_meets[repr(s.get("meets_limit"))] += 1
        dm_sec_units[s.get("unit")] += 1

    # creative_recommendations_json
    for cr in parsed["creative_recommendations_json"]:
        cr_elements[cr.get("element")] += 1
        if cr.get("ad_variant_id") is None:
            cr_null_ad += 1
        for k in cr.keys():
            cr_keys[k] += 1

    # comparisons_json
    for cm in parsed["comparisons_json"]:
        st = cm.get("status")
        cmp_statuses[st] += 1
        cmp_keys_by_status[st][tuple(sorted(cm.keys()))] += 1

    # evidence_refs_json
    for ev in parsed["evidence_refs_json"]:
        sid = ev.get("source_id", "")
        pref = sid.split("_")[0] if "_" in sid else sid
        ev_id_prefixes[pref] += 1
        if sid not in all_valid_ids:
            ev_unknown_ids.append((cid, sid, ev.get("detail", "")[:60]))

print(f"Total sample rows: {len(sample_out)}, JSON parse errors: {parse_errors}")
print(f"Budget balance mismatches (alloc_sum + unalloc != budget_usd): {len(budget_mismatches)}")
if budget_mismatches: print("  mismatches:", budget_mismatches)
print("\nEmpty array counts (out of 37):")
for col in json_cols:
    cnts = item_counts[col]
    print(f"  {col:32s}: empty={empty_counts[col]:2d}/37 | min={min(cnts)} max={max(cnts)} total_items={sum(cnts)}")

print("\nKey sets per JSON column:")
for col in json_cols:
    print(f"  {col}:")
    for ks, cnt in key_sets[col].most_common():
        print(f"    {cnt:3d}x {list(ks)}")

print("\ndecision_metrics_json observed values:")
print("  primary.name:", dict(dm_primary_names))
print("  primary.unit:", dict(dm_primary_units))
print("  primary.status:", dict(dm_primary_statuses))
print("  secondary.unit:", dict(dm_sec_units))
print("  secondary.status:", dict(dm_sec_statuses))
print("  secondary.operator:", dict(dm_sec_ops))
print("  secondary.meets_limit:", dict(dm_sec_meets))

print("\ncreative_recommendations_json observed values:")
print("  elements:", dict(cr_elements))
print("  null ad_variant_id:", cr_null_ad)

print("\ncomparisons_json observed values:")
print("  statuses:", dict(cmp_statuses))
for st, ks in cmp_keys_by_status.items():
    print(f"  status={st}:")
    for k, cnt in ks.most_common():
        print(f"    {cnt:2d}x {list(k)}")

print("\nevidence_refs_json source_id prefixes:")
print(" ", dict(ev_id_prefixes))
print(f"Unknown source_ids (not in DB/CSVs/briefs): {len(ev_unknown_ids)}")
for x in ev_unknown_ids[:15]:
    print(" ", x)

# Print full sample_output for case_01, case_24, case_32, case_33, case_34, case_636, case_637
print("\n=== 2. SELECTED WORKED SAMPLE MEDIA PATHS ===")
for aid in ["ad_13", "ad_12", "ad_85", "ad_87", "ad_100", "ad_101"]:
    if aid in ads:
        a = ads[aid]
        print(f"  {aid} ({a['brand']}, {a['ad_source']}): media={a['media_path']!r} | copy={(a['ad_copy'] or '')[:80]!r}")
# Find peer ads for campaign_19 (Flipkart -> Meesho)
print("  Peer ads for campaign_19:")
for a in ads.values():
    if a["campaign_id"] == "campaign_19" and a["ad_source"] == "peer":
        print(f"    {a['ad_id']} ({a['brand']}): media={a['media_path']!r} | copy={a['ad_copy']!r} | cta={a['cta']!r}")
# Find ads for campaign_22 (CHAGEE) and campaign_16 (Amul)
print("  Ads for campaign_22 (CHAGEE):")
for a in ads.values():
    if a["campaign_id"] == "campaign_22":
        print(f"    {a['ad_id']} ({a['brand']}): media={a['media_path']!r}")
print("  Ads for campaign_16 (Amul):")
for a in ads.values():
    if a["campaign_id"] == "campaign_16":
        print(f"    {a['ad_id']} ({a['brand']}): media={a['media_path']!r} | copy={(a['ad_copy'] or '')[:70]!r}")
