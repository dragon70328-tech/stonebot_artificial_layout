from __future__ import annotations

from pathlib import Path
import json
import os
from xml.etree import ElementTree
from zipfile import ZipFile

from PIL import Image
import pytest

from src.drawing_profile import analyze_drawing
from src.plugin_service import PluginJobService, StonebotProtocolError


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


def _bridge_config(job_id: str | None = None, **overrides) -> dict:
    config = {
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
    }
    if job_id is not None:
        config["job_id"] = job_id
    config.update(overrides)
    return config


def test_plugin_service_preserves_label_ownership_from_drawing(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "label-ownership",
        }
    )
    targets = service.list_correction_targets(
        {
            "job_id": analyzed["job_id"],
            "include_unrecognized": False,
        }
    )

    numbers_by_target = {
        item["target_id"].rsplit(":", 1)[-1]: item["number"]
        for item in targets["items"]
    }
    assert numbers_by_target == {
        "p0": "XST-4",
        "p1": "XST-1",
        "p2": "XST-2",
        "p3": "XST-3",
        "p4": "XST-5",
        "p5": "XST-6",
    }


def test_plugin_service_persists_circular_saw_policy(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "saw-policy",
        }
    )
    service.configure_nesting(
        _bridge_config(
            analyzed["job_id"],
            circular_saw_enabled=True,
            circular_saw_diameter_mm=350,
            saw_plunge_extra_mm=2,
            saw_safety_margin_mm=0,
        )
    )

    runtime, _manifest = service._runtime_and_manifest(analyzed["job_id"])
    saw = runtime.context.process_policy.circular_saw
    clearance = saw.clearance_for_thickness(20)

    assert clearance.plunge_depth_mm == 22
    assert round(clearance.clearance_mm, 3) == 84.947


def test_configure_nesting_requires_explicit_bridge_saw_decision(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {"dxf_path": str(FIXTURE), "project_id": "saw-decision-required"}
    )
    config = _bridge_config(analyzed["job_id"])
    config.pop("circular_saw_enabled")

    with pytest.raises(StonebotProtocolError) as exc:
        service.configure_nesting(config)

    assert exc.value.code == "SAW_DECISION_REQUIRED"
    assert exc.value.details["missing"] == ["circular_saw_enabled"]
    assert service.job_status(
        {"job_id": analyzed["job_id"]}
    )["nesting_configured"] is False


def test_configure_nesting_enabled_saw_requires_all_parameters(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {"dxf_path": str(FIXTURE), "project_id": "saw-params-required"}
    )

    with pytest.raises(StonebotProtocolError) as exc:
        service.configure_nesting(
            _bridge_config(
                analyzed["job_id"],
                circular_saw_enabled=True,
                circular_saw_diameter_mm=350,
            )
        )

    assert exc.value.code == "SAW_PARAMETERS_REQUIRED"
    assert exc.value.details["missing"] == [
        "saw_plunge_extra_mm",
        "saw_safety_margin_mm",
    ]


def test_configure_nesting_waterjet_accepts_explicit_zero_kerf(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {"dxf_path": str(FIXTURE), "project_id": "waterjet-zero-kerf"}
    )

    configured = service.configure_nesting(
        _bridge_config(
            analyzed["job_id"],
            process="waterjet",
            kerf_mm=0,
            profile="waterjet",
        )
    )

    assert configured["nesting_configured"] is True
    assert configured["summary"]["process"] == "waterjet"


