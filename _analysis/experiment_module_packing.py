"""Try direct polygon-level packing of contact-built modules."""

from __future__ import annotations

import argparse
import math
import random
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import shapely
from shapely import affinity
from shapely.strtree import STRtree

import experiment_irregular_blocks as ei
import materialize_04b_blocks as mb

SHEET_W = 3200.0
SHEET_H = 1600.0
EPS = 1e-4


@dataclass
class ModuleType:
    kind: str
    polygon: object
    area: float
    part_area: float
    part_count: int
    width: float
    height: float
    template: object


@dataclass
class ModuleInstance:
    id: int
    module_type: ModuleType


def _load_templates(material: str):
    parts = [part for part in ei.load_parts() if part.material_group == material]
    pools = {}
    for digit in "1234567":
        pools[digit] = sorted(
            [part for part in parts if str(part.original_number)[-1] == digit],
            key=lambda part: (part.original_number, part.id),
        )
    bases = {digit: pools[digit][0] for digit in "1234567"}
    templates = {}
    templates["B11"] = mb._make_pair_template("B11", bases["1"], pools["1"][1])
    templates["B22"] = mb._make_pair_template("B22", bases["2"], pools["2"][1])
    templates["B44"] = mb._make_pair_template("B44", bases["4"], pools["4"][1])
    templates["B66"] = mb._make_pair_template("B66", bases["6"], pools["6"][1])
    templates["B77"] = mb._make_pair_template("B77", bases["7"], pools["7"][1])
    templates["B1s"] = mb._make_single_template("B1s", bases["1"])
    templates["B6s"] = mb._make_single_template("B6s", bases["6"])
    templates["T253"] = mb._make_mixed_template("T253", bases, {"2": 1, "5": 2, "3": 1})
    templates["T326"] = mb._make_mixed_template("T326", bases, {"3": 2, "6": 1})
    templates["T7x8"] = mb._make_mixed_template("T7x8", bases, {"7": 8})
    templates["T7x5"] = mb._make_mixed_template("T7x5", bases, {"7": 5})
    return templates


def _module_type(kind, template):
    polygon = shapely.union_all(
        [piece.polygon for piece in template.pieces],
        grid_size=0.001,
    )
    x0, y0, x1, y1 = polygon.bounds
    return ModuleType(
        kind=kind,
        polygon=polygon,
        area=polygon.area,
        part_area=template.part_area,
        part_count=len(template.pieces),
        width=x1 - x0,
        height=y1 - y0,
        template=template,
    )


def _module_inventory(material: str, templates):
    types = {key: _module_type(key, template) for key, template in templates.items()}
    if material == "05B":
        counts = {
            "B11": 4,
            "B44": 9,
            "T253": 6,
            "T326": 5,
            "T7x8": 2,
            "T7x5": 1,
            "B22": 3,
            "B66": 10,
            "B1s": 1,
            "B6s": 0,
            "B77": 0,
        }
        # one remaining shape-1 single is represented by B11=4 + custom single
    elif material == "04B":
        counts = {
            "B11": 20,
            "B44": 19,
            "T253": 21,
            "T326": 8,
            "T7x8": 0,
            "T7x5": 0,
            "B22": 8,
            "B66": 12,
            "B1s": 0,
            "B6s": 1,
            "B77": 2,
        }
    else:
        raise ValueError(material)
    instances = []
    next_id = 0
    for kind, count in counts.items():
        for _ in range(count):
            instances.append(ModuleInstance(next_id, types[kind]))
            next_id += 1
    return instances, types


def _rotate_translate(poly, rotation, dx, dy):
    if rotation:
        poly = affinity.rotate(poly, rotation, origin=(0.0, 0.0))
    return affinity.translate(poly, xoff=dx, yoff=dy)


@dataclass
class Candidate:
    rotation: float
    polygon: object
    dx: float
    dy: float
    contact: float
    score: tuple


