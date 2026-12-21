"""Measure complementary pairs among leftovers after homogeneous grouping."""

from __future__ import annotations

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
    _search_composition,
    _template_from_pieces,
)
from src.ordered_pair_nesting import (
    SMALL_AREA_RATIO,
    _family_pools,
    _module_fits,
)

W = 3200.0
H = 1600.0


def contact_length(template):
    total = 0.0
    pieces = template.pieces
    for index in range(len(pieces)):
        for other in range(index + 1, len(pieces)):
            a = pieces[index].polygon.boundary
            b = pieces[other].polygon.boundary.buffer(0.01)
            total += a.intersection(b).length
    return total


def main():
    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)

    for material, parts in sorted(grouped.items()):
        started = time.perf_counter()
        pools = _family_pools(parts)
        bases = {
            family: _normalize_polygon(items[0].outer_polygon)
            for family, items in pools.items()
        }
        pairs = {
            family: _make_pair_template(family, base)
            for family, base in bases.items()
        }
        singles = {
            family: _make_single_template(family, base)
            for family, base in bases.items()
        }
        footprints = {
            family: template.bbox_area
            for family, template in singles.items()
        }
        small_limit = max(part.area for part in parts) * SMALL_AREA_RATIO
        slots = []
        for family, items in pools.items():
            count = len(items)
            if count == 1:
                slots.append(family)
            elif items[0].area >= small_limit or count % 2:
                if count % 2:
                    slots.append(family)
        print(
            "\n",
            material,
            "leftovers",
            len(slots),
            [
                (
                    round(singles[family].part_area),
                    family,
                    len(pools[family]),
                )
                for family in slots
            ],
            flush=True,
        )
        edges = []
        for i in range(len(slots)):
            for j in range(i + 1, len(slots)):
                fa, fb = slots[i], slots[j]
                if fa == fb:
                    continue
                state = _search_composition(
                    bases,
                    {fa: 1, fb: 1},
                    footprints,
                    beam=8,
                )
                if state is None:
                    continue
                template = _template_from_pieces(state.pieces)
                if not _module_fits(template, W, H):
                    continue
                fill = template.part_area / template.bbox_area
                saving = (
                    singles[fa].bbox_area
                    + singles[fb].bbox_area
                    - template.bbox_area
                )
                contact = contact_length(template)
                edges.append(
                    (
                        fill,
                        saving,
                        contact,
                        template,
                        fa,
                        fb,
                        i,
                        j,
                    )
                )
        edges.sort(
            key=lambda item: (
                -round(item[0], 4),
                -round(item[1], 1),
                -round(item[2], 1),
            )
        )
        for fill, saving, contact, template, fa, fb, i, j in edges[:20]:
            print(
                "  fill",
                round(fill, 3),
                "saving",
                round(saving),
                "contact",
                round(contact, 1),
                "box",
                round(template.width, 1),
                round(template.height, 1),
                "areas",
                round(singles[fa].part_area),
                round(singles[fb].part_area),
                "counts",
                len(pools[fa]),
                len(pools[fb]),
            )
        print(
            "  candidates>=.80/save>0:",
            sum(1 for edge in edges if edge[0] >= 0.80 and edge[1] > 0),
            "time",
            round(time.perf_counter() - started, 2),
            flush=True,
        )


if __name__ == "__main__":
    main()
