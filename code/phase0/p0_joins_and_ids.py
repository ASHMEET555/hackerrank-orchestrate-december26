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
sample_out = load_csv("sample_output.csv")
scopes = load_db("case_scopes.sqlite", "case_scopes")
ad_limits = load_db("ad_limits.sqlite", "ad_limits")
ads = load_db("ads.sqlite", "ads")
deliveries = load_db("delivery_report.sqlite", "delivery_report")
outcomes = load_db("outcome_reports.sqlite", "outcome_reports")
secondaries = load_db("secondary_reports.sqlite", "secondary_reports")
ab_tests = load_db("ab_tests.sqlite", "ab_tests")
vid_segs = load_db("video_segment_metrics.sqlite", "video_segment_metrics")

scored_ids = {r["case_id"] for r in scored}
sample_ids = {r["case_id"] for r in sample}
sample_out_ids = {r["case_id"] for r in sample_out}
all_req_ids = scored_ids | sample_ids

print("=== CASE ID COVERAGE ===")
print(f"scored: {len(scored)} rows, {len(scored_ids)} unique")
print(f"sample: {len(sample)} rows, {len(sample_ids)} unique")
print(f"sample_output: {len(sample_out)} rows, {len(sample_out_ids)} unique")
print(f"overlap scored & sample: {scored_ids & sample_ids}")
print(f"sample_req - sample_out: {sample_ids - sample_out_ids}")
print(f"sample_out - sample_req: {sample_out_ids - sample_ids}")
print(f"sample_req order == sample_out order: {[r['case_id'] for r in sample] == [r['case_id'] for r in sample_out]}")

# Campaign IDs
scored_camps = Counter(r["campaign_id"] for r in scored)
sample_camps = Counter(r["campaign_id"] for r in sample)
ads_camps = Counter(r["campaign_id"] for r in ads)
print("\n=== CAMPAIGN ID COVERAGE ===")
print(f"scored campaigns: {len(scored_camps)} | sample campaigns: {len(sample_camps)} | ads campaigns: {len(ads_camps)}")
print(f"diff scored vs sample: {set(scored_camps) ^ set(sample_camps)}")
print(f"diff scored vs ads: {set(scored_camps) ^ set(ads_camps)}")

# Briefs -> campaign_id mapping
brief_files = sorted((DATASET / "campaign_briefs").glob("*.md"))
print(f"brief files: {len(brief_files)}")
brief_camp_ids = {}
for bf in brief_files:
    txt = bf.read_text(encoding="utf-8")
    first_lines = [l.strip() for l in txt.splitlines() if l.strip()][:5]
    # find campaign_XX
    import re
    m = re.search(r"campaign_\d+", txt)
    cid = m.group(0) if m else None
    brief_camp_ids[bf.name] = cid
print(f"briefs with campaign_id found: {sum(1 for v in brief_camp_ids.values() if v)} / {len(brief_files)}")
print(f"missing campaign_id in briefs: {[k for k,v in brief_camp_ids.items() if not v]}")
print(f"diff brief campaign_ids vs scored: {set(brief_camp_ids.values()) ^ set(scored_camps)}")

# Scopes
scope_by_id = {r["scope_id"]: r for r in scopes}
scopes_by_case = defaultdict(list)
null_case_scopes = []
for s in scopes:
    if s["case_id"] is None:
        null_case_scopes.append(s)
    else:
        scopes_by_case[s["case_id"]].append(s)

