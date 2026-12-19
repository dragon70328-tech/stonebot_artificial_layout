"""Rule-version-driven lexicographic scoring for nesting candidates.

Algorithms generate complete, already validated candidates.  This module is
the single policy layer that converts candidate geometry and manufacturing
metrics into the objective vector declared by ``RuleVersion`` (V1/W1/L2).
Nesting engines must not reimplement their own cross-candidate preference.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from src.models import NestingResult
from src.rule_contracts import RuleVersion, StrategyPolicyRule
from src.rule_registry import DEFAULT_RULE_REGISTRY


_METRIC_DIGITS = 6
_RATIO_DIGITS = 9


@dataclass(frozen=True)
class LayoutScore:
    """A lower-is-better Python sort key plus the metrics that produced it."""

    policy_id: str
    key: tuple[float | int, ...]
    metrics: dict[str, Any]


def resolve_rule(rule: RuleVersion | None = None) -> RuleVersion:
    """Resolve an explicit task rule or the current process-wide baseline."""
    return rule if rule is not None else DEFAULT_RULE_REGISTRY.active()


def _round(value: float, digits: int = _METRIC_DIGITS) -> float:
    return round(float(value), digits)


def _flatten_metric(
    value: Any,
    direction: str,
) -> tuple[float | int, ...]:
    values = value if isinstance(value, (tuple, list)) else (value,)
    transformed: list[float | int] = []
    for item in values:
        number = round(item) if isinstance(item, int) else _round(item)
        transformed.append(-number if direction == "maximize" else number)
    return tuple(transformed)


def build_layout_score(
    policy: StrategyPolicyRule,
    metrics: Mapping[str, Any],
    *,
    optional_criteria: Sequence[str] = (),
) -> LayoutScore:
    """Build a lexicographic key in the exact order declared by the rule.

    Missing metrics fail closed unless the caller explicitly marks the
    criterion optional because the corresponding process feature is disabled
    or not measured in a legacy compatibility call.
    """
    optional = set(optional_criteria)
    key: list[float | int] = []
    used_metrics: dict[str, Any] = {}
    for objective in policy.objectives:
        criterion = objective.criterion
        value = metrics.get(criterion)
        if value is None:
            if criterion in optional:
                continue
            raise ValueError(
                f"missing required metric {criterion!r} "
                f"for policy {policy.policy_id}"
            )
        used_metrics[criterion] = value
        key.extend(_flatten_metric(value, objective.direction))
    return LayoutScore(
        policy_id=policy.policy_id,
        key=tuple(key),
        metrics=used_metrics,
    )


def placement_sheet_used_area(sheet: Sequence[Any]) -> float:
    return sum(float(placement.part.area) for placement in sheet)


def placement_weakest_sheet_area(sheets: Sequence[Sequence[Any]]) -> float:
    if not sheets:
        return 0.0
    return min(placement_sheet_used_area(sheet) for sheet in sheets)


def placement_compactness(sheets: Sequence[Sequence[Any]]) -> float:
    """Sum of each sheet's highest occupied y-coordinate (lower is tighter)."""
    return sum(
        max(
            (float(placement.poly.bounds[3]) for placement in sheet),
            default=0.0,
        )
        for sheet in sheets
    )


def placement_non_guillotine_sheets(
    sheets: Sequence[Sequence[Any]],
) -> int:
    """Count sheets whose part bounding boxes fail the straight-cut test."""
    from src.rect_nesting import rectangles_are_guillotine

    count = 0
    for sheet in sheets:
        rectangles = []
        for placement in sheet:
            min_x, min_y, max_x, max_y = placement.poly.bounds
            rectangles.append(
                (
                    min_x,
                    min_y,
                    max_x - min_x,
                    max_y - min_y,
                )
            )
        if not rectangles_are_guillotine(rectangles):
            count += 1
    return count


def placement_edge_score(
    sheets: Sequence[Sequence[Any]],
    sheet_w: float,
    sheet_h: float,
    *,
    tol: float = 1.0,
) -> float:
    """Total outer-edge length touching the four sheet boundaries."""
    total = 0.0
    for sheet in sheets:
        for placement in sheet:
            coords = list(placement.poly.exterior.coords)
            for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
                if abs(y0 - y1) <= tol:
                    length = abs(x1 - x0)
                    y = (y0 + y1) / 2.0
                    if y <= tol or abs(y - sheet_h) <= tol:
                        total += length
                elif abs(x0 - x1) <= tol:
                    length = abs(y1 - y0)
                    x = (x0 + x1) / 2.0
                    if x <= tol or abs(x - sheet_w) <= tol:
                        total += length
    return total


