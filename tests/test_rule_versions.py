"""Executable architecture tests for versioned StoneBot rule sets."""

from __future__ import annotations

import json
from pathlib import Path

import ezdxf
import pytest
from shapely.geometry import Polygon

from src.agent_contract import agent_contract
from src.ai_planning import ToolCall
from src import acis_regions
from src.ordered_pair_nesting import OrderedPairingParameters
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
from src.nesting_config import (
    NestingConfigurationError,
    normalize_nesting_config,
)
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
        (DEFAULT_RULES_DIR / "r4.json").read_text(encoding="utf-8")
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


def _waterjet_config(job_id: str | None = None, **overrides) -> dict:
    config = {
        "width_mm": 1200,
        "height_mm": 800,
        "thickness_mm": 20,
        "process": "waterjet",
        "kerf_mm": 0,
        "rotation_degrees": [0, 90, 180, 270],
        "free_rotation": True,
        "oversize_width_mm": 0,
        "oversize_height_mm": 0,
        "usable_includes_oversize": False,
        "profile": "waterjet",
        "quick": True,
        "pairing": True,
    }
    if job_id is not None:
        config["job_id"] = job_id
    config.update(overrides)
    return config


def test_r4_is_active_and_content_digest_is_pinned():
    rule = DEFAULT_RULE_REGISTRY.active()

    assert rule.ruleset_id == "stonebot-core"
    assert rule.version == "r4"
    assert rule.status == RuleStatus.ACTIVE.value
    assert rule.content_digest() == (
        "9cd06d5b433a15dfc9297ca6e201f9dae88a22854beb2e2d2aa5bcd234485d59"
    )
    assert DEFAULT_RULE_BINDING == RuleBinding(
        ruleset_id="stonebot-core",
        version="r4",
        content_digest=rule.content_digest(),
    )
    assert DEFAULT_RULE_REGISTRY.resolve(DEFAULT_RULE_BINDING) == rule


def test_r4_encodes_confirmed_business_decisions():
    rule = DEFAULT_RULE_REGISTRY.active()

    assert rule.numbered_dxf.output_mode == "clean_recognized_redraw"
    assert rule.numbered_dxf.preserve_part_coordinates is True
    assert rule.numbered_dxf.regenerate_part_dimensions is False
    assert rule.numbered_dxf.retained_content == [
        "recognized_geometry",
        "user_confirmed_codes",
    ]
    assert set(rule.numbered_dxf.optional_content) == {
        "notes",
        "dimensions",
        "materials_and_thickness",
        "closure_checks",
    }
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
    assert rule.numbering.explicit_choice_before_numbered_dxf is True
    assert rule.numbering.original_codes_behavior == "ask_user"
    assert rule.cad_output.dxf_version == "AC1027"
    assert rule.cad_output.encoding == "utf-8"
    fidelity = rule.source_geometry_fidelity.acis_region_curves
    assert fidelity.enabled_when_profile_configures_region_layers is True
    assert fidelity.require_one_to_one_region_part_match is True
    assert fidelity.compare_before_drawing is True
    assert fidelity.compare_after_drawing is True
    assert fidelity.forbid_straight_chord_substitution is True
    assert fidelity.require_true_arc_entities is True
    assert fidelity.quantity_or_closure_only_pass_allowed is False
    assert fidelity.max_boundary_deviation_mm == 0.2
    assert fidelity.max_relative_area_error == 0.001
    assert fidelity.on_failure == "fail_closed_block_output"
    assert fidelity.max_boundary_deviation_mm == (
        acis_regions.ACIS_MAX_BOUNDARY_DEVIATION_MM
    )
    assert fidelity.max_relative_area_error == (
        acis_regions.ACIS_MAX_RELATIVE_AREA_DIFF
    )
    assert fidelity.max_arc_center_error_mm == (
        acis_regions.ACIS_MAX_ARC_CENTER_DIFF_MM
    )
    assert fidelity.max_arc_radius_error_mm == (
        acis_regions.ACIS_MAX_ARC_RADIUS_DIFF_MM
    )
    assert fidelity.max_arc_angle_error_deg == (
        acis_regions.ACIS_MAX_ARC_ANGLE_DIFF_DEG
    )
    module = rule.module_nesting_policy
    assert module.policy_id == "orderly_complementary_pairing_v1"
    assert module.homogeneous_pairs_first is True
    assert module.protect_complete_homogeneous_pairs is True
    assert module.complementary_candidate_scope == (
        "non_repeated_and_odd_leftovers_only"
    )
    assert module.parameters.configurable is True
    assert module.parameters.record_effective_values is True
    assert module.parameters.small_area_ratio == 0.3
    assert module.parameters.complementary_min_fill == 0.82
    assert module.parameters.complementary_edge_match_tolerance_mm == 3.0
    defaults = OrderedPairingParameters().as_dict()
    for name in defaults:
        assert defaults[name] == getattr(module.parameters, name)
    annotation = rule.sheet_annotation_policy
    assert annotation.layer == "SHEET_BORDER"
    assert annotation.label_format == "{material_code}-{material_sequence:02d}"
    assert annotation.sequence_scope == "per_material"
    text_policy = rule.text_rendering_policy
    assert text_policy.chinese_font_file == "simhei.ttf"
    assert text_policy.chinese_font_family == "SimHei"
    assert text_policy.require_extended_font_data is True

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
    registry.register({**payload, "version": "r5"})

    with pytest.raises(RuleStatusConflictError):
        registry.active()


