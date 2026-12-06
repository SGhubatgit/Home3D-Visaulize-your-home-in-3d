# P3-OBSERVABILITY-001: metrics, traces and GenAI spans

**Hat:** DevOps Engineer (+ MLOps) · **Completed:** 2026-10-16

## What was built

| Piece | Where |
|---|---|
| OpenTelemetry SDK 1.45.1 (Apache-2.0), pinned in `requirements.txt` | installed in `.tools/venv` |
| Spans stored in the app database, table `trace_spans` (migration v14) | `app/db/sqlite.py` |
| Tracer, database exporter, attribute **allowlist**, one trace per run | `app/observability/tracing.py` |
| Job span per attempt (outcome, attempt, failure category, error *type* only) | `app/jobs/runner.py` |
| Stage spans at their real start/end, children of the job | `app/jobs/context.py` |
| GenAI spans: Ollama (streamed), Gemini, Anthropic, and the three Supervisor agents | `ollama_provider.py`, `gemini_provider.py`, `anthropic_provider.py`, `supervisor/providers.py` |
| `PROMPT_VERSION` = `prompts@<sha1 of prompts.py>`; Supervisor spans carry `watcher@1.0` etc. | `app/intelligence/prompts.py` |
| Metrics from existing tables, each with `how` and `n` | `app/observability/metrics.py` |
| GPU sampler (`nvidia-smi` every 15 s) | same |
| `/api/ops/metrics`, `/api/ops/metrics.prom`, `/api/ops/runs`, `/api/ops/traces/{correlation_id}`, **administrators only** | `app/api/ops_routes.py` |
| Dashboard with trace waterfall | `aether-frontend/src/app/ops`, `src/features/ops` |
| Rollback switch `TRACING_ENABLED=false` | `app/core/config.py` |

**Design choice:** a database exporter rather than a collector. V4 runs on one laptop (the task's own scope correction). The spans are real OpenTelemetry spans, so adding an OTLP exporter later means adding one span processor.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Each metric renders on a dashboard | ✅ live at `/ops`: success, retry, repair, escalation, queue per lane, GPU utilisation and memory, model calls with tokens per agent, abstention per agent, cost, stage latency p50/p95. Page text verified live; **screenshot owed** (the Claude window was behind another window, so the page could not draw) |
| A trace spans a complete project run via `correlation_id` | ✅ trace id = sha256(correlation_id); every job of a run shares it (tested across separate jobs and projects). Live: `live_trace_proj_17fb146714.json`, 13 spans |
| Model spans carry the standard attributes | ✅ `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`/`output_tokens`, `gen_ai.response.finish_reasons`, plus `allure.agent_id`, `allure.provider`, `allure.prompt_version`. Live: 5 qwen2.5vl:3b calls, 10,681 tokens in and 1,016 out (Ollama reported these counts before, but they were discarded) |
| Logs still carry ids only | ✅ the allowlist drops any other key and caps strings at 120 characters; a span's error status holds the exception type, never its message. **Gate scan** (`privacy_scan.txt`): 13 live spans and 16 job logs; 2 keys, 2 briefs and 3 prompt fragments searched for, **0 found**. A unit test runs the same scan on a call carrying a brief, an image and a key |
| Per-agent abstention rate visible | ✅ orchestrator (rounds it classified UNKNOWN), validator (REVIEW_REQUIRED). For the Watcher the dashboard says "not measured: it records no abstention signal" rather than showing a number |

**Verification (trace a failing project from input to final failure):** `test_a_failing_project_can_be_followed_from_input_to_final_failure` and `test_an_administrator_can_follow_a_failed_run_through_the_api` follow attempts 1→2→3 with outcomes retrying, retrying, failed, `error.type` and the classifier's failure category, through the admin API.

## Found on the way

- **The first stage started before its own job.** The stage clock started when the job context was built, a few milliseconds before the job span opened. It now starts with the span (`JobContext.start_stage_clock`). The test caught it.

## Checks

| Check | Result |
|---|---|
| `tests/test_observability.py` | 16 passed |
| `src/features/ops/ops-view.test.ts` plus 3 calls registered in the API-contract test | 11 + 3 passed |
| Mutations (`mutate_obs.py`, sha1-verified restore) | **15/15 caught**. One was missed at first ("escalated" and "abstained" could not be told apart in the fixture); the fixture was strengthened |
| Backend `class=MOCK` | 1,680 passed, 0 failed (before the final fixture change; the observability file was re-run after it: 16 passed) |
| Backend `class=PRODUCTION-PATH` (real Blender) | 30 passed |
| Frontend | 208 passed; tsc and lint clean |
| API contract | regenerated deliberately for the 4 new routes |
