"""Tests for dry-run/apply output-history cleanup."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import scripts.clean_output_artifacts as cleanup
from scripts.clean_output_artifacts import (
    CleanupError,
    apply_cleanup_plan,
    build_cleanup_plan,
    build_policy_cleanup_plan,
    execute_cleanup_plan,
    main,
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


def _policy_root(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def test_policy_cleanup_backs_up_hashes_and_then_deletes(tmp_path):
    root = _policy_root(tmp_path)
    backup_root = tmp_path / "backup"
    _write(root / "output" / "keep.txt", "keep")
    _write(root / "output" / "remove.log", "log")
    _write(root / "_analysis" / "customer" / "old.dxf", "dxf-bytes")
    _write(root / "_analysis" / "customer" / "old2.dxf", "second")
    policy = {
        "schema_version": "1.0.0",
        "delete": ["output/remove.log"],
        "backup_then_delete": ["_analysis/customer"],
        "keep": ["output/keep.txt"],
    }
    plan = build_policy_cleanup_plan(
        root,
        policy,
        backup_root=backup_root,
    )
    by_path = {item.path: item for item in plan.items}

    assert by_path["output/remove.log"].action == "delete"
    assert by_path["_analysis/customer"].action == "backup_then_delete"
    assert by_path["_analysis/customer"].destination == str(
        backup_root / "_analysis" / "customer"
    )

    payload = execute_cleanup_plan(plan, backup_root=backup_root)

    assert not (root / "output" / "remove.log").exists()
    assert not (root / "_analysis" / "customer").exists()
    assert (root / "output" / "keep.txt").read_text(encoding="utf-8") == "keep"
    backed_up = backup_root / "_analysis" / "customer" / "old.dxf"
    assert backed_up.read_text(encoding="utf-8") == "dxf-bytes"
    manifest = json.loads(
        (backup_root / "cleanup_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "completed"
    assert manifest["backup_files"][0]["destination"] == (
        "_analysis/customer"
    )
    file_record = manifest["backup_files"][0]["file_manifest"][0]
    assert file_record["path"] == "old.dxf"
    assert file_record["bytes"] == len(b"dxf-bytes")
    assert len(file_record["sha256"]) == 64
    assert payload["summary"]["deleted"] is True
    assert payload["summary"]["backup_verified_paths"] == 1
    assert payload["summary"]["backup_verified_files"] == 2

    second_plan = build_policy_cleanup_plan(
        root,
        policy,
        backup_root=backup_root,
    )
    assert second_plan.items == []


def test_policy_cleanup_copy_failure_aborts_before_any_delete(
    tmp_path,
    monkeypatch,
):
    root = _policy_root(tmp_path)
    backup_root = tmp_path / "backup"
    manifest_path = tmp_path / "failure_manifest.json"
    _write(root / "output" / "direct.log", "keep-until-backup-passes")
    _write(root / "_analysis" / "customer.dxf", "original")
    policy = {
        "delete": ["output/direct.log"],
        "backup_then_delete": ["_analysis/customer.dxf"],
    }
    plan = build_policy_cleanup_plan(
        root,
        policy,
        backup_root=backup_root,
    )

    def corrupt_copy(source, destination):
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"corrupted")
        return destination

    monkeypatch.setattr(cleanup.shutil, "copy2", corrupt_copy)

    with pytest.raises(CleanupError, match="backup verification failed"):
        execute_cleanup_plan(
            plan,
            backup_root=backup_root,
            manifest_path=manifest_path,
        )

    assert (root / "output" / "direct.log").is_file()
    assert (root / "_analysis" / "customer.dxf").read_text(
        encoding="utf-8"
    ) == "original"
    failed = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert failed["applied"] is False
    assert failed["error"]


def test_policy_cleanup_rejects_escape_and_keep_overlap(tmp_path):
    root = _policy_root(tmp_path)
    _write(root / "output" / "protected" / "keep.dxf", "keep")

    with pytest.raises(CleanupError, match="inside project root"):
        build_policy_cleanup_plan(
            root,
            {"delete": ["../outside"]},
        )
    with pytest.raises(CleanupError, match="overlaps keep rule"):
        build_policy_cleanup_plan(
            root,
            {
                "delete": ["output/protected"],
                "keep": ["output/protected/keep.dxf"],
            },
        )


def test_policy_cleanup_duplicate_jobs_respects_explicit_keep(tmp_path):
    root = _policy_root(tmp_path)
    backup_root = tmp_path / "backup"
    jobs = root / "output" / "dsh_eval_data" / "jobs"
    old = jobs / "old"
    new = jobs / "new"
    unique = jobs / "unique"
    manifest = json.dumps({"dxf_path": "C:/input/shared.dxf"})
    _write(old / "manifest.json", manifest)
    _write(new / "manifest.json", manifest)
    _write(unique / "manifest.json", json.dumps({"dxf_path": "C:/unique.dxf"}))
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_700_000_100, 1_700_000_100))
    policy = {
        "duplicate_job_roots": ["output/dsh_eval_data/jobs"],
        "keep": [
            "output/dsh_eval_data/jobs/old",
            "output/dsh_eval_data/jobs/unique",
        ],
    }

    plan = build_policy_cleanup_plan(
        root,
        policy,
        backup_root=backup_root,
    )

    assert [item.path for item in plan.items] == [
        "output/dsh_eval_data/jobs/new"
    ]
    assert plan.items[0].action == "backup_then_delete"
    assert (old / "manifest.json").is_file()
    assert (new / "manifest.json").is_file()


def test_policy_cleanup_rejects_nonempty_backup_root(tmp_path):
    root = _policy_root(tmp_path)
    backup_root = tmp_path / "backup"
    _write(root / "_analysis" / "customer.dxf", "customer")
    _write(backup_root / "existing.txt", "do not mix")
    plan = build_policy_cleanup_plan(
        root,
        {"backup_then_delete": ["_analysis/customer.dxf"]},
        backup_root=backup_root,
    )

    with pytest.raises(CleanupError, match="absent or empty"):
        execute_cleanup_plan(plan, backup_root=backup_root)

    assert (root / "_analysis" / "customer.dxf").is_file()
    assert sorted(path.name for path in backup_root.iterdir()) == [
        "existing.txt"
    ]


def test_policy_cli_dry_run_has_no_side_effects(tmp_path, capsys):
    root = _policy_root(tmp_path)
    backup_root = tmp_path / "backup"
    _write(root / "_analysis" / "customer.dxf", "customer")
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps({"backup_then_delete": ["_analysis/customer.dxf"]}),
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--project-root",
            str(root),
            "--policy",
            str(policy_path),
            "--backup-root",
            str(backup_root),
        ]
    )

    assert exit_code == 0
    assert (root / "_analysis" / "customer.dxf").is_file()
    assert not backup_root.exists()
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is False
    assert payload["delete"][0]["action"] == "backup_then_delete"
