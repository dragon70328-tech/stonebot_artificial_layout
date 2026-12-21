"""Research harness for contact-built repeated-shape modules.

Built modules are true polygon unions of translated/rotated source parts.  The
module's bounding box is only used for scoring; geometry remains available for
exact collision checks when modules are packed together.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import shapely
from shapely import affinity, wkt
from shapely.geometry import Point
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.models import NestingResult, Part, Sheet

CONFIRMED = (
    ROOT
    / "output"
    / "20261220_130745_东莞奥特莱斯1_水刀排板"
    / "runtime"
    / "jobs"
    / "stonebot-6d77d075cac543b58bc294c0d1f38da5"
    / "run"
    / "artifacts"
    / "dongguan_outlets1_waterjet_3200x1600_v2"
    / "numbering_confirmed"
    / "r1"
    / "artifacts"
    / "cd-444f555d1717b0c8.c671f53058e1.json"
)
EPS = 1e-4


def load_parts() -> list[Part]:
    payload = json.loads(CONFIRMED.read_text(encoding="utf-8"))
    parts: list[Part] = []
    for index, panel in enumerate(payload["panels"]):
        outer = shapely.set_precision(
            wkt.loads(panel["outer_geometry_wkt"]),
            0.001,
        )
        polygon = shapely.set_precision(
            wkt.loads(panel["geometry_wkt"]),
            0.001,
        )
        props = panel.get("properties") or {}
        label = props.get("label_position") or [0.0, 0.0]
        parts.append(
            Part(
                id=index,
                number=panel["number"],
                polygon=polygon,
                outer_polygon=outer,
                holes=[wkt.loads(item) for item in panel.get("holes", [])],
                original_number=props.get("original_number"),
                material_group=panel.get("material_group"),
                packing_group=props.get("packing_group")
                or panel.get("material_group"),
                material_column=panel.get("material_column"),
                group_id=props.get("group_id"),
                area=polygon.area,
                label_position=(float(label[0]), float(label[1])),
                thickness_mm=20.0,
            )
        )
    return parts


def edges(poly) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    coords = list(poly.exterior.coords)
    return [
        (
            (float(coords[i][0]), float(coords[i][1])),
            (float(coords[i + 1][0]), float(coords[i + 1][1])),
        )
        for i in range(len(coords) - 1)
    ]


def edge_len(edge) -> float:
    return math.dist(edge[0], edge[1])


def edge_angle(edge) -> float:
    return math.degrees(math.atan2(edge[1][1] - edge[0][1], edge[1][0] - edge[0][0]))


def transform_poly(poly, angle: float, dx: float, dy: float):
    result = affinity.rotate(poly, angle, origin=(0.0, 0.0)) if angle else poly
    return affinity.translate(result, xoff=dx, yoff=dy)


def contact_transforms(
    new_base,
    placed: list,
    *,
    allow_partial: bool = True,
):
    """Yield translation/rotation candidates touching any placed edge."""
    new_edges = edges(new_base)
    result = {}
    for existing in placed:
        for pe in edges(existing):
            pe_angle = edge_angle(pe)
            for ni, ne in enumerate(new_edges):
                ne_angle = edge_angle(ne)
                # Antiparallel: interiors lie on opposite sides of the shared line.
                rotation = (pe_angle - (ne_angle + 180.0)) % 360.0
                rotated = (
                    affinity.rotate(new_base, rotation, origin=(0.0, 0.0))
                    if rotation
                    else new_base
                )
                radians = math.radians(rotation)
                cos_a, sin_a = math.cos(radians), math.sin(radians)

                def rotate_point(point):
                    px, py = point
                    return (
                        px * cos_a - py * sin_a,
                        px * sin_a + py * cos_a,
                    )

                r0, r1 = rotate_point(ne[0]), rotate_point(ne[1])
                if not rotation:
                    r0, r1 = ne
                p0, p1 = pe
                pdx = p1[0] - p0[0]
                pdy = p1[1] - p0[1]
                plen = math.hypot(pdx, pdy)
                translations = [
                    (p0[0] - r0[0], p0[1] - r0[1]),
                    (p0[0] - r1[0], p0[1] - r1[1]),
                    (p1[0] - r0[0], p1[1] - r0[1]),
                    (p1[0] - r1[0], p1[1] - r1[1]),
                    (
                        (p0[0] + p1[0] - r0[0] - r1[0]) / 2.0,
                        (p0[1] + p1[1] - r0[1] - r1[1]) / 2.0,
                    ),
                ]
                moved_options = [
                    affinity.translate(rotated, xoff=dx, yoff=dy)
                    for dx, dy in translations
                ]
                if not allow_partial:
                    # Keep full-edge or endpoint-to-endpoint alignments only.
                    moved_options = moved_options[:4]
                for moved in moved_options:
                    if any(moved.intersection(other).area > EPS for other in placed):
                        continue
                    # Project the two collinear edges to get their exact shared
                    # interval.  Shapely boundary intersections can report zero
                    # for sub-micron CAD roundoff even though the union snaps to
                    # one continuous polygon.
                    tx, ty = moved.bounds[0] - rotated.bounds[0], moved.bounds[1] - rotated.bounds[1]
                    m0 = (r0[0] + tx, r0[1] + ty)
                    m1 = (r1[0] + tx, r1[1] + ty)
                    t0 = ((m0[0] - p0[0]) * pdx + (m0[1] - p0[1]) * pdy) / (
                        plen * plen
                    )
                    t1 = ((m1[0] - p0[0]) * pdx + (m1[1] - p0[1]) * pdy) / (
                        plen * plen
                    )
                    lo, hi = sorted((t0, t1))
                    contact = max(0.0, min(1.0, hi) - max(0.0, lo)) * plen
                    if contact <= 0.01:
                        continue
                    minx, miny, maxx, maxy = moved.bounds
                    key = (
                        round(rotation, 3),
                        round(minx, 2),
                        round(miny, 2),
                    )
                    result.setdefault(
                        key,
                        (
                            rotation,
                            moved,
                            contact,
                            moved.bounds[0] - rotated.bounds[0],
                            moved.bounds[1] - rotated.bounds[1],
                        ),
                    )
    return list(result.values())


def normalize_cluster(items: list[tuple[float, object]]):
    union = shapely.union_all([poly for _, poly in items], grid_size=0.001)
    minx, miny, _maxx, _maxy = union.bounds
    normalized = [
        (angle, affinity.translate(poly, xoff=-minx, yoff=-miny))
        for angle, poly in items
    ]
    union = affinity.translate(union, xoff=-minx, yoff=-miny)
    return normalized, union


def orient_cluster(items: list[tuple[float, object]], union):
    """Rotate a cluster to the edge-aligned orientation with smallest bbox."""
    angles = {0.0}
    for edge in edges(union):
        angle = edge_angle(edge)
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
    _, angle, rotated_union = best
    if angle:
        rotated_items = [
            (
                (item_angle + angle) % 360.0,
                affinity.rotate(poly, angle, origin=(0.0, 0.0)),
            )
            for item_angle, poly in items
        ]
    else:
        rotated_items = list(items)
    minx, miny, _maxx, _maxy = rotated_union.bounds
    normalized_items = [
        (item_angle, affinity.translate(poly, xoff=-minx, yoff=-miny))
        for item_angle, poly in rotated_items
    ]
    normalized_union = affinity.translate(
        rotated_union,
        xoff=-minx,
        yoff=-miny,
    )
    return normalized_items, normalized_union


def cluster_metrics(items, union):
    minx, miny, maxx, maxy = union.bounds
    box_area = max((maxx - minx) * (maxy - miny), 1.0)
    contact = 0.0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            contact += items[i][1].boundary.intersection(
                items[j][1].boundary
            ).length
    return {
        "fill": union.area / box_area,
        "bbox": (round(maxx - minx, 1), round(maxy - miny, 1)),
        "contact": round(contact, 1),
        "area": round(union.area, 1),
    }


@dataclass
class Cluster:
    items: list[tuple[float, object]]
    union: object
    fill: float
    bbox: tuple[float, float]
    contact: float


def enumerate_blocks(base, max_n: int, beam: int):
    first = normalize_cluster([(0.0, base)])
    current: dict[tuple, Cluster] = {}
    for n in range(2, max_n + 1):
        nxt: dict[tuple, Cluster] = {}
        for cluster in current.values() if current else [
            Cluster(
                items=first[0],
                union=first[1],
                fill=1.0,
                bbox=(0.0, 0.0),
                contact=0.0,
            )
        ]:
            placed_polys = [poly for _, poly in cluster.items]
            for angle, moved, _contact, _dx, _dy in contact_transforms(
                base, placed_polys
            ):
                candidate = cluster.items + [(angle, moved)]
                norm_items, union = normalize_cluster(candidate)
                if union.geom_type != "Polygon":
                    continue
                norm_items, union = orient_cluster(norm_items, union)
                metrics = cluster_metrics(norm_items, union)
                sig = (
                    round(metrics["bbox"][0], 1),
                    round(metrics["bbox"][1], 1),
                    round(metrics["fill"], 4),
                    round(metrics["contact"], 0),
                )
                existing = nxt.get(sig)
                if existing is None:
                    nxt[sig] = Cluster(
                        items=norm_items,
                        union=union,
                        fill=metrics["fill"],
                        bbox=metrics["bbox"],
                        contact=metrics["contact"],
                    )
        ranked = sorted(
            nxt.values(),
            key=lambda cl: (
                -cl.fill,
                cl.bbox[0] * cl.bbox[1],
                -cl.contact,
            ),
        )
        current = {
            (
                round(cl.bbox[0], 1),
                round(cl.bbox[1], 1),
                round(cl.fill, 4),
                round(cl.contact, 0),
            ): cl
            for cl in ranked[:beam]
        }
        print(f"n={n}: candidates={len(nxt)}")
        for cl in ranked[:10]:
            print(
                f"  fill={cl.fill * 100:6.2f}% "
                f"bbox={cl.bbox[0]:7.1f}x{cl.bbox[1]:7.1f} "
                f"contact={cl.contact:8.1f}"
            )


def transform_part(part: Part, rotation: float, dx: float, dy: float) -> Part:
    def move(geom):
        result = (
            affinity.rotate(geom, rotation, origin=(0.0, 0.0))
            if rotation
            else geom
        )
        return affinity.translate(result, xoff=dx, yoff=dy)

    outer = move(part.outer_polygon)
    polygon = move(part.polygon)
    holes = [move(hole) for hole in part.holes]
    label = move(Point(part.label_position))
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
        placement_rot=rotation % 360.0,
        allowed_rotations=part.allowed_rotations,
        thickness_mm=part.thickness_mm,
    )


def first_candidates(part: Part, sheet_w: float, sheet_h: float):
    base = part.outer_polygon
    result = {}
    for edge in edges(base):
        for target in (0.0, 90.0, 180.0, 270.0):
            rotation = (target - edge_angle(edge)) % 360.0
            rotated = (
                affinity.rotate(base, rotation, origin=(0.0, 0.0))
                if rotation
                else base
            )
            minx, miny, maxx, maxy = rotated.bounds
            if maxx - minx > sheet_w + EPS or maxy - miny > sheet_h + EPS:
                continue
            dx, dy = -minx, -miny
            moved = affinity.translate(rotated, xoff=dx, yoff=dy)
            key = (round(rotation, 3), round(moved.bounds[0], 2), round(moved.bounds[1], 2))
            result.setdefault(key, (rotation, moved, 0.0, dx, dy))
    return list(result.values())


def _candidate_key(
    strategy: str,
    old_bounds,
    moved,
    contact: float,
    *,
    part_area: float,
) -> tuple:
    x0, y0, x1, y1 = moved.bounds
    box = max((x1 - x0) * (y1 - y0), 1.0)
    fill = part_area / box
    if old_bounds is None:
        return (-round(fill, 5), round(box, 1), round(y0, 1), round(x0, 1))
    ox0, oy0, ox1, oy1 = old_bounds
    new_box = (
        max(ox1, x1) - min(ox0, x0)
    ) * (max(oy1, y1) - min(oy0, y0))
    old_box = max((ox1 - ox0) * (oy1 - oy0), 1.0)
    growth = new_box - old_box
    if strategy == "contact":
        return (
            -round(contact, 1),
            round(growth, 1),
            round(y0, 1),
            round(x0, 1),
        )
    if strategy == "density":
        return (
            -round(contact / box, 6),
            round(growth, 1),
            round(y0, 1),
            round(x0, 1),
        )
    if strategy == "growth":
        return (
            round(growth, 1),
            -round(contact, 1),
            round(y0, 1),
            round(x0, 1),
        )
    # "rect": compact bbox growth per unit shared edge.
    return (
        round(growth / max(contact, 1.0), 3),
        round(growth, 1),
        round(y0, 1),
        round(x0, 1),
    )


def greedy_pack_material(
    parts: list[Part],
    sheet_w: float = 3200.0,
    sheet_h: float = 1600.0,
    *,
    strategy: str = "rect",
    cluster_first: bool = True,
    seed_digit: str | None = None,
):
    """Multi-start greedy exact-edge-contact packer for one material."""
    pools: dict[str, list[Part]] = defaultdict(list)
    for part in sorted(parts, key=lambda item: (item.original_number, item.id)):
        key = str(part.original_number)
        if "-" in key:
            key = f"UNIQUE:{part.id}"
        pools[key].append(part)

    sheets = []
    remaining = {key: list(items) for key, items in pools.items()}
    while any(remaining.values()):
        placed: list[Part] = []
        sheet_parts: list[Part] = []
        active: str | None = seed_digit
        blocked: set[str] = set()
        while True:
            available = [key for key, items in remaining.items() if items and key not in blocked]
            if not available:
                break
            if active not in available:
                active = None
            if cluster_first and active is not None:
                ordered = [active]
            else:
                ordered = sorted(
                    available,
                    key=lambda key: (
                        -len(remaining[key]) * remaining[key][0].area,
                        key,
                    ),
                )
                if active in ordered:
                    ordered.remove(active)
                    ordered.insert(0, active)

            candidates_by_type = []
            for type_key in ordered:
                part = remaining[type_key][0]
                raw_candidates = (
                    first_candidates(part, sheet_w, sheet_h)
                    if not placed
                    else contact_transforms(part.outer_polygon, [p.outer_polygon for p in placed])
                )
                filtered = []
                old_bounds = None
                if placed:
                    old_bounds = (
                        min(p.outer_polygon.bounds[0] for p in placed),
                        min(p.outer_polygon.bounds[1] for p in placed),
                        max(p.outer_polygon.bounds[2] for p in placed),
                        max(p.outer_polygon.bounds[3] for p in placed),
                    )
                for rotation, moved, contact, dx, dy in raw_candidates:
                    x0, y0, x1, y1 = moved.bounds
                    if x0 < -0.01 or y0 < -0.01 or x1 > sheet_w + 0.01 or y1 > sheet_h + 0.01:
                        continue
                    if placed and any(
                        moved.intersection(other.outer_polygon).area > EPS
                        for other in placed
                    ):
                        continue
                    filtered.append(
                        (
                            _candidate_key(
                                strategy,
                                old_bounds,
                                moved,
                                contact,
                                part_area=part.area,
                            ),
                            round(contact, 1),
                            part,
                            rotation,
                            moved,
                            dx,
                            dy,
                            type_key,
                        )
                    )
                if filtered:
                    filtered.sort(key=lambda item: item[0])
                    candidates_by_type.append(filtered[0])
                    if cluster_first and active is not None:
                        break
                else:
                    blocked.add(type_key)

            if not candidates_by_type:
                break
            candidates_by_type.sort(key=lambda item: item[0])
            choice = candidates_by_type[0]
            _, _, source_part, rotation, _moved, dx, dy, type_key = choice
            remaining[type_key].pop(0)
            placed_part = transform_part(source_part, rotation, dx, dy)
            placed.append(placed_part)
            sheet_parts.append(placed_part)
            if active is None:
                active = type_key
            # A type that failed before may fit after the geometry changed.
            blocked.discard(active)

        if not sheet_parts:
            raise RuntimeError("edge packer made no progress")
        area = sum(part.area for part in sheet_parts)
        print(
            f"sheet {len(sheets)+1:02d}: parts={len(sheet_parts):2d} "
            f"fill={area/(sheet_w*sheet_h)*100:5.1f}% "
            f"types={dict(sorted((k, sum(1 for p in sheet_parts if p.original_number==k or (k.startswith('UNIQUE:') and p.id==int(k.split(':')[1])))) for k in {str(p.original_number) for p in sheet_parts}))}"
        )
        sheets.append(sheet_parts)
    return sheets


def enumerate_mixed_blocks(bases: dict[str, object], max_n: int, beam: int):
    """Beam-search compact contact blocks using any of the seven families."""
    @dataclass
    class Mixed:
        items: list[tuple[str, float, object]]
        union: object
        fill: float
        bbox: tuple[float, float]
        contact: float

    current = {}
    # Seed the search with each family in normalized coordinates.
    for label, base in bases.items():
        items, union = normalize_cluster([(0.0, base)])
        b = union.bounds
        current[(label, round(b[2] - b[0], 1), round(b[3] - b[1], 1))] = Mixed(
            items=[(label, 0.0, items[0][1])],
            union=union,
            fill=1.0,
            bbox=(b[2] - b[0], b[3] - b[1]),
            contact=0.0,
        )
    for n in range(2, max_n + 1):
        nxt = {}
        for cluster in current.values():
            placed = [item[2] for item in cluster.items]
            for label, base in bases.items():
                for rotation, moved, contact, _dx, _dy in contact_transforms(base, placed):
                    candidate = [(t, a, p) for t, a, p in cluster.items] + [
                        (label, rotation, moved)
                    ]
                    norm_items, union = normalize_cluster(
                        [(angle, poly) for _, angle, poly in candidate]
                    )
                    if union.geom_type != "Polygon":
                        continue
                    norm_items, union = orient_cluster(norm_items, union)
                    labelled = [
                        (candidate[i][0], norm_items[i][0], norm_items[i][1])
                        for i in range(len(candidate))
                    ]
                    b = union.bounds
                    box = max((b[2] - b[0]) * (b[3] - b[1]), 1.0)
                    fill = union.area / box
                    total_contact = cluster.contact + contact
                    # Canonical count signature helps deduplicate equivalent
                    # layouts whose floating-point bounds differ by microns.
                    counts = tuple(
                        sum(1 for item in labelled if item[0] == key)
                        for key in sorted(bases)
                    )
                    sig = (
                        counts,
                        round(b[2] - b[0], 1),
                        round(b[3] - b[1], 1),
                        round(fill, 3),
                    )
                    existing = nxt.get(sig)
                    if existing is None or total_contact > existing.contact:
                        nxt[sig] = Mixed(
                            items=labelled,
                            union=union,
                            fill=fill,
                            bbox=(b[2] - b[0], b[3] - b[1]),
                            contact=total_contact,
                        )
        ranked = sorted(
            nxt.values(),
            key=lambda cl: (-cl.fill, cl.bbox[0] * cl.bbox[1], -cl.contact),
        )
        current = {
            (
                tuple(sum(1 for item in cl.items if item[0] == key) for key in sorted(bases)),
                round(cl.bbox[0], 1),
                round(cl.bbox[1], 1),
                round(cl.fill, 3),
            ): cl
            for cl in ranked[:beam]
        }
        print(f"mixed n={n}: candidates={len(nxt)}")
        for cl in ranked[:15]:
            counts = {}
            for label, _, _ in cl.items:
                counts[label] = counts.get(label, 0) + 1
            print(
                f"  fill={cl.fill*100:6.2f}% "
                f"bbox={cl.bbox[0]:7.1f}x{cl.bbox[1]:7.1f} "
                f"contact={cl.contact:8.1f} {counts}"
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--digit", default="4")
    parser.add_argument("--max-n", type=int, default=8)
    parser.add_argument("--beam", type=int, default=80)
    parser.add_argument("--pack", action="store_true")
    parser.add_argument("--material", default="04B")
    parser.add_argument("--strategy", default="rect")
    parser.add_argument("--global-choice", action="store_true")
    parser.add_argument("--seed-type", default=None)
    parser.add_argument("--mixed", action="store_true")
    args = parser.parse_args()
    parts = load_parts()
    if args.pack:
        selected = [p for p in parts if p.material_group == args.material]
        seed_key = args.seed_type
        result = greedy_pack_material(
            selected,
            strategy=args.strategy,
            cluster_first=not args.global_choice,
            seed_digit=seed_key,
        )
        print("TOTAL", len(result))
        return
    if args.mixed:
        bases = {
            digit: next(
                part.outer_polygon
                for part in parts
                if part.original_number == f"04B{digit}"
            )
            for digit in "1234567"
        }
        enumerate_mixed_blocks(bases, args.max_n, args.beam)
        return
    base = next(
        part.outer_polygon
        for part in parts
        if part.original_number == f"04B{args.digit}"
    )
    enumerate_blocks(base, args.max_n, args.beam)


if __name__ == "__main__":
    main()
