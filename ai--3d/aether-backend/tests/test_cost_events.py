"""P3-COST-001: cost events and cost per project.

Acceptance criteria, each pinned here:
- a project's total cost is computable from events alone
- Meshy cost comes from consumed_credits, not a hardcoded rate
- spend caps evaluate against persisted events and survive a restart
- per-agent Supervisor cost is tracked and comparable to pipeline cost
- any pricing figure cites a source and a date
"""
from __future__ import annotations

import json
import sqlite3

import httpx
import pytest

from app.core.logging import bind
from app.costs.events import CostEventError, record_cost
from app.costs.pricing import PricingError, load_rates, parse_rate, rate_for
from app.costs.report import project_cost, summarise
from app.jobs import JobRunner
from app.projects import get_project_store
from app.spend.ledger import check_budget, project_spend, record_spend, user_spend

RATE = {"category": "meshy", "provider": "meshy", "model": "", "unit": "credits", "usd_per_unit": 0.02,
        "source_url": "https://example.test/pricing", "retrieved_on": "2026-10-16"}


def _db():
    from app.db.sqlite import get_db
    return get_db()


def _events(project_id):
    return [dict(r) for r in _db().query("SELECT * FROM cost_events WHERE project_id = ? ORDER BY created_at",
                                         (project_id,))]


def _project(name="Cost flat"):
    return get_project_store().create(name=name)


# ── Meshy: the provider's own figure, and the caps ───────────────────────

def test_a_meshy_charge_is_one_spend_row_and_one_cost_event_with_the_reported_credits(env):
    p = _project()
    rid = record_spend(p.project_id, 37, user_id="usr_1", job_id="job_1", item_key="living_room.sofa.1")
    [e] = _events(p.project_id)
    assert (e["category"], e["unit"], e["quantity"], e["provider"]) == ("meshy", "credits", 37.0, "meshy")
    assert (e["job_id"], e["entity_id"], e["user_id"], e["is_estimate"]) == ("job_1", "living_room.sofa.1", "usr_1", 0)
    assert e["cost_id"] == "cst_" + rid
    assert _db().scalar("SELECT credits FROM spend_records WHERE record_id = ?", (rid,)) == 37


def test_caps_are_evaluated_against_the_cost_events(env):
    p = _project()
    record_spend(p.project_id, 400, user_id="usr_1")
    record_spend(p.project_id, 100, user_id="usr_1", is_estimate=True)
    assert (project_spend(p.project_id).measured, project_spend(p.project_id).estimated) == (400, 100)
    d = check_budget(p.project_id, "usr_1", pieces=5, credits_per_piece=40, project_cap=600, user_cap=3000)
    assert d.allowed == 2 and d.project_spent == 500                 # 100 left / 40 per piece
    # a token or GPU event is not a credit and never counts against a credit cap
    record_cost(p.project_id, "ai", "input_tokens", 1_000_000)
    assert project_spend(p.project_id).total == 500
    # the events ARE the record the caps read: a credit charge that exists only
    # as a cost event still counts
    record_cost(p.project_id, "meshy", "credits", 60, provider="meshy", user_id="usr_1")
    assert project_spend(p.project_id).total == 560 and user_spend("usr_1").total == 560


def test_caps_survive_a_restart(env):
    from tests.conftest import _reset_singletons

    p = _project()
    record_spend(p.project_id, 590, user_id="usr_r")
    _reset_singletons()                                           # a new process, as far as the store knows
    assert project_spend(p.project_id).total == 590 and user_spend("usr_r").total == 590
    assert check_budget(p.project_id, "usr_r", 1, 30, 600, 3000).halted


def test_cost_events_cannot_be_edited_or_deleted(env):
    p = _project()
    record_spend(p.project_id, 50)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        _db().execute("UPDATE cost_events SET quantity = 0")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        _db().execute("DELETE FROM cost_events")
    assert project_spend(p.project_id).total == 50


