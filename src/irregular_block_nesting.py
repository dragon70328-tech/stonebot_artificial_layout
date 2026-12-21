"""Contact-block nesting for repeated irregular waterjet/laser parts.

The regular DeepNest-style path places individual parts against bounding-box
or contour-vertex candidates.  Repeated, slanted parts often look scattered in
that output even when individual sheets have acceptable utilization.

This module adds a different deterministic path:

1. group congruent parts into shape families;
2. build same-family edge-contact pairs and compact 3--6 part mixed modules;
3. choose modules by their bounding-box footprint saving over standalone
   pairs;
4. pack the proven non-overlapping module boxes with a seeded multi-bin
   MaxRects search;
5. expand each module back into real source parts and run full geometry
   validation.

Only parts belonging to sufficiently repetitive materials are accepted.  The
caller can therefore keep the regular waterjet engine as the fallback for
drawings dominated by one-off shapes.
"""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable

import shapely
from shapely import affinity
from shapely.geometry import Point

from src.models import NestingResult, Part, Sheet
from src.nesting import validate_nesting
from src.pairing import _shape_signature

EPS = 1e-4
MICRO_SEPARATION = 0.01
PACKING_MARGIN = 0.01
MAX_BLOCK_PARTS = 6
BLOCK_BEAM = 16
BLOCK_PER_BRANCH = 3
PACK_TRIALS = 12_000
_ELIGIBILITY_MAX_UNIQUE = 5
_ELIGIBILITY_MAX_UNIQUE_RATIO = 0.05

_CatalogKey = tuple


@dataclass(frozen=True)
class _Candidate:
    rotation: float
    polygon: object
    dx: float
    dy: float
    contact: float


@dataclass
class _BlockPiece:
    family: _CatalogKey
    rotation: float
    dx: float
    dy: float
    polygon: object


@dataclass
class _BlockTemplate:
    kind: str
    pieces: list[_BlockPiece]
    width: float
    height: float
    part_area: float
    composition: dict[_CatalogKey, int]
    saving: float = 0.0

    @property
    def count(self) -> int:
        return len(self.pieces)

    @property
    def bbox_area(self) -> float:
        return self.width * self.height


@dataclass
class _Catalog:
    pair_templates: dict[_CatalogKey, _BlockTemplate]
    single_templates: dict[_CatalogKey, _BlockTemplate]
    candidate_templates: list[_BlockTemplate]
    footprints: dict[_CatalogKey, float]
    reference_bases: dict[_CatalogKey, object]


@dataclass
class _BlockInstance:
    id: int
    template: _BlockTemplate
    width: float
    height: float
    area: float


@dataclass
class _BlockPlacement:
    block: _BlockInstance
    rotation: int
    x: float
    y: float


_CATALOG_CACHE: dict[tuple, _Catalog] = {}


def _shape_family(part: Part) -> _CatalogKey:
    """Coarse-mm signature: tolerates <0.5 mm CAD export coordinate noise."""
    return _shape_signature(part.outer_polygon, decimals=1)


def _edges(poly) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    if poly is None:
        return []
    if getattr(poly, "geom_type", "") in {"MultiPolygon", "GeometryCollection"}:
        result = []
        for item in poly.geoms:
            result.extend(_edges(item))
        return result
    coords = list(poly.exterior.coords)
    return [
        (
            (float(coords[i][0]), float(coords[i][1])),
            (
                float(coords[i + 1][0]),
                float(coords[i + 1][1]),
            ),
        )
        for i in range(len(coords) - 1)
    ]


def _edge_len(edge) -> float:
    return math.dist(edge[0], edge[1])


def _edge_angle(edge) -> float:
    return math.degrees(
        math.atan2(
            edge[1][1] - edge[0][1],
            edge[1][0] - edge[0][0],
        )
    )


def _is_polygon_like(poly) -> bool:
    return not poly.is_empty and getattr(poly, "geom_type", "") in {
        "Polygon",
        "MultiPolygon",
    }


