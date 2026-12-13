import os, sys, csv, json, sqlite3, hashlib
from pathlib import Path
from collections import Counter

DATASET = Path(r"E:\Hackathons\hackerrank\hackerrank-orchestrate-december26\dataset")

def detect_magic(p: Path) -> str:
    try:
        with open(p, "rb") as f:
            head = f.read(32)
    except Exception as e:
        return f"UNREADABLE: {e}"
    if head.startswith(b"SQLite format 3\x00"):
        return "SQLite 3 database"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG image"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG image"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "GIF image"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "WebP image"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "WAV audio"
    if head[4:8] == b"ftyp":
        brand = head[8:12].decode("ascii", errors="replace")
        return f"ISO BMFF / MP4 ({brand})"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "Matroska / WebM"
    if head.startswith(b"%PDF-"):
        return "PDF"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "MP3 audio"
    if head.startswith(b"OggS"):
        return "Ogg"
    if head.startswith(b"fLaC"):
        return "FLAC audio"
    try:
        head.decode("utf-8")
        return "UTF-8 text"
    except UnicodeDecodeError:
        return f"Binary ({head[:12].hex()})"

all_files = sorted([p for p in DATASET.rglob("*") if p.is_file()])
print(f"TOTAL FILES IN dataset/: {len(all_files)}")

by_dir = Counter()
by_ext = Counter()
by_magic = Counter()
file_records = []

for p in all_files:
    rel = p.relative_to(DATASET).as_posix()
    top = rel.split("/")[0] if "/" in rel else "(root)"
    ext = p.suffix.lower() or "(none)"
    magic = detect_magic(p)
    size = p.stat().st_size
    by_dir[top] += 1
    by_ext[ext] += 1
    by_magic[magic] += 1
    file_records.append((rel, size, ext, magic))

print("\n--- BY TOP-LEVEL DIR ---")
for k, v in sorted(by_dir.items()):
    print(f"  {k}: {v}")

print("\n--- BY EXTENSION ---")
for k, v in sorted(by_ext.items()):
    print(f"  {k}: {v}")

print("\n--- BY MAGIC / ACTUAL FORMAT ---")
for k, v in sorted(by_magic.items()):
    print(f"  {k}: {v}")

print("\n--- NON-MEDIA FILES ---")
for rel, size, ext, magic in file_records:
    if not rel.startswith("media/"):
        print(f"  {rel:55s} {size:10d}  {magic}")

print("\n--- CSV PROFILES ---")
for p in sorted(DATASET.glob("*.csv")):
    rel = p.relative_to(DATASET).as_posix()
    with open(p, "r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        rows = list(reader)
    header = rows[0] if rows else []
    data_rows = rows[1:] if len(rows) > 1 else []
    print(f"\nCSV: {rel} | rows={len(data_rows)} | cols={len(header)}")
    print(f"  header: {header}")
    bad_len = [i+2 for i, r in enumerate(data_rows) if len(r) != len(header)]
    if bad_len:
        print(f"  WARNING: mismatched column count on lines: {bad_len[:10]}")
    for ci, col in enumerate(header):
        null_cnt = empty_cnt = ws_cnt = missing_cnt = 0
        non_empty = []
        for ri, r in enumerate(data_rows):
            if ci >= len(r):
                missing_cnt += 1
                continue
            v = r[ci]
            if v == "":
                empty_cnt += 1
            elif v.strip() == "":
                ws_cnt += 1
            else:
                non_empty.append(v)
        uniq = len(set(non_empty))
        sample_val = non_empty[0][:80].replace("\n", "\\n") if non_empty else ""
        print(f"    {col:32s} empty={empty_cnt} ws={ws_cnt} missing={missing_cnt} distinct={uniq} ex={sample_val!r}")

print("\n--- SQLITE PROFILES ---")
for p in sorted(DATASET.glob("*.sqlite")):
    rel = p.relative_to(DATASET).as_posix()
    uri = f"file:{p.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    cur = conn.cursor()
    tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"\nSQLITE: {rel} | tables={tables}")
    for t in tables:
        cnt = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        cols = cur.execute(f'PRAGMA table_info("{t}")').fetchall()
        fks = cur.execute(f'PRAGMA foreign_key_list("{t}")').fetchall()
        idxs = cur.execute(f'PRAGMA index_list("{t}")').fetchall()
        print(f"  TABLE {t}: rows={cnt} | fks={len(fks)} | indexes={len(idxs)}")
        if fks:
            print(f"    FKs: {fks}")
        for cid, name, ctype, notnull, dflt, pk in cols:
            vals = [r[0] for r in cur.execute(f'SELECT "{name}" FROM "{t}"')]
            null_cnt = sum(1 for v in vals if v is None)
            empty_cnt = sum(1 for v in vals if isinstance(v, str) and v == "")
            ws_cnt = sum(1 for v in vals if isinstance(v, str) and v != "" and v.strip() == "")
            non_null = [v for v in vals if v is not None and not (isinstance(v, str) and v.strip() == "")]
            distinct = len(set(non_null))
            py_types = Counter(type(v).__name__ for v in vals if v is not None)
            # min/max for numeric or string
            ex = repr(non_null[0])[:70] if non_null else "NONE"
            print(f"    {name:34s} {ctype:10s} pk={pk} nn={notnull} | null={null_cnt} empty={empty_cnt} ws={ws_cnt} dist={distinct} types={dict(py_types)} ex={ex}")
    conn.close()
