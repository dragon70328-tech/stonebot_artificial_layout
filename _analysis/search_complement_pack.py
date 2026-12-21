"""Explore order variants for tight orderly/complementary module packing."""

from __future__ import annotations

import itertools
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import experiment_irregular_blocks as loader
from src.ordered_pair_nesting import (
    _build_plan,
    _layout_key,
    _module_records,
    _orientation_candidates,
    _pack_order,
)

W = 3200.0
H = 1600.0


def reorder(records, mode, rng):
    tiers = {}
    for record in records:
        tiers.setdefault(record.category, []).append(record)
    order = [
        "pair",
        "complementary_pair",
        "large_single",
        "small_pair",
        "small_single",
    ]
    result = []
    for category in order:
        group = tiers.get(category, [])[:]
        if mode == 0:
            pass
        elif mode == 1:
            group.sort(key=lambda r: -r.template.bbox_area)
        elif mode == 2:
            group.sort(
                key=lambda r: -max(r.template.width, r.template.height)
            )
        elif mode == 3:
            group.sort(
                key=lambda r: -min(r.template.width, r.template.height)
            )
        elif mode == 4:
            group.sort(key=lambda r: -r.template.width)
        elif mode == 5:
            group.sort(key=lambda r: -r.template.height)
        elif mode == 6:
            rng.shuffle(group)
        elif mode == 7:
            # Perturb by area while respecting the same workshop tier.
            group.sort(
                key=lambda r: -r.template.bbox_area
                * rng.uniform(0.65, 1.35)
            )
        result.extend(group)
    return result


def main():
    material = sys.argv[1] if len(sys.argv) > 1 else "01B"
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
    parts = [
        part
        for part in loader.load_parts()
        if part.material_group == material
    ]
    started = time.perf_counter()
    plan = _build_plan(
        parts,
        small_remainder_mode="pair",
        complementary_pairing=True,
        sheet_width=W,
        sheet_height=H,
    )
    print(
        material,
        "build",
        round(time.perf_counter() - started, 2),
        "complements",
        plan.complementary_pair_count,
        flush=True,
    )
    orientations = _orientation_candidates(plan)
    best = None
    seed = 0
    modes = ("bssf", "baf", "bl", "long", "contact", "af")
    for trial in range(trials):
        rng = random.Random(seed + trial)
        orientation = orientations[trial % len(orientations)]
        base_records = _module_records(plan, orientation)
        pack_mode = modes[trial % len(modes)]
        order_mode = 6 + (trial % 2)
        records = reorder(base_records, order_mode, rng)
        try:
            placements = _pack_order(
                records,
                pack_mode,
                W,
                H,
            )
        except ValueError:
            continue
        key = _layout_key(placements, W * H)
        if best is None or key < best[0]:
            best = (key, trial, pack_mode, order_mode)
            fills = [
                sum(p.block.template.part_area for p in sheet) / (W * H) * 100
                for sheet in placements
            ]
            print(
                "BEST",
                trial,
                "sheets",
                len(placements),
                "key",
                key,
                "mode",
                pack_mode,
                order_mode,
                "fills",
                [round(value, 1) for value in fills],
                flush=True,
            )
        if key[0] <= 3:
            break
    print("done", round(time.perf_counter() - started, 2), "best", best)


if __name__ == "__main__":
    main()
