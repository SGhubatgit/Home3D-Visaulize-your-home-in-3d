"""A weak model's plan must not put a rug on a sofa or turn a sofa into a 2 m cube.

Found end to end on 2026-10-08 with a local 3B model: the object plan said
placement "on_surface" for a coffee table, a floor lamp and a rug (naming the
sofa as their support) and wrote (2, 2, 2) / (1, 1, 1) for the sofa and the
coffee table. The compiler found nothing to rest the three pieces on and
dropped them; the sofa was built as a 2 m cube. The first test reproduces that
exact plan and requires every piece to land in the room at a sane size.
"""
from __future__ import annotations

import pytest

from app.intelligence import InputBundle
from app.intelligence.mock_provider import MockProvider
from app.intelligence.schema import ObjectPlanItem
from app.planning import compile_scene, place_objects, resolve_plan
from app.intelligence import vocab
from app.planning.asset_decision import _plausible_dims, decide_asset

BRIEF = "Warm modern living room with a sofa, a coffee table, a floor lamp and a rug."


@pytest.fixture
def style(env):
    bundle = InputBundle(project_id="proj_plaus", description=BRIEF)
    mock = MockProvider()
    return mock.create_style_spec(mock.analyze_input(bundle), bundle)


def _item(sem: str, placement: str = "floor", dims=None, **kw) -> ObjectPlanItem:
    return ObjectPlanItem(object_key=f"living_room.{sem}.1", semantic_type=sem, room_id="living_room",
                          placement=placement, approx_dimensions=dims, **kw)


def test_the_plan_a_small_model_wrote_still_puts_every_piece_in_the_room(env):
    """The exact items from the 2026-10-08 run, through the real placement path."""
    bundle = InputBundle(project_id="proj_plaus", description=BRIEF)
    mock = MockProvider()
    analysis = mock.analyze_input(bundle)
    style = mock.create_style_spec(analysis, bundle)
    scene, _ = compile_scene("proj_plaus", analysis, style, name="t")
    plan = mock.plan_objects(analysis, style, bundle)
    room = next(r.room_id for r in scene.rooms if r.type == "living_room")
    plan.items = [
        ObjectPlanItem(object_key=f"{room}.seating.1", semantic_type="sofa", room_id=room, family="seating",
                       placement="floor", approx_dimensions=(2.0, 2.0, 2.0)),
        ObjectPlanItem(object_key=f"{room}.table.1", semantic_type="coffee_table", room_id=room, family="table",
                       placement="on_surface", support_key="sofa", approx_dimensions=(1.0, 1.0, 1.0)),
        ObjectPlanItem(object_key=f"{room}.lighting.1", semantic_type="floor_lamp", room_id=room, family="lighting",
                       placement="on_surface", support_key="sofa", approx_dimensions=(0.35, 1.6, 0.35)),
        ObjectPlanItem(object_key=f"{room}.textile.1", semantic_type="rug", room_id=room, family="textile",
                       placement="on_surface", approx_dimensions=(2.4, 0.03, 1.7)),
    ]
    ops, warnings = place_objects(scene, plan, resolve_plan(plan, style))
    placed = {op.object.semantic_type: op.object for op in ops}
    assert set(placed) == {"sofa", "coffee_table", "floor_lamp", "rug"}, (sorted(placed), warnings)
    assert not [w for w in warnings if "no surface" in w], warnings
    assert placed["sofa"].dimensions == pytest.approx((2.1, 0.85, 0.9)), "a sofa is not a 2 m cube"
    assert placed["coffee_table"].dimensions == pytest.approx((1.1, 0.42, 0.6))
    assert all(o.mount == "floor" for o in placed.values())


@pytest.mark.parametrize("sem", ["sofa", "coffee_table", "floor_lamp", "rug", "armchair", "bed", "tv_unit",
                                 "dining_table", "wardrobe", "side_table", "bookshelf"])
def test_furniture_that_cannot_rest_on_another_piece_stays_on_the_floor(style, sem):
    for claimed in ("on_surface", "wall", "ceiling"):
        assert decide_asset(_item(sem, claimed), style).mount == "floor", (sem, claimed)


@pytest.mark.parametrize("sem", ["table_lamp", "vase", "pillows", "books", "tray", "throw"])
def test_pieces_that_do_rest_on_surfaces_still_do(style, sem):
    assert decide_asset(_item(sem, "on_surface"), style).mount == "surface"


def test_ceiling_and_wall_pieces_keep_their_mounts(style):
    assert decide_asset(_item("pendant_lamp", "ceiling"), style).mount == "ceiling"
    assert decide_asset(_item("mirror", "wall"), style).mount == "wall"


