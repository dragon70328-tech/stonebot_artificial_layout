import math
from types import SimpleNamespace

import ezdxf
import pytest
from shapely import affinity
from shapely.geometry import Polygon

from src.acis_regions import (
    RegionCurveFidelityError,
    RegionCurveRecovery,
    _dxf_arc_spec,
    _sample_dxf_arc,
    attach_acis_region_curves,
    validate_nested_dxf_curve_fidelity,
    validate_numbered_dxf_curve_fidelity,
)
from src import dxf_writer
from src.dxf_writer import (
    _vertex_inside_arc,
    write_nested_dxf,
    write_numbered_parts_dxf,
)
from src.models import NestingResult, Part, Sheet
from src.nesting_revisions import layout_from_result, result_from_revision
from src.pairing import nest_parts_deepnest_paired
from src.plugin_context import _decode_result, _encode_result
from src.deepnest_engine import nest_parts_deepnest
from src.nesting import nest_parts


def test_dxf_arc_spec_reverses_clockwise_traversal_to_ccw():
    center = (100.0, 200.0)
    radius = 50.0
    # Geometry traverses clockwise from 315 deg to 308 deg.
    params = [
        math.radians(315.0)
        - math.radians(7.0) * index / 12
        for index in range(13)
    ]
    samples = [
        (
            center[0] + radius * math.cos(angle),
            center[1] + radius * math.sin(angle),
        )
        for angle in params
    ]

    spec = _dxf_arc_spec(center, radius, samples)

    assert spec["type"] == "arc"
    assert spec["start_angle"] == pytest.approx(308.0)
    assert spec["end_angle"] == pytest.approx(315.0)
    assert spec["radius"] == radius


def test_small_arc_interior_sample_is_not_left_in_polyline_run():
    arc = {
        "type": "arc",
        "center": (0.0, 0.0),
        "radius": 2350.0,
        "start_angle": 0.0,
        "end_angle": 5.0,
    }
    angle = math.radians(0.4)
    x = arc["radius"] * math.cos(angle)
    y = arc["radius"] * math.sin(angle)

    assert _vertex_inside_arc(arc, x, y) is True
    assert _vertex_inside_arc(arc, arc["radius"], 0.0) is False
    end = math.radians(5.0)
    assert _vertex_inside_arc(
        arc,
        arc["radius"] * math.cos(end),
        arc["radius"] * math.sin(end),
    ) is False


def test_attach_acis_regions_is_disabled_without_configured_layers():
    assert attach_acis_region_curves(
        [],
        object(),
        region_layers=[],
    ) == RegionCurveRecovery(0, 0, 0, [], [])


def _quarter_arc_part():
    samples = _sample_dxf_arc((0.0, 0.0), 100.0, 0.0, 90.0)
    polygon = Polygon(samples + [(0.0, 0.0)])
    arc = {
        "type": "arc",
        "center": (0.0, 0.0),
        "radius": 100.0,
        "start_angle": 0.0,
        "end_angle": 90.0,
    }
    return Part(
        id=1,
        number="CURVE-1",
        polygon=polygon,
        outer_polygon=polygon,
        original_number="CURVE-1",
        area=polygon.area,
        label_position=(30.0, 20.0),
        outer_arcs=[arc],
        source_outer_polygon=polygon,
        acis_curve_source=True,
        acis_region_handle="REGION-1",
    )


def test_minimal_dxf_rechecks_sources_region_geometry_after_write(tmp_path):
    part = _quarter_arc_part()
    output = tmp_path / "curve_original.dxf"

    write_numbered_parts_dxf(
        [part],
        str(output),
        include_dimensions=False,
        include_materials=False,
        include_closure_checks=False,
        preserve_original_labels=True,
    )

    doc, auditor = ezdxf.recover.readfile(output)
    assert not auditor.has_errors
    assert [entity.dxftype() for entity in doc.modelspace()] == [
        "ARC",
        "LWPOLYLINE",
        "TEXT",
    ]
    assert validate_numbered_dxf_curve_fidelity(output, [part]) == []


