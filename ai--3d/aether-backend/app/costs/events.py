"""Cost events: one append-only row per expensive operation (P3-COST-001).

Where they come from, all automatic:

| category | unit | emitted by |
|---|---|---|
| `meshy` | credits | `spend.ledger.record_spend`, from Meshy's own `consumed_credits` |
| `ai` | input_tokens, output_tokens | every GenAI span (`observability.tracing.genai_span`), pipeline and Supervisor agents alike |
| `gpu` | gpu_seconds | every GPU_INFERENCE attempt (`jobs.gpu.JobMonitor`) |
| `render` | gpu_seconds | every GPU_RENDER attempt (Blender) |
| `storage` | bytes | bytes a job added to its project folder |

A quantity is what the provider or the machine reported. A figure that could
only be estimated says so (`is_estimate`), and totals keep the two apart.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from ..core import logging as logctx
from ..db.sqlite import get_db

log = logging.getLogger("aether.costs")

CATEGORIES = ("ai", "meshy", "gpu", "render", "storage")
UNITS = ("credits", "input_tokens", "output_tokens", "gpu_seconds", "bytes")


class CostEventError(ValueError):
    """A cost event with no category, no unit or a negative quantity."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enabled() -> bool:
    from ..core.config import get_settings

    return bool(getattr(get_settings(), "cost_events_enabled", True))


def _row(project_id: str, category: str, unit: str, quantity: float, *, user_id: str = "", job_id: str = "",
         stage: str = "", provider: str = "", model: str = "", agent_id: str = "", entity_id: str = "",
         is_estimate: bool = False, source: str = "", correlation_id: str = "") -> tuple:
    if category not in CATEGORIES:
        raise CostEventError(f"unknown cost category {category!r}")
    if unit not in UNITS:
        raise CostEventError(f"unknown cost unit {unit!r}")
    if quantity is None or quantity < 0:
        raise CostEventError(f"a cost quantity is never negative: {quantity!r}")
    return ("cst_" + uuid.uuid4().hex[:16], project_id, user_id or "", job_id or logctx.job_id.get(),
            correlation_id or logctx.correlation_id.get(), stage, category, provider, model, agent_id,
            entity_id, unit, float(quantity), 1 if is_estimate else 0, source, _now())


INSERT = ("INSERT INTO cost_events(cost_id, project_id, user_id, job_id, correlation_id, stage, category, "
          "provider, model, agent_id, entity_id, unit, quantity, is_estimate, source, created_at) "
          "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def record_cost(project_id: str, category: str, unit: str, quantity: float, **attrs) -> Optional[str]:
    """Write one cost event. Returns its id - or None, without raising, when
    the write fails: like every record of work, losing it must never fail
    the work. (Meshy credits are the exception and go through `record_spend`,
    which writes the spend row and this row in one transaction.)"""
    if not project_id or not enabled():
        return None
    row = _row(project_id, category, unit, quantity, **attrs)    # a malformed event is a bug: raised
    try:
        get_db().execute(INSERT, row)
    except Exception:                                      # noqa: BLE001
        log.warning("cost event not recorded (%s %s)", category, unit, exc_info=True)
        return None
    return row[0]
