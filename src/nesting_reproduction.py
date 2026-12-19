"""Pinned reproduction of the Qide Hospital SiteA bridge nesting result.

The optimizer output is stored as a versioned plan (selected sheet patterns
and coordinates).  Reproduction re-parses the original workbook, checks its
SHA-256, materializes every sheet deterministically, writes a byte-stable DXF
and verifies the resulting file hash.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

import ezdxf
from ezdxf import bbox, units
from ezdxf.enums import TextEntityAlignment
from shapely.geometry import box

from src.dxf_notes import notes_overlap_errors, notes_texts, write_notes_block
from src.dxf_writer import (
    _configure_nested_dxf_presentation,
    _patch_saved_dxf_header,
)
from src.models import NestingResult, Part, Sheet
from src.postprocess import validate_kerf_material
from src.workflow import validate_mixed_nesting


SCHEMA_VERSION = "0.1.0"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QIDE_CONFIG = PROJECT_ROOT / "configs" / "qide_sitea_nesting.json"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class ReproductionError(RuntimeError):
    """Raised when the pinned reproduction contract is not satisfied."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fmt_num(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def load_workbook_nesting_config(config: str | Path | dict) -> dict:
    if isinstance(config, dict):
        payload = config
    else:
        payload = json.loads(Path(config).read_text(encoding="utf-8"))
    required = (
        "input",
        "materials",
        "slabs_mm",
        "process",
        "kerf_mm",
        "placement_gap_mm",
        "oversize",
        "rotations_degrees",
        "irregular",
        "label",
        "strategy",
        "optimizer",
        "output",
    )
    missing = [key for key in required if key not in payload]
    if missing:
        raise ReproductionError(f"工作簿排板配置缺少字段: {missing}")
    materials = payload["materials"]
    if not materials or not all(isinstance(item, str) for item in materials):
        raise ReproductionError("配置 materials 必须是非空字符串数组")
    blocks = payload["input"].get("blocks") or []
    if not blocks:
        raise ReproductionError("配置 input.blocks 不能为空")
    for block in blocks:
        if block.get("material") not in materials:
            raise ReproductionError(
                f"输入块引用未注册材料: {block.get('material')!r}"
            )
        if block.get("kind") not in {"regular", "irregular"}:
            raise ReproductionError(
                f"输入块 kind 非法: {block.get('kind')!r}"
            )
        if int(block.get("start_column", 0)) < 1:
            raise ReproductionError("输入块 start_column 必须从 1 开始")
    irregular_colors = payload["irregular"].get("colors") or {}
    missing_colors = [
        material for material in materials if material not in irregular_colors
    ]
    if missing_colors:
        raise ReproductionError(
            f"异形颜色配置缺少材料: {missing_colors}"
        )
    return payload


def parameters_from_config(config: dict) -> dict:
    oversize = config["oversize"]
    return {
        "nominal_sizes_mm": [
            [float(slab["width_mm"]), float(slab["height_mm"])]
            for slab in config["slabs_mm"]
        ],
        "kerf_mm": float(config["kerf_mm"]),
        "placement_gap_mm": float(config["placement_gap_mm"]),
        "oversize_width_mm": float(oversize["width_mm"]),
        "oversize_height_mm": float(oversize["height_mm"]),
        "oversize_participates_in_nesting": bool(
            oversize.get("usable_includes_oversize", False)
        ),
        "rotations_degrees": [
            float(value) for value in config["rotations_degrees"]
        ],
        "process": config["process"],
        "circular_saw_enabled": bool(
            config.get("circular_saw_enabled", False)
        ),
        "thickness_mm": config.get("thickness_mm"),
    }


def _col_index(ref: str) -> int:
    match = re.match(r"[A-Za-z]+", ref)
    if not match:
        return 0
    value = 0
    for char in match.group(0).upper():
        value = value * 26 + (ord(char) - ord("A") + 1)
    return value - 1


def _read_first_sheet(path: Path) -> list[dict[int, object]]:
    with zipfile.ZipFile(path) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for si in root.findall(NS + "si"):
                shared.append("".join((t.text or "") for t in si.iter(NS + "t")))
        sheets = sorted(
            name
            for name in archive.namelist()
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
        )
        if not sheets:
            raise ReproductionError("工作簿中没有工作表")
        root = ET.fromstring(archive.read(sheets[0]))

    rows: list[dict[int, object]] = []
    for row_node in root.iter(NS + "row"):
        cells: dict[int, object] = {}
        for cell in row_node.findall(NS + "c"):
            index = _col_index(cell.get("r") or "")
            cell_type = cell.get("t")
            value_node = cell.find(NS + "v")
            inline_node = cell.find(NS + "is")
            raw = value_node.text if value_node is not None else None
            if cell_type == "s" and raw is not None:
                value: object = shared[int(raw)]
            elif cell_type == "inlineStr" and inline_node is not None:
                value = "".join(
                    (t.text or "") for t in inline_node.iter(NS + "t")
                )
            elif raw is None:
                value = None
            else:
                try:
                    value = float(raw)
                except ValueError:
                    value = raw
            cells[index] = value
        rows.append(cells)
    return rows