def test_spend_recorded_before_cost_events_existed_is_carried_over_once(env):
    from app.db.sqlite import _v16_cost_events

    p = _project()
    _db().execute("INSERT INTO spend_records(record_id, project_id, user_id, job_id, provider, item_key, credits, "
                  "is_estimate, created_at) VALUES ('spd_old', ?, 'usr_o', 'job_o', 'meshy', 'k', 120, 0, '2026-09-01')",
                  (p.project_id,))
    with _db().tx() as c:
        _v16_cost_events(c)
        _v16_cost_events(c)                                       # idempotent
    [e] = _events(p.project_id)
    assert (e["cost_id"], e["quantity"], e["source"]) == ("cst_spd_old", 120.0, "spend_records")
    assert project_spend(p.project_id).total == 120


def test_deleting_a_project_does_not_erase_what_it_spent(env):
    p = _project()
    record_spend(p.project_id, 200, user_id="usr_d")
    get_project_store().delete_project(p.project_id)
    assert user_spend("usr_d").total == 200


# ── model calls: tokens per agent ────────────────────────────────────────

def _ollama(prompt_tokens=812, output_tokens=47):
    from app.intelligence.ollama_provider import OllamaProvider

    final = {"message": {"content": ""}, "done": True, "done_reason": "stop"}
    if prompt_tokens is not None:
        final.update(prompt_eval_count=prompt_tokens, eval_count=output_tokens)

    def handler(request):
        return httpx.Response(200, content="\n".join(json.dumps(c) for c in [
            {"message": {"content": '{"ok": true}'}}, final]).encode())
    return OllamaProvider(transport=httpx.MockTransport(handler))


def test_every_model_call_records_the_tokens_the_provider_reported(env):
    p = _project()
    provider = _ollama()
    with bind(project_id=p.project_id, job_id="job_t", correlation_id=p.correlation_id):
        provider._generate("p", {"type": "object"}, "create_style_spec")
    ev = {e["unit"]: e for e in _events(p.project_id)}
    assert ev["input_tokens"]["quantity"] == 812 and ev["output_tokens"]["quantity"] == 47
    for e in ev.values():
        assert (e["category"], e["provider"], e["model"], e["agent_id"], e["stage"], e["job_id"]) == (
            "ai", "ollama", provider.model, "pipeline", "create_style_spec", "job_t")
        assert e["correlation_id"] == p.correlation_id


def test_a_call_that_reported_no_usage_records_nothing_rather_than_a_guess(env):
    p = _project()
    with bind(project_id=p.project_id):
        _ollama(prompt_tokens=None)._generate("p", {"type": "object"}, "analyze_input")
    assert _events(p.project_id) == []


def test_supervisor_cost_is_tracked_per_agent_and_comparable_to_the_pipeline(env):
    from app.supervisor.providers import RoleConfig, RoleProvider

    p = _project()

    def handler(request):
        return httpx.Response(200, json={"message": {"content": '{"note": "fine"}'}, "done_reason": "stop",
                                         "prompt_eval_count": 300, "eval_count": 100})
    cfg = RoleConfig(role="watcher", provider="ollama", model="qwen2.5:0.5b", temperature=0, max_tokens=64,
                     timeout_seconds=5, max_attempts=1, allow_fallback=False, output_schema="", memory_scope="project")
    with bind(project_id=p.project_id):
        _ollama(3000, 1000)._generate("p", {"type": "object"}, "analyze_input")
        RoleProvider(cfg, transport=httpx.MockTransport(handler)).complete_json("x", {"type": "object"}, "watcher.narrate")
    agents = {a["agent_id"]: a for a in project_cost(p.project_id)["by_agent"]}
    assert agents["pipeline"]["input_tokens"] == 3000 and agents["watcher"]["output_tokens"] == 100
    # pipeline 3,000 + 1,000 tokens, watcher 300 + 100: 4,000 of 4,400 and 400 of 4,400
    assert agents["pipeline"]["share_of_tokens"] == round(4000 / 4400, 4)
    assert agents["watcher"]["share_of_tokens"] == round(400 / 4400, 4)
    assert (agents["pipeline"]["calls"], agents["watcher"]["calls"]) == (1, 1)


