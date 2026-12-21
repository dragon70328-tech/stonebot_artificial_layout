"""Research prototype: pack contact-built pair modules as oriented blocks."""

from __future__ import annotations

import argparse
import math
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "_analysis") not in sys.path:
    sys.path.insert(0, str(ROOT / "_analysis"))

import experiment_irregular_blocks as exp


@dataclass
class Block:
    id: int
    kind: str
    width: float
    height: float
    area: float
    part_area: float
    count: int


@dataclass(frozen=True)
class Placement:
    block: Block
    rotation: int
    x: float
    y: float
    width: float
    height: float


@dataclass
class BlockPiece:
    digit: str
    rotation: float
    dx: float
    dy: float
    polygon: object


@dataclass
class MixedBlock:
    pieces: list[BlockPiece]
    union: object
    width: float
    height: float
    fill: float


def _orient_block_pieces(pieces: list[BlockPiece], union):
    """Apply a global rotation/translation minimizing the cluster bbox."""
    angles = {0.0}
    for edge in exp.edges(union):
        angle = exp.edge_angle(edge)
        angles.add((-angle) % 360.0)
        angles.add((90.0 - angle) % 360.0)
    best = None
    for angle in angles:
        rotated_union = (
            exp.affinity.rotate(union, angle, origin=(0.0, 0.0))
            if angle
            else union
        )
        x0, y0, x1, y1 = rotated_union.bounds
        box = (x1 - x0) * (y1 - y0)
        if best is None or box < best[0] - 1e-4:
            best = (box, angle, rotated_union)
    _, angle, rotated_union = best
    radians = math.radians(angle)
    cos_a, sin_a = math.cos(radians), math.sin(radians)
    oriented: list[BlockPiece] = []
    for piece in pieces:
        if angle:
            polygon = exp.affinity.rotate(piece.polygon, angle, origin=(0.0, 0.0))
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
            BlockPiece(
                digit=piece.digit,
                rotation=rotation,
                dx=dx,
                dy=dy,
                polygon=polygon,
            )
        )
    minx, miny, maxx, maxy = rotated_union.bounds
    shifted = [
        BlockPiece(
            digit=piece.digit,
            rotation=piece.rotation,
            dx=piece.dx - minx,
            dy=piece.dy - miny,
            polygon=exp.affinity.translate(
                piece.polygon,
                xoff=-minx,
                yoff=-miny,
            ),
        )
        for piece in oriented
    ]
    normalized_union = exp.affinity.translate(
        rotated_union,
        xoff=-minx,
        yoff=-miny,
    )
    return shifted, normalized_union


def search_mixed_block(
    bases: dict[str, object],
    composition: dict[str, int],
    *,
    beam: int = 40,
) -> MixedBlock | None:
    """Find a compact edge-contact block with an exact shape composition."""
    states: list[list[BlockPiece]] = []
    for digit, count in sorted(composition.items()):
        if count <= 0:
            continue
        base = bases[digit]
        minx, miny, _maxx, _maxy = base.bounds
        dx, dy = -minx, -miny
        normalized = exp.affinity.translate(base, xoff=dx, yoff=dy)
        states.append(
            [
                BlockPiece(
                    digit=digit,
                    rotation=0.0,
                    dx=dx,
                    dy=dy,
                    polygon=normalized,
                )
            ]
        )

    total = sum(composition.values())
    for _step in range(1, total):
        candidates = []
        seen = set()
        for state in states:
            counts = defaultdict(int)
            for piece in state:
                counts[piece.digit] += 1
            placed_polys = [piece.polygon for piece in state]
            for digit, target in composition.items():
                if counts[digit] >= target:
                    continue
                base = bases[digit]
                for rotation, moved, _contact, dx, dy in exp.contact_transforms(
                    base,
                    placed_polys,
                ):
                    new_piece = BlockPiece(
                        digit=digit,
                        rotation=rotation,
                        dx=dx,
                        dy=dy,
                        polygon=moved,
                    )
                    raw_pieces = state + [new_piece]
                    raw_union = exp.shapely.union_all(
                        [piece.polygon for piece in raw_pieces],
                        grid_size=0.001,
                    )
                    if raw_union.geom_type != "Polygon":
                        continue
                    pieces, union = _orient_block_pieces(raw_pieces, raw_union)
                    x0, y0, x1, y1 = union.bounds
                    width, height = x1 - x0, y1 - y0
                    box = max(width * height, 1.0)
                    fill = union.area / box
                    sig = (
                        tuple(
                            sum(1 for piece in pieces if piece.digit == key)
                            for key in sorted(composition)
                        ),
                        round(width, 1),
                        round(height, 1),
                        round(fill, 4),
                    )
                    if sig in seen:
                        continue
                    seen.add(sig)
                    candidates.append(
                        (
                            -fill,
                            box,
                            pieces,
                            union,
                            width,
                            height,
                            fill,
                        )
                    )
        candidates.sort(key=lambda item: (item[0], item[1]))
        states = [item[2] for item in candidates[:beam]]
        if not states:
            return None

    best = None
    for pieces in states:
        union = exp.shapely.union_all(
            [piece.polygon for piece in pieces],
            grid_size=0.001,
        )
        x0, y0, x1, y1 = union.bounds
        width, height = x1 - x0, y1 - y0
        fill = union.area / max(width * height, 1.0)
        key = (width * height, -fill)
        if best is None or key < best[0]:
            best = (
                key,
                MixedBlock(
                    pieces=pieces,
                    union=union,
                    width=width,
                    height=height,
                    fill=fill,
                ),
            )
    return best[1] if best else None