def test_plugin_service_runs_drawing_to_final_artifacts(tmp_path):
    service = PluginJobService(tmp_path)

    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "plugin-smoke",
        }
    )

    assert analyzed["ok"] is True
    assert analyzed["stage"] == "audited"
    assert analyzed["confirmation_required"] is True
    assert analyzed["nesting_configured"] is False
    assert analyzed["summary"]["counts"]["parts"] == 6
    assert analyzed["summary"]["counts"]["holes"] == 4
    assert analyzed["artifacts"] == {}
    job_id = analyzed["job_id"]

    configured = service.configure_nesting(_bridge_config(job_id))
    assert configured["nesting_configured"] is True
    assert configured["summary"]["process"] == "bridge"

    nested = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "drawing",
            "decision": "confirm",
        }
    )
    assert nested["stage"] == "nested_reported"
    assert nested["summary"]["nesting"]["total_parts"] == 6

    validated = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "nesting",
            "decision": "confirm",
        }
    )
    assert validated["stage"] == "postprocess_confirmed"
    assert validated["validation_errors"] == []
    assert validated["artifacts"] == {}

    try:
        service.advance_until_gate(
            {
                "job_id": job_id,
                "gate": "final",
                "decision": "confirm",
            }
        )
    except StonebotProtocolError as exc:
        assert exc.code == "OUTPUT_DIRECTORY_REQUIRED"
    else:
        raise AssertionError("finalization must require a save folder")

    delivery_dir = tmp_path / "delivery"
    delivery_dir.mkdir()
    completed = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "final",
            "decision": "confirm",
            "output_directory": str(delivery_dir),
        }
    )
    assert completed["stage"] == "completed"
    assert completed["completed"] is True
    assert Path(completed["artifacts"]["nested_dxf"]).exists()
    assert Path(completed["artifacts"]["numbered_dxf"]).exists()
    assert "material_summary" not in completed["artifacts"]
    assert "report" not in completed["artifacts"]
    assert completed["delivery"]["material_summary_requested"] is False
    assert completed["delivery"]["material_summary_included"] is False
    assert sorted(
        path.suffix.casefold()
        for path in delivery_dir.iterdir()
    ) == [".dxf", ".dxf"]

    runtime, manifest = service._runtime_and_manifest(job_id)
    assert manifest["delivery"]["material_summary_requested"] is False
    assert manifest["delivery"]["material_summary_included"] is False
    lineage = runtime.validate_artifact_lineage()
    assert lineage["ok"] is True, lineage["errors"]
    keys = {
        str((record.get("metadata") or {}).get("logical_key") or "")
        for record in runtime.session.artifact_lineage
    }
    assert {
        "source_dxf",
        "numbered_dxf",
        "confirmed_drawing",
        "nested_dxf",
    } <= keys
    assert any(key.startswith("nesting_revision:") for key in keys)

    word_dir = tmp_path / "word"
    word_dir.mkdir()
    reported = service.export_word_report(
        {
            "job_id": job_id,
            "output_directory": str(word_dir),
        }
    )
    word_path = Path(reported["word_report"])
    assert word_path.exists()
    with ZipFile(word_path) as archive:
        names = set(archive.namelist())
        for name in names:
            if name.endswith(".xml"):
                ElementTree.fromstring(archive.read(name))
    assert "word/document.xml" in names
    assert "word/styles.xml" in names

    listed = service.list_jobs({})
    assert listed["total"] == 1
    assert listed["jobs"][0]["job_id"] == job_id
    assert listed["jobs"][0]["stage"] == "completed"


