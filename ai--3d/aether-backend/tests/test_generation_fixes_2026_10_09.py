"""Defects found in the 2026-10-08 live 3D-generation run, each pinned.

1. The local provider had no `check_element_crop` / `classify_reference` /
   `estimate_element_dimensions`, so every element read `unreadable`, no
   reference produced intent, and the plan ignored the approved pieces.
2. `analyze_input` looped ~1,400 short strings into one list, ran 15 minutes to
   the token cap twice, and the reading failed with nothing kept.
3. Colour words became pure primaries: a teal sofa built #0000FF.
4. A small model invented a coffee table whose box was the bottom of the sofa.
   A second look now flags it for the client (advisory only - see the test).
5. The sofa's relation pointed at itself.
6. The rug was painted with "rug" in its negative prompt, and no piece's
   negative named the other pieces.

No Ollama, GPU or network: the provider takes an httpx transport.
"""
from __future__ import annotations

import json

import httpx
import pytest
from PIL import Image

from app.intelligence import InputBundle
from app.intelligence.coerce import coerce_object_plan
from app.intelligence.crops import confirm_spotted_crops, dominant_colour, write_crops
from app.intelligence.ollama_provider import (
    MAX_ARRAY_ITEMS,
    OllamaProvider,
    OllamaTruncated,
    RepetitionDetector,
    repair_truncated_json,
)
from app.intelligence.prompts import ELEMENT_NEGATIVE, element_negative
from app.intelligence.schema import DesignAnalysis, ReferenceImage, RoomAnalysis, SpottedObject
from app.intelligence import vocab

TEAL = (35, 67, 95)


def _provider(handler) -> OllamaProvider:
    return OllamaProvider(transport=httpx.MockTransport(handler))


