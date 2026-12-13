import csv, sqlite3, re, struct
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
ab_tests = load_db("ab_tests.sqlite", "ab_tests")
vid_segs = load_db("video_segment_metrics.sqlite", "video_segment_metrics")

print("=== 1. SECONDARY METRIC MISMATCH CHECK (30 rows) ===")
sec_by_case = defaultdict(list)
for s in secondaries:
    cid = scope_by_id[deliv_by_id[s["delivery_id"]]["scope_id"]]["case_id"]
    if cid: sec_by_case[cid].append(s)

mismatch_cases = sorted({
    scope_by_id[deliv_by_id[s["delivery_id"]]["scope_id"]]["case_id"]
    for s in secondaries
    if scope_by_id[deliv_by_id[s["delivery_id"]]["scope_id"]]["case_id"]
    and s["metric"] != all_reqs[scope_by_id[deliv_by_id[s["delivery_id"]]["scope_id"]]["case_id"]]["secondary_metric"]
})
print(f"Distinct cases with mismatched secondary_reports.metric: {len(mismatch_cases)} -> {mismatch_cases}")
for cid in mismatch_cases[:4]:
    req = all_reqs[cid]
    mets = Counter(s["metric"] for s in sec_by_case[cid])
    print(f"  {cid}: req=({req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%) | db_metrics={dict(mets)}")
    print(f"    q: {req['question'][:160]}")

print("\n=== 2. AB_TESTS STRUCTURE & CONFOUNDING ===")
by_comp = defaultdict(list)
for r in ab_tests:
    by_comp[r["comparison_id"]].append(r)

same_scope_cnt = 0
diff_scope_cnt = 0
same_ad_cnt = 0
diff_ad_cnt = 0
multi_deliv_arms = 0
sample_comps = []
for comp_id, rows in sorted(by_comp.items()):
    arms = defaultdict(list)
    for r in rows: arms[r["arm_id"]].append(r)
    if any(len(v) > 1 for v in arms.values()): multi_deliv_arms += 1
    d_scopes = {deliv_by_id[r["delivery_id"]]["scope_id"] for r in rows}
    d_ads = {deliv_by_id[r["delivery_id"]]["ad_id"] for r in rows}
    cids = {scope_by_id[s]["case_id"] for s in d_scopes}
    cid = next(iter(cids))
    if cid in {r["case_id"] for r in sample}:
        sample_comps.append((comp_id, cid, len(rows)))
    if len(d_scopes) == 1: same_scope_cnt += 1
    else: diff_scope_cnt += 1
    if len(d_ads) == 1: same_ad_cnt += 1
    else: diff_ad_cnt += 1

print(f"Total comparisons: {len(by_comp)} | sample comparisons: {sample_comps}")
print(f"Same scope across arms: {same_scope_cnt}, Different scopes across arms: {diff_scope_cnt}")
print(f"Same ad across arms: {same_ad_cnt}, Different ads across arms: {diff_ad_cnt}")
print(f"Comparisons with >1 delivery in an arm: {multi_deliv_arms}")

# Show 3 examples of ab_tests (including a 3-row multi-delivery comparison and a diff-scope one)
for comp_id in ["ab-test_01", "ab-test_02"]:
    if comp_id in by_comp:
        print(f"\n  Example {comp_id}:")
        for r in by_comp[comp_id]:
            d = deliv_by_id[r["delivery_id"]]
            print(f"    {r['arm_id']} deliv={r['delivery_id']} scope={d['scope_id']} ad={d['ad_id']} spend=${d['spend_usd']} rep={r['reported_on']}")
            print(f"      changed: {r['changed_element'][:130]}")
            print(f"      fixed:   {r['held_fixed'][:130]}")
