"""Optional common-edge pairing pre-pass for repeated identical panels.

This module keeps the original nesting engines unchanged.  When enabled, it
builds 180-degree shared-edge pair modules for congruent outer polygons, then
nests those modules together with leftover singles using the DeepNest-style
bottom-left fill helpers.  First-part-left-edge is preserved by always starting
a sheet with a single panel (splitting a pair when no single is available).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

import shapely
from shapely import affinity
from shapely.geometry import Point
from shapely.strtree import STRtree

from src.models import Part, Sheet, NestingResult
from src.deepnest_engine import (
    _first_part_left_placement,
    _find_placement,
    _make_sort_key,
    _ARBITRARY_ROTATION_STEP,
)
from src.nesting import validate_nesting
from src.nesting_policy import (
    resolve_rule,
    score_deepnest_placements,
)
from src.rule_contracts import RuleVersion

EPS = 1e-6


@dataclass
class PairingUnit:
    outer_polygon: object
    area: float
    local_parts: list[Part]
    number: str


def _shape_signature(poly, decimals: int = 3):
    coords = list(poly.exterior.coords)[:-1]
    n = len(coords)
    if n < 3:
        return None

    signed_area = sum(
        coords[i][0] * coords[(i + 1) % n][1]
        - coords[(i + 1) % n][0] * coords[i][1]
        for i in range(n)
    )
    if signed_area < 0:
        coords = coords[::-1]

    pairs = []
    for i in range(n):
        x0, y0 = coords[i]
        x1, y1 = coords[(i + 1) % n]
        x2, y2 = coords[(i + 2) % n]
        edge_len = math.hypot(x1 - x0, y1 - y0)
        a1 = math.atan2(y1 - y0, x1 - x0)
        a2 = math.atan2(y2 - y1, x2 - x1)
        turn = math.degrees((a2 - a1) % (2 * math.pi))
        pairs.append((round(edge_len, decimals), round(turn, decimals)))

    def rotations(seq):
        return [seq[i:] + seq[:i] for i in range(len(seq))]

    candidates = rotations(pairs) + rotations(list(reversed(pairs)))
    return tuple(min(candidates))


def _edges(poly):
    coords = list(poly.exterior.coords)
    return [(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]


def _edge_len(edge):
    (x0, y0), (x1, y1) = edge
    return math.hypot(x1 - x0, y1 - y0)


def _longest_edge(poly):
    return max(_edges(poly), key=_edge_len)


def _edge_midpoint(edge):
    (x0, y0), (x1, y1) = edge
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def _best_pair_edge_index(poly) -> tuple[int, float]:
    """Choose the 180-degree common-edge pair with the best rectangularity.

    The former implementation always picked the longest edge.  Some shapes
    (for example the small trapezoid family) pair into an exact rectangle on a
    different edge, while the longest-edge pair remains an irregular block.
    """
    edges = _edges(poly)
    best_index = 0
    best_fill = -1.0
    for index, edge in enumerate(edges):
        reflected = affinity.rotate(
            poly,
            180.0,
            origin=_edge_midpoint(edge),
        )
        try:
            module = shapely.union(poly, reflected, grid_size=0.001)
        except Exception:
            continue
        if module.geom_type != "Polygon" or module.is_empty:
            continue
        minx, miny, maxx, maxy = module.bounds
        box_area = max((maxx - minx) * (maxy - miny), 1e-9)
        fill = float(module.area) / box_area
        if fill > best_fill + 1e-9:
            best_fill = fill
            best_index = index
    return best_index, best_fill


def _single_unit(part: Part) -> PairingUnit:
    return PairingUnit(
        outer_polygon=part.outer_polygon,
        area=part.area,
        local_parts=[part],
        number=part.number,
    )


def _build_pair_unit(
    a: Part,
    b: Part,
    *,
    pair_edge_index: int | None = None,
    snap_to_grid: bool = True,
) -> PairingUnit | None:
    """Return a 180-degree shared-edge module, or None if the pair is unsafe."""
    edges_a = _edges(a.outer_polygon)
    if not edges_a:
        return None
    if pair_edge_index is None:
        pair_edge_index, _fill = _best_pair_edge_index(a.outer_polygon)
    if pair_edge_index < 0 or pair_edge_index >= len(edges_a):
        return None
    edge_a = edges_a[pair_edge_index]
    mid_a = _edge_midpoint(edge_a)
    q_outer = affinity.rotate(a.outer_polygon, 180.0, origin=mid_a)

    # Only pair when the two outer polygons are translations of the same shape.
    delta = (
        b.outer_polygon.centroid.x - a.outer_polygon.centroid.x,
        b.outer_polygon.centroid.y - a.outer_polygon.centroid.y,
    )
    edges_b = _edges(b.outer_polygon)
    if pair_edge_index >= len(edges_b):
        return None
    edge_b = edges_b[pair_edge_index]
    mid_b = _edge_midpoint(edge_b)
    test_outer = affinity.translate(
        affinity.rotate(b.outer_polygon, 180.0, origin=mid_b),
        xoff=-delta[0],
        yoff=-delta[1],
    )
    if test_outer.distance(q_outer) > 2.0:
        return None

    snap_precision = 0.001
    local_a_outer = a.outer_polygon
    local_b_outer = test_outer
    try:
        module_outer = a.outer_polygon.union(test_outer)
        if module_outer.geom_type != "Polygon" and snap_to_grid:
            # Source vertices from identical DXF instances can differ by a few
            # microns.  Raw Shapely unions then leave two almost-touching
            # shells, so snap both local geometries and the module to the same
            # 0.001 mm grid before merging the intended common edge.
            local_a_outer = shapely.set_precision(
                a.outer_polygon,
                snap_precision,
            )
            local_b_outer = shapely.set_precision(
                test_outer,
                snap_precision,
            )
            module_outer = shapely.union(
                local_a_outer,
                local_b_outer,
                grid_size=snap_precision,
            )
        elif module_outer.geom_type != "Polygon":
            return None
    except Exception:
        # Degenerate near-congruent shapes may make the Boolean union fail.
        # Pairing is an optional optimisation, so fall back to singles.
        return None
    # A valid 180-degree common-edge pair must form one connected Polygon.
    # Near-congruent shapes can pass the distance tolerance above yet still
    # leave a microscopic gap; their union is a MultiPolygon and cannot be
    # consumed by the downstream single-contour placement helpers. Fail back
    # to two independent single parts instead of producing a broken module.
    if module_outer.geom_type != "Polygon" or module_outer.is_empty:
        return None
    # The sub-millimetre union grid can move a shared boundary by up to
    # ~0.001 mm relative to the unsnapped source parts.  Expand the placement
    # envelope by a negligible 0.01 mm so both real contours remain strictly
    # inside it; otherwise two modules can be placed on a 0.001 mm-rounded
    # common edge and the final unsnapped parts overlap by a few square
    # micrometres.
    if snap_to_grid:
        module_outer = module_outer.buffer(0.01, join_style=2)

    def local_transform(geom):
        geom = affinity.rotate(geom, 180.0, origin=mid_b)
        return affinity.translate(geom, xoff=-delta[0], yoff=-delta[1])

    local_a_polygon = a.polygon
    local_a_holes = list(a.holes)
    local_b_polygon = local_transform(b.polygon)
    local_b_holes = [local_transform(h) for h in b.holes]
    if local_a_outer is not a.outer_polygon:
        local_a_polygon = shapely.set_precision(
            local_a_polygon,
            snap_precision,
        )
        local_a_holes = [
            shapely.set_precision(hole, snap_precision)
            for hole in local_a_holes
        ]
        local_b_polygon = shapely.set_precision(
            local_b_polygon,
            snap_precision,
        )
        local_b_holes = [
            shapely.set_precision(hole, snap_precision)
            for hole in local_b_holes
        ]
        local_a_outer = shapely.set_precision(
            local_a_outer,
            snap_precision,
        )
    local_a = Part(
        id=a.id,
        number=a.number,
        polygon=local_a_polygon,
        outer_polygon=local_a_outer,
        holes=local_a_holes,
        original_number=a.original_number,
        material_group=a.material_group,
        packing_group=a.packing_group,
        material_column=a.material_column,
        group_id=a.group_id,
        area=a.area,
        label_position=a.label_position,
        outer_shape=a.outer_shape,
        outer_arcs=list(a.outer_arcs or []),
        hole_shapes=list(a.hole_shapes or []),
        outer_polyline=a.outer_polyline,
        outer_curve=a.outer_curve,
        acis_curve_source=a.acis_curve_source,
        acis_region_handle=a.acis_region_handle,
        thickness_mm=a.thickness_mm,
        thickness_source=a.thickness_source,
        source_outer_polygon=a.outer_polygon,
        placement_rot=0.0,
        allowed_rotations=a.allowed_rotations,
    )
    label_b = local_transform(Point(b.label_position))
    local_b = Part(
        id=b.id,
        number=b.number,
        polygon=local_b_polygon,
        outer_polygon=local_b_outer,
        holes=local_b_holes,
        original_number=b.original_number,
        material_group=b.material_group,
        packing_group=b.packing_group,
        material_column=b.material_column,
        group_id=b.group_id,
        area=b.area,
        label_position=(label_b.x, label_b.y),
        outer_shape=b.outer_shape,
        outer_arcs=list(b.outer_arcs or []),
        hole_shapes=list(b.hole_shapes or []),
        outer_polyline=b.outer_polyline,
        outer_curve=b.outer_curve,
        acis_curve_source=b.acis_curve_source,
        acis_region_handle=b.acis_region_handle,
        thickness_mm=b.thickness_mm,
        thickness_source=b.thickness_source,
        source_outer_polygon=b.outer_polygon,
        placement_rot=180.0,
        allowed_rotations=b.allowed_rotations,
    )

    return PairingUnit(
        outer_polygon=module_outer,
        area=a.area + b.area,
        local_parts=[local_a, local_b],
        number=f"PAIR:{a.number}|{b.number}",
    )


def build_pairing_units(
    parts: list[Part],
    *,
    edge_strategy: str = "longest",
    snap_to_grid: bool = True,
) -> list[PairingUnit]:
    clusters = defaultdict(list)
    for part in parts:
        clusters[_shape_signature(part.outer_polygon)].append(part)

    units: list[PairingUnit] = []
    for items in clusters.values():
        if edge_strategy == "rectangular":
            pair_edge_index, _fill = _best_pair_edge_index(
                items[0].outer_polygon
            )
        else:
            edges = _edges(items[0].outer_polygon)
            pair_edge_index = max(
                range(len(edges)),
                key=lambda index: _edge_len(edges[index]),
            )
        pair_count = len(items) // 2
        for i in range(pair_count):
            a = items[2 * i]
            b = items[2 * i + 1]
            unit = _build_pair_unit(
                a,
                b,
                pair_edge_index=pair_edge_index,
                snap_to_grid=snap_to_grid,
            )
            if unit is None:
                units.append(_single_unit(a))
                units.append(_single_unit(b))
            else:
                units.append(unit)
        if len(items) % 2:
            units.append(_single_unit(items[-1]))
    return units


def _greedy_pairing_units(
    units: list[PairingUnit],
    sheet_w: float,
    sheet_h: float,
    cache: dict,
    rotations: tuple,
    arbitrary_rotation: bool,
    rotation_step: float,
    first_part_left_edge: bool,
    sort_key,
) -> list:
    remaining = sorted(units, key=sort_key)
    sheets: list[list] = []

    while remaining:
        cur = []
        geoms = []
        tree = None
        nxt = []

        if first_part_left_edge:
            single_idx = next(
                (i for i, u in enumerate(remaining) if len(u.local_parts) == 1),
                None,
            )
            if single_idx is None:
                pair_idx = next(
                    (i for i, u in enumerate(remaining) if len(u.local_parts) > 1),
                    None,
                )
                if pair_idx is None:
                    raise RuntimeError("pairing units exhausted unexpectedly")
                pair = remaining.pop(pair_idx)
                first = _single_unit(pair.local_parts[0])
                remaining.append(_single_unit(pair.local_parts[1]))
            else:
                first = remaining.pop(single_idx)

            placement = _first_part_left_placement(
                first, sheet_w, sheet_h, rotations, arbitrary_rotation
            )
            if placement is None:
                placement = _find_placement(
                    first, geoms, tree, sheet_w, sheet_h,
                    cache, rotations, arbitrary_rotation, rotation_step,
                )
            if placement is None:
                raise RuntimeError(f"first single cannot fit: {first.number}")
            cur.append(placement)
            geoms.append(placement.poly)
            tree = STRtree(geoms)

        for unit in remaining:
            placement = _find_placement(
                unit, geoms, tree, sheet_w, sheet_h,
                cache, rotations, arbitrary_rotation, rotation_step,
            )
            if placement is None:
                nxt.append(unit)
                continue
            cur.append(placement)
            geoms.append(placement.poly)
            tree = STRtree(geoms)

        if not cur:
            numbers = [u.number for u in remaining]
            raise ValueError(f"cannot place pairing units: {numbers}")
        sheets.append(cur)
        remaining = nxt

    return sheets


def _shape_first_sort_key(
    units: list[PairingUnit],
    *,
    cluster_order: str,
    within_order: str,
    seed: int,
):
    """Sort pairing units by shape family, then by a deterministic size key."""
    clusters: dict[object, list[PairingUnit]] = defaultdict(list)
    for unit in units:
        clusters[_shape_signature(unit.outer_polygon)].append(unit)

    def envelope_area(unit: PairingUnit) -> float:
        minx, miny, maxx, maxy = unit.outer_polygon.bounds
        return max((maxx - minx) * (maxy - miny), 1.0)

    def cluster_key(signature):
        members = clusters[signature]
        total_area = sum(unit.area for unit in members)
        if cluster_order == "count":
            return (-len(members), -total_area, signature)
        if cluster_order == "envelope":
            return (
                -sum(envelope_area(unit) for unit in members),
                -len(members),
                signature,
            )
        return (-total_area, -len(members), signature)

    ordered_signatures = sorted(clusters, key=cluster_key)
    cluster_rank = {
        signature: rank
        for rank, signature in enumerate(ordered_signatures)
    }
    within_sort = _make_sort_key(within_order, seed)
    signature_by_id = {
        id(unit): _shape_signature(unit.outer_polygon)
        for unit in units
    }
    return lambda unit: (
        cluster_rank[signature_by_id[id(unit)]],
        within_sort(unit),
        unit.number,
    )


def _materialize_pairing(
    sheets_pl: list,
    sheet_w: float,
    sheet_h: float,
    thickness: float,
    unit: str,
    total_parts: int,
) -> NestingResult:
    sheets = []
    for index, placements in enumerate(sheets_pl, start=1):
        sheet = Sheet(index=index, width=sheet_w, height=sheet_h,
                      thickness=thickness)
        for pl in placements:
            pairing_unit = pl.part
            origin = pairing_unit.outer_polygon.centroid
            origin_pt = (origin.x, origin.y)
            if pl.rot:
                rotated_unit = affinity.rotate(
                    pairing_unit.outer_polygon, pl.rot, origin=origin_pt
                )
            else:
                rotated_unit = pairing_unit.outer_polygon
            ox = pl.poly.bounds[0] - rotated_unit.bounds[0]
            oy = pl.poly.bounds[1] - rotated_unit.bounds[1]

            def transform(geom):
                geom = (
                    affinity.rotate(geom, pl.rot, origin=origin_pt)
                    if pl.rot else geom
                )
                return affinity.translate(geom, xoff=ox, yoff=oy)

            for local in pairing_unit.local_parts:
                label = transform(Point(local.label_position))
                placed = Part(
                    id=local.id,
                    number=local.number,
                    polygon=transform(local.polygon),
                    outer_polygon=transform(local.outer_polygon),
                    holes=[transform(h) for h in local.holes],
                    original_number=local.original_number,
                    material_group=local.material_group,
                    packing_group=local.packing_group,
                    material_column=local.material_column,
                    group_id=local.group_id,
                    area=local.area,
                    label_position=(label.x, label.y),
                    outer_shape=local.outer_shape,
                    outer_arcs=list(local.outer_arcs or []),
                    hole_shapes=list(local.hole_shapes or []),
                    outer_polyline=local.outer_polyline,
                    outer_curve=local.outer_curve,
                    acis_curve_source=local.acis_curve_source,
                    acis_region_handle=local.acis_region_handle,
                    thickness_mm=local.thickness_mm,
                    thickness_source=local.thickness_source,
                    source_outer_polygon=(
                        local.source_outer_polygon
                        or local.outer_polygon
                    ),
                    placement_rot=(
                        float(local.placement_rot or 0.0)
                        + float(pl.rot or 0.0)
                    )
                    % 360.0,
                    allowed_rotations=local.allowed_rotations,
                )
                sheet.parts.append(placed)
        sheets.append(sheet)

    total_part_area = sum(p.area for sheet in sheets for p in sheet.parts)
    total_sheet_area = sum(s.total_area for s in sheets)
    return NestingResult(
        sheets=sheets,
        unit=unit,
        total_parts=total_parts,
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )


def nest_parts_deepnest_paired(
    parts: list[Part],
    sheet_width: float,
    sheet_height: float,
    sheet_thickness: float,
    unit: str = "metric",
    trials: int = 1,
    seed: int = 0,
    rotations: tuple = (0, 90, 180, 270),
    arbitrary_rotation: bool = False,
    first_part_left_edge: bool = False,
    rotation_step: float = _ARBITRARY_ROTATION_STEP,
    progress=None,
    rule: RuleVersion | None = None,
    process_class: str = "waterjet_laser",
    edge_strategy: str = "longest",
    shape_first: bool = False,
    pairing_strategy: str = "adaptive",
    snap_to_grid: bool = False,
) -> NestingResult:
    if not parts:
        raise ValueError("paired DeepNest nesting requires at least one part")

    active_rule = resolve_rule(rule)
    units = build_pairing_units(
        parts,
        edge_strategy=edge_strategy,
        snap_to_grid=snap_to_grid,
    )
    cache: dict = {}
    shape_first_specs = [
        ("total", "area"),
        ("count", "area"),
        ("total", "short"),
        ("envelope", "long"),
    ]
    legacy_orders = ("area", "short", "long", "jitter")
    strategy = str(pairing_strategy or "").casefold()
    if shape_first:
        strategy = "shape_first"
    if strategy not in {"legacy", "shape_first", "adaptive"}:
        raise ValueError(
            "pairing_strategy must be legacy, shape_first or adaptive"
        )
    trials_n = max(1, int(trials))
    if strategy == "adaptive":
        candidate_specs = [
            (index, "legacy", legacy_orders[index % len(legacy_orders)])
            for index in range(trials_n)
        ] + [
            (index, "shape_first", shape_first_specs[
                index % len(shape_first_specs)
            ])
            for index in range(trials_n)
        ]
    elif strategy == "shape_first":
        candidate_specs = [
            (index, "shape_first", shape_first_specs[
                index % len(shape_first_specs)
            ])
            for index in range(trials_n)
        ]
    else:
        candidate_specs = [
            (index, "legacy", legacy_orders[index % len(legacy_orders)])
            for index in range(trials_n)
        ]
    best_pl = None
    best_key = None

    for trial, candidate_strategy, order_spec in candidate_specs:
        if candidate_strategy == "shape_first":
            cluster_order, within_order = order_spec
            sort_key = _shape_first_sort_key(
                units,
                cluster_order=cluster_order,
                within_order=within_order,
                seed=seed + trial,
            )
        else:
            sort_key = _make_sort_key(
                str(order_spec),
                seed + trial,
            )
        sheets_pl = _greedy_pairing_units(
            units, sheet_width, sheet_height, cache,
            rotations, arbitrary_rotation, rotation_step,
            first_part_left_edge, sort_key,
        )
        key = score_deepnest_placements(
            sheets_pl,
            sheet_width=sheet_width,
            sheet_height=sheet_height,
            process_class=process_class,
            rule=active_rule,
        ).key
        if best_key is None or key < best_key:
            best_key = key
            best_pl = sheets_pl

    result = _materialize_pairing(
        best_pl, sheet_width, sheet_height, sheet_thickness, unit, len(parts)
    )
    errors = validate_nesting(result, sheet_width, sheet_height)
    if errors:
        raise RuntimeError("paired nesting validation failed: " + "; ".join(errors))
    return result