def parse_workbook(path: str | Path, config: dict):
    """Parse a configured four-column block workbook."""
    path = Path(path)
    rows = _read_first_sheet(path)
    input_cfg = config["input"]
    blocks = input_cfg["blocks"]
    header_rows = int(input_cfg.get("header_rows", 0))
    separator_labels = {
        str(value).strip()
        for value in input_cfg.get("separator_labels", [])
    }
    spec_counts: dict[tuple[str, float, float], dict[str, int]] = defaultdict(
        lambda: {"regular": 0, "irregular": 0}
    )
    data_rows = 0
    separator_rows = 0
    for row_index, cells in enumerate(rows):
        excel_row = row_index + 1
        if row_index < header_rows:
            continue
        for block in blocks:
            kind = block["kind"]
            material_code = block["material"]
            start = int(block["start_column"]) - 1
            material = cells.get(start)
            length = cells.get(start + 1)
            width = cells.get(start + 2)
            qty = cells.get(start + 3)
            if all(value is None for value in (material, length, width, qty)):
                continue
            if material is None or str(material).strip() == "":
                if length is None and width is None and qty is None:
                    continue
                raise ReproductionError(f"第 {excel_row} 行材料代码为空")
            if str(material).strip() in separator_labels and length is None:
                separator_rows += 1
                continue
            numeric = (
                isinstance(length, (int, float))
                and not isinstance(length, bool)
                and isinstance(width, (int, float))
                and not isinstance(width, bool)
                and isinstance(qty, (int, float))
                and not isinstance(qty, bool)
            )
            if not isinstance(material, str) or not numeric:
                raise ReproductionError(
                    f"第 {excel_row} 行第 {start} 列块无法解析: "
                    f"{material!r}, {length!r}, {width!r}, {qty!r}"
                )
            cell_material = material.replace("-", "").strip().upper()
            if cell_material != material_code:
                raise ReproductionError(
                    f"第 {excel_row} 行材料不匹配: 单元格 {material!r} "
                    f"!= 配置 {material_code!r}"
                )
            long_side, short_side = sorted(
                (float(length), float(width)), reverse=True
            )
            if long_side <= 0 or short_side <= 0:
                raise ReproductionError(f"第 {excel_row} 行存在非正尺寸")
            spec_counts[
                (material_code, round(long_side, 6), round(short_side, 6))
            ][kind] += int(round(float(qty)))
            data_rows += 1
    return spec_counts, data_rows, separator_rows


def parse_qide_workbook(path: str | Path):
    return parse_workbook(path, load_workbook_nesting_config(DEFAULT_QIDE_CONFIG))


