# -*- coding: utf-8 -*-
"""Extract elevation stone panels, niches and door openings from a DXF.

This is the historical 悦府 elevation extraction workflow, converted from a
hard-coded one-off script into an explicit CLI.  The geometry rules are kept
unchanged; source and output paths are now supplied by the caller.

Usage::

    python -X utf8 scripts/extract_elevation_panels.py \
        <elevation.dxf> --out-dir <output-dir>
"""

from __future__ import annotations

import argparse
import collections
import csv
import math
import statistics
from pathlib import Path

import ezdxf
from shapely.geometry import LineString, box
from shapely.ops import polygonize, unary_union

DEFAULT_OUTPUT_PREFIX = "悦府顶层_立面石材"
CSV_FIELDS = [
    "编号",
    "类型",
    "立面",
    "材料",
    "长mm",
    "宽mm",
    "面积m2",
    "抽槽",
    "备注",
    "X",
    "Y",
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract elevation panels, niches and doors from a DXF.",
    )
    parser.add_argument("dxf", type=Path, help="source elevation DXF")
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="directory for the extracted DXF and CSV",
    )
    parser.add_argument(
        "--prefix",
        default=DEFAULT_OUTPUT_PREFIX,
        help=f"output filename prefix (default: {DEFAULT_OUTPUT_PREFIX})",
    )
    return parser


