"""P3-OBSERVABILITY-001: traces, GenAI spans and metrics.

Acceptance criteria, each pinned here:
- a trace spans a complete project run via `correlation_id`
- model spans carry the standard OpenTelemetry GenAI attributes
- logs and spans carry ids only - never a brief, an image, a prompt or a key
- per-agent abstention rate is visible
- each metric is served (to administrators only) with its definition and N
Verification: trace a failing project from input to final failure.
"""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.core.logging import bind
from app.jobs import JobRunner, JobStatus, get_job_store
from app.observability import metrics, tracing
from app.projects import get_project_store

SECRET = "SECRET-BRIEF-7f3a sofa in my late grandmother's teal"
FAKE_KEY = "AIzaFAKEKEY-do-not-store-1234567890"


def _project(name="Trace flat"):
    return get_project_store().create(name=name)


def _spans(cid: str) -> list[dict]:
    return tracing.spans_for_run(cid)


def _run(project_id: str, **params) -> str:
    runner = JobRunner(retry_delay=0)
    job = runner.enqueue(project_id, "noop", {"steps": 2, "sleep": 0, **params})
    assert runner.wait_idle(20)
    runner.shutdown()
    return job.job_id


# ── one trace per project run ────────────────────────────────────────────

def test_a_job_its_stages_and_its_outcome_are_one_trace(env):
    p = _project()
    job_id = _run(p.project_id)
    spans = _spans(p.correlation_id)
    names = [s["name"] for s in spans]
    assert "job noop" in names and "stage noop.step1" in names and "stage noop.step2" in names
    job = next(s for s in spans if s["name"] == "job noop")
    assert job["attributes"]["allure.outcome"] == "succeeded"
    assert job["attributes"]["allure.job_id"] == job_id
    assert job["attributes"]["allure.correlation_id"] == p.correlation_id
    # stages are children of the job, at their real times
    for stage in (s for s in spans if s["name"].startswith("stage ")):
        assert stage["parent_span_id"] == job["span_id"]
        assert job["start_ns"] <= stage["start_ns"] <= stage["end_ns"] <= job["end_ns"]


def test_every_job_of_a_run_shares_the_trace_and_other_runs_do_not(env):
    a, b = _project("A"), _project("B")
    _run(a.project_id)
    _run(a.project_id, steps=1)
    _run(b.project_id)
    trace_a = {s["trace_id"] for s in _spans(a.correlation_id)}
    trace_b = {s["trace_id"] for s in _spans(b.correlation_id)}
    assert trace_a == {format(tracing.trace_id_for(a.correlation_id), "032x")}
    assert len([s for s in _spans(a.correlation_id) if s["name"] == "job noop"]) == 2
    assert trace_a.isdisjoint(trace_b)


def test_a_failing_project_can_be_followed_from_input_to_final_failure(env):
    """The task's verification: every attempt, why it failed, how it ended."""
    p = _project()
    job_id = _run(p.project_id, fail_until=99)               # fails every attempt
    assert get_job_store().get(job_id).status == JobStatus.FAILED
    attempts = [s for s in _spans(p.correlation_id) if s["name"] == "job noop"]
    assert [s["attributes"]["allure.attempt"] for s in attempts] == [1, 2, 3]
    assert [s["attributes"]["allure.outcome"] for s in attempts] == ["retrying", "retrying", "failed"]
    for s in attempts:
        assert s["status"] == "ERROR" and s["attributes"]["error.type"] == "RuntimeError"
        assert s["attributes"]["allure.failure_category"]          # the classifier's verdict
        assert s["status_message"] == "RuntimeError"               # the type, never the message


# ── GenAI spans ──────────────────────────────────────────────────────────

def _ollama(chunks):
    from app.intelligence.ollama_provider import OllamaProvider

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content="\n".join(json.dumps(c) for c in chunks).encode())
    return OllamaProvider(transport=httpx.MockTransport(handler))


def _model_spans(cid):
    return [s for s in _spans(cid) if s["kind"] == "CLIENT"]