def contact_transforms(
    new_base,
    placed: list,
) -> list[_Candidate]:
    """Edge-contact transforms of ``new_base`` against already placed pieces.

    Every pair of edges is tried with all endpoint/center registrations.  This
    includes partial-edge overlaps between unequal edge lengths, which are
    common in irregular parts.
    """
    new_edges = _edges(new_base)
    result: dict[tuple, _Candidate] = {}
    for existing in placed:
        for placed_edge in _edges(existing):
            p0, p1 = placed_edge
            pdx = p1[0] - p0[0]
            pdy = p1[1] - p0[1]
            plen = math.hypot(pdx, pdy)
            if plen <= EPS:
                continue
            placed_angle = _edge_angle(placed_edge)
            for new_edge in new_edges:
                new_len = _edge_len(new_edge)
                if new_len <= EPS:
                    continue
                rotation = (
                    placed_angle - (_edge_angle(new_edge) + 180.0)
                ) % 360.0
                rotated = (
                    affinity.rotate(
                        new_base,
                        rotation,
                        origin=(0.0, 0.0),
                    )
                    if rotation
                    else new_base
                )
                radians = math.radians(rotation)
                cos_a, sin_a = math.cos(radians), math.sin(radians)

                def rotate_point(point):
                    x, y = point
                    return (
                        x * cos_a - y * sin_a,
                        x * sin_a + y * cos_a,
                    )

                r0 = rotate_point(new_edge[0]) if rotation else new_edge[0]
                r1 = rotate_point(new_edge[1]) if rotation else new_edge[1]
                translations = (
                    (p0[0] - r0[0], p0[1] - r0[1]),
                    (p0[0] - r1[0], p0[1] - r1[1]),
                    (p1[0] - r0[0], p1[1] - r0[1]),
                    (p1[0] - r1[0], p1[1] - r1[1]),
                    (
                        (p0[0] + p1[0] - r0[0] - r1[0]) / 2.0,
                        (p0[1] + p1[1] - r0[1] - r1[1]) / 2.0,
                    ),
                )
                for tx, ty in translations:
                    moved = affinity.translate(
                        rotated,
                        xoff=tx,
                        yoff=ty,
                    )
                    if any(
                        moved.intersection(other).area > EPS
                        for other in placed
                    ):
                        continue
                    m0 = (r0[0] + tx, r0[1] + ty)
                    m1 = (r1[0] + tx, r1[1] + ty)
                    t0 = (
                        (m0[0] - p0[0]) * pdx
                        + (m0[1] - p0[1]) * pdy
                    ) / (plen * plen)
                    t1 = (
                        (m1[0] - p0[0]) * pdx
                        + (m1[1] - p0[1]) * pdy
                    ) / (plen * plen)
                    lo, hi = sorted((t0, t1))
                    overlap = min(1.0, hi) - max(0.0, lo)
                    contact = overlap * plen
                    if contact <= 0.01:
                        continue
                    minx, miny, _maxx, _maxy = moved.bounds
                    key = (
                        round(rotation, 3),
                        round(minx, 2),
                        round(miny, 2),
                    )
                    result.setdefault(
                        key,
                        _Candidate(
                            rotation=rotation,
                            polygon=moved,
                            dx=tx,
                            dy=ty,
                            contact=contact,
                        ),
                    )
    return list(result.values())


def _normalize_polygon(poly):
    minx, miny, _maxx, _maxy = poly.bounds
    return affinity.translate(poly, xoff=-minx, yoff=-miny)


def _orient_pieces(
    pieces: list[_BlockPiece],
) -> tuple[list[_BlockPiece], object] | None:
    union = shapely.union_all(
        [piece.polygon for piece in pieces],
        grid_size=0.001,
    )
    if not _is_polygon_like(union):
        return None
    angles = {0.0}
    for edge in _edges(union):
        angle = _edge_angle(edge)
        angles.add((-angle) % 360.0)
        angles.add((90.0 - angle) % 360.0)
    best = None
    for angle in angles:
        rotated_union = (
            affinity.rotate(union, angle, origin=(0.0, 0.0))
            if angle
            else union
        )
        x0, y0, x1, y1 = rotated_union.bounds
        box = (x1 - x0) * (y1 - y0)
        if best is None or box < best[0] - 1e-4:
            best = (box, angle, rotated_union)
    if best is None:
        return None
    _box, angle, rotated_union = best
    radians = math.radians(angle)
    cos_a, sin_a = math.cos(radians), math.sin(radians)
    oriented = []
    for piece in pieces:
        if angle:
            polygon = affinity.rotate(
                piece.polygon,
                angle,
                origin=(0.0, 0.0),
            )
            dx = piece.dx * cos_a - piece.dy * sin_a
            dy = piece.dx * sin_a + piece.dy * cos_a
            rotation = (piece.rotation + angle) % 360.0
        else:
            polygon, dx, dy, rotation = (
                piece.polygon,
                piece.dx,
                piece.dy,
                piece.rotation,
            )
        oriented.append(
            _BlockPiece(
                family=piece.family,
                rotation=rotation,
                dx=dx,
                dy=dy,
                polygon=polygon,
            )
        )
    minx, miny, _maxx, _maxy = rotated_union.bounds
    anchored = [
        _BlockPiece(
            family=piece.family,
            rotation=piece.rotation,
            dx=piece.dx - minx,
            dy=piece.dy - miny,
            polygon=affinity.translate(
                piece.polygon,
                xoff=-minx,
                yoff=-miny,
            ),
        )
        for piece in oriented
    ]
    return anchored, affinity.translate(
        rotated_union,
        xoff=-minx,
        yoff=-miny,
    )