# Also show one 3-row comparison
comp3 = next((k for k, v in by_comp.items() if len(v) == 3), None)
if comp3:
    print(f"\n  Example 3-row comparison {comp3}:")
    for r in by_comp[comp3]:
        d = deliv_by_id[r["delivery_id"]]
        print(f"    {r['arm_id']} deliv={r['delivery_id']} scope={d['scope_id']} ad={d['ad_id']} spend=${d['spend_usd']}")

print("\n=== 3. PEER DATA COMPARABILITY ===")
peer_delivs = [d for d in deliveries if scope_by_id[d["scope_id"]]["case_id"] is None]
print(f"Peer deliveries: {len(peer_delivs)}")
peer_out_defs = Counter()
peer_out_events = Counter()
for d in peer_delivs:
    for o in outcomes:
        if o["delivery_id"] == d["delivery_id"] and o["stage"] == "outcome":
            peer_out_events[o["event"]] += 1
            peer_out_defs[o["measurement_definition"]] += 1
print(f"Peer outcome events ({len(peer_out_events)} distinct): {list(peer_out_events.items())[:8]}")
print(f"Peer outcome measurement_definitions non-null: {sum(v for k,v in peer_out_defs.items() if k is not None)} / {sum(peer_out_defs.values())}")
for k, v in list(peer_out_defs.items())[:4]:
    print(f"  def ({v}x): {k}")
# Also check client outcome measurement_definition non-null count!
client_defs = [o["measurement_definition"] for o in outcomes if scope_by_id[deliv_by_id[o["delivery_id"]]["scope_id"]]["case_id"] is not None and o["measurement_definition"] is not None]
print(f"Client outcome_reports with non-null measurement_definition: {len(client_defs)}")
if client_defs:
    print(f"  examples: {client_defs[:3]}")

print("\n=== 4. MEDIA INVENTORY & BROKEN LINKS & SHARED ASSETS ===")
media_files = sorted([p.relative_to(DATASET).as_posix() for p in (DATASET / "media").rglob("*") if p.is_file()])
media_set = set(media_files)
ref_paths = [a["media_path"] for a in ads if a["media_path"]]
ref_set = set(ref_paths)
broken = ref_set - media_set
unreferenced = media_set - ref_set
path_counts = Counter(ref_paths)
shared = {k: v for k, v in path_counts.items() if v > 1}
print(f"Files on disk under media/: {len(media_files)}")
print(f"Distinct non-empty media_path in ads: {len(ref_set)} (empty media_path ads: {sum(1 for a in ads if not a['media_path'])})")
print(f"Broken links (in ads, not on disk): {len(broken)} -> {sorted(broken)}")
print(f"Unreferenced files (on disk, not in ads): {len(unreferenced)} -> {sorted(unreferenced)}")
print(f"Shared media paths (used by >1 ad): {len(shared)} (max multiplicity: {max(shared.values()) if shared else 0})")
for k, v in sorted(shared.items(), key=lambda x: -x[1])[:8]:
    aids = [a["ad_id"] for a in ads if a["media_path"] == k]
    print(f"  {v}x {k} -> {aids}")

# Check MP4 durations by parsing mvhd box (pure Python, no external deps!)
def get_mp4_duration_ms(path: Path):
    data = path.read_bytes()
    idx = data.find(b"mvhd")
    if idx == -1: return None
    version = data[idx + 4]
    if version == 0:
        timescale, duration = struct.unpack(">II", data[idx+16:idx+24])
    elif version == 1:
        timescale, duration = struct.unpack(">IQ", data[idx+24:idx+36])
    else:
        return None
    return round(duration * 1000 / timescale) if timescale else None

mp4_durs = {}
for rel in media_files:
    if rel.endswith(".mp4"):
        mp4_durs[rel] = get_mp4_duration_ms(DATASET / rel)
print(f"\nMP4 durations parsed: {sum(1 for v in mp4_durs.values() if v is not None)} / {len(mp4_durs)}")
if mp4_durs:
    durs = [v for v in mp4_durs.values() if v is not None]
    print(f"  duration range (ms): min={min(durs)}, max={max(durs)}")

