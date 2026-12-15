"""Tests for dry-run/apply output-history cleanup."""

from __future__ import annotations

import json
import os
from pathlib import Path

from scripts.clean_output_artifacts import (
    apply_cleanup_plan,
    build_cleanup_plan,
)


def _write(path: Path, content: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _plan_paths(plan) -> set[str]:
    return {item.path for item in plan.items}


def test_output_cleanup_keeps_latest_complete_and_numbered_runs(tmp_path):
    root = tmp_path / "output"
    _write(root / "20260101_100000_demo" / "demo_nested_1000x800.dxf")
    _write(root / "20260101_100000_demo" / "demo_numbered_原位.dxf")
    _write(root / "20260102_100000_demo" / "demo_nested_1000x800.dxf")
    _write(root / "20260102_100000_demo" / "demo_numbered_原位.dxf")
    _write(root / "20260102_120000_demo" / "demo_numbered_原位.dxf")
    _write(root / "20260102_130000_demo" / "profile_draft_demo.json")

    plan = build_cleanup_plan(root)
    deleted = _plan_paths(plan)

    assert "20260101_100000_demo" in deleted
    assert "20260102_130000_demo" in deleted
    assert "20260102_100000_demo" not in deleted
    assert "20260102_120000_demo" not in deleted


def test_output_cleanup_removes_process_files_and_protected_runtime_dirs(tmp_path):
    root = tmp_path / "output"
    _write(root / "run.log")
    _write(root / "_edge_probe.dxf")
    _write(root / ".cache" / "audit" / "cache.json")
    _write(root / "api_jobs" / "unified_jobs.sqlite3")
    _write(root / "host_acceptance" / "transcript.md")

    plan = build_cleanup_plan(root)
    deleted = _plan_paths(plan)

    assert {"run.log", "_edge_probe.dxf", ".cache"} <= deleted
    assert not any(path.startswith("api_jobs") for path in deleted)
    assert not any(path.startswith("host_acceptance") for path in deleted)


def test_output_cleanup_dedupes_analysis_versions_and_experiment_families(tmp_path):
    root = tmp_path / "output"
    analysis = root / "analysis_yuefu"
    _write(analysis / "case_规格板原位.dxf")
    _write(analysis / "case_规格板原位_v2.dxf")
    _write(analysis / "case_规格板原位_完整_v5.dxf")
    _write(analysis / "case_加工清单.xlsx")
    _write(analysis / "case_加工清单_完整_v3.xlsx")
    _write(analysis / "other_原位对比_v3.dxf")

    older = root / "saw_smoke"
    newer = root / "saw_auto_repair_smoke"
    _write(older / "a.dxf")
    _write(newer / "b.dxf")
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_700_000_100, 1_700_000_100))

    plan = build_cleanup_plan(root)
    deleted = _plan_paths(plan)

    assert "analysis_yuefu/case_规格板原位.dxf" in deleted
    assert "analysis_yuefu/case_规格板原位_v2.dxf" in deleted
    assert "analysis_yuefu/case_规格板原位_完整_v5.dxf" not in deleted
    assert "analysis_yuefu/case_加工清单.xlsx" in deleted
    assert "analysis_yuefu/case_加工清单_完整_v3.xlsx" not in deleted
    assert "analysis_yuefu/other_原位对比_v3.dxf" not in deleted
    assert "saw_smoke" in deleted
    assert "saw_auto_repair_smoke" not in deleted


def test_output_cleanup_keeps_latest_mcp_job_per_input(tmp_path):
    root = tmp_path / "output"
    old = root / "mcp_jobs" / "deepseek_harness" / "jobs" / "old"
    new = root / "mcp_jobs" / "deepseek_harness" / "jobs" / "new"
    manifest = json.dumps({"dxf_path": "C:/input/source.dxf"})
    _write(old / "manifest.json", manifest)
    _write(new / "manifest.json", manifest)
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_700_000_100, 1_700_000_100))

    plan = build_cleanup_plan(root)

    assert "mcp_jobs/deepseek_harness/jobs/old" in _plan_paths(plan)
    assert "mcp_jobs/deepseek_harness/jobs/new" not in _plan_paths(plan)


def test_apply_cleanup_removes_planned_paths_only(tmp_path):
    root = tmp_path / "output"
    old = root / "20260101_100000_demo"
    new = root / "20260102_100000_demo"
    _write(old / "demo_numbered_原位.dxf")
    _write(new / "demo_numbered_原位.dxf")

    plan = build_cleanup_plan(root)
    apply_cleanup_plan(plan)

    assert not old.exists()
    assert new.is_dir()
    assert (new / "demo_numbered_原位.dxf").is_file()