def _contact_len(poly, others, sheet_w, sheet_h):
    boundary = poly.boundary
    total = 0.0
    # Shared boundary intervals can vanish to zero under raw intersection for
    # sub-micron CAD roundoff; a 0.002 mm tolerance recovers the contact.
    for other in others:
        total += boundary.intersection(other.boundary.buffer(0.002)).length
    sheet_boundary = shapely.box(0, 0, sheet_w, sheet_h).boundary.buffer(0.002)
    total += boundary.intersection(sheet_boundary).length
    return total


def _generate_candidates(
    module: ModuleInstance,
    placed: list,
    old_bounds,
    strategy: str,
):
    template = module.module_type
    base = template.polygon
    raw = []
    raw_seen = set()

    def add_raw(rotation, moved, expected_contact, dx, dy):
        x0, y0, x1, y1 = moved.bounds
        if x0 < -0.01 or y0 < -0.01 or x1 > SHEET_W + 0.01 or y1 > SHEET_H + 0.01:
            return
        for placed_module, placed_poly in placed:
            if moved.intersection(placed_poly).area > EPS:
                return
        key = (round(rotation % 360.0, 3), round(x0, 2), round(y0, 2))
        if key in raw_seen:
            return
        raw_seen.add(key)
        raw.append((rotation % 360.0, moved, expected_contact, dx, dy))

    if not placed:
        for rotation in (0.0, 90.0, 180.0, 270.0):
            rotated = (
                affinity.rotate(base, rotation, origin=(0.0, 0.0))
                if rotation
                else base
            )
            x0, y0, x1, y1 = rotated.bounds
            if x1 - x0 <= SHEET_W + 0.01 and y1 - y0 <= SHEET_H + 0.01:
                add_raw(rotation, rotated, 0.0, -x0, -y0)
    else:
        placed_polys = [poly for _, poly in placed]
        for rotation, moved, contact, dx, dy in ei.contact_transforms(base, placed_polys):
            add_raw(rotation, moved, contact, dx, dy)
        # Boundary-aligned placements are also valuable after a first module.
        for rotation in (0.0, 90.0, 180.0, 270.0):
            rotated = (
                affinity.rotate(base, rotation, origin=(0.0, 0.0))
                if rotation
                else base
            )
            bx0, by0, bx1, by1 = rotated.bounds
            for x, y in (
                (-bx0, -by0),
                (SHEET_W - bx1, -by0),
                (-bx0, SHEET_H - by1),
                (SHEET_W - bx1, SHEET_H - by1),
            ):
                moved = affinity.translate(rotated, xoff=x, yoff=y)
                add_raw(rotation, moved, 0.0, x, y)

    if not raw:
        return None
    placed_polys = [poly for _, poly in placed]
    scored = []
    sheet_boundary = shapely.box(0, 0, SHEET_W, SHEET_H).boundary.buffer(0.002)
    for rotation, moved, expected_contact, dx, dy in raw:
        actual_contact = moved.boundary.intersection(sheet_boundary).length
        for other in placed_polys:
            actual_contact += moved.boundary.intersection(other.boundary.buffer(0.002)).length
        x0, y0, x1, y1 = moved.bounds
        if old_bounds is None:
            envelope = (x0, y0, x1, y1)
            growth = (x1 - x0) * (y1 - y0)
        else:
            ox0, oy0, ox1, oy1 = old_bounds
            envelope = (min(ox0, x0), min(oy0, y0), max(ox1, x1), max(oy1, y1))
            old_box = max((ox1 - ox0) * (oy1 - oy0), 1.0)
            growth = (envelope[2] - envelope[0]) * (envelope[3] - envelope[1]) - old_box
        envelope_area = max(
            (envelope[2] - envelope[0]) * (envelope[3] - envelope[1]),
            1.0,
        )
        contact = max(actual_contact, expected_contact * 0.5)
        if strategy == "contact":
            score = (-round(contact, 1), round(growth, 1), round(y0, 1), round(x0, 1))
        elif strategy == "growth":
            score = (round(growth, 1), -round(contact, 1), round(y0, 1), round(x0, 1))
        elif strategy == "density":
            score = (
                -round(contact / max(template.area, 1.0), 5),
                round(growth, 1),
                round(y0, 1),
                round(x0, 1),
            )
        else:  # balanced
            score = (
                round(growth / max(contact, 1.0), 3),
                -round(contact, 1),
                round(y0, 1),
                round(x0, 1),
            )
        scored.append(
            Candidate(
                rotation=rotation,
                polygon=moved,
                dx=dx,
                dy=dy,
                contact=contact,
                score=score,
            )
        )
    return min(scored, key=lambda candidate: candidate.score)


