"""Generate and validate the R4 large-pair-first orderly delivery."""

from __future__ import annotations

import json
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import ezdxf
from PIL import Image, ImageDraw

import experiment_irregular_blocks as loader
from src.dxf_writer import write_nested_dxf
from src.models import NestingResult, Sheet
from src.ordered_pair_nesting import nest_ordered_pairs
from src.rule_registry import DEFAULT_RULE_REGISTRY
from src.workflow import validate_mixed_nesting

TIMESTAMP = "20261221_154435"
OUTPUT_NAME = f"{TIMESTAMP}_东莞奥特莱斯1_水刀排板_有序互补配对R4"
SOURCE_DELIVERY = (
    ROOT
    / "output"
    / "20261220_141556_东莞奥特莱斯1_水刀排板_自适应最终"
    / "交付"
)


def _preview(result: NestingResult, path: Path) -> None:
    cell_w, cell_h = 720, 380
    cols = 3
    rows = (len(result.sheets) + cols - 1) // cols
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
    for sheet_index, sheet in enumerate(result.sheets):
        col = sheet_index % cols
        row = sheet_index // cols
        ox = col * cell_w
        oy = row * cell_h
        draw.text((ox + 12, oy + 8), f"Sheet {sheet.index}", fill=(0, 0, 0))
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

        border = [
            px(0, 0),
            px(sheet.width, 0),
            px(sheet.width, sheet.height),
            px(0, sheet.height),
        ]
        draw.polygon(border, outline=(30, 30, 30))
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
            cx = sum(point[0] for point in points[:-1]) / (len(points) - 1)
            cy = sum(point[1] for point in points[:-1]) / (len(points) - 1)
            draw.text((cx - 14, cy - 5), part.number, fill=(0, 0, 0))
    image.save(path)


def main() -> None:
    rule = DEFAULT_RULE_REGISTRY.active()
    binding = DEFAULT_RULE_REGISTRY.bind(rule.ruleset_id, rule.version)
    if rule.version != "r4":
        raise RuntimeError(f"R4 交付需要活动规则 r4，实际为 {rule.version}")
    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)

    sheets: list[Sheet] = []
    material_summary = {}
    for material, parts in sorted(grouped.items()):
        stats: dict = {}
        result = nest_ordered_pairs(
            parts,
            3200.0,
            1600.0,
            20.0,
            unit="metric",
            stats=stats,
            rule=rule,
        )
        offset = len(sheets)
        for raw_sheet in result.sheets:
            raw_sheet.index = offset + raw_sheet.index
            sheets.append(raw_sheet)
        material_summary[material] = {
            "parts": result.total_parts,
            "sheets": result.total_sheets,
            "yield_rate": result.yield_rate,
            **stats,
        }

    next_id = 0
    for part in (part for sheet in sheets for part in sheet.parts):
        part.id = next_id
        next_id += 1
    total_part_area = sum(part.area for sheet in sheets for part in sheet.parts)
    total_sheet_area = sum(sheet.total_area for sheet in sheets)
    combined = NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=0,
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )
    combined.total_parts = sum(len(sheet.parts) for sheet in sheets)
    errors = validate_mixed_nesting(combined)
    if errors:
        raise RuntimeError(
            "combined validation failed: " + "; ".join(errors[:10])
        )

    output_dir = ROOT / "output" / OUTPUT_NAME
    delivery_dir = output_dir / "交付"
    delivery_dir.mkdir(parents=True, exist_ok=True)
    nested_path = delivery_dir / "东莞奥特莱斯1_nested_3200x1600_有序互补配对.dxf"
    original_numbered = SOURCE_DELIVERY / "东莞奥特莱斯1_numbered_原位.dxf"
    delivery_numbered = delivery_dir / original_numbered.name
    if not delivery_numbered.exists():
        shutil.copy2(original_numbered, delivery_numbered)

    material_counts = "，".join(
        f"{material}×{values['sheets']}"
        for material, values in sorted(material_summary.items())
    )
    notes_lines = [
        f"有序互补配对排板（{combined.total_sheets}张）",
        "大板标称 3200×1600 mm；可利用 3200×1600 mm；让尺总量 30×30 mm（不参与排板）",
        "水刀刀缝 2 mm；允许任意角度旋转和相邻零件共边；不同材料不共板",
        "排板顺序：大面积同形件先180°共边配对并规则排列；不重复/奇数余件再做高质量互补配对；小件最后填缝",
        f"材料板数：{material_counts}",
        f"总件数{combined.total_parts}；总出材率{combined.yield_rate:.2f}%；原始图纸未被修改",
        f"规则集: {binding.ruleset_id}/{binding.version} "
        f"({binding.content_digest})",
        "有序配对参数: "
        + ", ".join(
            f"{name}={value}"
            for name, value in sorted(
                next(iter(material_summary.values()))[
                    "ordered_effective_parameters"
                ].items()
            )
        ),
    ]
    write_nested_dxf(
        combined,
        str(nested_path),
        unit_system="metric",
        board_size=(3200.0, 1600.0),
        notes_lines=notes_lines,
    )

    doc, auditor = ezdxf.recover.readfile(str(nested_path))
    if auditor.has_errors:
        raise RuntimeError(f"DXF recovery errors: {auditor.errors[:5]}")
    groups = list(doc.groups)
    borders = [
        entity
        for entity in doc.modelspace()
        if entity.dxftype() == "LWPOLYLINE"
        and entity.dxf.layer == "SHEET_BORDER"
    ]
    sheet_labels = [
        str(entity.dxf.text)
        for entity in doc.modelspace()
        if entity.dxftype() == "TEXT"
        and entity.dxf.layer == "SHEET_BORDER"
    ]
    if len(groups) != 776 or len(borders) != combined.total_sheets:
        raise RuntimeError(
            f"DXF structure mismatch groups={len(groups)} borders={len(borders)}"
        )
    if len(sheet_labels) != combined.total_sheets or not all(
        re.fullmatch(r"[0-9]{2}B-[0-9]{2,}", label)
        for label in sheet_labels
    ):
        raise RuntimeError(f"DXF sheet labels invalid: {sheet_labels}")

    preview_path = ROOT / "_analysis" / "ordered_complement_preview.png"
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
        "dxf": {
            "recover_errors": len(auditor.errors),
            "groups": len(groups),
            "sheet_borders": len(borders),
            "sheet_labels": sheet_labels,
        },
        "delivery": {
            "nested": str(nested_path),
            "numbered": str(delivery_numbered),
        },
        "preview": str(preview_path),
    }
    report_path = output_dir / "有序互补配对校验报告.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