@pytest.mark.parametrize("sem, filler, typical", [
    ("sofa", (2.0, 2.0, 2.0), (2.1, 0.85, 0.9)),
    ("coffee_table", (1.0, 1.0, 1.0), (1.1, 0.42, 0.6)),
    ("armchair", (1.5, 1.5, 1.5), (0.8, 0.8, 0.85)),
])
def test_a_filler_cube_becomes_the_types_own_size(style, sem, filler, typical):
    assert decide_asset(_item(sem, dims=filler), style).dimensions == pytest.approx(typical)


def test_an_impossible_height_is_fixed_but_a_real_footprint_survives(style):
    # A 2 m tall sofa is impossible; its 2.1 x 0.9 footprint is fine.
    assert decide_asset(_item("sofa", dims=(2.1, 2.0, 0.9)), style).dimensions == pytest.approx((2.1, 0.85, 0.9))
    # A large sectional is legitimate and must come through unchanged.
    assert decide_asset(_item("sofa", dims=(3.2, 0.85, 2.4)), style).dimensions == pytest.approx((3.2, 0.85, 2.4))
    # A correctly measured piece is untouched.
    assert decide_asset(_item("coffee_table", dims=(1.2, 0.45, 0.7)), style).dimensions == pytest.approx((1.2, 0.45, 0.7))


def test_a_type_that_is_itself_a_cube_is_not_mistaken_for_filler(style):
    # A stool really is 0.45 on every side; the cube rule must not rewrite it.
    assert decide_asset(_item("stool", dims=(0.45, 0.45, 0.45)), style).dimensions == pytest.approx((0.45, 0.45, 0.45))


def test_the_size_guard_in_isolation():
    typical = (2.1, 0.85, 0.9)
    assert _plausible_dims((2.0, 2.0, 2.0), typical) == typical
    assert _plausible_dims((2.1, 0.85, 0.9), typical) == (2.1, 0.85, 0.9)
    # The band is 0.6x-1.6x of the type's height: 0.51-1.36 m for a sofa.
    assert _plausible_dims((2.1, 0.6, 0.9), typical) == (2.1, 0.6, 0.9), "a low-slung sofa is plausible"
    assert _plausible_dims((2.1, 1.3, 0.9), typical) == (2.1, 1.3, 0.9), "a tall-backed sofa is plausible"
    assert _plausible_dims((2.1, 0.4, 0.9), typical) == (2.1, 0.85, 0.9), "too low to be a sofa"
    assert _plausible_dims((2.1, 1.5, 0.9), typical) == (2.1, 0.85, 0.9), "too tall to be a sofa"


def test_every_way_of_building_a_plan_item_applies_the_rule():
    """One definition (vocab.GROUND_BOUND), enforced where the item is made."""
    # the planner's JSON path
    assert vocab.placement_for("rug", "on_surface") == "floor"
    assert vocab.placement_for("table_lamp", "on_surface") == "on_surface"
    # direct construction, as a reading or a test does - and the bogus support goes with it
    item = ObjectPlanItem(object_key="r.rug.1", semantic_type="rug", room_id="r", placement="on_surface",
                          support_key="living_room.seating.1")
    assert item.placement == "floor" and item.support_key is None
    keep = ObjectPlanItem(object_key="r.vase.1", semantic_type="vase", room_id="r", placement="on_surface",
                          support_key="r.table.1")
    assert keep.placement == "on_surface" and keep.support_key == "r.table.1", "a vase really does sit on a table"


def test_the_ground_bound_set_is_made_of_types_the_catalogue_stands_on_the_floor():
    """A type in GROUND_BOUND that the catalogue mounts elsewhere would be forced
    onto the floor wrongly."""
    from app.planning import asset_decision as ad

    for sem in vocab.GROUND_BOUND:
        default_mount = ad.DEFAULT_DIMS[sem][1] if sem in ad.DEFAULT_DIMS else (
            ad._BUILTIN_BY_TYPE[sem].mount if sem in ad._BUILTIN_BY_TYPE else vocab.PLACEMENT_BY_TYPE.get(sem, "floor"))
        assert default_mount in ("floor", "on_floor"), (sem, default_mount)


def test_a_wrong_height_does_not_cost_a_real_footprint(style):
    """Both wrong at once: the impossible height is fixed, the large footprint is kept."""
    assert decide_asset(_item("sofa", dims=(3.2, 2.0, 2.4)), style).dimensions == pytest.approx((3.2, 0.85, 2.4))
    assert _plausible_dims((3.2, 2.0, 2.4), (2.1, 0.85, 0.9)) == (3.2, 0.85, 2.4)


def test_a_type_with_no_size_of_its_own_is_left_alone(style):
    """Where there is no typical size to check against, the model's claim stands -
    the guard must not invent a verdict from a vague family default."""
    from app.planning import asset_decision as ad

    sem = "chaise_longue_with_no_catalogue_entry"
    assert sem not in ad.DEFAULT_DIMS and sem not in ad._BUILTIN_BY_TYPE
    assert decide_asset(_item(sem, dims=(2.0, 2.0, 2.0)), style).dimensions == pytest.approx((2.0, 2.0, 2.0))