def best_pair_rect(a, b):
    best = None
    for rotation, moved, contact, dx, dy in exp.contact_transforms(b, [a]):
        union = exp.shapely.union(a, moved, grid_size=0.001)
        if union.geom_type != "Polygon":
            continue
        angles = [0.0]
        angles.extend((-exp.edge_angle(edge)) % 360 for edge in exp.edges(union))
        angles.extend((90.0 - exp.edge_angle(edge)) % 360 for edge in exp.edges(union))
        for angle in angles:
            rotated = (
                exp.affinity.rotate(union, angle, origin=(0.0, 0.0))
                if angle
                else union
            )
            x0, y0, x1, y1 = rotated.bounds
            width, height = x1 - x0, y1 - y0
            bbox_area = width * height
            if best is None or bbox_area < best[0] - 1e-4:
                best = (bbox_area, width, height, rotated.area)
    return best


def build_blocks(parts, material: str):
    selected = [part for part in parts if part.material_group == material]
    pools = defaultdict(list)
    for part in selected:
        original = str(part.original_number)
        if (
            len(original) >= 4
            and original[:3] == material
            and original[3:].isdigit()
        ):
            pools[original[3:]].append(part)
        else:
            pools[f"U{part.id}"].append(part)

    blocks = []
    next_id = 0
    for key in sorted(pools):
        items = pools[key]
        if key.startswith("U"):
            for part in items:
                b = part.outer_polygon.bounds
                width, height = b[2] - b[0], b[3] - b[1]
                blocks.append(
                    Block(
                        id=next_id,
                        kind=f"{material}{key}",
                        width=width,
                        height=height,
                        area=width * height,
                        part_area=part.area,
                        count=1,
                    )
                )
                next_id += 1
            continue
        while len(items) >= 2:
            a = items.pop(0)
            b = items.pop(0)
            best = best_pair_rect(a.outer_polygon, b.outer_polygon)
            if best is None:
                for single in (a, b):
                    bounds = single.outer_polygon.bounds
                    w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
                    blocks.append(
                        Block(
                            id=next_id,
                            kind=f"{material}{key}s",
                            width=w,
                            height=h,
                            area=w * h,
                            part_area=single.area,
                            count=1,
                        )
                    )
                    next_id += 1
            else:
                bbox_area, width, height, union_area = best
                blocks.append(
                    Block(
                        id=next_id,
                        kind=f"{material}{key}{key}",
                        width=width,
                        height=height,
                        area=bbox_area,
                        part_area=a.area + b.area,
                        count=2,
                    )
                )
                next_id += 1
        for single in items:
            bounds = single.outer_polygon.bounds
            w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
            blocks.append(
                Block(
                    id=next_id,
                    kind=f"{material}{key}s",
                    width=w,
                    height=h,
                    area=w * h,
                    part_area=single.area,
                    count=1,
                )
            )
            next_id += 1
    return blocks


def _contains(outer, inner, eps=1e-6):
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
        key = tuple(round(v, 5) for v in rect)
        if key in seen or rect[2] - rect[0] <= 0.05 or rect[3] - rect[1] <= 0.05:
            continue
        seen.add(key)
        unique.append(rect)
    return [
        rect
        for i, rect in enumerate(unique)
        if not any(i != j and _contains(other, rect) for j, other in enumerate(unique))
    ]


