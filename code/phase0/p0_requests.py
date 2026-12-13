import csv, re, sqlite3
from pathlib import Path
from collections import Counter, defaultdict

DATASET = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\dataset")

def load_csv(name):
    with open(DATASET / name, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

scored = load_csv("marketing_requests.csv")
sample = load_csv("sample_marketing_requests.csv")

print("=== REQUEST FIELD DISTRIBUTIONS ===")
for label, rows in [("SCORED (500)", scored), ("SAMPLE (37)", sample)]:
    print(f"\n--- {label} ---")
    print("objective:", Counter(r["objective"] for r in rows))
    print("secondary_operator:", Counter(r["secondary_operator"] for r in rows))
    print("outcome_value_usd non-empty:", Counter(r["outcome_value_usd"] for r in rows if r["outcome_value_usd"]))
    print("incentive_cost_usd non-empty:", Counter(r["incentive_cost_usd"] for r in rows if r["incentive_cost_usd"]))
    budgets = [float(r["budget_usd"]) for r in rows]
    print(f"budget_usd: min={min(budgets)}, max={max(budgets)}, distinct={len(set(budgets))}")
    lims = [float(r["secondary_limit_pct"]) for r in rows]
    print(f"secondary_limit_pct: min={min(lims)}, max={max(lims)}, distinct={len(set(lims))}")
    print("as_of range:", min(r["as_of"] for r in rows), "..", max(r["as_of"] for r in rows))
    print("decision_deadline range:", min(r["decision_deadline"] for r in rows), "..", max(r["decision_deadline"] for r in rows))

print("\n=== WHAT CHANGES WITHIN THE SAME CAMPAIGN ACROSS REQUESTS? ===")
by_camp = defaultdict(list)
for r in sample:
    by_camp[r["campaign_id"]].append(("sample", r))
for r in scored:
    by_camp[r["campaign_id"]].append(("scored", r))

for cid in sorted(by_camp, key=lambda x: int(x.split("_")[1])):
    items = by_camp[cid]
    n_sam = sum(1 for k,_ in items if k=="sample")
    n_sco = sum(1 for k,_ in items if k=="scored")
    objs = sorted({r["objective"] for _,r in items})
    sevs = sorted({r["success_event"] for _,r in items})
    smet = sorted({r["secondary_metric"] for _,r in items})
    sop = sorted({r["secondary_operator"] for _,r in items})
    slim = sorted({float(r["secondary_limit_pct"]) for _,r in items})
    buds = sorted({float(r["budget_usd"]) for _,r in items})
    ov = sorted({r["outcome_value_usd"] for _,r in items if r["outcome_value_usd"]})
    ic = sorted({r["incentive_cost_usd"] for _,r in items if r["incentive_cost_usd"]})
    print(f"{cid}: sample={n_sam:2d} scored={n_sco:2d} | obj={objs} | sev={sevs} | sec={smet} {sop} {slim} | bud={buds[:4]}{'...' if len(buds)>4 else ''}({len(buds)}) | ov={ov} | ic={ic}")

print("\n=== REPEATED / EXACT-DUPLICATE QUESTIONS ===")
q_scored = Counter(r["question"] for r in scored)
print(f"Scored unique questions: {len(q_scored)} / {len(scored)}")
print("Top repeated questions in scored:")
for q, cnt in q_scored.most_common(15):
    if cnt > 1:
        cids = [r["case_id"] for r in scored if r["question"] == q]
        camps = sorted({r["campaign_id"] for r in scored if r["question"] == q})
        print(f"  cnt={cnt:2d} camps={camps} cases={cids[:5]} | {q[:120]}")

# Near-identical questions (normalized numbers, dates, brands)
def norm_q(q):
    s = re.sub(r"\$\d+(?:\.\d+)?", "$NUM", q)
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "DATE", s)
    s = re.sub(r"\b\d+(?:\.\d+)?%?", "NUM", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

nq_scored = Counter(norm_q(r["question"]) for r in scored)
print(f"\nNormalized (numbers/dates stripped) unique questions in scored: {len(nq_scored)} / {len(scored)}")

# Check overlap of exact questions between sample and scored
overlap_q = set(r["question"] for r in sample) & set(r["question"] for r in scored)
print(f"Exact question overlap between sample and scored: {len(overlap_q)}")

print("\n=== ASK-TYPE TAXONOMY (REGEX PATTERNS ON QUESTION) ===")
patterns = {
    "budget_allocation / rollout": r"\b(allocat|budget|split|fund|spend|block|rollout|dollar|place|live|booking)\b",
    "ab_test / comparison": r"\b(a/b|ab test|test|comparison|arm|experiment|follow-up|compare)\b",
    "creative_inspect_or_edit": r"\b(creative|video|opening|scene|copy|headline|cta|cut|edit|image|frame|timestamp|segment|window|visual|audio|language)\b",
    "new_creative_brief": r"\b(new creative|new ad|brief|make a new|create a new|fresh creative|draft a new|concept)\b",
    "forecast / projection": r"\b(forecast|project|predict|expect|estimate.*outcomes|expected.*orders|how many.*expect|confidence|interval|uncertainty|range|bound)\b",
    "uncertainty / bounds": r"\b(uncertaint|bound|interval|range|low.*high|confidence|margin|best.*worst|sensitivity)\b",
    "test_pricing / fees": r"\b(fee|price|cost.*arm|per arm|one-time|production cost|setup cost|test cost|each arm)\b",
    "test_deadline / timing": r"\b(by \d{4}-\d{2}-\d{2}|in time|settle|deadline|days|week|before.*launch|window.*close|reporting time)\b",
    "peer / competitor": r"\b(peer|competitor|rival|benchmark|similar company)\b",
    "net_value / contribution / incentive": r"\b(net value|contribution|margin|incentive|discount|voucher|rebate|profit|roi|roas)\b",
    "delayed / pending / incomplete": r"\b(pending|delay|settl|still coming|not yet|partial|incomplete|missing|wait)\b",
    "capacity / cap / fulfillment limit": r"\b(cap|limit|capacity|fulfillment|inventory|slot|ceiling|max)\b",
    "language_check": r"\b(language|spanish|french|korean|hindi|marathi|japanese|german|english|bilingual|locale)\b",
}

for label, rows in [("SAMPLE (37)", sample), ("SCORED (500)", scored)]:
    print(f"\n--- {label} ---")
    for name, pat in patterns.items():
        matches = [r["case_id"] for r in rows if re.search(pat, r["question"], re.I)]
        print(f"  {name:38s}: {len(matches):3d} / {len(rows)}  ex={matches[:4]}")

print("\n=== ALL 37 SAMPLE QUESTIONS ===")
for r in sample:
    print(f"{r['case_id']:7s} | {r['campaign_id']:11s} | {r['objective']:16s} | as_of={r['as_of']} | bud=${r['budget_usd']} | {r['question']}")
