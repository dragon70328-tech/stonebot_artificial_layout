"""Core nesting configuration gates and normalization.

Transport adapters must not invent business defaults.  This module is the
single boundary that validates explicit R1 parameters, derives usable sheet
dimensions and normalizes optional optimizer controls before a request reaches
``AgentRuntime`` or a nesting engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from src.cad_output import resolve_cad_output_profile
from src.constraints import PROFILES
from src.nesting_contracts import CircularSawPolicy, ProcessPolicy, SheetSpec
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


@dataclass(frozen=True)
class NormalizedNestingConfig:
    """Validated configuration plus its derived contract objects."""

    raw: dict[str, Any]
    profile: Any
    sheet: SheetSpec
    process_policy: ProcessPolicy
    warnings: tuple[str, ...] = field(default_factory=tuple)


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
    if config.get("candidate_mode", "bbox") == "nfp_lite" and process == "bridge":
        raise NestingConfigurationError(
            "NFP_REQUIRES_DEEPNEST",
            "NFP-lite 候选只适用于水刀或激光。",
        )
    if config.get("low_fill_rework") and config.get("pairing"):
        raise NestingConfigurationError(
            "INCOMPATIBLE_OPTIONS", "低填充重排不能与 pairing 同时启用。"
        )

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


def build_nesting_contracts(
    config: Mapping[str, Any],
) -> NormalizedNestingConfig:
    """Build profile/sheet/process contracts from an already normalized map."""
    profile_name = str(config.get("profile") or "min_sheets")
    if profile_name not in PROFILES:
        raise NestingConfigurationError(
            "UNKNOWN_PROFILE", f"未知排板模板: {profile_name}"
        )
    profile = PROFILES[profile_name]
    process = str(config.get("process") or "bridge")
    overrides: dict[str, Any] = {
        "processing_class": (
            "waterjet_laser" if process in {"waterjet", "laser"} else "bridge"
        ),
        "sheet_thickness": float(config.get("thickness_mm", 20)),
    }
    if "min_gap" in config:
        overrides["min_gap"] = float(config["min_gap"])
    if "rotation_degrees" in config:
        overrides["rotation"] = [
            float(value) for value in config["rotation_degrees"]
        ]
        overrides["arbitrary_rotation"] = bool(config.get("free_rotation", False))
    elif config.get("free_rotation"):
        overrides["arbitrary_rotation"] = True
    for key in (
        "group_mode",
        "slide_to_edge",
        "align_edges",
        "first_part_left_edge",
    ):
        if key in config and config[key] is not None:
            overrides[key] = (
                config[key]
                if key == "group_mode"
                else bool(config[key])
            )
    profile = profile.with_overrides(**overrides)

    width = float(config["width_mm"])
    height = float(config["height_mm"])
    sheet = SheetSpec(
        nominal_width_mm=width,
        nominal_height_mm=height,
        usable_width_mm=float(config.get("usable_width_mm") or width),
        usable_height_mm=float(config.get("usable_height_mm") or height),
        thickness_mm=float(config.get("thickness_mm", 20)),
        oversize_enabled=bool(config.get("oversize_enabled", False)),
        oversize_mode=config.get("oversize_mode", "total"),
        oversize_width_mm=float(config.get("oversize_width_mm", 0)),
        oversize_height_mm=float(config.get("oversize_height_mm", 0)),
        usable_includes_oversize=bool(
            config.get("usable_includes_oversize", False)
        ),
    )

    kerf = float(config.get("kerf_mm", 0))
    allow_shared_edge = bool(config.get("allow_shared_edge", True))
    if process == "bridge":
        saw_diameter = config.get("circular_saw_diameter_mm")
        process_policy = ProcessPolicy.bridge(
            kerf_mm=kerf,
            min_gap_mm=float(profile.min_gap),
            rotation_degrees=config.get("rotation_degrees"),
            allow_shared_edge=allow_shared_edge,
            circular_saw=(
                CircularSawPolicy(
                    diameter_mm=float(saw_diameter),
                    plunge_extra_mm=float(config.get("saw_plunge_extra_mm", 2)),
                    safety_margin_mm=float(
                        config.get("saw_safety_margin_mm", 0)
                    ),
                )
                if saw_diameter is not None
                else None
            ),
        )
    elif process == "waterjet":
        process_policy = ProcessPolicy.waterjet(
            min_gap_mm=float(profile.min_gap),
            kerf_mm=kerf,
            allow_shared_edge=allow_shared_edge,
        )
    else:
        process_policy = ProcessPolicy.laser(
            min_gap_mm=float(profile.min_gap),
            kerf_mm=kerf,
            allow_shared_edge=allow_shared_edge,
        )
    return NormalizedNestingConfig(
        raw=dict(config),
        profile=profile,
        sheet=sheet,
        process_policy=process_policy,
    )
