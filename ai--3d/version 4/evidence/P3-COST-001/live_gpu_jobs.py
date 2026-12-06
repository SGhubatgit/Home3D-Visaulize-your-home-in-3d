"""Live: run real GPU jobs through the running API (local test account), wait for each.
Prints ids, statuses and timings only."""
import re
import sys
import time
from pathlib import Path

import httpx

API = "http://localhost:8000/api"
creds = Path(r"E:\Allura Interrior\Allura3D\ai--3d\.tools\dev-login.txt").read_text("utf-8")
email = re.search(r"Email:\s*(\S+)", creds).group(1)
password = re.search(r"Password:\s*(\S+)", creds).group(1)
c = httpx.Client(timeout=60)
tok = c.post(f"{API}/auth/login", json={"email": email, "password": password}).json()["data"]["token"]
c.headers["Authorization"] = f"Bearer {tok}"

pid = "proj_17fb146714"
plan = [
    ("build", {"force": True}),
    ("repaint_room", {"room_id": "living_room"}),
    ("analyze", {"force": True, "paint": False}),
] if len(sys.argv) < 2 else [(sys.argv[1], {"force": True})]

for jtype, params in plan:
    t0 = time.monotonic()
    r = c.post(f"{API}/projects/{pid}/jobs", json={"type": jtype, "params": params})
    job = r.json()["job"]
    print(f"{jtype}: queued {job['job_id']} class={job.get('resource_class')}", flush=True)
    while True:
        j = c.get(f"{API}/jobs/{job['job_id']}").json()["data"]["job"]
        if j["status"] in ("SUCCEEDED", "FAILED"):
            print(f"{jtype}: {j['status']} attempt {j['attempt']} in {time.monotonic() - t0:.0f}s"
                  + (f" ({j['error'][:120]})" if j["error"] else ""), flush=True)
            break
        time.sleep(3)


