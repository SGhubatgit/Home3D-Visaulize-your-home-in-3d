"""What a project cost, from its cost events alone (P3-COST-001).

"A project's total cost is computable from events alone": nothing here reads
a job row, a span, a file or a provider. Quantities are summed per category
and unit; money is added only where `pricing` holds a cited rate, and what
has no rate is listed as unpriced with its quantity - never as zero.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

from ..db.sqlite import get_db
from .pricing import Rate, load_rates, rate_for

#: The deliverable's split.
SPLIT = ("ai", "meshy", "gpu", "storage", "render")


def _rows(where: str, params: tuple) -> list[dict]:
    return [dict(r) for r in get_db().query(
        "SELECT category, provider, model, agent_id, unit, is_estimate, job_id, quantity "
        f"FROM cost_events WHERE {where}", params)]


def summarise(rows: list[dict], rates: Optional[list[Rate]] = None) -> dict[str, Any]:
    rates = load_rates() if rates is None else rates
    lines: dict[tuple, dict] = {}
    for r in rows:
        key = (r["category"], r["provider"], r["model"], r["unit"])
        line = lines.setdefault(key, {"category": key[0], "provider": key[1], "model": key[2], "unit": key[3],
                                      "quantity": 0.0, "estimated_quantity": 0.0, "events": 0})
        line["quantity"] += r["quantity"]
        line["estimated_quantity"] += r["quantity"] if r["is_estimate"] else 0.0
        line["events"] += 1
    by_category: dict[str, dict] = {c: {"usd": 0.0, "priced": True, "quantities": {}} for c in SPLIT}
    priced_usd, unpriced = 0.0, []
    for line in lines.values():
        rate = rate_for(rates, line["category"], line["provider"], line["model"], line["unit"])
        cat = by_category.setdefault(line["category"], {"usd": 0.0, "priced": True, "quantities": {}})
        q = cat["quantities"]
        q[line["unit"]] = round(q.get(line["unit"], 0.0) + line["quantity"], 3)
        if rate is None:
            line["usd"] = None
            cat["priced"] = False
            unpriced.append({k: line[k] for k in ("category", "provider", "model", "unit", "quantity")})
        else:
            line["usd"] = round(line["quantity"] * rate.usd_per_unit, 6)
            line["rate"] = {"usd_per_unit": rate.usd_per_unit, "source_url": rate.source_url,
                            "retrieved_on": rate.retrieved_on}
            cat["usd"] = round(cat["usd"] + line["usd"], 6)
            priced_usd += line["usd"]
        line["quantity"] = round(line["quantity"], 3)
    return {
        "events": len(rows),
        "lines": sorted(lines.values(), key=lambda l: (l["category"], l["provider"], l["model"], l["unit"])),
        "by_category": by_category,
        "usd_priced_total": round(priced_usd, 6),
        "fully_priced": not unpriced,
        "unpriced": unpriced,
    }


def project_cost(project_id: str) -> dict[str, Any]:
    rows = _rows("project_id = ?", (project_id,))
    out = summarise(rows)
    out["project_id"] = project_id
    out["how"] = ("summed from cost_events only; money only from cited rates in pricing/rates.json, "
                  "anything without one is listed under 'unpriced' in its own unit")
    out["by_agent"] = agent_cost(rows)
    out["by_job"] = job_cost(rows)
    return out


def agent_cost(rows: list[dict]) -> list[dict]:
    """Model use per agent - the pipeline beside each Supervisor role, so the
    Supervisor's overhead is comparable to the work it supervises."""
    per: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input_tokens": 0.0, "output_tokens": 0.0})
    for r in rows:
        if r["category"] != "ai":
            continue
        a = per[r["agent_id"] or "pipeline"]
        a[r["unit"]] = a.get(r["unit"], 0.0) + r["quantity"]
        if r["unit"] == "input_tokens":
            a["calls"] += 1
    total = sum(a["input_tokens"] + a["output_tokens"] for a in per.values()) or 0.0
    out = []
    for agent, a in sorted(per.items()):
        tokens = a["input_tokens"] + a["output_tokens"]
        out.append({"agent_id": agent, "calls": a["calls"], "input_tokens": int(a["input_tokens"]),
                    "output_tokens": int(a["output_tokens"]),
                    "share_of_tokens": round(tokens / total, 4) if total else None})
    return out


def job_cost(rows: list[dict]) -> list[dict]:
    per: dict[str, dict] = defaultdict(dict)
    for r in rows:
        key = f"{r['category']}.{r['unit']}"
        per[r["job_id"] or "(no job)"][key] = round(per[r["job_id"] or "(no job)"].get(key, 0.0) + r["quantity"], 3)
    return [{"job_id": j, **q} for j, q in per.items()]
