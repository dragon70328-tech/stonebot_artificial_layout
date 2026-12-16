"""Guided MCP workflow for lower-complexity model hosts."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.plugin_service import PluginJobService, StonebotProtocolError


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "dxf"
    / "雪花白洗手台（小利）1.8.dxf"
)


def _nesting() -> dict:
    return {
        "width_mm": 3200,
        "height_mm": 1600,
        "thickness_mm": 20,
        "process": "bridge",
        "kerf_mm": 5,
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
    assert "report" not in completed["artifacts"]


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
