"""Executable R1 gates for normal nesting parameters."""

from __future__ import annotations

from src.plugin_protocol import (
    PLUGIN_VERSION,
    TOOL_DEFINITIONS,
)
from src.rule_gates import validate_nesting_parameters
from src.rule_registry import DEFAULT_RULE_REGISTRY


def _bridge_config() -> dict:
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
    }


def test_complete_explicit_bridge_config_passes():
    rule = DEFAULT_RULE_REGISTRY.active()
    assert validate_nesting_parameters(rule, _bridge_config()) == []


def test_missing_fields_fail_closed_but_explicit_zero_is_valid():
    rule = DEFAULT_RULE_REGISTRY.active()
    violations = validate_nesting_parameters(
        rule,
        {"width_mm": 3200, "height_mm": 1600},
    )

    assert len(violations) == 1
    assert violations[0].code == "NESTING_PARAMETERS_REQUIRED"
    assert violations[0].details["missing_fields"] == [
        "thickness_mm",
        "process",
        "kerf_mm",
        "rotation_degrees",
        "free_rotation",
        "oversize_width_mm",
        "oversize_height_mm",
        "usable_includes_oversize",
    ]
    zero_config = {
        **_bridge_config(),
        "process": "waterjet",
        "kerf_mm": 0,
        "oversize_width_mm": 0,
        "oversize_height_mm": 0,
    }
    assert validate_nesting_parameters(rule, zero_config) == []


def test_bridge_rotation_policy_is_explicit_and_quarter_turn_only():
    rule = DEFAULT_RULE_REGISTRY.active()
    free = validate_nesting_parameters(
        rule,
        {**_bridge_config(), "free_rotation": True},
    )
    bad_angle = validate_nesting_parameters(
        rule,
        {**_bridge_config(), "rotation_degrees": [0, 45, 90]},
    )

    assert any(item.code == "INVALID_ROTATION_POLICY" for item in free)
    assert any(
        item.code == "INVALID_ROTATION_POLICY" for item in bad_angle
    )


def test_bridge_requires_explicit_saw_activation_decision():
    rule = DEFAULT_RULE_REGISTRY.active()
    config = _bridge_config()
    config.pop("circular_saw_enabled")

    violations = validate_nesting_parameters(rule, config)

    assert [item.code for item in violations] == [
        "SAW_DECISION_REQUIRED"
    ]
    assert violations[0].details["missing"] == ["circular_saw_enabled"]


def test_enabled_saw_requires_all_geometry_parameters():
    rule = DEFAULT_RULE_REGISTRY.active()
    violations = validate_nesting_parameters(
        rule,
        {
            **_bridge_config(),
            "circular_saw_enabled": True,
            "circular_saw_diameter_mm": 350,
        },
    )

    assert violations[0].code == "SAW_PARAMETERS_REQUIRED"
    assert violations[0].details["missing"] == [
        "saw_plunge_extra_mm",
        "saw_safety_margin_mm",
    ]


def test_disabled_saw_cannot_hide_saw_parameters():
    rule = DEFAULT_RULE_REGISTRY.active()
    violations = validate_nesting_parameters(
        rule,
        {
            **_bridge_config(),
            "circular_saw_diameter_mm": 350,
        },
    )

    assert violations[0].code == "SAW_PARAMETERS_FORBIDDEN"
    assert violations[0].details["unexpected"] == [
        "circular_saw_diameter_mm"
    ]


def test_waterjet_cannot_enable_circular_saw():
    rule = DEFAULT_RULE_REGISTRY.active()
    violations = validate_nesting_parameters(
        rule,
        {
            **_bridge_config(),
            "process": "waterjet",
            "kerf_mm": 0,
            "circular_saw_enabled": True,
            "circular_saw_diameter_mm": 350,
            "saw_plunge_extra_mm": 2,
            "saw_safety_margin_mm": 0,
        },
    )

    assert [item.code for item in violations] == ["SAW_REQUIRES_BRIDGE"]


def test_usable_override_must_match_oversize_flag_derivation():
    rule = DEFAULT_RULE_REGISTRY.active()
    config = {
        **_bridge_config(),
        "width_mm": 790,
        "oversize_width_mm": 20,
        "usable_includes_oversize": True,
        "usable_width_mm": 810,
    }

    assert validate_nesting_parameters(rule, config) == []
    config["usable_width_mm"] = 790
    violations = validate_nesting_parameters(rule, config)
    assert violations[0].code == "INVALID_USABLE_SIZE"
    assert violations[0].details == {
        "field": "usable_width_mm",
        "expected": 810.0,
    }


def test_mcp_schemas_require_the_same_explicit_r1_fields():
    rule = DEFAULT_RULE_REGISTRY.active()
    required = list(rule.required_nesting_parameters.required_fields)
    tools = {tool["name"]: tool for tool in TOOL_DEFINITIONS}
    configure = tools["stonebot_configure_nesting"]["inputSchema"]
    start = tools["stonebot_start_job"]["inputSchema"]
    nesting_schema = start["properties"]["nesting"]

    assert PLUGIN_VERSION == "0.5.0"
    assert configure["required"] == ["job_id", *required]
    assert nesting_schema["required"] == required
    for field in required:
        assert configure["properties"][field].get("default") is None
        assert nesting_schema["properties"][field].get("default") is None
    assert "circular_saw_enabled" in configure["properties"]
    assert "circular_saw_enabled" in nesting_schema["properties"]
