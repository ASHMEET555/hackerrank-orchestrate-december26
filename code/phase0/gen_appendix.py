import csv, re, sqlite3, struct
from pathlib import Path
from collections import Counter, defaultdict

DATASET = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\dataset")
OUT = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\notes\DATA_PROFILE_APPENDIX.md")

def detect_magic(p: Path) -> str:
    head = p.read_bytes()[:32]
    if head.startswith(b"SQLite format 3\x00"): return "SQLite 3"
    if head.startswith(b"\xff\xd8\xff"): return "JPEG"
    if head[4:8] == b"ftyp": return "MP4 (isom)"
    try:
        head.decode("utf-8")
        return "UTF-8 text"
    except UnicodeDecodeError:
        return "Binary"

def get_mp4_duration_ms(path: Path):
    data = path.read_bytes()
    idx = data.find(b"mvhd")
    if idx == -1: return None
    v = data[idx + 4]
    if v == 0:
        ts, dur = struct.unpack(">II", data[idx+16:idx+24])
    elif v == 1:
        ts, dur = struct.unpack(">IQ", data[idx+24:idx+36])
    else:
        return None
    return round(dur * 1000 / ts) if ts else None

lines = []
lines.append("# Data Profile Appendix · Exhaustive Inventories\n")
lines.append("Companion appendix to [DATA_PROFILE.md](DATA_PROFILE.md). Generated directly from read-only inspection of `dataset/`.\n")

# Section A: Full 131-file inventory
lines.append("## Appendix A · Complete Recursive File Inventory (131 files)\n")
lines.append("| # | Relative Path (`dataset/...`) | Bytes | Actual Format | Readability | Notes |")
lines.append("|---:|---|---:|---|---|---|")
all_files = sorted([p for p in DATASET.rglob("*") if p.is_file()])
for i, p in enumerate(all_files, 1):
    rel = p.relative_to(DATASET).as_posix()
    fmt = detect_magic(p)
    note = ""
    if rel.endswith(".mp4"):
        dur = get_mp4_duration_ms(p)
        note = f"duration={dur} ms"
    lines.append(f"| {i} | `{rel}` | {p.stat().st_size:,} | {fmt} | Readable | {note} |")

# Section B: Full per-table & per-CSV column inventory
lines.append("\n## Appendix B · Exhaustive Column-Level Schema & Missingness\n")

for p in sorted(DATASET.glob("*.csv")):
    rel = p.relative_to(DATASET).as_posix()
    with open(p, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    hdr = rows[0]
    data = rows[1:]
    lines.append(f"### CSV: `{rel}` ({len(data)} rows, {len(hdr)} columns)\n")
    lines.append("| Column | Type | Null | Empty `\"\"` | Whitespace | Missing | Distinct | Example |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---|")
    for ci, col in enumerate(hdr):
        emp = sum(1 for r in data if ci < len(r) and r[ci] == "")
        ws = sum(1 for r in data if ci < len(r) and r[ci] != "" and r[ci].strip() == "")
        mis = sum(1 for r in data if ci >= len(r))
        vals = [r[ci] for r in data if ci < len(r) and r[ci].strip() != ""]
        ex = vals[0][:55].replace("|", "\\|").replace("\n", " ") if vals else "—"
        lines.append(f"| `{col}` | CSV text | 0 | {emp} | {ws} | {mis} | {len(set(vals))} | `{ex}` |")
    lines.append("")

for p in sorted(DATASET.glob("*.sqlite")):
    rel = p.relative_to(DATASET).as_posix()
    conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    cur = conn.cursor()
    tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for t in tables:
        cnt = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        cols = cur.execute(f'PRAGMA table_info("{t}")').fetchall()
        lines.append(f"### SQLite: `{rel}` · table `{t}` ({cnt:,} rows, {len(cols)} columns)\n")
        lines.append("| Column | Declared Type | PK | NOT NULL | Null | Empty `\"\"` | Whitespace | Distinct | Example |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
        for cid, name, ctype, nn, dflt, pk in cols:
            vals = [r[0] for r in cur.execute(f'SELECT "{name}" FROM "{t}"')]
            n_null = sum(1 for v in vals if v is None)
            n_emp = sum(1 for v in vals if isinstance(v, str) and v == "")
            n_ws = sum(1 for v in vals if isinstance(v, str) and v != "" and v.strip() == "")
            non_null = [v for v in vals if v is not None and not (isinstance(v, str) and v.strip() == "")]
            ex = str(non_null[0])[:55].replace("|", "\\|").replace("\n", " \\n ") if non_null else "—"
            lines.append(f"| `{name}` | `{ctype}` | {pk} | {nn} | {n_null} | {n_emp} | {n_ws} | {len(set(non_null))} | `{ex}` |")
        lines.append("")
    conn.close()

# Section C: All 30 Campaigns Matrix
lines.append("## Appendix C · All 30 Campaigns Summary (Briefs vs Requests)\n")
with open(DATASET / "marketing_requests.csv", "r", encoding="utf-8", newline="") as f:
    scored = list(csv.DictReader(f))
with open(DATASET / "sample_marketing_requests.csv", "r", encoding="utf-8", newline="") as f:
    sample = list(csv.DictReader(f))

by_camp = defaultdict(list)
for r in sample: by_camp[r["campaign_id"]].append(("sample", r))
for r in scored: by_camp[r["campaign_id"]].append(("scored", r))

brief_info = {}
for bf in sorted((DATASET / "campaign_briefs").glob("*.md")):
    txt = bf.read_text(encoding="utf-8")
    cid = re.search(r"campaign_\d+", txt).group(0)
    title = txt.splitlines()[0].lstrip("# ").strip()
    tot_b = re.search(r"Total budget\*\*\s*USD\s*(\d+)", txt)
    test_b = re.search(r"Testing allowance\*\*\s*Up to USD\s*(\d+)", txt)
    brief_info[cid] = (bf.name, title, tot_b.group(1) if tot_b else "?", test_b.group(1) if test_b else "?")

lines.append("| Campaign | Brief File | Brief Budget / Test | Sample / Scored | Request Objectives | Qualifying `success_event` | Request Secondary Metric(s) & Limit(s) |")
lines.append("|---|---|---|---:|---|---|---|")
for cid in sorted(brief_info, key=lambda x: int(x.split("_")[1])):
    fname, title, tb, tstb = brief_info[cid]
    items = by_camp[cid]
    ns = sum(1 for k,_ in items if k=="sample")
    nc = sum(1 for k,_ in items if k=="scored")
    objs = ", ".join(sorted({r["objective"] for _,r in items}))
    sev = ", ".join(sorted({r["success_event"] for _,r in items}))
    secs = sorted({f"`{r['secondary_metric']}` {r['secondary_operator']} {float(r['secondary_limit_pct']):g}%" for _,r in items})
    lines.append(f"| `{cid}` | `{fname}` | ${tb} / ${tstb} | {ns} / {nc} | `{objs}` | `{sev}` | {'; '.join(secs)} |")

OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Wrote {OUT} ({len(lines)} lines)")
