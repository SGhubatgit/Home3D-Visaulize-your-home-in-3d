# P3-INFRA-001: separate the control plane from GPU workers

**Hat:** DevOps Engineer (+ Backend) · **Completed:** 2026-10-16 · Measured on the RTX 3050 Laptop GPU (4,096 MB)

## What was built

| Piece | Where |
|---|---|
| `ResourceClass`: `CPU`, `GPU_INFERENCE`, `GPU_RENDER`, `EXTERNAL_API`, recorded on every job at enqueue | `app/jobs/schema.py`, `registry.resource_class_for` |
| Migration v15: `jobs.resource_class/worker_id/not_before`, `gpu_leases`, `job_runs` | `app/db/sqlite.py` |
| **Device leases**: primary key `(device, slot)` = the concurrency bound across threads and processes; heartbeat, expiry for dead holders | `app/jobs/gpu.py` |
| **Per-attempt record**: start, end, duration, outcome, GPU utilisation (mean and peak), peak VRAM (device and torch), credits, cost note | `JobMonitor` → `job_runs` |
| `GPU_WORKER_MODE=inprocess` (default; previous behaviour) or `external` (the API runs no GPU work) | `app/jobs/runner.py`, `app/core/config.py` |
| GPU worker process: takes a slot, **then** claims (atomic `BEGIN IMMEDIATE`), defers retries in the DB, reclaims orphans | `app/worker.py` (`python -m app.worker`) |
| The API starts and supervises one local worker (`GPU_WORKER_AUTOSTART`), restarting it if it exits | `WorkerProcess` |
| Measurement job `gpu_probe` (holds the GPU, optionally on real VRAM) | `app/jobs/handlers/gpu_probe.py` |
| Sizing from measurement | `scripts/gpu_sizing.py` → `docs/benchmarks/p3_infra_gpu_sizing.json` |
| `resource_class` in `GET /api/jobs/types` and on job rows (contract regenerated) | `app/api/contracts.py` |

## Acceptance criteria

| Criterion | Result |
|---|---|
| The API serves requests with no GPU worker running; GPU jobs queue | ✅ **live** (`live_cold_pool.txt`): external mode with no worker, 20/20 API calls ok (median 7 ms), both GPU jobs `QUEUED`. A worker started by hand then drained them 9 s after it started. Also tested (`test_the_api_serves_with_no_gpu_worker_running`) |
| Per-device GPU concurrency never exceeds its worker count | ✅ **live** (`live_concurrency_and_vram.txt`): 6 real GPU jobs on 1.0 to 1.5 GB of real VRAM, **at most 1 at a time**, gaps of 23 to 39 ms, never negative. Tested with 4 threads on 1 slot and 4 threads on 2 slots (the bound is reached and never exceeded: the lease is the bound, not the pool size), with 2 workers on 1 slot, and with a job held by another worker never claimed twice |
| Workers report start, end, duration, GPU utilisation, peak VRAM, outcome and estimated cost | ✅ every attempt writes one `job_runs` row. Peak VRAM is measured two ways and they agree (live: device 1,615 MB vs torch 1,536 MB). **No GPU price is assumed** (the task forbids it without a cited source), so `est_cost_usd` is empty with a note; duration and credits are recorded |
| Sizing derives from measured VRAM and latency | ✅ `p3_infra_gpu_sizing.json`: Stable Diffusion repaint **3,947 MB** peak (torch 3,848 MB) on a 4,096 MB card, 47 s; local-AI reading 2,922 MB, 132 s; Blender build 680 MB. **Recommended slots = 1**, which matches `GPU_SLOTS_PER_DEVICE=1` |
| Separability is real | ✅ every GPU job in the live runs ran in the worker process (pid 252 auto-started, pid 7668 by hand), never in the API (pid 24828). The test `test_a_real_separate_worker_process_runs_the_job` spawns a real `python -m app.worker --once` |
| Single-node behaviour preserved as the degenerate case | ✅ `inprocess` is the default; the whole suite runs in it unchanged |

**Outcome check:** "A project executes without anyone manually starting local processes": `GPU_WORKER_AUTOSTART=true` (the `backend-external` launch config). The API starts the worker itself, and a cold GPU only adds wait time; it does not change results.

**Recovery:**
- A crashed worker's lease expires (TTL 120 s), and its claimed job, now holding no lease, is handed back as `RETRYING` with a `job.resumed` event.
- The API clears its own stale leases when it starts, so a crash does not hold the GPU for the TTL.
- A GPU retry waits in the database (`not_before`) and any worker may take it.

## Found on the way

- **`claim_next` returned the job even when its update had taken nothing.** It was harmless only because the select and the update share one locked transaction. It now returns only what it took. A mutation also showed that a held job at the head of the queue would block every free job behind it, and a test now covers that.
- GPU utilisation reads 0% for `gpu_probe`: it holds memory and does no compute. The real Stable Diffusion and local-AI jobs show 33 to 40% mean and 100% peak.

## Checks

| Check | Result |
|---|---|
| `tests/test_gpu_workers.py` | 23 passed (one spawns a real worker process) |
| Mutations (`mutate_infra.py`, sha1-verified restore) | **13/13 caught**. Two were missed at first; both led to fixes (the claim, the orphan window) |
| Backend `class=MOCK` | 1,703 passed, 0 failed |
| Backend `class=PRODUCTION-PATH` (real Blender) | 30 passed |
| Frontend | 208 passed; tsc clean |
