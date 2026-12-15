"""Tests for reusable extraction strategies moved out of thin scripts."""

from __future__ import annotations

import ezdxf
from shapely.geometry import Point, box

from scripts.extract_material_panels import extract
from src.extraction_strategies import (
    closed_polygons_by_handle,
    find_anchor_polygon,
    grow_adjacent_cell,
    interval_overlap_ratio,
)


def test_closed_polygons_by_handle_filters_entity_types_and_area():
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    small = msp.add_lwpolyline(
        [(0, 0), (100, 0), (100, 100), (0, 100)],
        close=True,
    )
    large = msp.add_lwpolyline(
        [(0, 0), (5000, 0), (5000, 5000), (0, 5000)],
        close=True,
    )
    circle = msp.add_circle((1000, 1000), 25)
    spline = msp.add_spline(
        [(2000, 0), (2100, 100), (2000, 200), (1900, 100)],
    )

    polygons = closed_polygons_by_handle(
        doc,
        max_area=1_000_000.0,
        entity_types=("LWPOLYLINE", "CIRCLE"),
    )

    assert str(small.dxf.handle) in polygons
    assert str(circle.dxf.handle) in polygons
    assert str(large.dxf.handle) not in polygons
    assert str(spline.dxf.handle) not in polygons


def test_anchor_and_cell_strategies_group_adjacent_panels():
    polygons = {
        "anchor": box(100, 100, 300, 300),
        "neighbor": box(310, 100, 500, 300),
        "far": box(900, 900, 1100, 1100),
    }

    anchor = find_anchor_polygon(
        Point(200, 50),
        polygons,
        max_gap=700,
        gap_tolerance=150,
    )
    assert anchor is not None
    assert anchor[0] == "anchor"

    assert interval_overlap_ratio(100, 300, 100, 300) == 1.0
    assert interval_overlap_ratio(100, 300, 310, 500) == 0.0
    assert grow_adjacent_cell(
        "anchor",
        polygons,
        cell_gap=20,
        overlap_ratio=0.5,
    ) == ["anchor", "neighbor"]


def test_material_extraction_uses_shared_strategy(tmp_path):
    source = tmp_path / "material.dxf"
    output_dir = tmp_path / "out"
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_text(
        "材料：ST-201",
        height=40,
        dxfattribs={"insert": (100, 0)},
    )
    msp.add_lwpolyline(
        [(0, 100), (500, 100), (500, 600), (0, 600)],
        close=True,
    )
    doc.saveas(source)

    result = extract(source, "ST-201", output_dir)

    assert result["labels"] == 1
    assert result["cells"] == 1
    assert result["parts"] == 1
    assert result["numbered"].is_file()
    assert result["spec_json"].is_file()
    assert result["spec_csv"].is_file()
