"""Experimental edge-contact-first nesting for repeated irregular parts.

This is an experimental waterjet/laser packing path.  It deliberately differs
from bottom-left bbox placement:

* parts are processed material-by-material and shape-cluster-by-shape-cluster;
* every candidate placement aligns an edge of the new part face-to-face with
  an edge of an already placed part (or with a sheet boundary);
* among collision-free candidates, placements prefer a lower-left position,
  smaller envelope growth and longer shared contact.

The goal is to build compact repeated-shape bands/blocks while still allowing
the next shape to fill residual pockets on the same sheet.
"""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shapely import affinity
from shapely.geometry import Point
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.models import NestingResult, Part, Sheet
from src.pairing import _shape_signature

EPS = 1e-4


@dataclass(frozen=True)
class _Candidate:
    transform: tuple[float, float]  # xoff, yoff
    rotation: float
    polygon: Any
    bounds: tuple[float, float, float, float]
    contact: float
    boundary: bool


def _edges(poly) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    coords = list(poly.exterior.coords)
    return [
        (
            (float(coords[index][0]), float(coords[index][1])),
            (float(coords[index + 1][0]), float(coords[index + 1][1])),
        )
        for index in range(len(coords) - 1)
    ]


def _edge_angle(edge) -> float:
    (x0, y0), (x1, y1) = edge
    return math.atan2(y1 - y0, x1 - x0)


def _edge_length(edge) -> float:
    (x0, y0), (x1, y1) = edge
    return math.hypot(x1 - x0, y1 - y0)


def _transform_part(part: Part, xoff: float, yoff: float, rotation: float) -> Part:
    def transform(geometry):
        if rotation:
            geometry = affinity.rotate(
                geometry,
                rotation,
                origin=(0.0, 0.0),
            )
        return affinity.translate(geometry, xoff=xoff, yoff=yoff)

    outer = transform(part.outer_polygon)
    polygon = transform(part.polygon)
    holes = [transform(hole) for hole in part.holes]
    label = transform(Point(part.label_position))
    return Part(
        id=part.id,
        number=part.number,
        polygon=polygon,
        outer_polygon=outer,
        holes=holes,
        original_number=part.original_number,
        material_group=part.material_group,
        packing_group=part.packing_group,
        material_column=part.material_column,
        group_id=part.group_id,
        area=part.area,
        label_position=(label.x, label.y),
        source_outer_polygon=part.outer_polygon,
        placement_rot=float(rotation % 360.0),
        allowed_rotations=part.allowed_rotations,
        closure_gap=part.closure_gap,
        outer_shape=part.outer_shape,
        outer_arcs=list(part.outer_arcs or []),
        hole_shapes=list(part.hole_shapes or []),
        outer_polyline=part.outer_polyline,
        outer_curve=part.outer_curve,
        thickness_mm=part.thickness_mm,
        thickness_source=part.thickness_source,
    )


