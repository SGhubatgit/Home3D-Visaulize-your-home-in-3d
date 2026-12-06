import hashlib
import subprocess
from pathlib import Path

ROOT = Path(r"E:\Allura Interrior\Allura3D\ai--3d")
BE, FE = ROOT / "aether-backend", ROOT / "aether-frontend"
PY = str(ROOT / ".tools/venv/Scripts/python.exe")
BT = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_observability.py"]
FT = "npx vitest run src/features/ops"
T = BE / "app/observability/tracing.py"
MX = BE / "app/observability/metrics.py"
M = [
    ("one trace per run", T, "return trace_id_for(cid) if cid else super().generate_trace_id()",
     "return super().generate_trace_id()", BT, BE),
    ("allowlist enforced", T, "        if key not in ALLOWED_ATTRIBUTES:\n            continue\n", "", BT, BE),
    ("strings capped", T, "out[key] = value[:MAX_ATTRIBUTE_CHARS]", "out[key] = value", BT, BE),
    ("status is the type, not the message", T,
     'span.set_status(Status(StatusCode.ERROR, type(exc).__name__))\n\n\ndef record_stage',
     'span.set_status(Status(StatusCode.ERROR, str(exc)))\n\n\ndef record_stage', BT, BE),
    ("ollama token usage recorded", BE / "app/intelligence/ollama_provider.py",
     'call.usage(chunk.get("prompt_eval_count"), chunk.get("eval_count"))', "pass", BT, BE),
    ("runaway marked on span", BE / "app/intelligence/ollama_provider.py",
     'call.note("allure.generation_status", "truncated")', "pass", BT, BE),
    ("failure marked on job span", BE / "app/jobs/runner.py",
     'mark_failed(span, exc, str(failure.get("failure_category", "")))', "pass", BT, BE),
    ("stage clock restarted", BE / "app/jobs/runner.py", "        ctx.start_stage_clock()\n", "", BT, BE),
    ("agent version on supervisor spans", BE / "app/supervisor/providers.py",
     "prompt_version=_agent_version(c.role)", 'prompt_version=""', BT, BE),
    ("ops is admin only", BE / "app/api/ops_routes.py",
     'tags=["ops"], dependencies=[Depends(require_admin)])', 'tags=["ops"])', BT, BE),
    ("orchestrator abstention = UNKNOWN", MX, 'if r["failure_category"] == "UNKNOWN"', 'if r["decision"] == "ESCALATE"', BT, BE),
    ("retry = second attempt", MX, '        if r["attempt"] > 1:', '        if r["attempt"] >= 1:', BT, BE),
    ("tracing off switch", T, 'return bool(getattr(get_settings(), "tracing_enabled", True))', "return True", BT, BE),
    ("waterfall nests", FE / "src/features/ops/ops-view.ts", "visit(c, depth + 1)", "visit(c, depth)", FT, FE),
    ("no fake zero rate", FE / "src/features/ops/ops-view.ts",
     'if (value === null || value === undefined || Number.isNaN(value)) return "—";', "", FT, FE),
]
caught = 0
for name, path, old, new, cmd, cwd in M:
    raw = path.read_bytes()
    sha = hashlib.sha1(raw).hexdigest()
    text = raw.decode("utf-8")
    if old not in text and old.replace("\n", "\r\n") in text:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    assert text.count(old) == 1, (name, text.count(old))
    try:
        path.write_bytes(text.replace(old, new).encode("utf-8"))
        rc = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True).returncode
    finally:
        path.write_bytes(raw)
    assert hashlib.sha1(path.read_bytes()).hexdigest() == sha
    caught += rc != 0
    print("CAUGHT" if rc else "MISSED", name)
print(f"{caught}/{len(M)} caught; restored (sha1 verified)")
