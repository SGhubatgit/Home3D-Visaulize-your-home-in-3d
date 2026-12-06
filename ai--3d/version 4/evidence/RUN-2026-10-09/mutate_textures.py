import hashlib
import subprocess
from pathlib import Path

FE = Path(r"E:\Allura Interrior\Allura3D\ai--3d\aether-frontend")
p = FE / "src/features/walkthrough3d/utils/materials.ts"
M = [
    ("old fallback back", "/** 1x1", 'const OAK = { src: "/images/materials/material-oak.avif", repeat: 0.55 };\r\nvoid OAK;\r\n\r\n/** 1x1'),
    ("registry maps dropped", "record.maps.color ? fileUrl(record.maps.color) : null", "null"),
]
caught = 0
for name, old, new in M:
    raw = p.read_bytes()
    sha = hashlib.sha1(raw).hexdigest()
    text = raw.decode("utf-8")
    assert text.count(old) == 1, name
    try:
        p.write_bytes(text.replace(old, new).encode("utf-8"))
        rc = subprocess.run("npx vitest run src/features/walkthrough3d/material-textures.test.ts",
                            cwd=FE, shell=True, capture_output=True).returncode
    finally:
        p.write_bytes(raw)
    assert hashlib.sha1(p.read_bytes()).hexdigest() == sha
    caught += rc != 0
    print("CAUGHT" if rc else "MISSED", name)
print(f"{caught}/{len(M)} caught; restored (sha1 verified)")
