"""Prototype large-pair-first layouts with small parts filling pair-module gaps."""

from __future__ import annotations

import itertools
import sys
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
    _shape_family,
    _template_from_pieces,
)
from experiment_ordered_pairs import W, H, pack_once, score_layout

_GAP_CACHE: dict[tuple, object] = {}


def build_gapfill_blocks(parts, *, beam=24, remainder_mode="pair"):
    pools = defaultdict(list)
    for part in sorted(parts, key=lambda p: (p.number, p.id)):
        pools[_shape_family(part)].append(part)
    bases = {
        family: _normalize_polygon(items[0].outer_polygon)
        for family, items in pools.items()
    }
    pair_templates = {
        family: _make_pair_template(family, base)
        for family, base in bases.items()
    }
    footprints = {
        family: template.bbox_area / 2.0
        for family, template in pair_templates.items()
    }
    max_area = max(part.area for part in parts)
    small_limit = max_area * 0.30
    repeated_small = [
        family
        for family, items in pools.items()
        if len(items) >= 2 and items[0].area < small_limit
    ]
    repeated_small.sort(key=lambda family: (-pools[family][0].area, family))
    available = {
        family: len(pools[family]) for family in pools
    }
    used_gap_templates = []
    consumed_large_pairs = defaultdict(int)
    consumed_small = defaultdict(int)

    # Prefer the best footprint saving per small filler; a positive saving
    # means the small part physically occupies a gap without enlarging the
    # pair module by its standalone footprint.
    candidates = []
    for large_family, large_items in sorted(
        pools.items(), key=lambda item: (-item[1][0].area, item[0])
    ):
        if large_items[0].area < small_limit:
            continue
        pair_count = len(large_items) // 2
        if pair_count <= 0:
            continue
        for small_family in repeated_small:
            if small_family == large_family:
                continue
            for k in (1, 2):
                if available[small_family] < k:
                    continue
                cache_key = (large_family, small_family, k, beam)
                if cache_key not in _GAP_CACHE:
                    _GAP_CACHE[cache_key] = _search_composition(
                        bases,
                        {large_family: 2, small_family: k},
                        footprints,
                        beam=beam,
                    )
                state = _GAP_CACHE[cache_key]
                if state is None or state.saving <= 0.0005:
                    continue
                candidates.append(
                    (
                        state.saving / k,
                        state.saving,
                        -state.box,
                        large_family,
                        small_family,
                        k,
                        state,
                    )
                )
    candidates.sort(reverse=True)
    # Prefer larger k when the same pair gets a better absolute saving; the
    # greedy pass below naturally consumes the highest saving-per-piece gap.
    for (
        _per_piece,
        saving,
        _neg_box,
        large_family,
        small_family,
        k,
        state,
    ) in candidates:
        remaining_large = available[large_family] // 2 - consumed_large_pairs[
            large_family
        ]
        remaining_small = (
            available[small_family] - consumed_small[small_family]
        )
        possible = min(remaining_large, remaining_small // k)
        if possible <= 0:
            continue
        template = _template_from_pieces(state.pieces, saving=saving)
        consumed_large_pairs[large_family] += possible
        consumed_small[small_family] += possible * k
        used_gap_templates.append(
            (
                template,
                large_family,
                small_family,
                k,
                possible,
                saving,
            )
        )

    templates = []
    for large_family, items in pools.items():
        if items[0].area < small_limit:
            continue
        pair_count = len(items) // 2
        enhanced_here = [
            (template, family, small_family, k, possible, saving)
            for template, family, small_family, k, possible, saving
            in used_gap_templates
            if family == large_family
        ]
        remaining_pairs = pair_count
        for template, _family, _small_family, _k, possible, _saving in enhanced_here:
            for _ in range(possible):
                templates.append((template, large_family, "gapfill", items[0].area))
                remaining_pairs -= 1
        for _ in range(remaining_pairs):
            templates.append(
                (pair_templates[large_family], large_family, "pair", items[0].area)
            )
        if len(items) % 2:
            base = bases[large_family]
            templates.append(
                (
                    _make_single_template(large_family, base),
                    large_family,
                    "single",
                    items[0].area,
                )
            )

    for small_family, items in pools.items():
        if items[0].area >= small_limit:
            continue
        remaining = available[small_family] - consumed_small[small_family]
        if remaining <= 0:
            continue
        if remainder_mode == "single":
            single = _make_single_template(small_family, bases[small_family])
            for _ in range(remaining):
                templates.append(
                    (single, small_family, "single", items[0].area)
                )
            continue
        pair = pair_templates[small_family]
        for _ in range(remaining // 2):
            templates.append(
                (pair, small_family, "pair", items[0].area)
            )
        if remaining % 2:
            single = _make_single_template(small_family, bases[small_family])
            templates.append(
                (single, small_family, "single", items[0].area)
            )
    info = {
        "gap_templates": used_gap_templates,
        "consumed_small": dict(consumed_small),
    }
    return templates, info


def solve(parts, *, remainder_mode="pair"):
    templates, info = build_gapfill_blocks(
        parts,
        remainder_mode=remainder_mode,
    )
    families = sorted({family for _template, family, _kind, _area in templates})
    paired_families = [
        family
        for family in families
        if any(fam == family and kind in {"pair", "gapfill"}
               for _template, fam, kind, _area in templates)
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
    return templates, info, best


def main():
    grouped = defaultdict(list)
    for part in loader.load_parts():
        grouped[part.material_group].append(part)
    for material, parts in sorted(grouped.items()):
        for remainder_mode in ("pair", "single"):
            templates, info, best = solve(
                parts,
                remainder_mode=remainder_mode,
            )
            key, placements, bits, mode, order_mode = best
            fills = [
                sum(p.block.template.part_area for p in sheet) / (W * H) * 100
                for sheet in placements
            ]
            gap_summary = [
                (
                    round(template.width, 1),
                    round(template.height, 1),
                    k,
                    possible,
                    round(saving),
                )
                for template, _large, _small, k, possible, saving
                in info["gap_templates"]
            ]
            print(
                material,
                remainder_mode,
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
                "gap",
                gap_summary,
                "fills",
                [round(value, 1) for value in fills],
            )


if __name__ == "__main__":
    main()
