"""P3-INFRA-001: the control plane apart from GPU workers.

Acceptance criteria, each pinned here:
- the API serves requests with no GPU worker running; GPU jobs queue
- per-device GPU concurrency never exceeds its worker count (slots)
- workers report start, end, duration, GPU utilisation, peak VRAM, outcome
  and estimated cost
- the single-node, in-process behaviour is preserved as the degenerate case
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.jobs import JobRunner, JobStatus, get_job_store
from app.jobs.gpu import COST_NOTE, DeviceLeases, JobMonitor, max_overlap
from app.jobs.registry import get_spec, resource_class_for
from app.jobs.schema import ResourceClass
from app.projects import get_project_store

BACKEND = Path(__file__).resolve().parent.parent


def _settings(monkeypatch, **env):
    from app.core import config

    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    config.get_settings.cache_clear()
    return config.get_settings()


def _project(name="GPU flat"):
    return get_project_store().create(name=name)


def _runs(job_id=None):
    from app.db.sqlite import get_db

    if job_id:
        return [dict(r) for r in get_db().query("SELECT * FROM job_runs WHERE job_id = ? ORDER BY started_ns", (job_id,))]
    return [dict(r) for r in get_db().query("SELECT * FROM job_runs ORDER BY started_ns")]


def _wait(pred, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return False


# ── resource classes ─────────────────────────────────────────────────────

def test_every_job_type_has_the_resource_class_it_really_needs(env, monkeypatch):
    s = _settings(monkeypatch, INTELLIGENCE_PROVIDER="ollama", SCENE_IMAGE_ENABLED="true")
    rc = lambda t: resource_class_for(get_spec(t), s)              # noqa: E731
    assert rc("build") is ResourceClass.GPU_RENDER and rc("preview") is ResourceClass.GPU_RENDER
    assert rc("analyze") is ResourceClass.GPU_INFERENCE             # Stable Diffusion + local model
    assert rc("element_images") is ResourceClass.GPU_INFERENCE
    assert rc("repaint_room") is ResourceClass.GPU_INFERENCE
    assert rc("scene_plan") is ResourceClass.GPU_INFERENCE          # the local model reasons
    assert rc("generate_elements") is ResourceClass.EXTERNAL_API    # Meshy's GPUs, not ours
    assert rc("generate_assets") is ResourceClass.EXTERNAL_API
    assert rc("noop") is ResourceClass.CPU and rc("check_scene") is ResourceClass.CPU


def test_a_cloud_provider_makes_the_same_reasoning_network_bound(env, monkeypatch):
    s = _settings(monkeypatch, INTELLIGENCE_PROVIDER="gemini", SCENE_IMAGE_ENABLED="false")
    assert resource_class_for(get_spec("scene_plan"), s) is ResourceClass.EXTERNAL_API
    assert resource_class_for(get_spec("analyze"), s) is ResourceClass.EXTERNAL_API
    assert resource_class_for(get_spec("build"), s) is ResourceClass.GPU_RENDER


def test_the_class_is_recorded_on_the_job_and_gpu_classes_keep_the_render_lane(env):
    runner = JobRunner(retry_delay=0)
    gpu = runner.enqueue(_project().project_id, "gpu_probe", {"seconds": 0})
    cpu = runner.enqueue(_project("b").project_id, "noop", {"steps": 1, "sleep": 0})
    assert runner.wait_idle(20)
    runner.shutdown()
    assert get_job_store().get(gpu.job_id).resource_class == "GPU_INFERENCE"
    assert gpu.lane.value == "render" and cpu.lane.value == "ai"
    assert get_job_store().get(cpu.job_id).resource_class == "CPU"


# ── the degenerate case: one process, as before ──────────────────────────

def test_in_process_a_gpu_job_runs_holds_a_lease_and_releases_it(env):
    runner = JobRunner(retry_delay=0)
    job = runner.enqueue(_project().project_id, "gpu_probe", {"seconds": 0.05})
    assert runner.wait_idle(20)
    runner.shutdown()
    assert get_job_store().get(job.job_id).status == JobStatus.SUCCEEDED
    [run] = _runs(job.job_id)
    assert (run["device"], run["slot"], run["outcome"]) == ("cuda:0", 0, "succeeded")
    assert run["worker_id"].startswith("api@")
    assert DeviceLeases("cuda:0", 1).held() == []                  # released


def test_a_cpu_job_takes_no_lease_but_is_still_recorded(env):
    runner = JobRunner(retry_delay=0)
    job = runner.enqueue(_project().project_id, "noop", {"steps": 1, "sleep": 0})
    assert runner.wait_idle(20)
    runner.shutdown()
    [run] = _runs(job.job_id)
    assert run["device"] == "" and run["slot"] is None and run["resource_class"] == "CPU"


# ── leases: the bound itself ─────────────────────────────────────────────

def test_a_device_never_hands_out_more_slots_than_it_has(env):
    leases = DeviceLeases("cuda:0", slots=2)
    assert leases.try_acquire("j1", "w") == 0
    assert leases.try_acquire("j2", "w") == 1
    assert leases.try_acquire("j3", "w") is None
    leases.release(0, "j1")
    assert leases.try_acquire("j3", "w") == 0


def test_a_lease_whose_holder_stopped_heartbeating_is_taken_over(env):
    from app.db.sqlite import get_db

    leases = DeviceLeases("cuda:0", slots=1, ttl_seconds=60)
    assert leases.try_acquire("dead_job", "dead_worker") == 0
    old = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    get_db().execute("UPDATE gpu_leases SET heartbeat_at = ?", (old,))
    assert leases.try_acquire("new_job", "w") == 0
    assert [r["job_id"] for r in leases.held()] == ["new_job"]


@pytest.mark.parametrize("slots,threads", [(1, 4), (2, 4)])
def test_per_device_concurrency_never_exceeds_the_slots_even_with_more_threads(env, monkeypatch, slots, threads):
    """The 11-minute overlap: the pool size is NOT the bound any more, the lease is."""
    _settings(monkeypatch, GPU_SLOTS_PER_DEVICE=slots)
    runner = JobRunner(retry_delay=0, render_workers=threads)
    for i in range(8):
        runner.enqueue(_project(f"p{i}").project_id, "gpu_probe", {"seconds": 0.15})
    assert runner.wait_idle(60)
    runner.shutdown()
    assert len(_runs()) == 8 and all(r["outcome"] == "succeeded" for r in _runs())
    assert max_overlap("cuda:0") == slots                          # reached, never exceeded


def test_max_overlap_counts_touching_intervals_as_sequential(env):
    from app.db.sqlite import get_db

    for i, (a, b) in enumerate([(0, 10), (10, 20), (5, 15)]):
        get_db().execute("INSERT INTO job_runs(run_id, job_id, project_id, job_type, attempt, device, started_at, "
                         "ended_at, started_ns, ended_ns, duration_ms, outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (f"r{i}", f"j{i}", "p", "t", 1, "cuda:0", "", "", a, b, 0, "succeeded"))
    assert max_overlap("cuda:0") == 2


# ── external mode: the API runs no GPU work ──────────────────────────────

def test_the_api_queues_gpu_jobs_and_keeps_running_everything_else(env, monkeypatch):
    _settings(monkeypatch, GPU_WORKER_MODE="external")
    api = JobRunner(retry_delay=0)
    gpu = api.enqueue(_project().project_id, "gpu_probe", {"seconds": 0})
    cpu = api.enqueue(_project("c").project_id, "noop", {"steps": 1, "sleep": 0})
    assert api.wait_idle(20)
    time.sleep(0.3)
    api.shutdown()
    assert get_job_store().get(cpu.job_id).status == JobStatus.SUCCEEDED
    assert get_job_store().get(gpu.job_id).status == JobStatus.QUEUED    # waiting for a worker


def test_the_api_serves_with_no_gpu_worker_running(env, monkeypatch):
    """Cold pool: requests answer, the GPU job is accepted and queues."""
    _settings(monkeypatch, GPU_WORKER_MODE="external", GPU_WORKER_AUTOSTART="false")
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.conftest import sign_in_admin

    with TestClient(app) as c:
        sign_in_admin(c)
        assert c.get("/api/health").status_code == 200
        pid = c.post("/api/projects", json={"name": "Cold pool"}).json()["project"]["project_id"]
        job = c.post(f"/api/projects/{pid}/jobs", json={"type": "gpu_probe", "params": {"seconds": 0}}).json()["job"]
        time.sleep(0.5)
        polled = c.get(f"/api/jobs/{job['job_id']}").json()["data"]["job"]
        assert (polled["status"], polled["resource_class"], polled["worker_id"]) == ("QUEUED", "GPU_INFERENCE", "")
        assert c.get(f"/api/projects/{pid}").status_code == 200


def test_a_worker_claims_runs_and_releases(env, monkeypatch):
    from app.worker import GpuWorker

    _settings(monkeypatch, GPU_WORKER_MODE="external")
    job = JobRunner(retry_delay=0).enqueue(_project().project_id, "gpu_probe", {"seconds": 0.05})
    worker = GpuWorker(poll_seconds=0.01)
    assert worker.run_once() is True
    done = get_job_store().get(job.job_id)
    assert done.status == JobStatus.SUCCEEDED and done.worker_id == ""
    assert _runs(job.job_id)[0]["worker_id"] == worker.worker_id
    assert DeviceLeases("cuda:0", 1).held() == []
    assert worker.run_once() is False                               # nothing left


def test_a_gpu_retry_waits_in_the_database_and_any_worker_can_take_it(env, monkeypatch):
    from app.worker import GpuWorker

    _settings(monkeypatch, GPU_WORKER_MODE="external")
    job = JobRunner(retry_delay=0).enqueue(_project().project_id, "gpu_probe", {"seconds": 0, "fail": True})
    first = GpuWorker(runner=JobRunner(retry_delay=30, role="gpu_worker"), poll_seconds=0.01)
    assert first.run_once()
    waiting = get_job_store().get(job.job_id)
    assert waiting.status == JobStatus.RETRYING and waiting.worker_id == "" and waiting.not_before
    assert first.run_once() is False                                # not before its time
    from app.db.sqlite import get_db

    get_db().execute("UPDATE jobs SET not_before = '' WHERE job_id = ?", (job.job_id,))
    second = GpuWorker(poll_seconds=0.01)
    assert second.run_once()
    assert get_job_store().get(job.job_id).status == JobStatus.FAILED   # fail=True every attempt
    assert [r["outcome"] for r in _runs(job.job_id)] == ["retrying", "failed"]
    assert {r["worker_id"] for r in _runs(job.job_id)} == {first.worker_id, second.worker_id}


def test_two_workers_on_one_single_slot_device_never_overlap(env, monkeypatch):
    from app.worker import GpuWorker

    _settings(monkeypatch, GPU_WORKER_MODE="external")
    api = JobRunner(retry_delay=0)
    ids = [api.enqueue(_project(f"w{i}").project_id, "gpu_probe", {"seconds": 0.1}).job_id for i in range(6)]
    workers = [GpuWorker(poll_seconds=0.01) for _ in range(2)]
    threads = [threading.Thread(target=w.serve) for w in workers]
    for t in threads:
        t.start()
    assert _wait(lambda: all(get_job_store().get(i).status == JobStatus.SUCCEEDED for i in ids), 30)
    for w in workers:
        w.stop()
    for t in threads:
        t.join(5)
    assert max_overlap("cuda:0") == 1
    assert sum(w.ran for w in workers) == 6


def test_a_job_another_worker_holds_is_never_claimed_twice(env, monkeypatch):
    _settings(monkeypatch, GPU_WORKER_MODE="external")
    job = JobRunner(retry_delay=0).enqueue(_project().project_id, "gpu_probe", {"seconds": 0})
    store = get_job_store()
    assert store.claim_next(["GPU_INFERENCE"], "worker_a").job_id == job.job_id
    assert store.claim_next(["GPU_INFERENCE"], "worker_b") is None
    assert store.get(job.job_id).worker_id == "worker_a"
    store.release_claim(job.job_id, "worker_b")                     # not b's to release
    assert store.get(job.job_id).worker_id == "worker_a"
    # a held job at the head of the queue does not block the free ones behind it
    newer = JobRunner(retry_delay=0).enqueue(_project("newer").project_id, "gpu_probe", {"seconds": 0})
    assert store.claim_next(["GPU_INFERENCE"], "worker_b").job_id == newer.job_id


def test_a_job_claimed_by_a_worker_still_holding_its_idle_slot_is_not_an_orphan(env, monkeypatch):
    """The moment between taking a slot and assigning the job to it."""
    from app.worker import GpuWorker

    _settings(monkeypatch, GPU_WORKER_MODE="external")
    job = JobRunner(retry_delay=0).enqueue(_project().project_id, "gpu_probe", {"seconds": 0})
    DeviceLeases("cuda:0", 1).try_acquire("idle:gpu_worker@here:3:abc", "gpu_worker@here:3:abc")
    get_job_store().claim_next(["GPU_INFERENCE"], "gpu_worker@here:3:abc")
    assert GpuWorker().reclaim_orphans() == 0
    assert get_job_store().get(job.job_id).worker_id == "gpu_worker@here:3:abc"


def test_a_dead_workers_job_is_handed_back_but_a_live_one_is_not(env, monkeypatch):
    from app.worker import GpuWorker

    _settings(monkeypatch, GPU_WORKER_MODE="external")
    api = JobRunner(retry_delay=0)
    dead = api.enqueue(_project("dead").project_id, "gpu_probe", {"seconds": 0})
    live = api.enqueue(_project("live").project_id, "gpu_probe", {"seconds": 0})
    store = get_job_store()
    store.update(dead.job_id, status=JobStatus.RUNNING, worker_id="gpu_worker@gone:1:abc", attempt=1)
    store.update(live.job_id, status=JobStatus.RUNNING, worker_id="gpu_worker@here:2:def", attempt=1)
    DeviceLeases("cuda:0", 1).try_acquire(live.job_id, "gpu_worker@here:2:def")
    assert GpuWorker().reclaim_orphans() == 1
    assert store.get(dead.job_id).status == JobStatus.RETRYING and store.get(dead.job_id).worker_id == ""
    assert store.get(live.job_id).worker_id == "gpu_worker@here:2:def"
    assert any(e.status == "resumed" for e in store.list_events(dead.project_id))


def test_a_real_separate_worker_process_runs_the_job(env, monkeypatch):
    """Separability for real: the API process enqueues, another process runs."""
    _settings(monkeypatch, GPU_WORKER_MODE="external")
    job = JobRunner(retry_delay=0).enqueue(_project().project_id, "gpu_probe", {"seconds": 0.05})
    proc = subprocess.run([sys.executable, "-m", "app.worker", "--once"], cwd=str(BACKEND),
                          env={**os.environ}, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert get_job_store().get(job.job_id).status == JobStatus.SUCCEEDED
    [run] = _runs(job.job_id)
    pid = int(run["worker_id"].split(":")[1])
    assert run["worker_id"].startswith("gpu_worker@") and pid != os.getpid()


def test_the_api_clears_its_own_stale_leases_on_start(env):
    leases = DeviceLeases("cuda:0", 1)
    leases.try_acquire("crashed_job", "api@host:999:old")
    leases.try_acquire  # noqa: B018 - the worker's lease below must survive
    DeviceLeases("cuda:1", 1).try_acquire("worker_job", "gpu_worker@host:5:x")
    runner = JobRunner(retry_delay=0)
    runner.start()
    runner.shutdown()
    assert leases.held() == []
    assert len(DeviceLeases("cuda:1", 1).held()) == 1


# ── what each attempt used ───────────────────────────────────────────────

class _Job:
    job_id, project_id, type = "job_m", "proj_m", "gpu_probe"


def test_the_monitor_records_utilisation_peak_vram_outcome_and_cost(env):
    readings = iter([(5.0, 1000.0), (60.0, 2900.0), (90.0, 3400.0), (40.0, 2100.0)] + [(40.0, 2100.0)] * 50)
    m = JobMonitor(_Job(), 1, "GPU_INFERENCE", "w1", device="cuda:0", slot=0, sample_seconds=0.02,
                   reader=lambda tool: next(readings))
    m.start()
    time.sleep(0.15)
    row = m.finish("succeeded")
    assert row["vram_baseline_mb"] == 1000.0 and row["vram_peak_mb"] == 3400.0
    assert row["gpu_util_peak"] == 90.0 and row["gpu_samples"] >= 4
    assert row["outcome"] == "succeeded" and row["duration_ms"] >= 100
    assert row["ended_ns"] > row["started_ns"]
    assert row["est_cost_usd"] is None and row["cost_note"] == COST_NOTE   # no assumed price
    assert _runs("job_m")[0]["vram_peak_mb"] == 3400.0


def test_credits_spent_by_the_job_are_on_its_record(env):
    from app.db.sqlite import get_db

    get_db().execute("INSERT INTO spend_records(record_id, project_id, job_id, provider, credits, created_at) "
                     "VALUES ('s1','proj_m','job_m','meshy',30,'2099')")
    row = JobMonitor(_Job(), 1, "EXTERNAL_API", "w1").start().finish("succeeded")
    assert row["credits"] == 30 and row["gpu_samples"] == 0


def test_the_api_supervises_a_local_worker_and_restarts_it(monkeypatch):
    from app.worker import WorkerProcess

    class Exits:
        pid, returncode = 1, 3

        def poll(self):
            return 3

    wp = WorkerProcess(backoff_seconds=0.01)
    monkeypatch.setattr(wp, "_spawn", lambda: Exits())
    wp.start()
    assert _wait(lambda: wp.restarts >= 2, 5)
    wp.stop()
