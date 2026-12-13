import csv, json, sqlite3
from pathlib import Path
from collections import defaultdict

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
sample_out = {r["case_id"]: r for r in load_csv("sample_output.csv")}
scopes = load_db("case_scopes.sqlite", "case_scopes")
ad_limits = load_db("ad_limits.sqlite", "ad_limits")
ads = {a["ad_id"]: a for a in load_db("ads.sqlite", "ads")}
deliveries = load_db("delivery_report.sqlite", "delivery_report")
outcomes = load_db("outcome_reports.sqlite", "outcome_reports")
secondaries = load_db("secondary_reports.sqlite", "secondary_reports")
ab_tests = load_db("ab_tests.sqlite", "ab_tests")
vid_segs = load_db("video_segment_metrics.sqlite", "video_segment_metrics")

# Index by case_id / delivery_id
scopes_by_case = defaultdict(list)
for s in scopes:
    if s["case_id"]: scopes_by_case[s["case_id"]].append(s)
delivs_by_scope = defaultdict(list)
for d in deliveries: delivs_by_scope[d["scope_id"]].append(d)
out_by_deliv = defaultdict(list)
for o in outcomes: out_by_deliv[o["delivery_id"]].append(o)
sec_by_deliv = defaultdict(list)
for s in secondaries: sec_by_deliv[s["delivery_id"]].append(s)
lim_by_scope = defaultdict(list)
for l in ad_limits: lim_by_scope[l["scope_id"]].append(l)
ab_by_deliv = defaultdict(list)
for a in ab_tests: ab_by_deliv[a["delivery_id"]].append(a)
vseg_by_deliv = defaultdict(list)
for v in vid_segs: vseg_by_deliv[v["delivery_id"]].append(v)

print("=== ARITHMETIC CHECK ACROSS ALL 37 SAMPLE OUTPUTS ===")
arith_diffs = []
unsupported_refs = []
for cid, out in sample_out.items():
    req = sample_req[cid]
    asof = req["as_of"]
    dms = json.loads(out["decision_metrics_json"])
    c_scopes = {s["scope_id"]: s for s in scopes_by_case[cid]}
    for dm in dms:
        aid = dm["ad_variant_id"]
        sid = dm["scope"]["scope_id"]
        # find matching deliveries for (sid, aid)
        ds = [d for d in delivs_by_scope[sid] if d["ad_id"] == aid]
        if not ds:
            arith_diffs.append((cid, aid, sid, "NO_DELIVERY"))
            continue
        spend = sum(d["spend_usd"] for d in ds)
        # latest outcome <= asof for stage='outcome'
        tot_out = 0
        out_ok = True
        for d in ds:
            os_le = [o for o in out_by_deliv[d["delivery_id"]] if o["stage"] == "outcome" and o["reported_on"] <= asof]
            if not os_le:
                out_ok = False
                continue
            latest = max(os_le, key=lambda x: x["reported_on"])
            if latest["count"] is None:
                out_ok = False
            else:
                tot_out += latest["count"]
        # Check primary value
        pname = dm["primary"]["name"]
        pval = dm["primary"]["value"]
        if out_ok and pval is not None:
            if pname == "cost_per_outcome" and tot_out > 0:
                calc = round(spend / tot_out, 2)
                if abs(calc - float(pval)) > 0.02:
                    arith_diffs.append((cid, aid, sid, f"primary cpo calc={calc} vs out={pval} (spend={spend}, out={tot_out})"))
            elif pname == "max_confirmed_outcomes":
                if abs(tot_out - float(pval)) > 1e-6:
                    arith_diffs.append((cid, aid, sid, f"primary max_out calc={tot_out} vs out={pval}"))
            elif pname == "net_value":
                ov = float(req["outcome_value_usd"])
                calc = round(tot_out * ov - spend, 2)
                if abs(calc - float(pval)) > 0.02:
                    arith_diffs.append((cid, aid, sid, f"primary net_val calc={calc} vs out={pval} (ov={ov}, out={tot_out}, spend={spend})"))
        # Check secondary value
        sval = dm["secondary"]["value"]
        sst = dm["secondary"]["status"]
        # latest secondary <= asof
        sec_num = 0
        sec_den = 0
        sec_pending = False
        for d in ds:
            ss_le = [s for s in sec_by_deliv[d["delivery_id"]] if s["metric"] == req["secondary_metric"] and s["reported_on"] <= asof]
            if not ss_le:
                sec_pending = True
                continue
            latest = max(ss_le, key=lambda x: x["reported_on"])
            if latest["numerator"] is None:
                sec_pending = True
            else:
                sec_num += latest["numerator"]
                sec_den += latest["denominator"]
        if sec_pending:
            if sst != "pending" or sval is not None:
                arith_diffs.append((cid, aid, sid, f"sec pending mismatch: out=({sst}, {sval})"))
        else:
            calc_pct = round(100.0 * sec_num / sec_den, 2) if sec_den > 0 else None
            if sval is None or abs(calc_pct - float(sval)) > 0.05:
                arith_diffs.append((cid, aid, sid, f"sec pct calc={calc_pct} vs out={sval} ({sec_num}/{sec_den})"))
            # Check meets_limit
            lim = float(req["secondary_limit_pct"])
            op = req["secondary_operator"]
            exact_pct = 100.0 * sec_num / sec_den
            exp_pass = (exact_pct <= lim + 1e-9) if op == "<=" else (exact_pct >= lim - 1e-9)
            if dm["secondary"]["meets_limit"] != exp_pass:
                arith_diffs.append((cid, aid, sid, f"meets_limit calc={exp_pass} vs out={dm['secondary']['meets_limit']} ({exact_pct:.4f} {op} {lim})"))

