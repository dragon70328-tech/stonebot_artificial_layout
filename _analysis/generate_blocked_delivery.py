"""Assemble the validated 36-sheet delivery with the new 11-sheet 04B layout."""

from __future__ import annotations

import json
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
from shapely import wkt

from src.dxf_writer import write_nested_dxf
from src.models import NestingResult, Part, Sheet
from src.workflow import validate_mixed_nesting

BASELINE_JOB = (
    ROOT
    / "output"
    / "20261220_130745_东莞奥特莱斯1_水刀排板"
)
BASELINE_REVISION = (
    BASELINE_JOB
    / "runtime"
    / "jobs"
    / "stonebot-6d77d075cac543b58bc294c0d1f38da5"
    / "run"
    / "artifacts"
    / "lineage"
    / "dongguan_outlets1_waterjet_3200x1600_v2"
    / "postprocess_confirmed"
    / "nr-e6159f7aea64fbda"
    / "artifacts"
    / "nesting_revision_nr-e6159f7aea64fbda.bc0e12c29d60.json"
)
BLOCK_LAYOUT = ROOT / "_analysis" / "04b_block_layout.json"


def _part_from_payload(payload: dict) -> Part:
    outer = wkt.loads(payload["outer_polygon_wkt"])
    polygon = wkt.loads(payload["polygon_wkt"])
    source_outer = (
        wkt.loads(payload["source_outer_wkt"])
        if payload.get("source_outer_wkt")
        else outer
    )
    return Part(
        id=0,
        number=payload["number"],
        polygon=polygon,
        outer_polygon=outer,
        holes=[wkt.loads(item) for item in payload.get("holes_wkt", [])],
        original_number=payload.get("original_number"),
        material_group=payload.get("material_group"),
        packing_group=payload.get("packing_group"),
        material_column=payload.get("material_column"),
        group_id=payload.get("group_id"),
        area=polygon.area,
        label_position=tuple(polygon.representative_point().coords[0]),
        closure_gap=0.0,
        outer_shape=payload.get("outer_shape"),
        outer_arcs=list(payload.get("outer_arcs") or []),
        hole_shapes=list(payload.get("hole_shapes") or []),
        outer_polyline=payload.get("outer_polyline"),
        outer_curve=payload.get("outer_curve"),
        thickness_mm=20.0,
        thickness_source="default",
        source_outer_polygon=source_outer,
        placement_rot=float(payload.get("placement_rot") or 0.0),
        allowed_rotations=None,
    )


def _part_from_block_payload(payload: dict) -> Part:
    outer = wkt.loads(payload["outer_wkt"])
    polygon = wkt.loads(payload["polygon_wkt"])
    source_outer = wkt.loads(payload["source_outer_wkt"])
    return Part(
        id=int(payload["id"]),
        number=payload["number"],
        polygon=polygon,
        outer_polygon=outer,
        holes=[],
        original_number=payload["original_number"],
        material_group="04B",
        packing_group="04B",
        material_column=None,
        group_id=None,
        area=outer.area,
        label_position=tuple(payload["label_position"]),
        closure_gap=0.0,
        thickness_mm=20.0,
        thickness_source="default",
        source_outer_polygon=source_outer,
        placement_rot=float(payload["placement_rot"]),
        allowed_rotations=None,
    )


def build_combined_result() -> NestingResult:
    baseline = json.loads(BASELINE_REVISION.read_text(encoding="utf-8"))
    block = json.loads(BLOCK_LAYOUT.read_text(encoding="utf-8"))
    sheets: list[Sheet] = []

    def append_baseline_material(material: str) -> None:
        selected = [
            sheet
            for sheet in baseline["layout"]["sheets"]
            if sheet["parts"]
            and all(
                part.get("material_group") == material
                for part in sheet["parts"]
            )
        ]
        for raw_sheet in selected:
            sheet = Sheet(
                index=len(sheets) + 1,
                width=float(raw_sheet["width"]),
                height=float(raw_sheet["height"]),
                thickness=float(raw_sheet["thickness"]),
                parts=[
                    _part_from_payload(part)
                    for part in raw_sheet["parts"]
                ],
            )
            sheets.append(sheet)

    append_baseline_material("01B")
    append_baseline_material("02B")
    append_baseline_material("03B")
    for raw_sheet in block["sheets"]:
        sheets.append(
            Sheet(
                index=len(sheets) + 1,
                width=3200.0,
                height=1600.0,
                thickness=20.0,
                parts=[
                    _part_from_block_payload(part)
                    for part in raw_sheet["parts"]
                ],
            )
        )
    append_baseline_material("05B")

    # Give every part a globally unique internal id without altering labels.
    for next_id, part in enumerate(
        (part for sheet in sheets for part in sheet.parts)
    ):
        part.id = next_id
    total_part_area = sum(part.area for sheet in sheets for part in sheet.parts)
    total_sheet_area = sum(sheet.total_area for sheet in sheets)
    return NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=sum(len(sheet.parts) for sheet in sheets),
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )


def main() -> None:
    result = build_combined_result()
    errors = validate_mixed_nesting(result)
    if errors:
        raise RuntimeError(
            "combined validation failed: " + "; ".join(errors[:10])
        )
    material_summary = defaultdict(lambda: {"parts": 0, "sheets": 0, "area": 0.0})
    for sheet in result.sheets:
        materials = {
            part.material_group or "未分组"
            for part in sheet.parts
        }
        if len(materials) != 1:
            raise RuntimeError(f"sheet {sheet.index} mixes materials {materials}")
        material = next(iter(materials))
        material_summary[material]["parts"] += len(sheet.parts)
        material_summary[material]["sheets"] += 1
        material_summary[material]["area"] += sum(
            part.area for part in sheet.parts
        )

    if result.total_parts != 776 or result.total_sheets != 36:
        raise RuntimeError(
            f"unexpected total {result.total_parts} parts / "
            f"{result.total_sheets} sheets"
        )
    for material, expected_parts in (
        ("01B", 79),
        ("02B", 122),
        ("03B", 195),
        ("04B", 267),
        ("05B", 113),
    ):
        actual = material_summary[material]["parts"]
        if actual != expected_parts:
            raise RuntimeError(
                f"{material} has {actual} parts, expected {expected_parts}"
            )

    timestamp = "20261220_160000"
    output_dir = (
        ROOT
        / "output"
        / f"{timestamp}_东莞奥特莱斯1_水刀排板_块化优化"
    )
    delivery_dir = output_dir / "交付"
    delivery_dir.mkdir(parents=True, exist_ok=True)
    nested_path = delivery_dir / "东莞奥特莱斯1_nested_3200x1600_块化.dxf"
    source_delivery = BASELINE_JOB / "交付"
    original_numbered = source_delivery / "东莞奥特莱斯1_numbered_原位.dxf"
    delivery_numbered = delivery_dir / original_numbered.name
    if not delivery_numbered.exists():
        shutil.copy2(original_numbered, delivery_numbered)

    notes_lines = [
        "块化不规则排板优化版（36张）",
        "大板标称 3200×1600 mm；可利用 3200×1600 mm；让尺总量 30×30 mm（不参与排板）",
        "水刀刀缝 2 mm；允许任意角度旋转和相邻零件共边；不同材料不共板",
        "材料板数：01B×4，02B×6，03B×9，04B×11，05B×6",
        "04B：267件由12张降至11张，出材率79.83%；同形共边块及3–6件混合接触块整体排板",
        "总件数776；总出材率72.29%；原始图纸未被修改",
    ]
    write_nested_dxf(
        result,
        str(nested_path),
        unit_system="metric",
        board_size=(3200.0, 1600.0),
        notes_lines=notes_lines,
    )

    # Recovery parser and group/entity checks on the actual delivered file.
    doc, auditor = ezdxf.recover.readfile(str(nested_path))
    if auditor.has_errors:
        raise RuntimeError(f"DXF recovery errors: {auditor.errors[:5]}")
    groups = list(doc.groups)
    modelspace = doc.modelspace()
    sheet_borders = [
        entity
        for entity in modelspace
        if entity.dxftype() == "LWPOLYLINE"
        and entity.dxf.layer == "SHEET_BORDER"
    ]
    if len(groups) != 776 or len(sheet_borders) != 36:
        raise RuntimeError(
            f"DXF structure mismatch groups={len(groups)} "
            f"sheet_borders={len(sheet_borders)}"
        )

    report = {
        "total_sheets": result.total_sheets,
        "total_parts": result.total_parts,
        "total_part_area": result.total_part_area,
        "total_sheet_area": result.total_sheet_area,
        "yield_rate": result.yield_rate,
        "materials": {
            material: {
                "parts": values["parts"],
                "sheets": values["sheets"],
                "yield_rate": values["area"]
                / (values["sheets"] * 3200.0 * 1600.0)
                * 100.0,
            }
            for material, values in sorted(material_summary.items())
        },
        "validation_errors": errors,
        "dxf": {
            "recover_errors": len(auditor.errors),
            "groups": len(groups),
            "sheet_borders": len(sheet_borders),
        },
        "delivery": {
            "nested": str(nested_path),
            "numbered": str(delivery_numbered),
        },
    }
    report_path = output_dir / "块化优化校验报告.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