def test_tracing_off_does_not_switch_costing_off(env, monkeypatch):
    from app.core import config
    from app.observability import tracing

    monkeypatch.setenv("TRACING_ENABLED", "false")
    config.get_settings.cache_clear()
    tracing.reset_for_tests()
    p = _project()
    with bind(project_id=p.project_id):
        _ollama()._generate("p", {"type": "object"}, "analyze_input")
    assert len(_events(p.project_id)) == 2


# ── GPU time and storage ─────────────────────────────────────────────────

def test_a_gpu_job_records_its_gpu_seconds_and_the_bytes_it_wrote(env):
    p = _project()
    runner = JobRunner(retry_delay=0)
    job = runner.enqueue(p.project_id, "gpu_probe", {"seconds": 0.2})
    runner.enqueue(_project("cpu").project_id, "noop", {"steps": 2, "sleep": 0})
    assert runner.wait_idle(20)
    runner.shutdown()
    ev = {(e["category"], e["unit"]): e for e in _events(p.project_id)}
    gpu = ev[("gpu", "gpu_seconds")]
    assert gpu["quantity"] >= 0.2 and gpu["job_id"] == job.job_id and gpu["stage"] == "gpu_probe"
    assert ev[("storage", "bytes")]["quantity"] > 0               # its log and checkpoint files


def test_a_render_job_is_costed_as_render(env):
    from app.jobs import register
    from app.jobs.registry import unregister
    from app.jobs.schema import JobLane

    @register("test_render_cost", lane=JobLane.render, max_attempts=1)
    def _render(ctx):
        return {}

    try:
        p = _project()
        runner = JobRunner(retry_delay=0)
        runner.enqueue(p.project_id, "test_render_cost", {})
        assert runner.wait_idle(20)
        runner.shutdown()
        assert ("render", "gpu_seconds") in {(e["category"], e["unit"]) for e in _events(p.project_id)}
    finally:
        unregister("test_render_cost")


def test_a_cpu_job_takes_no_gpu_time(env):
    p = _project()
    runner = JobRunner(retry_delay=0)
    runner.enqueue(p.project_id, "noop", {"steps": 1, "sleep": 0})
    assert runner.wait_idle(20)
    runner.shutdown()
    assert {e["category"] for e in _events(p.project_id)} == {"storage"}


# ── a project's cost, from events alone ──────────────────────────────────

def test_the_total_is_computed_from_the_events_alone_and_unpriced_units_stay_unpriced(env):
    p = _project()
    record_spend(p.project_id, 60)
    record_cost(p.project_id, "ai", "input_tokens", 5000, provider="ollama", model="qwen2.5vl:3b", agent_id="pipeline")
    record_cost(p.project_id, "gpu", "gpu_seconds", 47.3, provider="local", model="cuda:0")
    record_cost(p.project_id, "storage", "bytes", 1_048_576, provider="local-disk")
    cost = project_cost(p.project_id)
    assert cost["events"] == 4
    assert set(cost["by_category"]) >= {"ai", "meshy", "gpu", "storage", "render"}
    assert cost["by_category"]["meshy"]["quantities"] == {"credits": 60.0}
    assert cost["by_category"]["gpu"]["quantities"] == {"gpu_seconds": 47.3}
    assert cost["by_category"]["render"]["quantities"] == {}
    assert not cost["fully_priced"] and cost["usd_priced_total"] == 0.0
    assert all(line["usd"] is None for line in cost["lines"])        # unpriced, never "$0"
    assert {(u["category"], u["unit"]) for u in cost["unpriced"]} == {
        ("meshy", "credits"), ("ai", "input_tokens"), ("gpu", "gpu_seconds"), ("storage", "bytes")}