print("\n=== CASE_SCOPES ===")
print(f"total scopes: {len(scopes)}, unique scope_id: {len(scope_by_id)}")
print(f"scopes with case_id=NULL: {len(null_case_scopes)}")
print(f"  of those, eligible values: {Counter(s['eligible'] for s in null_case_scopes)}")
print(f"  of those, max_spend_usd non-null: {sum(1 for s in null_case_scopes if s['max_spend_usd'] is not None)}")
non_null_case_scopes = [s for s in scopes if s["case_id"] is not None]
print(f"scopes with case_id!=NULL: {len(non_null_case_scopes)}")
print(f"  eligible values: {Counter(s['eligible'] for s in non_null_case_scopes)}")
print(f"  max_spend_usd non-null: {sum(1 for s in non_null_case_scopes if s['max_spend_usd'] is not None)}")
print(f"  unmatched scope.case_id not in all_req_ids: {set(scopes_by_case) - all_req_ids}")
print(f"  scored cases with 0 scopes: {scored_ids - set(scopes_by_case)}")
print(f"  sample cases with 0 scopes: {sample_ids - set(scopes_by_case)}")
print(f"  scored scopes per case dist: {Counter(len(scopes_by_case[c]) for c in scored_ids)}")
print(f"  sample scopes per case dist: {Counter(len(scopes_by_case[c]) for c in sample_ids)}")

# Deliveries
deliv_by_id = {r["delivery_id"]: r for r in deliveries}
delivs_by_scope = defaultdict(list)
delivs_by_ad = defaultdict(list)
for d in deliveries:
    delivs_by_scope[d["scope_id"]].append(d)
    delivs_by_ad[d["ad_id"]].append(d)

ads_by_id = {r["ad_id"]: r for r in ads}
print("\n=== DELIVERY_REPORT JOINS ===")
print(f"total deliveries: {len(deliveries)}, unique delivery_id: {len(deliv_by_id)}")
print(f"delivery.scope_id not in case_scopes: {set(delivs_by_scope) - set(scope_by_id)}")
scopes_no_deliv = set(scope_by_id) - set(delivs_by_scope)
print(f"case_scopes with 0 deliveries: {len(scopes_no_deliv)} -> {sorted(scopes_no_deliv)}")
for sid in sorted(scopes_no_deliv):
    print("  no-deliv scope:", scope_by_id[sid])
print(f"delivery.ad_id not in ads: {set(delivs_by_ad) - set(ads_by_id)}")
print(f"ads with 0 deliveries: {set(ads_by_id) - set(delivs_by_ad)}")
print(f"deliveries per scope dist: {Counter(len(delivs_by_scope[s]) for s in scope_by_id)}")

# Check ad_source vs scope.case_id (client vs peer!)
combo_src_case = Counter()
for d in deliveries:
    s = scope_by_id[d["scope_id"]]
    a = ads_by_id[d["ad_id"]]
    combo_src_case[(a["ad_source"], s["case_id"] is None, s["eligible"])] += 1
print(f"delivery (ad_source, scope.case_id is None, scope.eligible): {dict(combo_src_case)}")

# Check if any client scope has peer ad or peer scope has campaign ad, and check campaign_id match
camp_mismatch = []
for d in deliveries:
    s = scope_by_id[d["scope_id"]]
    a = ads_by_id[d["ad_id"]]
    if s["case_id"] is not None:
        req = next((r for r in scored + sample if r["case_id"] == s["case_id"]), None)
        if req and req["campaign_id"] != a["campaign_id"]:
            camp_mismatch.append((d["delivery_id"], s["case_id"], req["campaign_id"], a["ad_id"], a["campaign_id"], a["ad_source"]))
print(f"delivery campaign_id mismatch between request and ad: {len(camp_mismatch)}")
if camp_mismatch:
    print("  examples:", camp_mismatch[:5])

# Check peer ads: how do peer ads link to campaigns / cases?
peer_ads = [a for a in ads if a["ad_source"] != "campaign"]
print(f"\n=== PEER ADS ({len(peer_ads)}) ===")
print(f"ad_source counts in ads: {Counter(a['ad_source'] for a in ads)}")
print(f"peer ads campaign_ids: {len(set(a['campaign_id'] for a in peer_ads))} distinct campaigns")
print(f"peer ads brands: {Counter(a['brand'] for a in peer_ads)}")

# Ad limits
limits_by_scope_ad = defaultdict(list)
for l in ad_limits:
    limits_by_scope_ad[(l["scope_id"], l["ad_id"])].append(l)
