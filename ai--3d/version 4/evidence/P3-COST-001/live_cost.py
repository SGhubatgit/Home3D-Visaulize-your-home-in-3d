"""Live: the test project's cost from the admin API. Saves the JSON; prints a summary."""
import json
import re
import sys
from pathlib import Path

import httpx

API = "http://localhost:8000/api"
creds = Path(r"E:\Allura Interrior\Allura3D\ai--3d\.tools\dev-login.txt").read_text("utf-8")
c = httpx.Client(timeout=30)
tok = c.post(f"{API}/auth/login", json={"email": re.search(r"Email:\s*(\S+)", creds).group(1),
                                         "password": re.search(r"Password:\s*(\S+)", creds).group(1)}).json()["data"]["token"]
c.headers["Authorization"] = f"Bearer {tok}"
cost = c.get(f"{API}/ops/projects/proj_17fb146714/cost").json()["data"]
Path(sys.argv[1]).write_text(json.dumps(cost, indent=2), "utf-8")
print(f"{cost['events']} cost events · fully priced: {cost['fully_priced']} · priced total ${cost['usd_priced_total']}")
for cat in ("ai", "meshy", "gpu", "render", "storage"):
    q = cost["by_category"].get(cat, {}).get("quantities", {})
    print(f"  {cat:8s} {', '.join(f'{v:g} {u}' for u, v in q.items()) or '-'}")
for line in cost["lines"]:
    print(f"    line: {line['category']}/{line['provider']}/{line['model'] or '-'} {line['quantity']:g} {line['unit']}"
          f" ({line['events']} event(s)) usd={line['usd']}")
print("  by agent:", [(a["agent_id"], a["calls"], a["input_tokens"], a["output_tokens"], a["share_of_tokens"])
                      for a in cost["by_agent"]])
print("  by job:", json.dumps(cost["by_job"]))