def test_a_local_model_call_carries_the_standard_genai_attributes(env):
    from app.intelligence.prompts import PROMPT_VERSION

    provider = _ollama([{"message": {"content": '{"ok": true}'}},
                        {"message": {"content": ""}, "done": True, "done_reason": "stop",
                         "prompt_eval_count": 812, "eval_count": 47}])
    with bind(correlation_id="cid_genai", project_id="proj_x", job_id="job_x"):
        provider._generate(SECRET, {"type": "object"}, "create_style_spec")
    [span] = _model_spans("cid_genai")
    a = span["attributes"]
    assert span["name"] == f"chat {provider.model}"
    assert a["gen_ai.operation.name"] == "chat" and a["gen_ai.provider.name"] == "ollama"
    assert a["gen_ai.request.model"] == provider.model
    assert a["gen_ai.usage.input_tokens"] == 812 and a["gen_ai.usage.output_tokens"] == 47
    assert a["gen_ai.response.finish_reasons"] == ["stop"]
    assert a["allure.agent_id"] == "pipeline" and a["allure.provider"] == "ollama"
    assert a["allure.prompt_version"] == PROMPT_VERSION and PROMPT_VERSION.startswith("prompts@")
    assert a["allure.stage"] == "create_style_spec" and a["allure.job_id"] == "job_x"


def test_a_runaway_model_call_is_marked_on_its_span(env):
    from app.intelligence.ollama_provider import OllamaTruncated

    provider = _ollama([{"message": {"content": '{"name":"' + "x" * 1500}}])
    with bind(correlation_id="cid_runaway"), pytest.raises(OllamaTruncated):
        provider._generate("p", {"type": "object"}, "create_style_spec")
    [span] = _model_spans("cid_runaway")
    assert span["attributes"]["allure.generation_status"] == "truncated"
    assert span["attributes"]["gen_ai.response.finish_reasons"] == ["abandoned"]
    assert span["attributes"]["error.type"] == "OllamaTruncated" and span["status"] == "ERROR"


def test_a_supervisor_call_names_its_agent_and_version(env):
    from app.supervisor.providers import RoleConfig, RoleProvider
    from app.supervisor.watcher import WATCHER_VERSION

    def handler(request):
        return httpx.Response(200, json={"message": {"content": '{"note": "fine"}'}, "done_reason": "stop",
                                         "prompt_eval_count": 90, "eval_count": 12})
    cfg = RoleConfig(role="watcher", provider="ollama", model="qwen2.5:0.5b", temperature=0, max_tokens=64,
                     timeout_seconds=5, max_attempts=1, allow_fallback=False, output_schema="",
                     memory_scope="project")
    with bind(correlation_id="cid_agent"):
        RoleProvider(cfg, transport=httpx.MockTransport(handler)).complete_json(SECRET, {"type": "object"},
                                                                                "watcher.narrate")
    [span] = _model_spans("cid_agent")
    a = span["attributes"]
    assert a["allure.agent_id"] == "watcher" and a["allure.prompt_version"] == WATCHER_VERSION
    assert a["gen_ai.usage.input_tokens"] == 90 and a["gen_ai.response.finish_reasons"] == ["stop"]


# ── ids only ─────────────────────────────────────────────────────────────

def test_only_allowlisted_short_attributes_are_ever_stored():
    clean = tracing.clean_attributes({
        "gen_ai.request.model": "qwen", "gen_ai.prompt": SECRET, "prompt": SECRET, "api_key": FAKE_KEY,
        "allure.stage": "x" * 5000, "allure.images": 2, "allure.fallback": True,
        "gen_ai.response.finish_reasons": ["stop", {"nested": SECRET}],
    })
    assert set(clean) == {"gen_ai.request.model", "allure.stage", "allure.images", "allure.fallback",
                          "gen_ai.response.finish_reasons"}
    assert len(clean["allure.stage"]) == tracing.MAX_ATTRIBUTE_CHARS
    assert clean["gen_ai.response.finish_reasons"] == ["stop"]


