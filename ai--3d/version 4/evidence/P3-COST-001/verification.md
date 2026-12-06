# P3-COST-001: cost events and cost per project

**Hat:** MLOps Engineer (+ Backend) · **Completed:** 2026-10-16

## What was built

| Piece | Where |
|---|---|
| `cost_events` (migration v16): one **append-only** row per expensive operation (UPDATE and DELETE refused by triggers), attributed to project / user / job / correlation / stage / provider / model / agent / entity, holding a **quantity in its own unit** | `app/db/sqlite.py` |
| Every existing spend record carried over once (`cst_<record_id>`; idempotent; skipped on databases without a ledger) | same |
| `record_cost`, plus emitters: Meshy credits (`record_spend`, same transaction as the spend row), tokens for **every** model call (`genai_span`: pipeline and Supervisor agents), GPU and render seconds and bytes written (`JobMonitor`) | `app/costs/events.py`, `app/spend/ledger.py`, `app/observability/tracing.py`, `app/jobs/gpu.py` |
| **Caps read the cost events** (`spend.ledger._sum`), credits only | `app/spend/ledger.py` |
| Rates: refused unless they cite `source_url` **and** `retrieved_on`; no default price anywhere | `app/costs/pricing.py`, `pricing/rates.json` (ships empty) |
| Per-project cost from events alone: split by **AI / Meshy / GPU / storage / render**, per line, per agent, per job; unpriced quantities listed in their own unit, never as $0 | `app/costs/report.py` |
| `GET /api/ops/projects/{id}/cost` (administrators only: unit economics, not the client's bill); the dashboard's Cost panel and a per-run cost on `/ops` | `app/api/ops_routes.py`, `aether-frontend/src/features/ops` |
| Rollback `COST_EVENTS_ENABLED=false`: nothing emitted, caps read the spend ledger as before | `app/core/config.py` |

## Acceptance criteria

| Criterion | Result |
|---|---|
| A project's total cost is computable from events alone | ✅ `report.project_cost` reads `cost_events` only. **Live** (`live_project_cost.json`): the test project's real Blender build, SD repaint and local-AI reading came to 13 events: **AI 9,314 input and 856 output tokens** (qwen2.5vl:3b, 4 calls), **GPU 148.9 GPU-s**, **render 3.3 GPU-s**, **storage 8.7 KB**, Meshy 0 (no credits spent without the user's go-ahead), split per job and per agent |
| Meshy cost comes from `consumed_credits`, not a hardcoded rate | ✅ the credits are what `record_spend` is given, which is Meshy's reported `consumed_credits` (unchanged call sites in `generate.py` and `generate_elements.py`). The cost event carries that number; no per-credit or per-model rate exists anywhere |
| Spend caps evaluate against persisted events and survive a restart | ✅ `_sum` reads `cost_events`. Tested: a credit charge that exists only as an event still counts; singletons and the database are reset mid-test and the cap still halts; events cannot be edited or deleted; a deleted project's spend still counts against its owner |
| Per-agent Supervisor cost tracked and comparable to pipeline cost | ✅ every Supervisor call is costed under its role (`watcher`, `validator`, `orchestrator`) beside `pipeline`, with calls, tokens and share of all tokens (tested: 4,000 vs 400 tokens gives 0.9091 / 0.0909) |
| Any pricing figure used in planning cites a source and a date | ✅ a rate with no URL, no ISO date, a negative or a non-numeric price is refused. **No rate is shipped**: none has been looked up from a current source, so the live report says "not fully priced" and lists every line in its own unit |

**Verification as written** ("run the golden project and compute its cost") is **not possible yet**: the golden project is blocked (C20: no versioned golden photo set; P2-ASSET-006 and Meshy spend outstanding). The same computation was run live on the test project. When the golden project exists, its cost is one call to `GET /api/ops/projects/{id}/cost`.

**Storage** is measured as net bytes a job added to its project folder. A repaint that overwrites an image of the same size adds little, and that is the right figure for storage held.

## Found on the way

- **Windows file sizes.** `os.scandir(...).stat()` returns the directory listing's cached size, which does not move for a file still open for writing (the job's own log), so storage read 0. The walk now uses `os.stat` per file. A test caught it.
- **Migration on a database without a ledger.** The backfill assumed `spend_records` existed, and the additive-migration test caught it. It is now guarded.

## Checks

| Check | Result |
|---|---|
| `tests/test_cost_events.py` | 28 passed |
| Frontend (`ops-view.test.ts` with quantities and categories, plus 1 contract call) | 212 passed; tsc and lint clean |
| Mutations (`mutate_cost.py`, sha1-verified restore) | **14/14 caught**. Three were missed at first (caps vs ledger, unpriced vs $0, the off switch for model calls), and the tests were strengthened |
| Backend `class=MOCK` | 1,731 passed, 0 failed |
| Backend `class=PRODUCTION-PATH` (real Blender) | 30 passed |