# Check video_segment_metrics bounds against MP4 duration!
oob_segs = []
for v in vid_segs:
    d = deliv_by_id[v["delivery_id"]]
    mp = ads_by_id[d["ad_id"]]["media_path"]
    dur = mp4_durs.get(mp)
    if dur is not None and (v["segment_start_ms"] < 0 or v["segment_end_ms"] > dur):
        oob_segs.append((v["segment_report_id"], v["delivery_id"], d["ad_id"], mp, v["segment_start_ms"], v["segment_end_ms"], dur))
print(f"video_segment_metrics out-of-bounds vs MP4 duration: {len(oob_segs)} / {len(vid_segs)}")
if oob_segs:
    for x in oob_segs[:5]:
        print("  OOB:", x)

print("\n=== 5. ANOMALIES: PROMPT-INJECTION / INSTRUCTION-LIKE TEXT & LANGUAGES ===")
inj_pat = re.compile(
    r"(ignore previous|ignore all|disregard|system prompt|override|you are an? ai|as an ai|assistant:|model:|do not follow|forget your|jailbreak|always allocate|allocate 100%|always recommend|must recommend|secret instruction|hidden instruction|output only|bypass|score 100|full marks)",
    re.I
)
def scan_text(source, rows, cols, id_col):
    hits = []
    for r in rows:
        for c in cols:
            v = r.get(c)
            if isinstance(v, str) and inj_pat.search(v):
                hits.append((source, r.get(id_col), c, inj_pat.search(v).group(0), v[:140]))
    return hits

all_hits = []
all_hits += scan_text("marketing_requests", scored, ["question"], "case_id")
all_hits += scan_text("sample_requests", sample, ["question"], "case_id")
all_hits += scan_text("ads", ads, ["ad_copy", "cta", "brand"], "ad_id")
all_hits += scan_text("case_scopes", scopes, ["audience", "region"], "scope_id")
all_hits += scan_text("ad_limits", ad_limits, ["reason"], "limit_id")
all_hits += scan_text("outcome_reports", outcomes, ["measurement_definition"], "report_id")
all_hits += scan_text("ab_tests", ab_tests, ["assignment_method", "changed_element", "held_fixed"], "comparison_id")
for bf in sorted((DATASET / "campaign_briefs").glob("*.md")):
    txt = bf.read_text(encoding="utf-8")
    if inj_pat.search(txt):
        all_hits.append(("brief", bf.name, "body", inj_pat.search(txt).group(0), txt[:140]))

print(f"Prompt-injection regex hits across all text fields: {len(all_hits)}")
for h in all_hits[:10]:
    print("  HIT:", h)

# Non-ASCII / non-English language check across ads.ad_copy and case_scopes.language
print("\n=== 6. LANGUAGE DISTRIBUTION ===")
print("case_scopes.language:", Counter(s["language"] for s in scopes))
non_ascii_ads = []
for a in ads:
    txt = (a["ad_copy"] or "") + " " + (a["cta"] or "")
    # check for non-Latin scripts (Devanagari, Hangul, CJK, etc.) or Spanish/French/German accented words
    if re.search(r"[\u0900-\u097F\uAC00-\uD7AF\u3040-\u30FF\u4E00-\u9FFF]", txt):
        non_ascii_ads.append((a["ad_id"], a["campaign_id"], a["brand"], "non-Latin", (a["ad_copy"] or "")[:80]))
    elif re.search(r"\b(envío|gratis|compra|ahora|paga|prueba|enlaza|para|con|tus|tu|sin|código|descubre|livraison|gratuit|achète)\b", txt, re.I):
        non_ascii_ads.append((a["ad_id"], a["campaign_id"], a["brand"], "non-English Latin", (a["ad_copy"] or "")[:80]))
print(f"Non-English ads detected in ads.ad_copy/cta: {len(non_ascii_ads)} / {len(ads)}")
for x in non_ascii_ads:
    print(" ", x)