def test_curve_fidelity_gate_rejects_straight_chord_replacement(tmp_path):
    part = _quarter_arc_part()
    output = tmp_path / "wrong_chord.dxf"
    doc = ezdxf.new("AC1027")
    doc.layers.add("OUTER")
    doc.layers.add("NUMBERS")
    msp = doc.modelspace()
    outline = msp.add_lwpolyline(
        [
            (100.0, 0.0),
            (0.0, 100.0),
            (0.0, 0.0),
            (100.0, 0.0),
        ],
        dxfattribs={"layer": "OUTER"},
    )
    label = msp.add_text("CURVE-1", dxfattribs={"layer": "NUMBERS"})
    group = doc.groups.new("PART_CURVE-1")
    group.extend([outline, label])
    doc.saveas(output)

    issues = validate_numbered_dxf_curve_fidelity(output, [part])

    assert any("真 ARC 数量不一致" in issue for issue in issues)
    assert any("最大偏差" in issue for issue in issues)


def test_numbered_curve_fidelity_accepts_repeated_original_codes(tmp_path):
    first = _quarter_arc_part()
    shifted_polygon = affinity.translate(
        first.outer_polygon,
        xoff=500.0,
    )
    second_arc = {
        **first.outer_arcs[0],
        "center": (500.0, 0.0),
    }
    second = Part(
        id=2,
        number=first.number,
        polygon=shifted_polygon,
        outer_polygon=shifted_polygon,
        original_number=first.original_number,
        area=first.area,
        label_position=(530.0, 20.0),
        outer_arcs=[second_arc],
        source_outer_polygon=shifted_polygon,
        acis_curve_source=True,
        acis_region_handle="REGION-2",
    )
    output = tmp_path / "repeated_curve_codes.dxf"

    write_numbered_parts_dxf(
        [first, second],
        str(output),
        preserve_original_labels=True,
    )

    doc, auditor = ezdxf.recover.readfile(output)
    assert not auditor.has_errors
    assert set(dict(doc.groups)) >= {
        "PART_CURVE-1",
        "PART_CURVE-1_2",
    }
    assert validate_numbered_dxf_curve_fidelity(
        output,
        [first, second],
    ) == []


def _nested_curve_result(rotation: float = 90.0):
    source = _quarter_arc_part()
    origin = (
        float(source.outer_polygon.centroid.x),
        float(source.outer_polygon.centroid.y),
    )
    rotated = affinity.rotate(
        source.outer_polygon,
        rotation,
        origin=origin,
    )
    dx = 520.0 - rotated.bounds[0]
    dy = 340.0 - rotated.bounds[1]
    placed_outer = affinity.translate(
        rotated,
        xoff=dx,
        yoff=dy,
    )
    placed = Part(
        id=source.id,
        number=source.number,
        polygon=placed_outer,
        outer_polygon=placed_outer,
        original_number=source.original_number,
        area=source.area,
        label_position=(560.0, 380.0),
        outer_arcs=list(source.outer_arcs),
        source_outer_polygon=source.outer_polygon,
        placement_rot=rotation,
        acis_curve_source=True,
        acis_region_handle="REGION-1",
    )
    sheets = [
        Sheet(
            index=index,
            width=1000.0,
            height=800.0,
            thickness=20.0,
            parts=[placed] if index == 8 else [],
        )
        for index in range(1, 9)
    ]
    return NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=1,
        total_sheets=len(sheets),
        total_part_area=source.area,
        total_sheet_area=sum(sheet.total_area for sheet in sheets),
    )


