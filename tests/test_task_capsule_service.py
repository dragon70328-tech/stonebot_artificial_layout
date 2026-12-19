"""End-to-end portable job transfer through PluginJobService."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from src.plugin_service import PluginJobService


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "dxf"
    / "雪花白洗手台（小利）1.8.dxf"
)


def _fixtures_required() -> bool:
    return str(os.environ.get("STONEBOT_REQUIRE_FIXTURES") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


if not FIXTURE.exists() and not _fixtures_required():
    pytest.skip(
        "缺少私有测试夹具 雪花白洗手台（小利）1.8.dxf；"
        "设置 STONEBOT_REQUIRE_FIXTURES=1 可强制门禁",
        allow_module_level=True,
    )


def test_export_and_import_resumes_same_job_stage(tmp_path):
    source_service = PluginJobService(tmp_path / "source-runtime")
    analyzed = source_service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "portable-job",
        }
    )
    job_id = analyzed["job_id"]
    capsule = tmp_path / "portable-job.capsule"

    exported = source_service.export_task_capsule(
        {
            "job_id": job_id,
            "destination": str(capsule),
        }
    )

    assert capsule.is_file()
    assert exported["stage"] == "audited"
    assert exported["file_count"] >= 3
    assert exported["capsule_digest"]

    target_service = PluginJobService(tmp_path / "target-runtime")
    imported = target_service.import_task_capsule(
        {"capsule_path": str(capsule)}
    )

    assert imported["job_id"] == job_id
    assert imported["stage"] == "audited"
    assert imported["summary"]["counts"]["parts"] == 6
    assert imported["summary"]["counts"]["holes"] == 4
    runtime, manifest = target_service._runtime_and_manifest(job_id)
    assert runtime.session.session_id == job_id
    assert runtime.context.dxf_path == str(
        Path(manifest["dxf_path"]).resolve()
    )
    assert Path(manifest["dxf_path"]).is_file()
    assert Path(runtime.context.numbered_dxf_path).is_file()
    assert Path(manifest["output_dir"]).is_dir()
    assert imported["imported_artifact_lineage"]["ok"] is True
    assert runtime.session.artifacts["numbered_dxf"]["path"].startswith(
        str(tmp_path / "target-runtime")
    )
    assert all(
        Path(record["path"]).is_file()
        for record in runtime.session.artifact_lineage
    )
    assert str(tmp_path / "source-runtime") not in json.dumps(
        runtime.session.artifact_lineage,
        ensure_ascii=False,
    )

    restarted = PluginJobService(tmp_path / "target-runtime")
    status = restarted.job_status({"job_id": job_id})
    assert status["stage"] == "audited"
    assert status["summary"]["counts"]["parts"] == 6


def test_capsule_round_trip_preserves_nested_lineage_in_new_installation(
    tmp_path,
):
    source_service = PluginJobService(tmp_path / "nested-source")
    analyzed = source_service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "nested-portable",
        }
    )
    job_id = analyzed["job_id"]
    source_service.configure_nesting(
        {
            "job_id": job_id,
            "width_mm": 3200,
            "height_mm": 1600,
            "thickness_mm": 20,
            "process": "bridge",
            "kerf_mm": 3,
            "rotation_degrees": [0, 90, 180, 270],
            "free_rotation": False,
            "oversize_width_mm": 0,
            "oversize_height_mm": 0,
            "usable_includes_oversize": False,
            "circular_saw_enabled": False,
            "profile": "min_sheets",
            "quick": True,
        }
    )
    source_service.confirm_drawing(
        {"job_id": job_id, "decision": "confirm"}
    )
    capsule = tmp_path / "nested.capsule"
    source_service.export_task_capsule(
        {
            "job_id": job_id,
            "destination": str(capsule),
        }
    )

    target_service = PluginJobService(tmp_path / "nested-target")
    imported = target_service.import_task_capsule(
        {"capsule_path": str(capsule)}
    )

    assert imported["stage"] == "nested_reported"
    assert imported["imported_artifact_lineage"]["ok"] is True
    runtime, _manifest = target_service._runtime_and_manifest(job_id)
    assert all(
        Path(record["path"]).is_file()
        for record in runtime.session.artifact_lineage
    )
    logical_keys = {
        str((record.get("metadata") or {}).get("logical_key") or "")
        for record in runtime.session.artifact_lineage
    }
    assert {"source_dxf", "numbered_dxf", "confirmed_drawing"} <= logical_keys
    assert any(key.startswith("nesting_revision:") for key in logical_keys)
    assert runtime.validate_artifact_lineage()["ok"] is True
    assert all(
        Path(path).is_file()
        for path in runtime.context.nesting_revision_paths.values()
    )