def placement_through_cut_score(
    sheets: Sequence[Sequence[Any]],
    *,
    snap_tol: float = 2.0,
) -> float:
    """Total length of near-collinear straight edges shared by a cut line."""
    total = 0.0
    for sheet in sheets:
        for orientation in ("vertical", "horizontal"):
            edges: list[tuple[float, float, float, int]] = []
            for placement in sheet:
                coords = list(placement.poly.exterior.coords)
                for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
                    if (
                        orientation == "vertical"
                        and abs(x0 - x1) <= 0.05
                    ):
                        edges.append(
                            (min(y0, y1), max(y0, y1), x0, id(placement))
                        )
                    elif (
                        orientation == "horizontal"
                        and abs(y0 - y1) <= 0.05
                    ):
                        edges.append(
                            (min(x0, x1), max(x0, x1), y0, id(placement))
                        )
            if len(edges) < 2:
                continue
            edges.sort(key=lambda edge: edge[2])
            clusters: list[list[tuple[float, float, float, int]]] = []
            current = [edges[0]]
            for edge in edges[1:]:
                if edge[2] - current[-1][2] < snap_tol:
                    current.append(edge)
                else:
                    if len(current) >= 2:
                        clusters.append(current)
                    current = [edge]
            if len(current) >= 2:
                clusters.append(current)

            for cluster in clusters:
                owners = {edge[3] for edge in cluster}
                if len(owners) < 2:
                    continue
                total += sum(edge[1] - edge[0] for edge in cluster)
    return total


def placement_manufacturability_score(
    sheets: Sequence[Sequence[Any]],
    sheet_w: float,
    sheet_h: float,
) -> float:
    """Edge contact plus through-cut alignment; larger is more convenient."""
    return (
        placement_edge_score(sheets, sheet_w, sheet_h)
        + placement_through_cut_score(sheets)
    )


def shared_edge_pairing_benefit(sheets: Sequence[Sequence[Any]]) -> float:
    """Total coincident outer-contour length between different parts."""
    total = 0.0
    for sheet in sheets:
        polygons = [placement.poly for placement in sheet]
        for index, polygon in enumerate(polygons):
            for other in polygons[index + 1:]:
                total += float(
                    polygon.boundary.intersection(other.boundary).length
                )
    return total


def placement_metrics(
    sheets: Sequence[Sequence[Any]],
    *,
    sheet_width: float | None = None,
    sheet_height: float | None = None,
    saw_clearance_mm: float | None = None,
    saw_key: tuple[float, ...] | None = None,
    manufacture_score: float | None = None,
    compact: float | None = None,
    include_shared_edges: bool = False,
) -> dict[str, Any]:
    """Extract policy metrics from one complete placement candidate."""
    sheet_count = len(sheets)
    total_part_area = sum(
        float(placement.part.area)
        for sheet in sheets
        for placement in sheet
    )
    metrics: dict[str, Any] = {
        "sheet_count": sheet_count,
        "non_through_cut_sheet_count": placement_non_guillotine_sheets(
            sheets
        ),
        "weakest_sheet_mergeability": -_round(
            placement_weakest_sheet_area(sheets)
        ),
        "compactness": -_round(
            compact if compact is not None else placement_compactness(sheets)
        ),
    }
    if sheet_width is not None and sheet_height is not None:
        sheet_area = float(sheet_width) * float(sheet_height)
        total_sheet_area = sheet_count * sheet_area
        if total_sheet_area > 0:
            metrics["material_yield"] = _round(
                total_part_area / total_sheet_area,
                _RATIO_DIGITS,
            )
        if manufacture_score is not None:
            metrics["edge_and_through_cut_length"] = _round(
                manufacture_score
            )
        elif sheet_area > 0:
            metrics["edge_and_through_cut_length"] = _round(
                placement_manufacturability_score(
                    sheets,
                    float(sheet_width),
                    float(sheet_height),
                )
            )
    elif manufacture_score is not None:
        metrics["edge_and_through_cut_length"] = _round(manufacture_score)

    if saw_key is None and saw_clearance_mm is not None:
        from src.saw_process import saw_ranking_key

        saw_key = saw_ranking_key(sheets, saw_clearance_mm)
    if saw_key is not None:
        # saw_ranking_key is already lower-is-better.  Negating every element
        # gives a maximize-compatible "clearance benefit" under V1.
        metrics["circular_saw_clearance"] = tuple(
            -_round(value) for value in saw_key
        )
    if include_shared_edges:
        metrics["shared_edge_pairing_benefit"] = _round(
            shared_edge_pairing_benefit(sheets)
        )
    return metrics


