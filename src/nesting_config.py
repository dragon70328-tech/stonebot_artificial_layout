"""Core nesting configuration gates and normalization.

Transport adapters must not invent business defaults.  This module is the
single boundary that validates explicit R1 parameters, derives usable sheet
dimensions and normalizes optional optimizer controls before a request reaches
``AgentRuntime`` or a nesting engine.
"""

from __future__ import annotations

from typing import Any, Mapping

from src.cad_output import resolve_cad_output_profile
from src.nesting_contracts import CircularSawPolicy
from src.rule_contracts import RuleVersion
from src.rule_gates import validate_nesting_parameters


class NestingConfigurationError(ValueError):
    """Structured, adapter-neutral configuration failure."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


def normalize_nesting_config(
    args: Mapping[str, Any],
    *,
    rule: RuleVersion | None,
    allow_legacy: bool = False,
) -> dict[str, Any]:
    """Validate and normalize one nesting configuration mapping.

    ``rule`` is mandatory for production tasks.  ``allow_legacy`` exists only
    for loading historical jobs and low-level tests; new transport entrypoints
    must pass the task-pinned rule and leave it false.
    """
    config = dict(args)
    for transient in ("job_id", "tenant_id"):
        config.pop(transient, None)

    if rule is None:
        if not allow_legacy:
            raise NestingConfigurationError(
                "RULE_BINDING_REQUIRED",
                "新排板任务必须绑定 RuleVersion，不能绕过 R1 参数门。",
            )
    else:
        violations = validate_nesting_parameters(rule, config)
        if violations:
            first = violations[0]
            details = dict(first.details)
            if first.code == "NESTING_PARAMETERS_REQUIRED":
                details.update(
                    {
                        "missing": list(
                            first.details.get("missing_fields", [])
                        ),
                        "required": list(
                            rule.required_nesting_parameters.required_fields
                        ),
                    }
                )
            raise NestingConfigurationError(
                first.code,
                first.message,
                details,
            )

    try:
        width = float(config["width_mm"])
        height = float(config["height_mm"])
        thickness = float(
            config["thickness_mm"]
            if rule is not None
            else config.get("thickness_mm", 20)
        )
        process = str(config["process"]).casefold()
        kerf = float(
            config["kerf_mm"] if rule is not None else config.get("kerf_mm", 0)
        )
        free_rotation = bool(
            config["free_rotation"]
            if rule is not None
            else config.get("free_rotation", False)
        )
        includes_oversize = bool(
            config["usable_includes_oversize"]
            if rule is not None
            else config.get("usable_includes_oversize", False)
        )
        oversize_w = float(
            config["oversize_width_mm"]
            if rule is not None
            else config.get("oversize_width_mm", 0)
        )
        oversize_h = float(
            config["oversize_height_mm"]
            if rule is not None
            else config.get("oversize_height_mm", 0)
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise NestingConfigurationError(
            "INVALID_NESTING_CONFIG",
            f"排板配置字段无法转换: {exc}",
        ) from exc

    if width <= 0 or height <= 0:
        raise NestingConfigurationError(
            "INVALID_SHEET_SIZE", "大板长宽必须大于 0。"
        )
    if thickness <= 0:
        raise NestingConfigurationError(
            "INVALID_THICKNESS", "板材厚度必须大于 0。"
        )
    if process not in {"bridge", "waterjet", "laser"}:
        raise NestingConfigurationError(
            "INVALID_PROCESS", "process 必须是 bridge、waterjet 或 laser。"
        )
    if process == "bridge" and kerf <= 0:
        raise NestingConfigurationError(
            "BRIDGE_KERF_REQUIRED", "桥切排板必须提供大于 0 的 kerf_mm。"
        )

    config.update(
        {
            "width_mm": width,
            "height_mm": height,
            "thickness_mm": thickness,
            "process": process,
            "kerf_mm": kerf,
            "free_rotation": free_rotation,
            "usable_includes_oversize": includes_oversize,
            "oversize_width_mm": oversize_w,
            "oversize_height_mm": oversize_h,
        }
    )
    derived_usable_w = width + (oversize_w if includes_oversize else 0.0)
    derived_usable_h = height + (oversize_h if includes_oversize else 0.0)
    for key, derived in (
        ("usable_width_mm", derived_usable_w),
        ("usable_height_mm", derived_usable_h),
    ):
        if config.get(key) is not None and abs(float(config[key]) - derived) > 1e-6:
            raise NestingConfigurationError(
                "INVALID_USABLE_SIZE",
                (
                    f"{key} 与标称尺寸、让尺及 "
                    "usable_includes_oversize 推导结果不一致。"
                ),
                {"field": key, "expected": derived},
            )
        config[key] = derived
    config["oversize_enabled"] = bool(oversize_w > 0 or oversize_h > 0)
    config["oversize_mode"] = "total"

    if rule is not None:
        saw_enabled = bool(config.get("circular_saw_enabled"))
    else:
        saw_enabled = config.get("circular_saw_diameter_mm") is not None
    if saw_enabled:
        if config.get("circular_saw_diameter_mm") is None:
            raise NestingConfigurationError(
                "SAW_PARAMETERS_REQUIRED", "启用圆盘锯让刀时必须提供直径。"
            )
        try:
            diameter = float(config["circular_saw_diameter_mm"])
            plunge = float(
                config.get("saw_plunge_extra_mm")
                if rule is not None
                else config.get("saw_plunge_extra_mm", 2)
            )
            margin = float(
                config.get("saw_safety_margin_mm")
                if rule is not None
                else config.get("saw_safety_margin_mm", 0)
            )
            if process != "bridge":
                raise NestingConfigurationError(
                    "SAW_REQUIRES_BRIDGE",
                    "圆盘锯让刀参数只适用于桥切（bridge）工艺。",
                )
            CircularSawPolicy(
                diameter_mm=diameter,
                plunge_extra_mm=plunge,
                safety_margin_mm=margin,
            ).clearance_for_thickness(thickness)
        except NestingConfigurationError:
            raise
        except (TypeError, ValueError) as exc:
            raise NestingConfigurationError(
                "INVALID_SAW_GEOMETRY",
                f"圆盘锯参数无法形成有效让刀宽度：{exc}",
            ) from exc
        config.update(
            {
                "circular_saw_enabled": True,
                "circular_saw_diameter_mm": diameter,
                "saw_plunge_extra_mm": plunge,
                "saw_safety_margin_mm": margin,
            }
        )
    else:
        if process != "bridge" and any(
            config.get(key) is not None
            for key in (
                "circular_saw_diameter_mm",
                "saw_plunge_extra_mm",
                "saw_safety_margin_mm",
            )
        ):
            raise NestingConfigurationError(
                "SAW_REQUIRES_BRIDGE",
                "圆盘锯让刀参数只适用于桥切（bridge）工艺。",
            )
        for key in (
            "circular_saw_diameter_mm",
            "saw_plunge_extra_mm",
            "saw_safety_margin_mm",
        ):
            config.pop(key, None)
        if rule is not None or "circular_saw_enabled" in config:
            config["circular_saw_enabled"] = False

    config["certified"] = bool(config.get("certified", False))
    if config["certified"] and process != "bridge":
        raise NestingConfigurationError(
            "CERTIFIED_REQUIRES_BRIDGE",
            "认证确定性模式当前只支持桥切（bridge）工艺。",
        )
    if config.get("low_fill_rework") and process == "bridge":
        raise NestingConfigurationError(
            "LOW_FILL_REQUIRES_DEEPNEST",
            "低填充板重排只适用于水刀或激光。",
        )
    if (
        config.get("candidate_mode", "bbox") in {"nfp_lite", "contact_blocks"}
        and process == "bridge"
    ):
        raise NestingConfigurationError(
            "NFP_REQUIRES_DEEPNEST",
            "NFP-lite / contact_blocks 候选只适用于水刀或激光。",
        )
    if config.get("low_fill_rework") and config.get("pairing"):
        raise NestingConfigurationError(
            "INCOMPATIBLE_OPTIONS", "低填充重排不能与 pairing 同时启用。"
        )

    pairing_enabled = bool(config.get("pairing", False))
    ordered_supplied = (
        "ordered_pairing_parameters" in config
        and config.get("ordered_pairing_parameters") is not None
    )
    if ordered_supplied and not pairing_enabled:
        raise NestingConfigurationError(
            "ORDERED_PAIRING_REQUIRES_PAIRING",
            "ordered_pairing_parameters 只能在 pairing=true 时使用。",
        )
    if ordered_supplied and process == "bridge":
        raise NestingConfigurationError(
            "ORDERED_PAIRING_REQUIRES_DEEPNEST",
            "ordered_pairing_parameters 只适用于水刀或激光配对排板。",
        )
    effective_ordered = None
    if pairing_enabled and process in {"waterjet", "laser"}:
        try:
            from src.ordered_pair_nesting import (
                resolve_ordered_pairing_parameters,
            )

            effective_ordered = resolve_ordered_pairing_parameters(
                (
                    config.get("ordered_pairing_parameters")
                    if ordered_supplied
                    else None
                ),
                rule=rule,
            )
        except (TypeError, ValueError) as exc:
            raise NestingConfigurationError(
                "INVALID_ORDERED_PAIRING_PARAMETERS",
                f"有序配对参数无效: {exc}",
            ) from exc
    if effective_ordered is not None:
        # Persist the fully resolved map, not just the sparse overrides, so
        # manifests, revisions and reports always record effective values.
        config["ordered_pairing_parameters"] = effective_ordered.as_dict()
    else:
        config.pop("ordered_pairing_parameters", None)

    try:
        config["cad_output_profile"] = resolve_cad_output_profile(
            config.get("cad_output_profile")
        ).name
    except ValueError as exc:
        raise NestingConfigurationError(
            "INVALID_CAD_OUTPUT_PROFILE", str(exc)
        ) from exc
    _normalize_uniform_mode(config, rule)
    return config


def _normalize_uniform_mode(
    config: dict[str, Any],
    rule: RuleVersion | None,
) -> None:
    mode = config.get("uniform_sheet_mode")
    target = config.get("target_sheet_count")
    if mode is None and target is None:
        config["uniform_sheet_mode"] = None
        config["target_sheet_count"] = None
        return
    allowed_mode = (
        rule.fixed_sheet_uniform.mode_id
        if rule is not None
        else "fixed_sheet_uniform"
    )
    if mode != allowed_mode:
        raise NestingConfigurationError(
            "INVALID_UNIFORM_MODE",
            f"uniform_sheet_mode 必须是 {allowed_mode}。",
        )
    if isinstance(target, bool):
        raise NestingConfigurationError(
            "INVALID_TARGET_SHEET_COUNT", "target_sheet_count 必须是正整数。"
        )
    try:
        count = int(target)
    except (TypeError, ValueError) as exc:
        raise NestingConfigurationError(
            "INVALID_TARGET_SHEET_COUNT", "target_sheet_count 必须是正整数。"
        ) from exc
    if count < 1 or float(target) != float(count):
        raise NestingConfigurationError(
            "INVALID_TARGET_SHEET_COUNT", "target_sheet_count 必须是正整数。"
        )
    config["uniform_sheet_mode"] = allowed_mode
    config["target_sheet_count"] = count
