"""Cut each spotted item out of its reference photo (schema 1.1).

Crops feed two rungs of the asset ladder: flat items (art, rugs, pillows)
become textured planes that carry the photo's actual pattern, and sculptural
items hand their crop to image-to-3D when generation is enabled. Crops are
deterministic files under analysis/crops/, so re-runs and retries reuse them.
"""
from __future__ import annotations

from pathlib import Path

from . import vocab
from .schema import DesignAnalysis, InputBundle

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore

CROP_DIR = "analysis/crops"
PAD = 0.04          # fraction of the box added on every side
MIN_SIDE = 24       # px: smaller crops are noise


def write_crops(analysis: DesignAnalysis, bundle: InputBundle, project_root: Path, *, force: bool = False) -> list[str]:
    """Write one PNG per spotted item with a bbox; sets `crop_ref` on the item.
    Returns warnings."""
    warnings: list[str] = []
    if Image is None:
        return ["Pillow missing; no crops written"]
    out_dir = project_root / CROP_DIR
    # Names are "<index>_<slug>.png", so a re-read with a different item order
    # leaves the previous run's files behind forever — the sample project had 11
    # crops on disk for 6 read items. Sweep anything this run does not claim.
    written: set[Path] = set()
    opened: dict[str, "Image.Image"] = {}
    for idx, item in enumerate(analysis.spotted_objects):
        # By stable id, not by position: a deleted photo used to shift every
        # later index down one, so a crop meant for the sofa was cut out of
        # whatever photo had slid into its place, and that crop then went on to
        # texture the object and seed image-to-3D.
        photo = bundle.photo_for(item) if item.bbox is not None else None
        if photo is None:
            if item.bbox is not None and (item.image_ref or item.image_index >= 0):
                warnings.append(f"{item.name}: photo it was read from is no longer in the project; no crop")
            item.crop_ref = ""
            continue
        rel = f"{CROP_DIR}/{idx:02d}_{vocab.slug(item.name or item.semantic_type)[:40]}.png"
        target = project_root / rel
        if target.exists() and not force:
            item.crop_ref = rel
            written.add(target)
            _measure_colour_if_missing(item, target)
            continue
        try:
            im = opened.get(photo.path)
            if im is None:
                im = Image.open(photo.path).convert("RGB")
                opened[photo.path] = im
            w, h = im.size
            x0, y0, x1, y1 = item.bbox
            px = (x1 - x0) * PAD
            py = (y1 - y0) * PAD
            box = (
                int(max(0.0, x0 - px) * w),
                int(max(0.0, y0 - py) * h),
                int(min(1.0, x1 + px) * w),
                int(min(1.0, y1 + py) * h),
            )
            if box[2] - box[0] < MIN_SIDE or box[3] - box[1] < MIN_SIDE:
                warnings.append(f"{item.name}: crop too small ({box[2] - box[0]}x{box[3] - box[1]} px); skipped")
                item.crop_ref = ""
                continue
            crop = im.crop(box)
            if max(crop.size) > 1024:
                crop.thumbnail((1024, 1024))
            out_dir.mkdir(parents=True, exist_ok=True)
            crop.save(target, format="PNG", optimize=True)
            item.crop_ref = rel
            written.add(target)
            _measure_colour_if_missing(item, target)
        except Exception as exc:  # one bad photo never sinks the stage
            warnings.append(f"{item.name}: crop failed: {exc}")
            item.crop_ref = ""
    for im in opened.values():
        im.close()
    if out_dir.is_dir():
        for stale in out_dir.glob("*.png"):
            if stale not in written:
                try:
                    stale.unlink()
                except OSError as exc:                     # a locked file is not fatal
                    warnings.append(f"could not remove stale crop {stale.name}: {exc}")
    return warnings


def confirm_spotted_crops(analysis: DesignAnalysis, provider, project_root: Path, vertical) -> list[str]:
    """Show each piece's crop to the model ALONE, unlabelled, and ask what it is.
    ADVISORY: it returns warnings for the review screen and changes nothing.

    The photo reading names pieces and draws their boxes in one breath, and a
    small model invents: on 2026-10-08 qwen2.5vl:3b read two photos of ONE sofa
    as a sofa, a wood-and-glass coffee table and a rug. The "coffee table" box
    was the bottom of the sofa, so its picture came out with a sofa in it.

    Why it only warns - MEASURED live on 2026-10-09 with the same model: the
    cold second look called the clear sofa crop "a corner of a bed" (certain),
    and a closed-choice variant called a real coffee table in front of a sofa
    "sofa" 6 times out of 6. Acting on those answers would strip the client's
    real sofa of its photo and delete real tables. The client approves or skips
    every piece before anything is built, so the second look's job is to put
    the doubt in front of them, not to decide.

    - the crop looks like ANOTHER piece from the same photo: "may not be there".
    - the crop looks like something else: "check it".
    - no answer, or an unsure one: nothing said. A check that could not look
      is not evidence either way.
    """
    warnings: list[str] = []
    room_types = {r.room_id: r.type for r in analysis.rooms}
    for item in analysis.spotted_objects:
        if not item.crop_ref:
            continue
        room_type = room_types.get(item.room_id or "", "room")
        raw = provider.check_element_crop(project_root / item.crop_ref, room_type, vertical) or {}
        sees = str(raw.get("sees") or "").strip()
        if not sees or not raw.get("certain", True):
            continue
        got = vocab.canonical_type(sees, str(raw.get("semantic_type") or ""))
        if got in (item.semantic_type, "other"):
            continue
        same_photo = [o for o in analysis.spotted_objects
                      if o is not item and o.semantic_type == got and o.image_ref == item.image_ref]
        if same_photo:
            warnings.append(f"{item.name}: may not be in the photo - a second look at its box saw the "
                            f"{same_photo[0].name} ({sees!r}); skip it on the review screen if so")
        else:
            warnings.append(f"{item.name}: a second look at its box saw {sees!r}; check it on the review screen")
    return warnings

#: The middle of the crop, as a fraction of each side. The box around a piece
#: also holds floor, wall and its neighbours at the edges; the piece itself is
#: what fills the centre.
CENTRE = 0.5


def dominant_colour(image) -> str:
    """The most common colour in the centre of a crop, as #RRGGBB.

    Quantised to a handful of colours first so shading and texture do not
    split one fabric into a hundred near-identical shades.
    """
    im = image.convert("RGB")
    w, h = im.size
    mx, my = w * (1 - CENTRE) / 2, h * (1 - CENTRE) / 2
    centre = im.crop((int(mx), int(my), max(int(mx) + 1, int(w - mx)), max(int(my) + 1, int(h - my))))
    centre.thumbnail((64, 64))
    quantised = centre.quantize(colors=5)
    palette = quantised.getpalette() or []
    counts = sorted(quantised.getcolors() or [], reverse=True)
    if not counts:
        return ""
    index = counts[0][1]
    r, g, b = palette[index * 3: index * 3 + 3]
    return f"#{r:02X}{g:02X}{b:02X}"


def _measure_colour_if_missing(item, crop_path: Path) -> None:
    """Give the piece the colour its photo shows, unless the reading already
    gave a real one. A pure primary is a colour word, not a reading - see
    `vocab.PLACEHOLDER_HEXES`."""
    if item.color and not vocab.is_placeholder_hex(item.color):
        return
    try:
        with Image.open(crop_path) as im:
            measured = dominant_colour(im)
    except Exception:                    # noqa: BLE001 - a colour is never worth a failed stage
        return
    if measured:
        item.color = measured