def score_bridge_placements(
    sheets: Sequence[Sequence[Any]],
    *,
    sheet_width: float | None = None,
    sheet_height: float | None = None,
    saw_clearance_mm: float | None = None,
    saw_key: tuple[float, ...] | None = None,
    manufacture_score: float | None = None,
    compact: float | None = None,
    rule: RuleVersion | None = None,
) -> LayoutScore:
    active_rule = resolve_rule(rule)
    policy = active_rule.strategy_policy_for("bridge")
    metrics = placement_metrics(
        sheets,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        saw_clearance_mm=saw_clearance_mm,
        saw_key=saw_key,
        manufacture_score=manufacture_score,
        compact=compact,
        include_shared_edges=False,
    )
    optional = []
    if sheet_width is None or sheet_height is None:
        optional.append("material_yield")
    if "circular_saw_clearance" not in metrics:
        optional.append("circular_saw_clearance")
    return build_layout_score(
        policy,
        metrics,
        optional_criteria=tuple(optional),
    )


def score_deepnest_placements(
    sheets: Sequence[Sequence[Any]],
    *,
    sheet_width: float,
    sheet_height: float,
    process_class: str = "waterjet_laser",
    rule: RuleVersion | None = None,
) -> LayoutScore:
    active_rule = resolve_rule(rule)
    policy = active_rule.strategy_policy_for(process_class)
    metrics = placement_metrics(
        sheets,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        include_shared_edges=True,
    )
    return build_layout_score(policy, metrics)


def large_sheet_counts_ascending(
    result: NestingResult,
    sizes: Sequence[tuple[float, float]],
) -> tuple[int, ...]:
    """Board counts from largest area to smallest for L2 tie-breaking."""
    normalized = sorted(
        {
            (_round(width), _round(height))
            for width, height in sizes
        },
        key=lambda size: (
            -(size[0] * size[1]),
            -size[0],
            -size[1],
        ),
    )
    counts: list[int] = []
    for width, height in normalized:
        counts.append(
            sum(
                1
                for sheet in result.sheets
                if abs(float(sheet.width) - width) < 1e-6
                and abs(float(sheet.height) - height) < 1e-6
            )
        )
    return tuple(counts)


def result_compactness(result: NestingResult) -> float:
    return sum(
        max(
            (
                float(part.outer_polygon.bounds[3])
                for part in sheet.parts
            ),
            default=0.0,
        )
        for sheet in result.sheets
    )


def list_result_metrics(
    result: NestingResult,
    sizes: Sequence[tuple[float, float]],
) -> dict[str, Any]:
    total_sheet_area = float(result.total_sheet_area)
    metrics: dict[str, Any] = {
        "sheet_count": int(result.total_sheets),
        "total_sheet_area": _round(total_sheet_area),
        "material_yield": (
            _round(
                float(result.total_part_area) / total_sheet_area,
                _RATIO_DIGITS,
            )
            if total_sheet_area > 0
            else 0.0
        ),
        "weakest_sheet_mergeability": -_round(
            min(
                (
                    sum(float(part.area) for part in sheet.parts)
                    for sheet in result.sheets
                ),
                default=0.0,
            )
        ),
        "compactness": -_round(result_compactness(result)),
    }
    counts = large_sheet_counts_ascending(result, sizes)
    if counts:
        # Maximize the preference for avoiding large boards (which, at equal
        # sheet count and area, favours a mix of smaller board sizes).
        metrics["small_sheet_preference"] = tuple(-count for count in counts)
    return metrics


def score_list_result(
    result: NestingResult,
    sizes: Sequence[tuple[float, float]],
    *,
    rule: RuleVersion | None = None,
) -> LayoutScore:
    active_rule = resolve_rule(rule)
    policy = active_rule.strategy_policy_for("multi_size_list")
    return build_layout_score(policy, list_result_metrics(result, sizes))