@pytest.mark.parametrize("rotation", [0.0, 37.5, 90.0])
def test_nested_dxf_rechecks_acis_curves_in_placed_sheet_coordinates(
    tmp_path,
    rotation,
):
    result = _nested_curve_result(rotation)
    output = tmp_path / "curved_nested.dxf"

    write_nested_dxf(result, str(output))

    doc, auditor = ezdxf.recover.readfile(output)
    assert not auditor.has_errors
    group = dict(doc.groups)["PART_CURVE-1"]
    by_handle = {
        entity.dxf.handle: entity
        for entity in doc.modelspace()
    }
    entities = [
        by_handle[handle]
        for handle in group.handles()
        if handle in by_handle
    ]
    actual_arcs = [
        entity
        for entity in entities
        if entity.dxftype() == "ARC"
        and entity.dxf.layer == "OUTER"
    ]
    assert len(actual_arcs) == 1

    # Sheet 8 is at grid column 2, row 2: (1200, 1000) offset. The source
    # quarter arc is rotated and moved to (520, 340) in-sheet.
    from src.source_curves import placement_transform, transform_spec

    placed = result.sheets[7].parts[0]
    degrees, origin, dx, dy = placement_transform(placed)
    expected = transform_spec(
        placed.outer_arcs[0],
        degrees=degrees,
        origin=origin,
        dx=dx + 1200.0,
        dy=dy + 1000.0,
    )
    actual = actual_arcs[0]
    assert actual.dxf.center.x == pytest.approx(expected["center"][0], abs=1e-6)
    assert actual.dxf.center.y == pytest.approx(expected["center"][1], abs=1e-6)
    assert actual.dxf.radius == pytest.approx(expected["radius"], abs=1e-6)
    assert actual.dxf.start_angle == pytest.approx(
        expected["start_angle"],
        abs=1e-6,
    )
    assert actual.dxf.end_angle == pytest.approx(
        expected["end_angle"],
        abs=1e-6,
    )
    assert validate_nested_dxf_curve_fidelity(
        output,
        result,
        [(0.0, 0.0)] * 7 + [(1200.0, 1000.0)],
    ) == []


def test_nested_dxf_curve_gate_detects_tampered_arc(tmp_path):
    result = _nested_curve_result()
    output = tmp_path / "curved_nested.dxf"
    write_nested_dxf(result, str(output))

    doc, _auditor = ezdxf.recover.readfile(output)
    group = dict(doc.groups)["PART_CURVE-1"]
    by_handle = {
        entity.dxf.handle: entity
        for entity in doc.modelspace()
    }
    arc = next(
        by_handle[handle]
        for handle in group.handles()
        if handle in by_handle
        and by_handle[handle].dxftype() == "ARC"
    )
    arc.dxf.center = (arc.dxf.center.x + 0.5, arc.dxf.center.y)
    tampered = tmp_path / "curved_nested_tampered.dxf"
    doc.saveas(tampered)

    issues = validate_nested_dxf_curve_fidelity(
        tampered,
        result,
        [(0.0, 0.0)] * 7 + [(1200.0, 1000.0)],
    )

    assert any("圆弧圆心/半径/起止角与源 REGION 不一致" in item for item in issues)


def test_nested_dxf_curve_gate_fails_closed_and_deletes_bad_output(
    tmp_path,
    monkeypatch,
):
    result = _nested_curve_result()
    output = tmp_path / "bad_nested.dxf"

    def wrong_emit(msp, part, outer, ox, oy, layer, specs):
        points = [
            (float(x) + ox, float(y) + oy)
            for x, y in outer.exterior.coords
        ]
        return [
            msp.add_lwpolyline(points, dxfattribs={"layer": layer}),
        ]

    monkeypatch.setattr(dxf_writer, "_emit_outer_entities", wrong_emit)

    with pytest.raises(
        RegionCurveFidelityError,
        match="排板 DXF 与源 ACIS REGION",
    ):
        write_nested_dxf(result, str(output))

    assert not output.exists()


