"""Rule-driven NOTES layer for nesting DXF deliverables."""

from __future__ import annotations

import ezdxf
from ezdxf import recover
from shapely.geometry import Polygon

from src.constraints import PROFILE_MIN_SHEETS
from src.dxf_notes import (
    NOTES_LAYER,
    NOTES_FONT,
    NOTES_TEXT_STYLE,
    notes_overlap_errors,
    notes_texts,
)
from src.dxf_writer import write_list_nesting_dxf, write_nested_dxf
from src.models import NestingResult, Part, Sheet
from src.nesting_contracts import ProcessPolicy, SheetSpec
from src.nesting_notes import (
    build_list_nesting_notes,
    build_nesting_notes,
)
from src.nesting_readback import (
    sheets_payload_from_result,
    verify_nested_dxf,
)
from src.rule_registry import DEFAULT_RULE_REGISTRY


def _part() -> Part:
    outer = Polygon([(0, 0), (400, 0), (400, 300), (0, 300)])
    return Part(
        id=1,
        number="A-1",
        polygon=outer,
        outer_polygon=outer,
        label_position=(200, 150),
    )


def _result() -> NestingResult:
    part = _part()
    sheet = Sheet(
        index=1,
        width=1000,
        height=800,
        thickness=20,
        parts=[part],
    )
    return NestingResult(
        sheets=[sheet],
        unit="metric",
        total_parts=1,
        total_sheets=1,
        total_part_area=part.area,
        total_sheet_area=sheet.total_area,
    )


def _notes_lines() -> list[str]:
    return build_nesting_notes(
        _result(),
        rule_version=DEFAULT_RULE_REGISTRY.active(),
        sheet_spec=SheetSpec(
            nominal_width_mm=1000,
            nominal_height_mm=800,
            usable_width_mm=1000,
            usable_height_mm=800,
            thickness_mm=20,
            oversize_enabled=True,
            oversize_width_mm=20,
            oversize_height_mm=10,
            usable_includes_oversize=False,
        ),
        process_policy=ProcessPolicy.bridge(
            kerf_mm=5,
            rotation_degrees=[0, 90],
        ),
        nesting_profile=PROFILE_MIN_SHEETS.with_overrides(
            rotation=[0, 90]
        ),
        active_revision_id="nr-test",
    )


def test_notes_contain_sheet_part_rule_and_process_parameters():
    lines = _notes_lines()
    joined = "\n".join(lines)

    assert "大板数量: 1" in joined
    assert "规格件数量: 1" in joined
    assert "规则集: stonebot-core/r4" in joined
    assert DEFAULT_RULE_REGISTRY.active().content_digest() in joined
    assert "策略目标: V1" in joined
    assert "加工方式: 桥切 (bridge)" in joined
    assert "刀缝: 5 mm" in joined
    assert "标称大板: 1000 x 800 mm" in joined
    assert "大板让尺: 20 x 10 mm" in joined
    assert "旋转策略: [0,90]" in joined
    assert "排板版本: nr-test" in joined


def test_notes_record_effective_ordered_pairing_parameters():
    lines = build_nesting_notes(
        _result(),
        rule_version=DEFAULT_RULE_REGISTRY.active(),
        optimizer={
            "trials": 1,
            "quick": True,
            "pairing": True,
            "ordered_pairing_parameters": {
                "small_area_ratio": 0.38,
                "complementary_min_fill": 0.9,
            },
        },
    )
    ordered = [line for line in lines if line.startswith("有序配对参数:")]
    assert ordered == [
        "有序配对参数: complementary_min_fill=0.9, "
        "small_area_ratio=0.38"
    ]


