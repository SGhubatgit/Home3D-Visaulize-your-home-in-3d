"""The GPU worker: a separate process that runs GPU jobs (P3-INFRA-001).

    python -m app.worker            # serve until stopped
    python -m app.worker --once     # run at most one job, then exit (tests)

With `GPU_WORKER_MODE=external` the API process never runs GPU work: those
jobs wait in the database and this process claims them. Start it by hand, or
leave `GPU_WORKER_AUTOSTART=true` and the API starts and supervises one for
this machine - so a project still runs with no process started by hand,
while the API itself keeps serving if the worker is down (jobs just queue).

A worker takes a device slot FIRST and only then claims a job, so a claimed
job always holds a lease. That ordering is what makes orphan recovery safe: a
job that is claimed but has no lease - neither its own nor its worker's - was
held by a worker that died, and is handed back.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .core.config import get_settings
from .core.logging import configure_logging
from .db.sqlite import get_db
from .jobs.runner import JobRunner
from .jobs.schema import JobStatus, ResourceClass

log = logging.getLogger("aether.worker")

GPU_CLASSES = [ResourceClass.GPU_INFERENCE.value, ResourceClass.GPU_RENDER.value]


class GpuWorker:
    def __init__(self, runner: Optional[JobRunner] = None, poll_seconds: Optional[float] = None):
        self.runner = runner or JobRunner(role="gpu_worker")
        self.leases = self.runner.leases
        self.worker_id = self.runner.worker_id
        self.poll = get_settings().gpu_worker_poll_seconds if poll_seconds is None else poll_seconds
        self._stop = threading.Event()
        self.ran = 0

    def reclaim_orphans(self) -> int:
        """Hand back GPU jobs claimed by a worker that holds no lease any more."""
        db = get_db()
        marks = ",".join("?" * len(GPU_CLASSES))
        rows = db.query(
            f"SELECT job_id, status, worker_id FROM jobs WHERE worker_id != '' AND resource_class IN ({marks}) "
            "AND status IN ('QUEUED','RUNNING','RETRYING') "
            "AND job_id NOT IN (SELECT job_id FROM gpu_leases) "
            "AND worker_id NOT IN (SELECT worker_id FROM gpu_leases)", tuple(GPU_CLASSES))
        for r in rows:
            job = self.runner.jobs.get(r["job_id"])
            if job.status == JobStatus.RUNNING:
                self.runner._publish(job, "resumed", f"worker {r['worker_id']} stopped during attempt "
                                     f"{job.attempt}; resuming from checkpoint '{job.checkpoint or 'none'}'",
                                     payload={"checkpoint": job.checkpoint, "previous_worker": r["worker_id"]})
            self.runner.jobs.update(job.job_id, worker_id="",
                                    status=JobStatus.RETRYING if job.status == JobStatus.RUNNING else job.status)
            log.warning("worker.orphan.reclaimed job=%s from=%s", job.job_id, r["worker_id"])
        return len(rows)

    def run_once(self) -> bool:
        """At most one job. True when one ran."""
        slot = self.leases.try_acquire(f"idle:{self.worker_id}", self.worker_id)
        if slot is None:
            return False                                   # device full; someone else is working
        try:
            job = self.runner.jobs.claim_next(GPU_CLASSES, self.worker_id)
            if job is None:
                return False
            self.leases.assign(slot, self.worker_id, job.job_id)
            log.info("worker.claimed job=%s type=%s slot=%d", job.job_id, job.type, slot)
            self.runner.run_claimed(job.job_id, slot)
            self.runner.jobs.release_claim(job.job_id, self.worker_id)
            self.ran += 1
            return True
        finally:
            self.leases.release_slot(slot, self.worker_id)

    def serve(self, *, once: bool = False) -> None:
        log.info("worker.up id=%s device=%s slots=%d", self.worker_id, self.leases.device, self.leases.slots)
        last_reclaim = 0.0
        try:
            while not self._stop.is_set():
                if time.monotonic() - last_reclaim > 30:
                    self.reclaim_orphans()
                    last_reclaim = time.monotonic()
                ran = self.run_once()
                if once and ran:
                    return
                if not ran:
                    self._stop.wait(self.poll)
        finally:
            handed = self.runner.jobs.release_worker(self.worker_id)
            if handed:
                log.info("worker.down handed back %d job(s)", handed)

    def stop(self) -> None:
        self._stop.set()
        self.runner._stopping.set()


# ── the API's supervisor for a local worker ──────────────────────────────

class WorkerProcess:
    """Keeps one local `python -m app.worker` alive while the API runs."""

    def __init__(self, backoff_seconds: float = 5.0):
        self.backoff = backoff_seconds
        self.proc: Optional[subprocess.Popen] = None
        self.restarts = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="gpu-worker-supervisor", daemon=True)
        self._thread.start()

    def _spawn(self) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=str(Path(__file__).resolve().parent.parent),
                                env=dict(os.environ))

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.proc = self._spawn()
            log.info("gpu worker started pid=%s", self.proc.pid)
            while self.proc.poll() is None and not self._stop.is_set():
                self._stop.wait(1.0)
            if self._stop.is_set():
                break
            self.restarts += 1
            log.warning("gpu worker exited code=%s; restarting in %.0fs", self.proc.returncode, self.backoff)
            self._stop.wait(self.backoff)

    def stop(self, timeout: float = 15.0) -> None:
        self._stop.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Allure GPU worker")
    parser.add_argument("--once", action="store_true", help="run at most one job, then exit")
    args = parser.parse_args(argv)
    configure_logging()
    get_db()
    worker = GpuWorker()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: worker.stop())
        except (ValueError, OSError):                      # not the main thread / unsupported
            pass
    worker.serve(once=args.once)
    return 0


if __name__ == "__main__":
    sys.exit(main())
