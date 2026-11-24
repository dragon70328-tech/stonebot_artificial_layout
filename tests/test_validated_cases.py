"""已验证案例库 ↔ 本地夹具的读图回归门禁。

画像库的标准是"画像 + fingerprint + expected_counts + notes + 已验证案例"
（见 AGENTS.md「画像库积累」）。本模块让**案例库直接变成回归网**：

* 案例声明的 ``source_sha256`` 能在 ``tests/fixtures/dxf/`` 里找到时，
  用生产读图链路复算件数并断言与案例声明一致；
* 源图未入库的案例以 ``pytest.skip`` 显式暴露覆盖缺口（不静默通过）；
* 声明值与现行代码的差异**登记在案例 JSON 的 ``known_deltas``**（声明值
  不自动改写：那是人类核对过的真值），门禁按登记值放行并告警；差异一旦
  被修掉（当前值回到声明值），登记的 ``known_deltas`` 立刻失效变红，
  逼着删掉登记、恢复严格断言——与 ``xfail(strict=True)`` 同一个思路。
"""

from __future__ import annotations

import json
import os
import warnings
from pathlib import Path

import ezdxf
import pytest

from src.cli_audit import file_sha256
from src.cli_paths import PROJECT_ROOT
from src.drawing_profile import (
    DrawingProfile,
    load_profile,
    read_dxf_with_profile,
)

CASES_DIR = PROJECT_ROOT / "drawing_profiles" / "validated_cases"
PROFILES_DIR = PROJECT_ROOT / "drawing_profiles"
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "dxf"
REGISTRY_PATH = PROJECT_ROOT / "tests" / "fixtures" / "benchmark_cases.json"