def _separate_and_anchor(
    pieces: list[_BlockPiece],
    *,
    separation: float = MICRO_SEPARATION,
) -> tuple[list[_BlockPiece], object, float, float]:
    """Open sub-micron boolean-roundoff overlaps without changing dimensions."""
    working = [
        _BlockPiece(
            family=piece.family,
            rotation=piece.rotation,
            dx=piece.dx,
            dy=piece.dy,
            polygon=piece.polygon,
        )
        for piece in pieces
    ]
    for _ in range(8):
        changed = False
        for i in range(len(working)):
            for j in range(i + 1, len(working)):
                intersection = working[i].polygon.intersection(
                    working[j].polygon
                )
                if intersection.is_empty or intersection.area <= 1e-7:
                    continue
                dx = working[j].polygon.centroid.x - intersection.centroid.x
                dy = working[j].polygon.centroid.y - intersection.centroid.y
                length = math.hypot(dx, dy)
                if length < 1e-9:
                    dx = (
                        working[j].polygon.centroid.x
                        - working[i].polygon.centroid.x
                    )
                    dy = (
                        working[j].polygon.centroid.y
                        - working[i].polygon.centroid.y
                    )
                    length = max(math.hypot(dx, dy), 1e-9)
                shift_x = dx / length * separation
                shift_y = dy / length * separation
                working[j] = _BlockPiece(
                    family=working[j].family,
                    rotation=working[j].rotation,
                    dx=working[j].dx + shift_x,
                    dy=working[j].dy + shift_y,
                    polygon=affinity.translate(
                        working[j].polygon,
                        xoff=shift_x,
                        yoff=shift_y,
                    ),
                )
                changed = True
        if not changed:
            break
    minx = min(piece.polygon.bounds[0] for piece in working)
    miny = min(piece.polygon.bounds[1] for piece in working)
    anchored = [
        _BlockPiece(
            family=piece.family,
            rotation=piece.rotation,
            dx=piece.dx - minx,
            dy=piece.dy - miny,
            polygon=affinity.translate(
                piece.polygon,
                xoff=-minx,
                yoff=-miny,
            ),
        )
        for piece in working
    ]
    union = shapely.union_all(
        [piece.polygon for piece in anchored],
        grid_size=0.001,
    )
    x0, y0, x1, y1 = union.bounds
    return anchored, union, x1 - x0, y1 - y0


def _composition(pieces: Iterable[_BlockPiece]) -> dict[_CatalogKey, int]:
    return dict(Counter(piece.family for piece in pieces))


def _template_from_pieces(
    pieces: list[_BlockPiece],
    *,
    saving: float = 0.0,
) -> _BlockTemplate:
    separated, union, width, height = _separate_and_anchor(pieces)
    counts = _composition(separated)
    ordered = "-".join(str(index) for index, _family in enumerate(sorted(counts)))
    kind = (
        f"PURE:{len(counts)}"
        if len(counts) == 1
        else f"MIX:{len(separated)}:{ordered}"
    )
    return _BlockTemplate(
        kind=kind,
        pieces=separated,
        width=width,
        height=height,
        part_area=union.area,
        composition=counts,
        saving=saving,
    )


def _make_pair_template(
    family: _CatalogKey,
    base_poly,
) -> _BlockTemplate:
    base = _normalize_polygon(base_poly)
    piece_a = _BlockPiece(
        family=family,
        rotation=0.0,
        dx=0.0,
        dy=0.0,
        polygon=base,
    )
    best = None
    for candidate in contact_transforms(base, [base]):
        piece_b = _BlockPiece(
            family=family,
            rotation=candidate.rotation,
            dx=candidate.dx,
            dy=candidate.dy,
            polygon=candidate.polygon,
        )
        oriented = _orient_pieces([piece_a, piece_b])
        if oriented is None:
            continue
        pieces, union = oriented
        x0, y0, x1, y1 = union.bounds
        box = (x1 - x0) * (y1 - y0)
        fill = union.area / max(box, 1.0)
        key = (box, -fill)
        if best is None or key < best[0]:
            best = (key, pieces)
    if best is None:
        raise RuntimeError("cannot build same-family pair block")
    return _template_from_pieces(best[1])


