"""GPU sizing from measurement (P3-INFRA-001): "sizing derives from measured
VRAM and latency, not the spec sheet".

    python scripts/gpu_sizing.py                  # print the table
    python scripts/gpu_sizing.py --write          # also write docs/benchmarks/p3_infra_gpu_sizing.json

Reads `job_runs` (every attempt's duration, utilisation and peak VRAM, written
by the job monitor) and the card's total memory from nvidia-smi. The slot
count it recommends is the number of the HEAVIEST measured GPU job that fit
in the card at once, keeping 10% headroom; it never recommends fewer than 1.

Peak VRAM is device-level (nvidia-smi), so a model left resident by another
process counts against the job that ran beside it. That is the right number
for sizing - the card has to hold both - and the baseline is recorded so the
two can be told apart.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db.sqlite import get_db  # noqa: E402

HEADROOM = 0.10


def card_total_mb() -> tuple[float | None, str]:
    tool = shutil.which("nvidia-smi")
    if not tool:
        return None, ""
    out = subprocess.run([tool, "--query-gpu=memory.total,name", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
    total, name = [p.strip() for p in out[0].split(",", 1)]
    return float(total), name


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, round(q * (len(v) - 1)))]


def measure() -> dict:
    rows = get_db().query(
        "SELECT job_type, resource_class, duration_ms, gpu_util_mean, gpu_util_peak, vram_baseline_mb, "
        "vram_peak_mb, torch_peak_mb, outcome FROM job_runs WHERE resource_class LIKE 'GPU%' "
        "AND gpu_samples > 0 AND job_type != 'gpu_probe'")
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["job_type"], []).append(dict(r))
    total, name = card_total_mb()
    types = []
    for jtype, runs in sorted(by.items()):
        peaks = [r["vram_peak_mb"] for r in runs if r["vram_peak_mb"] is not None]
        types.append({
            "job_type": jtype, "resource_class": runs[0]["resource_class"], "n": len(runs),
            "duration_p50_ms": pct([r["duration_ms"] for r in runs], 0.5),
            "duration_max_ms": max(r["duration_ms"] for r in runs),
            "gpu_util_mean": round(sum(r["gpu_util_mean"] or 0 for r in runs) / len(runs), 1),
            "vram_peak_mb": max(peaks) if peaks else None,
            "vram_baseline_mb": min((r["vram_baseline_mb"] for r in runs if r["vram_baseline_mb"] is not None),
                                    default=None),
            "torch_peak_mb": max((r["torch_peak_mb"] for r in runs if r["torch_peak_mb"]), default=None),
        })
    heaviest = max((t for t in types if t["vram_peak_mb"]), key=lambda t: t["vram_peak_mb"], default=None)
    slots = None
    if total and heaviest:
        slots = max(1, int((total * (1 - HEADROOM)) // heaviest["vram_peak_mb"]))
    return {
        "method": "max device memory (nvidia-smi, sampled every 1 s) per GPU job type, from job_runs; "
                  f"slots = floor(card memory x {1 - HEADROOM:.0%} / heaviest job's peak), minimum 1",
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "card": {"name": name, "memory_total_mb": total},
        "n_runs": len(rows),
        "job_types": types,
        "heaviest": heaviest["job_type"] if heaviest else None,
        "recommended_gpu_slots_per_device": slots,
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--write", action="store_true")
    args = p.parse_args()
    m = measure()
    print(f"{m['card']['name']} · {m['card']['memory_total_mb']} MB · {m['n_runs']} measured GPU run(s)")
    for t in m["job_types"]:
        print(f"  {t['job_type']:<14} {t['resource_class']:<14} n={t['n']:<3} p50 {t['duration_p50_ms']} ms  "
              f"util {t['gpu_util_mean']}%  peak VRAM {t['vram_peak_mb']} MB (baseline {t['vram_baseline_mb']})")
    print(f"recommended GPU_SLOTS_PER_DEVICE = {m['recommended_gpu_slots_per_device']} (heaviest: {m['heaviest']})")
    if args.write:
        out = ROOT / "docs" / "benchmarks" / "p3_infra_gpu_sizing.json"
        out.write_text(json.dumps(m, indent=2), "utf-8")
        print("wrote", out)


if __name__ == "__main__":
    main()