def extract_elevation_panels(
    dxf_path: Path,
    out_dir: Path,
    *,
    output_prefix: str = DEFAULT_OUTPUT_PREFIX,
) -> dict:
    """Run the elevation extraction and return an output summary."""
    out_dir.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    titles, materials, segs = [], [], []
    for entity in msp:
        if entity.dxftype() == "TEXT":
            text = str(entity.dxf.text).strip()
            if "材料：" in text or "材料:" in text:
                materials.append((text, entity.dxf.insert.x, entity.dxf.insert.y))
            elif (
                "立面" in text or "背景墙" in text or "造型墙面" in text
            ) and "平面" not in text:
                titles.append((text, entity.dxf.insert.x, entity.dxf.insert.y))
        pts = []
        if entity.dxftype() == "LINE":
            pts = [
                (entity.dxf.start.x, entity.dxf.start.y),
                (entity.dxf.end.x, entity.dxf.end.y),
            ]
        elif entity.dxftype() == "LWPOLYLINE":
            pts = [(float(p[0]), float(p[1])) for p in entity.get_points()]
            if entity.closed and len(pts) > 2:
                pts.append(pts[0])
        elif entity.dxftype() == "ARC":
            center, radius = entity.dxf.center, entity.dxf.radius
            a0 = math.radians(entity.dxf.start_angle)
            a1 = math.radians(entity.dxf.end_angle)
            if a1 < a0:
                a1 += 2 * math.pi
            pts = [
                (
                    center.x + radius * math.cos(a0 + (a1 - a0) * i / 24),
                    center.y + radius * math.sin(a0 + (a1 - a0) * i / 24),
                )
                for i in range(25)
            ]
        for i in range(len(pts) - 1):
            start, end = pts[i], pts[i + 1]
            qa = (round(start[0]), round(start[1]))
            qb = (round(end[0]), round(end[1]))
            if qa != qb:
                segs.append((qa[0], qa[1], qb[0], qb[1]))

    # 抽槽打线
    vertical_groups = collections.defaultdict(list)
    for x0, y0, x1, y1 in segs:
        if abs(x0 - x1) < 0.6 and abs(y0 - y1) > 200:
            vertical_groups[(min(y0, y1), max(y0, y1))].append(x0)
    hatch = []
    for (y0, y1), xs in vertical_groups.items():
        xs = sorted(xs)
        if len(xs) < 5:
            continue
        gaps = [b - a for a, b in zip(xs, xs[1:]) if b - a > 0.5]
        if gaps and statistics.median(gaps) <= 50:
            hatch.append((xs[0], y0, xs[-1], y1))

    def in_hatch(segment: tuple[float, float, float, float]) -> bool:
        x0, y0, x1, y1 = segment
        if abs(x0 - x1) >= 0.6 or abs(y0 - y1) <= 200:
            return False
        yy0, yy1 = min(y0, y1), max(y0, y1)
        return any(
            hx0 - 1 <= x0 <= hx1 + 1 and hy0 - 1 <= yy0 and yy1 <= hy1 + 1
            for hx0, hy0, hx1, hy1 in hatch
        )

    clean = [segment for segment in segs if not in_hatch(segment)]
    faces = [
        face
        for face in polygonize(
            unary_union(
                [
                    LineString([(s[0], s[1]), (s[2], s[3])])
                    for s in clean
                ]
            )
        )
        if 20000 <= face.area <= 3.2e6
        and min(
            face.bounds[2] - face.bounds[0],
            face.bounds[3] - face.bounds[1],
        )
        >= 50
        and max(
            face.bounds[2] - face.bounds[0],
            face.bounds[3] - face.bounds[1],
        )
        / max(
            min(
                face.bounds[2] - face.bounds[0],
                face.bounds[3] - face.bounds[1],
            ),
            1e-9,
        )
        <= 8
    ]

    # 门：一个矩形被对角线切成两个三角形 —— 同包围盒的两块三角面合成一个门
    by_bbox = collections.defaultdict(list)
    for face in faces:
        b = face.bounds
        key = (
            round(b[0] / 2) * 2,
            round(b[1] / 2) * 2,
            round(b[2] / 2) * 2,
            round(b[3] / 2) * 2,
        )
        by_bbox[key].append(face)

    doors = set()
    door_rects = []

    # A. 单个三角面：三个顶点都在包围盒角上 → 门框的一半
    for face in faces:
        coords = list(face.exterior.coords)[:-1]
        if len(coords) != 3:
            continue
        b = face.bounds
        corners = [
            (b[0], b[1]),
            (b[2], b[1]),
            (b[2], b[3]),
            (b[0], b[3]),
        ]

        def on_corner(point) -> bool:
            return any(
                abs(point[0] - corner[0]) <= 2
                and abs(point[1] - corner[1]) <= 2
                for corner in corners
            )

        if all(on_corner(point) for point in coords):
            doors.add(id(face))
            door_rects.append(
                (round(b[0]), round(b[1]), round(b[2]), round(b[3]))
            )

    # B. 同包围盒的两块三角面
    for key, items in by_bbox.items():
        if len(items) != 2:
            continue
        x0, y0, x1, y1 = key
        bbox_area = (x1 - x0) * (y1 - y0)
        if bbox_area <= 0:
            continue
        if (
            all(len(face.exterior.coords) == 4 for face in items)
            and abs(sum(face.area for face in items) - bbox_area)
            <= 0.01 * bbox_area
        ):
            doors.update(id(face) for face in items)
            door_rects.append((x0, y0, x1, y1))
    print("门（对角线矩形）:", len(door_rects))

    # 壁龛：>=4 个同尺寸小面，集中在一处
    by_size = collections.defaultdict(list)
    for face in faces:
        b = face.bounds
        by_size[
            (
                round((b[2] - b[0]) / 2) * 2,
                round((b[3] - b[1]) / 2) * 2,
            )
        ].append(face)
    niches = set()
    niche_groups = []
    for (width, height), items in by_size.items():
        if len(items) < 4 or width * height > 0.20e6:
            continue
        xs = [face.bounds[0] for face in items] + [
            face.bounds[2] for face in items
        ]
        ys = [face.bounds[1] for face in items] + [
            face.bounds[3] for face in items
        ]
        if max(xs) - min(xs) <= 2500 and max(ys) - min(ys) <= 3000:
            niches.update(id(face) for face in items)
            niche_groups.append(items)

    def assign(face) -> str | None:
        centroid = face.centroid
        best = None
        for name, tx, ty in titles:
            if ty + 50 <= centroid.y <= ty + 2800 and abs(centroid.x - tx) <= 2500:
                distance = abs(centroid.x - tx) + 0.2 * abs(centroid.y - (ty + 1200))
                if best is None or distance < best[0]:
                    best = (distance, name)
        if best:
            return best[1]
        # 兜底：最近的标题（放宽到 4000mm），避免壁龛落在标题格之外被丢掉
        near = None
        for name, tx, ty in titles:
            distance = math.hypot(centroid.x - tx, centroid.y - ty)
            if distance <= 4000 and (near is None or distance < near[0]):
                near = (distance, name)
        return near[1] if near else None

    buckets = collections.defaultdict(list)
    for face in faces:
        name = assign(face)
        if name:
            buckets[name].append(face)

    def grooved(face) -> bool:
        b = face.bounds
        return any(
            b[0] >= hx0 - 2
            and b[2] <= hx1 + 2
            and b[1] >= hy0 - 2
            and b[3] <= hy1 + 2
            for hx0, hy0, hx1, hy1 in hatch
        )

    out = ezdxf.new()
    out.units = 4
    for name, color in (
        ("ELEV", 8),
        ("OUTER", 7),
        ("HOLES", 5),
        ("NUMBERS", 3),
        ("GROOVES", 1),
        ("DOOR", 9),
        ("NICHE", 30),
        ("HOST_PROPOSED", 4),
        ("MATERIAL", 6),
        ("HATCH_MARK", 4),
    ):
        out.layers.add(name, color=color)
    modelspace = out.modelspace()
    for hx0, hy0, hx1, hy1 in hatch:
        modelspace.add_lwpolyline(
            [(hx0, hy0), (hx1, hy0), (hx1, hy1), (hx0, hy1)],
            close=True,
            dxfattribs={"layer": "HATCH_MARK"},
        )

    rows = []
    stone_count = door_count = niche_count = 0
    host_note = []
    for name, tx, ty in sorted(titles, key=lambda item: item[1]):
        sheet_faces = buckets.get(name, [])
        if not sheet_faces:
            continue
        cx = sum(face.centroid.x for face in sheet_faces) / len(sheet_faces)
        cy = sum(face.centroid.y for face in sheet_faces) / len(sheet_faces)
        material = (
            min(materials, key=lambda item: math.hypot(item[1] - cx, item[2] - cy))[0]
            if materials
            else ""
        )
        bx = min(face.bounds[0] for face in sheet_faces)
        by = min(face.bounds[1] for face in sheet_faces)
        modelspace.add_text(
            name,
            height=100,
            dxfattribs={"layer": "ELEV", "insert": (bx, by - 300)},
        )
        if material:
            modelspace.add_text(
                material,
                height=80,
                dxfattribs={"layer": "MATERIAL", "insert": (bx, by - 450)},
            )

        for face in sorted(
            sheet_faces,
            key=lambda item: (-item.bounds[3], item.bounds[0]),
        ):
            b = face.bounds
            width, height = b[2] - b[0], b[3] - b[1]
            if id(face) in doors:
                door_count += 1
                rows.append(
                    {
                        "编号": "D-%03d" % door_count,
                        "类型": "门",
                        "立面": name,
                        "材料": material,
                        "长mm": round(max(width, height), 1),
                        "宽mm": round(min(width, height), 1),
                        "面积m2": round(face.area / 1e6, 4),
                        "抽槽": "",
                        "备注": "框内斜线=门，不做石材",
                        "X": round(b[0]),
                        "Y": round(b[1]),
                    }
                )
                continue
            if id(face) in niches:
                niche_count += 1
                label = "N-%03d" % niche_count
                modelspace.add_lwpolyline(
                    [(x, y) for x, y, *_ in face.exterior.coords],
                    close=True,
                    dxfattribs={"layer": "NICHE"},
                )
                modelspace.add_text(
                    label,
                    height=40,
                    dxfattribs={
                        "layer": "NICHE",
                        "insert": (b[0] + width / 2 - 30, b[1] + height / 2 - 15),
                    },
                )
                rows.append(
                    {
                        "编号": label,
                        "类型": "壁龛",
                        "立面": name,
                        "材料": material,
                        "长mm": round(max(width, height), 1),
                        "宽mm": round(min(width, height), 1),
                        "面积m2": round(face.area / 1e6, 4),
                        "抽槽": "",
                        "备注": "壁龛用材单独列",
                        "X": round(b[0]),
                        "Y": round(b[1]),
                    }
                )
                continue
            stone_count += 1
            label = "S-%03d" % stone_count
            rings = [face.exterior] + list(face.interiors)
            for ring_index, ring in enumerate(rings):
                modelspace.add_lwpolyline(
                    [(x, y) for x, y, *_ in ring.coords],
                    close=True,
                    dxfattribs={
                        "layer": "HOLES" if ring_index else "OUTER",
                    },
                )
            is_grooved = grooved(face)
            modelspace.add_text(
                label,
                height=min(60, max(25, min(width, height) / 6)),
                dxfattribs={
                    "layer": "NUMBERS",
                    "insert": (b[0] + width / 2 - 40, b[1] + height / 2 - 20),
                },
            )
            if is_grooved:
                modelspace.add_text(
                    "5x5抽槽见光",
                    height=min(45, max(20, min(width, height) / 10)),
                    dxfattribs={
                        "layer": "GROOVES",
                        "insert": (b[0] + 20, b[1] + 20),
                    },
                )
            rows.append(
                {
                    "编号": label,
                    "类型": "石材板",
                    "立面": name,
                    "材料": material,
                    "长mm": round(max(width, height), 1),
                    "宽mm": round(min(width, height), 1),
                    "面积m2": round(face.area / 1e6, 4),
                    "抽槽": "是" if is_grooved else "",
                    "备注": "",
                    "X": round(b[0]),
                    "Y": round(b[1]),
                }
            )

    # 壁龛所在大板：按邻近竖/横线取包围矩形，扣除壁龛格
    for group_index, items in enumerate(niche_groups, 1):
        xs0 = min(face.bounds[0] for face in items)
        xs1 = max(face.bounds[2] for face in items)
        ys0 = min(face.bounds[1] for face in items)
        ys1 = max(face.bounds[3] for face in items)
        vclose = [
            x0
            for x0, y0, x1, y1 in segs
            if abs(x0 - x1) < 1 and x0 < xs0 and x0 >= xs0 - 900
        ]
        vclose2 = [
            x0
            for x0, y0, x1, y1 in segs
            if abs(x0 - x1) < 1 and x0 > xs1 and x0 <= xs1 + 900
        ]
        hclose = [
            y0
            for x0, y0, x1, y1 in segs
            if abs(y0 - y1) < 1 and y0 < ys0 and y0 >= ys0 - 600
        ]
        hclose2 = [
            y0
            for x0, y0, x1, y1 in segs
            if abs(y0 - y1) < 1 and y0 > ys1 and y0 <= ys1 + 600
        ]
        hx0 = min(vclose) if vclose else xs0
        hx1 = max(vclose2) if vclose2 else xs1
        hy0 = min(hclose) if hclose else ys0
        hy1 = max(hclose2) if hclose2 else ys1
        host = box(hx0, hy0, hx1, hy1)
        for face in items:
            host = host.difference(face)
        modelspace.add_lwpolyline(
            [(hx0, hy0), (hx1, hy0), (hx1, hy1), (hx0, hy1)],
            close=True,
            dxfattribs={"layer": "HOST_PROPOSED"},
        )
        for ring in [host.exterior] + list(host.interiors):
            modelspace.add_lwpolyline(
                [(x, y) for x, y, *_ in ring.coords],
                close=True,
                dxfattribs={"layer": "HOST_PROPOSED"},
            )
        host_note.append(
            (group_index, len(items), hx1 - hx0, hy1 - hy0),
        )

    for x0, y0, x1, y1 in door_rects:
        modelspace.add_lwpolyline(
            [(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
            close=True,
            dxfattribs={"layer": "DOOR"},
        )
        modelspace.add_text(
            "门",
            height=60,
            dxfattribs={
                "layer": "DOOR",
                "insert": ((x0 + x1) / 2 - 30, (y0 + y1) / 2 - 20),
            },
        )

    output_dxf = out_dir / f"{output_prefix}_原位_v2.dxf"
    out.saveas(str(output_dxf))
    output_csv = out_dir / f"{output_prefix}_清单_v2.csv"
    with output_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    return {
        "dxf_path": str(output_dxf),
        "csv_path": str(output_csv),
        "stone_panels": stone_count,
        "niches": niche_count,
        "doors": door_count,
        "host_notes": host_note,
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = extract_elevation_panels(
        args.dxf,
        args.out_dir,
        output_prefix=args.prefix,
    )
    rows = result["rows"]
    print(
        "石材板 %d / 壁龛 %d / 门 %d"
        % (result["stone_panels"], result["niches"], result["doors"])
    )
    print(
        "石材面积 %.2f m2  壁龛面积 %.2f m2"
        % (
            sum(row["面积m2"] for row in rows if row["类型"] == "石材板"),
            sum(row["面积m2"] for row in rows if row["类型"] == "壁龛"),
        )
    )
    print("壁龛所在大板（拟定）:", result["host_notes"])
    print("DXF:", result["dxf_path"])
    print("CSV:", result["csv_path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
