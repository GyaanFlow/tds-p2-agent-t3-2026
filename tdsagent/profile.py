"""DS-STAR-style file analyzer: before the model plans, summarise every data file (shape, columns, sample rows).
The script runs inside the sandbox on the task's own files; its output is plain text for the model."""

PROFILE_CODE = r'''
import os, json, csv, zipfile
out = []
def clip(s, n=300): s = str(s); return s if len(s) <= n else s[:n] + "..."
for n in sorted(os.listdir(".")):
    if n.startswith("_") or os.path.isdir(n): continue
    size = os.path.getsize(n); ext = n.lower().rsplit(".", 1)[-1] if "." in n else ""
    try:
        if ext in ("csv", "tsv", "txt") and size < 200_000_000:
            with open(n, newline="", encoding="utf-8", errors="replace") as f:
                sample = f.read(20000)
            dialect = csv.Sniffer().sniff(sample.split("\n", 1)[0] + "\n", delimiters=",;\t|") if ext != "txt" else None
            rows = list(csv.reader(sample.splitlines(), dialect or csv.excel))[:4]
            if ext != "txt" and rows:
                with open(n, "rb") as f: nrows = sum(1 for _ in f) - 1
                out.append(f"{n}: table, ~{nrows} rows, {len(rows[0])} columns {rows[0][:25]}; first rows: {[r[:8] for r in rows[1:4]]}")
            else:
                out.append(f"{n}: text, {size} bytes, starts: {sample.strip()[:700]!r}")
        elif ext in ("md", "rst", "yaml", "yml", "xml", "html", "htm", "py", "js", "sql", "log"):
            with open(n, encoding="utf-8", errors="replace") as f: sample = f.read(4000)
            out.append(f"{n}: {ext} text, {size} bytes, starts: {sample.strip()[:900]!r}")
        elif ext == "pdf":
            import pypdf
            pdf = pypdf.PdfReader(n)
            out.append(f"{n}: pdf, {len(pdf.pages)} pages, starts: {clip((pdf.pages[0].extract_text() or '').strip(), 600)!r}")
        elif ext in ("db", "sqlite", "sqlite3"):
            import sqlite3
            c = sqlite3.connect(n)
            for t, in c.execute("select name from sqlite_master where type='table'").fetchall()[:12]:
                cols = [r[1] for r in c.execute(f'pragma table_info("{t}")')]
                out.append(f"{n}: table {t}, {c.execute(f'select count(*) from \"{t}\"').fetchone()[0]} rows, columns {cols[:25]}")
        elif ext in ("json", "jsonl"):
            with open(n, encoding="utf-8", errors="replace") as f: txt = f.read(2_000_000)
            try: d = json.loads(txt)
            except Exception: d = [json.loads(l) for l in txt.splitlines()[:3] if l.strip()]
            def shape(x, depth=0):
                if isinstance(x, dict): return "{" + ", ".join(f"{k}: {shape(v, depth+1) if depth < 2 else type(v).__name__}" for k, v in list(x.items())[:12]) + "}"
                if isinstance(x, list): return f"list[{len(x)}] of " + (shape(x[0], depth+1) if x and depth < 2 else "?")
                return type(x).__name__
            out.append(f"{n}: json {clip(shape(d), 500)}")
        elif ext in ("xlsx", "xls", "parquet"):
            import pandas as pd
            if ext == "parquet": df = pd.read_parquet(n); sheets = {"": df}
            else: sheets = pd.read_excel(n, sheet_name=None, nrows=2000)
            for s, df in list(sheets.items())[:6]:
                out.append(f"{n}[{s}]: {df.shape[0]}+ rows, columns {list(map(str, df.columns))[:25]}; dtypes {dict((str(k), str(v)) for k, v in list(df.dtypes.items())[:12])}")
        elif ext == "zip":
            with zipfile.ZipFile(n) as z: out.append(f"{n}: zip with {len(z.namelist())} files: {z.namelist()[:30]}")
        elif ext in ("png", "jpg", "jpeg", "gif", "webp"):
            from PIL import Image
            with Image.open(n) as im: out.append(f"{n}: image {im.size[0]}x{im.size[1]}, {size} bytes: see it with LOOK: {n}")
        elif ext in ("mp3", "wav", "ogg", "mp4"):
            out.append(f"{n}: {ext} file, {size} bytes")
        else:
            out.append(f"{n}: {size} bytes")
    except Exception as e:
        out.append(f"{n}: {size} bytes (could not parse: {type(e).__name__})")
print("\n".join(out)[:4500])
'''