def _make_single_template(
    family: _CatalogKey,
    base_poly,
) -> _BlockTemplate:
    piece = _BlockPiece(
        family=family,
        rotation=0.0,
        dx=0.0,
        dy=0.0,
        polygon=_normalize_polygon(base_poly),
    )
    oriented = _orient_pieces([piece])
    if oriented is None:
        raise RuntimeError("cannot build single-part template")
    pieces, _union = oriented
    return _template_from_pieces(pieces)


@dataclass
class _SearchState:
    pieces: list[_BlockPiece]
    union: object
    width: float
    height: float
    saving: float
    composition: dict[_CatalogKey, int]

    @property
    def box(self) -> float:
        return self.width * self.height


def _state_from_pieces(
    pieces: list[_BlockPiece],
    footprints: dict[_CatalogKey, float],
) -> _SearchState | None:
    oriented = _orient_pieces(pieces)
    if oriented is None:
        return None
    oriented_pieces, union = oriented
    x0, y0, x1, y1 = union.bounds
    width, height = x1 - x0, y1 - y0
    counts = _composition(oriented_pieces)
    baseline = sum(
        footprints[family] * count
        for family, count in counts.items()
    )
    return _SearchState(
        pieces=oriented_pieces,
        union=union,
        width=width,
        height=height,
        saving=baseline - width * height,
        composition=counts,
    )


def _search_composition(
    family_bases: dict[_CatalogKey, object],
    composition: dict[_CatalogKey, int],
    footprints: dict[_CatalogKey, float],
    *,
    beam: int = BLOCK_BEAM,
) -> _SearchState | None:
    """Find the most compact contact block with an exact family multiset."""
    states = [
        _state_from_pieces(
            [
                _BlockPiece(
                    family=family,
                    rotation=0.0,
                    dx=0.0,
                    dy=0.0,
                    polygon=family_bases[family],
                )
            ],
            footprints,
        )
        for family, count in sorted(composition.items())
        if count > 0
    ]
    states = [state for state in states if state is not None]
    total = sum(composition.values())
    families = sorted(composition)
    for _step in range(1, total):
        candidates: list[_SearchState] = []
        seen: set[tuple] = set()
        for state in states:
            counts = state.composition
            for family, target in composition.items():
                if counts.get(family, 0) >= target:
                    continue
                base = family_bases[family]
                branches: list[_SearchState] = []
                for candidate in contact_transforms(
                    base,
                    [piece.polygon for piece in state.pieces],
                ):
                    piece = _BlockPiece(
                        family=family,
                        rotation=candidate.rotation,
                        dx=candidate.dx,
                        dy=candidate.dy,
                        polygon=candidate.polygon,
                    )
                    next_state = _state_from_pieces(
                        state.pieces + [piece],
                        footprints,
                    )
                    if next_state is not None:
                        branches.append(next_state)
                branches.sort(
                    key=lambda item: (
                        item.box,
                        -item.saving,
                        item.width,
                    )
                )
                for branch in branches[:BLOCK_PER_BRANCH]:
                    signature = (
                        tuple(
                            branch.composition.get(item, 0)
                            for item in families
                        ),
                        round(branch.width, 1),
                        round(branch.height, 1),
                        round(branch.box, 1),
                    )
                    if signature in seen:
                        continue
                    seen.add(signature)
                    candidates.append(branch)
        candidates.sort(
            key=lambda item: (
                -round(item.saving, 5),
                item.box,
                -item.width,
            )
        )
        states = candidates[:beam]
        if not states:
            return None
    return states[0]


