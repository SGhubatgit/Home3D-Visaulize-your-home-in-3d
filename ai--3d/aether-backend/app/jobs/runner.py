"""Two-lane in-process job runner with retry and restart recovery."""
from __future__ import annotations

import logging
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Optional

from ..core.config import get_settings
from ..core.logging import bind
from ..observability.tracing import job_span, mark_failed
from ..projects.schema import ProjectStage
from ..projects.store import ProjectStore, get_project_store
from .context import JobContext
from .gpu import JobMonitor, LeaseTimeout, leases_for_settings, new_worker_id
from .registry import get_spec, resource_class_for
from .schema import Job, JobLane, JobStatus, ResourceClass
from .store import JobStore, get_job_store

log = logging.getLogger("aether.jobs")

# Providers that run on this machine's GPU rather than over the network. Jobs
# that call one are serialised against Blender — see JobRunner._lane_for.
# Kept as the name other modules import; the rule itself lives in the registry.
from .registry import LOCAL_PROVIDERS as _LOCAL_PROVIDERS  # noqa: E402,F401


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


#: P1-EVENT-002: every job transition, typed. `_execute` is the single choke
#: point all 13 job types pass through, so this table instruments all of them.
#: Severity is set HERE, by the emitter that knows what the transition means.
_TRANSITIONS: dict[str, tuple[str, str]] = {
    "queued":    ("job.queued",    "info"),
    "started":   ("job.started",   "info"),
    "succeeded": ("job.succeeded", "info"),
    "retrying":  ("job.retrying",  "warning"),
    "failed":    ("job.failed",    "error"),
    "resumed":   ("job.resumed",   "warning"),
}