def maxrect_sheets(
    blocks,
    sheet_w: float = 3200.0,
    sheet_h: float = 1600.0,
    *,
    mode: str = "bssf",
    seed: int = 0,
    prefer_large: bool = True,
    allow_rotation: bool = True,
):
    remaining = list(blocks)
    rng = random.Random(seed)
    sheets: list[list[Placement]] = []
    while remaining:
        free = [(0.0, 0.0, sheet_w, sheet_h)]
        placed: list[Placement] = []
        while True:
            choices = []
            for index, block in enumerate(remaining):
                forms = [(0, block.width, block.height)]
                if allow_rotation and abs(block.width - block.height) > 1e-5:
                    forms.append((90, block.height, block.width))
                for rotation, width, height in forms:
                    for fx0, fy0, fx1, fy1 in free:
                        if width > fx1 - fx0 + 1e-5 or height > fy1 - fy0 + 1e-5:
                            continue
                        dx = fx1 - fx0 - width
                        dy = fy1 - fy0 - height
                        area_fit = dx * dy
                        short_fit = min(dx, dy)
                        long_fit = max(dx, dy)
                        contact = (
                            (width if fx0 <= 0.01 or fx1 >= sheet_w - 0.01 else 0.0)
                            + (height if fy0 <= 0.01 or fy1 >= sheet_h - 0.01 else 0.0)
                        )
                        if mode == "baf":
                            primary = (area_fit, short_fit)
                        elif mode == "bl":
                            primary = (fy0 + height, fx0)
                        elif mode == "long":
                            primary = (long_fit, short_fit)
                        elif mode == "contact":
                            primary = (-contact, area_fit)
                        elif mode == "area":
                            primary = (-block.area, area_fit)
                        elif mode == "random":
                            primary = (
                                area_fit / (block.area + 1.0)
                                + rng.uniform(0.0, 0.03),
                            )
                        else:  # bssf
                            primary = (short_fit, long_fit, fy0 + height, fx0)
                        large_bias = (
                            (-block.area, primary)
                            if prefer_large and mode not in {"area"}
                            else primary
                        )
                        choices.append(
                            (
                                large_bias,
                                index,
                                block,
                                rotation,
                                fx0,
                                fy0,
                                width,
                                height,
                            )
                        )
            if not choices:
                break
            choices.sort(key=lambda item: item[0])
            _, index, block, rotation, x, y, width, height = choices[0]
            placement = Placement(block, rotation, x, y, width, height)
            placed.append(placement)
            free = _split_free(free, (x, y, x + width, y + height))
            remaining.pop(index)
        if not placed:
            raise RuntimeError("no block fits an empty sheet")
        sheets.append(placed)
    return sheets


def sheet_metrics(sheets, sheet_w=3200.0, sheet_h=1600.0):
    output = []
    for sheet in sheets:
        bbox_area = sum(item.block.area for item in sheet)
        part_area = sum(item.block.part_area for item in sheet)
        count = sum(item.block.count for item in sheet)
        output.append(
            (
                count,
                part_area / (sheet_w * sheet_h),
                bbox_area / (sheet_w * sheet_h),
                bbox_area,
            )
        )
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--material", default="04B")
    parser.add_argument("--trials", type=int, default=100)
    args = parser.parse_args()
    parts = exp.load_parts()
    blocks = build_blocks(parts, args.material)
    total_part = sum(b.part_area for b in blocks)
    total_bbox = sum(b.area for b in blocks)
    print(
        f"blocks={len(blocks)} parts={sum(b.count for b in blocks)} "
        f"part_area={total_part/1e6:.3f} bbox_area={total_bbox/1e6:.3f} "
        f"bbox_lb={math.ceil(total_bbox/5.12e6)}"
    )
    by_kind = defaultdict(lambda: [0, 0.0, 0.0])
    for block in blocks:
        by_kind[block.kind][0] += 1
        by_kind[block.kind][1] += block.part_area
        by_kind[block.kind][2] += block.area
    for kind, (n, pa, ba) in sorted(by_kind.items()):
        print(
            f"  {kind:10s} n={n:2d} part={pa/1e6:.3f}m2 "
            f"bbox={ba/1e6:.3f}m2 fill={pa/ba*100:5.1f}%"
        )

    best = None
    modes = ["bssf", "baf", "bl", "long", "contact", "area", "random"]
    for trial in range(args.trials):
        mode = modes[trial % len(modes)]
        sheets = maxrect_sheets(
            blocks,
            mode=mode,
            seed=trial,
            prefer_large=trial % 2 == 0,
        )
        key = (len(sheets), sum(x[3] for x in sheet_metrics(sheets)))
        if best is None or key < best[0]:
            best = (key, mode, trial, sheets)
            print(
                f"trial {trial:3d} mode={mode:8s} sheets={len(sheets)} "
                f"bbox_used={sheet_metrics(sheets)[-1][3]/1e6:.3f}"
            )
    _, mode, trial, sheets = best
    print(f"BEST sheets={len(sheets)} mode={mode} trial={trial}")
    for index, metrics in enumerate(sheet_metrics(sheets), start=1):
        count, part_fill, bbox_fill, _ = metrics
        kinds = defaultdict(int)
        for item in sheets[index - 1]:
            kinds[item.block.kind] += 1
        print(
            f"sheet {index:02d}: parts={count:2d} "
            f"part_fill={part_fill*100:5.1f}% bbox_fill={bbox_fill*100:5.1f}% "
            f"{dict(sorted(kinds.items()))}"
        )


if __name__ == "__main__":
    main()
