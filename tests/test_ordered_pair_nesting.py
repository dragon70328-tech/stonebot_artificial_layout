import itertools
import json

import pytest
from shapely import affinity
from shapely.geometry import Polygon, box

from src.rule_contracts import RuleVersion
from src.rule_registry import DEFAULT_RULES_DIR
from src.nesting import validate_nesting
from src.ordered_pair_nesting import (
    OrderedPairingParameters,
    _build_plan,
    _module_records,
    _rigid_shape_signature,
    nest_ordered_pairs,
    resolve_ordered_pairing_parameters,
)
from src.models import Part

_IDS = itertools.count(1)


def _part(number, geometry):
    return Part(
        id=next(_IDS),
        number=number,
        polygon=geometry,
        outer_polygon=geometry,
        holes=[],
        original_number=number.split("-")[0],
        material_group="M1",
        packing_group="M1",
        area=geometry.area,
        label_position=(geometry.centroid.x, geometry.centroid.y),
    )


def test_ordered_pairs_large_first_and_small_fill_preserves_grid_direction():
    parts = [
        _part(f"BIG-{index}", box(index * 3000.0, 0.0, index * 3000.0 + 500.0, 400.0))
        for index in range(1, 4)
    ]
    parts += [
        _part(f"SMALL-{index}", box(index * 3000.0, 1000.0, index * 3000.0 + 100.0, 1150.0))
        for index in range(1, 5)
    ]
    stats = {}

    result = nest_ordered_pairs(
        parts,
        1200.0,
        1000.0,
        20.0,
        stats=stats,
    )

    assert result.total_parts == 7
    assert result.total_sheets == 1
    assert validate_nesting(result, 1200.0, 1000.0) == []
    assert stats["ordered_pair_templates"] == 1
    assert stats["ordered_large_singles"] == 1
    assert stats["ordered_small_parts"] == 4
    assert stats["ordered_small_pairs"] == 2
    assert stats["ordered_small_singles"] == 0
    assert stats["ordered_orientation_consistent"] is True

    plan = _build_plan(parts, small_remainder_mode="pair")
    records = _module_records(plan, {family: 0.0 for family in plan.family_pools})
    areas = [record.unit_area for record in records]
    assert areas == sorted(areas, reverse=True)
    assert all(record.unit_area >= 150_000.0 for record in records[:2])
    assert all(record.unit_area < 150_000.0 for record in records[2:])


def test_ordered_pair_family_tolerates_source_coordinate_noise():
    base = Polygon(
        [(0, 0), (500, 0), (420, 360), (80, 390), (0, 250)]
    )
    noisy = Polygon(
        [
            (x + dx, y + dy)
            for (x, y), (dx, dy) in zip(
                base.exterior.coords,
                [(0.01, -0.01), (-0.01, 0.01), (0.01, 0.01),
                 (-0.01, -0.01), (0.01, 0.01), (0.01, -0.01)],
            )
        ]
    )

    assert _rigid_shape_signature(base) == _rigid_shape_signature(noisy)


def test_ordered_pair_family_does_not_merge_mirror_shapes():
    shape = Polygon([(0, 0), (500, 0), (500, 180), (260, 300), (0, 240)])
    mirrored = affinity.scale(shape, xfact=-1.0, yfact=1.0, origin=(250, 0))

    assert _rigid_shape_signature(shape) != _rigid_shape_signature(mirrored)


def test_unlike_leftovers_pair_into_near_rectangle_when_quality_passes():
    # One asymmetric cut through a 400x300 rectangle creates two distinct
    # parts which share the full 412 mm cut edge and rebuild the rectangle.
    lower = Polygon([(0, 0), (400, 0), (400, 100), (0, 250)])
    upper = Polygon([(0, 250), (400, 100), (400, 300), (0, 300)])
    parts = [
        _part("UNIQUE-LOW", lower),
        _part("UNIQUE-UP", upper),
    ]
    stats = {}

    result = nest_ordered_pairs(
        parts,
        500.0,
        400.0,
        20.0,
        stats=stats,
    )

    assert result.total_sheets == 1
    assert result.total_parts == 2
    assert validate_nesting(result, 500.0, 400.0) == []
    assert stats["ordered_complementary_pairs"] == 1
    assert stats["ordered_complementary_fill_rates"] == [100.0]
    assert stats["ordered_large_singles"] == 0