def _build_catalog(
    family_bases_raw: dict[_CatalogKey, object],
) -> _Catalog:
    families = sorted(family_bases_raw)
    # The coarse-mm shape signature already encodes rotation-invariant edge
    # lengths and turns, so it is a stable cross-material cache key.
    cache_key = tuple(families)
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return cached

    family_bases = {
        family: _normalize_polygon(family_bases_raw[family])
        for family in families
    }
    pair_templates = {
        family: _make_pair_template(family, family_bases[family])
        for family in families
    }
    single_templates = {
        family: _make_single_template(family, family_bases[family])
        for family in families
    }
    footprints = {
        family: pair_templates[family].bbox_area / 2.0
        for family in families
    }

    # Search all 2+1 families first.  The best footprint savers are then
    # extended by one additional family; this discovers compact 3/4-piece
    # mixed modules without an unchecked combinatorial explosion.
    triple_states: list[_SearchState] = []
    for a in families:
        for b in families:
            if a == b:
                continue
            state = _search_composition(
                family_bases,
                {a: 2, b: 1},
                footprints,
                beam=12,
            )
            if state is not None and state.saving > 0.0005:
                triple_states.append(state)
    unique_triple_states: dict[tuple, _SearchState] = {}
    for state in triple_states:
        key = tuple(
            state.composition.get(family, 0)
            for family in families
        )
        existing = unique_triple_states.get(key)
        if existing is None or state.saving > existing.saving:
            unique_triple_states[key] = state
    triple_states = sorted(
        unique_triple_states.values(),
        key=lambda item: (-item.saving, item.box),
    )
    best_states: dict[tuple, _SearchState] = {}

    def remember(state: _SearchState) -> None:
        key = tuple(
            state.composition.get(family, 0)
            for family in families
        )
        existing = best_states.get(key)
        if (
            existing is None
            or state.saving > existing.saving + 1e-5
            or (
                abs(state.saving - existing.saving) <= 1e-5
                and state.box < existing.box
            )
        ):
            best_states[key] = state

    for state in triple_states:
        remember(state)
    for state in triple_states[:4]:
        for family in families:
            if state.composition.get(family, 0):
                continue
            composition = dict(state.composition)
            composition[family] = 1
            expanded = _search_composition(
                family_bases,
                composition,
                footprints,
                beam=14,
            )
            if expanded is not None and expanded.saving > 0.0005:
                remember(expanded)
    # Pure repeated-shape modules can become compact only at 6 pieces even
    # when their 2--5-piece intermediates waste space, so search them directly.
    for family in families:
        state = _search_composition(
            family_bases,
            {family: MAX_BLOCK_PARTS},
            footprints,
            beam=28,
        )
        if state is not None and state.saving > 0.0005:
            remember(state)

    candidate_templates = []
    for state in best_states.values():
        candidate_templates.append(
            _template_from_pieces(
                state.pieces,
                saving=state.saving,
            )
        )
    candidate_templates.sort(
        key=lambda item: (
            -item.saving,
            -item.count,
            item.bbox_area,
            item.kind,
        )
    )
    catalog = _Catalog(
        pair_templates=pair_templates,
        single_templates=single_templates,
        candidate_templates=candidate_templates,
        footprints=footprints,
        reference_bases=dict(family_bases),
    )
    _CATALOG_CACHE[cache_key] = catalog
    return catalog


def _allocate_blocks(
    family_counts: dict[_CatalogKey, int],
    catalog: _Catalog,
    *,
    sheet_width: float,
    sheet_height: float,
) -> list[_BlockTemplate]:
    remaining = dict(family_counts)
    blocks: list[_BlockTemplate] = []
    for template in catalog.candidate_templates:
        fits_any_orientation = (
            template.width <= sheet_width
            and template.height <= sheet_height
        ) or (
            template.height <= sheet_width
            and template.width <= sheet_height
        )
        if not fits_any_orientation:
            continue
        possible = min(
            remaining.get(family, 0) // count
            for family, count in template.composition.items()
        )
        if possible <= 0:
            continue
        blocks.extend([template] * possible)
        for family, count in template.composition.items():
            remaining[family] -= possible * count
    for family in sorted(remaining):
        pair_count = remaining[family] // 2
        blocks.extend([catalog.pair_templates[family]] * pair_count)
        remaining[family] -= pair_count * 2
        if remaining[family]:
            blocks.append(catalog.single_templates[family])
            remaining[family] -= 1
    return blocks


def _contains(outer, inner, eps=1e-6) -> bool:
    return (
        outer[0] <= inner[0] + eps
        and outer[1] <= inner[1] + eps
        and outer[2] >= inner[2] - eps
        and outer[3] >= inner[3] - eps
    )


