"""Benchmark same-shape 180-degree pair modules without mixed-block search."""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import experiment_irregular_blocks as loader
from src.irregular_block_nesting import (
    _make_pair_template,
    _make_single_template,
    _normalize_polygon,
    _pack_blocks,
)


def _pair_templates(parts):
    from src.irregular_block_nesting import _shape_family

    family_pools = defaultdict(list)
    for part in sorted(parts, key=lambda item: (item.number, item.id)):
        family_pools[_shape_family(part)].append(part)
    templates = []
    for family in sorted(family_pools):
        count = len(family_pools[family])
        base = _normalize_polygon(family_pools[family][0].outer_polygon)
        pair = _make_pair_template(family, base)
        templates.extend([pair] * (count // 2))
        if count % 2:
            templates.append(_make_single_template(family, base))
    return family_pools, templates


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--material", action="append")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--trials", type=int, default=12000)
    args = parser.parse_args()

    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)
    selected = args.material or sorted(grouped)
    for material in selected:
        started = time.perf_counter()
        parts = grouped[material]
        family_pools, templates = _pair_templates(parts)
        placements = _pack_blocks(
            templates,
            3200.0,
            1600.0,
            seed=args.seed,
            trials=args.trials,
        )
        elapsed = time.perf_counter() - started
        # Compute bbox-based fill because materialization is exercised by the
        # production engine and by the 04B prototype.
        sheet_bbox_areas = []
        sheet_part_areas = []
        for placed in placements:
            boxes = []
            part_area = 0.0
            for block in placed:
                x, y = block.x, block.y
                if block.rotation == 0:
                    w, h = block.block.width, block.block.height
                else:
                    w, h = block.block.height, block.block.width
                boxes.append((x, y, x + w, y + h))
                part_area += block.block.template.part_area
            sheet_part_areas.append(part_area)
            sheet_bbox_areas.append(3200.0 * 1600.0)
        print(
            material,
            "families",
            len(family_pools),
            "blocks",
            len(templates),
            "block_bbox_m2",
            round(sum(template.bbox_area for template in templates) / 1e6, 3),
            "sheets",
            len(placements),
            f"yield={sum(sheet_part_areas) / sum(sheet_bbox_areas) * 100:.2f}%",
            "fills=",
            [
                round(area / (3200.0 * 1600.0) * 100, 1)
                for area in sheet_part_areas
            ],
            f"time={elapsed:.2f}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
