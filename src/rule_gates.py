"""Pure preflight gates derived from the active ``RuleVersion``.

The service layer translates these violations into protocol errors.  Keeping
the checks here makes MCP, REST and CLI consume the same explicit-parameter
contract instead of reimplementing defaults in each adapter.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from src.rule_contracts import RuleVersion


_PROCESS_VALUES = {"bridge", "waterjet", "laser"}


@dataclass(frozen=True)
class RuleGateViolation:
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def provided_nesting_fields(config: Mapping[str, Any]) -> set[str]:
    """Fields explicitly present with a non-null value (zero counts)."""
    return {
        str(key)
        for key, value in config.items()
        if value is not None
    }


def validate_nesting_parameters(
    rule: RuleVersion,
    config: Mapping[str, Any],
) -> list[RuleGateViolation]:
    """Validate explicit R1 nesting parameters before defaults are applied."""
    violations: list[RuleGateViolation] = []
    policy = rule.required_nesting_parameters
    provided = provided_nesting_fields(config)
    missing = rule.missing_required_nesting_parameters(provided)
    if missing:
        violations.append(
            RuleGateViolation(
                code="NESTING_PARAMETERS_REQUIRED",
                message="普通排板缺少 R1 必填参数: " + ", ".join(missing),
                details={
                    "missing_fields": missing,
                    "rule_version": rule.version,
                },
            )
        )

    numeric_names = (
        "width_mm",
        "height_mm",
        "thickness_mm",
        "kerf_mm",
        "oversize_width_mm",
        "oversize_height_mm",
    )
    numeric: dict[str, float] = {}
    for name in numeric_names:
        if name not in provided:
            continue
        try:
            value = float(config[name])
        except (TypeError, ValueError):
            violations.append(
                RuleGateViolation(
                    code="INVALID_NESTING_CONFIG",
                    message=f"{name} 必须是有效数字。",
                    details={"field": name},
                )
            )
            continue
        if not math.isfinite(value):
            violations.append(
                RuleGateViolation(
                    code="INVALID_NESTING_CONFIG",
                    message=f"{name} 必须是有限数字。",
                    details={"field": name},
                )
            )
            continue
        numeric[name] = value

    if numeric.get("width_mm", 1.0) <= 0 or numeric.get(
        "height_mm", 1.0
    ) <= 0:
        violations.append(
            RuleGateViolation(
                code="INVALID_SHEET_SIZE",
                message="大板标称长宽必须大于 0。",
            )
        )
    if numeric.get("thickness_mm", 1.0) <= 0:
        violations.append(
            RuleGateViolation(
                code="INVALID_THICKNESS",
                message="板材厚度必须大于 0。",
            )
        )
    if any(
        numeric.get(name, 0.0) < 0
        for name in (
            "kerf_mm",
            "oversize_width_mm",
            "oversize_height_mm",
        )
    ):
        violations.append(
            RuleGateViolation(
                code="INVALID_NESTING_CONFIG",
                message="刀缝与让尺不能为负数。",
            )
        )

    process = str(config.get("process") or "").casefold()
    if "process" in provided and process not in _PROCESS_VALUES:
        violations.append(
            RuleGateViolation(
                code="INVALID_PROCESS",
                message="process 必须是 bridge、waterjet 或 laser。",
            )
        )
    if process == "bridge" and numeric.get("kerf_mm", 0.0) <= 0:
        violations.append(
            RuleGateViolation(
                code="BRIDGE_KERF_REQUIRED",
                message="桥切排板必须显式提供大于 0 的 kerf_mm。",
            )
        )

    rotation = config.get("rotation_degrees")
    if "rotation_degrees" in provided and (
        not isinstance(rotation, (list, tuple)) or not rotation
    ):
        violations.append(
            RuleGateViolation(
                code="INVALID_ROTATION_POLICY",
                message=(
                    "rotation_degrees 必须是非空角度数组；"
                    "禁止旋转时应显式传 [0]。"
                ),
                details={"field": "rotation_degrees"},
            )
        )
    elif "rotation_degrees" in provided:
        try:
            angles = [float(angle) for angle in rotation]
        except (TypeError, ValueError):
            violations.append(
                RuleGateViolation(
                    code="INVALID_ROTATION_POLICY",
                    message="rotation_degrees 只能包含数字。",
                    details={"field": "rotation_degrees"},
                )
            )
        else:
            if any(not math.isfinite(angle) for angle in angles):
                violations.append(
                    RuleGateViolation(
                        code="INVALID_ROTATION_POLICY",
                        message="rotation_degrees 只能包含有限数字。",
                        details={"field": "rotation_degrees"},
                    )
                )
            elif process == "bridge" and any(
                min(angle % 90.0, 90.0 - angle % 90.0) > 1e-9
                for angle in angles
            ):
                violations.append(
                    RuleGateViolation(
                        code="INVALID_ROTATION_POLICY",
                        message="桥切旋转角度必须是 90° 的整数倍。",
                        details={"field": "rotation_degrees"},
                    )
                )

    free_rotation = config.get("free_rotation")
    if "free_rotation" in provided and not isinstance(
        free_rotation, bool
    ):
        violations.append(
            RuleGateViolation(
                code="INVALID_ROTATION_POLICY",
                message="free_rotation 必须是布尔值。",
                details={"field": "free_rotation"},
            )
        )
    if process == "bridge" and free_rotation is True:
        violations.append(
            RuleGateViolation(
                code="INVALID_ROTATION_POLICY",
                message="桥切排板不允许 free_rotation=true。",
                details={
                    "field": "free_rotation",
                    "process": "bridge",
                },
            )
        )

    includes_oversize = config.get("usable_includes_oversize")
    if "usable_includes_oversize" in provided and not isinstance(
        includes_oversize, bool
    ):
        violations.append(
            RuleGateViolation(
                code="INVALID_OVERSIZE_POLICY",
                message="usable_includes_oversize 必须是布尔值。",
                details={"field": "usable_includes_oversize"},
            )
        )
    elif isinstance(includes_oversize, bool) and all(
        name in numeric
        for name in (
            "width_mm",
            "height_mm",
            "oversize_width_mm",
            "oversize_height_mm",
        )
    ):
        expected_usable = {
            "usable_width_mm": numeric["width_mm"]
            + (
                numeric["oversize_width_mm"]
                if includes_oversize
                else 0.0
            ),
            "usable_height_mm": numeric["height_mm"]
            + (
                numeric["oversize_height_mm"]
                if includes_oversize
                else 0.0
            ),
        }
        for name, expected in expected_usable.items():
            if name not in provided:
                continue
            try:
                actual = float(config[name])
            except (TypeError, ValueError):
                violations.append(
                    RuleGateViolation(
                        code="INVALID_USABLE_SIZE",
                        message=f"{name} 必须是有效数字。",
                        details={"field": name},
                    )
                )
                continue
            if not math.isfinite(actual) or abs(actual - expected) > 1e-6:
                violations.append(
                    RuleGateViolation(
                        code="INVALID_USABLE_SIZE",
                        message=(
                            f"{name} 与标称尺寸、让尺及 "
                            "usable_includes_oversize 推导结果不一致。"
                        ),
                        details={"field": name, "expected": expected},
                    )
                )
    mode = config.get("oversize_mode")
    if mode is not None and str(mode).casefold() != "total":
        violations.append(
            RuleGateViolation(
                code="INVALID_OVERSIZE_POLICY",
                message="R1 让尺按每维度总量填写，oversize_mode 只能是 total。",
            )
        )
    if "oversize_enabled" in provided and all(
        name in numeric
        for name in ("oversize_width_mm", "oversize_height_mm")
    ):
        declared_enabled = bool(
            numeric["oversize_width_mm"] > 0
            or numeric["oversize_height_mm"] > 0
        )
        if (
            not isinstance(config["oversize_enabled"], bool)
            or config["oversize_enabled"] != declared_enabled
        ):
            violations.append(
                RuleGateViolation(
                    code="INVALID_OVERSIZE_POLICY",
                    message=(
                        "oversize_enabled 与 oversize_width_mm/"
                        "oversize_height_mm 不一致。"
                    ),
                )
            )

    decision_field = policy.saw_decision_field
    saw_required = list(policy.saw_required_fields_when_enabled)
    decision = config.get(decision_field)
    if process == "bridge":
        if decision is None:
            violations.append(
                RuleGateViolation(
                    code="SAW_DECISION_REQUIRED",
                    message=(
                        f"桥切排板必须显式提供 {decision_field}=true/false，"
                        "系统不能静默启用或关闭圆盘锯让刀。"
                    ),
                    details={
                        "missing": [decision_field],
                        "rule_version": rule.version,
                    },
                )
            )
        elif not isinstance(decision, bool):
            violations.append(
                RuleGateViolation(
                    code="INVALID_SAW_DECISION",
                    message=f"{decision_field} 必须是布尔值。",
                    details={"field": decision_field},
                )
            )
        elif decision:
            missing_saw = [
                name
                for name in saw_required
                if config.get(name) is None
            ]
            if missing_saw:
                violations.append(
                    RuleGateViolation(
                        code="SAW_PARAMETERS_REQUIRED",
                        message=(
                            "启用圆盘锯让刀时必须显式提供: "
                            + ", ".join(missing_saw)
                        ),
                        details={
                            "missing": missing_saw,
                            "rule_version": rule.version,
                        },
                    )
                )
        else:
            unexpected = [
                name
                for name in saw_required
                if config.get(name) is not None
            ]
            if unexpected:
                violations.append(
                    RuleGateViolation(
                        code="SAW_PARAMETERS_FORBIDDEN",
                        message=(
                            f"{decision_field}=false 时不得提供圆盘锯参数: "
                            + ", ".join(unexpected)
                        ),
                        details={
                            "unexpected": unexpected,
                            "rule_version": rule.version,
                        },
                    )
                )
    elif process in {"waterjet", "laser"}:
        if decision is True or any(
            config.get(name) is not None for name in saw_required
        ):
            violations.append(
                RuleGateViolation(
                    code="SAW_REQUIRES_BRIDGE",
                    message="圆盘锯让刀参数只适用于桥切（bridge）工艺。",
                    details={"process": process},
                )
            )
    return violations
