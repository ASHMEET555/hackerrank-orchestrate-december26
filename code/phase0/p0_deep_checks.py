import csv, sqlite3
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

print("=== 1. AD_LIMITS: reported_on <= as_of < effective_on ===")
future_eff = []
for l in ad_limits:
    cid = scope_by_id[l["scope_id"]]["case_id"]
    asof = all_reqs[cid]["as_of"]
    if l["reported_on"] <= asof < l["effective_on"]:
        future_eff.append((l, cid, asof))
print(f"Count: {len(future_eff)} across {len({c for _,c,_ in future_eff})} cases")
for l, cid, asof in future_eff[:5]:
    print(f"  {l['limit_id']} case={cid} as_of={asof} rep={l['reported_on']} eff={l['effective_on']} max=${l['max_spend_usd']} cap={l['remaining_capacity']} | {l['reason']}")

print("\n=== 2. AD_LIMITS: remaining_capacity IS NOT NULL (18 rows) ===")
rem_cap = [l for l in ad_limits if l["remaining_capacity"] is not None]
for l in rem_cap[:6]:
    cid = scope_by_id[l["scope_id"]]["case_id"]
    print(f"  {l['limit_id']} case={cid} as_of={all_reqs[cid]['as_of']} max=${l['max_spend_usd']} cap={l['remaining_capacity']} | {l['reason']}")

print("\n=== 3. REPEATED QUESTIONS IN SCORED (171 pairs) ===")
by_q = defaultdict(list)
for r in scored:
    by_q[r["question"]].append(r)
dup_qs = {q: rs for q, rs in by_q.items() if len(rs) > 1}
print(f"Distinct duplicated questions: {len(dup_qs)}, multiplicity dist: {Counter(len(v) for v in dup_qs.values())}")
diff_fields = Counter()
for q, rs in dup_qs.items():
    r1, r2 = rs[0], rs[1]
    diffs = tuple(k for k in r1.keys() if k != "case_id" and r1[k] != r2[k])
    diff_fields[diffs] += 1
print("Fields differing between duplicate-question pairs:")
for k, v in diff_fields.most_common():
    print(f"  {k}: {v}")
# Inspect one exact-same-metadata pair to see if scopes/deliveries differ!
same_meta_pairs = [(rs[0]["case_id"], rs[1]["case_id"]) for rs in dup_qs.values() if all(rs[0][k]==rs[1][k] for k in rs[0] if k != "case_id")]
print(f"Pairs identical on ALL request columns except case_id: {len(same_meta_pairs)}")
if same_meta_pairs:
    c1, c2 = same_meta_pairs[0]
    s1 = [s for s in scopes if s["case_id"] == c1]
    s2 = [s for s in scopes if s["case_id"] == c2]
    d1 = [d for d in deliveries if d["scope_id"] in {s["scope_id"] for s in s1}]
    d2 = [d for d in deliveries if d["scope_id"] in {s["scope_id"] for s in s2}]
    print(f"  Example identical-request pair: {c1} vs {c2}")
    print(f"    {c1}: {len(s1)} scopes, {len(d1)} delivs, spends={[d['spend_usd'] for d in d1]}, ads={[d['ad_id'] for d in d1]}")
    print(f"    {c2}: {len(s2)} scopes, {len(d2)} delivs, spends={[d['spend_usd'] for d in d2]}, ads={[d['ad_id'] for d in d2]}")

print("\n=== 4. INCENTIVE_COST_USD & SPECIAL SCORED CASES ===")
inc_cases = [r for r in scored if r["incentive_cost_usd"]]
print(f"incentive_cost_usd cases ({len(inc_cases)}):")
for r in inc_cases[:4]:
    print(f"  {r['case_id']} {r['campaign_id']} obj={r['objective']} ov={r['outcome_value_usd']} ic={r['incentive_cost_usd']} | {r['question']}")

print("\ncase_642 and case_643:")
for cid in ["case_642", "case_643", "case_388", "case_455"]:
    r = all_reqs.get(cid)
    if r:
        print(f"  {cid} {r['campaign_id']} obj={r['objective']} as_of={r['as_of']} bud={r['budget_usd']} | {r['question']}")

print("\n=== 5. EVENT / METRIC MATCHING BETWEEN REQUEST AND REPORTS ===")
# Check outcome_reports.event vs request.success_event
out_match = Counter()
for o in outcomes:
    d = deliv_by_id[o["delivery_id"]]
    cid = scope_by_id[d["scope_id"]]["case_id"]
    if cid is None:
        out_match[("peer", o["stage"], "n/a")] += 1
    else:
        eq = (o["event"] == all_reqs[cid]["success_event"])
        out_match[("client", o["stage"], eq)] += 1
print("outcome_reports (src, stage, event == req.success_event):", dict(out_match))

# Check secondary_reports.metric vs request.secondary_metric
sec_match = Counter()
sec_mismatches = []
for s in secondaries:
    d = deliv_by_id[s["delivery_id"]]
    cid = scope_by_id[d["scope_id"]]["case_id"]
    if cid is None:
        sec_match[("peer", "n/a")] += 1
    else:
        eq = (s["metric"] == all_reqs[cid]["secondary_metric"])
        sec_match[("client", eq)] += 1
        if not eq:
            sec_mismatches.append((cid, s["delivery_id"], s["metric"], all_reqs[cid]["secondary_metric"], all_reqs[cid]["secondary_operator"], all_reqs[cid]["secondary_limit_pct"]))
print("secondary_reports (src, metric == req.secondary_metric):", dict(sec_match))
if sec_mismatches:
    print(f"  mismatched secondary metric examples ({len(sec_mismatches)} total):")
    for m in sec_mismatches[:8]:
        print("   ", m)

print("\n=== 6. CHECK (scope_id, ad_id) MULTIPLICITY IN DELIVERY_REPORT ===")
sa_delivs = defaultdict(list)
for d in deliveries:
    sa_delivs[(d["scope_id"], d["ad_id"])].append(d)
print("deliveries per (scope_id, ad_id):", Counter(len(v) for v in sa_delivs.values()))
for k, v in list(sa_delivs.items()):
    if len(v) > 1:
        print(f"  multi-deliv (scope_id, ad_id)={k}: {[(x['delivery_id'], x['delivery_date'], x['spend_usd']) for x in v]}")
        break