def test_plugin_service_generates_reusable_artificial_stone_textures(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "texture-smoke",
        }
    )
    job_id = analyzed["job_id"]
    service.configure_nesting(_bridge_config(job_id))
    service.confirm_drawing({"job_id": job_id, "decision": "confirm"})
    service.confirm_nesting({"job_id": job_id, "decision": "confirm"})
    delivery_dir = tmp_path / "delivery-texture"
    delivery_dir.mkdir()
    service.finalize_job(
        {
            "job_id": job_id,
            "decision": "confirm",
            "output_directory": str(delivery_dir),
        }
    )

    pattern_image = tmp_path / "pattern.png"
    Image.new("RGB", (320, 160), (170, 150, 130)).save(pattern_image)
    pattern_manifest = tmp_path / "patterns.json"
    pattern_manifest.write_text(
        json.dumps(
            {
                "patterns": [
                    {
                        "pattern_id": "plain",
                        "materials": ["*"],
                        "image_path": "pattern.png",
                        "usable_width_mm": 3200,
                        "usable_height_mm": 1600,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    texture_dir = tmp_path / "texture-output"
    texture_dir.mkdir()

    textured = service.generate_textured_drawing(
        {
            "job_id": job_id,
            "pattern_manifest_path": str(pattern_manifest),
            "output_directory": str(texture_dir),
            "archive": True,
        }
    )

    assert textured["stage"] == "completed"
    assert (
        "stonebot_generate_textured_drawing"
        in textured["next_actions"]
    )
    package = textured["texture_package"]
    assert package["texture_count"] == 6
    assert Path(package["textured_dxf"]).is_file()
    assert Path(package["manifest"]).is_file()
    assert Path(package["archive"]).is_file()
    assert len(list((texture_dir / "textures").glob("*.png"))) == 6
    status = service.job_status({"job_id": job_id})
    assert Path(status["artifacts"]["textured_dxf"]).is_file()
    assert Path(status["artifacts"]["texture_manifest"]).is_file()
    assert Path(status["artifacts"]["texture_archive"]).is_file()


def test_choose_output_directory_returns_native_picker_result(tmp_path):
    selected = tmp_path / "selected"
    selected.mkdir()
    captured = []

    def picker(title):
        captured.append(title)
        return str(selected)

    service = PluginJobService(tmp_path, directory_picker=picker)
    result = service.choose_output_directory({"purpose": "delivery"})

    assert result["ok"] is True
    assert result["canceled"] is False
    assert result["output_directory"] == str(selected)
    assert "保存文件夹" in captured[0]


def test_plugin_service_requires_nesting_configuration_before_drawing_gate(
    tmp_path,
):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing({"dxf_path": str(FIXTURE)})

    try:
        service.confirm_drawing(
            {
                "job_id": analyzed["job_id"],
                "decision": "confirm",
            }
        )
    except StonebotProtocolError as exc:
        assert exc.code == "NESTING_NOT_CONFIGURED"
    else:
        raise AssertionError("confirmation should require nesting parameters")


def test_plugin_service_rejects_bridge_without_kerf(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing({"dxf_path": str(FIXTURE)})

    try:
        service.configure_nesting(
            _bridge_config(analyzed["job_id"], kerf_mm=0)
        )
    except StonebotProtocolError as exc:
        assert exc.code == "BRIDGE_KERF_REQUIRED"
    else:
        raise AssertionError("bridge configuration without kerf must fail")


def test_rename_panels_uses_stable_target_ids(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing({"dxf_path": str(FIXTURE)})
    targets = service.list_correction_targets(
        {
            "job_id": analyzed["job_id"],
            "limit": 10,
        }
    )
    first = targets["items"][0]

    corrected = service.rename_panels(
        {
            "job_id": analyzed["job_id"],
            "instruction": "将第一件改为 XST-99",
            "renames": [
                {
                    "target_id": first["target_id"],
                    "new_number": "XST-99",
                }
            ],
        }
    )
    refreshed = service.list_correction_targets(
        {"job_id": analyzed["job_id"], "limit": 10}
    )

    assert corrected["summary"]["correction_revision"] == 1
    assert any(item.get("number") == "XST-99" for item in refreshed["items"])


def test_plugin_status_remains_readable_after_service_restart(tmp_path):
    first = PluginJobService(tmp_path)
    analyzed = first.analyze_drawing({"dxf_path": str(FIXTURE)})

    second = PluginJobService(tmp_path)
    status = second.job_status({"job_id": analyzed["job_id"]})

    assert status["stage"] == "audited"
    assert status["context_available"] is True
    assert status["summary"]["counts"]["parts"] == 6


def test_plugin_resumes_all_gates_after_process_restart(tmp_path):
    first = PluginJobService(tmp_path)
    analyzed = first.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "restart-resume",
        }
    )
    job_id = analyzed["job_id"]
    first.configure_nesting(_bridge_config(job_id))

    second = PluginJobService(tmp_path)
    nested = second.confirm_drawing(
        {"job_id": job_id, "decision": "confirm"}
    )
    assert nested["stage"] == "nested_reported"
    assert nested["summary"]["nesting"]["total_parts"] == 6

    third = PluginJobService(tmp_path)
    validated = third.confirm_nesting(
        {"job_id": job_id, "decision": "confirm"}
    )
    assert validated["stage"] == "postprocess_confirmed"
    assert validated["validation_errors"] == []

    fourth = PluginJobService(tmp_path)
    delivery_dir = tmp_path / "restart-delivery"
    delivery_dir.mkdir()
    completed = fourth.finalize_job(
        {
            "job_id": job_id,
            "decision": "confirm",
            "output_directory": str(delivery_dir),
        }
    )
    assert completed["stage"] == "completed"
    assert Path(completed["artifacts"]["nested_dxf"]).exists()
    assert "report" not in completed["artifacts"]


def test_plugin_uses_project_profile_override_for_new_jobs(tmp_path):
    profile = json.loads(
        (
            Path(__file__).parents[1]
            / "drawing_profiles"
            / "snow_white_basin.json"
        ).read_text(encoding="utf-8")
    )
    fingerprint = analyze_drawing(FIXTURE)
    fingerprint.pop("path", None)
    override_dir = (
        tmp_path
        / "tenants"
        / "default"
        / "adaptive-project"
        / "profile_overrides"
    )
    override_dir.mkdir(parents=True)
    (override_dir / "profilepatch-active.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "base_profile_name": profile["name"],
                "patch_id": "profilepatch-active",
                "profile": profile,
                "fingerprint": fingerprint,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "adaptive-project",
        }
    )

    assert (
        analyzed["summary"]["drawing_profile_source"]
        == "project_override:profilepatch-active"
    )


def test_plugin_service_accepts_profile_patch_and_reuses_override(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "adaptive-service",
        }
    )
    base = json.loads(
        (
            Path(__file__).parents[1]
            / "drawing_profiles"
            / "snow_white_basin.json"
        ).read_text(encoding="utf-8")
    )
    patch_id = "profilepatch-service"
    patch_path = (
        tmp_path
        / "profile_learning"
        / "default"
        / "adaptive-service"
        / "patches"
        / f"{patch_id}.json"
    )
    patch_path.parent.mkdir(parents=True)
    patch_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "patch_id": patch_id,
                "status": "candidate",
                "tenant_id": "default",
                "project_id": "adaptive-service",
                "base_profile_name": "snow_white_basin",
                "changes": [
                    {
                        "target": "small_area_threshold",
                        "before": base.get("small_area_threshold", 0),
                        "after": 0.1,
                        "evidence_count": 6,
                    }
                ],
                "evidence": {
                    "job_id": analyzed["job_id"],
                    "target_counts": {
                        "panels": 6,
                        "holes": 4,
                        "numbers": 6,
                    },
                },
                "validation": None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    accepted = service.accept_profile_patch({"patch_id": patch_id})
    reused = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "adaptive-service",
        }
    )

    assert accepted["patch"]["status"] == "active"
    assert (
        reused["summary"]["drawing_profile_source"]
        == f"project_override:{patch_id}"
    )


def _drive_to_postprocess_confirmed(service: PluginJobService) -> str:
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "plugin-rollback",
        }
    )
    job_id = analyzed["job_id"]
    service.configure_nesting(_bridge_config(job_id))
    nested = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "drawing",
            "decision": "confirm",
        }
    )
    assert nested["stage"] == "nested_reported"
    validated = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "nesting",
            "decision": "confirm",
        }
    )
    assert validated["stage"] == "postprocess_confirmed"
    return job_id


