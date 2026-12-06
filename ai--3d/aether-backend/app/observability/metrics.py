"""Operational metrics, derived from what the app already persists (P3-OBSERVABILITY-001).

No second bookkeeping system: every figure here is a query over the tables
the pipeline already writes (`jobs`, `events`, `repair_rounds`, `review_items`,
`spend_records`) plus the spans in `trace_spans`. A metric therefore cannot
drift from the record it summarises, and it survives a restart for free.

Every metric carries its own definition (`how`), and its sample size (`n`), so a rate over
three jobs is never read as a rate over three thousand.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..db.sqlite import get_db


def _since(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _pct(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(float(ordered[idx]), 1)


def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den else None


def stage_latency(hours: float = 168) -> list[dict[str, Any]]:
    rows = get_db().query("SELECT stage, duration_ms FROM events WHERE ts >= ? AND duration_ms > 0 AND job_id != ''",
                          (_since(hours),))
    by: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by[r["stage"]].append(float(r["duration_ms"]))
    return sorted(({"stage": s, "n": len(v), "p50_ms": _pct(v, 0.5), "p95_ms": _pct(v, 0.95),
                    "max_ms": max(v)} for s, v in by.items()), key=lambda m: -(m["p95_ms"] or 0))


def job_outcomes(hours: float = 168) -> dict[str, Any]:
    rows = get_db().query("SELECT type, status, attempt FROM jobs WHERE created_at >= ?", (_since(hours),))
    per: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        p = per[r["type"]]
        p["total"] += 1
        p[r["status"]] += 1
        if r["attempt"] >= 1:
            p["started"] += 1
        if r["attempt"] > 1:
            p["retried"] += 1
    out = []
    totals: dict[str, int] = defaultdict(int)
    for jtype, p in per.items():
        terminal = p["SUCCEEDED"] + p["FAILED"]
        out.append({"type": jtype, "n": p["total"], "succeeded": p["SUCCEEDED"], "failed": p["FAILED"],
                    "success_rate": _rate(p["SUCCEEDED"], terminal), "retry_rate": _rate(p["retried"], p["started"])})
        for k in ("SUCCEEDED", "FAILED", "retried", "started"):
            totals[k] += p[k]
    return {
        "how": "success_rate = SUCCEEDED / (SUCCEEDED + FAILED); retry_rate = jobs that needed a 2nd attempt / jobs started",
        "success_rate": _rate(totals["SUCCEEDED"], totals["SUCCEEDED"] + totals["FAILED"]),
        "retry_rate": _rate(totals["retried"], totals["started"]),
        "n": totals["SUCCEEDED"] + totals["FAILED"],
        "by_type": sorted(out, key=lambda m: -m["n"]),
    }


def supervision(hours: float = 168) -> dict[str, Any]:
    db = get_db()
    since = _since(hours)
    rounds = db.query("SELECT project_id, decision, outcome, failure_category, validator_status "
                      "FROM repair_rounds WHERE created_at >= ?", (since,))
    projects_run = db.scalar("SELECT COUNT(DISTINCT project_id) FROM jobs WHERE created_at >= ? "
                             "AND status IN ('SUCCEEDED','FAILED')", (since,)) or 0
    repaired = len({r["project_id"] for r in rounds})
    escalated = sum(1 for r in rounds if r["decision"] in ("ESCALATE", "HUMAN_REVIEW", "FAIL")
                    or r["outcome"] == "escalated")
    reviews = db.scalar("SELECT COUNT(*) FROM review_items WHERE created_at >= ?", (since,)) or 0
    judged = [r for r in rounds if r["validator_status"]]
    return {
        "repair_rate": {"value": _rate(repaired, projects_run), "n": projects_run,
                        "how": "projects with at least one repair round / projects with a finished job"},
        "escalation_rate": {"value": _rate(escalated, len(rounds)), "n": len(rounds),
                            "how": "repair rounds that ended with a person deciding / repair rounds"},
        "review_items": reviews,
        "abstention": [
            {"agent": "orchestrator", "value": _rate(sum(1 for r in rounds if r["failure_category"] == "UNKNOWN"),
                                                     len(rounds)), "n": len(rounds),
             "how": "rounds whose failure it classified UNKNOWN (abstained and escalated) / rounds"},
            {"agent": "validator", "value": _rate(sum(1 for r in judged if r["validator_status"] == "REVIEW_REQUIRED"),
                                                  len(judged)), "n": len(judged),
             "how": "rounds where it answered REVIEW_REQUIRED (could not vouch) / rounds it judged"},
            {"agent": "watcher", "value": None, "n": 0,
             "how": "not measured: the Watcher records no abstention signal"},
        ],
    }


def queue_depth() -> dict[str, Any]:
    rows = get_db().query("SELECT lane, status, COUNT(*) AS n FROM jobs WHERE status IN "
                          "('QUEUED','RETRYING','RUNNING') GROUP BY lane, status")
    out: dict[str, dict[str, int]] = defaultdict(lambda: {"QUEUED": 0, "RETRYING": 0, "RUNNING": 0})
    for r in rows:
        out[r["lane"]][r["status"]] = r["n"]
    return {"how": "jobs waiting (QUEUED + RETRYING) and running, per lane, now", "lanes": dict(out)}


def model_calls(hours: float = 168) -> list[dict[str, Any]]:
    since_ns = int((time.time() - hours * 3600) * 1e9)
    rows = get_db().query("SELECT start_ns, end_ns, attributes FROM trace_spans WHERE kind = 'CLIENT' AND start_ns >= ?",
                          (since_ns,))
    by: dict[tuple, dict[str, Any]] = {}
    for r in rows:
        a = json.loads(r["attributes"] or "{}")
        key = (a.get("allure.agent_id", ""), a.get("gen_ai.provider.name", ""), a.get("gen_ai.request.model", ""))
        m = by.setdefault(key, {"agent_id": key[0], "provider": key[1], "model": key[2], "n": 0, "errors": 0,
                                "input_tokens": 0, "output_tokens": 0, "_ms": [], "truncated": 0})
        m["n"] += 1
        m["errors"] += 1 if a.get("error.type") else 0
        m["truncated"] += 1 if a.get("allure.generation_status") in ("truncated", "repetition_suspected",
                                                                       "length_limit") else 0
        m["input_tokens"] += int(a.get("gen_ai.usage.input_tokens") or 0)
        m["output_tokens"] += int(a.get("gen_ai.usage.output_tokens") or 0)
        m["_ms"].append((r["end_ns"] - r["start_ns"]) / 1e6)
    out = []
    for m in by.values():
        ms = m.pop("_ms")
        m.update(p50_ms=_pct(ms, 0.5), p95_ms=_pct(ms, 0.95), error_rate=_rate(m["errors"], m["n"]),
                 runaway_rate=_rate(m["truncated"], m["n"]))
        out.append(m)
    return sorted(out, key=lambda m: -m["n"])


def cost(hours: float = 168) -> dict[str, Any]:
    """P3-COST-001: from cost events, per category and unit, priced only by cited rates."""
    from ..costs.report import summarise

    rows = [dict(r) for r in get_db().query(
        "SELECT category, provider, model, agent_id, unit, is_estimate, job_id, quantity FROM cost_events "
        "WHERE created_at >= ?", (_since(hours),))]
    s = summarise(rows)
    return {"how": "cost events (Meshy credits from consumed_credits, tokens as each provider reported, GPU-seconds "
                   "measured per job, bytes written); money only from cited rates in pricing/rates.json",
            "events": s["events"], "by_category": s["by_category"], "usd_priced_total": s["usd_priced_total"],
            "fully_priced": s["fully_priced"], "lines": s["lines"],
            "projects": int(get_db().scalar("SELECT COUNT(DISTINCT project_id) FROM cost_events WHERE created_at >= ?",
                                            (_since(hours),)) or 0)}


# ── GPU sampling ─────────────────────────────────────────────────────────

class GpuSampler:
    """`nvidia-smi` every few seconds, last hour in memory. Absent tool = no data, said plainly."""

    QUERY = "utilization.gpu,memory.used,memory.total,name"

    def __init__(self, interval: float = 15.0, keep: int = 240):
        self.interval = interval
        self.samples: deque = deque(maxlen=keep)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.tool = shutil.which("nvidia-smi")

    def sample_once(self) -> Optional[dict[str, Any]]:
        if not self.tool:
            return None
        try:
            out = subprocess.run([self.tool, f"--query-gpu={self.QUERY}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        except Exception:                                  # noqa: BLE001
            return None
        if not out:
            return None
        util, used, total, name = [p.strip() for p in out[0].split(",", 3)]
        s = {"ts": datetime.now(timezone.utc).isoformat(), "utilization_pct": float(util),
             "memory_used_mb": float(used), "memory_total_mb": float(total), "name": name}
        self.samples.append(s)
        return s

    def start(self) -> None:
        if self.interval <= 0 or not self.tool or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="gpu-sampler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(0 if not self.samples else self.interval):
            self.sample_once()

    def stop(self) -> None:
        self._stop.set()

    def summary(self) -> dict[str, Any]:
        samples = list(self.samples)
        if not samples:
            return {"available": bool(self.tool), "how": "nvidia-smi sampled every "
                    f"{self.interval:g}s", "n": 0, "latest": None, "samples": []}
        util = [s["utilization_pct"] for s in samples]
        return {"available": True, "how": f"nvidia-smi sampled every {self.interval:g}s, last {len(samples)} samples",
                "n": len(samples), "latest": samples[-1], "mean_utilization_pct": round(sum(util) / len(util), 1),
                "peak_memory_used_mb": max(s["memory_used_mb"] for s in samples), "samples": samples[-60:]}


_sampler: Optional[GpuSampler] = None


def gpu_sampler() -> GpuSampler:
    global _sampler
    if _sampler is None:
        from ..core.config import get_settings

        _sampler = GpuSampler(interval=float(get_settings().gpu_sample_seconds))
    return _sampler


def snapshot(hours: float = 168) -> dict[str, Any]:
    """Everything the ops dashboard shows, in one call."""
    return {
        "window_hours": hours,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "jobs": job_outcomes(hours),
        "stage_latency": stage_latency(hours),
        "supervision": supervision(hours),
        "queue": queue_depth(),
        "model_calls": model_calls(hours),
        "cost": cost(hours),
        "gpu": gpu_sampler().summary(),
    }


def prometheus(hours: float = 168) -> str:
    """The same figures in Prometheus text format, for a scraper later."""
    s = snapshot(hours)
    lines = []

    def g(name: str, value: Any, help_: str, labels: str = "") -> None:
        if value is None:
            return
        if f"# HELP allure_{name} " not in "\n".join(lines):
            lines.append(f"# HELP allure_{name} {help_}")
            lines.append(f"# TYPE allure_{name} gauge")
        lines.append(f"allure_{name}{{{labels}}} {value}" if labels else f"allure_{name} {value}")

    g("job_success_rate", s["jobs"]["success_rate"], "succeeded / finished jobs in the window")
    g("job_retry_rate", s["jobs"]["retry_rate"], "jobs needing a second attempt / jobs started")
    g("repair_rate", s["supervision"]["repair_rate"]["value"], "projects with a repair round / projects run")
    g("escalation_rate", s["supervision"]["escalation_rate"]["value"], "repair rounds ending with a person")
    for a in s["supervision"]["abstention"]:
        g("agent_abstention_rate", a["value"], "per-agent abstention", f'agent="{a["agent"]}"')
    for lane, st in s["queue"]["lanes"].items():
        g("queue_depth", st["QUEUED"] + st["RETRYING"], "jobs waiting per lane", f'lane="{lane}"')
    for m in s["stage_latency"]:
        g("stage_latency_p95_ms", m["p95_ms"], "stage latency p95", f'stage="{m["stage"]}"')
    for m in s["model_calls"]:
        labels = f'agent="{m["agent_id"]}",provider="{m["provider"]}",model="{m["model"]}"'
        g("model_calls", m["n"], "model calls", labels)
        g("model_input_tokens", m["input_tokens"], "input tokens", labels)
        g("model_output_tokens", m["output_tokens"], "output tokens", labels)
    for line in s["cost"]["lines"]:
        g("cost_quantity", line["quantity"], "cost event quantities in their own unit",
          f'category="{line["category"]}",provider="{line["provider"]}",unit="{line["unit"]}"')
    if s["gpu"].get("latest"):
        g("gpu_utilization_pct", s["gpu"]["latest"]["utilization_pct"], "GPU utilisation, latest sample")
        g("gpu_memory_used_mb", s["gpu"]["latest"]["memory_used_mb"], "GPU memory used, latest sample")
    return "\n".join(lines) + "\n"
