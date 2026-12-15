"""审图逻辑：从图纸画像中抽出的问题检测、审图报告与问题标记 DXF 输出。

本模块由 ``src/drawing_profile.py`` 按 ``docs/modularization-plan.md`` 的
步骤 1 抽出。画像模型、实体提取和编号归属 helper 仍归
``drawing_profile`` 所有；``drawing_profile`` 通过惰性导出保留旧导入路径，
避免形成循环导入。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import ezdxf
import ezdxf.recover
from ezdxf.enums import TextEntityAlignment
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree

from .drawing_profile import (
    DrawingIssue,
    DrawingProfile,
    _assign_numbers_by_containing_region,
    _assign_numbers_by_panel_layer,
    _assign_room_numbers_to_panels,
    _assign_texts_to_panels,
    _collect_profile_number_texts,
    _collect_zone_texts,
    _distance,
    _entity_coordinates,
    _entity_is_closed,
    _extract_profile_panels,
    _has_hatch_entities,
    _iter_profile_entities,
    _make_issue,
    _normalize_label,
    _profile_panel_layers,
)
from .dxf_reader import (
    _entity_to_polygon,
    _is_recoverable_closed,
    _linetype_name,
    _lwpolyline_points,
    attach_source_curves,
)


def curve_fidelity_issues(
    parts_data: list[dict[str, Any]],
) -> list[DrawingIssue]:
    """把零件上的曲线保真缺口转成审图问题（不依赖画像命中）。"""
    issues: list[DrawingIssue] = []
    for panel in parts_data:
        for item in panel.get("curve_fidelity_issues") or []:
            _make_issue(
                issues,
                severity="warning",
                type_="curve_not_reproduced",
                entity=None,
                layer=str(panel.get("layer") or ""),
                coordinates=(
                    float(item["coordinates"][0]),
                    float(item["coordinates"][1]),
                ),
                message=str(item.get("message") or "曲线未能保真复写"),
                suggestion=(
                    "该曲线无法按原样写入交付 DXF（当前按折线近似）。"
                    "机床直接加工前请人工确认，或在 CAD 中改为圆弧/闭合多段线。"
                ),
                entity_type=str(item.get("type") or "").upper(),
                metadata={
                    "handle": item.get("handle"),
                    "ring": item.get("ring"),
                },
            )
    return issues


def machine_readiness_drawing_issues(
    doc,
    panel_layer: str | None = None,
    regions: list | None = None,
) -> list[DrawingIssue]:
    """机床就绪检查 → 审图问题（不依赖画像是否命中）。"""
    from src.machine_readiness import findings

    issues: list[DrawingIssue] = []
    for item in findings(doc, panel_layer=panel_layer, regions=regions):
        _make_issue(
            issues,
            severity=str(item.get("severity") or "warning"),
            type_=str(item.get("type") or "machine_readiness"),
            entity=None,
            layer=str(item.get("layer") or ""),
            coordinates=tuple(item.get("coordinates") or (0.0, 0.0)),
            message=str(item.get("message") or ""),
            suggestion=str(item.get("suggestion") or ""),
            entity_type=item.get("entity_type"),
            metadata=dict(item.get("metadata") or {}),
        )
    return issues


def _add_machine_readiness_issues(
    doc,
    profile: DrawingProfile,
    panels: list[dict[str, Any]],
    issues: list[DrawingIssue],
) -> None:
    regions = [
        panel.get("outer_polygon") or panel.get("polygon")
        for panel in panels
    ]
    issues.extend(
        machine_readiness_drawing_issues(
            doc,
            panel_layer=profile.panel_layer,
            regions=regions,
        )
    )


def _add_curve_fidelity_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    panels: list[dict[str, Any]],
    issues: list[DrawingIssue],
) -> None:
    """曲线保真兜底：贴合零件轮廓却写不回原样的曲线必须报出来。"""
    try:
        attach_source_curves(
            panels,
            doc,
            expand_insert_blocks=profile.expand_insert_blocks,
        )
    except Exception:  # noqa: BLE001 - 审图兜底不得阻断主流程
        return
    issues.extend(curve_fidelity_issues(panels))


def _add_entity_filter_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    excluded_types = set(profile.exclude_entity_types)

    for entity in _iter_profile_entities(doc, profile):
        dtype = entity.dxftype()
        layer = getattr(entity.dxf, "layer", "0") or "0"
        coordinates = _entity_coordinates(entity)

        if dtype in excluded_types:
            message = f"检测到当前画像排除的实体类型 {dtype}"
            if dtype == "CIRCLE":
                message += "；若它是水槽/龙头孔，请确认孔洞归属"
            _make_issue(
                issues,
                severity="warning",
                type_="unnecessary_entity",
                entity=entity,
                layer=layer,
                coordinates=coordinates,
                message=message,
                suggestion="若不是排板需要的孔洞/标注，请删除；否则应调整画像规则",
            )
def _add_unclosed_polyline_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    excluded_linetypes = {value.upper() for value in profile.exclude_linetypes}
    allowed_panel_layers = _profile_panel_layers(profile)
    for entity in _iter_profile_entities(doc, profile):
        if entity.dxftype() not in ("LWPOLYLINE", "POLYLINE"):
            continue
        layer = getattr(entity.dxf, "layer", "0") or "0"
        if allowed_panel_layers and layer not in allowed_panel_layers:
            continue
        linetype = _linetype_name(entity, doc).upper()
        if linetype in excluded_linetypes:
            continue
        if not _entity_is_closed(entity, profile.closed_tolerance):
            _make_issue(
                issues,
                severity="warning",
                type_="unclosed_geometry",
                entity=entity,
                layer=layer,
                coordinates=_entity_coordinates(entity),
                message="面板边界疑似未封闭，首尾点不重合",
                suggestion="请闭合 LWPOLYLINE/POLYLINE，或确认它是否为不需要排板的辅助线",
            )


def _add_line_chain_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    lines = []
    allowed_panel_layers = _profile_panel_layers(profile)
    excluded_linetypes = {value.upper() for value in profile.exclude_linetypes}
    for entity in _iter_profile_entities(doc, profile):
        if entity.dxftype() != "LINE":
            continue
        layer = getattr(entity.dxf, "layer", "0") or "0"
        if allowed_panel_layers and layer not in allowed_panel_layers:
            continue
        linetype = _linetype_name(entity, doc).upper()
        if linetype in excluded_linetypes:
            continue
        lines.append(entity)

    if not lines:
        return

    def snap(point: tuple[float, float]) -> tuple[int, int]:
        return (round(point[0] / 0.5), round(point[1] / 0.5))

    degree: Counter[tuple[int, int]] = Counter()
    for line in lines:
        start = (float(line.dxf.start.x), float(line.dxf.start.y))
        end = (float(line.dxf.end.x), float(line.dxf.end.y))
        degree[snap(start)] += 1
        degree[snap(end)] += 1

    for line in lines:
        start = (float(line.dxf.start.x), float(line.dxf.start.y))
        end = (float(line.dxf.end.x), float(line.dxf.end.y))
        if degree[snap(start)] < 2 or degree[snap(end)] < 2:
            _make_issue(
                issues,
                severity="warning",
                type_="open_chain",
                entity=line,
                layer=getattr(line.dxf, "layer", "0") or "0",
                coordinates=_entity_coordinates(line),
                message="LINE 线段未形成闭合链，无法作为面板边界读取",
                suggestion="请将面板边界闭合为 LWPOLYLINE/POLYLINE，或删除多余的开放线段",
            )


def _add_invalid_geometry_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    excluded_linetypes = {value.upper() for value in profile.exclude_linetypes}
    allowed_panel_layers = _profile_panel_layers(profile)
    for entity in _iter_profile_entities(doc, profile):
        if entity.dxftype() not in ("LWPOLYLINE", "POLYLINE"):
            continue
        layer = getattr(entity.dxf, "layer", "0") or "0"
        if allowed_panel_layers and layer not in allowed_panel_layers:
            continue
        linetype = _linetype_name(entity, doc).upper()
        if linetype in excluded_linetypes:
            continue

        try:
            if entity.dxftype() == "LWPOLYLINE":
                points = _lwpolyline_points(entity)
            else:
                points = [
                    (float(vertex.dxf.location.x), float(vertex.dxf.location.y))
                    for vertex in entity.vertices
                ]
        except Exception:
            points = []

        if len(points) < 3:
            _make_issue(
                issues,
                severity="error",
                type_="invalid_geometry",
                entity=entity,
                layer=layer,
                coordinates=_entity_coordinates(entity),
                message="实体顶点不足，无法构成封闭图形",
                suggestion="删除该实体，或补齐顶点后重新闭合",
            )
            continue

        try:
            if _distance(points[0], points[-1]) > 1e-9:
                points = [*points, points[0]]
            raw = Polygon(points)
            if raw.is_valid:
                continue
            if _is_recoverable_closed(entity, profile.closed_tolerance):
                continue
            fixed = raw.buffer(0)
            if fixed.is_empty or fixed.area <= 0.01:
                _make_issue(
                    issues,
                    severity="error",
                    type_="self_intersecting_geometry",
                    entity=entity,
                    layer=layer,
                    coordinates=_entity_coordinates(entity),
                    message="图形自相交且修复后无有效面积",
                    suggestion="检查并修正自相交线段或删除该图形",
                )
            else:
                _make_issue(
                    issues,
                    severity="warning",
                    type_="self_intersecting_geometry",
                    entity=entity,
                    layer=layer,
                    coordinates=_entity_coordinates(entity),
                    message="图形自相交，但可通过 buffer(0) 自动修复",
                    suggestion="建议手工修正自相交点，避免排板几何异常",
                )
        except Exception:
            continue


def _add_duplicate_panel_issues(
    panels: list[dict[str, Any]],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    if not panels:
        return

    tree = STRtree([panel["polygon"] for panel in panels])
    duplicate_indices: set[int] = set()

    for index, panel in enumerate(panels):
        for other_index in tree.query(panel["polygon"]):
            other_index = int(other_index)
            if other_index <= index:
                continue
            other = panels[other_index]
            denom = min(panel["area"], other["area"])
            if denom <= 0:
                continue
            try:
                overlap = panel["polygon"].intersection(other["polygon"]).area
            except Exception:
                continue
            if overlap / denom >= 0.8:
                duplicate_indices.add(index)
                duplicate_indices.add(other_index)

    for index in sorted(duplicate_indices):
        panel = panels[index]
        centroid = panel["centroid"]
        _make_issue(
            issues,
            severity="warning",
            type_="duplicate_geometry",
            entity=None,
            layer=profile.panel_layer or "",
            coordinates=(float(centroid.x), float(centroid.y)),
            message="面板与其他面板大面积重叠，疑似重复绘制",
            suggestion="删除多余重复图形，或确认它们是否为孔洞/嵌套关系",
        )


def _add_small_area_issues(
    panels: list[dict[str, Any]],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    for panel in panels:
        if panel["area"] < profile.small_area_threshold:
            centroid = panel["centroid"]
            _make_issue(
                issues,
                severity="warning",
                type_="suspicious_small_area",
                entity=None,
                layer=profile.panel_layer or "",
                coordinates=(float(centroid.x), float(centroid.y)),
                message=f"面板面积 {panel['area']:.2f} 小于阈值 {profile.small_area_threshold:.2f}",
            suggestion="请人工确认它是否需要排板；若为孔洞/辅助线，请排除",
        )


def _add_hole_outside_panel_issues(
    doc: ezdxf.document.Drawing,
    profile: DrawingProfile,
    panels: list[dict[str, Any]],
    issues: list[DrawingIssue],
) -> None:
    if not panels:
        return

    excluded_types = set(profile.exclude_entity_types)
    hole_layers = set(profile.hole_layers)
    for entity in _iter_profile_entities(doc, profile):
        if entity.dxftype() != "CIRCLE":
            continue
        layer = getattr(entity.dxf, "layer", "0") or "0"
        if hole_layers and layer not in hole_layers:
            continue
        if "CIRCLE" in excluded_types:
            continue

        hole_polygon = _entity_to_polygon(entity)
        if hole_polygon is None or hole_polygon.is_empty or hole_polygon.area <= 0.01:
            continue

        contained = False
        for panel in panels:
            if panel["area"] <= hole_polygon.area + 1e-9:
                continue
            try:
                if panel["outer_polygon"].contains(hole_polygon):
                    contained = True
                    break
            except Exception:
                continue

        if not contained:
            _make_issue(
                issues,
                severity="warning",
                type_="hole_outside_panel",
                entity=entity,
                layer=layer,
                coordinates=_entity_coordinates(entity),
                message="CIRCLE 疑似孔洞，但未包含在任何面板外轮廓内",
                suggestion="检查孔洞位置、面板边界，或删除多余圆",
            )


def _add_panel_confidence_issues(
    panels: list[dict[str, Any]],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    source_labels = {
        "hatch": "HATCH",
        "closed_polygon": "封闭图形",
        "line": "LINE 线段",
    }
    for panel in panels:
        confidence = float(panel.get("confidence", 1.0))
        if confidence >= profile.low_confidence_threshold:
            continue
        source = panel.get("source", "unknown")
        label = source_labels.get(source, source)
        centroid = panel["centroid"]
        _make_issue(
            issues,
            severity="warning",
            type_="low_confidence_entity",
            entity=None,
            layer=profile.panel_layer or "",
            coordinates=(float(centroid.x), float(centroid.y)),
            message=f"面板由 {label} 提取，归属置信度较低 ({confidence:.2f})",
            suggestion="请人工确认面板边界、孔洞归属及是否需要排板",
        )


def _add_duplicate_text_issues(
    texts: list[dict[str, Any]],
    issues: list[DrawingIssue],
) -> None:
    groups: dict[tuple[str, str, int, int], list[int]] = {}
    for index, text in enumerate(texts):
        if text["box"] is None:
            x = round(text["point"][0], 1)
            y = round(text["point"][1], 1)
        else:
            centroid = text["box"].centroid
            x = round(centroid.x, 1)
            y = round(centroid.y, 1)
        key = (text["layer"], text["text"], x, y)
        groups.setdefault(key, []).append(index)

    for indexes in groups.values():
        if len(indexes) <= 1:
            continue
        first = texts[indexes[0]]
        _make_issue(
            issues,
            severity="warning",
            type_="duplicate_text",
            entity=first["entity"],
            layer=first["layer"],
            coordinates=first["point"],
            message=f"检测到 {len(indexes)} 个位置几乎相同的文字 '{first['text']}'",
            suggestion="保留一个，删除多余重复文字；重复的材料编号若位于不同面板则不受影响",
        )


def _add_expected_count_issues(
    panels: list[dict[str, Any]],
    texts: list[dict[str, Any]],
    assignments: dict[int, list[int]],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
    actual_numbers: set[str] | None = None,
) -> None:
    if not profile.expected_counts:
        return

    if actual_numbers is not None:
        numbers = len(actual_numbers)
    else:
        numbers = len(
            {
                _normalize_label(texts[indexes[0]]["text"], profile)
                for indexes in assignments.values()
                if indexes
            }
        )
    actual = {
        "panels": len(panels),
        "holes": sum(len(panel["holes"]) for panel in panels),
        "numbers": numbers,
    }
    centroid = panels[0]["centroid"] if panels else None
    coordinates = (
        (float(centroid.x), float(centroid.y))
        if centroid is not None
        else (0.0, 0.0)
    )
    for key, expected in profile.expected_counts.items():
        if key not in actual:
            continue
        if actual[key] == expected:
            continue
        _make_issue(
            issues,
            severity="warning",
            type_="expected_count_mismatch",
            entity=None,
            layer=profile.panel_layer or "",
            coordinates=coordinates,
            message=(
                f"画像预期 {key}={expected}，实际 {actual[key]}"
            ),
            suggestion="确认图纸版本、画像匹配，或检查是否新增/删除了面板、孔洞或编号",
        )


def _add_number_assignment_issues(
    panels: list[dict[str, Any]],
    texts: list[dict[str, Any]],
    assignments: dict[int, list[int]],
    matched_texts: set[int],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    for panel in panels:
        panel_index = panel["index"]
        inside_labels: set[str] = set()
        for text_index, text in enumerate(texts):
            point = Point(text["point"][0], text["point"][1])
            try:
                if panel["polygon"].contains(point):
                    inside_labels.add(
                        _normalize_label(text["text"], profile)
                    )
            except Exception:
                continue
        if len(inside_labels) > 1 and profile.conflict_resolution == "report":
            centroid = panel["centroid"]
            _make_issue(
                issues,
                severity="error",
                type_="conflicting_number_in_panel",
                entity=None,
                layer=profile.panel_layer or "",
                coordinates=(float(centroid.x), float(centroid.y)),
                message=f"同一面板内出现多个不同编号：{', '.join(sorted(inside_labels))}",
                suggestion="确认编号插入点/引线归属，删除错误编号",
            )

        labels = {
            _normalize_label(texts[index]["text"], profile)
            for index in assignments.get(panel_index, [])
        }
        for text_index in assignments.get(panel_index, []):
            text = texts[text_index]
            point = Point(text["point"][0], text["point"][1])
            try:
                if not panel["polygon"].contains(point):
                    _make_issue(
                        issues,
                        severity="warning",
                        type_="number_outside_panel",
                        entity=text["entity"],
                        layer=text["layer"],
                        coordinates=text["point"],
                        message=f"编号 '{text['text']}' 的插入点不在面板内",
                        suggestion="确认编号插入点/引线归属；若编号确实属于该面板，可标记已接受",
                    )
            except Exception:
                continue
        if not labels:
            centroid = panel["centroid"]
            _make_issue(
                issues,
                severity="warning",
                type_="panel_without_number",
                entity=None,
                layer=profile.panel_layer or "",
                coordinates=(float(centroid.x), float(centroid.y)),
                message="面板没有匹配到编号",
                suggestion="请补充编号，或确认该图形是否需要排板",
            )
        elif len(labels) > 1:
            centroid = panel["centroid"]
            _make_issue(
                issues,
                severity="error",
                type_="conflicting_number_in_panel",
                entity=None,
                layer=profile.panel_layer or "",
                coordinates=(float(centroid.x), float(centroid.y)),
                message=f"同一面板内出现多个不同编号：{', '.join(sorted(labels))}",
                suggestion="确认编号插入点/引线归属，删除错误编号",
            )

    label_to_panels: dict[str, list[tuple[float, float]]] = {}
    for panel in panels:
        panel_index = panel["index"]
        for text_index in assignments.get(panel_index, []):
            label = _normalize_label(texts[text_index]["text"], profile)
            centroid = panel["centroid"]
            label_to_panels.setdefault(label, []).append(
                (float(centroid.x), float(centroid.y))
            )

    for label, panel_coordinates in label_to_panels.items():
        if len(panel_coordinates) <= 1:
            continue
        x, y = panel_coordinates[0]
        _make_issue(
            issues,
            severity="warning",
            type_="duplicate_label",
            entity=None,
            layer=profile.panel_layer or "",
            coordinates=(x, y),
            message=f"编号 '{label}' 出现在 {len(panel_coordinates)} 个面板中",
            suggestion="确认相同编号是否需要合并数量，或改为唯一编号",
        )

    for index, text in enumerate(texts):
        if index not in matched_texts:
            _make_issue(
                issues,
                severity="warning",
                type_="number_without_panel",
                entity=text["entity"],
                layer=text["layer"],
                coordinates=text["point"],
                message=f"编号 '{text['text']}' 没有匹配到面板",
                suggestion="检查编号位置、面板边界或引线，确认它是否应属于某个面板",
            )


def _add_room_assignment_issues(
    panels: list[dict[str, Any]],
    assignments: dict[int, str],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    """Validate nearest-room numbering generated from room labels."""

    number_to_panels: dict[str, list[tuple[float, float]]] = {}
    for panel in panels:
        panel_index = panel["index"]
        number = assignments.get(panel_index)
        if not number:
            centroid = panel["centroid"]
            _make_issue(
                issues,
                severity="warning",
                type_="panel_without_number",
                entity=None,
                layer=profile.panel_layer or "",
                coordinates=(float(centroid.x), float(centroid.y)),
                message="面板没有匹配到户型编号",
                suggestion="请确认户型标签位置，或调整 room_max_distance",
            )
            continue
        centroid = panel["centroid"]
        number_to_panels.setdefault(number, []).append(
            (float(centroid.x), float(centroid.y))
        )

    for number, panel_coordinates in number_to_panels.items():
        if len(panel_coordinates) <= 1:
            continue
        x, y = panel_coordinates[0]
        _make_issue(
            issues,
            severity="warning",
            type_="duplicate_label",
            entity=None,
            layer=profile.panel_layer or "",
            coordinates=(x, y),
            message=f"户型编号 '{number}' 出现在 {len(panel_coordinates)} 个面板中",
            suggestion="检查户型标签是否重复，或调整 room_max_distance",
        )


def _add_material_conflict_issues(
    panels: list[dict[str, Any]],
    texts: list[dict[str, Any]],
    assignments: dict[int, list[int]],
    profile: DrawingProfile,
    issues: list[DrawingIssue],
) -> None:
    if not profile.material_group_enabled:
        return

    allowed = {value.upper() for value in profile.allowed_material_prefixes}
    for panel in panels:
        panel_index = panel["index"]
        for text_index in assignments.get(panel_index, []):
            text = texts[text_index]
            match = re.match(profile.material_prefix_pattern, text["text"])
            if match and "prefix" in match.groupdict():
                prefix = (match.group("prefix") or "").upper()
            else:
                prefix = match.group(0).upper() if match else ""

            if not prefix or (allowed and prefix not in allowed):
                _make_issue(
                    issues,
                    severity="warning",
                    type_="material_conflict",
                    entity=text["entity"],
                    layer=text["layer"],
                    coordinates=text["point"],
                    message=(
                        f"编号 '{text['text']}' 的材料前缀 "
                        f"'{prefix or '未知'}' 不在允许集合内"
                    ),
                    suggestion="确认材料编号，或更新画像 allowed_material_prefixes",
                )


def _apply_audit_ignore_rules(
    issues: list[DrawingIssue],
    profile: DrawingProfile,
) -> list[DrawingIssue]:
    """Apply profile-specific audit suppression rules.

    Supported rule keys:
    - issue_type: str | list[str]
    - entity_type: str | list[str]
    - layer: str | list[str]
    - entity_handle: str | list[str]
    - message_contains: str | list[str]
    - vertex_count_max: int
    - action: "ignore" | "downgrade"

    ignore removes the issue; downgrade lowers severity to info.
    """
    filtered: list[DrawingIssue] = []
    for issue in issues:
        action = None
        for rule in profile.audit_ignore_rules:
            if _issue_matches_rule(issue, rule):
                action = rule.get("action", "ignore")
                break
        if action == "ignore":
            continue
        if action == "downgrade":
            issue = replace(issue, severity="info")
        filtered.append(issue)

    for index, issue in enumerate(filtered, start=1):
        if issue.issue_id != index:
            filtered[index - 1] = replace(issue, issue_id=index)
    return filtered


def _issue_matches_rule(issue: DrawingIssue, rule: dict[str, Any]) -> bool:
    def _values_match(actual: Any, expected: Any) -> bool:
        if expected is None:
            return True
        if isinstance(expected, list):
            return actual in expected
        return actual == expected

    if not _values_match(issue.type, rule.get("issue_type")):
        return False
    if not _values_match(issue.entity_type, rule.get("entity_type")):
        return False
    if not _values_match(issue.layer, rule.get("layer")):
        return False
    if not _values_match(issue.entity_handle, rule.get("entity_handle")):
        return False
    if "message_contains" in rule:
        expected = rule.get("message_contains")
        haystack = issue.message or ""
        if isinstance(expected, list):
            if not any(value in haystack for value in expected):
                return False
        elif expected not in haystack:
            return False
    if "vertex_count_max" in rule:
        vertex_count = issue.metadata.get("vertex_count")
        if not isinstance(vertex_count, int) or vertex_count > rule["vertex_count_max"]:
            return False
    return True


def audit_drawing(
    filepath: str | Path,
    profile: DrawingProfile,
) -> list[DrawingIssue]:
    """按画像规则对图纸做一次体检，返回问题列表。"""
    filepath = Path(filepath)
    doc = ezdxf.readfile(str(filepath))
    issues: list[DrawingIssue] = []

    _add_entity_filter_issues(doc, profile, issues)
    panels_from_hatch = _has_hatch_entities(doc, profile)
    if not panels_from_hatch and not profile.grid_mode and not profile.network_mode:
        _add_unclosed_polyline_issues(doc, profile, issues)
        _add_line_chain_issues(doc, profile, issues)
        _add_invalid_geometry_issues(doc, profile, issues)

    regions: list[dict[str, Any]] = []
    panels = _extract_profile_panels(doc, profile, region_sink=regions)
    _add_duplicate_panel_issues(panels, profile, issues)
    _add_small_area_issues(panels, profile, issues)
    _add_hole_outside_panel_issues(doc, profile, panels, issues)
    _add_panel_confidence_issues(panels, profile, issues)
    _add_curve_fidelity_issues(doc, profile, panels, issues)
    _add_machine_readiness_issues(doc, profile, panels, issues)

    texts = _collect_profile_number_texts(doc, profile)
    zone_texts = _collect_zone_texts(doc, profile)
    _add_duplicate_text_issues(texts, issues)
    if profile.assignment_mode == "nearest_room":
        room_assignments = _assign_room_numbers_to_panels(panels, texts, profile)
        _add_expected_count_issues(
            panels,
            texts,
            {},
            profile,
            issues,
            actual_numbers=set(room_assignments.values()),
        )
        _add_room_assignment_issues(
            panels,
            room_assignments,
            profile,
            issues,
        )
    elif profile.assignment_mode == "containing_region":
        region_assignments = _assign_numbers_by_containing_region(
            panels,
            regions,
            texts,
            profile,
        )
        _add_expected_count_issues(
            panels,
            texts,
            {},
            profile,
            issues,
            actual_numbers=set(region_assignments.values()),
        )
        _add_room_assignment_issues(
            panels,
            region_assignments,
            profile,
            issues,
        )
    elif profile.assignment_mode == "panel_layer":
        panel_layer_assignments = _assign_numbers_by_panel_layer(
            panels,
            profile,
            zone_texts=zone_texts or None,
        )
        _add_expected_count_issues(
            panels,
            texts,
            {},
            profile,
            issues,
            actual_numbers=set(panel_layer_assignments.values()),
        )
        _add_room_assignment_issues(
            panels,
            panel_layer_assignments,
            profile,
            issues,
        )
    else:
        assignments, matched_texts = _assign_texts_to_panels(
            panels,
            texts,
            profile,
        )
        if profile.grid_mode:
            actual_numbers = {
                panel["original_number"]
                for panel in panels
                if panel.get("original_number") is not None
            }
            _add_expected_count_issues(
                panels,
                texts,
                {},
                profile,
                issues,
                actual_numbers=actual_numbers,
            )
        elif profile.network_mode and not profile.network_assign_numbers:
            actual_numbers = {
                panel["original_number"]
                for panel in panels
                if panel.get("original_number") is not None
            }
            _add_expected_count_issues(
                panels,
                texts,
                {},
                profile,
                issues,
                actual_numbers=actual_numbers,
            )
        else:
            _add_expected_count_issues(panels, texts, assignments, profile, issues)
            _add_number_assignment_issues(
                panels,
                texts,
                assignments,
                matched_texts,
                profile,
                issues,
            )
            _add_material_conflict_issues(
                panels,
                texts,
                assignments,
                profile,
                issues,
            )
    return _apply_audit_ignore_rules(issues, profile)


def write_audit_json(
    issues: list[DrawingIssue],
    output_path: str | Path,
) -> Path:
    """把体检结果写入 JSON，便于 SaaS 端展示问题清单。"""
    output_path = Path(output_path)
    summary = Counter(issue.type for issue in issues)
    payload = {
        "issue_count": len(issues),
        "summary": dict(summary),
        "issues": [issue.to_dict() for issue in issues],
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_path


_AUDIT_ISSUE_LABELS = {
    "unnecessary_entity": "排除实体",
    "excluded_linetype_entity": "辅助线型",
    "unclosed_geometry": "未闭合",
    "invalid_geometry": "无效几何",
    "self_intersecting_geometry": "自相交",
    "open_chain": "开放链",
    "duplicate_text": "重复文字",
    "duplicate_label": "重复编号",
    "duplicate_geometry": "重复图形",
    "panel_without_number": "缺编号",
    "number_without_panel": "编号无面板",
    "number_outside_panel": "编号在面板外",
    "hole_outside_panel": "孔洞在面板外",
    "conflicting_number_in_panel": "编号冲突",
    "suspicious_small_area": "面积过小",
    "non_panel_text": "非编号文字",
    "low_confidence_entity": "低置信度实体",
    "material_conflict": "材料冲突",
    "curve_not_reproduced": "曲线未能保真复写",
    "units_missing": "未声明单位",
    "zero_length_entity": "零长度实体",
    "duplicate_entity": "重复实体",
    "panel_on_default_layer": "面板在 0 层",
}


def write_audit_dxf(
    source_filepath: str | Path,
    issues: list[DrawingIssue],
    output_path: str | Path,
) -> Path:
    """在原始 DXF 上叠加问题标记，并生成问题清单布局。"""
    source_filepath = Path(source_filepath)
    output_path = Path(output_path)
    doc, _auditor = ezdxf.recover.readfile(str(source_filepath))

    severity_layers = {
        "error": ("AUDIT_ERROR", 1),
        "warning": ("AUDIT_WARNING", 2),
        "info": ("AUDIT_INFO", 4),
    }
    for layer_name, color in severity_layers.values():
        if layer_name not in doc.layers:
            doc.layers.add(layer_name, color=color, linetype="CONTINUOUS")

    msp = doc.modelspace()
    marker_radius = {"error": 90.0, "warning": 70.0, "info": 50.0}
    for issue in issues:
        layer_name, _ = severity_layers.get(issue.severity, severity_layers["warning"])
        x, y = issue.coordinates
        radius = marker_radius.get(issue.severity, 70.0)
        msp.add_circle((x, y), radius, dxfattribs={"layer": layer_name})
        marker_text = msp.add_text(
            str(issue.issue_id),
            dxfattribs={"height": 50.0, "layer": layer_name},
        )
        marker_text.set_placement((x, y), align=TextEntityAlignment.MIDDLE_CENTER)

    legend = doc.layouts.new("问题清单")
    legend.add_text(
        "问题清单",
        dxfattribs={"height": 200.0, "layer": "AUDIT_ERROR"},
    ).set_placement((0, 0))
    y_cursor = -350.0
    for issue in issues:
        label = _AUDIT_ISSUE_LABELS.get(issue.type, issue.type)
        line = (
            f"#{issue.issue_id} {label} "
            f"({issue.coordinates[0]:.1f}, {issue.coordinates[1]:.1f}) "
            f"{issue.message}"
        )
        layer_name, _ = severity_layers.get(issue.severity, severity_layers["warning"])
        legend.add_text(
            line,
            dxfattribs={"height": 70.0, "layer": layer_name},
        ).set_placement((0, y_cursor))
        y_cursor -= 110.0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(output_path))
    return output_path