def load_reproduction_plan(plan_path: str | Path) -> dict:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise ReproductionError(
            f"不支持的复现方案版本: {plan.get('schema_version')!r}"
        )
    digest = str(plan.get("input", {}).get("sha256", "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ReproductionError("复现方案缺少有效的输入 SHA-256")
    config_source = plan.get("config") or DEFAULT_QIDE_CONFIG
    config = load_workbook_nesting_config(config_source)
    plan["config"] = config
    materials = tuple(config["materials"])
    if tuple(plan.get("materials", {}).keys()) != materials:
        raise ReproductionError(
            f"复现方案材料顺序异常: {tuple(plan.get('materials', {}).keys())} != {materials}"
        )
    return plan


def verify_plan_against_workbook(plan: dict, spec_counts) -> None:
    plan_specs: dict[tuple[str, float, float], dict[str, int]] = {}
    for material, payload in plan["materials"].items():
        for spec in payload["specs"]:
            key = (
                material,
                round(float(spec["length_mm"]), 6),
                round(float(spec["width_mm"]), 6),
            )
            plan_specs[key] = {
                "regular": int(spec["regular_quantity"]),
                "irregular": int(spec["irregular_quantity"]),
            }
    if set(plan_specs) != set(spec_counts):
        raise ReproductionError(
            "工作簿规格集合与复现方案不一致: "
            f"缺少 {sorted(set(plan_specs) - set(spec_counts))[:5]}，"
            f"多出 {sorted(set(spec_counts) - set(plan_specs))[:5]}"
        )
    mismatched = [
        key
        for key in sorted(plan_specs)
        if plan_specs[key] != spec_counts[key]
    ]
    if mismatched:
        raise ReproductionError(
            "工作簿数量与复现方案不一致: "
            + "; ".join(
                f"{key}: {spec_counts[key]} != {plan_specs[key]}"
                for key in mismatched[:5]
            )
        )


def materialize_material(
    material: str,
    plan_material: dict,
    parameters: dict,
) -> NestingResult:
    """Materialize pinned sheet patterns into exact-demand net-size parts."""
    specs = plan_material["specs"]
    n = len(specs)
    remaining = [
        int(spec["regular_quantity"]) + int(spec["irregular_quantity"])
        for spec in specs
    ]
    nominal_sizes = [
        (float(width), float(height))
        for width, height in parameters["nominal_sizes_mm"]
    ]
    if abs(float(parameters.get("placement_gap_mm", 0.0))) > 1e-9:
        raise ReproductionError("复现方案要求 placement_gap_mm=0")

    sheets: list[Sheet] = []
    next_id = 1
    for pattern in plan_material["selected_patterns"]:
        repeat = int(pattern["repeat"])
        if repeat <= 0:
            continue
        size_index = int(pattern["size_index"])
        if not 0 <= size_index < len(nominal_sizes):
            raise ReproductionError(f"{material} 存在无效大板索引 {size_index}")
        nominal_w, nominal_h = nominal_sizes[size_index]
        counts = [int(value) for value in pattern["counts"]]
        if len(counts) != n:
            raise ReproductionError(f"{material} 板型计数维度不匹配")
        placements = pattern["placements"]
        placement_counts = Counter(int(item[0]) for item in placements)
        if any(placement_counts[i] != counts[i] for i in range(n)):
            raise ReproductionError(f"{material} 板型 placements 与 counts 不一致")

        allocations = [[0] * n for _ in range(repeat)]
        for t_idx, cap in enumerate(counts):
            if cap <= 0 or remaining[t_idx] <= 0:
                continue
            use = min(remaining[t_idx], repeat * cap)
            base, extra = divmod(use, repeat)
            offset = (t_idx * 7 + size_index * 3) % repeat
            for r in range(repeat):
                allocations[r][t_idx] = min(cap, base)
            for j in range(extra):
                r = (offset + j) % repeat
                if allocations[r][t_idx] < cap:
                    allocations[r][t_idx] += 1
            remaining[t_idx] -= use

        for r in range(repeat):
            slot_counts = Counter()
            parts: list[Part] = []
            for raw in placements:
                t_idx = int(raw[0])
                if slot_counts[t_idx] >= allocations[r][t_idx]:
                    continue
                slot_counts[t_idx] += 1
                x, y, width, height = (
                    float(raw[1]),
                    float(raw[2]),
                    float(raw[3]),
                    float(raw[4]),
                )
                polygon = box(x, y, x + width, y + height)
                if (
                    x < -1e-6
                    or y < -1e-6
                    or x + width > nominal_w + 1e-6
                    or y + height > nominal_h + 1e-6
                ):
                    raise ReproductionError(
                        f"{material} 第 {len(sheets) + 1} 张板存在越界零件"
                    )
                parts.append(
                    Part(
                        id=next_id,
                        number=f"{material}-{next_id:05d}",
                        polygon=polygon,
                        outer_polygon=polygon,
                        material_group=material,
                        area=polygon.area,
                        label_position=(
                            x + width / 2.0,
                            y + height / 2.0,
                        ),
                    )
                )
                next_id += 1
            if not parts:
                continue
            sheets.append(
                Sheet(
                    index=len(sheets) + 1,
                    width=nominal_w,
                    height=nominal_h,
                    thickness=0.0,
                    parts=parts,
                )
            )

    if any(remaining):
        raise ReproductionError(f"{material} 仍有未覆盖需求: {remaining}")
    for index, sheet in enumerate(sheets, start=1):
        sheet.index = index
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


def assign_part_metadata(results, spec_counts, config: dict):
    materials = tuple(config["materials"])
    label_template = config["label"]["template"]
    totals = {
        key: int(value["regular"]) + int(value["irregular"])
        for key, value in spec_counts.items()
    }
    irregular_totals = {
        key: int(value["irregular"]) for key, value in spec_counts.items()
    }
    seen = Counter()
    flags: dict[int, bool] = {}
    labels: dict[int, str] = {}
    key_by_part: dict[int, tuple[str, float, float]] = {}

    for material in materials:
        result = results[material]
        for sheet in result.sheets:
            for part in sheet.parts:
                minx, miny, maxx, maxy = part.outer_polygon.bounds
                dims = sorted((maxx - minx, maxy - miny), reverse=True)
                key = (
                    material,
                    round(dims[0], 3),
                    round(dims[1], 3),
                )
                if key not in totals:
                    raise ReproductionError(
                        f"排板结果出现清单外规格: {material} "
                        f"{dims[0]:g}x{dims[1]:g}"
                    )
                seen[key] += 1
                total = totals[key]
                ir_total = irregular_totals[key]
                before = ((seen[key] - 1) * ir_total) // total
                after = (seen[key] * ir_total) // total
                flags[id(part)] = after > before
                labels[id(part)] = label_template.format(
                    material=material,
                    long=fmt_num(dims[0]),
                    short=fmt_num(dims[1]),
                )
                key_by_part[id(part)] = key

    for key, expected in totals.items():
        if seen[key] != expected:
            raise ReproductionError(
                f"数量不一致 {key}: 排板 {seen[key]} != 清单 {expected}"
            )
    for key, expected_ir in irregular_totals.items():
        actual = sum(
            1
            for part_id, flag in flags.items()
            if flag and key_by_part[part_id] == key
        )
        if actual != expected_ir:
            raise ReproductionError(
                f"异形占位数量不一致 {key}: {actual} != {expected_ir}"
            )
    return flags, labels


def validate_materialized_results(
    results,
    plan: dict,
    config: dict,
) -> dict:
    parameters = plan["parameters"]
    materials = tuple(config["materials"])
    nominal_sizes = [
        tuple(float(v) for v in pair)
        for pair in parameters["nominal_sizes_mm"]
    ]
    kerf = float(parameters["kerf_mm"])
    oversize_x = float(
        parameters.get(
            "oversize_width_mm",
            parameters.get("oversize_per_dimension_mm", 0.0),
        )
    )
    oversize_y = float(
        parameters.get(
            "oversize_height_mm",
            parameters.get("oversize_per_dimension_mm", 0.0),
        )
    )
    summary = {"materials": {}, "totals": {}}
    total_parts = total_sheets = 0
    total_part_area = total_sheet_area = 0.0

    expected_materials = plan.get("expected", {}).get("materials", {})
    for material in materials:
        result = results[material]
        expected = expected_materials.get(material)
        if expected is not None:
            if result.total_parts != expected["parts"]:
                raise ReproductionError(
                    f"{material} 件数不一致: {result.total_parts} != {expected['parts']}"
                )
            if result.total_sheets != expected["sheets"]:
                raise ReproductionError(
                    f"{material} 板数不一致: {result.total_sheets} != {expected['sheets']}"
                )
        part_area_m2 = result.total_part_area / 1e6
        sheet_area_m2 = result.total_sheet_area / 1e6
        yield_pct = result.yield_rate
        if expected is not None:
            if abs(part_area_m2 - expected["part_area_m2"]) > 1e-5:
                raise ReproductionError(f"{material} 成品面积不一致")
            if abs(sheet_area_m2 - expected["sheet_area_m2"]) > 1e-5:
                raise ReproductionError(f"{material} 大板面积不一致")
            if abs(yield_pct - expected["yield_pct"]) > 1e-4:
                raise ReproductionError(f"{material} 出材率不一致")

        geometry_errors = validate_mixed_nesting(result, min_gap=0.0)
        if geometry_errors:
            raise ReproductionError(
                f"{material} 几何校验失败: {geometry_errors[:3]}"
            )
        kerf_errors = validate_kerf_material(
            result.sheets,
            kerf,
            allowance_x_mm=oversize_x,
            allowance_y_mm=oversize_y,
        )
        if kerf_errors:
            raise ReproductionError(
                f"{material} 刀缝材料校验失败: {kerf_errors[:3]}"
            )
        bad_sizes = [
            (sheet.width, sheet.height)
            for sheet in result.sheets
            if not any(
                abs(sheet.width - width) <= 1e-6
                and abs(sheet.height - height) <= 1e-6
                for width, height in nominal_sizes
            )
        ]
        if bad_sizes:
            raise ReproductionError(f"{material} 存在非标称大板: {bad_sizes[:3]}")

        counts = Counter(
            (round(sheet.width, 3), round(sheet.height, 3))
            for sheet in result.sheets
        )
        sheet_counts = {
            f"{fmt_num(width)}x{fmt_num(height)}": count
            for (width, height), count in sorted(counts.items())
        }
        if expected is not None and sheet_counts != expected["sheet_counts"]:
            raise ReproductionError(
                f"{material} 板型分布不一致: {sheet_counts} != {expected['sheet_counts']}"
            )
        summary["materials"][material] = {
            "parts": result.total_parts,
            "sheets": result.total_sheets,
            "sheet_counts": sheet_counts,
            "part_area_m2": round(part_area_m2, 6),
            "sheet_area_m2": round(sheet_area_m2, 6),
            "yield_pct": round(yield_pct, 6),
        }
        total_parts += result.total_parts
        total_sheets += result.total_sheets
        total_part_area += part_area_m2
        total_sheet_area += sheet_area_m2

    total_yield = total_part_area / total_sheet_area * 100.0
    summary["totals"] = {
        "parts": total_parts,
        "sheets": total_sheets,
        "part_area_m2": round(total_part_area, 6),
        "sheet_area_m2": round(total_sheet_area, 6),
        "yield_pct": round(total_yield, 6),
    }
    expected_totals = plan.get("expected", {}).get("totals")
    if expected_totals:
        for field in ("parts", "sheets"):
            if summary["totals"][field] != expected_totals[field]:
                raise ReproductionError(f"总 {field} 不一致")
        for field in ("part_area_m2", "sheet_area_m2", "yield_pct"):
            if abs(summary["totals"][field] - expected_totals[field]) > 1e-4:
                raise ReproductionError(f"总 {field} 不一致")
    return summary


def _build_notes(
    summary: dict,
    config: dict,
    parameters: dict,
) -> list[str]:
    totals = summary["totals"]
    slabs = parameters["nominal_sizes_mm"]
    kerf = float(parameters["kerf_mm"])
    rotations = "/".join(
        fmt_num(float(angle))
        for angle in parameters["rotations_degrees"]
    )
    oversize_x = float(
        parameters.get(
            "oversize_width_mm",
            parameters.get("oversize_per_dimension_mm", 0.0),
        )
    )
    oversize_y = float(
        parameters.get(
            "oversize_height_mm",
            parameters.get("oversize_per_dimension_mm", 0.0),
        )
    )
    process_labels = {
        "bridge": "桥式切割机",
        "waterjet": "水刀",
        "laser": "激光切割机",
    }
    irregular_cfg = config["irregular"]
    color_names = irregular_cfg.get("color_names") or {}
    colors = irregular_cfg["colors"]
    color_text = ", ".join(
        f"{material}={color_names.get(material, '')}({colors[material]})"
        for material in config["materials"]
    )
    slab_text = "、".join(
        f"{fmt_num(float(width))}x{fmt_num(float(height))} mm"
        for width, height in slabs
    )
    limit_text = "、".join(
        f"{fmt_num(float(width) + oversize_x)}x"
        f"{fmt_num(float(height) + oversize_y)} mm"
        for width, height in slabs
    )
    thickness = parameters.get("thickness_mm")
    thickness_line = (
        "厚度: 表内未提供；本次仅做二维几何排板"
        if thickness is None
        else f"厚度: {fmt_num(float(thickness))} mm"
    )
    lines = [
        config["output"].get("notes_title", "StoneBot 排板结果说明"),
        f"项目: {config['project_name']}",
        (
            f"加工方式: {process_labels.get(config['process'], config['process'])}；"
            f"刀缝 {fmt_num(kerf)} mm；旋转 {rotations}°"
        ),
        f"标称大板: {slab_text}",
        (
            f"让尺: 长、宽每维度总量 +{fmt_num(oversize_x)}x"
            f"{fmt_num(oversize_y)} mm；让尺不参与排板"
        ),
        f"实物刀缝校验上限: {limit_text}",
        (
            "圆盘锯让刀检查: 未启用"
            if not config.get("circular_saw_enabled", False)
            else "圆盘锯让刀检查: 启用"
        ),
        (
            f"规则与策略: {config['strategy'].get('base_rule', 'stonebot-core/r1')} | "
            f"{config['strategy']['policy_id']} | {config['strategy']['note']}"
        ),
        thickness_line,
        "异形板: 按表内长×宽绘制彩色实线矩形占位",
        f"异形颜色: {color_text}",
        "编号: 材料代码-长边x短边，写在成品板中心；同规格重复编号",
        (
            f"合计: {totals['sheets']} 张大板，{totals['parts']} 件，"
            f"标称大板面积 {totals['sheet_area_m2']:.2f} m²，"
            f"总出材率 {totals['yield_pct']:.2f}%"
        ),
    ]
    for material in config["materials"]:
        item = summary["materials"][material]
        counts = "，".join(
            f"{size}={count}张"
            for size, count in item["sheet_counts"].items()
        )
        lines.append(
            f"{material}: {item['sheets']}张（{counts}），"
            f"{item['parts']}件，出材率 {item['yield_pct']:.2f}%"
        )
    return lines


def _add_layer(doc, name: str, color: int, lineweight: int) -> None:
    if name not in doc.layers:
        doc.layers.add(
            name,
            color=color,
            linetype="Continuous",
            lineweight=lineweight,
        )


def _canonicalize_classes_section(path: Path) -> None:
    """Sort CLASS records so output does not depend on Python hash order."""
    text = path.read_bytes().decode("utf-8")
    lines = text.splitlines()
    start = None
    for index in range(len(lines) - 3):
        if (
            lines[index].strip() == "0"
            and lines[index + 1].strip() == "SECTION"
            and lines[index + 2].strip() == "2"
            and lines[index + 3].strip() == "CLASSES"
        ):
            start = index + 4
            break
    if start is None:
        return
    end = None
    for index in range(start, len(lines) - 1):
        if (
            lines[index].strip() == "0"
            and lines[index + 1].strip() == "ENDSEC"
        ):
            end = index
            break
    if end is None:
        raise ReproductionError("DXF CLASSES 段缺少 ENDSEC")

    body = lines[start:end]
    records: list[list[str]] = []
    current: list[str] = []
    index = 0
    while index < len(body):
        if (
            index + 3 < len(body)
            and body[index].strip() == "0"
            and body[index + 1].strip() == "CLASS"
            and body[index + 2].strip() == "1"
        ):
            if current:
                records.append(current)
            current = body[index:index + 2]
            index += 2
            continue
        if not current:
            raise ReproductionError("DXF CLASSES 段结构异常")
        current.append(body[index])
        index += 1
    if current:
        records.append(current)

    def record_key(record: list[str]) -> tuple[str, str]:
        class_name = ""
        cpp_name = ""
        for i in range(0, len(record) - 1, 2):
            if record[i].strip() == "1":
                class_name = record[i + 1]
            elif record[i].strip() == "2":
                cpp_name = record[i + 1]
        return class_name, cpp_name

    records.sort(key=record_key)
    lines[start:end] = [line for record in records for line in record]
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def write_reproduction_dxf(
    output_path: str | Path,
    results,
    flags: dict[int, bool],
    labels: dict[int, str],
    summary: dict,
    config: dict,
    parameters: dict,
) -> tuple[float, float, float, float]:
    """Write a deterministic UTF-8 DXF using the configured output profile."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_cfg = config["output"]
    dxf_version = str(output_cfg["dxf_version"])
    if dxf_version not in {"AC1027", "AC1032"}:
        raise ReproductionError(
            f"当前工作簿排板能力仅支持 AC1027/AC1032，收到 {dxf_version!r}"
        )
    if str(output_cfg.get("text_encoding", "utf-8")).lower() not in {
        "utf-8",
        "utf8",
    }:
        raise ReproductionError("当前输出配置只支持 UTF-8 文字编码")
    codepage = str(output_cfg.get("codepage", "ANSI_1252"))
    label_font = str(output_cfg.get("label_font", "arial.ttf"))
    notes_font = str(output_cfg.get("notes_font", "simhei.ttf"))
    grid_columns = int(output_cfg.get("grid_columns", 24))
    block_gap = float(output_cfg.get("block_gap_mm", 300.0))
    materials = tuple(config["materials"])
    colors = config["irregular"]["colors"]
    regular_color = int(config["irregular"].get("regular_color", 7))
    slab_sizes = [
        (float(width), float(height))
        for width, height in parameters["nominal_sizes_mm"]
    ]
    previous_fixed_meta = ezdxf.options.write_fixed_meta_data_for_testing
    ezdxf.options.write_fixed_meta_data_for_testing = True
    try:
        doc = ezdxf.new()
        doc.dxfversion = dxf_version
        doc.header["$DWGCODEPAGE"] = codepage
        doc.units = units.MM
        doc.header["$INSUNITS"] = 4
        msp = doc.modelspace()

        _add_layer(doc, "SHEET_BORDER", color=1, lineweight=50)
        _add_layer(doc, "OUTER", color=7, lineweight=25)
        _add_layer(doc, "NUMBERS", color=7, lineweight=18)
        _add_layer(doc, "SECTION_TITLE", color=2, lineweight=25)
        _add_layer(doc, "NOTES", color=3, lineweight=18)
        doc.styles.add("LABEL_TEXT", font=label_font)
        doc.styles.add("NOTES_TEXT", font=notes_font)

        cursor_y = 0.0
        group_counter = 0
        max_sheet_w = max(width for width, _ in slab_sizes)
        max_sheet_h = max(height for _, height in slab_sizes)
        col_step = max_sheet_w + block_gap
        row_step = max_sheet_h + block_gap

        for material in materials:
            result = results[material]
            item = summary["materials"][material]
            heading_y = cursor_y
            heading = msp.add_text(
                f"{material} | sheets={item['sheets']} | parts={item['parts']} | "
                f"yield={item['yield_pct']:.2f}% | colors: regular={regular_color}, "
                f"irregular={colors[material]}",
                dxfattribs={
                    "layer": "SECTION_TITLE",
                    "color": 2,
                    "height": 110.0,
                    "style": "LABEL_TEXT",
                },
            )
            heading.set_placement(
                (0.0, heading_y),
                align=TextEntityAlignment.BOTTOM_LEFT,
            )
            grid_top = heading_y - 320.0
            row_count = math.ceil(len(result.sheets) / grid_columns)
            section_bottom = (
                grid_top
                - max_sheet_h
                - max(0, row_count - 1) * row_step
            )

            for index, sheet in enumerate(result.sheets):
                row = index // grid_columns
                col = index % grid_columns
                ox = col * col_step
                oy = grid_top - max_sheet_h - row * row_step
                bw, bh = sheet.width, sheet.height

                msp.add_lwpolyline(
                    [
                        (ox, oy),
                        (ox + bw, oy),
                        (ox + bw, oy + bh),
                        (ox, oy + bh),
                    ],
                    close=True,
                    dxfattribs={
                        "layer": "SHEET_BORDER",
                        "color": 1,
                        "lineweight": 50,
                    },
                )
                utilization = (
                    sheet.used_area / sheet.total_area * 100.0
                    if sheet.total_area
                    else 0.0
                )
                sheet_label = msp.add_text(
                    f"{material}-{index + 1:03d} | "
                    f"{fmt_num(bw)}x{fmt_num(bh)} | "
                    f"parts={len(sheet.parts)} | util={utilization:.2f}%",
                    dxfattribs={
                        "layer": "SHEET_BORDER",
                        "color": 1,
                        "height": 50.0,
                        "style": "LABEL_TEXT",
                    },
                )
                sheet_label.set_placement(
                    (ox, oy + bh + 35.0),
                    align=TextEntityAlignment.BOTTOM_LEFT,
                )

                for part in sheet.parts:
                    minx, miny, maxx, maxy = part.outer_polygon.bounds
                    width = maxx - minx
                    height = maxy - miny
                    is_irregular = bool(flags[id(part)])
                    color = (
                        int(colors[material])
                        if is_irregular
                        else regular_color
                    )
                    outline = msp.add_lwpolyline(
                        [
                            (ox + minx, oy + miny),
                            (ox + maxx, oy + miny),
                            (ox + maxx, oy + maxy),
                            (ox + minx, oy + maxy),
                        ],
                        close=True,
                        dxfattribs={
                            "layer": "OUTER",
                            "color": color,
                            "lineweight": 35 if is_irregular else 18,
                            "linetype": "CONTINUOUS",
                        },
                    )
                    label_text = labels[id(part)]
                    text_height = min(
                        70.0,
                        max(
                            4.0,
                            min(
                                width
                                / (0.82 * max(len(label_text), 1)),
                                height * 0.25,
                            ),
                        ),
                    )
                    label = msp.add_text(
                        label_text,
                        dxfattribs={
                            "layer": "NUMBERS",
                            "color": 7,
                            "height": text_height,
                            "style": "LABEL_TEXT",
                        },
                    )
                    label.set_placement(
                        (
                            ox + (minx + maxx) / 2.0,
                            oy + (miny + maxy) / 2.0,
                        ),
                        align=TextEntityAlignment.MIDDLE_CENTER,
                    )
                    group_counter += 1
                    group = doc.groups.new(f"PART_{group_counter:05d}")
                    group.extend([outline, label])
            cursor_y = section_bottom - 650.0

        write_notes_block(
            doc,
            _build_notes(summary, config, parameters),
        )
        overlap_errors = notes_overlap_errors(doc)
        if overlap_errors:
            raise ReproductionError(
                "NOTES 重叠校验失败: " + "; ".join(overlap_errors[:3])
            )
        xmin, ymin, xmax, ymax = _configure_nested_dxf_presentation(doc)
        doc.saveas(output_path)
        _patch_saved_dxf_header(
            str(output_path),
            {
                "$EXTMIN": (("10", xmin), ("20", ymin), ("30", 0.0)),
                "$EXTMAX": (("10", xmax), ("20", ymax), ("30", 0.0)),
                "$LIMMIN": (("10", xmin), ("20", ymin)),
                "$LIMMAX": (("10", xmax), ("20", ymax)),
            },
        )
        _canonicalize_classes_section(output_path)
        return xmin, ymin, xmax, ymax
    finally:
        ezdxf.options.write_fixed_meta_data_for_testing = previous_fixed_meta


def verify_reproduction_dxf(
    output_path: str | Path,
    plan: dict,
    config: dict,
    summary: dict | None = None,
) -> dict:
    output_path = Path(output_path)
    output_cfg = config["output"]
    expected_version = str(output_cfg["dxf_version"])
    notes_font = str(output_cfg.get("notes_font", "simhei.ttf"))
    materials = tuple(config["materials"])
    colors = config["irregular"]["colors"]
    regular_color = int(config["irregular"].get("regular_color", 7))
    label_template = config["label"]["template"]
    doc, auditor = ezdxf.recover.readfile(output_path)
    if auditor.errors:
        raise ReproductionError(
            f"ezdxf.recover 发现 {len(auditor.errors)} 个错误"
        )
    if doc.dxfversion != expected_version:
        raise ReproductionError(
            f"DXF 版本不是 {expected_version}: {doc.dxfversion}"
        )
    if int(doc.header.get("$INSUNITS", 0)) != 4:
        raise ReproductionError("$INSUNITS 不是 4 mm")
    raw_bytes = output_path.read_bytes()
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReproductionError(f"DXF 不是有效 UTF-8: {exc}") from exc
    notes_title = str(
        output_cfg.get("notes_title", "StoneBot 排板结果说明")
    )
    if notes_title not in raw_text:
        raise ReproductionError("UTF-8 DXF 中未找到中文 NOTES")
    overlap_errors = notes_overlap_errors(doc)
    if overlap_errors:
        raise ReproductionError(
            "回读 NOTES 重叠校验失败: " + "; ".join(overlap_errors[:3])
        )

    msp = doc.modelspace()
    outer_entities = [
        e for e in msp if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == "OUTER"
    ]
    number_entities = [
        e for e in msp if e.dxftype() == "TEXT" and e.dxf.layer == "NUMBERS"
    ]
    border_entities = [
        e
        for e in msp
        if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == "SHEET_BORDER"
    ]
    expected_totals = (
        plan.get("expected", {}).get("totals")
        or (summary or {}).get("totals")
    )
    if expected_totals is None:
        raise ReproductionError("缺少预期的汇总结果")
    if len(outer_entities) != expected_totals["parts"]:
        raise ReproductionError("回读 OUTER 数量异常")
    if len(number_entities) != expected_totals["parts"]:
        raise ReproductionError("回读 NUMBERS 数量异常")
    if len(border_entities) != expected_totals["sheets"]:
        raise ReproductionError("回读 SHEET_BORDER 数量异常")

    color_counts = Counter(int(e.dxf.get("color", 256)) for e in outer_entities)
    expected_irregular = {
        material: sum(
            spec["irregular_quantity"]
            for spec in plan["materials"][material]["specs"]
        )
        for material in materials
    }
    for material, count in expected_irregular.items():
        if color_counts[int(colors[material])] != count:
            raise ReproductionError(f"{material} 异形颜色数量异常")
    if color_counts[regular_color] != expected_totals["parts"] - sum(
        expected_irregular.values()
    ):
        raise ReproductionError("常规板颜色数量异常")

    expected_labels = Counter()
    for material in materials:
        for spec in plan["materials"][material]["specs"]:
            length, width = sorted(
                (float(spec["length_mm"]), float(spec["width_mm"])),
                reverse=True,
            )
            label = label_template.format(
                material=material,
                long=fmt_num(length),
                short=fmt_num(width),
            )
            expected_labels[label] += int(spec["regular_quantity"]) + int(
                spec["irregular_quantity"]
            )
    actual_labels = Counter(str(e.dxf.text) for e in number_entities)
    if actual_labels != expected_labels:
        raise ReproductionError("回读编号多重集与复现方案不一致")

    styles = {style.dxf.name: style.dxf.font for style in doc.styles}
    if styles.get("NOTES_TEXT") != notes_font:
        raise ReproductionError(
            f"NOTES_TEXT 字体不是 {notes_font}"
        )
    notes = notes_texts(doc)
    expected_notes = (
        _build_notes(summary, config, plan["parameters"])
        if summary is not None
        else None
    )
    if expected_notes is not None and notes != expected_notes:
        raise ReproductionError("回读 NOTES 内容与预期不一致")
    if not notes:
        raise ReproductionError(f"NOTES 行数异常: {len(notes)}")

    return {
        "recover_errors": 0,
        "dxf_version": doc.dxfversion,
        "insunits": int(doc.header.get("$INSUNITS", 0)),
        "outer_rectangles": len(outer_entities),
        "labels": len(number_entities),
        "sheet_borders": len(border_entities),
        "outline_colors": dict(sorted(color_counts.items())),
        "notes_lines": len(notes),
        "notes_overlap_errors": 0,
        "notes_font": styles["NOTES_TEXT"],
        "utf8_raw_chinese": True,
    }


def pattern_settings_from_config(config: dict):
    from src.rect_pattern_nesting import PatternNestingSettings

    optimizer = config["optimizer"]
    oversize = config["oversize"]
    return PatternNestingSettings(
        slab_sizes_mm=tuple(
            (
                float(slab["width_mm"]),
                float(slab["height_mm"]),
            )
            for slab in config["slabs_mm"]
        ),
        placement_gap_mm=float(config["placement_gap_mm"]),
        kerf_mm=float(config["kerf_mm"]),
        oversize_x_mm=float(oversize["width_mm"]),
        oversize_y_mm=float(oversize["height_mm"]),
        trials=int(optimizer.get("trials", 400)),
        beam_width=int(optimizer.get("beam_width", 40)),
        max_depth=int(optimizer.get("max_depth", 9)),
        max_per_type_per_pattern=int(
            optimizer.get("max_per_type_per_pattern", 12)
        ),
        seed=int(optimizer.get("seed", 0)),
        mip_rel_gap=float(optimizer.get("mip_rel_gap", 0.0)),
        mip_max_nodes=int(optimizer.get("mip_max_nodes", 100_000)),
        threads=int(optimizer.get("threads", 1)),
    )


def create_plan_from_workbook(
    input_path: str | Path,
    config: str | Path | dict,
    *,
    job_id: str | None = None,
) -> dict:
    """Optimize a workbook with the configured generic capability and build a plan."""
    from src.rect_pattern_nesting import optimize_rect_patterns

    input_path = Path(input_path)
    config_payload = load_workbook_nesting_config(config)
    spec_counts, data_rows, separator_rows = parse_workbook(
        input_path, config_payload
    )
    settings = pattern_settings_from_config(config_payload)
    materials_payload = {}
    optimization = {}
    for material in config_payload["materials"]:
        specs = []
        optimizer_specs = []
        for (mat, length, width), counts in sorted(spec_counts.items()):
            if mat != material:
                continue
            regular = int(counts["regular"])
            irregular = int(counts["irregular"])
            specs.append(
                {
                    "length_mm": float(length),
                    "width_mm": float(width),
                    "regular_quantity": regular,
                    "irregular_quantity": irregular,
                }
            )
            optimizer_specs.append(
                {
                    "length_mm": float(length),
                    "width_mm": float(width),
                    "quantity": regular + irregular,
                }
            )
        optimized = optimize_rect_patterns(optimizer_specs, settings)
        materials_payload[material] = {
            "specs": specs,
            "selected_patterns": optimized["selected_patterns"],
        }
        optimization[material] = {
            "solver_status": optimized["solver_status"],
            "objective_sheet_area_m2": optimized[
                "objective_sheet_area_m2"
            ],
            "pattern_pool": optimized["pattern_pool"],
            "selected_patterns": len(optimized["selected_patterns"]),
        }

    parameters = parameters_from_config(config_payload)
    plan = {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id or str(config_payload["project_id"]),
        "title": str(config_payload.get("project_name", "")),
        "input": {
            "filename": input_path.name,
            "sha256": sha256_file(input_path),
            "sha256_verification": "required",
        },
        "config": config_payload,
        "parameters": parameters,
        "materials": materials_payload,
        "optimization": optimization,
        "expected": {
            "materials": {},
            "totals": {},
            "outputs": {},
        },
    }
    results = {
        material: materialize_material(
            material,
            materials_payload[material],
            parameters,
        )
        for material in config_payload["materials"]
    }
    summary = validate_materialized_results(results, plan, config_payload)
    plan["expected"]["materials"] = summary["materials"]
    plan["expected"]["totals"] = summary["totals"]
    plan["source_data_rows"] = data_rows
    plan["separator_rows_skipped"] = separator_rows
    return plan


def reproduce_nesting_plan(
    input_path: str | Path,
    output_path: str | Path,
    plan_path: str | Path,
) -> dict:
    input_path = Path(input_path)
    output_path = Path(output_path)
    plan = load_reproduction_plan(plan_path)
    config = plan["config"]
    materials = tuple(config["materials"])
    if not input_path.is_file():
        raise FileNotFoundError(input_path)
    actual_input_sha = sha256_file(input_path)
    expected_input_sha = plan["input"]["sha256"].lower()
    if actual_input_sha != expected_input_sha:
        raise ReproductionError(
            "输入工作簿 SHA-256 不匹配: "
            f"{actual_input_sha} != {expected_input_sha}"
        )

    spec_counts, data_rows, separator_rows = parse_workbook(input_path, config)
    verify_plan_against_workbook(plan, spec_counts)
    results = {}
    for material in materials:
        results[material] = materialize_material(
            material,
            plan["materials"][material],
            plan["parameters"],
        )
    summary = validate_materialized_results(results, plan, config)
    flags, labels = assign_part_metadata(results, spec_counts, config)
    extents = write_reproduction_dxf(
        output_path,
        results,
        flags,
        labels,
        summary,
        config,
        plan["parameters"],
    )
    readback = verify_reproduction_dxf(
        output_path,
        plan,
        config,
        summary=summary,
    )
    output_sha = sha256_file(output_path)
    output_size = output_path.stat().st_size
    output_key = str(
        config["output"].get("profile_id", "autocad2023_chinese")
    )
    expected_output = (
        plan.get("expected", {})
        .get("outputs", {})
        .get(output_key)
    )
    if expected_output:
        if output_sha != expected_output.get("sha256"):
            raise ReproductionError(
                "输出 DXF SHA-256 不匹配: "
                f"{output_sha} != {expected_output.get('sha256')}"
            )
        if output_size != int(expected_output.get("size_bytes", -1)):
            raise ReproductionError(
                f"输出 DXF 字节数不匹配: {output_size} != "
                f"{expected_output.get('size_bytes')}"
            )
    return {
        "output": str(output_path),
        "output_size_bytes": output_size,
        "output_sha256": output_sha,
        "hash_matches_plan": bool(expected_output),
        "input_sha256": actual_input_sha,
        "source_data_rows": data_rows,
        "separator_rows_skipped": separator_rows,
        "summary": summary,
        "extents": [float(value) for value in extents],
        "readback": readback,
    }


def run_workbook_nesting(
    input_path: str | Path,
    output_path: str | Path,
    *,
    config: str | Path | dict | None = None,
    plan_out: str | Path | None = None,
    replay_plan: str | Path | None = None,
    rule_snapshot: dict | None = None,
) -> dict:
    """Run optimize-then-reproduce or replay through one reusable entry."""
    input_path = Path(input_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if replay_plan is not None:
        result = reproduce_nesting_plan(
            input_path,
            output_path,
            Path(replay_plan),
        )
        result["plan_out"] = str(Path(replay_plan))
        return result
    if config is None:
        raise ReproductionError("优化模式必须提供 config")
    config_payload = load_workbook_nesting_config(config)
    plan = create_plan_from_workbook(input_path, config_payload)
    if rule_snapshot is not None:
        plan["rule_snapshot"] = rule_snapshot
    plan_path = (
        Path(plan_out)
        if plan_out is not None
        else output_path.with_name(output_path.stem + "_plan.json")
    )
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result = reproduce_nesting_plan(input_path, output_path, plan_path)
    profile_id = str(
        config_payload["output"].get(
            "profile_id",
            "autocad2023_chinese",
        )
    )
    plan.setdefault("expected", {}).setdefault("outputs", {})[profile_id] = {
        "dxf_version": str(config_payload["output"]["dxf_version"]),
        "encoding": str(
            config_payload["output"].get("text_encoding", "utf-8")
        ),
        "notes_font": str(
            config_payload["output"].get("notes_font", "simhei.ttf")
        ),
        "sha256": result["output_sha256"],
        "size_bytes": result["output_size_bytes"],
    }
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result["hash_matches_plan"] = True
    result["plan_out"] = str(plan_path)
    result["optimization"] = plan.get("optimization", {})
    result["rule_snapshot"] = plan.get("rule_snapshot")
    return result