def test_finalize_attaches_material_summary_only_when_user_selects_it(
    tmp_path,
):
    service = PluginJobService(tmp_path / "summary-data")
    job_id = _drive_to_postprocess_confirmed(service)
    delivery_dir = tmp_path / "summary-delivery"
    delivery_dir.mkdir()
    summary_name = f"{FIXTURE.stem}_材料统计.xlsx"
    collision = delivery_dir / summary_name
    collision.write_bytes(b"existing-user-file")

    with pytest.raises(StonebotProtocolError) as exc:
        service.finalize_job(
            {
                "job_id": job_id,
                "decision": "confirm",
                "output_directory": str(delivery_dir),
                "include_material_summary": True,
            }
        )
    assert exc.value.code == "OUTPUT_DIRECTORY_INVALID"
    assert list(delivery_dir.iterdir()) == [collision]
    assert collision.read_bytes() == b"existing-user-file"
    collision.unlink()

    completed = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "final",
            "decision": "confirm",
            "output_directory": str(delivery_dir),
            "include_material_summary": True,
        }
    )

    assert completed["stage"] == "completed"
    summary_path = Path(completed["artifacts"]["material_summary"])
    assert summary_path.is_file()
    assert summary_path.suffix.casefold() == ".xlsx"
    assert completed["delivery"]["material_summary_requested"] is True
    assert completed["delivery"]["material_summary_included"] is True
    assert sorted(
        path.suffix.casefold()
        for path in delivery_dir.iterdir()
    ) == [".dxf", ".dxf", ".xlsx"]

    _runtime, manifest = service._runtime_and_manifest(job_id)
    assert manifest["delivery"]["material_summary_requested"] is True
    assert manifest["delivery"]["material_summary_included"] is True
    assert manifest["delivery"]["file_names"] == [
        Path(completed["artifacts"]["numbered_dxf"]).name,
        Path(completed["artifacts"]["nested_dxf"]).name,
        summary_path.name,
    ]


