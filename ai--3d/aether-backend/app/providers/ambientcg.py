"""ambientCG adapter - CC0 PBR texture sets, for what Poly Haven lacks.

Added 2026-10-09 because Poly Haven has no brass at all. ambientCG publishes
everything under CC0 1.0 as one zip per set and resolution:

  GET https://ambientcg.com/get?file={AssetId}_{RES}-JPG.zip
    -> {AssetId}_{RES}-JPG_Color.jpg, _NormalGL.jpg, _Roughness.jpg,
       _AmbientOcclusion.jpg (not every set), plus .blend/.usdc/.mtlx/.tres
       files this pipeline has no use for.

Only the four image maps are taken out of the zip, each by its exact expected
name and written under a fixed name of ours - nothing else in the archive
reaches the disk, and no path inside it is ever used as a path.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx

LICENSE = "CC0-1.0"
LICENSE_URL = "https://docs.ambientcg.com/license/"
#: suffix in the zip -> our map name. NormalGL, not NormalDX: three.js and
#: glTF use the OpenGL convention (green up).
TEXTURE_MAPS = {"Color": "color", "NormalGL": "normal", "Roughness": "roughness",
                "AmbientOcclusion": "ao"}


def zip_url(asset_id: str, resolution: str = "1K") -> str:
    return f"https://ambientcg.com/get?file={asset_id}_{resolution}-JPG.zip"


def page_url(asset_id: str) -> str:
    return f"https://ambientcg.com/view?id={asset_id}"


def thumbnail_url(asset_id: str) -> str:
    return f"https://acg-media.struffelproductions.com/file/ambientCG-Web/media/thumbnail/256-JPG-242424/{asset_id}.jpg"


def extract_maps(archive: bytes, asset_id: str, resolution: str, dest: Path) -> dict[str, Path]:
    """Write the known maps from a downloaded zip into `dest` as color.jpg etc."""
    dest.mkdir(parents=True, exist_ok=True)
    prefix = f"{asset_id}_{resolution}-JPG_"
    out: dict[str, Path] = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = set(zf.namelist())
        for suffix, ours in TEXTURE_MAPS.items():
            member = f"{prefix}{suffix}.jpg"
            if member not in names:
                continue
            target = dest / f"{ours}.jpg"
            target.write_bytes(zf.read(member))
            out[ours] = target
    if "color" not in out:
        raise ValueError(f"{asset_id}: the archive has no {prefix}Color.jpg")
    return out


async def download_maps(client: httpx.AsyncClient, asset_id: str, resolution: str, dest: Path) -> dict[str, Path]:
    r = await client.get(zip_url(asset_id, resolution))
    r.raise_for_status()
    return extract_maps(r.content, asset_id, resolution, dest)
