import hashlib
import subprocess
from pathlib import Path

BE = Path(r"E:\Allura Interrior\Allura3D\ai--3d\aether-backend")
PY = r"E:\Allura Interrior\Allura3D\ai--3d\.tools\venv\Scripts\python.exe"
A = BE / "app/providers/ambientcg.py"
J = BE / "sourcing/cc0_materials.json"
M = [
    ("OpenGL normal", A, '"NormalGL": "normal"', '"NormalDX": "normal"'),
    ("AO taken", A, '"AmbientOcclusion": "ao"}', '"AmbientOcclusionX": "ao"}'),
    ("colour required", A, '    if "color" not in out:', "    if False:"),
    ("fixed target name", A, 'target = dest / f"{ours}.jpg"', "target = dest / member"),
    ("documented url", A, '?file={asset_id}_{resolution}-JPG.zip', '?file={asset_id}_{resolution}.zip'),
    ("marble from ambientcg", J, '"provider": "ambientcg", "source_id": "Marble014"', '"source_id": "Marble014"'),
]
caught = 0
for name, path, old, new in M:
    raw = path.read_bytes()
    sha = hashlib.sha1(raw).hexdigest()
    text = raw.decode("utf-8")
    assert text.count(old) == 1, (name, text.count(old))
    try:
        path.write_bytes(text.replace(old, new).encode("utf-8"))
        rc = subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_ambientcg_textures.py"],
                            cwd=BE, capture_output=True).returncode
    finally:
        path.write_bytes(raw)
    assert hashlib.sha1(path.read_bytes()).hexdigest() == sha
    caught += rc != 0
    print("CAUGHT" if rc else "MISSED", name)
print(f"{caught}/{len(M)} caught; restored (sha1 verified)")
