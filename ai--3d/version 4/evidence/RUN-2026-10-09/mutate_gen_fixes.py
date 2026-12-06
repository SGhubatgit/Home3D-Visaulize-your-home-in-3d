"""Break each 2026-10-09 fix once; the new tests must catch every break.
Byte-level, sha1-verified restore."""
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"E:\Allura Interrior\Allura3D\ai--3d")
BE = ROOT / "aether-backend"
FE = ROOT / "aether-frontend"
PY = str(ROOT / ".tools" / "venv" / "Scripts" / "python.exe")
TEST = ["tests/test_generation_fixes_2026_10_09.py"]

M = [
    ("local check_element_crop exists", BE / "app/intelligence/ollama_provider.py",
     "    def check_element_crop(self, crop: Path", "    def _check_element_crop(self, crop: Path"),
    ("local classify_reference exists", BE / "app/intelligence/ollama_provider.py",
     "    def classify_reference(self, image: Path", "    def _classify_reference(self, image: Path"),
    ("array guard fires", BE / "app/intelligence/ollama_provider.py",
     "return self._stack[-1] + 1 > self._max_items", "return False"),
    ("array guard is exact", BE / "app/intelligence/ollama_provider.py",
     "return self._stack[-1] + 1 > self._max_items", "return self._stack[-1] > self._max_items"),
    ("commas inside strings ignored", BE / "app/intelligence/ollama_provider.py",
     "                    return True\r\n                continue\r\n", "                    return True\r\n"),
    ("analyze keeps the repaired answer", BE / "app/intelligence/ollama_provider.py",
     "raw = repair_truncated_json(exc.partial)", "raw = None"),
    ("repair dedupes lists", BE / "app/intelligence/ollama_provider.py",
     "            if key in seen:\r\n                continue", "            if False:\r\n                continue"),
    ("plan ignores placeholder hex", BE / "app/intelligence/coerce.py",
     '("" if vocab.is_placeholder_hex(said) else said)', "said"),
    ("self relation dropped", BE / "app/intelligence/coerce.py",
     "it.relation.target_key == it.object_key", "False"),
    ("crop colour replaces placeholder", BE / "app/intelligence/crops.py",
     "if item.color and not vocab.is_placeholder_hex(item.color):", "if item.color:"),
    ("crop colour is measured at all", BE / "app/intelligence/crops.py",
     "    if measured:\n        item.color = measured", "    if False:\n        item.color = measured"),
    ("colour from the centre", BE / "app/intelligence/crops.py", "CENTRE = 0.5", "CENTRE = 1.0"),
    ("other-piece warning", BE / "app/intelligence/crops.py", "        if same_photo:", "        if False:"),
    ("matching answer silent", BE / "app/intelligence/crops.py",
     'if got in (item.semantic_type, "other"):', 'if got == "other":'),
    ("reference hex placeholder dropped", BE / "app/intelligence/reference_reader.py",
     "    if vocab.is_placeholder_hex(text):", "    if False:"),
    ("unsure answer ignored", BE / "app/intelligence/crops.py",
     'if not sees or not raw.get("certain", True):', "if not sees:"),

    ("own words leave the negative", BE / "app/intelligence/prompts.py",
     "if w and w not in own]", "if w]"),
    ("other pieces enter the negative", BE / "app/intelligence/prompts.py",
     'return ", ".join(extra[:6] + kept)', 'return ", ".join(kept)'),
    ("at most six others", BE / "app/intelligence/prompts.py",
     'return ", ".join(extra[:6] + kept)', 'return ", ".join(extra + kept)'),
    ("recipe bumped", BE / "app/jobs/handlers/element_images.py",
     'RECIPE_VERSION = "p20.2"', 'RECIPE_VERSION = "p20.1"'),
]
FM = [
    ("hotspot press not captured", FE / "src/features/tour/components/panorama-tour.tsx",
     "    if (!startsLookDrag(e.target)) return;\r\n", ""),
    ("controls detected", FE / "src/features/tour/look-drag.ts",
     "closest(CONTROL_SELECTOR) == null", "closest(CONTROL_SELECTOR) != undefined || true"),
]


def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, shell=isinstance(cmd, str)).returncode


caught = 0
total = 0
for group, cmd, cwd in ((M, [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TEST], BE),
                        (FM, "npx vitest run src/features/tour", FE)):
    for name, path, old, new in group:
        total += 1
        raw = path.read_bytes()
        sha = hashlib.sha1(raw).hexdigest()
        text = raw.decode("utf-8")
        if old not in text and old.replace("\n", "\r\n") in text:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if text.count(old) != 1:
            print(f"SKIP  {name}: pattern found {text.count(old)}x")
            continue
        try:
            path.write_bytes(text.replace(old, new).encode("utf-8"))
            rc = run(cmd, cwd)
        finally:
            path.write_bytes(raw)
        assert hashlib.sha1(path.read_bytes()).hexdigest() == sha, f"restore failed: {path}"
        ok = rc != 0
        caught += ok
        print(("CAUGHT" if ok else "MISSED"), name)
print(f"{caught}/{total} mutations caught; all files restored (sha1 verified)")
sys.exit(0 if caught == total else 1)