class _SheetState:
    def __init__(self, width: float, height: float, thickness: float) -> None:
        self.width = width
        self.height = height
        self.thickness = thickness
        self.placements: list[Part] = []
        self.geometries: list[Any] = []
        self.bboxes: list[tuple[float, float, float, float]] = []
        self.edges: list[
            tuple[tuple[float, float], tuple[float, float]]
        ] = []
        self.tree: STRtree | None = None

    def _is_free(self, candidate: _Candidate) -> bool:
        if not self.geometries:
            return True
        assert self.tree is not None
        indices = self.tree.query(candidate.polygon)
        for index in indices:
            other = self.geometries[int(index)]
            if candidate.polygon.intersection(other).area > EPS:
                return False
        return True

    def best_candidate(
        self,
        part: Part,
        *,
        boundary_only: bool = False,
    ) -> _Candidate | None:
        base = part.outer_polygon
        base_edges = _edges(base)
        seen: set[tuple] = set()
        candidates: list[_Candidate] = []

        def add_candidate(
            rotation: float,
            rotated: Any,
            xoff: float,
            yoff: float,
            contact: float,
            boundary: bool,
        ) -> None:
            moved = affinity.translate(rotated, xoff=xoff, yoff=yoff)
            minx, miny, maxx, maxy = moved.bounds
            if (
                minx < -0.01
                or miny < -0.01
                or maxx > self.width + 0.01
                or maxy > self.height + 0.01
            ):
                return
            coords = list(moved.exterior.coords)
            key = (
                round(rotation % 360.0, 3),
                round(minx, 2),
                round(miny, 2),
                len(coords),
            )
            if key in seen:
                return
            seen.add(key)
            candidate = _Candidate(
                transform=(xoff, yoff),
                rotation=rotation,
                polygon=moved,
                bounds=(minx, miny, maxx, maxy),
                contact=contact,
                boundary=boundary,
            )
            if self._is_free(candidate):
                candidates.append(candidate)

        # Boundary-aligned orientations give deterministic sheet-start poses.
        for edge in base_edges:
            edge_angle = _edge_angle(edge)
            for target in (0.0, math.pi / 2.0):
                rotation = target - edge_angle
                rotated = affinity.rotate(
                    base,
                    math.degrees(rotation),
                    origin=(0.0, 0.0),
                )
                minx, miny, _maxx, _maxy = rotated.bounds
                add_candidate(
                    math.degrees(rotation),
                    rotated,
                    -minx,
                    -miny,
                    0.0,
                    True,
                )

        if not boundary_only:
            for placed_edge in self.edges:
                p0, p1 = placed_edge
                placed_angle = _edge_angle(placed_edge)
                placed_length = _edge_length(placed_edge)
                for new_edge in base_edges:
                    new_length = _edge_length(new_edge)
                    contact = min(new_length, placed_length)
                    # Opposite direction -> interiors on opposite sides of edge.
                    new_reverse_angle = _edge_angle(
                        (new_edge[1], new_edge[0])
                    )
                    rotation = placed_angle - new_reverse_angle
                    rotated = affinity.rotate(
                        base,
                        math.degrees(rotation),
                        origin=(0.0, 0.0),
                    )
                    rotated_edges = _edges(rotated)
                    # Identify the transformed new edge by matching its length.
                    rotated_edge = min(
                        rotated_edges,
                        key=lambda edge: (
                            abs(_edge_length(edge) - new_length),
                            abs(
                                math.atan2(
                                    _edge_angle(edge) - placed_angle, 1.0
                                )
                            ),
                        ),
                    )
                    r0, r1 = rotated_edge
                    translations = (
                        (p1[0] - r0[0], p1[1] - r0[1]),
                        (p0[0] - r1[0], p0[1] - r1[1]),
                        (
                            (p0[0] + p1[0] - r0[0] - r1[0]) / 2.0,
                            (p0[1] + p1[1] - r0[1] - r1[1]) / 2.0,
                        ),
                    )
                    for xoff, yoff in translations:
                        add_candidate(
                            math.degrees(rotation),
                            rotated,
                            xoff,
                            yoff,
                            contact,
                            False,
                        )

        if not candidates:
            return None

        placed_bounds = (
            (
                min(box[0] for box in self.bboxes),
                min(box[1] for box in self.bboxes),
                max(box[2] for box in self.bboxes),
                max(box[3] for box in self.bboxes),
            )
            if self.bboxes
            else None
        )

        def score(candidate: _Candidate) -> tuple:
            minx, miny, maxx, maxy = candidate.bounds
            if placed_bounds is None:
                envelope = candidate.bounds
            else:
                envelope = (
                    min(placed_bounds[0], minx),
                    min(placed_bounds[1], miny),
                    max(placed_bounds[2], maxx),
                    max(placed_bounds[3], maxy),
                )
            envelope_area = (
                (envelope[2] - envelope[0])
                * (envelope[3] - envelope[1])
            )
            # First grow the occupied cluster as little as possible, then
            # prefer real shared-edge contact and a lower-left anchor.
            return (
                round(envelope_area, 2),
                -round(candidate.contact, 1),
                round(miny, 1),
                round(minx, 1),
                0 if candidate.boundary else 1,
            )

        return min(candidates, key=score)

    def place(self, part: Part, candidate: _Candidate) -> None:
        placed = _transform_part(
            part,
            candidate.transform[0],
            candidate.transform[1],
            candidate.rotation,
        )
        self.placements.append(placed)
        self.geometries.append(placed.outer_polygon)
        self.bboxes.append(placed.outer_polygon.bounds)
        self.edges.extend(_edges(placed.outer_polygon))
        self.tree = STRtree(self.geometries)

    def materialize(self, index: int) -> Sheet:
        sheet = Sheet(
            index=index,
            width=self.width,
            height=self.height,
            thickness=self.thickness,
            parts=list(self.placements),
        )
        return sheet


def nest_edge_contact(
    parts: list[Part],
    sheet_width: float,
    sheet_height: float,
    sheet_thickness: float = 20.0,
    *,
    unit: str = "metric",
    reverse_cluster_order: bool = False,
) -> NestingResult:
    """Pack irregular parts using explicit edge-to-edge contact candidates."""
    if not parts:
        raise ValueError("edge-contact nesting requires at least one part")

    material_groups: dict[str | None, list[Part]] = defaultdict(list)
    for part in parts:
        material_groups[
            part.packing_group or part.material_group
        ].append(part)

    all_sheets: list[Sheet] = []
    for material in sorted(material_groups, key=lambda value: str(value)):
        remaining_groups: dict[tuple, list[Part]] = defaultdict(list)
        for part in material_groups[material]:
            remaining_groups[_shape_signature(part.outer_polygon)].append(part)

        while any(remaining_groups.values()):
            sheet = _SheetState(
                sheet_width,
                sheet_height,
                sheet_thickness,
            )
            blocked: set[tuple] = set()
            while True:
                ordered = sorted(
                    (
                        key
                        for key, items in remaining_groups.items()
                        if items and key not in blocked
                    ),
                    key=lambda key: (
                        -len(remaining_groups[key])
                        * remaining_groups[key][0].area,
                        key,
                    ),
                    reverse=reverse_cluster_order,
                )
                placed_any = False
                for key in ordered:
                    items = remaining_groups[key]
                    if not items:
                        continue
                    candidate = sheet.best_candidate(
                        items[0],
                        boundary_only=not sheet.placements,
                    )
                    if candidate is None:
                        blocked.add(key)
                        continue
                    part = items.pop(0)
                    sheet.place(part, candidate)
                    placed_any = True
                    # Keep extending the same shape while it still fits.
                    while items:
                        candidate = sheet.best_candidate(items[0])
                        if candidate is None:
                            blocked.add(key)
                            break
                        part = items.pop(0)
                        sheet.place(part, candidate)
                    break
                if not placed_any:
                    break
            if not sheet.placements:
                raise RuntimeError(
                    "edge-contact nesting could not fit any remaining part"
                )
            all_sheets.append(sheet.materialize(len(all_sheets) + 1))

    total_part_area = sum(
        part.area for sheet in all_sheets for part in sheet.parts
    )
    total_sheet_area = sum(sheet.total_area for sheet in all_sheets)
    return NestingResult(
        sheets=all_sheets,
        unit=unit,
        total_parts=sum(len(sheet.parts) for sheet in all_sheets),
        total_sheets=len(all_sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )
