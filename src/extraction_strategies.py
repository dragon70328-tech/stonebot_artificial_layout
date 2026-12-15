"""Reusable geometry strategies for project-specific extraction scripts.

这些算子只处理通用几何事实：闭合轮廓、标签锚点、相邻跨度关系。项目规则
（例如具体材料代码、标题关键词或立面分区）保留在画像或薄脚本中，不写进
Core。
"""

from __future__ import annotations

from collections.abc import Iterable

from shapely.geometry import Point, Polygon

from .dxf_reader import extract_closed_entity_candidates

DEFAULT_MATERIAL_PART_TYPES = frozenset(
    {"LWPOLYLINE", "POLYLINE", "CIRCLE"}
)


def closed_polygons_by_handle(
    doc,
    *,
    max_area: float | None = None,
    min_area: float = 0.01,
    entity_types: Iterable[str] | None = DEFAULT_MATERIAL_PART_TYPES,
) -> dict[str, Polygon]:
    """Return closed model-space polygons keyed by entity handle.

    The underlying closed-entity extraction is shared with the main DXF reader;
    this wrapper only filters by area and entity type.
    """
    allowed = set(entity_types) if entity_types is not None else None
    polygons: dict[str, Polygon] = {}
    for item in extract_closed_entity_candidates(
        doc,
        exclude_linetypes=(),
        layer_filter_mode="off",
    ):
        handle = item.get("handle")
        if not handle:
            continue
        if allowed is not None and item.get("entity_type") not in allowed:
            continue
        polygon = item.get("polygon")
        if not isinstance(polygon, Polygon):
            continue
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        if polygon.is_empty or polygon.geom_type != "Polygon":
            continue
        if polygon.area <= min_area:
            continue
        if max_area is not None and polygon.area > max_area:
            continue
        polygons[str(handle)] = polygon
    return polygons


def interval_overlap_ratio(
    a0: float,
    a1: float,
    b0: float,
    b1: float,
) -> float:
    """Return overlap / shorter-span ratio for two one-dimensional spans."""
    intersection = min(a1, b1) - max(a0, b0)
    if intersection <= 0:
        return 0.0
    span = min(a1 - a0, b1 - b0)
    return intersection / span if span > 0 else 0.0


def find_anchor_polygon(
    point: Point,
    polygons: dict[str, Polygon],
    *,
    max_gap: float,
    gap_tolerance: float,
) -> tuple[str, Polygon] | None:
    """Find the polygon directly above a label point within ``max_gap``.

    Among candidates whose x-span contains the label, the smallest vertical
    gap wins; near-ties within ``gap_tolerance`` prefer the larger polygon.
    """
    candidates: list[tuple[float, float, str, Polygon]] = []
    for handle, polygon in polygons.items():
        min_x, min_y, max_x, _max_y = polygon.bounds
        if not (min_x - 1.0 <= point.x <= max_x + 1.0):
            continue
        gap = min_y - point.y
        if 0.0 <= gap <= max_gap:
            candidates.append((gap, round(polygon.area, 3), handle, polygon))
    if not candidates:
        return None
    best_gap = min(candidate[0] for candidate in candidates)
    nearest = [
        candidate
        for candidate in candidates
        if candidate[0] <= best_gap + gap_tolerance
    ]
    _gap, _area, handle, polygon = max(nearest, key=lambda item: item[1])
    return handle, polygon


def grow_adjacent_cell(
    anchor_handle: str,
    polygons: dict[str, Polygon],
    *,
    cell_gap: float,
    overlap_ratio: float,
) -> list[str]:
    """Grow a cell from an anchor polygon via adjacent row/column members."""
    group = {anchor_handle}
    changed = True
    while changed:
        changed = False
        boxes = [polygons[handle].bounds for handle in group]
        gx0 = min(box[0] for box in boxes)
        gx1 = max(box[2] for box in boxes)
        gy0 = min(box[1] for box in boxes)
        gy1 = max(box[3] for box in boxes)
        for handle, polygon in polygons.items():
            if handle in group:
                continue
            min_x, min_y, max_x, max_y = polygon.bounds
            dx = max(gx0 - max_x, min_x - gx1, 0.0)
            dy = max(gy0 - max_y, min_y - gy1, 0.0)
            if max(dx, dy) > cell_gap:
                continue
            same_row = (
                interval_overlap_ratio(gy0, gy1, min_y, max_y)
                >= overlap_ratio
            )
            same_column = (
                interval_overlap_ratio(gx0, gx1, min_x, max_x)
                >= overlap_ratio
            )
            if same_row or same_column:
                group.add(handle)
                changed = True
    return sorted(group)
