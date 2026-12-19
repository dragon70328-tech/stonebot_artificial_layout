"""Executable architecture tests for versioned StoneBot rule sets."""

from __future__ import annotations

import json
from pathlib import Path

import ezdxf
import pytest
from shapely.geometry import Polygon

from src.agent_contract import agent_contract
from src.constraints import PROFILE_QUICK
from src.contracts import ConfirmedDrawing, RecognizedPanel
from src.job_context import JobContext
from src.models import Part
from src.nesting_contracts import NestingRequest, ProcessPolicy, SheetSpec
from src.rule_contracts import RuleBinding, RuleStatus, RuleVersion
from src.rule_registry import (
    DEFAULT_RULE_BINDING,
    DEFAULT_RULE_REGISTRY,
    DEFAULT_RULES_DIR,
    DuplicateRuleVersionError,
    RuleIntegrityError,
    RuleSetRegistry,
    RuleStatusConflictError,
    RuleVersionNotFoundError,
    validate_rule_snapshot,
)
from src.plugin_service import PluginJobService, StonebotProtocolError
from src.tool_handlers import build_tool_handlers
from src.units import UnitSystem


def _confirmed() -> ConfirmedDrawing:
    return ConfirmedDrawing(
        confirmed_id="confirm-1",
        drawing_id="drawing-1",
        revision_id="revision-1",
        panels=[
            RecognizedPanel(
                panel_id="panel-1",
                geometry_wkt="POLYGON ((0 0, 10 0, 10 10, 0 10, 0 0))",
                number="P-0001",
            )
        ],
    )


def _rule_payload() -> dict:
    return json.loads(
        (DEFAULT_RULES_DIR / "r1.json").read_text(encoding="utf-8")
    )


def _make_dxf(path: Path) -> None:
    doc = ezdxf.new("R2010")
    doc.layers.add("PANEL")
    doc.layers.add("NUM")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (400, 0), (400, 300), (0, 300), (0, 0)],
        close=True,
        dxfattribs={"layer": "PANEL"},
    )
    text = msp.add_text("A-1", dxfattribs={"layer": "NUM"})
    text.set_placement((200, 150))
    doc.saveas(path)


def test_r1_is_active_and_content_digest_is_pinned():
    rule = DEFAULT_RULE_REGISTRY.active()

    assert rule.ruleset_id == "stonebot-core"
    assert rule.version == "r1"
    assert rule.status == RuleStatus.ACTIVE.value
    assert rule.content_digest() == (
        "4eddf1eda89bac85b7c4fb7923e8b28bade3d0dabf7da769df65b6ef16b142e9"
    )
    assert DEFAULT_RULE_BINDING == RuleBinding(
        ruleset_id="stonebot-core",
        version="r1",
        content_digest=rule.content_digest(),
    )
    assert DEFAULT_RULE_REGISTRY.resolve(DEFAULT_RULE_BINDING) == rule


def test_r1_encodes_confirmed_business_decisions():
    rule = DEFAULT_RULE_REGISTRY.active()

    assert rule.numbered_dxf.output_mode == "clean_recognized_redraw"
    assert rule.numbered_dxf.preserve_part_coordinates is True
    assert rule.numbered_dxf.regenerate_part_dimensions is True
    assert "unrecognized_geometry" in rule.numbered_dxf.excluded_content
    assert rule.numbered_dxf.review_only_not_for_production is True

    assert rule.delivery.default_artifacts == [
        "numbered_dxf",
        "nested_dxf",
    ]
    assert "material_summary" in rule.delivery.on_demand_artifacts
    assert rule.delivery.generate_on_demand_only is True
    assert rule.delivery.require_user_selected_directory is True

    assert rule.nesting_notes.layer == "NOTES"
    assert rule.nesting_notes.non_overlap_required is True
    assert rule.required_nesting_parameters.audit_only_requires_nesting_parameters is False
    assert rule.required_nesting_parameters.saw_decision_field == (
        "circular_saw_enabled"
    )
    assert rule.missing_required_nesting_parameters(
        {"width_mm", "height_mm"}
    ) == [
        "thickness_mm",
        "process",
        "kerf_mm",
        "rotation_degrees",
        "free_rotation",
        "oversize_width_mm",
        "oversize_height_mm",
        "usable_includes_oversize",
    ]
    assert rule.missing_required_nesting_parameters(
        set(rule.required_nesting_parameters.required_fields)
    ) == []

    assert rule.numbering.authority == "user"
    assert rule.numbering.unmatched_behavior == "ask_and_block"
    assert rule.numbering.auto_number_without_instruction is False
    assert rule.cad_output.dxf_version == "AC1027"
    assert rule.cad_output.encoding == "utf-8"

    bridge = rule.strategy_policy_for("bridge")
    assert bridge.policy_id == "V1"
    assert [
        (item.criterion, item.direction)
        for item in bridge.objectives
    ] == [
        ("sheet_count", "minimize"),
        ("material_yield", "maximize"),
        ("non_through_cut_sheet_count", "minimize"),
        ("edge_and_through_cut_length", "maximize"),
        ("circular_saw_clearance", "maximize"),
        ("weakest_sheet_mergeability", "maximize"),
        ("compactness", "maximize"),
    ]
    assert rule.strategy_policy_for("waterjet_laser").policy_id == "W1"
    assert rule.strategy_policy_for("multi_size_list").policy_id == "L2"

    uniform = rule.fixed_sheet_uniform
    assert uniform.activation == "explicit_user_request_only"
    assert uniform.default_enabled is False
    assert uniform.strict_nonempty_sheet_count is True
    assert rule.governance.task_snapshot_required is True
    assert rule.governance.production_agent_can_modify is False


