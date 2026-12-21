"""Probe complementary pairing among non-repeated/odd leftovers."""

from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "_analysis"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import shapely

import experiment_irregular_blocks as loader
from src.irregular_block_nesting import (
    _make_pair_template,
    _make_single_template,
    _normalize_polygon,
    _search_composition,
    _template_from_pieces,
)
from src.ordered_pair_nesting import (
    _family_pools,
    _small_area_limit,
)

_CACHE = {}


def _short_name(items):
    labels = sorted({str(part.original_number or part.number) for part in items})
    return labels[0] if len(labels) == 1 else "/".join(labels[:3])


def _pair_candidate(fa, fb, bases, footprints):
    key = tuple(sorted((fa, fb)))
    if key in _CACHE:
        return _CACHE[key]
    state = _search_composition(
        bases,
        {fa: 1, fb: 1},
        footprints,
        beam=8,
    )
    if state is None:
        _CACHE[key] = None
        return None
    template = _template_from_pieces(state.pieces, saving=state.saving)
    p0, p1 = template.pieces[0].polygon, template.pieces[1].polygon
    # Detect actual shared or near-shared boundary interval.
    contact = p0.boundary.intersection(p1.boundary.buffer(0.02)).length
    fill = template.part_area / template.bbox_area
    result = {
        "template": template,
        "width": template.width,
        "height": template.height,
        "bbox": template.bbox_area,
        "fill": fill,
        "contact": contact,
        "saving": template.bbox_area,
        "state": state,
    }
    _CACHE[key] = result
    return result


def main():
    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)
    grand_pairs = 0
    grand_saved = 0.0
    for material, parts in sorted(grouped.items()):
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
        small_limit = _small_area_limit(parts)

        # Leftover single families after repeated large-family pairing.
        leftover = []
        repeated_small = []
        for family, items in pools.items():
            area = items[0].area
            if area >= small_limit:
                if len(items) % 2:
                    leftover.append(family)
            elif len(items) == 1:
                leftover.append(family)
            else:
                repeated_small.append(family)
        for family, items in pools.items():
            if (
                items[0].area < small_limit
                and len(items) > 1
                and len(items) % 2
                and family not in leftover
            ):
                # Only the single odd remainder may seek a complementary
                # large partner; the complete small pairs stay candidates
                # for the final gap-fill stage.
                leftover.append(family)

        footprints = {}
        for family, items in pools.items():
            if len(items) >= 2 and items[0].area >= small_limit:
                footprints[family] = pairs[family].bbox_area / 2.0
            elif len(items) == 1:
                footprints[family] = singles[family].bbox_area
            else:
                footprints[family] = pairs[family].bbox_area / 2.0

        candidates = []
        for i, fa in enumerate(leftover):
            for fb in leftover[i + 1 :]:
                cand = _pair_candidate(fa, fb, bases, footprints)
                if cand is None:
                    continue
                standalone = footprints[fa] + footprints[fb]
                # Unconstrained area saving from making them a module.
                bbox_saving = standalone - cand["bbox"]
                a_area = pools[fa][0].area
                b_area = pools[fb][0].area
                single_fill_a = a_area / singles[fa].bbox_area
                single_fill_b = b_area / singles[fb].bbox_area
                baseline_fill = (a_area + b_area) / standalone
                cand = {
                    **cand,
                    "fa": fa,
                    "fb": fb,
                    "bbox_saving": bbox_saving,
                    "baseline_fill": baseline_fill,
                    "fill_gain": cand["fill"] - baseline_fill,
                    "saving_ratio": bbox_saving / max(standalone, 1.0),
                    "single_fill": (single_fill_a, single_fill_b),
                    "name_a": _short_name(pools[fa]),
                    "name_b": _short_name(pools[fb]),
                    "area_a": a_area,
                    "area_b": b_area,
                }
                candidates.append(cand)
        candidates.sort(
            key=lambda c: (
                -c["fill"],
                -c["contact"],
                -c["bbox_saving"],
            )
        )
        print("\n==", material, "leftover", len(leftover), "repeated-small", len(repeated_small))
        for family in leftover:
            items = pools[family]
            print(
                " L",
                _short_name(items),
                len(items),
                round(items[0].area),
                "single-bbox",
                round(singles[family].bbox_area),
                "single-fill",
                round(items[0].area / singles[family].bbox_area, 3),
            )
        print(" top candidates (fill >= .75, contact >= 50)")
        shown = 0
        for c in candidates:
            if c["fill"] < 0.75 or c["contact"] < 50:
                continue
            print(
                " ",
                c["name_a"],
                "+",
                c["name_b"],
                "dims",
                round(c["width"], 1),
                round(c["height"], 1),
                "fill",
                round(c["fill"], 3),
                "contact",
                round(c["contact"], 1),
                "bbox_save",
                round(c["bbox_saving"]),
                "baseline_fill",
                round(c["baseline_fill"], 3),
                "gain",
                round(c["fill_gain"], 3),
            )
            shown += 1
            if shown >= 20:
                break
        print(" usable candidates", sum(1 for c in candidates if c["fill"] >= 0.75 and c["contact"] >= 50), "/", len(candidates))

        # Greedy disjoint matching preferring high fill and positive saving.
        filtered = [
            c
            for c in candidates
            if c["fill"] >= 0.75
            and c["contact"] >= 50
            and c["bbox_saving"] > 0
        ]
        filtered.sort(
            key=lambda c: (
                -(c["bbox_saving"] * c["fill"]),
                -c["contact"],
            )
        )
        used = set()
        chosen = []
        for c in filtered:
            if c["fa"] in used or c["fb"] in used:
                continue
            used.update((c["fa"], c["fb"]))
            chosen.append(c)
        total_save = sum(c["bbox_saving"] for c in chosen)
        grand_pairs += len(chosen)
        grand_saved += total_save
        print(" greedy chosen", len(chosen), "saved bbox m2", round(total_save / 1e6, 3))
        for c in chosen:
            print(
                "  CHOSEN",
                c["name_a"],
                "+",
                c["name_b"],
                "fill",
                round(c["fill"], 3),
                "dims",
                round(c["width"], 1),
                round(c["height"], 1),
                "save",
                round(c["bbox_saving"]),
            )

        quality = [
            c
            for c in candidates
            if c["fill"] >= 0.82
            and c["fill_gain"] >= 0.07
            and c["contact"] >= 200
            and c["bbox_saving"] > 0
            and c["saving_ratio"] >= 0.08
        ]
        quality.sort(
            key=lambda c: (
                -(c["bbox_saving"] * c["fill_gain"]),
                -c["contact"],
            )
        )
        used_q = set()
        chosen_q = []
        for c in quality:
            if c["fa"] in used_q or c["fb"] in used_q:
                continue
            used_q.update((c["fa"], c["fb"]))
            chosen_q.append(c)
        print(
            " quality chosen",
            len(chosen_q),
            "saved bbox m2",
            round(sum(c["bbox_saving"] for c in chosen_q) / 1e6, 3),
        )
        for c in chosen_q:
            print(
                "  QUALITY",
                c["name_a"],
                "+",
                c["name_b"],
                "fill",
                round(c["fill"], 3),
                "gain",
                round(c["fill_gain"], 3),
                "contact",
                round(c["contact"], 1),
                "save",
                round(c["bbox_saving"]),
                "save%",
                round(c["saving_ratio"] * 100, 1),
            )
    print("\nGRAND", grand_pairs, "pairs, saved bbox m2", round(grand_saved / 1e6, 3))


if __name__ == "__main__":
    started = time.time()
    main()
    print("elapsed", round(time.time() - started, 2))
