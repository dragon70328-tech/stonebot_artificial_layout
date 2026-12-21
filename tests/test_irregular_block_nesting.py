from __future__ import annotations

import shapely
from shapely import affinity

from src import workflow
from src.constraints import PROFILE_WATERJET
from src.irregular_block_nesting import (
    _BlockPiece,
    _make_pair_template,
    _separate_and_anchor,
    contact_transforms,
    is_contact_block_candidate,
    nest_contact_blocks,
)
from src.models import NestingResult, Part, Sheet
from src.nesting import validate_nesting
from src.units import UnitSystem


def _part(index: int, polygon, *, label: str = "T1") -> Part:
    return Part(
        id=index,
        number=f"{label}-{index + 1}",
        polygon=polygon,
        outer_polygon=polygon,
        original_number=label,
        material_group="T",
        packing_group="T",
        area=polygon.area,
        thickness_mm=20.0,
    )


def _trapezoid():
    return shapely.Polygon(
        [
            (269.9, 0.0),
            (45.8, 0.0),
            (0.0, 157.3),
            (269.9, 157.3),
        ]
    )


def test_contact_transforms_align_partial_unequal_edges_without_overlap():
    placed = shapely.box(0, 0, 200, 100)
    moving = shapely.box(0, 0, 300, 100)
    candidates = contact_transforms(moving, [placed])
    assert candidates
    for candidate in candidates:
        assert candidate.polygon.intersection(placed).area < 1e-6
        assert candidate.contact > 0


def test_best_pair_uses_slanted_edge_to_form_rectangle():
    family = ("family",)
    template = _make_pair_template(family, _trapezoid())
    assert template.count == 2
    union = shapely.union_all(
        [piece.polygon for piece in template.pieces],
        grid_size=0.001,
    )
    x0, y0, x1, y1 = union.bounds
    assert union.area / ((x1 - x0) * (y1 - y0)) > 0.999


def test_micro_separation_keeps_part_dimensions_unchanged():
    family = ("family",)
    base = shapely.box(0, 0, 200, 100)
    pieces = [
        _BlockPiece(family, 0.0, 0.0, 0.0, base),
        _BlockPiece(
            family,
            0.0,
            199.999,
            0.0,
            affinity.translate(base, xoff=199.999),
        ),
    ]
    separated, _union, _width, _height = _separate_and_anchor(pieces)
    for original, current in zip(pieces, separated):
        assert abs(original.polygon.area - current.polygon.area) < 1e-6
        b = current.polygon.bounds
        assert abs((b[2] - b[0]) - 200.0) < 0.01
        assert abs((b[3] - b[1]) - 100.0) < 0.01
    assert (
        separated[0].polygon.intersection(separated[1].polygon).area
        <= 1e-7
    )


def test_contact_block_nesting_packs_repeated_parts_without_overlap():
    shape = _trapezoid()
    parts = [
        _part(index, affinity.translate(shape, xoff=index * 1000))
        for index in range(12)
    ]
    assert is_contact_block_candidate(parts)
    result = nest_contact_blocks(
        parts,
        3200.0,
        1600.0,
        20.0,
        seed=3,
        pack_trials=120,
    )
    assert result.total_parts == 12
    assert result.total_sheets >= 1
    assert not validate_nesting(result, 3200.0, 1600.0)
    assert sorted(part.id for sheet in result.sheets for part in sheet.parts) == list(range(12))


def test_one_off_dominated_material_falls_back_outside_block_path():
    parts = [
        _part(
            index,
            shapely.box(0, 0, 100 + index * 7, 80 + index * 3),
        )
        for index in range(12)
    ]
    assert not is_contact_block_candidate(parts)


def test_workflow_routes_contact_blocks_to_new_engine(monkeypatch):
    poly = shapely.box(0, 0, 100, 100)
    part = _part(1, poly)
    captured = {}

    def fake_contact_blocks(parts, width, height, thickness, **kwargs):
        captured.update(
            parts=parts,
            width=width,
            height=height,
            thickness=thickness,
            **kwargs,
        )
        sheet = Sheet(1, width, height, thickness, [part])
        return NestingResult(
            sheets=[sheet],
            unit="metric",
            total_parts=1,
            total_sheets=1,
            total_part_area=poly.area,
            total_sheet_area=sheet.total_area,
        )

    monkeypatch.setattr(
        workflow,
        "is_contact_block_candidate",
        lambda parts: True,
    )
    monkeypatch.setattr(workflow, "nest_contact_blocks", fake_contact_blocks)
    result, normal_count, special_count, minimum, _pair_min = (
        workflow._nest_one_group(
            [part],
            1000.0,
            1000.0,
            None,
            None,
            20.0,
            UnitSystem.METRIC,
            PROFILE_WATERJET,
            None,
            1,
            7,
            0.0,
            True,
            candidate_mode="contact_blocks",
        )
    )
    assert result.total_sheets == 1
    assert normal_count == 1
    assert special_count == 0
    assert minimum == 1
    assert captured["seed"] == 7
    assert captured["pack_trials"] == 12000


def test_cached_catalog_reuses_canonical_geometry_across_materials():
    base = _trapezoid()
    parts_a = [
        _part(index, affinity.translate(base, xoff=index * 1000))
        for index in range(8)
    ]
    # Same decimetre-rounded signature, but sub-micron CAD roundoff differs.
    coords = list(base.exterior.coords[:-1])
    coords[0] = (coords[0][0] + 0.0004, coords[0][1] + 0.0003)
    perturbed = shapely.Polygon(coords)
    parts_b = [
        _part(index, affinity.translate(perturbed, xoff=index * 1000))
        for index in range(8)
    ]
    for part in parts_b:
        part.material_group = "U"
        part.packing_group = "U"
        part.original_number = "U1"
        part.number = f"U1-{part.id + 1}"
    assert is_contact_block_candidate(parts_a)
    assert is_contact_block_candidate(parts_b)
    result_a = nest_contact_blocks(
        parts_a,
        3200.0,
        1600.0,
        seed=5,
        pack_trials=80,
    )
    result_b = nest_contact_blocks(
        parts_b,
        3200.0,
        1600.0,
        seed=5,
        pack_trials=80,
    )
    assert not validate_nesting(result_a, 3200.0, 1600.0)
    assert not validate_nesting(result_b, 3200.0, 1600.0)