print("\n=== AD_LIMITS JOINS ===")
print(f"total ad_limits: {len(ad_limits)}")
print(f"ad_limits.scope_id not in case_scopes: {set(l['scope_id'] for l in ad_limits) - set(scope_by_id)}")
print(f"ad_limits.ad_id not in ads: {set(l['ad_id'] for l in ad_limits) - set(ads_by_id)}")
print(f"multiplicity of (scope_id, ad_id) in ad_limits: {Counter(len(v) for v in limits_by_scope_ad.values())}")
# Check if ad_limits exist for peer scopes or peer ads
lim_src = Counter((ads_by_id[l["ad_id"]]["ad_source"], scope_by_id[l["scope_id"]]["case_id"] is None) for l in ad_limits)
print(f"ad_limits (ad_source, scope.case_id is None): {dict(lim_src)}")
# Check if (scope_id, ad_id) in ad_limits has a delivery
deliv_scope_ads = {(d["scope_id"], d["ad_id"]) for d in deliveries}
lim_no_deliv = [k for k in limits_by_scope_ad if k not in deliv_scope_ads]
print(f"ad_limits (scope_id, ad_id) with NO delivery: {len(lim_no_deliv)}")
if lim_no_deliv:
    print("  examples:", lim_no_deliv[:5])

# Outcome reports
out_by_deliv = defaultdict(list)
for o in outcomes:
    out_by_deliv[o["delivery_id"]].append(o)
print("\n=== OUTCOME_REPORTS JOINS ===")
print(f"total outcome_reports: {len(outcomes)}")
print(f"outcome.delivery_id not in delivery_report: {set(out_by_deliv) - set(deliv_by_id)}")
print(f"deliveries with 0 outcome_reports: {len(set(deliv_by_id) - set(out_by_deliv))}")
print(f"outcome rows per delivery dist: {Counter(len(v) for v in out_by_deliv.values())}")
print(f"outcome stage counts: {Counter(o['stage'] for o in outcomes)}")
# Check multiplicity of (delivery_id, event)
out_by_deliv_ev = defaultdict(list)
for o in outcomes:
    out_by_deliv_ev[(o["delivery_id"], o["event"])].append(o)
print(f"multiplicity of (delivery_id, event) in outcome_reports: {Counter(len(v) for v in out_by_deliv_ev.values())}")
# Check multiplicity of (delivery_id, stage)
out_by_deliv_st = defaultdict(list)
for o in outcomes:
    out_by_deliv_st[(o["delivery_id"], o["stage"])].append(o)
print(f"multiplicity of (delivery_id, stage) in outcome_reports: {Counter(len(v) for v in out_by_deliv_st.values())}")

# Secondary reports
sec_by_deliv = defaultdict(list)
for s in secondaries:
    sec_by_deliv[s["delivery_id"]].append(s)
print("\n=== SECONDARY_REPORTS JOINS ===")
print(f"total secondary_reports: {len(secondaries)}")
print(f"secondary.delivery_id not in delivery_report: {set(sec_by_deliv) - set(deliv_by_id)}")
no_sec = set(deliv_by_id) - set(sec_by_deliv)
print(f"deliveries with 0 secondary_reports: {len(no_sec)}")
# Check which deliveries have 0 secondary reports (peer vs client!)
no_sec_src = Counter((ads_by_id[deliv_by_id[d]["ad_id"]]["ad_source"], scope_by_id[deliv_by_id[d]["scope_id"]]["case_id"] is None) for d in no_sec)
print(f"  of those, (ad_source, peer_scope): {dict(no_sec_src)}")
print(f"secondary rows per delivery dist: {Counter(len(sec_by_deliv[d]) for d in deliv_by_id)}")
sec_by_deliv_m = defaultdict(list)
for s in secondaries:
    sec_by_deliv_m[(s["delivery_id"], s["metric"])].append(s)
print(f"multiplicity of (delivery_id, metric) in secondary_reports: {Counter(len(v) for v in sec_by_deliv_m.values())}")

# AB tests
ab_by_comp = defaultdict(list)
ab_by_deliv = defaultdict(list)
for a in ab_tests:
    ab_by_comp[a["comparison_id"]].append(a)
    ab_by_deliv[a["delivery_id"]].append(a)
