"""Gate scan (P3-OBSERVABILITY-001): no key, brief or prompt in spans or logs.
Prints counts and verdicts only - never a key or a brief."""
import json
import sqlite3
from pathlib import Path

ROOT = Path(r"E:\Allura Interrior\Allura3D\ai--3d")
DATA = ROOT / ".tools" / "dev-data"

secrets = {}
for line in (ROOT / "aether-backend" / ".env").read_text("utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if any(w in k.upper() for w in ("KEY", "TOKEN", "SECRET")) and len(v) >= 12:
            secrets[k.strip()] = v

db = sqlite3.connect(DATA / "allure.db")
briefs = [r[0] for r in db.execute("SELECT description FROM projects") if r[0] and len(r[0].strip()) >= 12]
for d in (DATA / "projects").glob("*/input/description.txt"):
    t = d.read_text("utf-8", errors="ignore").strip()
    if len(t) >= 12:
        briefs.append(t)
from_prompts = ["You are classifying ONE reference image", "Answer only from what is in this image",
                "You are estimating the REAL size of furniture"]

spans = json.dumps([list(r) for r in db.execute("SELECT * FROM trace_spans")])
n_spans = db.execute("SELECT COUNT(*) FROM trace_spans").fetchone()[0]
logs = "\n".join(p.read_text("utf-8", errors="ignore") for p in (DATA / "projects").glob("*/logs/*.log"))
n_logs = len(list((DATA / "projects").glob("*/logs/*.log")))

print(f"scanned: {n_spans} spans, {n_logs} job logs; looking for {len(secrets)} key(s), "
      f"{len(briefs)} brief(s), {len(from_prompts)} prompt fragment(s)")
for where, text in (("spans", spans), ("job logs", logs)):
    hits_k = [k for k, v in secrets.items() if v in text]
    hits_b = sum(1 for b in briefs if b[:60] in text)
    hits_p = sum(1 for p in from_prompts if p in text)
    print(f"{where:9s}: keys found={hits_k or 'none'}  briefs found={hits_b}  prompt fragments found={hits_p}")
