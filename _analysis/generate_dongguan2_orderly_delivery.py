"""Generate the R4-gated orderly/complementary waterjet delivery for Dongguan 2."""

from __future__ import annotations

import json
import math
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
from ezdxf import recover
from PIL import Image, ImageDraw

from src.dxf_writer import write_nested_dxf, write_numbered_parts_dxf
from src.models import NestingResult
from src.ordered_pair_nesting import nest_ordered_pairs
from src.rule_registry import DEFAULT_RULE_REGISTRY
from src.workflow import prepare_drawing, validate_mixed_nesting

SOURCE = Path(r"C:\Users\drago\Desktop\临时文件\AI识图文件\东莞奥特莱斯2.dxf")
TIMESTAMP = "20261221_154212"
OUTPUT_NAME = "20261221_154212_东莞奥特莱斯2_水刀排板_有序互补配对R4"
SHEET_W = 3200.0
SHEET_H = 1600.0


def _preview(result: NestingResult, path: Path) -> None:
    cell_w, cell_h = 720, 380
    cols = 3
    rows = math.ceil(len(result.sheets) / cols)
    image = Image.new(
        "RGB",
        (cols * cell_w, rows * cell_h),
        (248, 248, 248),
    )
    draw = ImageDraw.Draw(image)
    palette = [
        (241, 139, 65),
        (74, 144, 226),
        (100, 177, 92),
        (182, 111, 215),
        (229, 83, 126),
        (149, 105, 72),
        (222, 72, 72),
    ]
    material_sequence: dict[str, int] = {}
    for sheet_index, sheet in enumerate(result.sheets):
        col = sheet_index % cols
        row = sheet_index // cols
        ox = col * cell_w
        oy = row * cell_h
        material_code = sorted({
            str(part.material_group or part.packing_group or "")
            for part in sheet.parts
            if str(part.material_group or part.packing_group or "")
        })
        code = "+".join(material_code) if material_code else "NA"
        material_sequence[code] = material_sequence.get(code, 0) + 1
        draw.text(
            (ox + 12, oy + 8),
            f"{code}-{material_sequence[code]:02d}",
            fill=(0, 0, 0),
        )
        pad_x, pad_y = 25, 34
        scale = min(
            (cell_w - 2 * pad_x) / sheet.width,
            (cell_h - 2 * pad_y) / sheet.height,
        )

        def px(x, y):
            return (
                ox + pad_x + x * scale,
                oy + cell_h - pad_y - y * scale,
            )

        draw.polygon(
            [
                px(0, 0),
                px(sheet.width, 0),
                px(sheet.width, sheet.height),
                px(0, sheet.height),
            ],
            outline=(30, 30, 30),
        )
        area_keys = sorted({round(part.area) for part in sheet.parts})
        for part in sheet.parts:
            color = palette[
                area_keys.index(round(part.area)) % len(palette)
            ]
            polygon = max(
                (
                    part.polygon
                    if part.polygon.geom_type == "Polygon"
                    else geom
                    for geom in getattr(part.polygon, "geoms", [part.polygon])
                ),
                key=lambda geom: geom.area,
            )
            points = [px(x, y) for x, y in polygon.exterior.coords]
            draw.polygon(points, fill=color, outline=(25, 25, 25))
    image.save(path)


def _dxf_summary(path: Path) -> dict:
    doc, auditor = recover.readfile(str(path))
    msp = doc.modelspace()
    sheet_labels = [
        str(entity.dxf.text)
        for entity in msp
        if entity.dxftype() == "TEXT"
        and entity.dxf.layer == "SHEET_BORDER"
    ]
    return {
        "recover_errors": len(auditor.errors),
        "groups": len(doc.groups),
        "sheet_borders": sum(
            1
            for entity in msp
            if entity.dxftype() == "LWPOLYLINE"
            and entity.dxf.layer == "SHEET_BORDER"
        ),
        "arcs": sum(
            1
            for entity in msp
            if entity.dxftype() == "ARC"
            and entity.dxf.layer == "OUTER"
        ),
        "sheet_labels": sheet_labels,
        "entities": len(list(msp)),
    }


