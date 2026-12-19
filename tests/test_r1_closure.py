"""Regression gates for the R1 functional-closure baseline."""

from __future__ import annotations

import pytest
from shapely.geometry import Polygon, box

from src.models import NestingResult, Part, Sheet
from src.nesting_config import (
    NestingConfigurationError,
    normalize_nesting_config,
)
from src.rule_registry import DEFAULT_RULE_REGISTRY
from src.uniform_nesting import (
    FixedSheetCountError,
    balance_nesting_result,
)


def _part(index: int, x: float) -> Part:
    polygon = box(x, 0, x + 100, 100)
    return Part(
        id=index,
        number=f"P-{index}",
        polygon=polygon,
        outer_polygon=polygon,
        area=polygon.area,
    )


def _result() -> NestingResult:
    parts = [_part(1, 0), _part(2, 120), _part(3, 240)]
    sheet = Sheet(
        index=1,
        width=500,
        height=300,
        thickness=20,
        parts=parts,
        remaining_area=500 * 300 - 3 * 10000,
    )
    return NestingResult(
        sheets=[sheet],
        unit="metric",
        total_parts=3,
        total_sheets=1,
        total_part_area=30000,
        total_sheet_area=150000,
    )


def _explicit_config() -> dict:
    return {
        "width_mm": 3200,
        "height_mm": 1600,
        "thickness_mm": 20,
        "process": "bridge",
        "kerf_mm": 5,
        "rotation_degrees": [0, 90],
        "free_rotation": False,
        "oversize_width_mm": 30,
        "oversize_height_mm": 30,
        "usable_includes_oversize": False,
        "circular_saw_enabled": False,
    }


def test_core_config_gate_requires_explicit_r1_parameters():
    rule = DEFAULT_RULE_REGISTRY.active()
    with pytest.raises(NestingConfigurationError) as exc:
        normalize_nesting_config(
            {"width_mm": 3200, "height_mm": 1600},
            rule=rule,
        )
    assert exc.value.code == "NESTING_PARAMETERS_REQUIRED"
    config = normalize_nesting_config(_explicit_config(), rule=rule)
    assert config["usable_width_mm"] == 3200
    assert config["cad_output_profile"] == "r1_ac1027_utf8"


def test_fixed_sheet_count_produces_exact_nonempty_sheets():
    result = balance_nesting_result(_result(), 2)
    assert result.total_sheets == 2
    assert result.total_parts == 3
    assert all(sheet.parts for sheet in result.sheets)
    assert sorted(
        part.number for sheet in result.sheets for part in sheet.parts
    ) == ["P-1", "P-2", "P-3"]


def test_fixed_sheet_count_rejects_impossible_counts():
    with pytest.raises(FixedSheetCountError):
        balance_nesting_result(_result(), 0)
    with pytest.raises(FixedSheetCountError):
        balance_nesting_result(_result(), 4)


def test_unknown_numbering_and_skip_bypass_are_blocked(monkeypatch):
    from src.agent_cli import build_initial_plan

    plan = build_initial_plan(
        "drawing.dxf",
        "numbered.dxf",
        skip_unnumbered=False,
    )
    assign = next(call for call in plan if call.tool == "assign_numbers")
    assert assign.arguments == {
        "path": "drawing.dxf",
        "numbering_mode": "original",
    }


def test_cad_output_profile_selects_version_font_and_notes(tmp_path):
    import ezdxf

    from src.dxf_writer import write_nested_dxf
    from src.nesting_notes import build_nesting_notes

    result = _result()
    notes = build_nesting_notes(
        result,
        cad_output_profile="autocad2023_chinese",
        optimizer={
            "uniform_sheet_mode": "fixed_sheet_uniform",
            "target_sheet_count": 1,
        },
    )
    output = tmp_path / "nested_2023.dxf"
    write_nested_dxf(
        result,
        str(output),
        notes_lines=notes,
        cad_output_profile="autocad2023_chinese",
    )
    doc = ezdxf.readfile(output)
    assert doc.dxfversion == "AC1032"
    assert doc.styles.get("NOTES_TEXT").dxf.font == "simhei.ttf"
    notes_text = [e.dxf.text for e in doc.modelspace().query('TEXT[layer=="NOTES"]')]
    assert any("CAD 输出画像: autocad2023_chinese" in line for line in notes_text)
    assert any("定板数均衡模式" in line for line in notes_text)


def test_http_new_job_cannot_bypass_r1_defaults(tmp_path):
    from src.api_models import JobCreateRequest
    from src.http_api import JobManager

    manager = JobManager(tmp_path)
    request = JobCreateRequest(
        dxf_path="demo.dxf",
        width_mm=3200,
        height_mm=1600,
    )
    with pytest.raises(NestingConfigurationError) as exc:
        manager.create(request, run_in_background=False)
    assert exc.value.code == "NESTING_PARAMETERS_REQUIRED"
    assert "process" in exc.value.details["missing"]


def test_user_profile_root_is_writable_overlay(tmp_path, monkeypatch):
    from src.profile_paths import user_profiles_dir

    monkeypatch.delenv("STONEBOT_PROFILES_ROOT", raising=False)
    monkeypatch.setenv("STONEBOT_LOCAL_ROOT", str(tmp_path / "runtime"))
    assert user_profiles_dir() == (tmp_path / "runtime" / "data" / "profiles")
    monkeypatch.setenv(
        "STONEBOT_PROFILES_ROOT",
        str(tmp_path / "profiles-override"),
    )
    assert user_profiles_dir() == (
        tmp_path / "profiles-override"
    ).resolve()