def _answer(payload: dict, seen: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": json.dumps(payload)}, "done": True})
    return handler


def _png(path, colour=TEAL, size=(200, 120)):
    Image.new("RGB", size, colour).save(path)
    return path


def _analysis(*objects: SpottedObject) -> DesignAnalysis:
    return DesignAnalysis(intent="x", rooms=[RoomAnalysis(room_id="living_room", name="living room",
                                                          type="living_room", width_m=5, length_m=4)],
                          spotted_objects=list(objects))


# ── 1. the local provider can take a second look ─────────────────────────

@pytest.mark.parametrize("name", ["check_element_crop", "classify_reference", "estimate_element_dimensions"])
def test_the_local_provider_has_the_capabilities_gemini_has(name):
    from app.intelligence.gemini_provider import GeminiProvider
    import inspect

    assert callable(getattr(OllamaProvider, name, None))
    assert (list(inspect.signature(getattr(OllamaProvider, name)).parameters)
            == list(inspect.signature(getattr(GeminiProvider, name)).parameters))


def test_the_crop_check_sends_the_crop_and_never_the_expected_label(tmp_path):
    seen: dict = {}
    out = _provider(_answer({"sees": "blue sofa", "semantic_type": "sofa",
                             "fills_frame": True, "certain": True}, seen)
                    ).check_element_crop(_png(tmp_path / "c.png"), "living_room", "residential")
    assert out["sees"] == "blue sofa"
    message = seen["messages"][0]
    assert len(message["images"]) == 1
    assert "coffee table" not in message["content"].split("closest of")[0]
    assert seen["format"]["required"] == ["sees", "semantic_type", "fills_frame", "certain"]


def test_reference_classification_sends_the_photo(tmp_path):
    seen: dict = {}
    out = _provider(_answer({"reference_class": "exact_object", "confidence": 0.8}, seen)
                    ).classify_reference(_png(tmp_path / "r.png"), "a blue sofa", "residential")
    assert out["reference_class"] == "exact_object"
    assert len(seen["messages"][0]["images"]) == 1


def test_the_resilient_wrapper_now_finds_the_local_check(tmp_path):
    """Before: `{}` - which `check_element_crops` records as `unreadable`."""
    from app.intelligence.mock_provider import MockProvider
    from app.intelligence.provider import ResilientProvider

    seen: dict = {}
    wrapped = ResilientProvider(primary=_provider(_answer(
        {"sees": "rug", "semantic_type": "rug", "fills_frame": True, "certain": True}, seen)),
        fallback=MockProvider(), allow_fallback=False)
    assert wrapped.check_element_crop(_png(tmp_path / "c.png"), "living_room", "residential")["sees"] == "rug"


# ── 2. a list that runs away is stopped, and the answer kept ─────────────

LOOP = ('{"rooms":[{"room_id":"living_room","name":"living room","type":"living_room",'
        '"width_m":5,"length_m":4}],"spotted_objects":[{"semantic_type":"sofa","name":"sofa"}],'
        '"architecture":[' + ",".join(['"arches"'] * 1400) + ',"arc')


def test_the_detector_stops_a_list_past_the_limit_but_not_a_long_healthy_one():
    det = RepetitionDetector(key="spotted_objects")
    assert det.feed(LOOP) and det.runaway_array
    healthy = '{"elements":[' + ",".join(f'{{"semantic_type":"chair","bbox":[{i},0,1,1]}}'
                                         for i in range(30)) + '],"tags":["a","b","c"]}'
    det = RepetitionDetector(key="elements")
    assert not det.feed(healthy) and not det.runaway_array


def test_the_limit_is_exact():
    at = '{"x":[' + ",".join(["1"] * MAX_ARRAY_ITEMS) + "]}"
    over = '{"x":[' + ",".join(["1"] * (MAX_ARRAY_ITEMS + 1)) + "]}"
    assert not RepetitionDetector(key=None).feed(at)
    assert RepetitionDetector(key=None).feed(over)


def test_commas_inside_strings_do_not_count():
    text = '{"notes":["' + ",".join(["x"] * 500) + '"]}'
    assert not RepetitionDetector(key=None).feed(text)


def test_repair_keeps_everything_complete_and_collapses_the_loop():
    out = repair_truncated_json(LOOP)
    assert out["rooms"][0]["room_id"] == "living_room"
    assert out["spotted_objects"] == [{"semantic_type": "sofa", "name": "sofa"}]
    assert out["architecture"] == ["arches"]


def test_repair_gives_up_on_text_with_nothing_complete():
    assert repair_truncated_json('{"rooms":[{"room_id":"liv') is None
    assert repair_truncated_json("no json here") is None


def _streaming(text: str):
    def handler(request: httpx.Request) -> httpx.Response:
        lines = "\n".join(json.dumps({"message": {"content": text[i:i + 50]}})
                          for i in range(0, len(text), 50))
        return httpx.Response(200, content=lines.encode())
    return handler


def test_analyze_input_keeps_the_rooms_and_pieces_read_before_the_loop():
    bundle = InputBundle(project_id="p", description="a sofa")
    analysis = _provider(_streaming(LOOP)).analyze_input(bundle)
    assert [r.room_id for r in analysis.rooms] == ["living_room"]
    assert [s.semantic_type for s in analysis.spotted_objects] == ["sofa"]
    assert any("ran away" in w for w in analysis.warnings)


def test_analyze_input_still_fails_when_nothing_was_read():
    loop = '{"keywords":[' + ",".join(['"x"'] * 200)
    with pytest.raises(OllamaTruncated):
        _provider(_streaming(loop)).analyze_input(InputBundle(project_id="p", description="a sofa"))


def _style_inputs():
    from app.intelligence.mock_provider import MockProvider

    bundle = InputBundle(project_id="p", description="Space: 2BHK apartment.")
    return MockProvider().analyze_input(bundle), bundle


def test_a_runaway_style_answer_keeps_what_was_written_before_it():
    """2026-10-15: one field ran away on every attempt; the job failed each
    time and the page restarted it every minute."""
    runaway = ('{"name":"warm_modern","tags":["modern","warm"],"palette":["#EFE6D8","#8A6A4B"],'
               '"materials":["wood_oak","fabric_linen"],"lighting_mood":"warm_daylight",'
               '"description":"' + "soft light " * 400)
    analysis, bundle = _style_inputs()
    style = _provider(_streaming(runaway)).create_style_spec(analysis, bundle)
    assert style.tags[:2] == ["modern", "warm"]
    assert style.palette == ["#EFE6D8", "#8A6A4B"]
    assert {"wood_oak", "fabric_linen"} <= set(style.materials)
    assert any("style answer ran away" in w for w in style.warnings)


def test_a_style_answer_lists_each_colour_material_and_tag_once():
    """Live 2026-10-15: '#808080' x3 and 'fabric_linen' x4 in one answer."""
    from app.intelligence.coerce import coerce_style

    style = coerce_style({"tags": ["luxury", "luxury", "japandi"],
                          "palette": ["#F0F0F0", "#808080", "#808080", "#808080"],
                          "materials": ["fabric_linen", "wood_oak", "fabric_linen", "fabric_linen"]},
                         {"fabric_linen", "wood_oak"}, [], provider="t")
    assert style.tags == ["luxury", "japandi"]
    assert style.palette == ["#F0F0F0", "#808080"]
    assert style.materials == ["fabric_linen", "wood_oak"]


@pytest.mark.parametrize("partial", [
    '{"name":"' + "x" * 2000,                                                  # nothing complete
    '{"name":"warm","lighting_mood":"warm_daylight","description":"' + "y" * 2000,  # no tags/palette/materials
])
def test_a_runaway_style_answer_with_no_style_in_it_still_fails(partial):
    analysis, bundle = _style_inputs()
    with pytest.raises(OllamaTruncated):
        _provider(_streaming(partial)).create_style_spec(analysis, bundle)


# ── 3. colours come from the photo, not from a colour word ───────────────

def test_pure_primaries_are_placeholders_and_real_colours_are_not():
    assert vocab.is_placeholder_hex("#0000ff") and vocab.is_placeholder_hex("#000000")
    assert not vocab.is_placeholder_hex("#23435F") and not vocab.is_placeholder_hex("")


def test_the_measured_colour_is_the_centre_of_the_crop(tmp_path):
    im = Image.new("RGB", (100, 100), (250, 250, 250))       # light floor at the edges
    im.paste(Image.new("RGB", (60, 60), TEAL), (20, 20))     # the sofa in the middle
    assert dominant_colour(im) == "#%02X%02X%02X" % TEAL


def test_write_crops_measures_a_missing_or_placeholder_colour_and_keeps_a_real_one(tmp_path):
    photo = _png(tmp_path / "photo.png", size=(400, 300))
    bundle = InputBundle(project_id="p", references=[ReferenceImage(input_id="in_1", path=str(photo))])
    blank = SpottedObject(semantic_type="sofa", name="sofa", bbox=(0.1, 0.1, 0.9, 0.9), image_ref="in_1")
    word = SpottedObject(semantic_type="sofa", name="sofa two", bbox=(0.1, 0.1, 0.9, 0.9),
                         image_ref="in_1", color="#0000FF")
    real = SpottedObject(semantic_type="sofa", name="sofa three", bbox=(0.1, 0.1, 0.9, 0.9),
                         image_ref="in_1", color="#2E8B9A")
    analysis = _analysis(blank, word, real)
    write_crops(analysis, bundle, tmp_path)
    measured = "#%02X%02X%02X" % TEAL
    assert blank.color == measured and word.color == measured
    assert real.color == "#2E8B9A"


def test_a_reference_reading_drops_a_placeholder_hex_but_keeps_its_colour_words():
    """Live 2026-10-09: classify_reference answered #0000FF for the teal sofa."""
    from app.intelligence.reference_reader import attributes_from_raw

    attrs = attributes_from_raw({"color_words": ["blue"], "color_hex": "#0000FF"})
    assert attrs.color_hex == "" and attrs.color_words == ["blue"]
    assert attributes_from_raw({"color_hex": "#2E8B9A"}).color_hex == "#2E8B9A"


def test_the_plan_drops_a_placeholder_colour_in_favour_of_the_measured_one():
    sofa = SpottedObject(semantic_type="sofa", name="sofa", room_id="living_room", color="#23435F")
    plan = coerce_object_plan({"items": [
        {"name": "sofa", "semantic_type": "sofa", "room_id": "living_room", "spotted_index": 0,
         "color_hint": "#0000FF"},
        {"name": "lamp", "semantic_type": "floor_lamp", "room_id": "living_room", "color_hint": "#C8A165"},
    ]}, _analysis(sofa), provider="t")
    colours = {i.semantic_type: i.color_hint for i in plan.items}
    assert colours == {"sofa": "#23435F", "floor_lamp": "#C8A165"}


# ── 4. a piece that is not in the photo is caught ────────────────────────

class _Looker:
    def __init__(self, answers):
        self.answers = answers

    def check_element_crop(self, crop, room_type, vertical):
        return self.answers.get(crop.name, {})


def _two_pieces(tmp_path):
    (tmp_path / "c").mkdir()
    _png(tmp_path / "c" / "sofa.png")
    _png(tmp_path / "c" / "table.png")
    sofa = SpottedObject(semantic_type="sofa", name="sofa", room_id="living_room",
                         image_ref="in_1", crop_ref="c/sofa.png", color="#23435F")
    table = SpottedObject(semantic_type="coffee_table", name="coffee table", room_id="living_room",
                          image_ref="in_1", crop_ref="c/table.png", color="#1F3956")
    return _analysis(sofa, table)


def _sees(what, sem, certain=True):
    return {"sees": what, "semantic_type": sem, "fills_frame": True, "certain": certain}


def _unchanged(analysis):
    return [(s.semantic_type, s.crop_ref, s.color) for s in analysis.spotted_objects]


def test_a_box_that_shows_another_piece_is_flagged_for_the_client_not_deleted(tmp_path):
    """Advisory by measurement: the live 3B model's second look was wrong often
    enough (a clear sofa read as 'a corner of a bed') that acting on it would
    delete real furniture. The client decides on the review screen."""
    analysis = _two_pieces(tmp_path)
    before = _unchanged(analysis)
    warnings = confirm_spotted_crops(analysis, _Looker({
        "sofa.png": _sees("blue sofa", "sofa"), "table.png": _sees("bottom of a blue sofa", "sofa")}),
        tmp_path, "residential")
    assert _unchanged(analysis) == before
    assert len(warnings) == 1 and warnings[0].startswith("coffee table: may not be in the photo")
    assert "the sofa" in warnings[0]


def test_a_box_that_shows_something_else_asks_for_a_check(tmp_path):
    analysis = _two_pieces(tmp_path)
    before = _unchanged(analysis)
    warnings = confirm_spotted_crops(analysis, _Looker({
        "sofa.png": _sees("blue sofa", "sofa"), "table.png": _sees("a wooden stool", "stool")}),
        tmp_path, "residential")
    assert _unchanged(analysis) == before
    assert warnings == ["coffee table: a second look at its box saw 'a wooden stool'; check it on the review screen"]


def test_a_matching_answer_says_nothing(tmp_path):
    analysis = _two_pieces(tmp_path)
    assert confirm_spotted_crops(analysis, _Looker({
        "sofa.png": _sees("blue sofa", "sofa"), "table.png": _sees("low coffee table", "coffee_table")}),
        tmp_path, "residential") == []


@pytest.mark.parametrize("answer", [{}, _sees("blue sofa", "sofa", certain=False)])
def test_no_answer_or_an_unsure_one_changes_nothing(tmp_path, answer):
    analysis = _two_pieces(tmp_path)
    assert confirm_spotted_crops(analysis, _Looker({"table.png": answer}), tmp_path, "residential") == []
    assert [s.crop_ref for s in analysis.spotted_objects] == ["c/sofa.png", "c/table.png"]


# ── 5. nothing faces itself ──────────────────────────────────────────────

def test_a_relation_to_itself_becomes_against_the_wall():
    plan = coerce_object_plan({"items": [
        {"object_key": "living_room.seating.1", "name": "sofa", "semantic_type": "sofa",
         "room_id": "living_room", "relation_type": "facing", "relation_target": "living_room.seating.1"},
    ]}, _analysis(), provider="t")
    assert plan.items[0].relation.type == "against_wall"
    assert plan.items[0].relation.target_key is None
    assert any("pointed at itself" in w for w in plan.warnings)


# ── 6. each piece's negative prompt fits that piece ──────────────────────

def test_the_rug_is_not_told_to_avoid_rugs():
    assert "rug" in ELEMENT_NEGATIVE
    assert "rug" not in [w.strip() for w in element_negative("rug").split(",")]


def test_the_other_pieces_are_named_and_the_piece_itself_is_not():
    neg = [w.strip() for w in element_negative("coffee_table", ["sofa", "floor_lamp", "coffee_table"]).split(",")]
    assert neg[:2] == ["sofa", "floor lamp"]
    assert "coffee table" not in neg
    assert "multiple objects" in neg


def test_at_most_six_other_pieces_are_named():
    others = [f"type_{i}" for i in range(10)]
    neg = element_negative("sofa", others)
    assert sum(1 for o in others if o.replace("_", " ") in neg) == 6


def test_the_recipe_version_moved_so_old_pictures_are_repainted():
    from app.jobs.handlers.element_images import RECIPE_VERSION

    assert RECIPE_VERSION != "p20.1"