def test_rule_registry_rejects_duplicate_and_integrity_mismatch():
    payload = _rule_payload()
    registry = RuleSetRegistry()
    rule = registry.register(payload)

    with pytest.raises(DuplicateRuleVersionError):
        registry.register(payload)

    binding = registry.bind(rule.ruleset_id, rule.version)
    tampered = dict(rule.model_dump(mode="json"))
    tampered["title"] = "tampered"
    with pytest.raises(RuleIntegrityError):
        validate_rule_snapshot(binding, tampered)

    retired = RuleVersion.model_validate(
        {**payload, "status": "retired"}
    )
    assert retired.content_digest() == rule.content_digest()

    with pytest.raises(RuleIntegrityError):
        registry.resolve(
            {
                **binding.model_dump(mode="json"),
                "content_digest": "0" * 64,
            }
        )
    with pytest.raises(RuleVersionNotFoundError):
        registry.get(rule.ruleset_id, "missing")


def test_rule_registry_requires_one_active_version_per_ruleset():
    registry = RuleSetRegistry()
    payload = _rule_payload()
    registry.register(payload)
    registry.register({**payload, "version": "r2"})

    with pytest.raises(RuleStatusConflictError):
        registry.active()


def test_agent_contract_exposes_the_same_active_rule_source():
    contract = agent_contract("workflow")
    active_rules = contract["active_rules"]

    assert active_rules["ruleset_id"] == "stonebot-core"
    assert active_rules["version"] == "r1"
    assert active_rules["title"] == "StoneBot R1 核心规则基线"
    assert active_rules["delivery"]["default_artifacts"] == [
        "numbered_dxf",
        "nested_dxf",
    ]
    assert active_rules["cad_output"]["dxf_version"] == "AC1027"


def test_nesting_request_digest_includes_rule_binding_but_legacy_still_reads():
    common = {
        "request_id": "request-1",
        "confirmed_drawing": _confirmed(),
        "sheet": SheetSpec.from_legacy(3200, 1800, 20),
        "process": ProcessPolicy.bridge(kerf_mm=5),
    }

    legacy = NestingRequest(**common)
    bound = NestingRequest(**common, rule_binding=DEFAULT_RULE_BINDING)

    assert legacy.rule_binding is None
    assert bound.rule_binding == DEFAULT_RULE_BINDING
    assert legacy.digest() != bound.digest()
    assert (
        NestingRequest.from_json(bound.to_json()).rule_binding
        == DEFAULT_RULE_BINDING
    )


def test_nesting_revision_carries_task_rule_binding(tmp_path):
    polygon = Polygon([(0, 0), (400, 0), (400, 300), (0, 300)])
    part = Part(
        id=1,
        number="A-1",
        polygon=polygon,
        outer_polygon=polygon,
    )
    context = JobContext(
        nesting_profile=PROFILE_QUICK,
        parts=[part],
        unit=UnitSystem.METRIC,
        rule_binding=DEFAULT_RULE_BINDING,
        rule_version=DEFAULT_RULE_REGISTRY.active(),
        output_dir=tmp_path,
    )
    handlers = build_tool_handlers(context)
    handlers["confirm_numbering"]({"decision": "confirmed"})
    handlers["nest_parts"](
        {
            "sheet_width": 1000,
            "sheet_height": 800,
            "budget": 0,
            "quick": True,
        }
    )

    assert context.nesting_revisions
    assert (
        context.nesting_revisions[0].request.rule_binding
        == DEFAULT_RULE_BINDING
    )
    assert context.snapshot()["rule_binding"] == (
        DEFAULT_RULE_BINDING.model_dump(mode="json")
    )


