"""Synthetic regression tests for the generic contained_spec_groups strategy."""

from __future__ import annotations

import ezdxf

from src.spec_group_extraction import (
    ContainedSpecGroupConfig,
    extract_contained_spec_groups_from_doc,
)


def _add_group(
    msp,
    *,
    label_x: float,
    label_y: float,
    label_code: str,
    material: str,
    geometry_box: tuple[float, float, float, float],
    offset: tuple[float, float] = (0.0, 0.0),
) -> None:
    ox, oy = offset
    left, bottom, right, top = geometry_box
    msp.add_lwpolyline(
        [
            (left + ox, bottom + oy),
            (right + ox, bottom + oy),
            (right + ox, top + oy),
            (left + ox, top + oy),
        ],
        close=True,
    )
    msp.add_text(
        label_code,
        height=20,
        dxfattribs={"insert": (label_x + ox, label_y + oy)},
    )
    msp.add_text(
        f"材料：{material}",
        height=20,
        dxfattribs={"insert": (label_x + 20 + ox, label_y + oy)},
    )


def _build_doc(
    *,
    offset: tuple[float, float] = (0.0, 0.0),
    reverse: bool = False,
    include_buh_cell: bool = False,
):
    ox, oy = offset
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [
            (0 + ox, 0 + oy),
            (6000 + ox, 0 + oy),
            (6000 + ox, 2000 + oy),
            (0 + ox, 2000 + oy),
        ],
        close=True,
    )
    group_specs = [
        (100, "ST-1", (100, 500, 600, 800)),
        (1500, "ST-2", (1000, 500, 2000, 800)),
        (3000, "ST-3", (2500, 500, 3500, 800)),
        (4300, "ST-2", (4000, 500, 5500, 800)),
    ]
    if reverse:
        group_specs = list(reversed(group_specs))
    for label_x, material, geometry_box in group_specs:
        _add_group(
            msp,
            label_x=label_x,
            label_y=100,
            label_code="LH+BUH",
            material=material,
            geometry_box=geometry_box,
            offset=offset,
        )
    if include_buh_cell:
        msp.add_lwpolyline(
            [
                (8000 + ox, 0 + oy),
                (10000 + ox, 0 + oy),
                (10000 + ox, 2000 + oy),
                (8000 + ox, 2000 + oy),
            ],
            close=True,
        )
        _add_group(
            msp,
            label_x=8200,
            label_y=100,
            label_code="BUH",
            material="ST-1",
            geometry_box=(8100, 500, 8900, 800),
            offset=offset,
        )
    return doc


def _extract(doc, *, code="LH+BUH", materials=("ST-1", "ST-2")):
    return extract_contained_spec_groups_from_doc(
        doc,
        drawing_id="drawing-test",
        revision_id="revision-test",
        config=ContainedSpecGroupConfig(
            spec_code=code,
            materials=materials,
            min_geometry_per_group=1,
        ),
    )


def test_contained_groups_split_intervals_using_all_spec_labels():
    result = _extract(_build_doc())

    assert len(result.groups) == 3
    assert sorted(group.material_code for group in result.groups) == [
        "ST-1",
        "ST-2",
        "ST-2",
    ]
    assert all(group.properties["panel_count"] == 1 for group in result.groups)
    # The non-target ST-3 label at x=3000 still separates the intervals.
    ranges = [
        group.properties["x_range"]
        for group in sorted(
            result.groups,
            key=lambda group: group.properties["x_range"][0],
        )
    ]
    assert ranges[0][0] == 0.0
    assert ranges[0][1] == 800.0
    assert ranges[1][0] == 800.0
    assert ranges[1][1] == 2250.0
    assert ranges[2][0] == 3650.0
    assert ranges[2][1] == 6000.0
    assert result.issues == []


def test_spec_code_is_matched_exactly_and_target_materials_filter_output():
    doc = _build_doc(include_buh_cell=True)

    lh_buh = _extract(doc, code="LH+BUH", materials=("ST-1", "ST-2"))
    buh = _extract(doc, code="BUH", materials=("ST-1", "ST-2"))

    assert len(lh_buh.groups) == 3
    assert len(buh.groups) == 1
    assert buh.groups[0].material_code == "ST-1"
    assert buh.groups[0].spec_code == "BUH"
    assert all(group.spec_code == "LH+BUH" for group in lh_buh.groups)


def test_group_ids_survive_translation_entity_order_and_handle_changes():
    original = _extract(
        _build_doc(offset=(0, 0), reverse=False),
        materials=("ST-1", "ST-2"),
    )
    perturbed = _extract(
        _build_doc(offset=(10000, 25000), reverse=True),
        materials=("ST-1", "ST-2"),
    )

    assert sorted(group.group_id for group in original.groups) == sorted(
        group.group_id for group in perturbed.groups
    )
    assert sorted(
        group.material_code for group in original.groups
    ) == sorted(group.material_code for group in perturbed.groups)
