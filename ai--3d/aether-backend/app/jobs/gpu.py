"""GPU device leases and per-job resource records (P3-INFRA-001).

Two things the task asks for, kept out of the runner so both execution modes
share them:

**A bound on per-device concurrency.** `DeviceLeases` keeps one row per busy
slot in `gpu_leases`, and the table's primary key `(device, slot)` is what
enforces the bound: a third job cannot hold a slot of a two-slot device, no
matter which thread or which process asks. The single-worker render pool
used to be the only GPU mutex, which held only while everything ran in one
process with that pool size; the lease holds across processes and against a
misconfigured pool. Measured, the failure it prevents: two analyses and a
render overlapped on one card for 11 minutes.

**What each attempt actually used.** `JobMonitor` samples the card while a
job runs (utilisation, memory) and writes one `job_runs` row: start, end,
duration, outcome, GPU utilisation, peak VRAM, credits. Sizing then derives
from these rows (`scripts/gpu_sizing.py`), not from a spec sheet.

No GPU price is assumed. The task forbids it without a cited, dated source,
so `est_cost_usd` stays empty with a note, and GPU-seconds are recorded so a
price can be applied later.
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..db.sqlite import get_db

log = logging.getLogger("aether.jobs.gpu")

COST_NOTE = ("no GPU price applied: task P3-INFRA-001 forbids assuming one without a cited, dated source; "
             "duration and GPU-seconds are recorded so a price can be applied later")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_worker_id(role: str) -> str:
    return f"{role}@{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class LeaseTimeout(Exception):
    """No slot became free in time."""


class DeviceLeases:
    """Slots of one device, held in the database (see the module docstring)."""

    def __init__(self, device: str, slots: int, ttl_seconds: float = 120.0):
        self.device = device
        self.slots = max(1, int(slots))
        self.ttl = ttl_seconds

    def try_acquire(self, job_id: str, worker_id: str) -> Optional[int]:
        """A free slot, or None. Expired leases (a dead holder) are reclaimed first."""
        stale = (datetime.now(timezone.utc) - timedelta(seconds=self.ttl)).isoformat()
        now = _now()
        with get_db().tx() as c:
            expired = c.execute("DELETE FROM gpu_leases WHERE device = ? AND heartbeat_at < ?",
                                (self.device, stale)).rowcount
            if expired:
                log.warning("gpu.lease.expired device=%s count=%d", self.device, expired)
            for slot in range(self.slots):
                cur = c.execute("INSERT OR IGNORE INTO gpu_leases(device, slot, job_id, worker_id, acquired_at, "
                                "heartbeat_at) VALUES (?,?,?,?,?,?)", (self.device, slot, job_id, worker_id, now, now))
                if cur.rowcount == 1:
                    return slot
        return None

    def acquire(self, job_id: str, worker_id: str, *, timeout: float = 3600.0, poll: float = 0.5,
                stop: Optional[threading.Event] = None) -> int:
        deadline = time.monotonic() + timeout
        while True:
            slot = self.try_acquire(job_id, worker_id)
            if slot is not None:
                return slot
            if (stop is not None and stop.is_set()) or time.monotonic() >= deadline:
                raise LeaseTimeout(f"{self.device}: no free slot of {self.slots} for {job_id}")
            time.sleep(poll)

    def heartbeat(self, slot: int, job_id: str) -> None:
        get_db().execute("UPDATE gpu_leases SET heartbeat_at = ? WHERE device = ? AND slot = ? AND job_id = ?",
                         (_now(), self.device, slot, job_id))

    def release(self, slot: int, job_id: str) -> None:
        get_db().execute("DELETE FROM gpu_leases WHERE device = ? AND slot = ? AND job_id = ?",
                         (self.device, slot, job_id))

    def assign(self, slot: int, worker_id: str, job_id: str) -> None:
        """A slot taken while idle now belongs to the job just claimed."""
        get_db().execute("UPDATE gpu_leases SET job_id = ?, heartbeat_at = ? WHERE device = ? AND slot = ? "
                         "AND worker_id = ?", (job_id, _now(), self.device, slot, worker_id))

    def release_slot(self, slot: int, worker_id: str) -> None:
        get_db().execute("DELETE FROM gpu_leases WHERE device = ? AND slot = ? AND worker_id = ?",
                         (self.device, slot, worker_id))

    def held(self) -> list[dict[str, Any]]:
        return [dict(r) for r in get_db().query("SELECT * FROM gpu_leases WHERE device = ? ORDER BY slot",
                                                (self.device,))]


def leases_for_settings(settings) -> DeviceLeases:
    return DeviceLeases(settings.gpu_device, settings.gpu_slots_per_device, settings.gpu_lease_ttl_seconds)


# ── measuring one job ────────────────────────────────────────────────────

def _smi() -> Optional[str]:
    return shutil.which("nvidia-smi")


def read_gpu(tool: Optional[str]) -> Optional[tuple[float, float]]:
    """(utilisation %, memory used MB) of GPU 0, or None."""
    if not tool:
        return None
    try:
        out = subprocess.run([tool, "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout.strip().splitlines()
        util, used = (float(p) for p in out[0].split(",")[:2])
        return util, used
    except Exception:                                      # noqa: BLE001
        return None


class JobMonitor:
    """Samples the GPU during one attempt, then records it in `job_runs`."""

    def __init__(self, job, attempt: int, resource_class: str, worker_id: str, *, device: str = "",
                 slot: Optional[int] = None, sample_seconds: float = 1.0, reader=read_gpu):
        self.job, self.attempt, self.resource_class = job, attempt, resource_class
        self.worker_id, self.device, self.slot = worker_id, device, slot
        self.interval = sample_seconds
        self._reader = reader
        self._tool = _smi()
        self._samples: list[tuple[float, float]] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lease: Optional[DeviceLeases] = None
        self.baseline: Optional[float] = None

    def watch_lease(self, leases: DeviceLeases) -> None:
        self._lease = leases

    def start(self) -> "JobMonitor":
        self.started_at, self.started_ns, self._t0 = _now(), time.time_ns(), time.monotonic()
        self._bytes_before = _project_bytes(self.job.project_id)
        if self.resource_class.startswith("GPU"):
            first = self._reader(self._tool)
            if first is not None:
                self.baseline = first[1]
                self._samples.append(first)
            self._thread = threading.Thread(target=self._loop, name=f"gpu-monitor-{self.job.job_id}", daemon=True)
            self._thread.start()
        return self

    def _loop(self) -> None:
        beats = 0
        while not self._stop.wait(self.interval):
            s = self._reader(self._tool)
            if s is not None:
                self._samples.append(s)
            beats += 1
            # keep the lease alive while the job runs (every ~10 samples)
            if self._lease is not None and self.slot is not None and beats % 10 == 0:
                try:
                    self._lease.heartbeat(self.slot, self.job.job_id)
                except Exception:                          # noqa: BLE001
                    pass

    def finish(self, outcome: str) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 6)
        ended_ns = time.time_ns()
        duration_ms = int((time.monotonic() - self._t0) * 1000)
        utils = [u for u, _ in self._samples]
        mems = [m for _, m in self._samples]
        torch_peak = _torch_peak_mb()
        row = {
            "run_id": "run_" + uuid.uuid4().hex[:12], "job_id": self.job.job_id, "project_id": self.job.project_id,
            "job_type": self.job.type, "attempt": self.attempt, "resource_class": self.resource_class,
            "worker_id": self.worker_id, "device": self.device, "slot": self.slot,
            "started_at": self.started_at, "ended_at": _now(), "started_ns": self.started_ns, "ended_ns": ended_ns,
            "duration_ms": duration_ms, "outcome": outcome, "gpu_samples": len(self._samples),
            "gpu_util_mean": round(sum(utils) / len(utils), 1) if utils else None,
            "gpu_util_peak": max(utils) if utils else None,
            "vram_baseline_mb": self.baseline, "vram_peak_mb": max(mems) if mems else None,
            "torch_peak_mb": torch_peak, "credits": _credits_for(self.job.job_id),
            "est_cost_usd": None, "cost_note": COST_NOTE,
        }
        try:
            keys = ",".join(row)
            get_db().execute(f"INSERT INTO job_runs({keys}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        except Exception:                                  # noqa: BLE001 - a record never fails the job
            log.warning("job_runs row not recorded for %s", self.job.job_id, exc_info=True)
        self._record_costs(row)
        return row

    def _record_costs(self, row: dict[str, Any]) -> None:
        """P3-COST-001: GPU time and storage written, as cost events."""
        from ..costs.events import record_cost

        common = {"job_id": self.job.job_id, "stage": self.job.type, "entity_id": row["run_id"],
                  "source": "job_runs"}
        try:
            if self.resource_class in ("GPU_INFERENCE", "GPU_RENDER"):
                record_cost(self.job.project_id, "render" if self.resource_class == "GPU_RENDER" else "gpu",
                            "gpu_seconds", round(row["duration_ms"] / 1000, 3), provider="local",
                            model=self.device or "gpu", **common)
            grown = _project_bytes(self.job.project_id) - getattr(self, "_bytes_before", 0)
            if grown > 0:
                record_cost(self.job.project_id, "storage", "bytes", grown, provider="local-disk", **common)
        except Exception:                                  # noqa: BLE001
            log.warning("cost events not recorded for %s", self.job.job_id, exc_info=True)


def _project_bytes(project_id: str) -> int:
    """Bytes in the project's folder. A walk of a few hundred files; a project
    folder that cannot be read counts as 0, never as an error."""
    try:
        from ..projects.layout import project_dir

        total = 0
        stack = [str(project_dir(project_id))]
        while stack:
            for entry in os.scandir(stack.pop()):
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    # os.stat, not entry.stat(): on Windows the latter is the
                    # directory listing's cached size, which does not move for a
                    # file still open for writing - such as the job's own log.
                    total += os.stat(entry.path).st_size
        return total
    except Exception:                                      # noqa: BLE001
        return 0


def _torch_peak_mb() -> Optional[float]:
    """Peak memory torch allocated in THIS process, if torch is already loaded
    and on CUDA. Never imports torch: a CPU job must not pay for it."""
    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_available() and torch.cuda.is_initialized():
            peak = torch.cuda.max_memory_allocated() / 2 ** 20
            torch.cuda.reset_peak_memory_stats()
            return round(peak, 1)
    except Exception:                                      # noqa: BLE001
        return None
    return None


def _credits_for(job_id: str) -> int:
    try:
        return int(get_db().scalar("SELECT COALESCE(SUM(credits), 0) FROM spend_records WHERE job_id = ?",
                                   (job_id,)) or 0)
    except Exception:                                      # noqa: BLE001
        return 0


def max_overlap(device: str, since_ns: int = 0) -> int:
    """The most attempts that ever ran on `device` at the same instant,
    from `job_runs` - the measurement behind the concurrency criterion."""
    rows = get_db().query("SELECT started_ns, ended_ns FROM job_runs WHERE device = ? AND started_ns >= ?",
                          (device, since_ns))
    points = sorted([(r["started_ns"], 1) for r in rows] + [(r["ended_ns"], -1) for r in rows],
                    key=lambda p: (p[0], p[1]))           # an end before a start at the same instant
    live = peak = 0
    for _, step in points:
        live += step
        peak = max(peak, live)
    return peak