def test_a_cited_rate_prices_its_line_and_only_its_line(env):
    p = _project()
    record_spend(p.project_id, 60)
    record_cost(p.project_id, "gpu", "gpu_seconds", 10, provider="local")
    rows = [dict(r) for r in _db().query("SELECT * FROM cost_events WHERE project_id = ?", (p.project_id,))]
    s = summarise(rows, [parse_rate(RATE)])
    meshy = next(l for l in s["lines"] if l["category"] == "meshy")
    assert meshy["usd"] == 1.2 and meshy["rate"]["source_url"] == RATE["source_url"]
    assert meshy["rate"]["retrieved_on"] == "2026-10-16"
    assert s["usd_priced_total"] == 1.2 and s["by_category"]["gpu"]["priced"] is False


# ── pricing must cite ────────────────────────────────────────────────────

@pytest.mark.parametrize("change", [{"source_url": ""}, {"source_url": "a note"}, {"retrieved_on": ""},
                                    {"retrieved_on": "last week"}, {"usd_per_unit": -1}, {"usd_per_unit": "cheap"}])
def test_a_rate_without_a_source_a_date_or_a_sane_price_is_refused(change):
    with pytest.raises(PricingError):
        parse_rate({**RATE, **change})


def test_a_model_specific_rate_beats_a_provider_wide_one():
    wide = parse_rate({**RATE, "category": "ai", "provider": "gemini", "unit": "input_tokens", "usd_per_unit": 1e-6})
    exact = parse_rate({**RATE, "category": "ai", "provider": "gemini", "model": "gemini-2.5-flash",
                        "unit": "input_tokens", "usd_per_unit": 3e-7})
    assert rate_for([wide, exact], "ai", "gemini", "gemini-2.5-flash", "input_tokens") is exact
    assert rate_for([wide, exact], "ai", "gemini", "gemini-2.5-pro", "input_tokens") is wide
    assert rate_for([wide, exact], "ai", "ollama", "qwen", "input_tokens") is None


def test_the_shipped_rate_table_holds_only_cited_rates():
    assert all(r.source_url and r.retrieved_on for r in load_rates())    # it parses: every rate cites


# ── malformed events are bugs ────────────────────────────────────────────

@pytest.mark.parametrize("category,unit,qty", [("dinner", "credits", 1), ("ai", "dollars", 1), ("ai", "input_tokens", -5)])
def test_a_malformed_cost_event_is_refused(env, category, unit, qty):
    with pytest.raises(CostEventError):
        record_cost(_project().project_id, category, unit, qty)


# ── rollback ─────────────────────────────────────────────────────────────

def test_switching_cost_events_off_falls_back_to_the_ledger_for_caps(env, monkeypatch):
    from app.core import config

    monkeypatch.setenv("COST_EVENTS_ENABLED", "false")
    config.get_settings.cache_clear()
    p = _project()
    record_spend(p.project_id, 580)
    assert _events(p.project_id) == []
    assert project_spend(p.project_id).total == 580                     # caps still hold, from the ledger
    assert check_budget(p.project_id, None, 1, 30, 600, 0).halted
    with bind(project_id=p.project_id):
        _ollama()._generate("p", {"type": "object"}, "analyze_input")
    assert _events(p.project_id) == []                                  # nothing at all is emitted


# ── administrators only ──────────────────────────────────────────────────

def test_the_cost_route_is_for_administrators_only(env):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        def reg(email):
            r = c.post("/api/auth/register", json={"email": email, "password": "a-long-password-123"})
            c.cookies.clear()
            return {"Authorization": f"Bearer {r.json()['data']['token']}"}
        admin, owner = reg("cost-admin@example.com"), reg("owner@example.com")
        pid = c.post("/api/projects", json={"name": "Mine"}, headers=owner).json()["project"]["project_id"]
        record_spend(pid, 25)
        path = f"/api/ops/projects/{pid}/cost"
        assert c.get(path).status_code == 401
        assert c.get(path, headers=owner).status_code == 403          # the client's own project: still not theirs
        body = c.get(path, headers=admin).json()["data"]
        assert body["by_category"]["meshy"]["quantities"] == {"credits": 25.0}