def test_finalize_rejects_non_boolean_material_summary_choice(tmp_path):
    service = PluginJobService(tmp_path / "invalid-choice-data")
    delivery_dir = tmp_path / "invalid-choice-delivery"
    delivery_dir.mkdir()

    with pytest.raises(StonebotProtocolError) as exc:
        service.finalize_job(
            {
                "job_id": "unused-job",
                "decision": "confirm",
                "output_directory": str(delivery_dir),
                "include_material_summary": "true",
            }
        )

    assert exc.value.code == "INVALID_ARGUMENTS"
    assert list(delivery_dir.iterdir()) == []


def test_plugin_service_rollback_nesting_restores_validated_revision(
    tmp_path,
):
    service = PluginJobService(tmp_path)
    job_id = _drive_to_postprocess_confirmed(service)

    state = service.job_status({"job_id": job_id})
    revisions = state["summary"]["nesting_revisions"]
    assert revisions["count"] == 1
    revision_id = revisions["active"]
    assert revision_id

    rolled_back = service.rollback_nesting(
        {
            "job_id": job_id,
            "revision_id": revision_id,
        }
    )

    # 后处理确认之后回滚：阶段退回到 nested_reported，等用户再次确认。
    assert rolled_back["stage"] == "nested_reported"
    outcome = rolled_back["rollback"]
    assert outcome["revision_id"] == revision_id
    # 该版本通过后处理校验过，回滚后可直接交付，无需重新后处理。
    assert outcome["requires_postprocess"] is False
    assert outcome["validation_errors"] == 0
    assert rolled_back["summary"]["nesting_revisions"]["active"] == (
        revision_id
    )
    history = outcome["history"]
    assert [item["revision_id"] for item in history] == [revision_id]
    assert history[0]["active"] is True


def test_plugin_service_rollback_nesting_rejects_unknown_revision(
    tmp_path,
):
    service = PluginJobService(tmp_path)
    job_id = _drive_to_postprocess_confirmed(service)

    try:
        service.rollback_nesting(
            {
                "job_id": job_id,
                "revision_id": "nr-does-not-exist",
            }
        )
    except StonebotProtocolError as exc:
        assert exc.code == "ROLLBACK_FAILED"
    else:
        raise AssertionError("unknown revision must be rejected")

    try:
        service.rollback_nesting({"job_id": job_id, "revision_id": " "})
    except StonebotProtocolError as exc:
        assert exc.code == "REVISION_ID_REQUIRED"
    else:
        raise AssertionError("blank revision_id must be rejected")


