"""Inspect the manually arranged demonstration sheet in the A delivery DXF."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import ezdxf
import shapely
import shapely.ops
from shapely import affinity
from shapely.geometry import Polygon

ROOT = Path(__file__).resolve().parents[1]
DXF = (
    ROOT
    / "output"
    / "20261220_141556_东莞奥特莱斯1_水刀排板_自适应最终"
    / "交付"
    / "东莞奥特莱斯1_nested_3200x1600A.dxf"
)


def poly(entity):
    return Polygon([(float(p[0]), float(p[1])) for p in entity.get_points("xy")])


def main() -> None:
    doc = ezdxf.readfile(DXF)
    msp = doc.modelspace()
    by_handle = {entity.dxf.handle: entity for entity in msp}

    borders = [
        entity
        for entity in msp
        if entity.dxftype() == "LWPOLYLINE"
        and entity.dxf.layer == "SHEET_BORDER"
    ]
    demo_border = next(entity for entity in borders if entity.dxf.handle == "A2C")
    bx0, by0, bx1, by1 = poly(demo_border).bounds
    print("DEMO BORDER", demo_border.dxf.handle, (bx0, by0, bx1, by1))
    print("NEARBY ANNOTATIONS")
    for entity in msp:
        if entity.dxftype() not in {"TEXT", "MTEXT"}:
            continue
        insert = entity.dxf.insert
        if (
            bx0 - 200 <= insert.x <= bx1 + 200
            and by0 - 200 <= insert.y <= by1 + 200
        ):
            text = (
                entity.dxf.text
                if entity.dxftype() == "TEXT"
                else entity.plain_text()
            )
            print(entity.dxf.handle, entity.dxf.layer, repr(text), tuple(round(v, 3) for v in insert)[:2])

    demo = []
    for group_name, group in doc.groups:
        entities = [by_handle[handle] for handle in group.handles()]
        if not any(entity.dxf.handle == "A2C" for entity in entities):
            outers = [
                entity
                for entity in entities
                if entity.dxftype() == "LWPOLYLINE"
                and entity.dxf.layer == "OUTER"
            ]
            numbers = [
                entity
                for entity in entities
                if entity.dxftype() == "TEXT"
                and entity.dxf.layer == "NUMBERS"
            ]
            if not outers or not numbers:
                continue
            p = poly(outers[0])
            x0, y0, x1, y1 = p.bounds
            if not (
                bx0 - 10 <= x0 <= bx1 + 10
                and by0 - 10 <= y0 <= by1 + 10
            ):
                continue
            demo.append((group_name, outers[0], numbers[0], p))

    demo.sort(key=lambda item: item[0])
    print("DEMO GROUPS", len(demo))
    polygons = []
    for name, outer, number, p in demo:
        x0, y0, x1, y1 = p.bounds
        coords = list(p.exterior.coords)[:-1]
        print(
            name,
            outer.dxf.handle,
            number.dxf.text,
            "color",
            outer.dxf.color,
            "local-bounds",
            tuple(round(value, 3) for value in (x0 - bx0, y0 - by0, x1 - bx0, y1 - by0)),
            "size",
            (round(x1 - x0, 3), round(y1 - y0, 3)),
            "area",
            round(p.area, 2),
            "vertices",
            len(coords),
        )
        print("  coords", [(round(x - bx0, 3), round(y - by0, 3)) for x, y in coords])
        polygons.append((name, number.dxf.text, p))

    print("PAIRWISE")
    for i in range(len(polygons)):
        for j in range(i + 1, len(polygons)):
            ni, li, pi = polygons[i]
            nj, lj, pj = polygons[j]
            inter = pi.intersection(pj)
            if not inter.is_empty:
                print(ni, nj, "intersection", round(inter.area, 6))
            gap = pi.distance(pj)
            if gap <= 20:
                nearest = shapely.ops.nearest_points(pi, pj)
                print(
                    ni,
                    nj,
                    "distance",
                    round(gap, 4),
                    "nearest",
                    tuple(round(v, 3) for point in nearest for v in (point.x - bx0, point.y - by0)),
                )

    by_name = {name: (number, polygon) for name, _outer, number, polygon in demo}
    pair_names = (("*A1", "*A2"), ("*A3", "*A4"), ("*A5", "*A6"), ("*A7", "*A8"))
    print("INTERLOCK PAIRS")
    centers = []
    for left, right in pair_names:
        left_label, left_poly = by_name[left]
        right_label, right_poly = by_name[right]
        left_number = left_label.dxf.text
        right_number = right_label.dxf.text
        pair_union = shapely.union_all([left_poly, right_poly], grid_size=0.001)
        x0, y0, x1, y1 = pair_union.bounds
        shared = left_poly.boundary.intersection(
            right_poly.boundary.buffer(0.002)
        ).length
        part_area = left_poly.area + right_poly.area
        bbox_area = (x1 - x0) * (y1 - y0)
        centers.append(pair_union.centroid)
        print(
            left,
            left_number,
            "+",
            right,
            right_number,
            "local-bounds",
            tuple(round(v, 3) for v in (x0 - bx0, y0 - by0, x1 - bx0, y1 - by0)),
            "module-size",
            (round(x1 - x0, 3), round(y1 - y0, 3)),
            "bbox-fill",
            round(part_area / bbox_area * 100, 2),
            "shared-edge-mm",
            round(shared, 2),
        )
    print(
        "PAIR CENTER PITCHES",
        "horizontal-row1",
        round(centers[3].x - centers[0].x, 3),
        "horizontal-row2",
        round(centers[2].x - centers[1].x, 3),
        "vertical-col1",
        round(centers[1].y - centers[0].y, 3),
        "vertical-col2",
        round(centers[2].y - centers[3].y, 3),
    )

    union = shapely.union_all([item[3] for item in demo], grid_size=0.001)
    ux0, uy0, ux1, uy1 = union.bounds
    part_area = sum(item[3].area for item in demo)
    bbox_area = (ux1 - ux0) * (uy1 - uy0)
    print(
        "ALL",
        "local-union-bounds",
        tuple(round(v, 3) for v in (ux0 - bx0, uy0 - by0, ux1 - bx0, uy1 - by0)),
        "union-size",
        (round(ux1 - ux0, 3), round(uy1 - uy0, 3)),
        "part-area",
        round(part_area, 2),
        "bbox-fill",
        round(part_area / bbox_area * 100, 2),
        "sheet-fill",
        round(part_area / ((bx1 - bx0) * (by1 - by0)) * 100, 2),
    )

    # Determine each part's rigid transform from the first part in the global
    # sheet coordinate system.  This identifies repetitions such as 180°.
    base = demo[0][3]
    base_centroid = base.centroid
    print("RIGID TRANSFORMS RELATIVE TO", demo[0][0], demo[0][2].dxf.text)
    for name, outer, number, p in demo:
        best = None
        for angle in (0, 45, 90, 135, 180, 225, 270, 315):
            rotated = affinity.rotate(base, angle, origin=base_centroid)
            dx = p.centroid.x - rotated.centroid.x
            dy = p.centroid.y - rotated.centroid.y
            shifted = affinity.translate(rotated, xoff=dx, yoff=dy)
            symmetric_diff = shifted.symmetric_difference(p).area
            key = (symmetric_diff, angle)
            if best is None or key < best[0]:
                best = (key, angle, dx, dy, shifted)
        (_diff, angle), _, dx, dy, _shifted = best
        # Re-base the affine answer to a canonical 0° pose whose minimum
        # rotated x/y are zero, so placement angles are comparable directly.
        print(
            name,
            number.dxf.text,
            "angle-from-A1",
            angle,
            "symdiff-mm2",
            round(best[0][0], 6),
        )

    # Print nearest vertex distances between parts to reveal systematic pitch.
    print("CENTERS local to border")
    for name, outer, number, p in demo:
        print(
            name,
            number.dxf.text,
            round(p.centroid.x - bx0, 3),
            round(p.centroid.y - by0, 3),
        )


if __name__ == "__main__":
    main()
