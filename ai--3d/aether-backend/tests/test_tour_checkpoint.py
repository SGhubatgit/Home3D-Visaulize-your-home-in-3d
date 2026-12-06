"""A finished 360-degree tour must count as a finished tour.

Found live on 2026-10-08: the `preview` job writes outputs/web/tour.json and
its panoramas, but the project's `preview` checkpoint tested for
previews/preview.mp4 (the old video) and `outputs` for outputs/manifest.json.
So a project with a finished tour read as "nothing rendered" after a reload
and the Studio dropped back to the Generate step.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.projects.layout import CHECKPOINTS, project_dir
from tests.conftest import sign_in_admin


@pytest.fixture
def api(env):
    from app.main import app

    with TestClient(app) as client:
        sign_in_admin(client)
        pid = client.post("/api/projects", json={"name": "Tour checkpoint"}).json()["project"]["project_id"]
        yield client, pid


def _checkpoints(client, pid) -> dict:
    body = client.get(f"/api/projects/{pid}").json()
    return (body.get("data") or body)["checkpoints"]            # the API wraps its payload in an envelope


def test_a_project_with_no_tour_reports_none(api):
    client, pid = api
    cp = _checkpoints(client, pid)
    assert cp["tour"] is False and cp["preview"] is False and cp["outputs"] is False


def test_the_panorama_tour_alone_makes_the_tour_checkpoint_true(api):
    client, pid = api
    tour = project_dir(pid) / "outputs" / "web" / "tour.json"
    tour.parent.mkdir(parents=True, exist_ok=True)
    tour.write_text(json.dumps({"schema_version": "1", "project_id": pid, "tour": {"nodes": []}}), encoding="utf-8")
    cp = _checkpoints(client, pid)
    assert cp["tour"] is True
    # ...and the old video artefacts are untouched by it: neither was written.
    assert cp["preview"] is False and cp["outputs"] is False


def test_the_checkpoint_follows_the_file_not_a_flag(api):
    client, pid = api
    tour = project_dir(pid) / "outputs" / "web" / "tour.json"
    tour.parent.mkdir(parents=True, exist_ok=True)
    tour.write_text("{}", encoding="utf-8")
    assert _checkpoints(client, pid)["tour"] is True
    tour.unlink()
    assert _checkpoints(client, pid)["tour"] is False


def test_the_checkpoint_points_at_the_file_the_preview_job_really_writes():
    """One path, two places: what the job writes and what the project reports as done."""
    from app.jobs.handlers.tour import TOUR

    assert CHECKPOINTS["tour"] == TOUR == "outputs/web/tour.json"
