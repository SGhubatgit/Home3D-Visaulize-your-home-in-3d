import hashlib
import subprocess
from pathlib import Path

BE = Path(r"E:\Allura Interrior\Allura3D\ai--3d\aether-backend")
PY = r"E:\Allura Interrior\Allura3D\ai--3d\.tools\venv\Scripts\python.exe"
T = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", "tests/test_gpu_workers.py"]
G, R, S, W, REG = (BE / "app/jobs/gpu.py", BE / "app/jobs/runner.py", BE / "app/jobs/store.py",
                   BE / "app/worker.py", BE / "app/jobs/registry.py")
M = [
    ("slot bound", G, "                if cur.rowcount == 1:\n                    return slot",
     "                return slot"),
    ("dead lease expiry", G, 'expired = c.execute("DELETE FROM gpu_leases WHERE device = ? AND heartbeat_at < ?",\n'
     "                                (self.device, stale)).rowcount", "expired = 0"),
    ("in-process attempt takes a slot", R, "own = is_gpu and slot is None", "own = False"),
    ("API leaves GPU work to the worker", R,
     '        if (self.role == "api" and self.external_gpu\n                and resource_class in',
     '        if (False\n                and resource_class in'),
    ("GPU retry deferred to the database", R, "            self.jobs.update(job_id, not_before=not_before, worker_id=\"\")\n            return\n",
     ""),
    ("claim only unheld jobs", S, "WHERE status IN ('QUEUED','RETRYING') AND worker_id = '' ",
     "WHERE status IN ('QUEUED','RETRYING') "),
    ("claim respects not_before", S, "AND (not_before = '' OR not_before <= ?) ", "AND (? IS NOT NULL) "),
    ("orphan needs no live lease", W, '            "AND worker_id NOT IN (SELECT worker_id FROM gpu_leases)", tuple(GPU_CLASSES))',
     '            "", tuple(GPU_CLASSES))'),
    ("local model is GPU work", REG, "            return ResourceClass.GPU_INFERENCE\n        return ResourceClass.EXTERNAL_API",
     "            return ResourceClass.EXTERNAL_API\n        return ResourceClass.EXTERNAL_API"),
    ("peak VRAM is the max", G, '"vram_peak_mb": max(mems) if mems else None', '"vram_peak_mb": min(mems) if mems else None'),
    ("no assumed GPU price", G, '"est_cost_usd": None,', '"est_cost_usd": 0.0,'),
    ("API clears its stale leases", R, "DELETE FROM gpu_leases WHERE worker_id LIKE 'api@%' AND worker_id != ?",
     "DELETE FROM gpu_leases WHERE 0 AND worker_id != ?"),
    ("worker hands a claimed job back", W, "            self.runner.jobs.release_claim(job.job_id, self.worker_id)\n", ""),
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
        rc = subprocess.run(T, cwd=BE, capture_output=True, timeout=900).returncode
    finally:
        path.write_bytes(raw)
    assert hashlib.sha1(path.read_bytes()).hexdigest() == sha
    caught += rc != 0
    print("CAUGHT" if rc else "MISSED", name, flush=True)
print(f"{caught}/{len(M)} caught; restored (sha1 verified)")
