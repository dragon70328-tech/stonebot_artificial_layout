"""Guided MCP workflow for lower-complexity model hosts."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from src.plugin_service import PluginJobService, StonebotProtocolError
from src.unified_job_store import UnifiedJobStore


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


def _nesting() -> dict:
    return {
        "width_mm": 3200,
        "height_mm": 1600,
        "thickness_mm": 20,
        "process": "bridge",
        "kerf_mm": 5,
        "rotation_degrees": [0, 90, 180, 270],
        "free_rotation": False,
        "oversize_width_mm": 0,
        "oversize_height_mm": 0,
        "usable_includes_oversize": False,
        "circular_saw_enabled": False,
        "profile": "min_sheets",
        "quick": True,
        "budget": 0,
    }


def test_start_job_and_automatic_gate_advance_complete_one_fixed_workflow(
    tmp_path,
):
    delivery = tmp_path / "selected-output"
    delivery.mkdir()
    service = PluginJobService(
        tmp_path / "data",
        directory_picker=lambda _title: str(delivery),
    )

    started = service.start_job(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "guided-smoke",
            "nesting": _nesting(),
        }
    )

    assert started["ok"] is True
    assert started["workflow"] == "audit_nest"
    assert started["stage"] == "audited"
    assert started["nesting_configured"] is True
    assert started["current_gate"] == "drawing"
    assert started["next_action"] == "stonebot_advance_until_gate"
    assert started["started_with"] == "stonebot_start_job"
    assert started["summary"]["counts"] == {
        "parts": 6,
        "holes": 4,
        "numbered_parts": 6,
        "audit_issues": 1,
        "audit_issue_severity": {"warning": 1},
    }
    job_id = started["job_id"]

    nested = service.advance_until_gate(
        {"job_id": job_id, "decision": "confirm"}
    )
    assert nested["stage"] == "nested_reported"
    assert nested["current_gate"] == "nesting"
    assert nested["next_action"] == "stonebot_advance_until_gate"
    assert nested["summary"]["nesting"]["total_parts"] == 6

    validated = service.advance_until_gate(
        {"job_id": job_id, "decision": "confirm"}
    )
    assert validated["stage"] == "postprocess_confirmed"
    assert validated["current_gate"] == "final"
    assert validated["next_action"] == "stonebot_choose_output_directory"
    assert validated["validation_errors"] == []

    picked = service.choose_output_directory({"purpose": "delivery"})
    assert picked["ok"] is True
    assert picked["output_directory"] == str(delivery)

    completed = service.advance_until_gate(
        {
            "job_id": job_id,
            "decision": "confirm",
            "output_directory": picked["output_directory"],
        }
    )
    assert completed["stage"] == "completed"
    assert completed["current_gate"] is None
    assert completed["next_action"] == "stonebot_job_status"
    assert Path(completed["artifacts"]["numbered_dxf"]).is_file()
    assert Path(completed["artifacts"]["nested_dxf"]).is_file()
    assert "material_summary" not in completed["artifacts"]
    assert "report" not in completed["artifacts"]
    assert sorted(path.suffix.casefold() for path in delivery.iterdir()) == [
        ".dxf",
        ".dxf",
    ]


def test_start_job_rejects_invalid_config_before_creating_job(tmp_path):
    service = PluginJobService(tmp_path / "data")
    invalid = {**_nesting(), "kerf_mm": 0}

    with pytest.raises(StonebotProtocolError) as exc:
        service.start_job(
            {"dxf_path": str(FIXTURE), "nesting": invalid}
        )
    assert exc.value.code == "BRIDGE_KERF_REQUIRED"
    assert list((tmp_path / "data" / "jobs").glob("*/manifest.json")) == []


def test_start_job_requires_complete_nesting_object(tmp_path):
    service = PluginJobService(tmp_path / "data")

    with pytest.raises(StonebotProtocolError) as missing:
        service.start_job({"dxf_path": str(FIXTURE)})
    assert missing.value.code == "NESTING_CONFIG_REQUIRED"

    with pytest.raises(StonebotProtocolError) as incomplete:
        service.start_job(
            {
                "dxf_path": str(FIXTURE),
                "nesting": {"width_mm": 3200, "height_mm": 1600},
            }
        )
    assert incomplete.value.code == "NESTING_CONFIG_INCOMPLETE"
    assert incomplete.value.details["missing"] == ["process"]
    assert list((tmp_path / "data" / "jobs").glob("*/manifest.json")) == []

    incomplete_r1 = _nesting()
    incomplete_r1.pop("thickness_mm")
    with pytest.raises(StonebotProtocolError) as r1_exc:
        service.start_job(
            {
                "dxf_path": str(FIXTURE),
                "nesting": incomplete_r1,
            }
        )
    assert r1_exc.value.code == "NESTING_CONFIG_INCOMPLETE"
    assert r1_exc.value.details["missing"] == ["thickness_mm"]
    assert list((tmp_path / "data" / "jobs").glob("*/manifest.json")) == []


def test_guided_gate_rejects_explicit_mismatch_without_advancing(tmp_path):
    service = PluginJobService(tmp_path / "data")
    started = service.start_job(
        {"dxf_path": str(FIXTURE), "nesting": _nesting()}
    )
    job_id = started["job_id"]

    with pytest.raises(StonebotProtocolError) as mismatch:
        service.advance_until_gate(
            {
                "job_id": job_id,
                "gate": "nesting",
                "decision": "confirm",
            }
        )
    assert mismatch.value.code == "GATE_STAGE_MISMATCH"
    assert mismatch.value.details == {
        "stage": "audited",
        "expected_gate": "drawing",
        "provided_gate": "nesting",
    }
    assert service.job_status({"job_id": job_id})["stage"] == "audited"


def test_job_status_after_restart_keeps_current_gate_metadata(tmp_path):
    service = PluginJobService(tmp_path / "data")
    started = service.start_job(
        {"dxf_path": str(FIXTURE), "nesting": _nesting()}
    )

    restarted = PluginJobService(tmp_path / "data")
    status = restarted.job_status({"job_id": started["job_id"]})

    assert status["stage"] == "audited"
    assert status["workflow"] == "audit_nest"
    assert status["current_gate"] == "drawing"
    assert status["next_action"] == "stonebot_advance_until_gate"


def test_legacy_analyze_job_points_to_configuration_before_gate(tmp_path):
    service = PluginJobService(tmp_path / "data")
    analyzed = service.analyze_drawing({"dxf_path": str(FIXTURE)})

    assert analyzed["current_gate"] == "drawing"
    assert analyzed["next_action"] == "stonebot_configure_nesting"
    assert analyzed["nesting_configured"] is False


def test_generate_numbered_dxf_uses_picker_without_nesting_parameters(
    tmp_path,
):
    selected = tmp_path / "manual-selection"
    selected.mkdir()
    titles = []
    source_digest = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    store = UnifiedJobStore(tmp_path / "jobs.sqlite3")
    service = PluginJobService(
        tmp_path / "data",
        directory_picker=lambda title: titles.append(title) or str(selected),
        unified_job_store=store,
    )

    result = service.generate_numbered_dxf(
        {"dxf_path": str(FIXTURE)}
    )

    assert result["ok"] is True
    assert result["workflow"] == "numbered_dxf"
    assert result["delivery_status"] == "saved"
    assert result["saved"] is True
    assert result["canceled"] is False
    assert result["completed"] is True
    assert result["confirmation_required"] is False
    assert result["nesting_configured"] is False
    assert result["nesting_required"] is False
    assert result["picker_used"] is True
    assert result["next_actions"] == []
    assert result["summary"]["counts"]["parts"] == 6
    assert result["summary"]["counts"]["holes"] == 4
    assert result["summary"]["counts"]["numbered_parts"] == 6
    assert result["numbering"] == {
        "mode": "original_panel_labels",
        "total_parts": 6,
        "numbered_parts": 6,
    }
    artifact = Path(result["artifacts"]["numbered_dxf"])
    assert artifact.is_file()
    assert artifact.parent == selected.resolve()
    assert artifact.name.endswith("_numbered_原位.dxf")
    assert "nested_dxf" not in result["artifacts"]
    assert result["sha256"] == hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    assert result["source_sha256"] == source_digest
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == source_digest
    assert titles == ["选择 StoneBot 原位编号 DXF 的保存文件夹"]
    import ezdxf

    written = ezdxf.readfile(artifact)
    entity_layers = {
        entity.dxf.layer for entity in written.modelspace()
    }
    assert entity_layers == {"OUTER", "HOLES", "NUMBERS"}
    assert {"MATERIALS", "DIMENSIONS", "CHECK_CLOSURE"}.isdisjoint(
        {layer.dxf.name for layer in written.layers}
    )

    runtime, manifest = service._runtime_and_manifest(result["job_id"])
    assert runtime.context.result is None
    assert runtime.context.nested_dxf_path is None
    assert manifest["nesting_configured"] is False
    assert manifest["workflow"] == "numbered_dxf"
    assert manifest["completed"] is True
    assert manifest["numbered_delivery"]["artifact"] == str(artifact)
    assert manifest["numbered_delivery"]["picker_used"] is True
    assert manifest["numbered_delivery"]["output_sha256"] == result["sha256"]

    status = service.job_status({"job_id": result["job_id"]})
    assert status["workflow"] == "numbered_dxf"
    assert status["completed"] is True
    assert status["confirmation_required"] is False
    assert status["current_gate"] is None
    assert status["next_actions"] == []
    assert status["artifacts"]["numbered_dxf"] == str(artifact)

    restored = PluginJobService(tmp_path / "data").job_status(
        {"job_id": result["job_id"]}
    )
    assert restored["workflow"] == "numbered_dxf"
    assert restored["completed"] is True
    assert restored["confirmation_required"] is False
    assert restored["current_gate"] is None
    assert restored["next_action"] == "stonebot_job_status"
    assert restored["next_actions"] == []
    assert restored["artifacts"]["numbered_dxf"] == str(artifact)

    stored = store.get(result["job_id"])
    assert stored is not None
    assert stored["completed"] is True
    assert stored["confirmation_required"] is False


def test_generate_numbered_dxf_adds_annotations_only_when_requested(
    tmp_path,
):
    selected = tmp_path / "annotated-selection"
    selected.mkdir()
    service = PluginJobService(tmp_path / "annotated-data")

    result = service.generate_numbered_dxf(
        {
            "dxf_path": str(FIXTURE),
            "output_directory": str(selected),
            "numbered_dxf_options": {
                "include_dimensions": True,
                "include_materials": True,
                "include_closure_checks": True,
                "preserve_original_labels": True,
            },
        }
    )

    assert result["ok"] is True
    import ezdxf

    written = ezdxf.readfile(result["artifacts"]["numbered_dxf"])
    entity_layers = {
        entity.dxf.layer for entity in written.modelspace()
    }
    assert {"OUTER", "HOLES", "NUMBERS", "DIMENSIONS"} <= (
        entity_layers
    )
    assert "MATERIALS" not in entity_layers
    assert "CHECK_CLOSURE" in {layer.dxf.name for layer in written.layers}


def test_generate_numbered_dxf_cancel_and_collision_are_structured(
    tmp_path,
):
    cancelled = PluginJobService(
        tmp_path / "cancel-data",
        directory_picker=lambda _title: None,
    )
    result = cancelled.generate_numbered_dxf(
        {"dxf_path": str(FIXTURE)}
    )
    assert result["delivery_status"] == "cancelled"
    assert result["saved"] is False
    assert result["canceled"] is True
    assert result["completed"] is False
    assert result["confirmation_required"] is False
    assert result["numbered_dxf_ready"] is True
    assert result["artifacts"] == {}

    selected = tmp_path / "explicit"
    selected.mkdir()
    service = PluginJobService(
        tmp_path / "save-data",
        directory_picker=lambda _title: (_ for _ in ()).throw(
            AssertionError("picker must be skipped")
        ),
    )
    saved = service.generate_numbered_dxf(
        {
            "dxf_path": str(FIXTURE),
            "output_directory": str(selected),
        }
    )
    assert saved["saved"] is True
    assert saved["picker_used"] is False
    assert Path(saved["artifact"]).is_file()

    with pytest.raises(StonebotProtocolError) as collision:
        service.generate_numbered_dxf(
            {
                "dxf_path": str(FIXTURE),
                "output_directory": str(selected),
            }
        )
    assert collision.value.code == "OUTPUT_FILE_EXISTS"
    assert collision.value.details["file_name"].endswith(
        "_numbered_原位.dxf"
    )
