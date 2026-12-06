"""A step that runs again refreshes its output's record; it does not add another.

Found live on 2026-10-08: three rebuilds left three build previews, three .blend
files and three validation reports in the project's output list, and the Save &
share step listed them all.
"""
from __future__ import annotations

import pytest

from app.projects import get_project_store


@pytest.fixture
def store_and_pid(env):
    store = get_project_store()
    return store, store.create(name="outputs").project_id


def test_the_same_file_recorded_twice_is_one_record(store_and_pid):
    store, pid = store_and_pid
    first = store.add_output(pid, "build_preview", "previews/build_preview.png", "/files/a", {"profile": "preview"})
    again = store.add_output(pid, "build_preview", "previews/build_preview.png", "/files/a", {"profile": "preview"})
    assert again["output_id"] == first["output_id"], "the record is refreshed, not duplicated"
    assert len(store.list_outputs(pid)) == 1


def test_the_newest_meta_wins(store_and_pid):
    store, pid = store_and_pid
    store.add_output(pid, "moodboard_scene", "analysis/m.png", "/u", {"recipe_version": "old"})
    store.add_output(pid, "moodboard_scene", "analysis/m.png", "/u", {"recipe_version": "new"})
    (only,) = store.list_outputs(pid)
    assert only["meta"]["recipe_version"] == "new", "analyze reads the latest record's recipe to decide if an image is stale"


def test_the_url_is_refreshed_too(store_and_pid):
    store, pid = store_and_pid
    store.add_output(pid, "tour", "outputs/web/tour.json", "/old")
    store.add_output(pid, "tour", "outputs/web/tour.json", "/new")
    assert store.list_outputs(pid)[0]["url"] == "/new"


def test_different_files_and_kinds_stay_separate(store_and_pid):
    store, pid = store_and_pid
    store.add_output(pid, "element_image", "planning/a.png", "/a")
    store.add_output(pid, "element_image", "planning/b.png", "/b")           # same kind, different file
    store.add_output(pid, "thumbnail", "planning/a.png", "/a")                # same file, different kind
    assert sorted((o["kind"], o["path"]) for o in store.list_outputs(pid)) == [
        ("element_image", "planning/a.png"), ("element_image", "planning/b.png"), ("thumbnail", "planning/a.png")]


def test_projects_do_not_share_records(env):
    store = get_project_store()
    a, b = store.create(name="a").project_id, store.create(name="b").project_id
    store.add_output(a, "scene_blend", "blender/scene.blend", "/x")
    store.add_output(b, "scene_blend", "blender/scene.blend", "/x")
    assert len(store.list_outputs(a)) == 1 and len(store.list_outputs(b)) == 1


def test_rows_stored_before_the_fix_are_shown_once(store_and_pid):
    """Existing projects carry one row per rebuild; the list must not show them all."""
    store, pid = store_and_pid
    for n, meta in enumerate(({"v": 1}, {"v": 2}, {"v": 3})):
        store._db.execute(
            "INSERT INTO outputs(output_id, project_id, kind, path, url, meta, created_at) VALUES (?,?,?,?,?,?,?)",
            (f"out_legacy_{n}", pid, "scene_blend", "blender/scene.blend", "/x", __import__("json").dumps(meta), f"2026-10-0{n + 1}T00:00:00+00:00"))
    (only,) = store.list_outputs(pid)
    assert only["output_id"] == "out_legacy_2" and only["meta"] == {"v": 3}, "the newest row stands for the file"


def test_the_list_stays_in_the_order_things_were_made(store_and_pid):
    store, pid = store_and_pid
    store.add_output(pid, "a", "1.txt", "/1")
    store.add_output(pid, "b", "2.txt", "/2")
    store.add_output(pid, "a", "1.txt", "/1")                                 # refreshed: now the newest
    assert [o["path"] for o in store.list_outputs(pid)] == ["2.txt", "1.txt"]