def _fixtures_required() -> bool:
    return str(os.environ.get("STONEBOT_REQUIRE_FIXTURES") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _fixture_index() -> dict[str, Path]:
    """夹具按内容建索引：案例的 source_sha256 只认内容，不认文件名。"""
    return {
        file_sha256(path): path for path in sorted(FIXTURES_DIR.glob("*.dxf"))
    }


def _load_cases() -> list[tuple[str, dict]]:
    cases = []
    for path in sorted(CASES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        cases.append((str(data.get("case_id") or path.stem), data))
    return cases


def _read_counts(
    path: Path,
    profile_name: str,
    case_overrides: dict | None = None,
) -> dict[str, int]:
    profile = load_profile(PROFILES_DIR / f"{profile_name}.json")
    case_overrides = case_overrides or {}
    if "exclude_entity_handles" in case_overrides:
        profile.exclude_entity_handles = list(
            case_overrides.get("exclude_entity_handles") or []
        )
    parts, _doc = read_dxf_with_profile(path, profile)
    return {
        "panels": len(parts),
        "holes": sum(len(part.get("holes") or []) for part in parts),
        "numbers": sum(
            1 for part in parts if part.get("original_number")
        ),
    }


def _case_params() -> list:
    params = []
    for case_id, data in _load_cases():
        params.append(pytest.param(case_id, data, id=case_id))
    return params


@pytest.mark.parametrize("case_id, case", _case_params())
def test_case_counts_match_library(case_id, case):
    """案例声明的件数必须能被当前代码复现。"""
    digest = case.get("source_sha256")
    fixture = _fixture_index().get(digest) if digest else None
    if fixture is None:
        reason = (
            "案例没有 source_sha256"
            if not digest
            else "源图未入库（tests/fixtures/dxf/ 里没有该 sha256）"
        )
        if _fixtures_required():
            pytest.fail(f"{case_id}：{reason}，严格夹具门禁要求源图可用")
        pytest.skip(f"{case_id}：{reason}，本案例暂不在门禁内")

    expected = case.get("expected_counts") or {}
    actual = _read_counts(
        fixture,
        str(case.get("profile_name") or case_id),
        case,
    )
    deltas = case.get("known_deltas") or {}
    mismatches: dict[str, dict] = {}
    accepted: list[str] = []
    stale: list[str] = []
    for key in ("panels", "holes", "numbers"):
        declared = expected.get(key)
        current = actual.get(key)
        if declared is None:
            continue
        delta = deltas.get(key)
        if declared == current:
            if isinstance(delta, dict):
                stale.append(key)
            continue
        if isinstance(delta, dict) and delta.get("actual") == current:
            accepted.append(f"{key}: 声明 {declared} → 现行 {current}")
            continue
        mismatches[key] = {"expected": declared, "actual": current}

    assert not stale, (
        f"{case_id} 的 known_deltas 里有已失效的登记（当前值已回到声明值）："
        f"{stale} —— 请删掉这几条登记并恢复严格断言"
    )
    assert not mismatches, f"{case_id} 读图件数与案例声明不一致：{mismatches}"
    if accepted:
        warnings.warn(
            pytest.PytestWarning(
                f"{case_id} 存在已登记的读图差异：{'；'.join(accepted)}"
            )
        )


def test_benchmark_registry_agrees_with_case_library():
    """benchmark_cases.json 与案例库对同一张源图不得给出不同期望值。"""
    index = _fixture_index()
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    library: dict[str, dict] = {}
    for path in sorted(CASES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        digest = data.get("source_sha256")
        if digest:
            library[digest] = data

    conflicts = []
    for case in registry.get("cases", []):
        if case.get("kind") != "read":
            continue
        input_path = PROJECT_ROOT / str(case.get("input", ""))
        if not input_path.exists():
            continue
        declared = library.get(file_sha256(input_path))
        if not declared:
            continue
        for key, value in (case.get("expected") or {}).items():
            library_value = (declared.get("expected_counts") or {}).get(key)
            if library_value is not None and library_value != value:
                conflicts.append(
                    f"{case.get('name')}.{key}: 基准={value} 案例库={library_value}"
                )
    assert not conflicts, f"两处期望值不一致：{conflicts}"


def test_open_loop_with_last_vertex_on_edge_is_recovered(tmp_path):
    """末点落在已有边上 0.031mm 的轮廓必须按画像声明的闭合容差兜回来。

    顶点取自水星 11DA7（F-3厨房-01，L 形 1620x2540 台面）：v7 距 v1 仅
    0.0309mm，是 CAD 导出留下的收口误差。49da243「分离闭合与清理容差」
    把这条兜闭合判定也钳到 0.01mm，于是 closed_tolerance=0.1 的画像
    静默丢掉 15 件（水星 1258→1243，2026-10-16 定位、当日修复）。

    修复后的分工（见 ``dxf_reader._closed_loop_points``）：
    * 缺口算不算闭合 → ``_is_closed`` 用画像声明的容差；
    * 重复顶点 → 0.01mm 去重；
    * 退化残点 → ``min(画像容差, 0.1mm)``，不能用 1000mm 的缺口容差
      （那会把正常边长裁掉）。
    """
    path = tmp_path / "closure.dxf"
    doc = ezdxf.new("R2010")
    doc.layers.add("PANEL")
    doc.modelspace().add_lwpolyline(
        [
            (44456.5980, -92078.4183),
            (44456.5980, -92722.9433),
            (46077.4355, -92722.9433),
            (46077.4355, -92078.4183),
            (45101.1230, -92078.4183),
            (45101.1230, -90182.9742),
            (44456.5980, -90182.9742),
            (44456.5980, -92722.9742),
        ],
        dxfattribs={"layer": "PANEL"},
    )
    doc.saveas(path)

    profile = DrawingProfile.from_dict(
        {
            "name": "closure_repro",
            "version": "1.0.0",
            "panel_layer": "PANEL",
            "panel_layers": ["PANEL"],
            "closed_tolerance": 0.1,
            "build_hierarchy": False,
            "number_layers": [],
        }
    )
    parts, _doc = read_dxf_with_profile(path, profile)

    assert len(parts) == 1