def _split_free(free_rects, placed, eps=1e-6):
    px0, py0, px1, py1 = placed
    output = []
    for rect in free_rects:
        fx0, fy0, fx1, fy1 = rect
        if (
            px1 <= fx0 + eps
            or px0 >= fx1 - eps
            or py1 <= fy0 + eps
            or py0 >= fy1 - eps
        ):
            output.append(rect)
            continue
        if px0 > fx0 + eps:
            output.append((fx0, fy0, px0, fy1))
        if px1 < fx1 - eps:
            output.append((px1, fy0, fx1, fy1))
        if py0 > fy0 + eps:
            output.append((fx0, fy0, fx1, py0))
        if py1 < fy1 - eps:
            output.append((fx0, py1, fx1, fy1))
    unique = []
    seen = set()
    for rect in output:
        key = tuple(round(value, 5) for value in rect)
        if (
            key in seen
            or rect[2] - rect[0] <= 0.05
            or rect[3] - rect[1] <= 0.05
        ):
            continue
        seen.add(key)
        unique.append(rect)
    return [
        rect
        for i, rect in enumerate(unique)
        if not any(
            i != j and _contains(other, rect)
            for j, other in enumerate(unique)
        )
    ]


def _pack_order(
    order: list[_BlockInstance],
    mode: str,
    sheet_width: float,
    sheet_height: float,
    *,
    max_sheets: int,
) -> list[list[_BlockPlacement]] | None:
    bins: list[list[tuple[float, float, float, float]]] = []
    placements: list[list[_BlockPlacement]] = []
    for block in order:
        packed_width = block.width + PACKING_MARGIN
        packed_height = block.height + PACKING_MARGIN
        candidates = []
        for bin_index, free in enumerate(bins):
            for rotation, width, height in (
                (0, packed_width, packed_height),
                (90, packed_height, packed_width),
            ):
                for x0, y0, x1, y1 in free:
                    if (
                        width > x1 - x0 + 1e-5
                        or height > y1 - y0 + 1e-5
                    ):
                        continue
                    dx = x1 - x0 - width
                    dy = y1 - y0 - height
                    area_fit = dx * dy
                    short_fit = min(dx, dy)
                    long_fit = max(dx, dy)
                    contact = (
                        (
                            width
                            if x0 <= 0.01
                            or x1 >= sheet_width - 0.01
                            else 0.0
                        )
                        + (
                            height
                            if y0 <= 0.01
                            or y1 >= sheet_height - 0.01
                            else 0.0
                        )
                    )
                    if mode == "bssf":
                        score = (short_fit, long_fit, y0 + height, x0)
                    elif mode == "baf":
                        score = (area_fit, short_fit, y0 + height, x0)
                    elif mode == "bl":
                        score = (y0 + height, x0)
                    elif mode == "long":
                        score = (long_fit, short_fit, y0 + height, x0)
                    elif mode == "contact":
                        score = (-contact, area_fit, y0 + height, x0)
                    else:
                        score = (area_fit, y0 + height, x0)
                    candidates.append(
                        (
                            score,
                            bin_index,
                            rotation,
                            width,
                            height,
                            x0,
                            y0,
                        )
                    )
        if candidates:
            (
                _score,
                bin_index,
                rotation,
                width,
                height,
                x,
                y,
            ) = min(candidates, key=lambda item: item[0])
            bins[bin_index] = _split_free(
                bins[bin_index],
                (x, y, x + width, y + height),
            )
        else:
            if len(bins) >= max_sheets:
                return None
            forms = (
                (0, packed_width, packed_height),
                (90, packed_height, packed_width),
            )
            rotation, width, height = min(
                forms,
                key=lambda item: (
                    max(
                        item[1] / sheet_width,
                        item[2] / sheet_height,
                    ),
                    item[1] * item[2],
                ),
            )
            if width > sheet_width or height > sheet_height:
                return None
            bin_index = len(bins)
            bins.append(
                _split_free(
                    [(0.0, 0.0, sheet_width, sheet_height)],
                    (0.0, 0.0, width, height),
                )
            )
            placements.append([])
            x = y = 0.0
        placements[bin_index].append(
            _BlockPlacement(
                block=block,
                rotation=rotation,
                x=x,
                y=y,
            )
        )
    return placements


