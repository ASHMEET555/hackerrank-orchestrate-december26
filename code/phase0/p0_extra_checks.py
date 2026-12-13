import csv, json, sqlite3
from pathlib import Path
from collections import Counter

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

sample_out = load_csv("sample_output.csv")
ads = load_db("ads.sqlite", "ads")
scopes = load_db("case_scopes.sqlite", "case_scopes")
ad_limits = load_db("ad_limits.sqlite", "ad_limits")
scored = load_csv("marketing_requests.csv")
sample = load_csv("sample_marketing_requests.csv")

# 1. Nested keys in decision_metrics_json
pk = Counter()
sk = Counter()
for row in sample_out:
    for dm in json.loads(row["decision_metrics_json"]):
        pk[tuple(sorted(dm["primary"].keys()))] += 1
        sk[tuple(sorted(dm["secondary"].keys()))] += 1
print("decision_metrics.primary key sets:", dict(pk))
print("decision_metrics.secondary key sets:", dict(sk))

# 2. Exact IDs for missing/empty fields in ads and case_scopes
print("\nads.ad_copy IS NULL:", [a["ad_id"] for a in ads if a["ad_copy"] is None])
print("ads.cta IS NULL:", [a["ad_id"] for a in ads if a["cta"] is None])
print("ads.media_path == '':", [a["ad_id"] for a in ads if a["media_path"] == ""])
print("case_scopes.language IS NULL:", [(s["scope_id"], s["case_id"], s["region"]) for s in scopes if s["language"] is None])

# 3. Where are signed contribution terms & reservation price for incentive_cost_usd cases (e.g. case_59)?
s59 = {s["scope_id"] for s in scopes if s["case_id"] == "case_59"}
print("\ncase_59 ad_limits:")
for l in ad_limits:
    if l["scope_id"] in s59:
        print(" ", dict(l))

# 4. Check all 37 sample_output rationale lengths & creative_recommendations_json details
print("\nAll 7 creative_recommendations_json entries in sample_output:")
for row in sample_out:
    crs = json.loads(row["creative_recommendations_json"])
    if crs:
        print(f"  {row['case_id']}: {crs}")

# 5. Check all 9 comparisons_json entries in sample_output
print("\nAll 9 comparisons_json entries in sample_output:")
for row in sample_out:
    cms = json.loads(row["comparisons_json"])
    if cms:
        for cm in cms:
            print(f"  {row['case_id']} ({cm['status']}): {cm}")

# 6. Check net_value cases without outcome_value_usd in scored
nv_no_ov = [r for r in scored if r["objective"] == "net_value" and not r["outcome_value_usd"]]
print(f"\nScored net_value cases total={sum(1 for r in scored if r['objective']=='net_value')}, without outcome_value_usd={len(nv_no_ov)}")
print("  of those, with incentive_cost_usd:", sum(1 for r in nv_no_ov if r["incentive_cost_usd"]))
print("  of those, without either:", [(r["case_id"], r["campaign_id"], r["question"][:90]) for r in nv_no_ov if not r["incentive_cost_usd"]][:5])
