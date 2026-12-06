"""GPU probe: holds a device slot for a while, optionally on real VRAM (P3-INFRA-001).

The measurement job behind the concurrency and sizing evidence. Params:
  seconds   how long to hold the GPU (default 1.0)
  vram_mb   allocate this much CUDA memory with torch while holding (default 0 = none)
  fail      raise after holding, to exercise retry and recovery (default false)
"""
from __future__ import annotations

import time

from ..context import JobContext
from ..registry import register
from ..schema import JobLane


@register("gpu_probe", lane=JobLane.render, max_attempts=2, resource_class="GPU_INFERENCE",
          description="Hold the GPU (optionally on real VRAM) to measure concurrency and sizing")
def gpu_probe(ctx: JobContext) -> dict:
    seconds = float(ctx.params.get("seconds", 1.0))
    vram_mb = int(ctx.params.get("vram_mb", 0))
    held = None
    if vram_mb > 0:
        import torch

        if torch.cuda.is_available():
            held = torch.empty(vram_mb * 2 ** 20, dtype=torch.uint8, device="cuda")
            held.fill_(1)
            torch.cuda.synchronize()
    ctx.emit("gpu_probe.hold", f"holding the GPU for {seconds:.1f}s" + (f" on {vram_mb} MB" if held is not None else ""))
    time.sleep(seconds)
    if held is not None:
        del held
        import torch

        torch.cuda.empty_cache()
    if ctx.params.get("fail"):
        raise RuntimeError("gpu_probe: asked to fail")
    return {"seconds": seconds, "vram_mb": vram_mb if vram_mb else 0}
