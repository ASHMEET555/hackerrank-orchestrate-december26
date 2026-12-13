import csv, re, sqlite3
from pathlib import Path
from collections import Counter, defaultdict

DATASET = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\dataset")

def load_csv(name):
    with open(DATASET / name, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

scored = load_csv("marketing_requests.csv")
sample = load_csv("sample_marketing_requests.csv")

print("=== ALL 30 CAMPAIGN BRIEFS ===")
brief_map = {}
for bf in sorted((DATASET / "campaign_briefs").glob("*.md")):
    txt = bf.read_text(encoding="utf-8")
    m = re.search(r"campaign_\d+", txt)
    cid = m.group(0) if m else "UNKNOWN"
    brief_map[cid] = (bf.name, txt)

for cid in sorted(brief_map, key=lambda x: int(x.split("_")[1])):
    fname, txt = brief_map[cid]
    print(f"\n--- {cid} ({fname}) ---")
    print(txt.strip())