class JobRunner:
    def __init__(
        self,
        job_store: Optional[JobStore] = None,
        project_store: Optional[ProjectStore] = None,
        ai_workers: Optional[int] = None,
        render_workers: Optional[int] = None,
        retry_delay: Optional[float] = None,
        role: str = "api",
    ):
        settings = get_settings()
        # P3-INFRA-001. `role` is "api" (the control plane) or "gpu_worker".
        # In external mode the control plane never runs GPU work: those jobs
        # wait in the database for a GPU worker to claim them.
        self.role = role
        self.worker_id = new_worker_id(role)
        self.external_gpu = settings.gpu_worker_mode.lower().strip() == "external"
        self.leases = leases_for_settings(settings)
        self.jobs = job_store or get_job_store()
        self.projects = project_store or get_project_store()
        self.retry_delay = settings.jobs_retry_delay_seconds if retry_delay is None else retry_delay
        self._pools = {
            JobLane.ai: ThreadPoolExecutor(
                max_workers=ai_workers or settings.jobs_ai_workers, thread_name_prefix="aether-ai"
            ),
            JobLane.render: ThreadPoolExecutor(
                max_workers=render_workers or settings.jobs_render_workers,
                thread_name_prefix="aether-render",
            ),
        }
        self._inflight = 0
        self._cv = threading.Condition()
        self._timers: set[threading.Timer] = set()
        self._stopping = threading.Event()
        self._started = False

    # ── events ───────────────────────────────────────────────────
    def _publish(self, job: Job, transition: str, message: str = "", *, duration_ms: int = 0,
                 payload: Optional[dict[str, Any]] = None) -> None:
        """One typed event per job transition, from the one place every
        transition passes through. A failure to write it is logged and
        swallowed: the event is the record of the work, and losing the record
        must never lose - or fail - the work."""
        event_type, severity = _TRANSITIONS[transition]
        try:
            self.jobs.add_event(
                job.project_id, job.type, transition, message, job_id=job.job_id, duration_ms=duration_ms,
                event_type=event_type, severity=severity, correlation_id=job.correlation_id,
                producer="jobs.runner", payload={"attempt": job.attempt, "max_attempts": job.max_attempts,
                                                  **(payload or {})},
            )
        except Exception as exc:                          # noqa: BLE001 - never fail the job
            log.warning("event.dropped", extra={"transition": transition, "type": job.type,
                                                "reason": f"{type(exc).__name__}: {exc}"})

    # ── lifecycle ────────────────────────────────────────────────
    def start(self) -> int:
        """Resume every job that was in flight when the process last stopped."""
        self._started = True
        resumed = 0
        if self.role == "api":
            # One control plane per data dir: any API lease not ours was left
            # by a previous process of this one that stopped mid-job. Without
            # this a crash would hold the GPU until the lease TTL ran out.
            try:
                from ..db import get_db

                get_db().execute("DELETE FROM gpu_leases WHERE worker_id LIKE 'api@%' AND worker_id != ?",
                                 (self.worker_id,))
            except Exception:                              # noqa: BLE001
                log.warning("could not clear stale API leases", exc_info=True)
        for job in self.jobs.unfinished():
            if self._leaves_to_worker(job):
                continue                     # the GPU worker resumes its own work
            if job.status == JobStatus.RUNNING:
                self._publish(
                    job, "resumed",
                    f"process restarted during attempt {job.attempt}; resuming from checkpoint "
                    f"'{job.checkpoint or 'none'}'", payload={"checkpoint": job.checkpoint},
                )
                self.jobs.update(job.job_id, status=JobStatus.RETRYING, worker_id="")
            self._submit(job.job_id, job.lane, job.resource_class)
            resumed += 1
        if resumed:
            log.info("Job runner resumed %d job(s)", resumed)
        return resumed

    def shutdown(self, wait: bool = False) -> None:
        self._stopping.set()
        for t in list(self._timers):
            t.cancel()
        for pool in self._pools.values():
            pool.shutdown(wait=wait, cancel_futures=True)

    # ── submission ───────────────────────────────────────────────
    def enqueue(self, project_id: str, type: str, params: Optional[dict[str, Any]] = None,
                created_by: str = "") -> Job:
        spec = get_spec(type)
        project = self.projects.get(project_id)  # raises ProjectNotFound

        # Who asked. Taken from the request context rather than from `params`,
        # which POST /projects/{id}/jobs lets the caller write wholesale. An
        # explicit argument still wins, for callers outside a request.
        if not created_by:
            from ..auth.authz import current_actor

            created_by = current_actor.get("")

        # P16 idempotency. A double-clicked "Generate 3D space" used to queue the
        # work twice: the render lane has one worker so those merely serialised,
        # but the `ai` lane has two, and two concurrent `scene_plan` jobs for one
        # project write the same planning files. Hand back the job already in
        # flight instead - the client polls a job id, so it cannot tell the
        # difference and ends up watching the run that is actually happening.
        #
        # Deliberately per (project, type) and in-flight ONLY: a finished job
        # never blocks a re-run, so `force` and genuine retries are unaffected.
        active = self.jobs.active_of_type(project_id, type)
        if active is not None:
            log.info("job.enqueue.deduped project=%s type=%s existing=%s status=%s",
                     project_id, type, active.job_id, active.status)
            return active

        job = self.jobs.create(
            project_id=project_id,
            type=type,
            lane=self._lane_for(spec),
            params=params,
            max_attempts=spec.max_attempts,
            created_by=created_by,
            # Copied, not looked up later: the runner binds log context before
            # it touches the project store, because a lookup that itself fails
            # is exactly when the ids matter.
            correlation_id=getattr(project, "correlation_id", "") or "",
            resource_class=resource_class_for(spec).value,
        )
        self._publish(job, "queued", payload={"lane": str(job.lane.value), "created_by": created_by,
                                              "resource_class": job.resource_class})
        self._submit(job.job_id, job.lane, job.resource_class)
        return job

    # -- P1-REPAIR-001: the outer loop's bound lives HERE ---------------------
    def repair_rounds_used(self, project_id: str) -> int:
        """Automatic repair rounds since the project's last ordinary job. A
        user action (any job with repair_round 0) starts a fresh budget; no
        amount of automatic activity can."""
        from ..db import get_db

        db = get_db()
        last_user = db.scalar(
            "SELECT MAX(rowid) FROM jobs WHERE project_id = ? AND COALESCE(repair_round, 0) = 0",
            (project_id,)) or 0
        used = db.scalar(
            "SELECT MAX(repair_round) FROM jobs WHERE project_id = ? AND repair_round > 0 AND rowid > ?",
            (project_id, last_user))
        return int(used or 0)

    def request_repair(self, project_id: str, type: str, params: Optional[dict[str, Any]] = None,
                       *, requested_by: str = "orchestrator") -> Optional[Job]:
        """Dispatch an automatic repair job, or refuse. The RUNNER numbers the
        round - whatever the caller put in `params` is discarded - and refuses
        once `repair_max_rounds` is reached, however often it is asked. A
        refusal is recorded; the caller must escalate."""
        cap = get_settings().repair_max_rounds
        spec = get_spec(type)
        project = self.projects.get(project_id)
        clean = {k: v for k, v in (params or {}).items() if k not in ("repair_round", "max_rounds")}
        next_round = self.repair_rounds_used(project_id) + 1
        if next_round > cap:
            try:
                self.jobs.add_event(project_id, type, "refused",
                                    f"automatic repair refused: {cap} of {cap} round(s) already used",
                                    event_type="repair.limit_reached", severity="warning", producer="jobs.runner",
                                    correlation_id=getattr(project, "correlation_id", "") or "",
                                    payload={"requested_by": requested_by, "cap": cap, "job_type": type})
            except Exception:                              # noqa: BLE001
                log.warning("repair.limit_reached event not recorded")
            return None
        job = self.jobs.create(
            project_id=project_id, type=type, lane=self._lane_for(spec), params=clean,
            max_attempts=spec.max_attempts, created_by=requested_by,
            correlation_id=getattr(project, "correlation_id", "") or "", repair_round=next_round,
            resource_class=resource_class_for(spec).value)
        self._publish(job, "queued", f"repair round {next_round} of {cap}",
                      payload={"lane": str(job.lane.value), "created_by": requested_by,
                               "repair_round": next_round, "max_rounds": cap})
        self.projects.set_stage(project_id, ProjectStage.REPAIRING)
        self._submit(job.job_id, job.lane, job.resource_class)
        return job

    def _lane_for(self, spec) -> JobLane:
        """Which pool a job belongs in.

        Normally the lane the handler registered. The exception is a LOCAL
        intelligence provider: it runs on the same GPU as Blender, and the ai
        lane has two threads while the render lane has one. Leaving an Ollama
        analysis on the ai lane would let two inferences and a render fight
        over the same 6 GB. Routing them to the render lane makes the existing
        single-thread pool the GPU mutex — no new locking, and the choice is
        recorded on the job row so a resume after restart lands correctly.
        """
        # P3-INFRA-001: the rule this method always applied now has a name,
        # `resource_class_for`. Any GPU class runs on the render lane, whose
        # single thread is still the in-process GPU mutex; the device lease
        # in `_execute` is what makes the bound hold across processes.
        if spec.lane is JobLane.render:
            return spec.lane
        rc = resource_class_for(spec)
        if rc.is_gpu:
            if spec.uses_intelligence and not spec.uses_local_gpu:
                log.info("routing %s to the render lane: %s runs on the GPU Blender uses",
                         spec.type, get_settings().intelligence_provider)
            return JobLane.render
        return spec.lane

    def _leaves_to_worker(self, job: Job) -> bool:
        """External mode, control plane, GPU job: not ours to run."""
        return (self.role == "api" and self.external_gpu
                and job.resource_class in (ResourceClass.GPU_INFERENCE.value, ResourceClass.GPU_RENDER.value))

    def _submit(self, job_id: str, lane: JobLane, resource_class: str = "") -> None:
        if (self.role == "api" and self.external_gpu
                and resource_class in (ResourceClass.GPU_INFERENCE.value, ResourceClass.GPU_RENDER.value)):
            # Left QUEUED in the database; a GPU worker claims it. The API
            # keeps serving whether or not one is running.
            return
        with self._cv:
            self._inflight += 1
        try:
            self._pools[lane].submit(self._run, job_id)
        except RuntimeError:
            # pool already shut down
            with self._cv:
                self._inflight -= 1
                self._cv.notify_all()

    def _schedule_retry(self, job_id: str, lane: JobLane, delay: float, resource_class: str = "") -> None:
        if self.external_gpu and resource_class in (ResourceClass.GPU_INFERENCE.value,
                                                    ResourceClass.GPU_RENDER.value):
            # Deferred through the database, not a timer in this process: the
            # retry must survive this worker stopping, and any worker may take it.
            not_before = datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat()
            self.jobs.update(job_id, not_before=not_before, worker_id="")
            return

        def fire() -> None:
            self._timers.discard(timer)
            with self._cv:
                self._inflight -= 1
                self._cv.notify_all()
            if not self._stopping.is_set():
                self._submit(job_id, lane, resource_class)

        timer = threading.Timer(delay, fire)
        timer.daemon = True
        self._timers.add(timer)
        with self._cv:
            self._inflight += 1
        timer.start()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until no job is running or waiting to retry (tests)."""
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._inflight > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cv.wait(remaining)
        return True

    # ── execution ────────────────────────────────────────────────
    def _run(self, job_id: str) -> None:
        # P0-OBSERVABILITY-001. Bound HERE, around the whole execution, rather
        # than inside _execute: a crash before the ids are set would produce
        # exactly the uncorrelated line somebody needs most. The `bind` context
        # manager restores the previous values on exit, so a failed job cannot
        # leave its ids attached to whatever this worker thread picks up next -
        # a log naming the wrong customer is worse than one naming none.
        try:
            job = self.jobs.get(job_id)
            project_id, correlation = job.project_id, job.correlation_id
        except Exception:                      # noqa: BLE001 - id lookup only
            project_id, correlation = "", ""
        with bind(project_id=project_id, job_id=job_id, correlation_id=correlation or None):
            self._run_bound(job_id)

    def run_claimed(self, job_id: str, slot: int) -> None:
        """A GPU worker runs a job it claimed, holding `slot`. Same log
        context and same execution as `_run`, minus the in-process pool."""
        try:
            job = self.jobs.get(job_id)
            project_id, correlation = job.project_id, job.correlation_id
        except Exception:                      # noqa: BLE001
            project_id, correlation = "", ""
        with bind(project_id=project_id, job_id=job_id, correlation_id=correlation or None):
            try:
                self._execute(job_id, slot=slot)
            except Exception:                  # pragma: no cover - last line of defence
                log.exception("job crashed outside the handler")

    def _run_bound(self, job_id: str) -> None:
        try:
            self._execute(job_id)
        except Exception:  # pragma: no cover - last line of defence
            log.exception("job crashed outside the handler")
        finally:
            with self._cv:
                self._inflight -= 1
                self._cv.notify_all()

    def _execute(self, job_id: str, slot: Optional[int] = None) -> None:
        """One attempt. A GPU job holds a device slot for the whole attempt.

        `slot` is passed by a GPU worker that already holds one (it takes the
        slot BEFORE claiming, so a claimed job always has a lease). In process,
        the attempt takes its own - waiting if the device is busy - so the
        bound holds even if the render pool were ever given a second thread.
        """
        job = self.jobs.get(job_id)
        if job.is_terminal or self._stopping.is_set():
            return
        rc = job.resource_class or resource_class_for(get_spec(job.type)).value
        is_gpu = rc in (ResourceClass.GPU_INFERENCE.value, ResourceClass.GPU_RENDER.value)
        own = is_gpu and slot is None
        if own:
            try:
                slot = self.leases.acquire(job_id, self.worker_id, stop=self._stopping)
            except LeaseTimeout:
                return                                   # stopping; the job stays queued
        try:
            self._execute_attempt(job_id, rc, slot if is_gpu else None)
        finally:
            if own and slot is not None:
                self.leases.release(slot, job_id)

    def _execute_attempt(self, job_id: str, rc: str, slot: Optional[int]) -> None:
        job = self.jobs.get(job_id)
        if job.is_terminal or self._stopping.is_set():
            return
        spec = get_spec(job.type)
        project = self.projects.get(job.project_id)
        attempt = job.attempt + 1
        job = self.jobs.update(
            job_id, status=JobStatus.RUNNING, attempt=attempt, started_at=_now(), error=""
        )
        ctx = JobContext(job, project, self.jobs, self.projects)
        self.jobs.update(job_id, log_path=str(ctx.log_path))
        self._publish(job, "started", f"attempt {attempt}/{job.max_attempts}",
                      payload={"checkpoint": job.checkpoint})
        if spec.stage_running is not None:
            self.projects.set_stage(job.project_id, spec.stage_running)

        # P16 observability: one line per job transition, carrying the two ids
        # needed to follow a single generation across the whole pipeline. The
        # per-project `events` table already records stage and status; this is
        # the server-side half, so a log file alone is enough to trace a run.
        # Ids only - never a brief, an image, a prompt or a key.
        # The ids are already on every line (see _run); this carries the rest.
        log.info("job.start", extra={
            "type": job.type, "lane": str(job.lane),
            "attempt": attempt, "max_attempts": job.max_attempts,
        })

        # P3-OBSERVABILITY-001: one span per attempt, in the run's trace. Held
        # open through `_supervise` so the agents' model calls nest under it.
        spans = ExitStack()
        span = spans.enter_context(job_span(
            job.type, attempt=attempt, max_attempts=job.max_attempts,
            lane=str(getattr(job.lane, "value", job.lane)), resource_class=rc))
        # P3-INFRA-001: what this attempt used, measured while it runs.
        monitor = JobMonitor(job, attempt, rc, self.worker_id,
                             device=self.leases.device if slot is not None else "", slot=slot,
                             sample_seconds=get_settings().gpu_job_sample_seconds)
        if slot is not None:
            monitor.watch_lease(self.leases)
        monitor.start()
        outcome = "crashed"
        ctx.start_stage_clock()
        t0 = time.monotonic()
        try:
            result = spec.handler(ctx) or {}
            outcome = "succeeded"
            span.set_attribute("allure.outcome", "succeeded")
            duration_ms = int((time.monotonic() - t0) * 1000)
            log.info("job.succeeded", extra={
                "type": job.type,
                "duration_ms": duration_ms,
                # Ids only. `result` can contain anything a handler returns, so
                # named keys are copied out rather than the dict logged.
                **{k: result[k] for k in ("scene_id", "scene_version")
                   if isinstance(result, dict) and k in result},
            })
            self.jobs.update(job_id, status=JobStatus.SUCCEEDED, result=result, finished_at=_now())
            self._publish(job, "succeeded", duration_ms=duration_ms, payload={
                k: result[k] for k in ("scene_id", "scene_version")
                if isinstance(result, dict) and k in result})
            if spec.stage_done is not None:
                self.projects.set_stage(job.project_id, spec.stage_done)
        except Exception as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            error = f"{type(exc).__name__}: {exc}"
            # P1-VALIDATOR-003: every job failure names its category.
            try:
                from ..supervisor.classify import from_exception

                failure = from_exception(exc, job_type=job.type).as_payload()
            except Exception:                              # noqa: BLE001
                failure = {}
            mark_failed(span, exc, str(failure.get("failure_category", "")))
            ctx.log.error("attempt %d failed: %s\n%s", attempt, error, traceback.format_exc())
            log.error("job.failed project=%s job=%s type=%s attempt=%d/%d ms=%d reason=%s",
                      job.project_id, job_id, job.type, attempt, job.max_attempts,
                      duration_ms, error)
            if attempt < job.max_attempts and not self._stopping.is_set():
                outcome = "retrying"
                span.set_attribute("allure.outcome", "retrying")
                self.jobs.update(job_id, status=JobStatus.RETRYING, error=error)
                self._publish(
                    job, "retrying",
                    f"{error} — retry {attempt + 1}/{job.max_attempts} from checkpoint "
                    f"'{ctx.job.checkpoint or 'none'}'",
                    duration_ms=duration_ms,
                    payload={"error": error, "checkpoint": ctx.job.checkpoint, "next_attempt": attempt + 1, **failure},
                )
                self._schedule_retry(job_id, job.lane, self.retry_delay * attempt, rc)
            else:
                outcome = "failed"
                self.jobs.update(job_id, status=JobStatus.FAILED, error=error, finished_at=_now())
                self._publish(job, "failed", error, duration_ms=duration_ms,
                              payload={"error": error, "project_stage": ProjectStage.FAILED.value, **failure})
                self.projects.set_stage(job.project_id, ProjectStage.FAILED)
        finally:
            run = monitor.finish(outcome)
            if run.get("vram_peak_mb") is not None:
                span.set_attribute("allure.gpu.peak_vram_mb", run["vram_peak_mb"])
            if run.get("gpu_util_mean") is not None:
                span.set_attribute("allure.gpu.utilization_pct", run["gpu_util_mean"])
            ctx.close()
            try:
                job_now = self.jobs.get(job_id)
                if job_now.is_terminal:
                    self._supervise(job_now.project_id, job_now.type, job_now.status, job_now)
            finally:
                spans.close()

    def _supervise(self, project_id: str, job_type: str = "", status: Any = None, job: Optional[Job] = None) -> None:
        """P1-WATCHER-001: the Watcher looks at the stream after a job ends.
        Advisory (design.md §21.6): it cannot fail, delay-fail or alter the job
        it follows, and SUPERVISOR_ENABLED=false removes it entirely."""
        if not get_settings().supervisor_enabled:
            return
        try:
            from ..supervisor.watcher import watch_project

            found = watch_project(project_id, new_only=True)
            # P1-VALIDATOR-002: after a plan or a build has produced something
            # to verify. Independent of the Watcher: it reads artifacts, not events.
            if job_type in ("scene_plan", "build", "repair_scene", "check_scene", "verify") and status == JobStatus.SUCCEEDED:
                from ..supervisor.validator import validate_project

                verdicts = validate_project(project_id)
                if verdicts:
                    log.info("supervisor.validator", extra={"verdicts": sorted({v.status for v in verdicts})})
                # P1-ORCHESTRATOR-001: decide on the verdicts; the runner's own
                # `request_repair` holds the bound on what it may dispatch.
                if job is not None:
                    from ..supervisor.orchestrator import orchestrate_project

                    decided = orchestrate_project(project_id, job, verdicts, found)
                    if decided and decided.get("decision") != "CONTINUE":
                        log.info("supervisor.orchestrator", extra={"decision": decided.get("decision")})
            if found:
                log.info("supervisor.watcher", extra={"observations": len(found),
                                                      "anomalies": sorted({o.anomaly_type for o in found})})
        except Exception:                                  # noqa: BLE001
            log.exception("supervisor failed; the job it followed is unaffected")


_runner: Optional[JobRunner] = None
_lock = threading.Lock()


def get_runner() -> JobRunner:
    global _runner
    with _lock:
        if _runner is None:
            _runner = JobRunner()
        return _runner


def reset_runner() -> None:
    global _runner
    with _lock:
        if _runner is not None:
            _runner.shutdown(wait=False)
        _runner = None
