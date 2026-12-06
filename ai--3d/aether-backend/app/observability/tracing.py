"""OpenTelemetry tracing, stored in the app's database (P3-OBSERVABILITY-001).

Why a database exporter rather than a collector: development and V4
acceptance run on one laptop (task.md P3-INFRA-001, scope correction), and a
failed project has to be traceable there "without reading raw logs". The spans
are real OpenTelemetry spans from the official SDK, so pointing them at an
OTLP collector later is one more span processor, not a rewrite.

Three decisions carry the design:

1. **One trace per project run.** The trace id is derived from the run's
   `correlation_id` (`trace_id_for`), so every job of the run - started by
   different requests, on different worker threads, after restarts - lands in
   the same trace without any context having to be carried between them.
2. **GenAI spans follow the OpenTelemetry GenAI semantic conventions**
   (`gen_ai.request.model`, `gen_ai.usage.input_tokens`/`output_tokens`,
   `gen_ai.response.finish_reasons`, `gen_ai.operation.name`,
   `gen_ai.provider.name`), extended with `allure.agent_id`,
   `allure.provider` and `allure.prompt_version`.
3. **An allowlist, not a denylist.** The exporter stores only attribute keys
   in `ALLOWED_ATTRIBUTES`, only scalar values, and caps every string. A
   caller that attaches a prompt by mistake loses the attribute; it cannot
   reach the table. Same rule as the logs: ids only.

Rollback: `TRACING_ENABLED=false` - spans become no-ops; the structured logs
and the events table are untouched.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional, Sequence

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import Status, StatusCode

from ..core import logging as logctx

log = logging.getLogger("aether.observability")

SERVICE_NAME = "allure-backend"

#: The only attribute keys a span may persist. Everything here is an id, a
#: count, a duration, a model name or a short enumerated label.
ALLOWED_ATTRIBUTES: frozenset[str] = frozenset({
    # OpenTelemetry GenAI semantic conventions
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.system",
    "gen_ai.request.model", "gen_ai.response.model",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
    "gen_ai.response.finish_reasons", "gen_ai.request.temperature",
    "gen_ai.request.max_tokens",
    # OpenTelemetry general
    "error.type",
    # Allure extensions
    "allure.agent_id", "allure.provider", "allure.prompt_version", "allure.stage",
    "allure.correlation_id", "allure.project_id", "allure.job_id", "allure.job_type",
    "allure.lane", "allure.resource_class", "allure.attempt", "allure.max_attempts",
    "allure.outcome", "allure.failure_category", "allure.generation_status",
    "allure.images", "allure.duration_ms", "allure.fallback", "allure.abstained",
    "allure.decision", "allure.decided_by", "allure.status",
    "allure.gpu.peak_vram_mb", "allure.gpu.utilization_pct", "allure.cost.credits",
})

#: Longest string an attribute may hold. Model names and labels are short; a
#: 2,000-character value is content, and content is not stored.
MAX_ATTRIBUTE_CHARS = 120


def trace_id_for(correlation_id: str) -> int:
    """The 128-bit trace id of a project run. Deterministic, never zero."""
    return int(hashlib.sha256(correlation_id.encode("utf-8")).hexdigest()[:32], 16) or 1


class CorrelatedIdGenerator(RandomIdGenerator):
    """A new root span joins its run's trace (see the module docstring)."""

    def generate_trace_id(self) -> int:
        cid = logctx.correlation_id.get()
        return trace_id_for(cid) if cid else super().generate_trace_id()


def clean_attributes(attributes: Any) -> dict[str, Any]:
    """Allowlisted keys, scalar values (or lists of short strings), capped."""
    out: dict[str, Any] = {}
    for key, value in dict(attributes or {}).items():
        if key not in ALLOWED_ATTRIBUTES:
            continue
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = value[:MAX_ATTRIBUTE_CHARS]
        elif isinstance(value, (list, tuple)):
            out[key] = [str(v)[:MAX_ATTRIBUTE_CHARS] for v in value if isinstance(v, (str, int, float))][:8]
    return out


