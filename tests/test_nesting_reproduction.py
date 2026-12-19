from __future__ import annotations

import json
import os
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from src.nesting_reproduction import (
    ReproductionError,
    create_plan_from_workbook,
    load_reproduction_plan,
    materialize_material,
    reproduce_nesting_plan,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = PROJECT_ROOT / "scripts" / "qide_sitea_reproduction_plan.json"
CONFIG_PATH = PROJECT_ROOT / "configs" / "qide_sitea_nesting.json"


def test_reproduction_plan_is_internally_consistent():
    plan = load_reproduction_plan(PLAN_PATH)
    sizes = plan["parameters"]["nominal_sizes_mm"]
    total_parts = 0
    total_sheets = 0
    total_part_area = 0.0
    total_sheet_area = 0.0

    for material in plan["config"]["materials"]:
        payload = plan["materials"][material]
        specs = payload["specs"]
        patterns = payload["selected_patterns"]
        demand = [
            int(spec["regular_quantity"]) + int(spec["irregular_quantity"])
            for spec in specs
        ]
        coverage = [
            sum(int(pattern["repeat"]) * int(pattern["counts"][i]) for pattern in patterns)
            for i in range(len(specs))
        ]
        assert all(covered >= required for covered, required in zip(coverage, demand))

        for pattern in patterns:
            placements = pattern["placements"]
            assert Counter(int(item[0]) for item in placements) == Counter(
                {
                    index: int(count)
                    for index, count in enumerate(pattern["counts"])
                    if count
                }
            )

        expected = plan["expected"]["materials"][material]
        sheets = sum(int(pattern["repeat"]) for pattern in patterns)
        sheet_area = (
            sum(
                int(pattern["repeat"])
                * float(sizes[int(pattern["size_index"])][0])
                * float(sizes[int(pattern["size_index"])][1])
                for pattern in patterns
            )
            / 1e6
        )
        part_area = (
            sum(
                int(qty) * float(spec["length_mm"]) * float(spec["width_mm"])
                for qty, spec in zip(demand, specs)
            )
            / 1e6
        )
        assert sheets == expected["sheets"]
        assert abs(sheet_area - expected["sheet_area_m2"]) < 1e-6
        assert abs(part_area - expected["part_area_m2"]) < 1e-6
        assert abs(part_area / sheet_area * 100 - expected["yield_pct"]) < 1e-6
        total_parts += sum(demand)
        total_sheets += sheets
        total_part_area += part_area
        total_sheet_area += sheet_area

    totals = plan["expected"]["totals"]
    assert total_parts == totals["parts"] == 3800
    assert total_sheets == totals["sheets"] == 1704
    assert abs(total_part_area - totals["part_area_m2"]) < 1e-6
    assert abs(total_sheet_area - totals["sheet_area_m2"]) < 1e-6
    assert abs(total_part_area / total_sheet_area * 100 - totals["yield_pct"]) < 1e-6
    output = plan["expected"]["outputs"]["autocad2023_chinese"]
    assert output["dxf_version"] == "AC1032"
    assert len(output["sha256"]) == 64
    assert output["size_bytes"] > 0

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    assert plan["config"] == config


def test_materialize_material_is_deterministic():
    material_plan = {
        "specs": [
            {
                "length_mm": 1000.0,
                "width_mm": 500.0,
                "regular_quantity": 2,
                "irregular_quantity": 0,
            }
        ],
        "selected_patterns": [
            {
                "size_index": 0,
                "repeat": 1,
                "counts": [2],
                "placements": [
                    [0, 0.0, 0.0, 1000.0, 500.0, False],
                    [0, 1000.0, 0.0, 1000.0, 500.0, False],
                ],
            }
        ],
    }
    parameters = {
        "nominal_sizes_mm": [[2400.0, 1200.0], [3600.0, 1600.0]],
        "placement_gap_mm": 0.0,
    }
    first = materialize_material("ST101", material_plan, parameters)
    second = materialize_material("ST101", material_plan, parameters)
    assert first.total_parts == second.total_parts == 2
    assert first.total_sheets == second.total_sheets == 1
    assert [part.outer_polygon.wkt for part in first.sheets[0].parts] == [
        part.outer_polygon.wkt for part in second.sheets[0].parts
    ]


def test_reproduction_rejects_wrong_input_before_parsing(tmp_path):
    bogus = tmp_path / "wrong.xlsx"
    bogus.write_bytes(b"not the pinned workbook")
    with pytest.raises(ReproductionError, match="SHA-256"):
        reproduce_nesting_plan(bogus, tmp_path / "out.dxf", PLAN_PATH)


def _write_tiny_workbook(path: Path) -> None:
    def text_cell(ref: str, value: str) -> str:
        return (
            f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
        )

    def number_cell(ref: str, value: float) -> str:
        return f'<c r="{ref}"><v>{value}</v></c>'

    rows = [
        "<row r=\"1\">"
        + text_cell("A1", "M1规格板")
        + text_cell("F1", "M1异形")
        + "</row>",
        "<row r=\"2\">"
        + text_cell("A2", "材料")
        + text_cell("B2", "长")
        + text_cell("C2", "宽")
        + text_cell("D2", "数量")
        + text_cell("F2", "材料")
        + text_cell("G2", "长")
        + text_cell("H2", "宽")
        + text_cell("I2", "数量")
        + "</row>",
        "<row r=\"3\">"
        + text_cell("A3", "M1")
        + number_cell("B3", 400)
        + number_cell("C3", 300)
        + number_cell("D3", 2)
        + text_cell("F3", "M1")
        + number_cell("G3", 200)
        + number_cell("H3", 100)
        + number_cell("I3", 2)
        + "</row>",
    ]
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/'
        'spreadsheetml/2006/main"><sheetData>'
        + "".join(rows)
        + "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)


def test_generic_config_drives_optimization_and_exact_replay(tmp_path):
    workbook = tmp_path / "tiny.xlsx"
    _write_tiny_workbook(workbook)
    config = {
        "schema_version": "0.1.0",
        "project_id": "generic_reuse_test",
        "project_name": "通用能力测试",
        "input": {
            "sheet_index": 0,
            "header_rows": 2,
            "blocks": [
                {"material": "M1", "kind": "regular", "start_column": 1},
                {"material": "M1", "kind": "irregular", "start_column": 6},
            ],
            "separator_labels": ["8月图纸"],
        },
        "materials": ["M1"],
        "slabs_mm": [
            {"width_mm": 1000.0, "height_mm": 500.0},
            {"width_mm": 1600.0, "height_mm": 800.0},
        ],
        "process": "bridge",
        "kerf_mm": 5.0,
        "placement_gap_mm": 0.0,
        "oversize": {
            "mode": "total_per_dimension",
            "width_mm": 30.0,
            "height_mm": 30.0,
            "usable_includes_oversize": False,
        },
        "rotations_degrees": [0.0, 90.0],
        "circular_saw_enabled": False,
        "thickness_mm": None,
        "irregular": {
            "mode": "colored_rectangle_placeholder",
            "regular_color": 7,
            "colors": {"M1": 4},
            "color_names": {"M1": "青"},
        },
        "label": {"template": "{material}-{long}x{short}"},
        "strategy": {"policy_id": "TEST", "note": "测试方案"},
        "optimizer": {
            "trials": 10,
            "beam_width": 6,
            "max_depth": 3,
            "max_per_type_per_pattern": 4,
            "seed": 7,
            "mip_rel_gap": 0.0,
            "mip_max_nodes": 1000,
            "threads": 1,
        },
        "output": {
            "profile_id": "generic_test",
            "dxf_version": "AC1027",
            "codepage": "ANSI_1252",
            "text_encoding": "utf-8",
            "label_font": "arial.ttf",
            "notes_font": "simhei.ttf",
            "notes_title": "StoneBot 排板结果说明",
            "grid_columns": 4,
            "block_gap_mm": 50.0,
        },
    }
    plan = create_plan_from_workbook(workbook, config)
    assert plan["expected"]["totals"]["parts"] == 4
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    first = reproduce_nesting_plan(
        workbook,
        tmp_path / "first.dxf",
        plan_path,
    )
    second = reproduce_nesting_plan(
        workbook,
        tmp_path / "second.dxf",
        plan_path,
    )
    assert first["output_sha256"] == second["output_sha256"]
    assert first["summary"]["totals"]["parts"] == 4
    assert first["readback"]["outline_colors"] == {4: 2, 7: 2}


@pytest.mark.skipif(
    not os.environ.get("STONEBOT_QIDE_SITEA_XLSX"),
    reason="set STONEBOT_QIDE_SITEA_XLSX to the original workbook for full replay",
)
def test_private_workbook_reproduces_pinned_dxf_hash(tmp_path):
    input_path = Path(os.environ["STONEBOT_QIDE_SITEA_XLSX"])
    plan = load_reproduction_plan(PLAN_PATH)
    output = tmp_path / "qide_reproduced.dxf"
    result = reproduce_nesting_plan(input_path, output, PLAN_PATH)
    assert result["hash_matches_plan"] is True
    assert result["output_sha256"] == plan["expected"]["outputs"][
        "autocad2023_chinese"
    ]["sha256"]
    assert result["summary"]["totals"]["yield_pct"] == pytest.approx(95.521532)
