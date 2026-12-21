"""Recover true curved outlines stored as DXF/ACIS ``REGION`` entities.

Some CAD exports keep an open straight-segment approximation on the panel
layer and the authoritative closed outline (including circular arcs) in an
ACIS ``REGION``.  When a drawing profile enables ``acis_region_layers``, this
module decodes those regions and replaces the matched open-panel geometry.

The SAB parser in ezdxf predates AutoCAD's ASM BinaryFile4 transform encoding
and does not know the ``ellipse-curve`` record used for circular arcs.  The
narrow compatibility shims below only extend those two formats while keeping
the original parsers for older files unchanged.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from ezdxf import recover
from ezdxf.acis import const as acis_const
from ezdxf.acis import entities as acis_entities
from ezdxf.acis.sab import SabDataLoader
from ezdxf.math import Matrix44, Vec3
from shapely import affinity
from shapely.geometry import Polygon

from src.source_curves import placement_transform, transform_spec

ACIS_ARC_SEGMENTS_MIN = 12
ACIS_ARC_SEGMENTS_MAX = 256
ACIS_ARC_SAGITTA_MM = 0.05
ACIS_MAX_MATCH_DIFF_MM2 = 12_000.0
ACIS_MAX_MATCH_RELATIVE_DIFF = 0.10
ACIS_MAX_BOUNDARY_DEVIATION_MM = 0.2
ACIS_MAX_RELATIVE_AREA_DIFF = 0.001
ACIS_MAX_ARC_CENTER_DIFF_MM = 0.1
ACIS_MAX_ARC_RADIUS_DIFF_MM = 0.1
ACIS_MAX_ARC_ANGLE_DIFF_DEG = 0.01


class RegionCurveFidelityError(RuntimeError):
    """Raised when source REGION curves and generated geometry disagree."""


_ORIGINAL_SAB_READ_TRANSFORM = SabDataLoader.read_transform
_ORIGINAL_ACIS_RESTORE_DATA = acis_entities.AcisEntity.restore_data


def _read_sab_transform(self):
    token = self.data[self.index]
    if token.tag in (
        acis_const.Tags.STR,
        acis_const.Tags.LITERAL_STR,
    ):
        return _ORIGINAL_SAB_READ_TRANSFORM(self)
    vectors = []
    for _ in range(4):
        token = self.data[self.index]
        self.index += 1
        if token.tag not in (
            acis_const.Tags.LOCATION_VEC,
            acis_const.Tags.DIRECTION_VEC,
        ):
            raise acis_const.ParsingError(
                "ASM BinaryFile4 transform must contain four vectors"
            )
        vectors.append(token.value)
    rows = list(vectors[:3])
    translation = vectors[3]
    return [
        rows[0][0], rows[0][1], rows[0][2],
        rows[1][0], rows[1][1], rows[1][2],
        rows[2][0], rows[2][1], rows[2][2],
        translation[0], translation[1], translation[2],
    ]


def _capture_unknown_data(self, loader):
    self._raw_tokens = list(loader.data)


# Apply the narrow format extensions once.  Older SAB transform payloads still
# route through the original ezdxf implementation.
SabDataLoader.read_transform = _read_sab_transform
if acis_entities.AcisEntity.restore_data is not _capture_unknown_data:
    acis_entities.AcisEntity.restore_data = _capture_unknown_data


@dataclass
class RecoveredRegion:
    handle: str
    parts: list[tuple[float, float]]
    arcs: list[dict[str, Any]]
    area: float
    source_segments: int


@dataclass
class RegionCurveRecovery:
    matched: int
    regions: int
    arcs: int
    unmatched_regions: list[str]
    unmatched_parts: list[str]


@dataclass(frozen=True)
class _CurveExpectation:
    """One output GROUP whose geometry must be checked after DXF write."""

    label: str
    group_name: str
    polygon: Polygon | None
    arcs: tuple[tuple[tuple[float, float], float, float, float], ...]


def _walk(node: acis_entities.AcisEntity):
    seen: set[int] = set()

    def visit(current):
        if (
            not isinstance(current, acis_entities.AcisEntity)
            or current.is_none
            or id(current) in seen
        ):
            return
        seen.add(id(current))
        yield current
        for value in vars(current).values():
            if isinstance(value, acis_entities.AcisEntity):
                yield from visit(value)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    yield from visit(item)

    yield from visit(node)


def _apply_transform(matrix: Matrix44, point) -> tuple[float, float]:
    value = matrix.transform(Vec3(*point))
    return float(value.x), float(value.y)


def _ellipse_parameters(curve) -> tuple[
    tuple[float, float, float],
    Vec3,
    Vec3,
    float,
]:
    tokens = getattr(curve, "_raw_tokens", None)
    if not tokens or len(tokens) < 6:
        raise RuntimeError("无法读取 ACIS ellipse-curve 参数")
    values = [token.value for token in tokens]
    center = tuple(float(value) for value in values[1][:3])
    normal = Vec3(*values[2]).normalize()
    major = Vec3(*values[3])
    ratio = float(values[4])
    if abs(ratio - 1.0) > 1e-7:
        raise RuntimeError(
            "当前仅支持 ratio=1 的圆/圆弧 ACIS ellipse-curve，"
            f"实际 ratio={ratio}"
        )
    return center, normal, major, ratio


def _ellipse_point(
    data,
    parameter: float,
    matrix: Matrix44,
) -> tuple[float, float]:
    center, normal, major, ratio = data
    minor = normal.cross(major) * ratio
    local = (
        center[0]
        + major.x * math.cos(parameter)
        + minor.x * math.sin(parameter),
        center[1]
        + major.y * math.cos(parameter)
        + minor.y * math.sin(parameter),
        center[2]
        + major.z * math.cos(parameter)
        + minor.z * math.sin(parameter),
    )
    return _apply_transform(matrix, local)


def _arc_segment_count(radius: float, sweep_radians: float) -> int:
    if radius <= 0.0 or abs(sweep_radians) <= 1e-12:
        return ACIS_ARC_SEGMENTS_MIN
    ratio = max(0.0, min(1.0, 1.0 - ACIS_ARC_SAGITTA_MM / radius))
    max_step = 2.0 * math.acos(ratio)
    count = int(math.ceil(abs(sweep_radians) / max(max_step, 1e-9)))
    return max(
        ACIS_ARC_SEGMENTS_MIN,
        min(ACIS_ARC_SEGMENTS_MAX, count),
    )


def _dxf_arc_spec(
    center: tuple[float, float],
    radius: float,
    samples: list[tuple[float, float]],
) -> dict[str, Any]:
    """Build a CCW DXF ARC that covers the traversal-direction samples."""
    cx, cy = center
    area2 = 0.0
    for index in range(len(samples) - 1):
        x0, y0 = samples[index][0] - cx, samples[index][1] - cy
        x1, y1 = samples[index + 1][0] - cx, samples[index + 1][1] - cy
        area2 += x0 * y1 - x1 * y0
    start_angle = math.degrees(
        math.atan2(samples[0][1] - cy, samples[0][0] - cx)
    ) % 360.0
    end_angle = math.degrees(
        math.atan2(samples[-1][1] - cy, samples[-1][0] - cx)
    ) % 360.0
    if area2 < 0.0:
        start_angle, end_angle = end_angle, start_angle
    return {
        "type": "arc",
        "center": (cx, cy),
        "radius": float(radius),
        "start_angle": round(start_angle, 10),
        "end_angle": round(end_angle, 10),
    }


def _decode_region(entity) -> tuple[list[tuple[float, float]], list[dict[str, Any]]]:
    bodies = acis_entities.load(entity.acis_data)
    if len(bodies) != 1:
        raise RuntimeError(
            f"REGION {entity.dxf.handle} 含有 {len(bodies)} 个 ACIS body"
        )
    body = bodies[0]
    matrix = body.transform.matrix
    nodes = list(_walk(body))
    loops = [node for node in nodes if type(node).__name__ == "Loop"]
    if len(loops) != 1:
        raise RuntimeError(
            f"REGION {entity.dxf.handle} 含有 {len(loops)} 个边界环"
        )
    coedge = loops[0].coedge
    first = coedge
    boundary: list[tuple[float, float]] = []
    arcs: list[dict[str, Any]] = []
    segment_count = 0
    while True:
        segment_count += 1
        edge = coedge.edge
        curve = edge.curve
        if coedge.sense:
            traversal_start = edge.end_vertex
            traversal_end = edge.start_vertex
            start_param = float(edge.end_param)
            end_param = float(edge.start_param)
        else:
            traversal_start = edge.start_vertex
            traversal_end = edge.end_vertex
            start_param = float(edge.start_param)
            end_param = float(edge.end_param)
        start = _apply_transform(
            matrix,
            traversal_start.point.location,
        )
        end = _apply_transform(
            matrix,
            traversal_end.point.location,
        )
        if not boundary:
            boundary.append(start)
        if type(curve).__name__ == "StraightCurve":
            boundary.append(end)
        else:
            ellipse = _ellipse_parameters(curve)
            center_local, _normal, major, _ratio = ellipse
            center = _apply_transform(matrix, center_local)
            radius = float(major.magnitude)
            count = _arc_segment_count(radius, end_param - start_param)
            arc_points = [start]
            for index in range(1, count):
                parameter = start_param + (
                    end_param - start_param
                ) * index / count
                arc_points.append(
                    _ellipse_point(ellipse, parameter, matrix)
                )
            arc_points.append(end)
            check_start = _ellipse_point(ellipse, start_param, matrix)
            check_end = _ellipse_point(ellipse, end_param, matrix)
            if (
                math.dist(check_start, start) > 0.5
                or math.dist(check_end, end) > 0.5
            ):
                raise RuntimeError(
                    f"REGION {entity.dxf.handle} 圆弧端点与顶点不一致"
                )
            boundary.extend(arc_points[1:])
            arcs.append(_dxf_arc_spec(center, radius, arc_points))
        coedge = coedge.next_coedge
        if coedge is first:
            break
    if len(boundary) < 4:
        raise RuntimeError(
            f"REGION {entity.dxf.handle} 边界顶点不足"
        )
    if math.dist(boundary[0], boundary[-1]) > 0.01:
        raise RuntimeError(
            f"REGION {entity.dxf.handle} 解码后未闭合"
        )
    return boundary, arcs


def recover_acis_regions(
    doc,
    *,
    region_layers: Iterable[str],
) -> list[RecoveredRegion]:
    layers = set(region_layers)
    if not layers:
        return []
    recovered = []
    for entity in doc.modelspace():
        if entity.dxftype() != "REGION":
            continue
        layer = str(getattr(entity.dxf, "layer", "") or "")
        if layer not in layers:
            continue
        boundary, arcs = _decode_region(entity)
        polygon = Polygon(boundary)
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        recovered.append(
            RecoveredRegion(
                handle=str(entity.dxf.handle),
                parts=boundary,
                arcs=arcs,
                area=float(polygon.area),
                source_segments=len(arcs),
            )
        )
    return recovered


def attach_acis_region_curves(
    parts_data: list[dict[str, Any]],
    doc,
    *,
    region_layers: Iterable[str],
) -> RegionCurveRecovery:
    """Replace open-polyline approximations with matched true REGION curves."""
    recovered = recover_acis_regions(
        doc,
        region_layers=region_layers,
    )
    if not recovered:
        return RegionCurveRecovery(0, 0, 0, [], [])

    open_parts = [
        part
        for part in parts_data
        if float(part.get("closure_gap", 0.0) or 0.0) > 0.01
        and not part.get("outer_arcs")
        and not part.get("outer_polyline")
        and not part.get("outer_shape")
        and not part.get("outer_curve")
    ]
    used_parts: set[int] = set()
    unmatched_regions: list[str] = []
    matched = 0
    arc_count = 0
    for region in recovered:
        region_polygon = Polygon(region.parts)
        if not region_polygon.is_valid:
            region_polygon = region_polygon.buffer(0)
        best = None
        for index, part in enumerate(open_parts):
            if index in used_parts:
                continue
            source_polygon = part.get("outer_polygon")
            if source_polygon is None:
                continue
            difference = float(
                region_polygon.symmetric_difference(source_polygon).area
            )
            relative = difference / max(region.area, 1.0)
            if (
                difference > ACIS_MAX_MATCH_DIFF_MM2
                or relative > ACIS_MAX_MATCH_RELATIVE_DIFF
            ):
                continue
            key = (difference, str(part.get("outer_handle") or ""))
            if best is None or key < best[0]:
                best = (key, index, part, relative)
        if best is None:
            unmatched_regions.append(region.handle)
            continue
        (difference, _handle), index, part, relative = best
        if (
            difference > ACIS_MAX_MATCH_DIFF_MM2
            or relative > ACIS_MAX_MATCH_RELATIVE_DIFF
        ):
            unmatched_regions.append(region.handle)
            continue
        polygon = region_polygon.buffer(0)
        used_parts.add(index)
        matched += 1
        arc_count += len(region.arcs)
        part["outer_polygon"] = polygon
        part["polygon"] = polygon
        part["area"] = float(polygon.area)
        part["centroid"] = (
            float(polygon.centroid.x),
            float(polygon.centroid.y),
        )
        part["closure_gap"] = 0.0
        part["outer_shape"] = None
        part["outer_arcs"] = list(region.arcs)
        part["outer_polyline"] = None
        part["outer_curve"] = None
        part["acis_region_handle"] = region.handle
        part["acis_curve_source"] = True
        part["source"] = "acis_region"
    unmatched_parts = [
        str(part.get("outer_handle") or "")
        for index, part in enumerate(open_parts)
        if index not in used_parts
    ]
    if unmatched_regions or unmatched_parts:
        raise RegionCurveFidelityError(
            "ACIS REGION 与原开放折线未一一匹配："
            f"区域 {len(unmatched_regions)} 个"
            f"（{', '.join(unmatched_regions[:10])}），"
            f"零件 {len(unmatched_parts)} 个"
            f"（{', '.join(unmatched_parts[:10])}）"
        )
    return RegionCurveRecovery(
        matched=matched,
        regions=len(recovered),
        arcs=arc_count,
        unmatched_regions=unmatched_regions,
        unmatched_parts=unmatched_parts,
    )


def _same_point(
    left: tuple[float, float],
    right: tuple[float, float],
    tolerance: float = 0.05,
) -> bool:
    return math.dist(left, right) <= tolerance


def _sample_dxf_arc(
    center: tuple[float, float],
    radius: float,
    start_angle: float,
    end_angle: float,
) -> list[tuple[float, float]]:
    span = (end_angle - start_angle) % 360.0
    if span <= 1e-12:
        span = 360.0
    count = _arc_segment_count(radius, math.radians(span))
    points = []
    for index in range(count + 1):
        angle = math.radians(start_angle + span * index / count)
        points.append(
            (
                center[0] + radius * math.cos(angle),
                center[1] + radius * math.sin(angle),
            )
        )
    return points


def _outer_polygon_from_output_entities(
    entities,
    label: str,
) -> tuple[Polygon | None, list[str]]:
    edges: list[list[tuple[float, float]]] = []
    issues: list[str] = []
    for entity in entities:
        if (
            entity.dxftype() == "ARC"
            and entity.dxf.layer == "OUTER"
        ):
            edges.append(
                _sample_dxf_arc(
                    (float(entity.dxf.center.x), float(entity.dxf.center.y)),
                    float(entity.dxf.radius),
                    float(entity.dxf.start_angle),
                    float(entity.dxf.end_angle),
                )
            )
        elif (
            entity.dxftype() == "LWPOLYLINE"
            and entity.dxf.layer == "OUTER"
        ):
            points = [
                (float(x), float(y))
                for x, y in entity.get_points("xy")
            ]
            if len(points) >= 2:
                edges.append(points)
    if not edges:
        return None, [f"{label}: 输出 GROUP 没有 OUTER 边界实体"]
    # ARC samples are CCW; traverse line runs and arcs as an undirected loop.
    start = edges[0]
    remaining = list(range(1, len(edges)))
    chain = list(start)
    while remaining:
        tail = chain[-1]
        match = None
        for index in remaining:
            edge = edges[index]
            if _same_point(edge[0], tail):
                match = (index, edge)
                break
            if _same_point(edge[-1], tail):
                match = (index, list(reversed(edge)))
                break
        if match is None:
            issues.append(
                f"{label}: OUTER 圆弧/折线在 {tail} 处断开"
            )
            return None, issues
        index, oriented = match
        remaining.remove(index)
        chain.extend(oriented[1:])
    if not _same_point(chain[0], chain[-1]):
        issues.append(
            f"{label}: OUTER 闭合环首尾相差 "
            f"{math.dist(chain[0], chain[-1]):.4f}mm"
        )
        return None, issues
    polygon = Polygon(chain[:-1])
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    if polygon.is_empty or polygon.geom_type != "Polygon":
        return None, issues + [f"{label}: 输出 OUTER 无法组成单一闭合轮廓"]
    return polygon, issues


def _arc_definition(spec: dict[str, Any]):
    center = spec.get("center") or (0.0, 0.0)
    return (
        (float(center[0]), float(center[1])),
        float(spec["radius"]),
        float(spec["start_angle"]),
        float(spec["end_angle"]),
    )


def _arc_matches(actual, expected) -> bool:
    ac, ar, astart, aend = actual
    ec, er, estart, eend = expected
    if math.dist(ac, ec) > ACIS_MAX_ARC_CENTER_DIFF_MM:
        return False
    if abs(ar - er) > ACIS_MAX_ARC_RADIUS_DIFF_MM:
        return False
    start_delta = abs((astart - estart + 180.0) % 360.0 - 180.0)
    end_delta = abs((aend - eend + 180.0) % 360.0 - 180.0)
    return (
        start_delta <= ACIS_MAX_ARC_ANGLE_DIFF_DEG
        and end_delta <= ACIS_MAX_ARC_ANGLE_DIFF_DEG
    )


def _reserve_group_name(part: Any, reserved: set[str]) -> str:
    """Mirror ``dxf_writer._create_part_group`` deterministic naming."""
    base_name = f"PART_{getattr(part, 'number', '') or 'PART'}"
    name = base_name
    suffix = 2
    while name in reserved:
        name = f"{base_name}_{suffix}"
        suffix += 1
    reserved.add(name)
    return name


def _outer_arc_specs(part: Any) -> list[dict[str, Any]]:
    return [
        spec
        for spec in (getattr(part, "outer_arcs", None) or [])
        if isinstance(spec, dict) and spec.get("type") == "arc"
    ]


def _validate_curve_expectations(
    output_path: str | Path,
    expectations: list[_CurveExpectation],
    *,
    expected_arc_total: int,
    initial_issues: Iterable[str] = (),
) -> list[str]:
    issues = list(initial_issues)
    doc, auditor = recover.readfile(str(output_path))
    if auditor.has_errors:
        return issues + [
            f"ACIS 曲线输出 DXF 恢复错误 {len(auditor.errors)} 个",
        ]
    by_handle = {
        entity.dxf.handle: entity
        for entity in doc.modelspace()
    }
    groups = dict(doc.groups)
    for expectation in expectations:
        group = groups.get(expectation.group_name)
        if group is None:
            issues.append(
                f"{expectation.label}: 输出缺少 GROUP "
                f"{expectation.group_name}"
            )
            continue
        entities = [
            by_handle[handle]
            for handle in group.handles()
            if handle in by_handle
        ]
        actual_arcs = [
            (
                (float(entity.dxf.center.x), float(entity.dxf.center.y)),
                float(entity.dxf.radius),
                float(entity.dxf.start_angle),
                float(entity.dxf.end_angle),
            )
            for entity in entities
            if entity.dxftype() == "ARC"
            and entity.dxf.layer == "OUTER"
        ]
        if len(actual_arcs) != len(expectation.arcs):
            issues.append(
                f"{expectation.label}: 真 ARC 数量不一致，"
                f"源 {len(expectation.arcs)} / 输出 {len(actual_arcs)}"
            )
        else:
            unused = list(actual_arcs)
            for expected in expectation.arcs:
                match_index = next(
                    (
                        index
                        for index, actual in enumerate(unused)
                        if _arc_matches(actual, expected)
                    ),
                    None,
                )
                if match_index is None:
                    issues.append(
                        f"{expectation.label}: "
                        "圆弧圆心/半径/起止角与源 REGION 不一致"
                    )
                else:
                    unused.pop(match_index)
        output_polygon, topology_issues = (
            _outer_polygon_from_output_entities(
                entities,
                expectation.label,
            )
        )
        issues.extend(topology_issues)
        expected_polygon = expectation.polygon
        if output_polygon is None or expected_polygon is None:
            continue
        expected_area = float(expected_polygon.area)
        actual_area = float(output_polygon.area)
        relative_area = abs(actual_area - expected_area) / max(
            expected_area,
            1.0,
        )
        if relative_area > ACIS_MAX_RELATIVE_AREA_DIFF:
            issues.append(
                f"{expectation.label}: 输出面积 "
                f"{actual_area:.3f} 与源 REGION "
                f"{expected_area:.3f} 相对误差 {relative_area:.6f}"
            )
        deviation = float(
            output_polygon.boundary.hausdorff_distance(
                expected_polygon.boundary
            )
        )
        if deviation > ACIS_MAX_BOUNDARY_DEVIATION_MM:
            issues.append(
                f"{expectation.label}: 输出边界与源 REGION 最大偏差 "
                f"{deviation:.4f}mm，超过 "
                f"{ACIS_MAX_BOUNDARY_DEVIATION_MM}mm"
            )
    actual_arc_total = sum(
        1
        for entity in doc.modelspace()
        if entity.dxftype() == "ARC"
        and entity.dxf.layer == "OUTER"
    )
    if actual_arc_total != expected_arc_total:
        issues.append(
            f"全图 ARC 总数不一致，源 {expected_arc_total} / "
            f"输出 {actual_arc_total}"
        )
    return issues


def validate_numbered_dxf_curve_fidelity(
    output_path: str | Path,
    parts: Iterable[Any],
) -> list[str]:
    """Post-write geometry gate for parts recovered from source REGIONs.

    The written DXF is reopened and every ARC/LWPOLYLINE boundary is compared
    against the authoritative source REGION polygon carried by ``Part``.
    Counts or endpoint closure alone never count as a pass.
    """
    part_list = list(parts)
    if not any(
        bool(getattr(part, "acis_curve_source", False))
        for part in part_list
    ):
        return []
    reserved: set[str] = set()
    expectations: list[_CurveExpectation] = []
    expected_arc_total = 0
    for part in part_list:
        group_name = _reserve_group_name(part, reserved)
        arc_specs = _outer_arc_specs(part)
        expected_arc_total += len(arc_specs)
        if not bool(getattr(part, "acis_curve_source", False)):
            continue
        label = str(getattr(part, "number", "") or "")
        expectations.append(
            _CurveExpectation(
                label=label,
                group_name=group_name,
                polygon=(
                    getattr(part, "source_outer_polygon", None)
                    or getattr(part, "outer_polygon", None)
                ),
                arcs=tuple(_arc_definition(spec) for spec in arc_specs),
            )
        )
    return _validate_curve_expectations(
        output_path,
        expectations,
        expected_arc_total=expected_arc_total,
    )


def validate_nested_dxf_curve_fidelity(
    output_path: str | Path,
    result: Any,
    sheet_offsets: Iterable[tuple[float, float]],
) -> list[str]:
    """Post-write ACIS geometry gate for a complete nested DXF result.

    Each ACIS part is checked in its final placed coordinate system, including
    both the rigid placement transform and the sheet's grid offset in the
    multi-sheet DXF. The writer supplies the exact offsets used for layout so
    this validator never duplicates layout constants.
    """
    sheets = list(getattr(result, "sheets", None) or [])
    offsets = [
        (float(offset[0]), float(offset[1]))
        for offset in sheet_offsets
    ]
    if len(offsets) != len(sheets):
        return [
            "排板 DXF 曲线校验失败："
            f"大板数 {len(sheets)} 与坐标偏移数 {len(offsets)} 不一致",
        ]
    if not any(
        bool(getattr(part, "acis_curve_source", False))
        for sheet in sheets
        for part in sheet.parts
    ):
        return []

    reserved: set[str] = set()
    expectations: list[_CurveExpectation] = []
    initial_issues: list[str] = []
    expected_arc_total = 0
    for sheet, (ox, oy) in zip(sheets, offsets):
        for part in sheet.parts:
            group_name = _reserve_group_name(part, reserved)
            arc_specs = _outer_arc_specs(part)
            expected_arc_total += len(arc_specs)
            if not bool(getattr(part, "acis_curve_source", False)):
                continue
            raw_label = str(getattr(part, "number", "") or "")
            label = f"Sheet {sheet.index} {raw_label}"
            polygon = getattr(part, "outer_polygon", None)
            placed_polygon = (
                affinity.translate(polygon, xoff=ox, yoff=oy)
                if polygon is not None
                else None
            )
            transform = placement_transform(part)
            expected_arcs: list[
                tuple[tuple[float, float], float, float, float]
            ] = []
            if arc_specs and transform is None:
                initial_issues.append(
                    f"{label}: 无法从源外轮廓反推排板落位变换"
                )
            elif transform is not None:
                degrees, origin, dx, dy = transform
                for spec in arc_specs:
                    moved = transform_spec(
                        spec,
                        degrees=degrees,
                        origin=origin,
                        dx=dx + ox,
                        dy=dy + oy,
                    )
                    expected_arcs.append(_arc_definition(moved))
            expectations.append(
                _CurveExpectation(
                    label=label,
                    group_name=group_name,
                    polygon=placed_polygon,
                    arcs=tuple(expected_arcs),
                )
            )
    return _validate_curve_expectations(
        output_path,
        expectations,
        expected_arc_total=expected_arc_total,
        initial_issues=initial_issues,
    )


__all__ = [
    "RegionCurveFidelityError",
    "RegionCurveRecovery",
    "attach_acis_region_curves",
    "recover_acis_regions",
    "validate_nested_dxf_curve_fidelity",
    "validate_numbered_dxf_curve_fidelity",
]