def pack_modules(instances, *, strategy="balanced", seed=0, max_sheets=6):
    rng = random.Random(seed)
    remaining = list(instances)
    sheets = []
    while remaining:
        placed = []
        geoms = []
        sheet_start = len(sheets)
        blocked = set()
        while True:
            old_bounds = None
            if placed:
                old_bounds = (
                    min(poly.bounds[0] for _, poly in placed),
                    min(poly.bounds[1] for _, poly in placed),
                    max(poly.bounds[2] for _, poly in placed),
                    max(poly.bounds[3] for _, poly in placed),
                )
            choices = []
            # Evaluate each module type once, then assign one matching instance.
            seen_types = set()
            for module in remaining:
                kind = module.module_type.kind
                if kind in blocked or kind in seen_types:
                    continue
                seen_types.add(kind)
                candidate = _generate_candidates(
                    module,
                    placed,
                    old_bounds,
                    strategy,
                )
                if candidate is None:
                    blocked.add(kind)
                    continue
                choices.append((candidate, module))
            if not choices:
                break
            # Add a small deterministic tie-break jitter to diversify starts.
            choices.sort(
                key=lambda item: (
                    item[0].score,
                    -item[1].module_type.part_count * (
                        rng.uniform(0.95, 1.05) if seed else 1.0
                    ),
                    item[1].id,
                )
            )
            candidate, module = choices[0]
            remaining.remove(module)
            placed.append((module, candidate.polygon))
        if not placed:
            return None
        sheets.append(placed)
        if len(sheets) > max_sheets:
            return None
    return sheets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--material", default="05B")
    parser.add_argument("--trials", type=int, default=20)
    parser.add_argument("--max-sheets", type=int, default=5)
    args = parser.parse_args()
    templates = _load_templates(args.material)
    instances, types = _module_inventory(args.material, templates)
    print(
        "instances",
        len(instances),
        "parts",
        sum(item.module_type.part_count for item in instances),
        "area",
        sum(item.module_type.part_area for item in instances) / 1e6,
    )
    best = None
    start = time.time()
    for trial in range(args.trials):
        strategy = ("balanced", "contact", "growth", "density")[trial % 4]
        result = pack_modules(
            instances,
            strategy=strategy,
            seed=trial,
            max_sheets=args.max_sheets,
        )
        if result is not None:
            material_area = sum(
                module.module_type.part_area
                for sheet in result
                for module, _ in sheet
            )
            key = (len(result), -material_area)
            if best is None or key < best[0]:
                best = (key, strategy, trial, result)
                print(
                    "BEST",
                    trial,
                    strategy,
                    len(result),
                    round(time.time() - start, 1),
                    flush=True,
                )
    if best is None:
        print("NO RESULT within max sheets")
        return
    print("FINAL", best[0], best[1], best[2])
    for index, sheet in enumerate(best[3], 1):
        print(
            index,
            sum(module.module_type.part_count for module, _ in sheet),
            dict(Counter(module.module_type.kind for module, _ in sheet)),
        )


if __name__ == "__main__":
    main()
