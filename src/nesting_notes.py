"""Deterministic human-readable result notes for nesting DXF deliverables."""

from __future__ import annotations

from typing import Any, Sequence

from src.nesting_contracts import ProcessPolicy, SheetSpec
from src.rule_contracts import RuleBinding, RuleVersion


def _num(value: float | int) -> str:
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.3f}".rstrip("0").rstrip(".")


def _policy_target(process: str | None) -> str | None:
    if process == "bridge":
        return "bridge"
    if process in {"waterjet", "laser"}:
        return "waterjet_laser"
    if process == "multi_size_list":
        return "multi_size_list"
    return None


def _rule_lines(
    rule_version: RuleVersion | None,
    rule_binding: RuleBinding | None,
    process: str | None,
) -> list[str]:
    if rule_binding is not None:
        lines = [
            f"规则绑定: {rule_binding.ruleset_id}/{rule_binding.version}",
            f"规则摘要: {rule_binding.content_digest}",
        ]
        if (
            rule_version is not None
            and rule_version.ruleset_id == rule_binding.ruleset_id
            and rule_version.version == rule_binding.version
            and rule_version.content_digest()
            == rule_binding.content_digest
        ):
            target = _policy_target(process)
            if target is not None:
                lines.append(
                    "策略目标: "
                    + rule_version.strategy_policy_for(target).policy_id
                )
        return lines
    if rule_version is None:
        return ["规则集: legacy (未绑定规则快照)"]
    lines = [
        f"规则集: {rule_version.ruleset_id}/{rule_version.version}",
        f"规则摘要: {rule_version.content_digest()}",
    ]
    target = _policy_target(process)
    if target is not None:
        lines.append(
            "策略目标: "
            + rule_version.strategy_policy_for(target).policy_id
        )
    return lines