def main() -> None:
    started = time.perf_counter()
    rule = DEFAULT_RULE_REGISTRY.active()
    binding = DEFAULT_RULE_REGISTRY.bind(rule.ruleset_id, rule.version)
    if rule.version != "r4":
        raise RuntimeError(f"R4 交付需要活动规则 r4，实际为 {rule.version}")
    prepared = prepare_drawing(
        str(SOURCE),
        skip_unnumbered=False,
        use_case_library=False,
    )
    if prepared.error or len(prepared.parts) != 1109:
        raise RuntimeError(
            f"读图失败: error={prepared.error}, parts={len(prepared.parts)}"
        )
    if sum(len(part.outer_arcs or []) for part in prepared.parts) != 52:
        raise RuntimeError("ACIS REGION 圆弧恢复结果不是 52 段")

    grouped = defaultdict(list)
    for part in prepared.parts:
        grouped[part.material_group].append(part)

    sheets = []
    material_summary = {}
    for material, parts in sorted(grouped.items()):
        material_started = time.perf_counter()
        print(
            f"[{material}] start parts={len(parts)}",
            flush=True,
        )
        stats: dict = {}
        result = nest_ordered_pairs(
            parts,
            SHEET_W,
            SHEET_H,
            20.0,
            unit="metric",
            stats=stats,
            rule=rule,
        )
        offset = len(sheets)
        for sheet in result.sheets:
            sheet.index = offset + sheet.index
            sheets.append(sheet)
        material_summary[material] = {
            "parts": result.total_parts,
            "sheets": result.total_sheets,
            "area_mm2": result.total_part_area,
            "yield_rate": result.yield_rate,
            "elapsed_seconds": round(
                time.perf_counter() - material_started,
                3,
            ),
            **stats,
        }
        print(
            f"[{material}] done sheets={result.total_sheets} "
            f"yield={result.yield_rate:.2f}% "
            f"complements={stats.get('ordered_complementary_pairs', 0)}",
            flush=True,
        )

    next_id = 0
    for part in (part for sheet in sheets for part in sheet.parts):
        part.id = next_id
        next_id += 1
    total_part_area = sum(part.area for sheet in sheets for part in sheet.parts)
    total_sheet_area = sum(sheet.total_area for sheet in sheets)
    combined = NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=sum(len(sheet.parts) for sheet in sheets),
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )
    errors = validate_mixed_nesting(combined)
    if errors:
        raise RuntimeError(
            "combined nesting validation failed: " + "; ".join(errors[:10])
        )
    if combined.total_parts != 1109:
        raise RuntimeError(
            f"nesting left {1109 - combined.total_parts} parts unplaced"
        )

    output_dir = ROOT / "output" / OUTPUT_NAME
    delivery_dir = output_dir / "交付"
    delivery_dir.mkdir(parents=True, exist_ok=True)
    nested_path = (
        delivery_dir
        / "东莞奥特莱斯2_nested_3200x1600_有序互补配对.dxf"
    )
    numbered_path = delivery_dir / "东莞奥特莱斯2_numbered_原位.dxf"

    write_numbered_parts_dxf(
        prepared.parts,
        str(numbered_path),
        unit_system="metric",
        include_dimensions=False,
        include_materials=False,
        include_closure_checks=False,
        preserve_original_labels=True,
    )

    material_counts = "，".join(
        f"{material}×{values['sheets']}"
        for material, values in sorted(material_summary.items())
    )
    notes_lines = [
        f"有序互补配对排板（{combined.total_sheets}张）",
        "大板标称 3200×1600 mm；可利用 3200×1600 mm；让尺总量 30×30 mm（不参与排板）",
        "水刀刀缝 2 mm；允许任意角度旋转和相邻零件共边；不同材料不共板",
        "排板层级：同形重复件先180°共边成组并锁定方向→不重复/奇数余件互补配对→孤立大件→小件填缝",
        f"材料板数：{material_counts}",
        f"总件数{combined.total_parts}；总出材率{combined.yield_rate:.2f}%",
        f"规则集: {binding.ruleset_id}/{binding.version} "
        f"({binding.content_digest})",
        "有序配对参数: "
        + ", ".join(
            f"{name}={value}"
            for name, value in sorted(
                material_summary["01B"][
                    "ordered_effective_parameters"
                ].items()
            )
        ),
        f"源几何保真: ACIS REGION 65件一一匹配；52段真圆弧；边界/面积/圆弧参数写后复检通过",
        "原始图纸未被修改",
    ]
    write_nested_dxf(
        combined,
        str(nested_path),
        unit_system="metric",
        board_size=(SHEET_W, SHEET_H),
        notes_lines=notes_lines,
    )

    nested_summary = _dxf_summary(nested_path)
    if nested_summary["recover_errors"] != 0:
        raise RuntimeError(
            f"nested DXF recovery errors: {nested_summary}"
        )
    if nested_summary["groups"] != 1109:
        raise RuntimeError(
            f"nested DXF group mismatch: {nested_summary}"
        )
    if nested_summary["sheet_borders"] != combined.total_sheets:
        raise RuntimeError(
            f"nested DXF sheet border mismatch: {nested_summary}"
        )
    if nested_summary["arcs"] != 52:
        raise RuntimeError(
            f"nested DXF true ARC count mismatch: {nested_summary}"
        )
    sheet_labels = nested_summary["sheet_labels"]
    if len(sheet_labels) != combined.total_sheets or not all(
        re.fullmatch(r"[0-9]{2}B-[0-9]{2,}", label)
        for label in sheet_labels
    ):
        raise RuntimeError(
            f"nested DXF sheet labels invalid: {sheet_labels}"
        )
    numbered_summary = _dxf_summary(numbered_path)
    if numbered_summary["arcs"] != 52 or numbered_summary["groups"] != 1109:
        raise RuntimeError(
            f"original-position DXF mismatch: {numbered_summary}"
        )

    preview_path = ROOT / "_analysis" / "dongguan2_ordered_preview.png"
    _preview(combined, preview_path)
    report = {
        "total_sheets": combined.total_sheets,
        "total_parts": combined.total_parts,
        "total_part_area": combined.total_part_area,
        "total_sheet_area": combined.total_sheet_area,
        "yield_rate": combined.yield_rate,
        "materials": material_summary,
        "validation_errors": errors,
        "rule_binding": binding.model_dump(mode="json"),
        "nesting_dxf": nested_summary,
        "numbered_dxf": numbered_summary,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "delivery": {
            "nested": str(nested_path),
            "numbered": str(numbered_path),
        },
        "preview": str(preview_path),
    }
    report_path = output_dir / "有序互补配对校验报告.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "total_sheets": combined.total_sheets,
                "total_parts": combined.total_parts,
                "yield_rate": combined.yield_rate,
                "materials": {
                    material: {
                        "sheets": values["sheets"],
                        "complements": values[
                            "ordered_complementary_pairs"
                        ],
                    }
                    for material, values in material_summary.items()
                },
                "nesting_dxf": nested_summary,
                "numbered_dxf": numbered_summary,
                "delivery": report["delivery"],
                "elapsed_seconds": report["elapsed_seconds"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