@pytest.mark.parametrize(
    ("engine_name", "nest"),
    [
        (
            "bridge",
            lambda part: nest_parts(
                [part],
                400.0,
                400.0,
                20.0,
                unit="metric",
                trials=1,
                rotations=(0.0,),
            ),
        ),
        (
            "deepnest",
            lambda part: nest_parts_deepnest(
                [part],
                400.0,
                400.0,
                20.0,
                unit="metric",
                trials=1,
                rotations=(0.0,),
            ),
        ),
    ],
)
def test_standard_engines_preserve_acis_metadata_for_nested_gate(
    tmp_path,
    engine_name,
    nest,
    monkeypatch,
):
    source = _quarter_arc_part()

    result = nest(source)

    placed = result.sheets[0].parts[0]
    assert placed.acis_curve_source is True
    assert placed.acis_region_handle == "REGION-1"

    output = tmp_path / f"{engine_name}_curved_nested.dxf"
    write_nested_dxf(result, str(output))

    doc, auditor = ezdxf.recover.readfile(output)
    assert not auditor.has_errors
    assert [
        entity.dxftype()
        for entity in doc.modelspace()
        if entity.dxf.layer == "OUTER"
    ].count("ARC") == 1

    def wrong_emit(msp, part, outer, ox, oy, layer, specs):
        points = [
            (float(x) + ox, float(y) + oy)
            for x, y in outer.exterior.coords
        ]
        return [msp.add_lwpolyline(points, dxfattribs={"layer": layer})]

    monkeypatch.setattr(dxf_writer, "_emit_outer_entities", wrong_emit)
    failed = tmp_path / f"{engine_name}_curved_nested_failed.dxf"
    with pytest.raises(
        RegionCurveFidelityError,
        match="排板 DXF 与源 ACIS REGION",
    ):
        write_nested_dxf(result, str(failed))
    assert not failed.exists()


def test_plugin_context_roundtrip_preserves_acis_metadata(tmp_path):
    source_result = _nested_curve_result(90.0)

    restored = _decode_result(_encode_result(source_result))
    assert restored is not None
    restored_part = restored.sheets[7].parts[0]

    assert restored_part.acis_curve_source is True
    assert restored_part.acis_region_handle == "REGION-1"
    assert restored_part.source_outer_polygon is not None
    assert restored_part.placement_rot == 90.0
    source_arc = source_result.sheets[7].parts[0].outer_arcs[0]
    restored_arc = restored_part.outer_arcs[0]
    assert restored_arc["type"] == source_arc["type"]
    assert tuple(restored_arc["center"]) == tuple(source_arc["center"])
    assert restored_arc["radius"] == source_arc["radius"]
    assert restored_arc["start_angle"] == source_arc["start_angle"]
    assert restored_arc["end_angle"] == source_arc["end_angle"]

    output = tmp_path / "context_roundtrip.dxf"
    write_nested_dxf(restored, str(output))
    assert output.exists()


def test_nesting_revision_roundtrip_preserves_acis_metadata(tmp_path):
    result = _nested_curve_result(37.5)
    outcome = SimpleNamespace(
        material_summary=[],
        total_min_sheets=len(result.sheets),
        total_normal_parts=result.total_parts,
        total_special_parts=0,
        total_special_pair_min_sheets=None,
        elapsed_seconds=0.0,
    )
    layout = layout_from_result(result, outcome, template=False)

    restored = result_from_revision(SimpleNamespace(layout=layout))
    restored_part = restored.sheets[7].parts[0]

    assert restored_part.acis_curve_source is True
    assert restored_part.acis_region_handle == "REGION-1"
    assert restored_part.source_outer_polygon is not None
    assert restored_part.placement_rot == 37.5

    output = tmp_path / "revision_roundtrip.dxf"
    write_nested_dxf(restored, str(output))
    assert output.exists()


def test_legacy_pairing_preserves_acis_metadata_for_nested_gate(tmp_path):
    first = _quarter_arc_part()
    second_outer = affinity.translate(first.outer_polygon, xoff=500.0)
    second_polygon = affinity.translate(first.polygon, xoff=500.0)
    second = Part(
        id=2,
        number="CURVE-2",
        polygon=second_polygon,
        outer_polygon=second_outer,
        original_number="CURVE-2",
        area=first.area,
        label_position=(530.0, 20.0),
        outer_arcs=[{**first.outer_arcs[0], "center": (500.0, 0.0)}],
        source_outer_polygon=second_outer,
        acis_curve_source=True,
        acis_region_handle="REGION-2",
    )

    result = nest_parts_deepnest_paired(
        [first, second],
        1000.0,
        800.0,
        20.0,
        trials=1,
        rotations=(0.0,),
    )
    placed = [part for sheet in result.sheets for part in sheet.parts]

    assert len(placed) == 2
    assert all(part.acis_curve_source for part in placed)
    assert {part.acis_region_handle for part in placed} == {
        "REGION-1",
        "REGION-2",
    }

    output = tmp_path / "legacy_pairing.dxf"
    write_nested_dxf(result, str(output))
    assert output.exists()