def _pack_blocks(
    templates: list[_BlockTemplate],
    sheet_width: float,
    sheet_height: float,
    *,
    seed: int,
    trials: int = PACK_TRIALS,
) -> list[list[_BlockPlacement]]:
    blocks = [
        _BlockInstance(
            id=index,
            template=template,
            width=template.width,
            height=template.height,
            area=template.bbox_area,
        )
        for index, template in enumerate(templates)
    ]
    lower_bound = max(
        1,
        math.ceil(
            sum(block.area for block in blocks)
            / (sheet_width * sheet_height)
            - 1e-9
        ),
    )
    rng = random.Random(seed)
    best = None
    modes = ("bssf", "baf", "bl", "long", "contact", "af")
    for trial in range(max(1, trials)):
        order = blocks[:]
        if trial < 6:
            if trial == 0:
                order.sort(
                    key=lambda item: (
                        -max(item.width, item.height),
                        -item.area,
                    )
                )
            elif trial == 1:
                order.sort(
                    key=lambda item: (
                        -item.area,
                        -max(item.width, item.height),
                    )
                )
            elif trial == 2:
                order.sort(
                    key=lambda item: (
                        -min(item.width, item.height),
                        -item.area,
                    )
                )
            elif trial == 3:
                order.sort(
                    key=lambda item: (
                        -item.area,
                        -min(item.width, item.height),
                    )
                )
            elif trial == 4:
                order.sort(
                    key=lambda item: (
                        -item.area,
                        -item.width,
                    )
                )
            else:
                order.sort(
                    key=lambda item: (
                        -item.area,
                        -item.height,
                    )
                )
        else:
            rng.shuffle(order)
            order.sort(
                key=lambda item: -(
                    item.area * rng.uniform(0.75, 1.25)
                )
            )
        result = _pack_order(
            order,
            modes[trial % len(modes)],
            sheet_width,
            sheet_height,
            max_sheets=(len(best) if best is not None else lower_bound + 4),
        )
        if result is not None and (
            best is None or len(result) < len(best)
        ):
            best = result
            if len(best) <= lower_bound:
                break
    if best is None:
        raise RuntimeError("contact-block packer could not place all modules")
    return best


def _transform_point(point: Point, rotation: float, dx: float, dy: float):
    if rotation:
        return (
            affinity.translate(
                affinity.rotate(point, rotation, origin=(0.0, 0.0)),
                xoff=dx,
                yoff=dy,
            )
        )
    return affinity.translate(point, xoff=dx, yoff=dy)


def _materialize_part(
    source: Part,
    base: Part,
    reference_outer,
    piece: _BlockPiece,
    placement: _BlockPlacement,
    block_union,
) -> Part:
    # Repeat-family geometry is canonicalized so a template proven
    # overlap-free remains overlap-free after sub-micron CAD roundoff.
    base_outer = reference_outer
    base_holes = [
        affinity.translate(
            hole,
            xoff=-base.outer_polygon.bounds[0],
            yoff=-base.outer_polygon.bounds[1],
        )
        for hole in base.holes
    ]
    base_polygon = (
        base_outer.difference(shapely.union_all(base_holes))
        if base_holes
        else base_outer
    )

    rotated_block_union = (
        affinity.rotate(
            block_union,
            placement.rotation,
            origin=(0.0, 0.0),
        )
        if placement.rotation
        else block_union
    )
    shift_x = placement.x - rotated_block_union.bounds[0]
    shift_y = placement.y - rotated_block_union.bounds[1]

    def transform(geometry):
        if piece.rotation:
            geometry = affinity.rotate(
                geometry,
                piece.rotation,
                origin=(0.0, 0.0),
            )
        geometry = affinity.translate(
            geometry,
            xoff=piece.dx,
            yoff=piece.dy,
        )
        if placement.rotation:
            geometry = affinity.rotate(
                geometry,
                placement.rotation,
                origin=(0.0, 0.0),
            )
        return affinity.translate(
            geometry,
            xoff=shift_x,
            yoff=shift_y,
        )

    outer = transform(base_outer)
    polygon = transform(base_polygon)
    holes = [transform(hole) for hole in base_holes]
    label = transform(
        Point(
            base.label_position[0] - base.outer_polygon.bounds[0],
            base.label_position[1] - base.outer_polygon.bounds[1],
        )
    )
    return Part(
        id=source.id,
        number=source.number,
        polygon=polygon,
        outer_polygon=outer,
        holes=holes,
        original_number=source.original_number,
        material_group=source.material_group,
        packing_group=source.packing_group,
        material_column=source.material_column,
        group_id=source.group_id,
        area=source.area,
        label_position=(label.x, label.y),
        outer_handle=source.outer_handle,
        hole_handles=list(source.hole_handles),
        closure_gap=source.closure_gap,
        outer_shape=source.outer_shape,
        outer_arcs=list(source.outer_arcs or []),
        hole_shapes=list(source.hole_shapes or []),
        outer_polyline=source.outer_polyline,
        outer_curve=source.outer_curve,
        acis_curve_source=source.acis_curve_source,
        acis_region_handle=source.acis_region_handle,
        thickness_mm=source.thickness_mm,
        thickness_source=source.thickness_source,
        source_outer_polygon=source.outer_polygon,
        placement_rot=(
            piece.rotation + placement.rotation
        ) % 360.0,
        allowed_rotations=source.allowed_rotations,
    )