class DatabaseSpanExporter(SpanExporter):
    """Finished spans into `trace_spans`. A failed write never fails a job."""

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        from ..db.sqlite import get_db

        rows = []
        for s in spans:
            attrs = clean_attributes(s.attributes)
            parent = format(s.parent.span_id, "016x") if s.parent is not None else ""
            rows.append((
                format(s.context.span_id, "016x"), format(s.context.trace_id, "032x"), parent,
                s.name[:MAX_ATTRIBUTE_CHARS], s.kind.name, int(s.start_time or 0), int(s.end_time or 0),
                s.status.status_code.name, (s.status.description or "")[:MAX_ATTRIBUTE_CHARS],
                str(attrs.get("allure.correlation_id", "")), str(attrs.get("allure.project_id", "")),
                str(attrs.get("allure.job_id", "")), json.dumps(attrs, sort_keys=True),
            ))
        try:
            db = get_db()
            with db.tx() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO trace_spans(span_id, trace_id, parent_span_id, name, kind, "
                    "start_ns, end_ns, status, status_message, correlation_id, project_id, job_id, attributes) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        except Exception:                                   # noqa: BLE001 - observability never breaks work
            log.warning("could not store %d span(s)", len(rows), exc_info=True)
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


_provider: Optional[TracerProvider] = None
_lock = threading.Lock()


def _enabled() -> bool:
    from ..core.config import get_settings

    return bool(getattr(get_settings(), "tracing_enabled", True))


def tracer() -> trace.Tracer:
    """The app's tracer. Its own provider, not the global one, so a library
    that installs a global provider cannot redirect or double-export ours."""
    global _provider
    if not _enabled():
        return trace.NoOpTracer()
    with _lock:
        if _provider is None:
            _provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}),
                                       id_generator=CorrelatedIdGenerator())
            _provider.add_span_processor(SimpleSpanProcessor(DatabaseSpanExporter()))
        return _provider.get_tracer("allure")


def _ids() -> dict[str, str]:
    return {"allure.correlation_id": logctx.correlation_id.get(),
            "allure.project_id": logctx.project_id.get(),
            "allure.job_id": logctx.job_id.get()}


# ── jobs and stages ──────────────────────────────────────────────────────

@contextmanager
def job_span(job_type: str, *, attempt: int, max_attempts: int, lane: str,
             resource_class: str = "") -> Iterator[trace.Span]:
    """One span per job attempt. The caller marks the outcome on it."""
    attrs = {**_ids(), "allure.job_type": job_type, "allure.attempt": attempt,
             "allure.max_attempts": max_attempts, "allure.lane": lane}
    if resource_class:
        attrs["allure.resource_class"] = resource_class
    with tracer().start_as_current_span(f"job {job_type}", attributes=attrs,
                                        record_exception=False, set_status_on_exception=False) as span:
        yield span


def mark_failed(span: trace.Span, exc: BaseException, failure_category: str = "") -> None:
    """Error status with the exception TYPE only: its message can quote content."""
    span.set_attribute("error.type", type(exc).__name__)
    span.set_attribute("allure.outcome", "failed")
    if failure_category:
        span.set_attribute("allure.failure_category", failure_category)
    span.set_status(Status(StatusCode.ERROR, type(exc).__name__))


def record_stage(stage: str, start_ns: int, end_ns: int, status: str = "") -> None:
    """A stage that has already happened, as a child of the current span.

    Stages are reported after the fact (`JobContext.emit` fires at the END of
    each stage), so the span is created with its real start and end times.
    """
    span = tracer().start_span(f"stage {stage}", start_time=start_ns,
                               attributes={**_ids(), "allure.stage": stage, "allure.status": status})
    if status in ("error", "failed"):
        span.set_status(Status(StatusCode.ERROR, status))
    span.end(end_time=max(end_ns, start_ns))


# ── model calls ──────────────────────────────────────────────────────────

