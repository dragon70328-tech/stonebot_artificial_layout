"""Prototype deterministic large-first pair packing for the Dazhou/Outlets case."""

from __future__ import annotations

import itertools
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import experiment_irregular_blocks as loader
from src.irregular_block_nesting import (
    PACKING_MARGIN,
    _BlockInstance,
    _BlockPlacement,
    _make_pair_template,
    _make_single_template,
    _normalize_polygon,
    _shape_family,
    _split_free,
)

W = 3200.0
H = 1600.0


def build_blocks(parts, small_mode="pair"):
    pools = defaultdict(list)
    for part in sorted(parts, key=lambda p: (p.number, p.id)):
        pools[_shape_family(part)].append(part)
    templates = []
    max_area = max(part.area for part in parts)
    small_limit = max_area * 0.30
    for family, items in pools.items():
        base = _normalize_polygon(items[0].outer_polygon)
        pair = _make_pair_template(family, base)
        is_small = items[0].area < small_limit
        if is_small and small_mode == "single":
            single = _make_single_template(family, base)
            for _ in range(len(items)):
                templates.append((single, family, "single", items[0].area))
            continue
        for _ in range(len(items) // 2):
            templates.append((pair, family, "pair", items[0].area))
        if len(items) % 2:
            single = _make_single_template(family, base)
            templates.append((single, family, "single", items[0].area))
    return templates


def pack_once(
    templates,
    orientations,
    mode,
    order_mode,
):
    records = []
    for index, (template, family, kind, unit_area) in enumerate(templates):
        records.append(
            {
                "template": template,
                "family": family,
                "kind": kind,
                "unit_area": unit_area,
                "rotation": orientations[family],
                "packed_w": (
                    template.width
                    if orientations[family] == 0
                    else template.height
                )
                + PACKING_MARGIN,
                "packed_h": (
                    template.height
                    if orientations[family] == 0
                    else template.width
                )
                + PACKING_MARGIN,
                "id": index,
            }
        )

    if order_mode == 0:
        records.sort(
            key=lambda r: (
                -r["unit_area"],
                -r["template"].count,
                -r["packed_w"] * r["packed_h"],
                r["template"].kind,
                r["id"],
            )
        )
    elif order_mode == 1:
        records.sort(
            key=lambda r: (
                -r["packed_w"] * r["packed_h"],
                -r["unit_area"],
                r["id"],
            )
        )
    else:
        family_rank = {
            family: rank
            for rank, family in enumerate(
                sorted({record["family"] for record in records})
            )
        }
        records.sort(
            key=lambda r: (
                family_rank[r["family"]],
                -r["template"].bbox_area,
                r["id"],
            )
        )

    free_by_sheet = []
    placements = []
    for record in records:
        candidates = []
        width = record["packed_w"]
        height = record["packed_h"]
        for bin_index, free in enumerate(free_by_sheet):
            for x0, y0, x1, y1 in free:
                if width > x1 - x0 + 1e-5 or height > y1 - y0 + 1e-5:
                    continue
                dx = x1 - x0 - width
                dy = y1 - y0 - height
                if mode == "bssf":
                    score = (min(dx, dy), max(dx, dy), y0, x0)
                elif mode == "baf":
                    score = (dx * dy, min(dx, dy), y0, x0)
                elif mode == "bl":
                    score = (y0 + height, x0)
                elif mode == "long":
                    score = (max(dx, dy), min(dx, dy), y0, x0)
                elif mode == "contact":
                    contact = (
                        width if x0 <= 0.01 or x1 >= W - 0.01 else 0
                    ) + (height if y0 <= 0.01 or y1 >= H - 0.01 else 0)
                    score = (-contact, dx * dy, y0, x0)
                else:
                    score = (dx * dy, y0, x0)
                candidates.append((score, bin_index, x0, y0))
        if candidates:
            _score, bin_index, x, y = min(candidates, key=lambda c: c[0])
            free_by_sheet[bin_index] = _split_free(
                free_by_sheet[bin_index],
                (x, y, x + width, y + height),
            )
        else:
            width = record["packed_w"]
            height = record["packed_h"]
            if width > W or height > H:
                return None
            bin_index = len(free_by_sheet)
            x = y = 0.0
            free_by_sheet.append(
                _split_free([(0.0, 0.0, W, H)], (0.0, 0.0, width, height))
            )
            placements.append([])
        template = record["template"]
        placements[bin_index].append(
            _BlockPlacement(
                block=_BlockInstance(
                    id=record["id"],
                    template=template,
                    width=template.width,
                    height=template.height,
                    area=template.bbox_area,
                ),
                rotation=record["rotation"],
                x=x,
                y=y,
            )
        )
    return placements


def score_layout(placements):
    sheet_fill = []
    for sheet in placements:
        used = 0.0
        for placed in sheet:
            used += placed.block.template.part_area
        sheet_fill.append(used / (W * H))
    return (
        len(placements),
        -sum(v * v for v in sheet_fill),
        min(sheet_fill),
    )


def solve(parts, small_mode="pair"):
    templates = build_blocks(parts, small_mode=small_mode)
    families = sorted({family for _template, family, _kind, _area in templates})
    paired_families = [
        family
        for family in families
        if any(
            fam == family and kind == "pair"
            for _template, fam, kind, _area in templates
        )
    ]
    best = None
    modes = ("bssf", "baf", "bl", "long", "contact", "af")
    for bits in itertools.product((0, 90), repeat=len(paired_families)):
        orientations = dict(zip(paired_families, bits))
        for family in families:
            orientations.setdefault(family, 0)
        for mode in modes:
            for order_mode in (0, 1, 2):
                result = pack_once(templates, orientations, mode, order_mode)
                if result is None:
                    continue
                key = score_layout(result)
                if best is None or key < best[0]:
                    best = (key, result, bits, mode, order_mode)
    return templates, best


def main():
    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)
    for material, parts in sorted(grouped.items()):
        for small_mode in ("pair", "single"):
            templates, best = solve(parts, small_mode=small_mode)
            key, placements, bits, mode, order_mode = best
            fills = [
                sum(p.block.template.part_area for p in sheet) / (W * H) * 100
                for sheet in placements
            ]
            print(
                material,
                small_mode,
                "blocks",
                len(templates),
                "sheets",
                len(placements),
                "bits",
                bits,
                "mode",
                mode,
                "order",
                order_mode,
                "fills",
                [round(value, 1) for value in fills],
            )


if __name__ == "__main__":
    main()
