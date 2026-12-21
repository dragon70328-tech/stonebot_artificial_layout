"""Decode curved REGION boundaries overlooked by the Dongguan-2 profile."""

from __future__ import annotations

import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ezdxf import recover
from ezdxf.acis import entities as acis_entities
from ezdxf.acis.sab import SabDataLoader
from ezdxf.math import Matrix44, Vec3
from shapely.geometry import Polygon

from src.workflow import prepare_drawing

SOURCE = Path(r"C:\Users\drago\Desktop\临时文件\AI识图文件\东莞奥特莱斯2.dxf")


def _read_transform(self):
    vectors = []
    for _ in range(4):
        token = self.data[self.index]
        self.index += 1
        vectors.append(token.value)
    # Transform.restore_data expects 3x3 row-major values followed by the
    # translation (it inserts the fourth homogeneous column itself).
    rows = list(vectors[:3])
    translation = vectors[3]
    return [
        rows[0][0], rows[0][1], rows[0][2],
        rows[1][0], rows[1][1], rows[1][2],
        rows[2][0], rows[2][1], rows[2][2],
        translation[0], translation[1], translation[2],
    ]


def _capture_unknown(self, loader):
    self._raw_tokens = list(loader.data)


SabDataLoader.read_transform = _read_transform
acis_entities.AcisEntity.restore_data = _capture_unknown


def _walk(root):
    seen = set()

    def visit(node):
        if (
            not isinstance(node, acis_entities.AcisEntity)
            or node.is_none
            or id(node) in seen
        ):
            return
        seen.add(id(node))
        yield node
        for value in vars(node).values():
            if isinstance(value, acis_entities.AcisEntity):
                yield from visit(value)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    yield from visit(item)

    yield from visit(root)


def _apply(matrix: Matrix44, point):
    value = matrix.transform(Vec3(*point))
    return (float(value.x), float(value.y), float(value.z))


def _ellipse_data(curve, matrix):
    tokens = curve._raw_tokens
    values = [token.value for token in tokens]
    # token 0 is the ACIS pattern pointer; geometry starts at token 1.
    center = tuple(values[1])
    normal = Vec3(*values[2]).normalize()
    major = Vec3(*values[3])
    ratio = float(values[4])
    return center, normal, major, ratio


def _ellipse_point(data, param, matrix):
    center, normal, major, ratio = data
    minor = normal.cross(major) * ratio
    local = (
        center[0] + major.x * math.cos(param) + minor.x * math.sin(param),
        center[1] + major.y * math.cos(param) + minor.y * math.sin(param),
        center[2] + major.z * math.cos(param) + minor.z * math.sin(param),
    )
    return _apply(matrix, local)


def _decode_region(entity):
    body = acis_entities.load(entity.acis_data)[0]
    matrix = body.transform.matrix
    nodes = list(_walk(body))
    loop = next(node for node in nodes if type(node).__name__ == "Loop")
    edge_items = []
    coedge = loop.coedge
    first = coedge
    while True:
        edge = coedge.edge
        curve = edge.curve
        start_vertex = _apply(
            matrix, edge.start_vertex.point.location
        )
        end_vertex = _apply(
            matrix, edge.end_vertex.point.location
        )
        if type(curve).__name__ == "StraightCurve":
            segment = {
                "kind": "line",
                "start": start_vertex,
                "end": end_vertex,
                "start_param": float(edge.start_param),
                "end_param": float(edge.end_param),
                "sense": bool(coedge.sense),
            }
        else:
            ellipse = _ellipse_data(curve, matrix)
            start_param = float(edge.start_param)
            end_param = float(edge.end_param)
            if coedge.sense:
                check_start, check_end = end_param, start_param
            else:
                check_start, check_end = start_param, end_param
            sampled = _ellipse_point(ellipse, check_start, matrix)
            sampled_end = _ellipse_point(ellipse, check_end, matrix)
            segment = {
                "kind": "ellipse",
                "start": start_vertex,
                "end": end_vertex,
                "start_param": start_param,
                "end_param": end_param,
                "sense": bool(coedge.sense),
                "ellipse": ellipse,
                "check_start": sampled,
                "check_end": sampled_end,
            }
        edge_items.append(segment)
        coedge = coedge.next_coedge
        if coedge is first:
            break
    return matrix, edge_items


