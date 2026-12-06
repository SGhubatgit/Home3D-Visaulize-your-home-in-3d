"""Read job_runs for the live split runs: who ran them, overlap, VRAM."""
import sqlite3
import sys

db = sqlite3.connect(r"E:\Allura Interrior\Allura3D\ai--3d\.tools\dev-data\allure.db")
db.row_factory = sqlite3.Row
for label, ids in (("cold", sys.argv[1]), ("load", sys.argv[2])):
    ids = ids.split(",")
    rows = db.execute(f"SELECT * FROM job_runs WHERE job_id IN ({','.join('?' * len(ids))}) ORDER BY started_ns",
                      ids).fetchall()
    pts = sorted([(r["started_ns"], 1) for r in rows] + [(r["ended_ns"], -1) for r in rows], key=lambda p: (p[0], p[1]))
    live = peak = 0
    for _, s in pts:
        live += s
        peak = max(peak, live)
    print(f"[{label}] {len(rows)} runs, max concurrent on {rows[0]['device']}: {peak} (slots=1)")
    for r in rows:
        print(f"   {r['job_id']} worker={r['worker_id'].split(':')[0]}:pid{r['worker_id'].split(':')[1]} "
              f"slot={r['slot']} {r['duration_ms']} ms outcome={r['outcome']} util mean/peak="
              f"{r['gpu_util_mean']}/{r['gpu_util_peak']}% VRAM baseline->peak={r['vram_baseline_mb']}->"
              f"{r['vram_peak_mb']} MB torch={r['torch_peak_mb']} MB")
    gaps = [(b["started_ns"] - a["ended_ns"]) / 1e6 for a, b in zip(rows, rows[1:])]
    print(f"   gaps between consecutive runs (ms): {[round(g) for g in gaps]}  (never negative = never overlapped)")