def _materialize_blocks(
    placements: list[list[_BlockPlacement]],
    family_pools: dict[_CatalogKey, list[Part]],
    family_bases: dict[_CatalogKey, Part],
    reference_bases: dict[_CatalogKey, object],
    *,
    sheet_width: float,
    sheet_height: float,
    sheet_thickness: float,
    unit: str,
) -> NestingResult:
    remaining = {
        family: list(items)
        for family, items in family_pools.items()
    }
    sheets: list[Sheet] = []
    for index, placed_blocks in enumerate(placements, start=1):
        sheet = Sheet(
            index=index,
            width=sheet_width,
            height=sheet_height,
            thickness=sheet_thickness,
        )
        for placed in placed_blocks:
            template = placed.block.template
            block_union = shapely.union_all(
                [
                    piece.polygon
                    for piece in template.pieces
                ],
                grid_size=0.001,
            )
            for piece in template.pieces:
                family = piece.family
                if not remaining[family]:
                    raise RuntimeError(
                        "contact-block materialization ran out of parts"
                    )
                source = remaining[family].pop(0)
                sheet.parts.append(
                    _materialize_part(
                        source,
                        family_bases[family],
                        reference_bases[family],
                        piece,
                        placed,
                        block_union,
                    )
                )
        sheets.append(sheet)
    if any(remaining.values()):
        raise RuntimeError("contact-block layout left unused parts")
    total_part_area = sum(
        part.area
        for sheet in sheets
        for part in sheet.parts
    )
    total_sheet_area = sum(sheet.total_area for sheet in sheets)
    return NestingResult(
        sheets=sheets,
        unit=unit,
        total_parts=sum(len(sheet.parts) for sheet in sheets),
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )


def is_contact_block_candidate(parts: list[Part]) -> bool:
    """Whether a material is repetitive enough for the block path."""
    if len(parts) < 8:
        return False
    counts = Counter(_shape_family(part) for part in parts)
    unique_count = sum(1 for value in counts.values() if value == 1)
    limit = max(
        _ELIGIBILITY_MAX_UNIQUE,
        math.floor(len(parts) * _ELIGIBILITY_MAX_UNIQUE_RATIO),
    )
    return unique_count <= limit and max(counts.values(), default=0) >= 4


def nest_contact_blocks(
    parts: list[Part],
    sheet_width: float,
    sheet_height: float,
    sheet_thickness: float = 20.0,
    *,
    unit: str = "metric",
    seed: int = 0,
    pack_trials: int = PACK_TRIALS,
) -> NestingResult:
    """Pack one single-material group using contact modules.

    The caller is responsible for splitting different materials first.
    """
    if not parts:
        raise ValueError("contact-block nesting requires at least one part")
    if not is_contact_block_candidate(parts):
        raise ValueError(
            "material is not repetitive enough for contact-block nesting"
        )
    material_keys = {
        part.packing_group or part.material_group
        for part in parts
    }
    if len(material_keys) > 1:
        raise ValueError(
            "contact-block nesting accepts one material/packing group only"
        )

    family_pools: dict[_CatalogKey, list[Part]] = defaultdict(list)
    for part in sorted(parts, key=lambda item: (item.number, item.id)):
        family_pools[_shape_family(part)].append(part)
    family_pools = {
        family: items
        for family, items in family_pools.items()
    }
    family_bases = {
        family: items[0]
        for family, items in family_pools.items()
    }
    catalog = _build_catalog(
        {
            family: base.outer_polygon
            for family, base in family_bases.items()
        }
    )
    templates = _allocate_blocks(
        {
            family: len(items)
            for family, items in family_pools.items()
        },
        catalog,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
    )
    placements = _pack_blocks(
        templates,
        sheet_width,
        sheet_height,
        seed=seed,
        trials=pack_trials,
    )
    result = _materialize_blocks(
        placements,
        family_pools,
        family_bases,
        catalog.reference_bases,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        sheet_thickness=sheet_thickness,
        unit=unit,
    )
    errors = validate_nesting(result, sheet_width, sheet_height)
    if errors:
        raise RuntimeError(
            "contact-block nesting validation failed: "
            + "; ".join(errors[:10])
        )
    return result


__all__ = [
    "contact_transforms",
    "is_contact_block_candidate",
    "nest_contact_blocks",
]
