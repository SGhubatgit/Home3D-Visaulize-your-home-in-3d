"""Live P3-INFRA-001 evidence against the running API (local test account).

  cold   : API in external mode with NO worker. GPU jobs queue; API keeps
           answering. Then a worker process is started by hand and drains them.
  load   : API in external mode with its auto-started worker. 4 GPU jobs on
           real VRAM, API latency sampled throughout, overlap measured.
Prints ids, timings and counts only.
"""
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

API = "http://localhost:8000/api"
ROOT = Path(r"E:\Allura Interrior\Allura3D\ai--3d")
mode = sys.argv[1]
creds = (ROOT / ".tools" / "dev-login.txt").read_text("utf-8")
c = httpx.Client(timeout=30)
tok = c.post(f"{API}/auth/login", json={"email": re.search(r"Email:\s*(\S+)", creds).group(1),
                                         "password": re.search(r"Password:\s*(\S+)", creds).group(1)}).json()["data"]["token"]
c.headers["Authorization"] = f"Bearer {tok}"


def job(jid):
    return c.get(f"{API}/jobs/{jid}").json()["data"]["job"]


def enqueue(n, params):
    ids = []
    for i in range(n):
        pid = c.post(f"{API}/projects", json={"name": f"P3-INFRA probe {mode} {i}"}).json()["project"]["project_id"]
        ids.append(c.post(f"{API}/projects/{pid}/jobs", json={"type": "gpu_probe", "params": params}).json()["job"]["job_id"])
    return ids


def api_latency_ms():
    t = time.perf_counter()
    ok = c.get(f"{API}/projects").status_code == 200 and c.get(f"{API}/health").status_code == 200
    return (time.perf_counter() - t) * 1000, ok


t_start_ns = time.time_ns()
if mode == "cold":
    ids = enqueue(2, {"seconds": 2, "vram_mb": 1024})
    lat = []
    for _ in range(20):                                     # 10 s with no worker
        lat.append(api_latency_ms())
        time.sleep(0.5)
    states = [job(j)["status"] for j in ids]
    print(f"no worker: {len(lat)} API calls, all ok={all(o for _, o in lat)}, "
          f"median {statistics.median(m for m, _ in lat):.0f} ms; GPU jobs: {states}")
    env = {**os.environ, "AETHER_DATA_DIR": str(ROOT / ".tools" / "dev-data"), "GPU_WORKER_MODE": "external"}
    t0 = time.monotonic()
    worker = subprocess.Popen([str(ROOT / ".tools/venv/Scripts/python.exe"), "-m", "app.worker"],
                              cwd=str(ROOT / "aether-backend"), env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    while not all(job(j)["status"] == "SUCCEEDED" for j in ids):
        if time.monotonic() - t0 > 180:
            break
        time.sleep(1)
    worker.terminate()
    worker.wait(20)
    print(f"worker started by hand (pid {worker.pid}): jobs {[job(j)['status'] for j in ids]} "
          f"{time.monotonic() - t0:.0f}s after it started")
else:
    ids = enqueue(4, {"seconds": 4, "vram_mb": 1536})
    lat = []
    t0 = time.monotonic()
    while not all(job(j)["status"] in ("SUCCEEDED", "FAILED") for j in ids):
        lat.append(api_latency_ms())
        time.sleep(0.5)
        if time.monotonic() - t0 > 300:
            break
    ms = [m for m, _ in lat]
    print(f"under GPU load: {len(lat)} API calls, all ok={all(o for _, o in lat)}, "
          f"median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms; jobs {[job(j)['status'] for j in ids]} "
          f"in {time.monotonic() - t0:.0f}s")
print("since_ns", t_start_ns)
print("job_ids", ",".join(ids))
