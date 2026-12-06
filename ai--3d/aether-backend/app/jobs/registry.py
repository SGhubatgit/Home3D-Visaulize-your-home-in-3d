"""Job type registry: maps a job type to its handler, lane and stage effects.

    @register("analyze", lane=JobLane.ai,
              stage_running=ProjectStage.ANALYZING,
              stage_done=ProjectStage.DESIGN_SPEC_READY)
    def analyze(ctx: JobContext) -> dict: ...
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..projects.schema import ProjectStage
from .schema import JobLane, ResourceClass

Handler = Callable[["JobContext"], Optional[dict[str, Any]]]  # noqa: F821


class UnknownJobType(Exception):
    pass


@dataclass(frozen=True)
class JobSpec:
    type: str
    lane: JobLane
    handler: Handler
    max_attempts: int = 3
    stage_running: Optional[ProjectStage] = None
    stage_done: Optional[ProjectStage] = None
    description: str = ""
    # True when this handler calls the intelligence provider. Harmless for a
    # cloud provider, but a local one runs on the same GPU as Blender, so the
    # runner moves these jobs to the render lane to serialise them against it.
    uses_intelligence: bool = False
    # True when this handler drives the local GPU itself, whatever the
    # intelligence provider is. The moodboard's Stable Diffusion pass does,
    # on every analyze run — and the ai lane has two threads, so two analyses
    # drove one global pipeline and generation died on "list index out of
    # range". Measured: two analyze jobs overlapped for 11 minutes.
    uses_local_gpu: bool = False
    # P3-INFRA-001: set only where the flags above cannot say it - a Meshy job
    # is network-bound (EXTERNAL_API), which no other flag expresses. Empty =
    # derived by `resource_class_for`.
    resource_class: str = ""


#: Intelligence providers that run on this machine's GPU.
LOCAL_PROVIDERS = frozenset({"ollama"})


def resource_class_for(spec: "JobSpec", settings=None) -> ResourceClass:
    """What a job needs, from its registration and the current configuration.

    The same rule `_lane_for` has always applied to choose the GPU mutex,
    now named: Blender renders on the GPU; a handler that drives Stable
    Diffusion does too; so does any reasoning when the provider is local.
    A cloud provider makes the same handler network-bound instead.
    """
    if spec.resource_class:
        return ResourceClass(spec.resource_class)
    if settings is None:
        from ..core.config import get_settings

        settings = get_settings()
    if spec.lane is JobLane.render and not spec.uses_local_gpu and not spec.uses_intelligence:
        return ResourceClass.GPU_RENDER
    if spec.uses_local_gpu and settings.scene_image_enabled:
        return ResourceClass.GPU_INFERENCE
    if spec.uses_intelligence:
        if settings.intelligence_provider.lower().strip() in LOCAL_PROVIDERS:
            return ResourceClass.GPU_INFERENCE
        return ResourceClass.EXTERNAL_API
    if spec.lane is JobLane.render:
        return ResourceClass.GPU_RENDER
    return ResourceClass.CPU


_REGISTRY: dict[str, JobSpec] = {}


def register(
    type: str,
    lane: JobLane,
    *,
    max_attempts: int = 3,
    stage_running: Optional[ProjectStage] = None,
    stage_done: Optional[ProjectStage] = None,
    description: str = "",
    uses_intelligence: bool = False,
    uses_local_gpu: bool = False,
    resource_class: str = "",
) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        _REGISTRY[type] = JobSpec(
            type=type,
            lane=lane,
            handler=fn,
            max_attempts=max_attempts,
            stage_running=stage_running,
            stage_done=stage_done,
            uses_intelligence=uses_intelligence,
            uses_local_gpu=uses_local_gpu,
            resource_class=resource_class,
            description=description or (fn.__doc__ or "").strip().splitlines()[0] if (description or fn.__doc__) else "",
        )
        return fn

    return deco


def get_spec(type: str) -> JobSpec:
    try:
        return _REGISTRY[type]
    except KeyError:
        raise UnknownJobType(type) from None


def known_types() -> list[dict[str, Any]]:
    return [
        {
            "type": s.type,
            "lane": s.lane.value,
            "max_attempts": s.max_attempts,
            "stage_running": s.stage_running.value if s.stage_running else None,
            "stage_done": s.stage_done.value if s.stage_done else None,
            "description": s.description,
            "resource_class": resource_class_for(s).value,
        }
        for s in _REGISTRY.values()
    ]


def unregister(type: str) -> None:
    _REGISTRY.pop(type, None)