class GenAICall:
    """What a model call reports back onto its span. Counts and labels only."""

    def __init__(self, span: trace.Span):
        self._span = span
        self.input_tokens: Optional[int] = None
        self.output_tokens: Optional[int] = None

    def usage(self, input_tokens: Any = None, output_tokens: Any = None) -> None:
        if isinstance(input_tokens, int):
            self.input_tokens = input_tokens
            self._span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
        if isinstance(output_tokens, int):
            self.output_tokens = output_tokens
            self._span.set_attribute("gen_ai.usage.output_tokens", output_tokens)

    def finish(self, *reasons: Any) -> None:
        clean = [str(r) for r in reasons if r]
        if clean:
            self._span.set_attribute("gen_ai.response.finish_reasons", clean)

    def response_model(self, model: str) -> None:
        if model:
            self._span.set_attribute("gen_ai.response.model", model)

    def note(self, key: str, value: Any) -> None:
        """Any other allowlisted attribute (`allure.generation_status`, ...)."""
        self._span.set_attribute(key, value)


@contextmanager
def genai_span(*, operation: str = "chat", provider: str, model: str, stage: str,
               agent_id: str, prompt_version: str = "", images: int = 0) -> Iterator[GenAICall]:
    """One model call. Named "{operation} {model}" per the GenAI conventions."""
    attrs = {**_ids(), "gen_ai.operation.name": operation, "gen_ai.provider.name": provider,
             "gen_ai.request.model": model, "allure.provider": provider, "allure.stage": stage,
             "allure.agent_id": agent_id, "allure.images": images}
    if prompt_version:
        attrs["allure.prompt_version"] = prompt_version
    t0 = time.monotonic()
    with tracer().start_as_current_span(f"{operation} {model}", kind=trace.SpanKind.CLIENT,
                                        attributes=attrs, record_exception=False,
                                        set_status_on_exception=False) as span:
        call = GenAICall(span)
        try:
            yield call
        except BaseException as exc:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        finally:
            span.set_attribute("allure.duration_ms", int((time.monotonic() - t0) * 1000))
            _record_tokens(call, provider=provider, model=model, stage=stage, agent_id=agent_id)


def _record_tokens(call: GenAICall, **attrs: str) -> None:
    """P3-COST-001: the tokens a call used, as cost events - one place, so
    every model call (pipeline and Supervisor alike) is costed. Only what the
    provider reported: a call that reported no usage records nothing rather
    than a guess, and its span says so (no `gen_ai.usage.*`)."""
    project = logctx.project_id.get()
    if not project:
        return
    from ..costs.events import record_cost

    for unit, value in (("input_tokens", call.input_tokens), ("output_tokens", call.output_tokens)):
        if value is not None:
            record_cost(project, "ai", unit, value, **attrs)


# ── reading traces back ──────────────────────────────────────────────────

def spans_for_run(correlation_id: str) -> list[dict[str, Any]]:
    """Every stored span of one project run, oldest first."""
    from ..db.sqlite import get_db

    rows = get_db().query("SELECT * FROM trace_spans WHERE trace_id = ? ORDER BY start_ns, end_ns",
                          (format(trace_id_for(correlation_id), "032x"),))
    return [_row(r) for r in rows]


def _row(r) -> dict[str, Any]:
    return {
        "span_id": r["span_id"], "trace_id": r["trace_id"], "parent_span_id": r["parent_span_id"],
        "name": r["name"], "kind": r["kind"], "start_ns": r["start_ns"], "end_ns": r["end_ns"],
        "duration_ms": round((r["end_ns"] - r["start_ns"]) / 1e6, 1), "status": r["status"],
        "status_message": r["status_message"], "job_id": r["job_id"],
        "attributes": json.loads(r["attributes"] or "{}"),
    }


def reset_for_tests() -> None:
    """Forget the provider so a test's settings take effect."""
    global _provider
    with _lock:
        if _provider is not None:
            _provider.shutdown()
        _provider = None