def test_plugin_service_rollback_nesting_rejects_wrong_stage(tmp_path):
    service = PluginJobService(tmp_path)
    analyzed = service.analyze_drawing({"dxf_path": str(FIXTURE)})

    try:
        service.rollback_nesting(
            {
                "job_id": analyzed["job_id"],
                "revision_id": "nr-anything",
            }
        )
    except StonebotProtocolError as exc:
        assert exc.code == "INVALID_JOB_STAGE"
    else:
        raise AssertionError("rollback before nesting must be rejected")


def _flat_sheet_config(job_id: str, **overrides) -> dict:
    """3200x1600 桥切基准配置，可按需覆盖任意参数。"""
    return _bridge_config(job_id, **overrides)


def _drive_to_nested_reported(service: PluginJobService) -> tuple[str, dict]:
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(FIXTURE),
            "project_id": "plugin-renest",
        }
    )
    job_id = analyzed["job_id"]
    service.configure_nesting(_flat_sheet_config(job_id))
    nested = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "drawing",
            "decision": "confirm",
        }
    )
    assert nested["stage"] == "nested_reported"
    return job_id, nested


def test_configure_nesting_after_nesting_renests_same_drawing(tmp_path):
    """已排板后改条件：同一确认图纸重排，旧版本保留可回滚。"""
    service = PluginJobService(tmp_path)
    job_id, first = _drive_to_nested_reported(service)
    first_revision = first["summary"]["nesting_revisions"]["active"]
    assert first["summary"]["counts"]["parts"] == 6

    second = service.configure_nesting(
        _flat_sheet_config(
            job_id,
            width_mm=1600,
            height_mm=900,
            rotation_degrees=[0],
        )
    )

    assert second["stage"] == "nested_reported"
    assert second["renested"] is True
    assert second["previous_stage"] == "nested_reported"
    revisions = second["summary"]["nesting_revisions"]
    assert revisions["count"] == 2
    assert second["new_revision"] != first_revision
    assert revisions["active"] == second["new_revision"]
    # 旧版本仍在历史里，可直接回滚
    history_ids = [item["revision_id"] for item in revisions["items"]]
    assert first_revision in history_ids
    assert second["summary"]["sheet"]["nominal_width_mm"] == 1600
    # 图件数量不变：重排只换布局，不重新读图
    assert second["summary"]["counts"]["parts"] == 6


def test_renest_failure_keeps_previous_layout_usable(tmp_path):
    """新尺寸放不下时：明确报错，会话与旧布局原样可用。"""
    service = PluginJobService(tmp_path)
    job_id, first = _drive_to_nested_reported(service)
    first_revision = first["summary"]["nesting_revisions"]["active"]

    try:
        service.configure_nesting(
            _flat_sheet_config(job_id, width_mm=700, height_mm=600)
        )
    except StonebotProtocolError as exc:
        assert exc.code == "RENEST_FAILED"
        assert "无法放入" in exc.message
    else:
        raise AssertionError("oversized part must fail re-nesting")

    restored = service.job_status({"job_id": job_id})
    assert restored["stage"] == "nested_reported"
    revisions = restored["summary"]["nesting_revisions"]
    assert revisions["count"] == 1
    assert revisions["active"] == first_revision
    # 旧配置被恢复，大板尺寸回到 3200x1600
    assert restored["summary"]["sheet"]["nominal_width_mm"] == 3200
    # 旧布局仍可正常后处理与出图
    validated = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "nesting",
            "decision": "confirm",
        }
    )
    assert validated["stage"] == "postprocess_confirmed"
    assert validated["validation_errors"] == []