def test_plugin_manifest_pins_rule_snapshot_and_remains_readable(
    tmp_path,
):
    dxf_path = tmp_path / "rule_binding.dxf"
    _make_dxf(dxf_path)
    service = PluginJobService(tmp_path / "data")

    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(dxf_path),
            "tenant_id": "tenant-r1",
            "project_id": "project-r1",
            "cold_start": True,
        }
    )

    assert analyzed["ok"] is True
    assert analyzed["rule_binding"] == DEFAULT_RULE_BINDING.model_dump(
        mode="json"
    )
    job_id = analyzed["job_id"]
    manifest_path = (
        tmp_path / "data" / "jobs" / job_id / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    binding, snapshot = validate_rule_snapshot(
        manifest["rules"]["binding"],
        manifest["rules"]["snapshot"],
    )
    assert binding == DEFAULT_RULE_BINDING
    assert snapshot.version == "r1"
    runtime, _manifest = service._runtime_and_manifest(job_id)
    assert runtime.context.rule_binding == DEFAULT_RULE_BINDING
    assert runtime.context.rule_version == snapshot
    assert runtime.context.snapshot()["rule_binding"] == (
        DEFAULT_RULE_BINDING.model_dump(mode="json")
    )

    reloaded = PluginJobService(tmp_path / "data")
    status = reloaded.job_status({"job_id": job_id})
    assert status["rule_binding"] == DEFAULT_RULE_BINDING.model_dump(
        mode="json"
    )


def test_plugin_service_can_bind_an_explicit_registry_version(tmp_path):
    dxf_path = tmp_path / "rule_r2.dxf"
    _make_dxf(dxf_path)
    registry = RuleSetRegistry()
    r2 = registry.register(
        {
            **_rule_payload(),
            "version": "r2",
            "title": "StoneBot R2 测试规则",
        }
    )
    service = PluginJobService(
        tmp_path / "data",
        rule_registry=registry,
    )

    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(dxf_path),
            "cold_start": True,
        }
    )

    assert analyzed["rule_binding"]["version"] == "r2"
    assert analyzed["rule_binding"]["content_digest"] == r2.content_digest()
    runtime, _manifest = service._runtime_and_manifest(analyzed["job_id"])
    assert runtime.context.rule_version == r2


def test_corrupted_manifest_rule_snapshot_fails_closed(tmp_path):
    dxf_path = tmp_path / "rule_binding_corrupt.dxf"
    _make_dxf(dxf_path)
    service = PluginJobService(tmp_path / "data")
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(dxf_path),
            "cold_start": True,
        }
    )
    job_id = analyzed["job_id"]
    manifest_path = (
        tmp_path / "data" / "jobs" / job_id / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["rules"]["snapshot"]["title"] = "篡改"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    reloaded = PluginJobService(tmp_path / "data")
    with pytest.raises(StonebotProtocolError) as exc:
        reloaded._runtime_and_manifest(job_id)
    assert exc.value.code == "RULE_SNAPSHOT_INVALID"


def test_legacy_manifest_without_rule_snapshot_keeps_legacy_normalizer(
    tmp_path,
):
    dxf_path = tmp_path / "legacy_job.dxf"
    _make_dxf(dxf_path)
    service = PluginJobService(tmp_path / "data")
    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(dxf_path),
            "cold_start": True,
        }
    )
    job_id = analyzed["job_id"]
    manifest_path = (
        tmp_path / "data" / "jobs" / job_id / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("rules")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    reloaded = PluginJobService(tmp_path / "data")
    configured = reloaded.configure_nesting(
        {
            "job_id": job_id,
            "width_mm": 1000,
            "height_mm": 800,
            "process": "bridge",
            "kerf_mm": 5,
        }
    )
    runtime, _manifest = reloaded._runtime_and_manifest(job_id)

    assert configured["nesting_configured"] is True
    assert runtime.context.rule_binding is None