def test_nested_dxf_writes_non_overlapping_notes_and_reads_them_back(
    tmp_path,
):
    output = tmp_path / "nested_notes.dxf"
    result = _result()
    lines = _notes_lines()

    write_nested_dxf(result, str(output), notes_lines=lines)

    doc = ezdxf.readfile(output)
    assert notes_texts(doc) == lines
    assert notes_overlap_errors(doc) == []
    style = doc.styles.get(NOTES_TEXT_STYLE)
    assert style.dxf.font.casefold() == NOTES_FONT
    assert style.has_extended_font_data
    assert style.get_extended_font_data() == ("SimHei", False, False)
    assert verify_nested_dxf(
        output,
        sheets_payload_from_result(result),
        expected_notes=lines,
    ) == []
    recovered, auditor = recover.readfile(output)
    assert recovered.dxfversion == "AC1027"
    assert not auditor.has_errors


def test_sheet_border_labels_include_material_code_and_sequence(tmp_path):
    sheets = []
    for index, material in enumerate(("01B", "02B", "02B"), start=1):
        part = _part()
        part.id = index
        part.number = f"{material}-{index}"
        part.original_number = material
        part.material_group = material
        sheets.append(
            Sheet(
                index=index,
                width=1000,
                height=800,
                thickness=20,
                parts=[part],
            )
        )
    result = NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=3,
        total_sheets=3,
        total_part_area=sum(sheet.used_area for sheet in sheets),
        total_sheet_area=sum(sheet.total_area for sheet in sheets),
    )
    output = tmp_path / "material_labels.dxf"

    write_nested_dxf(result, str(output))
    doc = ezdxf.readfile(output)
    labels = [
        entity.dxf.text
        for entity in doc.modelspace()
        if entity.dxftype() == "TEXT"
        and entity.dxf.layer == "SHEET_BORDER"
    ]

    assert labels == ["01B-01", "02B-01", "02B-02"]


def test_readback_rejects_missing_or_moved_notes(tmp_path):
    output = tmp_path / "nested_notes_bad.dxf"
    result = _result()
    lines = _notes_lines()
    write_nested_dxf(result, str(output), notes_lines=lines)

    missing = verify_nested_dxf(
        output,
        sheets_payload_from_result(result),
        expected_notes=lines[:-1],
    )
    assert any("NOTES 内容不一致" in item for item in missing)

    doc = ezdxf.readfile(output)
    note = next(
        entity
        for entity in doc.modelspace()
        if entity.dxf.layer == NOTES_LAYER
    )
    note.set_placement((100, 100))
    doc.saveas(output)
    moved = verify_nested_dxf(
        output,
        sheets_payload_from_result(result),
        expected_notes=lines,
    )
    assert any("重叠" in item for item in moved)


def test_non_text_entity_on_notes_layer_is_rejected(tmp_path):
    output = tmp_path / "nested_notes_bad_shape.dxf"
    result = _result()
    write_nested_dxf(result, str(output), notes_lines=_notes_lines())
    doc = ezdxf.readfile(output)
    doc.modelspace().add_line(
        (0, 0),
        (10, 0),
        dxfattribs={"layer": NOTES_LAYER},
    )
    doc.saveas(output)

    errors = verify_nested_dxf(
        output,
        sheets_payload_from_result(result),
        expected_notes=_notes_lines(),
    )
    assert any("NOTES 层只允许 TEXT/MTEXT" in item for item in errors)


def test_list_nesting_dxf_can_write_l2_notes(tmp_path):
    result = _result()
    groups = [("ST-1", [], result)]
    lines = build_list_nesting_notes(
        groups,
        rule_version=DEFAULT_RULE_REGISTRY.active(),
        sheet_sizes=[(1000, 800)],
        kerf_mm=5,
        oversize_mm=0,
        rotations=(0, 90),
        thickness_mm=20,
    )
    output = tmp_path / "list_notes.dxf"

    write_list_nesting_dxf(
        groups,
        str(output),
        notes_lines=lines,
    )

    doc = ezdxf.readfile(output)
    assert notes_texts(doc) == lines
    assert notes_overlap_errors(doc) == []
    assert any("策略目标: L2" in line for line in lines)
    assert any("板材厚度: 20 mm" in line for line in lines)
    assert any("可利用含让尺: 是" in line for line in lines)
    assert doc.dxfversion == "AC1027"