def _sample_region(matrix, segments, samples=64):
    points = []
    for segment in segments:
        points.append(segment["start"])
        if segment["kind"] == "ellipse":
            start = segment["start_param"]
            end = segment["end_param"]
            if segment["sense"]:
                start, end = end, start
            for index in range(1, samples):
                param = start + (end - start) * index / samples
                points.append(
                    _ellipse_point(segment["ellipse"], param, matrix)
                )
        points.append(segment["end"])
    return points


def main():
    doc, _auditor = recover.readfile(str(SOURCE))
    regions = [
        entity
        for entity in doc.modelspace()
        if entity.dxftype() == "REGION"
    ]
    prepared = prepare_drawing(
        str(SOURCE),
        skip_unnumbered=False,
        use_case_library=False,
    )
    open_parts = [
        part for part in prepared.parts if part.closure_gap > 0.01
    ]
    by_handle = {part.outer_handle: part for part in open_parts}
    print(
        "open parts",
        len(open_parts),
        "regions",
        len(regions),
    )
    match_rows = []
    for region in regions:
        matrix, segments = _decode_region(region)
        points = _sample_region(matrix, segments)
        polygon = Polygon([(x, y) for x, y, _z in points]).buffer(0)
        # Match the corresponding open polyline by symmetric-difference area.
        best = None
        for part in open_parts:
            diff = polygon.symmetric_difference(part.outer_polygon).area
            key = (diff, part.outer_handle)
            if best is None or key < best[0]:
                best = (key, part)
        (diff, _handle), part = best
        match_rows.append(
            (
                region.dxf.handle,
                part.outer_handle,
                part.original_number,
                diff,
                polygon.area,
                len(segments),
                [item["kind"] for item in segments],
                segments,
                matrix,
                polygon,
            )
        )
    kinds = Counter()
    for row in match_rows:
        kinds.update(row[6])
    print("segment kinds", dict(kinds))
    print(
        "max symmetric difference mm2",
        round(max(row[3] for row in match_rows), 3),
        "median",
        round(sorted(row[3] for row in match_rows)[len(match_rows) // 2], 3),
    )
    for row in match_rows:
        region_handle, part_handle, label, diff, area, count, kinds_row, *_ = row
        if label in {"03B-18", "02B-17"} or diff > 5.0:
            print(
                "MATCH",
                region_handle,
                part_handle,
                label,
                "diff",
                round(diff, 3),
                "area",
                round(area, 1),
                kinds_row,
            )
    for row in match_rows:
        if row[2] in {"03B-18", "02B-17"}:
            print("\nDETAIL", row[0], row[1], row[2], "diff", row[3])
            matrix = row[8]
            for segment in row[7]:
                print(
                    " ",
                    segment["kind"],
                    "start",
                    tuple(round(v, 3) for v in segment["start"]),
                    "end",
                    tuple(round(v, 3) for v in segment["end"]),
                    "params",
                    round(segment["start_param"], 6),
                    round(segment["end_param"], 6),
                    "sense",
                    segment["sense"],
                )
                if segment["kind"] == "ellipse":
                    center, normal, major, ratio = segment["ellipse"]
                    print(
                        "   center",
                        tuple(
                            round(v, 3)
                            for v in _apply(matrix, center)
                        ),
                        "normal",
                        tuple(round(v, 6) for v in normal),
                        "major",
                        tuple(round(v, 6) for v in major),
                        "ratio",
                        ratio,
                        "check",
                        tuple(
                            round(v, 3)
                            for v in segment["check_start"]
                        ),
                        tuple(
                            round(v, 3)
                            for v in segment["check_end"]
                        ),
                    )


if __name__ == "__main__":
    main()