def build_nesting_notes(
    result: Any,
    *,
    rule_version: RuleVersion | None = None,
    rule_binding: RuleBinding | None = None,
    sheet_spec: SheetSpec | None = None,
    process_policy: ProcessPolicy | None = None,
    nesting_profile: Any | None = None,
    active_revision_id: str | None = None,
    request_id: str | None = None,
    algorithm: str | None = None,
    seed: int | None = None,
    optimizer: dict[str, Any] | None = None,
    cad_output_profile: str | None = None,
) -> list[str]:
    """Build stable NOTES lines from the deliverable revision and task rules."""
    lines = [
        "StoneBot 排板结果说明",
        f"大板数量: {int(result.total_sheets)}",
        f"规格件数量: {int(result.total_parts)}",
        f"出材率: {float(result.yield_rate):.2f}%",
    ]
    if active_revision_id:
        lines.append(f"排板版本: {active_revision_id}")
    if request_id:
        lines.append(f"请求版本: {request_id}")
    if algorithm:
        lines.append(f"排板算法: {algorithm}")

    process_value = None
    if process_policy is not None:
        process_value = str(
            getattr(process_policy.process, "value", process_policy.process)
        )
    lines.extend(_rule_lines(rule_version, rule_binding, process_value))

    if process_value is not None:
        labels = {
            "bridge": "桥切",
            "waterjet": "水刀",
            "laser": "激光",
        }
        lines.append(
            f"加工方式: {labels.get(process_value, process_value)}"
            f" ({process_value})"
        )
    if process_policy is not None:
        lines.append(f"刀缝: {_num(process_policy.kerf_mm)} mm")
        lines.append(f"最小间距: {_num(process_policy.min_gap_mm)} mm")
        lines.append(
            "允许共边: "
            + ("是" if process_policy.allow_shared_edge else "否")
            + f" | 模式: {process_policy.shared_edge_mode}"
        )
        saw = process_policy.circular_saw
        if saw is None:
            lines.append("圆盘锯让刀: 未启用")
        else:
            lines.append(
                "圆盘锯让刀: 启用"
                f" | 直径 {_num(saw.diameter_mm)} mm"
                f" | 下切额外 {_num(saw.plunge_extra_mm)} mm"
                f" | 安全余量 {_num(saw.safety_margin_mm)} mm"
            )
    if sheet_spec is not None:
        lines.extend(
            [
                "标称大板: "
                f"{_num(sheet_spec.nominal_width_mm)} x "
                f"{_num(sheet_spec.nominal_height_mm)} mm",
                f"板材厚度: {_num(sheet_spec.thickness_mm)} mm",
                "可利用尺寸: "
                f"{_num(sheet_spec.usable_width_mm)} x "
                f"{_num(sheet_spec.usable_height_mm)} mm",
                "大板让尺: "
                f"{_num(sheet_spec.declared_oversize_added_width_mm)} x "
                f"{_num(sheet_spec.declared_oversize_added_height_mm)} mm",
                "可利用含让尺: "
                + ("是" if sheet_spec.usable_includes_oversize else "否"),
            ]
        )
    if process_policy is not None:
        angles = ",".join(
            _num(angle) for angle in (process_policy.rotation_degrees or [])
        )
        lines.append(
            f"旋转策略: [{angles}]"
            f" | 自由旋转: {'是' if process_policy.arbitrary_rotation else '否'}"
        )
    elif nesting_profile is not None:
        angles = ",".join(
            _num(angle) for angle in (nesting_profile.rotation or [])
        )
        lines.append(
            f"旋转策略: [{angles}]"
            f" | 自由旋转: {'是' if nesting_profile.arbitrary_rotation else '否'}"
        )
    if seed is not None:
        lines.append(f"随机种子: {int(seed)}")
    if optimizer:
        lines.append(
            "优化器参数: "
            f"trials={optimizer.get('trials', 1)}"
            f" | quick={bool(optimizer.get('quick', True))}"
            f" | certified={bool(optimizer.get('certified', False))}"
            f" | pairing={bool(optimizer.get('pairing', False))}"
            f" | beam={bool(optimizer.get('beam', True))}"
            f" | compress={bool(optimizer.get('compress', True))}"
        )
        ordered_parameters = optimizer.get("ordered_pairing_parameters")
        if isinstance(ordered_parameters, dict) and ordered_parameters:
            rendered = ", ".join(
                f"{name}={_num(ordered_parameters[name])}"
                for name in sorted(ordered_parameters)
            )
            lines.append(f"有序配对参数: {rendered}")
        if optimizer.get("uniform_sheet_mode"):
            lines.append(
                "定板数均衡模式: "
                f"{optimizer.get('uniform_sheet_mode')}"
                f" | 目标板数: {optimizer.get('target_sheet_count')}"
            )
    if cad_output_profile:
        lines.append(f"CAD 输出画像: {cad_output_profile}")
    return lines


def build_list_nesting_notes(
    group_results: Sequence[tuple[Any, Any, Any]],
    *,
    rule_version: RuleVersion | None = None,
    sheet_sizes: Sequence[tuple[float, float]] = (),
    kerf_mm: float = 0.0,
    oversize_mm: float = 0.0,
    rotations: Sequence[float] = (0, 90),
    thickness_mm: float | None = None,
    usable_includes_oversize: bool = True,
) -> list[str]:
    """Build NOTES for the multi-size list nesting DXF path."""
    total_sheets = sum(
        int(result.total_sheets) for _, _, result in group_results
    )
    total_parts = sum(
        int(result.total_parts) for _, _, result in group_results
    )
    lines = [
        "StoneBot 清单排板结果说明",
        f"大板数量: {total_sheets}",
        f"规格件数量: {total_parts}",
    ]
    lines.extend(_rule_lines(rule_version, None, "multi_size_list"))
    lines.append("加工方式: 多尺寸清单排板 (multi_size_list)")
    lines.append(
        "标称大板: "
        + ", ".join(
            f"{_num(width)} x {_num(height)} mm"
            for width, height in sheet_sizes
        )
    )
    lines.append(f"让尺: 每维度 {_num(oversize_mm)} mm")
    lines.append(
        "可利用含让尺: "
        + ("是" if usable_includes_oversize else "否")
    )
    if thickness_mm is not None:
        lines.append(f"板材厚度: {_num(thickness_mm)} mm")
    lines.append(f"刀缝: {_num(kerf_mm)} mm")
    lines.append(
        "旋转策略: ["
        + ",".join(_num(angle) for angle in rotations)
        + "]"
    )
    return lines
