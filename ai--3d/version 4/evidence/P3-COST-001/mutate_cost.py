import hashlib
import subprocess
from pathlib import Path

BE = Path(r"E:\Allura Interrior\Allura3D\ai--3d\aether-backend")
PY = r"E:\Allura Interrior\Allura3D\ai--3d\.tools\venv\Scripts\python.exe"
T = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", "tests/test_cost_events.py"]
L, DB, EV, TR, G, PR, RP = (BE / "app/spend/ledger.py", BE / "app/db/sqlite.py", BE / "app/costs/events.py",
                            BE / "app/observability/tracing.py", BE / "app/jobs/gpu.py", BE / "app/costs/pricing.py",
                            BE / "app/costs/report.py")
M = [
    ("charge writes its cost event", L, '        c.execute(INSERT, ("cst_" + record_id, *cost[1:]))\n', ""),
    ("caps count credits only", L, "FROM cost_events WHERE unit = 'credits' AND {where}", "FROM cost_events WHERE {where}"),
    ("caps read events (not just the ledger)", L,
     "    if not enabled():                                     # rollback path: the ledger itself",
     "    if True:                                              # rollback path: the ledger itself"),
    ("append-only", DB, "BEGIN SELECT RAISE(ABORT, 'cost events are append-only'); END\"\n    )\n    c.execute(\n        \"CREATE TRIGGER IF NOT EXISTS cost_events_no_delete",
     "BEGIN SELECT 1; END\"\n    )\n    c.execute(\n        \"CREATE TRIGGER IF NOT EXISTS cost_events_no_delete"),
    ("old spend carried over", DB, "    if has_ledger:\n", "    if False:\n"),
    ("model calls costed", TR, "    project = logctx.project_id.get()\n    if not project:\n        return",
     "    return"),
    ("agent attribution", TR, "_record_tokens(call, provider=provider, model=model, stage=stage, agent_id=agent_id)",
     '_record_tokens(call, provider=provider, model=model, stage=stage, agent_id="pipeline")'),
    ("GPU vs render", G, '"render" if self.resource_class == "GPU_RENDER" else "gpu"', '"gpu"'),
    ("GPU time costed", G, '            if self.resource_class in ("GPU_INFERENCE", "GPU_RENDER"):\n',
     '            if False:\n'),
    ("rate must cite a source", PR, '    if not src.startswith(("http://", "https://")):', "    if False:"),
    ("rate must be dated", PR, "        date.fromisoformat(when)", "        pass"),
    ("unpriced is not zero", RP, '            line["usd"] = None\n', '            line["usd"] = 0.0\n'),
    ("rollback switch", EV, "    if not project_id or not enabled():", "    if not project_id:"),
    ("negative refused", EV, "    if quantity is None or quantity < 0:", "    if quantity is None:"),
]
caught = 0
for name, path, old, new in M:
    raw = path.read_bytes()
    sha = hashlib.sha1(raw).hexdigest()
    text = raw.decode("utf-8")
    if old not in text and old.replace("\n", "\r\n") in text:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    assert text.count(old) == 1, (name, text.count(old))
    try:
        path.write_bytes(text.replace(old, new).encode("utf-8"))
        rc = subprocess.run(T, cwd=BE, capture_output=True, timeout=600).returncode
    finally:
        path.write_bytes(raw)
    assert hashlib.sha1(path.read_bytes()).hexdigest() == sha
    caught += rc != 0
    print("CAUGHT" if rc else "MISSED", name, flush=True)
print(f"{caught}/{len(M)} caught; restored (sha1 verified)")
