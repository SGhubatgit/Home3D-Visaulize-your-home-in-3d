"""ambientCG texture sets: marble, terrazzo and brass (2026-10-09).

Poly Haven has no brass, and its marble_01 / terrazzo_tiles were rejected by
eye (beige limestone tiles; brown speckle). The adapter unpacks only the four
image maps, by exact name, from an ambientCG zip. No network here: zips are
built in memory and the client is an httpx MockTransport.
"""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from app.assets.schema import AssetSource
from app.materials.seed import BUILTIN_MATERIALS
from app.providers import ambientcg

ROOT = Path(__file__).resolve().parent.parent
CURATED = json.loads((ROOT / "sourcing" / "cc0_materials.json").read_text("utf-8"))["items"]


def _zip(asset: str = "Metal042A", res: str = "1K", *, colour: bool = True, extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        p = f"{asset}_{res}-JPG_"
        if colour:
            zf.writestr(p + "Color.jpg", b"COLOR")
        zf.writestr(p + "NormalGL.jpg", b"NORMAL_GL")
        zf.writestr(p + "NormalDX.jpg", b"NORMAL_DX")
        zf.writestr(p + "Roughness.jpg", b"ROUGH")
        zf.writestr(p + "Displacement.jpg", b"DISP")
        zf.writestr(f"{asset}_{res}-JPG.blend", b"BLEND")
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_only_the_image_maps_come_out_under_our_own_names(tmp_path):
    out = ambientcg.extract_maps(_zip(), "Metal042A", "1K", tmp_path)
    assert set(out) == {"color", "normal", "roughness"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["color.jpg", "normal.jpg", "roughness.jpg"]
    assert (tmp_path / "normal.jpg").read_bytes() == b"NORMAL_GL"      # OpenGL, not DirectX


def test_ambient_occlusion_is_taken_when_the_set_has_it(tmp_path):
    out = ambientcg.extract_maps(_zip(extra={"Metal042A_1K-JPG_AmbientOcclusion.jpg": b"AO"}),
                                 "Metal042A", "1K", tmp_path)
    assert out["ao"].read_bytes() == b"AO"


def test_a_path_inside_the_archive_is_never_used_as_a_path(tmp_path):
    dest = tmp_path / "metal_brass"
    ambientcg.extract_maps(_zip(extra={"../evil.jpg": b"X", "Metal042A_1K-JPG_Color.jpg/../../x": b"X"}),
                           "Metal042A", "1K", dest)
    assert not (tmp_path / "evil.jpg").exists()
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["color.jpg", "normal.jpg", "roughness.jpg"]


def test_a_set_without_a_colour_map_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no Metal042A_1K-JPG_Color.jpg"):
        ambientcg.extract_maps(_zip(colour=False), "Metal042A", "1K", tmp_path)


def test_download_fetches_the_documented_zip(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=_zip("Marble014", "2K"))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await ambientcg.download_maps(client, "Marble014", "2K", tmp_path)

    out = asyncio.run(go())
    assert seen == ["https://ambientcg.com/get?file=Marble014_2K-JPG.zip"]
    assert set(out) == {"color", "normal", "roughness"}


def test_provenance_can_say_ambientcg():
    assert AssetSource(provider="ambientcg", license=ambientcg.LICENSE).provider == "ambientcg"


# ── the curated list ─────────────────────────────────────────────────────

@pytest.mark.parametrize("material_id,source_id", [
    ("marble", "Marble014"), ("terrazzo", "Terrazzo011"), ("metal_brass", "Metal042A")])
def test_marble_terrazzo_and_brass_come_from_ambientcg(material_id, source_id):
    item = next(i for i in CURATED if i["material_id"] == material_id)
    assert item.get("provider") == "ambientcg" and item["source_id"] == source_id
    assert item["resolution"] in ("1K", "2K")          # ambientCG's own spelling


def test_every_curated_set_upgrades_a_real_builtin_material():
    builtin = {m.material_id for m in BUILTIN_MATERIALS}
    extra = {"plaster_patterned"}                       # added by the list itself, on purpose
    assert {i["material_id"] for i in CURATED} - builtin <= extra


def test_no_material_is_sourced_twice():
    ids = [i["material_id"] for i in CURATED]
    assert len(ids) == len(set(ids))
