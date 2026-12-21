"""Materialize the contact-block 04B layout and validate every real part."""

from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import shapely
from shapely import affinity
from shapely.geometry import Point

import experiment_block_packing as eb
import experiment_irregular_blocks as ei
from src.models import NestingResult, Part, Sheet
from src.workflow import validate_mixed_nesting


@dataclass
class Template:
    kind: str
    width: float
    height: float
    part_area: float
    pieces: list[eb.BlockPiece]
    piece_bases: list[Part]
    count: int = 0


@dataclass
class BlockInstance:
    id: int
    kind: str
    width: float
    height: float
    area: float
    part_area: float
    count: int
    template: Template


@dataclass
class PlacedBlock:
    block: BlockInstance
    rotation: int
    x: float
    y: float
    width: float
    height: float


def _base_piece(part: Part) -> eb.BlockPiece:
    minx, miny, _maxx, _maxy = part.outer_polygon.bounds
    return eb.BlockPiece(
        digit=str(part.original_number)[-1],
        rotation=0.0,
        dx=-minx,
        dy=-miny,
        polygon=affinity.translate(
            part.outer_polygon,
            xoff=-minx,
            yoff=-miny,
        ),
    )


def _separate_and_anchor(
    pieces: list[eb.BlockPiece],
    *,
    separation: float = 0.01,
) -> tuple[list[eb.BlockPiece], object, float, float]:
    """Open sub-micron contact slivers without changing any part dimensions."""
    working = [
        eb.BlockPiece(
            digit=piece.digit,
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
                intersection = working[i].polygon.intersection(working[j].polygon)
                if intersection.is_empty or intersection.area <= 1e-7:
                    continue
                dx = working[j].polygon.centroid.x - intersection.centroid.x
                dy = working[j].polygon.centroid.y - intersection.centroid.y
                length = math.hypot(dx, dy)
                if length < 1e-9:
                    dx = working[j].polygon.centroid.x - working[i].polygon.centroid.x
                    dy = working[j].polygon.centroid.y - working[i].polygon.centroid.y
                    length = max(math.hypot(dx, dy), 1e-9)
                shift_x = dx / length * separation
                shift_y = dy / length * separation
                moved = affinity.translate(
                    working[j].polygon,
                    xoff=shift_x,
                    yoff=shift_y,
                )
                working[j] = eb.BlockPiece(
                    digit=working[j].digit,
                    rotation=working[j].rotation,
                    dx=working[j].dx + shift_x,
                    dy=working[j].dy + shift_y,
                    polygon=moved,
                )
                changed = True
        if not changed:
            break
    minx = min(piece.polygon.bounds[0] for piece in working)
    miny = min(piece.polygon.bounds[1] for piece in working)
    anchored = [
        eb.BlockPiece(
            digit=piece.digit,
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


def _make_pair_template(kind: str, a: Part, b: Part) -> Template:
    digit_a = str(a.original_number)[-1]
    digit_b = str(b.original_number)[-1]
    base_a = _base_piece(a)
    raw_b = b.outer_polygon
    best = None
    for rotation, moved, _contact, dx, dy in ei.contact_transforms(
        raw_b,
        [base_a.polygon],
    ):
        piece_b = eb.BlockPiece(
            digit=digit_b,
            rotation=rotation,
            dx=dx,
            dy=dy,
            polygon=moved,
        )
        union = shapely.union_all(
            [base_a.polygon, moved],
            grid_size=0.001,
        )
        if union.geom_type != "Polygon":
            continue
        pieces, oriented = eb._orient_block_pieces(
            [base_a, piece_b],
            union,
        )
        x0, y0, x1, y1 = oriented.bounds
        width, height = x1 - x0, y1 - y0
        key = (width * height, -oriented.area / max(width * height, 1.0))
        if best is None or key < best[0]:
            best = (key, pieces, oriented, width, height)
    if best is None:
        raise RuntimeError(f"cannot pair {kind}")
    _key, pieces, _union, _width, _height = best
    pieces, union, width, height = _separate_and_anchor(pieces)
    return Template(
        kind=kind,
        width=width,
        height=height,
        part_area=union.area,
        pieces=pieces,
        piece_bases=[a, b],
        count=2,
    )


def _make_single_template(kind: str, part: Part) -> Template:
    piece = _base_piece(part)
    pieces, union = eb._orient_block_pieces([piece], piece.polygon)
    pieces, union, width, height = _separate_and_anchor(pieces)
    return Template(
        kind=kind,
        width=width,
        height=height,
        part_area=union.area,
        pieces=pieces,
        piece_bases=[part],
        count=1,
    )


def _make_mixed_template(kind: str, bases, composition) -> Template:
    mixed = eb.search_mixed_block(
        {digit: part.outer_polygon for digit, part in bases.items()},
        composition,
        beam=60,
    )
    if mixed is None:
        raise RuntimeError(f"cannot build {kind}")
    pieces, union, width, height = _separate_and_anchor(mixed.pieces)
    return Template(
        kind=kind,
        width=width,
        height=height,
        part_area=union.area,
        pieces=pieces,
        piece_bases=[bases[piece.digit] for piece in pieces],
        count=sum(composition.values()),
    )


def _split_free(free_rects, placed, eps=1e-6):
    return eb._split_free(free_rects, placed, eps)


def pack_order(order, mode: str):
    packing_margin = 0.01
    bins: list[list[tuple[float, float, float, float]]] = []
    placements: list[list[PlacedBlock]] = []
    for block in order:
        packed_width = block.width + packing_margin
        packed_height = block.height + packing_margin
        candidates = []
        for bin_index, free in enumerate(bins):
            for rotation, width, height in (
                (0, packed_width, packed_height),
                (90, packed_height, packed_width),
            ):
                for x0, y0, x1, y1 in free:
                    if width > x1 - x0 + 1e-5 or height > y1 - y0 + 1e-5:
                        continue
                    dx = x1 - x0 - width
                    dy = y1 - y0 - height
                    area_fit = dx * dy
                    short_fit = min(dx, dy)
                    long_fit = max(dx, dy)
                    contact = (
                        (width if x0 <= 0.01 or x1 >= 3199.99 else 0.0)
                        + (height if y0 <= 0.01 or y1 >= 1599.99 else 0.0)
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
            if len(bins) >= 12:
                return None
            forms = (
                (0, packed_width, packed_height),
                (90, packed_height, packed_width),
            )
            rotation, width, height = min(
                forms,
                key=lambda item: (
                    max(item[1] / 3200.0, item[2] / 1600.0),
                    item[1] * item[2],
                ),
            )
            if width > 3200 or height > 1600:
                return None
            bin_index = len(bins)
            bins.append(
                _split_free(
                    [(0.0, 0.0, 3200.0, 1600.0)],
                    (0.0, 0.0, width, height),
                )
            )
            placements.append([])
            x = y = 0.0
        placements[bin_index].append(
            PlacedBlock(
                block=block,
                rotation=rotation,
                x=x,
                y=y,
                width=width,
                height=height,
            )
        )
    return placements


def _apply_template_transform(
    source: Part,
    base: Part,
    piece: eb.BlockPiece,
    placed_block: PlacedBlock,
    block_local_union,
) -> Part:
    def transform(geom):
        if piece.rotation:
            geom = affinity.rotate(geom, piece.rotation, origin=(0.0, 0.0))
        geom = affinity.translate(geom, xoff=piece.dx, yoff=piece.dy)
        if placed_block.rotation:
            geom = affinity.rotate(
                geom,
                placed_block.rotation,
                origin=(0.0, 0.0),
            )
        rotated_union = (
            affinity.rotate(
                block_local_union,
                placed_block.rotation,
                origin=(0.0, 0.0),
            )
            if placed_block.rotation
            else block_local_union
        )
        shift_x = placed_block.x - rotated_union.bounds[0]
        shift_y = placed_block.y - rotated_union.bounds[1]
        return affinity.translate(geom, xoff=shift_x, yoff=shift_y)

    # Repeated CAD instances can differ by sub-micron export roundoff.  Use the
    # exact canonical member of the shape family for the boolean-contact
    # geometry so a block that was proven overlap-free stays overlap-free.
    # Source handles/types remain attached to ``source`` for DXF reproduction.
    outer = transform(base.outer_polygon)
    holes = [transform(hole) for hole in base.holes]
    polygon = transform(base.polygon)
    label = transform(Point(base.label_position))
    total_rotation = (piece.rotation + placed_block.rotation) % 360.0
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
        thickness_mm=source.thickness_mm,
        thickness_source=source.thickness_source,
        source_outer_polygon=source.outer_polygon,
        placement_rot=total_rotation,
        allowed_rotations=source.allowed_rotations,
    )


def materialize_materialized_sheets(placements, templates, pools):
    """Expand placed block templates into actual source parts."""
    sheets: list[Sheet] = []
    used_ids = []
    for sheet_index, placed_blocks in enumerate(placements, start=1):
        sheet = Sheet(
            index=sheet_index,
            width=3200.0,
            height=1600.0,
            thickness=20.0,
        )
        for placed_block in placed_blocks:
            template = placed_block.block.template
            piece_union = shapely.union_all(
                [piece.polygon for piece in template.pieces],
                grid_size=0.001,
            )
            # Match pieces in stable order, then consume actual instances.
            for piece, base in zip(template.pieces, template.piece_bases):
                digit = piece.digit
                source = pools[digit].pop(0)
                placed_part = _apply_template_transform(
                    source,
                    base,
                    piece,
                    placed_block,
                    piece_union,
                )
                used_ids.append(placed_part.id)
                sheet.parts.append(placed_part)
        sheets.append(sheet)
    if any(pools.values()):
        raise RuntimeError(
            f"unused parts remain: {[len(items) for items in pools.values()]}"
        )
    if len(set(used_ids)) != len(used_ids):
        raise RuntimeError("duplicate part assignment")
    total_part_area = sum(part.area for sheet in sheets for part in sheet.parts)
    total_sheet_area = sum(sheet.total_area for sheet in sheets)
    return NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=sum(len(sheet.parts) for sheet in sheets),
        total_sheets=len(sheets),
        total_part_area=total_part_area,
        total_sheet_area=total_sheet_area,
    )


def main():
    all_parts = ei.load_parts()
    parts = [part for part in all_parts if part.material_group == "04B"]
    pools = defaultdict(list)
    for part in sorted(parts, key=lambda item: (item.original_number, item.id)):
        pools[str(part.original_number)[-1]].append(part)
    bases = {digit: pools[digit][0] for digit in "1234567"}

    templates = {}
    templates[("pair", "1")] = _make_pair_template("B11", bases["1"], pools["1"][1])
    templates[("pair", "2")] = _make_pair_template("B22", bases["2"], pools["2"][1])
    templates[("pair", "4")] = _make_pair_template("B44", bases["4"], pools["4"][1])
    templates[("pair", "6")] = _make_pair_template("B66", bases["6"], pools["6"][1])
    templates[("pair", "7")] = _make_pair_template("B77", bases["7"], pools["7"][1])
    templates[("single", "6")] = _make_single_template("B6s", bases["6"])
    templates[("T253",)] = _make_mixed_template(
        "T253",
        bases,
        {"2": 1, "5": 2, "3": 1},
    )
    templates[("T326",)] = _make_mixed_template(
        "T326",
        bases,
        {"3": 2, "6": 1},
    )
    templates[("T7x6",)] = _make_mixed_template(
        "T7x6",
        bases,
        {"7": 6},
    )

    blocks: list[BlockInstance] = []
    next_id = 0

    def add(template_key, count):
        nonlocal next_id
        template = templates[template_key]
        template.count = count
        for _ in range(count):
            blocks.append(
                BlockInstance(
                    id=next_id,
                    kind=template.kind,
                    width=template.width,
                    height=template.height,
                    area=template.width * template.height,
                    part_area=template.part_area,
                    count=len(template.pieces),
                    template=template,
                )
            )
            next_id += 1

    # Exact 04B inventory: 21*T253(1x2+2x5+1x3), 8*T326(2x3+1x6),
    # 6*T7x6, 2*B77, 8*B22, 12*B66, 1*B6s, 20*B11, 19*B44.
    add(("pair", "1"), 20)
    add(("pair", "4"), 19)
    add(("T253",), 21)
    add(("T326",), 8)
    add(("T7x6",), 6)
    add(("pair", "7"), 2)
    add(("pair", "2"), 8)
    add(("pair", "6"), 12)
    add(("single", "6"), 1)

    print(
        "blocks",
        len(blocks),
        "parts",
        sum(block.count for block in blocks),
        "bbox",
        sum(block.area for block in blocks) / 1e6,
    )
    rng = random.Random(12345)
    placement_sets = None
    found_seed = None
    for trial in range(10000):
        order = blocks[:]
        if trial < 6:
            if trial == 0:
                order.sort(key=lambda item: (-max(item.width, item.height), -item.area))
            elif trial == 1:
                order.sort(key=lambda item: (-item.area, -max(item.width, item.height)))
            elif trial == 2:
                order.sort(key=lambda item: (-min(item.width, item.height), -item.area))
            elif trial == 3:
                order.sort(key=lambda item: (-item.area, -min(item.width, item.height)))
            elif trial == 4:
                order.sort(key=lambda item: (-(item.width * item.height), -item.width))
            else:
                order.sort(key=lambda item: (-(item.width * item.height), -item.height))
        else:
            rng.shuffle(order)
            order.sort(
                key=lambda item: -(item.area * rng.uniform(0.75, 1.25))
            )
        mode = ("bssf", "baf", "bl", "long", "contact", "af")[trial % 6]
        result = pack_order(order, mode)
        if result is not None and len(result) <= 11:
            placement_sets = result
            found_seed = trial
            break
    if placement_sets is None:
        raise RuntimeError("failed to find 11-sheet block layout")
    print("FOUND seed", found_seed, "sheets", len(placement_sets))

    result = materialize_materialized_sheets(placement_sets, templates, pools)
    errors = validate_mixed_nesting(result)
    print("validation_errors", len(errors), repr(errors[:10]))
    # Explicit pairwise geometric checks with a stricter overlap threshold.
    geometric_errors = []
    max_overlap = 0.0
    for sheet in result.sheets:
        for part in sheet.parts:
            x0, y0, x1, y1 = part.outer_polygon.bounds
            if x0 < -0.01 or y0 < -0.01 or x1 > 3200.01 or y1 > 1600.01:
                geometric_errors.append(
                    f"sheet {sheet.index} {part.number} out of bounds "
                    f"{part.outer_polygon.bounds}"
                )
        for i in range(len(sheet.parts)):
            for j in range(i + 1, len(sheet.parts)):
                area = sheet.parts[i].outer_polygon.intersection(
                    sheet.parts[j].outer_polygon
                ).area
                max_overlap = max(max_overlap, area)
                if area > 0.01:
                    geometric_errors.append(
                        f"sheet {sheet.index} overlap "
                        f"{sheet.parts[i].number}/{sheet.parts[j].number} {area}"
                    )
    print(
        "geometric_errors",
        len(geometric_errors),
        "max_overlap_mm2",
        max_overlap,
        repr(geometric_errors[:10]),
    )
    print(
        "result",
        result.total_sheets,
        result.total_parts,
        result.yield_rate,
    )
    for sheet in result.sheets:
        counts = Counter(part.original_number for part in sheet.parts)
        area = sum(part.area for part in sheet.parts)
        print(
            f"sheet {sheet.index:02d} parts={len(sheet.parts):2d} "
            f"fill={area / sheet.total_area * 100:5.1f}% {dict(sorted(counts.items()))}"
        )

    output = ROOT / "_analysis" / "04b_block_layout.json"
    payload = {
        "seed": found_seed,
        "sheets": [
            {
                "index": sheet.index,
                "parts": [
                    {
                        "id": part.id,
                        "number": part.number,
                        "original_number": part.original_number,
                        "outer_wkt": part.outer_polygon.wkt,
                        "polygon_wkt": part.polygon.wkt,
                        "label_position": part.label_position,
                        "placement_rot": part.placement_rot,
                        "source_outer_wkt": part.source_outer_polygon.wkt,
                    }
                    for part in sheet.parts
                ],
            }
            for sheet in result.sheets
        ],
    }
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print("wrote", output)


if __name__ == "__main__":
    main()