print(f"Total arithmetic/status discrepancies across 270 decision_metrics items in 37 samples: {len(arith_diffs)}")
for d in arith_diffs[:15]:
    print(" ", d)

# Check if any sample_output evidence_refs_json cites a post-cutoff report!
post_cutoff_cited = []
out_by_id = {o["report_id"]: o for o in outcomes}
sec_by_id = {s["report_id"]: s for s in secondaries}
lim_by_id = {l["limit_id"]: l for l in ad_limits}
for cid, out in sample_out.items():
    asof = sample_req[cid]["as_of"]
    for ev in json.loads(out["evidence_refs_json"]):
        sid = ev["source_id"]
        if sid in out_by_id and out_by_id[sid]["reported_on"] > asof:
            post_cutoff_cited.append((cid, sid, out_by_id[sid]["reported_on"], asof))
        if sid in sec_by_id and sec_by_id[sid]["reported_on"] > asof:
            post_cutoff_cited.append((cid, sid, sec_by_id[sid]["reported_on"], asof))
        if sid in lim_by_id and lim_by_id[sid]["reported_on"] > asof:
            post_cutoff_cited.append((cid, sid, lim_by_id[sid]["reported_on"], asof))
print(f"Sample evidence_refs citing post-cutoff reports: {len(post_cutoff_cited)}")

# Dump full details for 5 walkthrough cases: case_01, case_24, case_32, case_33, case_636, case_637
def dump_case(cid):
    print(f"\n{'='*70}\nWALKTHROUGH: {cid}\n{'='*70}")
    req = sample_req[cid]
    print("REQUEST:", {k: v for k, v in req.items() if v != ""})
    print("\nSCOPES:")
    for s in scopes_by_case[cid]:
        print(" ", dict(s))
        for l in lim_by_scope[s["scope_id"]]:
            print("    LIMIT:", dict(l))
        for d in delivs_by_scope[s["scope_id"]]:
            print("    DELIV:", dict(d))
            for o in out_by_deliv[d["delivery_id"]]:
                print("      OUT:", {k: o[k] for k in ["report_id","event","stage","count","reported_on","settles_on"]})
            for sc in sec_by_deliv[d["delivery_id"]]:
                print("      SEC:", dict(sc))
            for ab in ab_by_deliv[d["delivery_id"]]:
                print("      AB:", {k: ab[k] for k in ["comparison_id","arm_id","reported_on"]})
            for vs in vseg_by_deliv[d["delivery_id"]]:
                print("      VSEG:", dict(vs))
    out = sample_out[cid]
    print("\nWORKED OUTPUT:")
    for k in ["allocations_json","unallocated_budget_usd","decision_metrics_json","creative_recommendations_json","comparisons_json","evidence_refs_json","rationale"]:
        print(f"  {k}: {out[k]}")

for cid in ["case_01", "case_24", "case_32", "case_636", "case_637"]:
    dump_case(cid)