def test_agent_contract_exposes_the_same_active_rule_source():
    contract = agent_contract("workflow")
    active_rules = contract["active_rules"]

    assert active_rules["ruleset_id"] == "stonebot-core"
    assert active_rules["version"] == "r4"
    assert active_rules["title"] == (
        "StoneBot R4 有序互补排板、大板材料标识与中文输出规则"
    )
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
    assert snapshot.version == "r4"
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
    dxf_path = tmp_path / "rule_r3.dxf"
    _make_dxf(dxf_path)
    registry = RuleSetRegistry()
    explicit_rule = registry.register(
        {
            **_rule_payload(),
            "version": "r3",
            "title": "StoneBot R3 测试规则",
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

    assert analyzed["rule_binding"]["version"] == "r3"
    assert analyzed["rule_binding"]["content_digest"] == explicit_rule.content_digest()
    runtime, _manifest = service._runtime_and_manifest(analyzed["job_id"])
    assert runtime.context.rule_version == explicit_rule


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


def test_normalizer_resolves_r4_ordered_pairing_parameters_from_rule():
    rule = DEFAULT_RULE_REGISTRY.active()
    expected = {
        name: getattr(rule.module_nesting_policy.parameters, name)
        for name in OrderedPairingParameters().as_dict()
    }
    normalized = normalize_nesting_config(
        _waterjet_config(
            ordered_pairing_parameters={
                "small_area_ratio": 0.36,
            }
        ),
        rule=rule,
    )
    assert normalized["ordered_pairing_parameters"] == {
        **expected,
        "small_area_ratio": 0.36,
    }

    defaults_only = normalize_nesting_config(
        _waterjet_config(),
        rule=rule,
    )
    assert defaults_only["ordered_pairing_parameters"] == expected

    with pytest.raises(NestingConfigurationError) as exc:
        normalize_nesting_config(
            _waterjet_config(
                pairing=False,
                ordered_pairing_parameters={"small_area_ratio": 0.36},
            ),
            rule=rule,
        )
    assert exc.value.code == "ORDERED_PAIRING_REQUIRES_PAIRING"

    with pytest.raises(NestingConfigurationError) as exc:
        normalize_nesting_config(
            _waterjet_config(ordered_pairing_parameters={"unknown": 1}),
            rule=rule,
        )
    assert exc.value.code == "INVALID_ORDERED_PAIRING_PARAMETERS"


def test_plugin_ordered_pairing_parameters_persist_and_survive_restart(
    tmp_path,
):
    dxf_path = tmp_path / "pairing_params.dxf"
    _make_dxf(dxf_path)
    data_root = tmp_path / "data"
    service = PluginJobService(data_root)
    analyzed = service.analyze_drawing(
        {"dxf_path": str(dxf_path), "cold_start": True}
    )
    job_id = analyzed["job_id"]
    rule = DEFAULT_RULE_REGISTRY.active()
    expected = {
        name: getattr(rule.module_nesting_policy.parameters, name)
        for name in OrderedPairingParameters().as_dict()
    }
    expected["small_area_ratio"] = 0.38
    expected["complementary_min_fill"] = 0.9

    with pytest.raises(StonebotProtocolError) as exc:
        service.configure_nesting(
            _waterjet_config(
                job_id,
                pairing=False,
                ordered_pairing_parameters={"small_area_ratio": 0.38},
            )
        )
    assert exc.value.code == "ORDERED_PAIRING_REQUIRES_PAIRING"

    with pytest.raises(StonebotProtocolError) as exc:
        service.configure_nesting(
            _waterjet_config(
                job_id,
                ordered_pairing_parameters={"not_a_parameter": 1.0},
            )
        )
    assert exc.value.code == "INVALID_ORDERED_PAIRING_PARAMETERS"

    configured = service.configure_nesting(
        _waterjet_config(
            job_id,
            ordered_pairing_parameters={
                "small_area_ratio": 0.38,
                "complementary_min_fill": 0.9,
            },
        )
    )

    runtime, manifest = service._runtime_and_manifest(job_id)
    assert configured["summary"]["ordered_pairing_parameters"] == expected
    assert manifest["nesting"]["ordered_pairing_parameters"] == expected
    assert runtime.context.ordered_pairing_parameters == expected

    reloaded = PluginJobService(data_root)
    restored, restored_manifest = reloaded._runtime_and_manifest(job_id)
    assert restored.context.ordered_pairing_parameters == expected
    assert (
        restored_manifest["nesting"]["ordered_pairing_parameters"]
        == expected
    )


def test_ordered_pairing_parameters_reach_engine_revision_and_report(
    tmp_path,
):
    dxf_path = tmp_path / "pairing_e2e.dxf"
    _make_dxf(dxf_path)
    service = PluginJobService(tmp_path / "data")
    analyzed = service.analyze_drawing(
        {"dxf_path": str(dxf_path), "cold_start": True}
    )
    job_id = analyzed["job_id"]
    service.configure_nesting(
        _waterjet_config(
            job_id,
            ordered_pairing_parameters={"small_area_ratio": 0.37},
        )
    )

    nested = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "drawing",
            "decision": "confirm",
        }
    )
    effective = nested["summary"]["ordered_pairing_parameters"]
    stats = nested["summary"]["optimizer_stats"]
    assert effective["small_area_ratio"] == 0.37
    assert stats["ordered_effective_parameters"] == effective
    assert stats["ordered_pair_path"] is True

    runtime, _manifest = service._runtime_and_manifest(job_id)
    revision = runtime.context.nesting_revisions[-1]
    assert (
        revision.request.feedback["optimizer"]
        ["ordered_pairing_parameters"]
        == effective
    )

    validated = service.advance_until_gate(
        {
            "job_id": job_id,
            "gate": "nesting",
            "decision": "confirm",
        }
    )
    assert validated["stage"] == "postprocess_confirmed"
    dxf_path_out = tmp_path / "pairing_nested.dxf"
    dxf_execution = runtime.worker.execute(
        ToolCall("write_dxf", {"path": str(dxf_path_out)}),
        stage=runtime.session.stage,
    )
    assert dxf_execution.ok is True
    dxf_doc = ezdxf.readfile(dxf_path_out)
    notes = "\n".join(
        entity.dxf.text
        for entity in dxf_doc.modelspace()
        if entity.dxftype() == "TEXT"
        and entity.dxf.layer == "NOTES"
    )
    assert "有序配对参数:" in notes
    assert "small_area_ratio=0.37" in notes

    report_path = tmp_path / "pairing_report.json"
    execution = runtime.worker.execute(
        ToolCall("write_report", {"path": str(report_path)}),
        stage=runtime.session.stage,
    )
    assert execution.ok is True
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert (
        report["parameters"]["optimizer"]
        ["ordered_effective_parameters"]
        == effective
    )
