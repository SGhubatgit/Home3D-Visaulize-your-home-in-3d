"""Stable Diffusion must not load until Ollama has let go of the GPU.

Measured on a 4 GB RTX 3050 (2026-10-08), one scene image took 35-55 s with the
card to itself, 242 s while Ollama still held qwen2.5vl:3b, and 180 s when
Ollama was only ASKED to unload without waiting - memory Stable Diffusion
allocates while the card is full lands in slower shared RAM and stays there.
The reading that precedes every painting always leaves Ollama's model resident
(it keeps one for five minutes), so the app releases it first, and waits.

No GPU, torch, diffusers or Ollama are needed: all four are stood in for, so
this runs in CI.
"""
from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import httpx
import pytest

from app.providers import local_image


class FakeOllama:
    """Holds a set of resident models. A keep_alive:0 request releases one - but
    only `slow` polls later, the way a real unload takes a moment."""

    def __init__(self, resident=("qwen2.5vl:3b",), slow=0, never=False):
        self.resident, self.slow, self.never = list(resident), slow, never
        self.pending: dict[str, int] = {}
        self.log: list[str] = []

    def get(self, url, **kw):
        assert url.endswith("/api/ps")
        self.log.append("ps")
        if self.log.count("ps") > 200:       # pytest.fail is not an Exception, so the code under test cannot swallow it
            pytest.fail("polled Ollama for ever: the wait has no limit")
        for name in list(self.pending):
            self.pending[name] -= 1
            if self.pending[name] <= 0 and not self.never:
                self.resident.remove(name)
                del self.pending[name]
        return MagicMock(json=lambda: {"models": [{"name": n} for n in self.resident]})

    def post(self, url, json=None, timeout=None, **kw):
        assert url.endswith("/api/generate") and json["keep_alive"] == 0
        self.log.append(f"unload:{json['model']}")
        self.pending[json["model"]] = self.slow + 1
        return MagicMock(status_code=200)


@pytest.fixture
def rig(env, monkeypatch):
    """Fake torch + diffusers + Ollama, recording the order things happen in."""
    events: list[str] = []
    pipe = MagicMock(name="pipeline")
    pipe.to.side_effect = lambda device: (events.append("to-gpu"), pipe)[1]

    class FakePipeline:
        @staticmethod
        def from_pretrained(model, **kw):
            events.append("load")
            return pipe

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(float16="fp16", float32="fp32"))
    monkeypatch.setitem(sys.modules, "diffusers", types.SimpleNamespace(StableDiffusionPipeline=FakePipeline))
    monkeypatch.setattr(local_image, "_pipeline", None)
    monkeypatch.setattr(local_image, "_pipeline_key", None)
    monkeypatch.setattr("time.sleep", lambda s: None)                 # the wait loop must not slow the suite

    def install(ollama: FakeOllama):
        def get(url, **kw):
            r = ollama.get(url, **kw)
            events.append("ollama-resident" if ollama.resident else "ollama-empty")
            return r
        monkeypatch.setattr(httpx, "get", get)
        monkeypatch.setattr(httpx, "post", ollama.post)
        return ollama

    return types.SimpleNamespace(events=events, install=install)


def test_ollama_is_released_before_the_pipeline_allocates_anything(rig):
    ollama = rig.install(FakeOllama())
    local_image._load("some/model", "cuda")
    assert ollama.resident == [], "Ollama must be empty when Stable Diffusion starts"
    assert rig.events.index("ollama-empty") < rig.events.index("load") < rig.events.index("to-gpu")


def test_it_waits_for_a_slow_unload_instead_of_just_asking(rig):
    """The 180 s run: asked, did not wait, and Stable Diffusion allocated on a full card."""
    ollama = rig.install(FakeOllama(slow=4))
    local_image._load("some/model", "cuda")
    assert ollama.resident == []
    assert ollama.log.count("ps") >= 5, "it must keep checking until Ollama has really let go"
    assert rig.events.index("ollama-empty") < rig.events.index("load")


def test_whatever_ollama_reports_as_loaded_is_released(rig):
    """Not an assumed model name: the one that is actually on the card."""
    ollama = rig.install(FakeOllama(resident=("some-other-model:7b", "qwen2.5vl:3b")))
    local_image._load("some/model", "cuda")
    assert sorted(m for m in ollama.log if m.startswith("unload:")) == ["unload:qwen2.5vl:3b", "unload:some-other-model:7b"]
    assert ollama.resident == []


def test_an_idle_ollama_costs_nothing(rig):
    """Nothing resident: no unload requests at all."""
    ollama = rig.install(FakeOllama(resident=()))
    local_image._load("some/model", "cuda")
    assert not [m for m in ollama.log if m.startswith("unload:")]
    assert rig.events.index("load") >= 0


def test_a_hung_ollama_does_not_stall_the_painting_for_ever(rig, monkeypatch):
    ollama = rig.install(FakeOllama(never=True))
    clock = iter(range(0, 10_000))
    monkeypatch.setattr("time.monotonic", lambda: float(next(clock)))     # each poll advances time 1 s
    local_image._load("some/model", "cuda")
    assert "load" in rig.events, "after the wait limit it loads anyway - slower, not stuck"
    assert ollama.log.count("ps") <= local_image.OLLAMA_RELEASE_WAIT_SECONDS + 3


def test_a_cached_pipeline_does_not_ask_again(rig):
    ollama = rig.install(FakeOllama())
    local_image._load("some/model", "cuda")
    before = len(ollama.log)
    local_image._load("some/model", "cuda")
    assert len(ollama.log) == before and rig.events.count("load") == 1


def test_the_cpu_path_leaves_ollama_alone(rig):
    """On the CPU there is no GPU contention to resolve."""
    ollama = rig.install(FakeOllama())
    local_image._load("some/model", "cpu")
    assert ollama.log == []


def test_an_unreachable_ollama_does_not_stop_the_painting(rig, monkeypatch):
    def boom(*a, **kw):
        raise httpx.ConnectError("no Ollama here")

    monkeypatch.setattr(httpx, "get", boom)
    monkeypatch.setattr(httpx, "post", boom)
    local_image._load("some/model", "cuda")
    assert "load" in rig.events and "to-gpu" in rig.events