def test_no_prompt_brief_image_or_key_reaches_the_spans_or_the_logs(env, caplog):
    """The gate's scan, on a real call carrying a brief, an image and a key."""
    from app.db.sqlite import get_db

    provider = _ollama([{"message": {"content": '{"ok": true}'}},
                        {"message": {"content": ""}, "done": True, "done_reason": "stop"}])
    image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    caplog.set_level(logging.DEBUG)
    with bind(correlation_id="cid_scan"):
        provider._generate(f"{SECRET} key={FAKE_KEY}", {"type": "object"}, "analyze_input", [image_b64])
    p = _project()
    _run(p.project_id, fail_until=99)
    stored = json.dumps([dict(r) for r in get_db().query("SELECT * FROM trace_spans")])
    logged = "\n".join(r.getMessage() + json.dumps(r.__dict__, default=str) for r in caplog.records)
    for needle in ("SECRET-BRIEF-7f3a", FAKE_KEY, image_b64[:40]):
        assert needle not in stored
        assert needle not in logged


def test_tracing_can_be_switched_off(env, monkeypatch):
    from app.core import config

    monkeypatch.setenv("TRACING_ENABLED", "false")
    config.get_settings.cache_clear()
    tracing.reset_for_tests()
    p = _project()
    _run(p.project_id)
    assert _spans(p.correlation_id) == []
    assert get_job_store().list_events(p.project_id)                # the events table is untouched


# ── metrics ──────────────────────────────────────────────────────────────

def _round(db, pid, n, **cols):
    base = {"round_id": f"r{pid}{n}", "project_id": pid, "round": n, "created_at": "2099-01-01T00:00:00+00:00",
            "updated_at": "2099-01-01T00:00:00+00:00"}
    base.update(cols)
    keys = ",".join(base)
    db.execute(f"INSERT INTO repair_rounds({keys}) VALUES ({','.join('?' * len(base))})", tuple(base.values()))


def test_job_and_supervision_metrics_say_what_they_measure_and_over_how_many(env):
    from app.db.sqlite import get_db

    ok, retried, bad = _project("ok"), _project("retried"), _project("bad")
    _run(ok.project_id)
    _run(retried.project_id, fail_until=2)         # succeeds on attempt 2 -> a retry
    _run(bad.project_id, fail_until=99)            # fails for good
    db = get_db()
    _round(db, ok.project_id, 1, decision="RE_SOLVE", outcome="resolved", failure_category="SOLVER_FAILURE",
           validator_status="FAIL")
    _round(db, bad.project_id, 1, decision="ESCALATE", outcome="escalated", failure_category="UNKNOWN",
           validator_status="REVIEW_REQUIRED")
    # escalated, but NOT an abstention: the cause was known
    _round(db, bad.project_id, 2, decision="ESCALATE", outcome="escalated", failure_category="REPAIR_FAILURE",
           validator_status="FAIL")

    jobs = metrics.job_outcomes()
    assert jobs["n"] == 3 and jobs["success_rate"] == round(2 / 3, 4)
    assert jobs["retry_rate"] == round(2 / 3, 4)    # two of three jobs needed a 2nd attempt
    assert "SUCCEEDED / (SUCCEEDED + FAILED)" in jobs["how"]

    sup = metrics.supervision()
    assert sup["repair_rate"]["value"] == round(2 / 3, 4) and sup["repair_rate"]["n"] == 3
    assert sup["escalation_rate"]["value"] == round(2 / 3, 4) and sup["escalation_rate"]["n"] == 3
    abst = {a["agent"]: a for a in sup["abstention"]}
    assert abst["orchestrator"]["value"] == round(1 / 3, 4)       # escalating is not abstaining
    assert abst["validator"]["value"] == round(1 / 3, 4)
    assert abst["watcher"]["value"] is None and "not measured" in abst["watcher"]["how"]