def test_unlike_leftovers_stay_single_when_pairing_adds_no_rectangular_value():
    long_part = box(0.0, 0.0, 200.0, 100.0)
    square_part = box(500.0, 0.0, 580.0, 80.0)
    parts = [
        _part("UNIQUE-LONG", long_part),
        _part("UNIQUE-SQUARE", square_part),
    ]
    stats = {}

    result = nest_ordered_pairs(
        parts,
        400.0,
        200.0,
        20.0,
        stats=stats,
    )

    assert result.total_parts == 2
    assert result.total_sheets == 1
    assert validate_nesting(result, 400.0, 200.0) == []
    assert stats["ordered_complementary_pairs"] == 0


def test_ordered_pair_parameters_override_defaults_and_are_recorded():
    parts = [
        _part("BIG-1", box(0.0, 0.0, 500.0, 400.0)),
        _part("BIG-2", box(3000.0, 0.0, 3500.0, 400.0)),
    ]
    stats = {}

    result = nest_ordered_pairs(
        parts,
        1200.0,
        1000.0,
        stats=stats,
        parameters={
            "small_area_ratio": 0.35,
            "complementary_min_fill": 0.9,
        },
    )

    assert result.total_sheets == 1
    assert stats["ordered_effective_parameters"]["small_area_ratio"] == 0.35
    assert (
        stats["ordered_effective_parameters"]["complementary_min_fill"]
        == 0.9
    )
    with pytest.raises(ValueError, match="unknown ordered pairing"):
        nest_ordered_pairs(
            parts,
            1200.0,
            1000.0,
            parameters={"not_a_parameter": 1.0},
        )
    with pytest.raises(ValueError, match="small_area_ratio"):
        nest_ordered_pairs(
            parts,
            1200.0,
            1000.0,
            parameters={"small_area_ratio": 1.5},
        )


def test_ordered_pair_parameters_inherit_task_pinned_rule_defaults():
    payload = json.loads(
        (DEFAULT_RULES_DIR / "r4.json").read_text(encoding="utf-8")
    )
    payload["module_nesting_policy"]["parameters"]["small_area_ratio"] = 0.42
    payload["module_nesting_policy"]["parameters"][
        "complementary_min_contact_mm"
    ] = 180.0
    rule = RuleVersion.model_validate(payload)

    effective = resolve_ordered_pairing_parameters(
        {"complementary_min_fill": 0.88},
        rule=rule,
    )
    assert effective.small_area_ratio == 0.42
    assert effective.complementary_min_contact_mm == 180.0
    assert effective.complementary_min_fill == 0.88

    stats = {}
    result = nest_ordered_pairs(
        [
            _part("R-1", box(0.0, 0.0, 500.0, 400.0)),
            _part("R-2", box(3000.0, 0.0, 3500.0, 400.0)),
        ],
        1200.0,
        1000.0,
        parameters={"small_area_ratio": 0.4},
        rule=rule,
        stats=stats,
    )
    assert result.total_parts == 2
    assert stats["ordered_effective_parameters"]["small_area_ratio"] == 0.4
    assert (
        stats["ordered_effective_parameters"]
        ["complementary_min_contact_mm"]
        == 180.0
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"small_area_ratio": True},
        {"complementary_min_saving_mm2": float("nan")},
        {"complementary_min_contact_mm": float("inf")},
    ],
)
def test_ordered_pair_parameters_reject_non_finite_or_boolean_values(payload):
    with pytest.raises(ValueError):
        OrderedPairingParameters.from_mapping(payload)