def test_renest_can_count_oversize_as_usable_area(tmp_path):
    """让尺参与规划：可利用宽度 810 才能放下 800 宽的台面。"""
    service = PluginJobService(tmp_path)
    job_id, _first = _drive_to_nested_reported(service)

    try:
        # 790 宽放不下 800 宽台面：只报标称尺寸时重排必须失败
        service.configure_nesting(
            _flat_sheet_config(
                job_id,
                width_mm=790,
                height_mm=600,
                rotation_degrees=[0],
            )
        )
    except StonebotProtocolError as exc:
        assert exc.code == "RENEST_FAILED"
    else:
        raise AssertionError("nominal width only must not fit an 800mm part")

    with_oversize = service.configure_nesting(
        _flat_sheet_config(
            job_id,
            width_mm=790,
            height_mm=600,
            oversize_width_mm=20,
            usable_includes_oversize=True,
            rotation_degrees=[0],
        )
    )
    sheet = with_oversize["summary"]["sheet"]
    assert sheet["nominal_width_mm"] == 790
    assert sheet["usable_width_mm"] == 810
    assert sheet["effective_width_mm"] == 810
    assert sheet["usable_includes_oversize"] is True
    assert sheet["declared_oversize_added_width_mm"] == 20
    assert with_oversize["renested"] is True
    assert with_oversize["summary"]["nesting"]["total_parts"] == 6


def test_renest_after_postprocess_confirmed_returns_to_nesting_gate(
    tmp_path,
):
    """后处理确认后改条件：退回排板报告门，旧版本仍可回滚。"""
    service = PluginJobService(tmp_path)
    job_id = _drive_to_postprocess_confirmed(service)
    before = service.job_status({"job_id": job_id})
    first_revision = before["summary"]["nesting_revisions"]["active"]

    state = service.configure_nesting(
        _flat_sheet_config(
            job_id,
            width_mm=1600,
            height_mm=900,
            rotation_degrees=[0],
        )
    )

    assert state["stage"] == "nested_reported"
    assert state["renested"] is True
    assert state["previous_stage"] == "postprocess_confirmed"
    revisions = state["summary"]["nesting_revisions"]
    assert revisions["count"] == 2
    history_ids = [item["revision_id"] for item in revisions["items"]]
    assert first_revision in history_ids

    # 回滚到旧版本后仍可继续确认并进入后处理阶段
    rolled = service.rollback_nesting(
        {"job_id": job_id, "revision_id": first_revision}
    )
    assert rolled["stage"] == "nested_reported"
    confirmed = service.advance_until_gate(
        {"job_id": job_id, "gate": "nesting", "decision": "confirm"}
    )
    assert confirmed["stage"] == "postprocess_confirmed"


def test_confirm_after_rollback_uses_current_stage(tmp_path):
    """回滚会改变阶段，确认门必须按新阶段生成计划。"""
    service = PluginJobService(tmp_path)
    job_id = _drive_to_postprocess_confirmed(service)
    revision_id = service.job_status({"job_id": job_id})["summary"][
        "nesting_revisions"
    ]["active"]

    service.rollback_nesting(
        {"job_id": job_id, "revision_id": revision_id}
    )
    confirmed = service.advance_until_gate(
        {"job_id": job_id, "gate": "nesting", "decision": "confirm"}
    )

    assert confirmed["stage"] == "postprocess_confirmed"
    assert confirmed["validation_errors"] == []


def test_renest_and_rollback_survive_service_restart(tmp_path):
    """MCP 进程重启后，确认快照与版本链仍可继续用。"""
    service = PluginJobService(tmp_path)
    job_id, first = _drive_to_nested_reported(service)
    first_revision = first["summary"]["nesting_revisions"]["active"]

    # 新实例 = 进程重启：内存里的 runtime 全部丢失
    restarted = PluginJobService(tmp_path)
    state = restarted.configure_nesting(
        _flat_sheet_config(
            job_id,
            width_mm=1600,
            height_mm=900,
            rotation_degrees=[0],
        )
    )
    assert state["renested"] is True
    revisions = state["summary"]["nesting_revisions"]
    assert revisions["count"] == 2
    history_ids = [item["revision_id"] for item in revisions["items"]]
    assert first_revision in history_ids

    again = PluginJobService(tmp_path)
    rolled = again.rollback_nesting(
        {"job_id": job_id, "revision_id": first_revision}
    )
    assert rolled["stage"] == "nested_reported"
    assert rolled["summary"]["nesting_revisions"]["active"] == (
        first_revision
    )