def test_model_calls_are_summarised_per_agent_with_tokens(env):
    provider = _ollama([{"message": {"content": '{"ok": true}'}},
                        {"message": {"content": ""}, "done": True, "done_reason": "stop",
                         "prompt_eval_count": 100, "eval_count": 10}])
    with bind(correlation_id="cid_m"):
        for _ in range(3):
            provider._generate("p", {"type": "object"}, "analyze_input")
    [m] = metrics.model_calls()
    assert (m["agent_id"], m["provider"], m["n"]) == ("pipeline", "ollama", 3)
    assert (m["input_tokens"], m["output_tokens"], m["error_rate"]) == (300, 30, 0.0)


def test_queue_depth_counts_waiting_jobs_per_lane(env):
    from app.db.sqlite import get_db

    p = _project()
    db = get_db()
    for i, (lane, status) in enumerate([("render", "QUEUED"), ("render", "RETRYING"), ("ai", "RUNNING")]):
        db.execute("INSERT INTO jobs(job_id, project_id, type, lane, status, created_at) VALUES (?,?,?,?,?,?)",
                   (f"job_q{i}", p.project_id, "noop", lane, status, "2099-01-01"))
    lanes = metrics.queue_depth()["lanes"]
    assert lanes["render"] == {"QUEUED": 1, "RETRYING": 1, "RUNNING": 0}
    assert lanes["ai"]["RUNNING"] == 1


def test_the_gpu_sampler_reads_nvidia_smi_and_says_so_when_it_cannot(monkeypatch):
    s = metrics.GpuSampler(interval=0)
    s.tool = "nvidia-smi"

    class Done:
        stdout = "37, 2150, 4096, NVIDIA GeForce RTX 3050 Laptop GPU\n"
    monkeypatch.setattr(metrics.subprocess, "run", lambda *a, **k: Done())
    sample = s.sample_once()
    assert (sample["utilization_pct"], sample["memory_used_mb"], sample["memory_total_mb"]) == (37.0, 2150.0, 4096.0)
    assert s.summary()["mean_utilization_pct"] == 37.0
    none = metrics.GpuSampler(interval=0)
    none.tool = None
    assert none.sample_once() is None and none.summary()["n"] == 0


def test_the_prometheus_text_names_every_family_once(env):
    _run(_project().project_id)
    text = metrics.prometheus()
    assert "allure_job_success_rate 1.0" in text
    assert text.count("# TYPE allure_stage_latency_p95_ms gauge") == 1


# ── administrators only ──────────────────────────────────────────────────

@pytest.fixture
def client(env):
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as c:
        yield c


def _register(c, email):
    r = c.post("/api/auth/register", json={"email": email, "password": "a-long-password-123"})
    assert r.status_code == 200, r.text
    c.cookies.clear()
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


def test_ops_routes_are_for_administrators_only(client):
    admin = _register(client, "ops-admin@example.com")          # the first account is the administrator
    owner = _register(client, "homeowner@example.com")
    for path in ("/api/ops/metrics", "/api/ops/metrics.prom", "/api/ops/runs", "/api/ops/traces/cid_x"):
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers=owner).status_code == 403, path
        assert client.get(path, headers=admin).status_code == 200, path


def test_an_administrator_can_follow_a_failed_run_through_the_api(client):
    admin = _register(client, "ops-admin@example.com")
    pid = client.post("/api/projects", json={"name": "Fails"}, headers=admin).json()["project"]["project_id"]
    cid = get_project_store().get(pid).correlation_id
    _run(pid, fail_until=99)
    runs = client.get("/api/ops/runs", headers=admin).json()["data"]
    assert any(r["project_id"] == pid and r["failed_jobs"] == 1 for r in runs)
    spans = client.get(f"/api/ops/traces/{cid}", headers=admin).json()["data"]
    assert [s["attributes"]["allure.outcome"] for s in spans if s["name"] == "job noop"][-1] == "failed"
    body = client.get("/api/ops/metrics", headers=admin).json()["data"]
    assert {"jobs", "stage_latency", "supervision", "queue", "model_calls", "cost", "gpu"} <= set(body)
