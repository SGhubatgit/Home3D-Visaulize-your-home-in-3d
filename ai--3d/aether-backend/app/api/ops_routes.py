"""Operations: metrics and traces, administrators only (P3-OBSERVABILITY-001).

These read across every customer's projects, so the gate is `require_admin`
on top of the default-deny `authorize` every router already carries. What they
return is ids, counts, durations and model names - the same rule as the logs.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from ..auth.deps import require_admin
from ..db.sqlite import get_db
from ..observability import metrics
from ..observability.tracing import spans_for_run
from . import contracts as C

router = APIRouter(prefix="/api/ops", tags=["ops"], dependencies=[Depends(require_admin)])


@router.get("/metrics", response_model=C.Envelope[dict[str, Any]])
def ops_metrics(hours: float = Query(168, gt=0, le=24 * 90)):
    """Every dashboard figure, each with its definition and sample size."""
    return {"success": True, "data": metrics.snapshot(hours)}


@router.get("/metrics.prom", response_class=PlainTextResponse)
def ops_metrics_prometheus(hours: float = Query(168, gt=0, le=24 * 90)):
    """The same figures in Prometheus text format."""
    return PlainTextResponse(metrics.prometheus(hours), media_type="text/plain; version=0.0.4")


@router.get("/runs", response_model=C.Envelope[list[dict[str, Any]]])
def ops_runs(limit: int = Query(25, ge=1, le=200)):
    """Recent project runs, newest first, with the outcome of their last job."""
    rows = get_db().query(
        """
        SELECT p.project_id, p.correlation_id, p.stage,
               MAX(j.created_at) AS last_job_at,
               SUM(CASE WHEN j.status = 'FAILED' THEN 1 ELSE 0 END) AS failed_jobs,
               COUNT(j.job_id) AS jobs
        FROM projects p JOIN jobs j ON j.project_id = p.project_id
        WHERE p.correlation_id != ''
        GROUP BY p.project_id ORDER BY last_job_at DESC LIMIT ?
        """, (limit,))
    return {"success": True, "data": [dict(r) for r in rows]}


@router.get("/projects/{project_id}/cost", response_model=C.Envelope[dict[str, Any]])
def ops_project_cost(project_id: str):
    """P3-COST-001: what this project cost to produce, from its cost events
    alone, split by AI / Meshy / GPU / storage / render. Money only from cited
    rates; the rest is listed in its own unit as unpriced. Administrators only:
    this is Allure's unit economics, not the client's bill."""
    from ..costs.report import project_cost

    return {"success": True, "data": project_cost(project_id)}


@router.get("/traces/{correlation_id}", response_model=C.Envelope[list[dict[str, Any]]])
def ops_trace(correlation_id: str):
    """Every span of one project run: jobs, their stages, and each model call."""
    return {"success": True, "data": spans_for_run(correlation_id)}
