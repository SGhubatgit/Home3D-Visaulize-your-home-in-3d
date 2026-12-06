"""Live: the real qwen2.5vl:3b looks at the 2026-10-08 crops cold, then the
analysis is confirmed against them. Works on a COPY of the analysis."""
import copy
import json
import time
from pathlib import Path

from app.intelligence.crops import confirm_spotted_crops
from app.intelligence.ollama_provider import OllamaProvider
from app.intelligence.schema import DesignAnalysis

root = Path(r"E:\Allura Interrior\Allura3D\ai--3d\.tools\dev-data\projects\proj_17fb146714")
analysis = DesignAnalysis.model_validate(json.loads((root / "analysis/design_analysis.json").read_text("utf-8")))
p = OllamaProvider()
print("model", p.model)
for s in analysis.spotted_objects:
    t = time.monotonic()
    print(s.name, "->", p.check_element_crop(root / s.crop_ref, "living_room", "residential"),
          f"{time.monotonic() - t:.1f}s")


class Wrapped:
    def check_element_crop(self, crop, room_type, vertical):
        return p.check_element_crop(crop, room_type, vertical)


a = copy.deepcopy(analysis)
warnings = confirm_spotted_crops(a, Wrapped(), root, "residential")
print("after confirm:", [(s.name, s.crop_ref) for s in a.spotted_objects])
print("warnings:", warnings)
t = time.monotonic()
print("classify ref_01:", p.classify_reference(root / "input/references/ref_01.jpeg", "a blue sofa", "residential"),
      f"{time.monotonic() - t:.1f}s")