print("\n=== AB_TESTS JOINS ===")
print(f"total ab_tests rows: {len(ab_tests)}, unique comparison_id: {len(ab_by_comp)}")
print(f"ab_tests.delivery_id not in delivery_report: {set(ab_by_deliv) - set(deliv_by_id)}")
print(f"multiplicity of delivery_id in ab_tests: {Counter(len(v) for v in ab_by_deliv.values())}")
print(f"rows per comparison_id dist: {Counter(len(v) for v in ab_by_comp.values())}")
arms_per_comp = Counter(len({r["arm_id"] for r in v}) for v in ab_by_comp.values())
print(f"distinct arms per comparison_id: {dict(arms_per_comp)}")
# Check if a comparison spans multiple cases or peer scopes
comp_cases = {}
for cid, rows in ab_by_comp.items():
    cs = {scope_by_id[deliv_by_id[r["delivery_id"]]["scope_id"]]["case_id"] for r in rows}
    comp_cases[cid] = cs
print(f"distinct case_ids per comparison_id: {Counter(len(v) for v in comp_cases.values())}")
print(f"comparisons involving NULL case_id (peer): {sum(1 for v in comp_cases.values() if None in v)}")

# Video segment metrics
vseg_by_deliv = defaultdict(list)
for v in vid_segs:
    vseg_by_deliv[v["delivery_id"]].append(v)
print("\n=== VIDEO_SEGMENT_METRICS JOINS ===")
print(f"total video_segment_metrics: {len(vid_segs)}, distinct delivery_id: {len(vseg_by_deliv)}")
print(f"vseg.delivery_id not in delivery_report: {set(vseg_by_deliv) - set(deliv_by_id)}")
print(f"segments per delivery dist: {Counter(len(v) for v in vseg_by_deliv.values())}")
# Check if all vseg deliveries are video ads
vseg_media_ext = Counter(Path(ads_by_id[deliv_by_id[d]["ad_id"]]["media_path"]).suffix for d in vseg_by_deliv)
print(f"vseg delivery ad media ext: {dict(vseg_media_ext)}")

# Case-level coverage for scored vs sample
print("\n=== CASE-LEVEL EVIDENCE COVERAGE (SCORED vs SAMPLE) ===")
for label, reqs in [("SCORED (500)", scored), ("SAMPLE (37)", sample)]:
    has_scope = has_elig_scope = has_deliv = has_out = has_sec = has_lim = has_ab = has_vseg = has_peer_camp = 0
    zero_deliv_cases = []
    zero_elig_cases = []
    for r in reqs:
        cid = r["case_id"]
        c_scopes = scopes_by_case[cid]
        if c_scopes: has_scope += 1
        elig_scopes = [s for s in c_scopes if s["eligible"] == 1]
        if elig_scopes: has_elig_scope += 1
        else: zero_elig_cases.append(cid)
        c_delivs = [d for s in c_scopes for d in delivs_by_scope[s["scope_id"]]]
        if c_delivs: has_deliv += 1
        else: zero_deliv_cases.append(cid)
        c_dids = {d["delivery_id"] for d in c_delivs}
        if any(did in out_by_deliv for did in c_dids): has_out += 1
        if any(did in sec_by_deliv for did in c_dids): has_sec += 1
        if any(any(l["scope_id"] == s["scope_id"] for l in ad_limits) for s in c_scopes): has_lim += 1
        if any(did in ab_by_deliv for did in c_dids): has_ab += 1
        if any(did in vseg_by_deliv for did in c_dids): has_vseg += 1
        if any(a["campaign_id"] == r["campaign_id"] and a["ad_source"] != "campaign" for a in ads): has_peer_camp += 1
    print(f"{label}:")
    print(f"  has_scope={has_scope}, has_elig_scope={has_elig_scope}, has_deliv={has_deliv}, has_out={has_out}, has_sec={has_sec}")
    print(f"  has_ad_limit={has_lim}, has_ab_test={has_ab}, has_vseg={has_vseg}, has_peer_for_campaign={has_peer_camp}")
    print(f"  zero_deliv_cases={zero_deliv_cases}, zero_elig_cases={zero_elig_cases}")
