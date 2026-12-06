"""Experiment: a closed-set question to the real 3B model, repeated for stability."""
import time
from pathlib import Path

from app.intelligence.ollama_provider import OllamaProvider

root = Path(r"E:\Allura Interrior\Allura3D\ai--3d\.tools\dev-data\projects\proj_17fb146714")
p = OllamaProvider()
choices = ["sofa", "coffee table", "none of these"]
schema = {"type": "object", "properties": {"shows": {"type": "string", "enum": choices}},
          "required": ["shows"]}
prompt = ("This is a crop cut out of a photograph of a living room.\n"
          "Which ONE of these takes up most of this image? Answer only from the pixels.\n"
          + "\n".join(f"- {c}" for c in choices)
          + "\nAnswer 'none of these' if it is mostly floor, wall, or something not listed.")
crops = {"sofa": "analysis/crops/00_sofa.png", "coffee table": "analysis/crops/01_coffee_table.png",
         "(control) rug render crop": "planning/scene_crops/living_room/01_rug.png",
         "(control) table render crop": "planning/scene_crops/living_room/00_coffee_table.png"}
for label, rel in crops.items():
    img = p._encode(root / rel, 512)
    answers = []
    for _ in range(3):
        t = time.monotonic()
        answers.append(p._generate(prompt, schema, "choice", [img]).get("shows"))
    print(f"{label:28s} -> {answers}")
