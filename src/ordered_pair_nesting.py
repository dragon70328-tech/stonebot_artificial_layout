"""Large-pair-first orderly waterjet/laser nesting.

This path implements the workshop preference:

1. split a material into congruent shape families;
2. pair large families first along a shared edge and lock one orientation per
   family;
3. place large modules in descending per-part area order with deterministic
   rows/columns;
4. use the remaining gaps for small families, either as pairs or singles.

Unlike the general DeepNest path, a module is never freely re-angled just to
gain a little contact length.  Unlike ``contact_blocks``, mixed 3--6 piece
blocks are not created before the large pair modules; small pieces are only
considered after all larger modules have been placed.
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Iterable

from src.irregular_block_nesting import (
    PACKING_MARGIN,
    _BlockInstance,
    _BlockPlacement,
    _BlockTemplate,
    _make_pair_template,
    _make_single_template,
    _materialize_blocks,
    _normalize_polygon,
    _search_composition,
    _split_free,
    _template_from_pieces,
)
from src.models import NestingResult, Part
from src.nesting import validate_nesting

if TYPE_CHECKING:
    from src.rule_contracts import RuleVersion

EPS = 1e-6
SMALL_AREA_RATIO = 0.30
COMPLEMENTARY_MIN_FILL = 0.82
COMPLEMENTARY_MIN_FILL_GAIN = 0.07
COMPLEMENTARY_MIN_SAVING = 1_000.0
COMPLEMENTARY_MIN_SAVING_RATIO = 0.08
COMPLEMENTARY_MIN_CONTACT_MM = 200.0
COMPLEMENTARY_MIN_CONTACT_RATIO = 0.25
COMPLEMENTARY_EDGE_MATCH_TOL_MM = 3.0
_PACK_MODES = ("bssf", "baf", "bl", "long", "contact", "af")
_COMPLEMENT_CACHE: dict[tuple, Any] = {}
ORDERED_PAIRING_PARAMETER_NAMES = (
    "small_area_ratio",
    "complementary_min_fill",
    "complementary_min_fill_gain",
    "complementary_min_saving_mm2",
    "complementary_min_saving_ratio",
    "complementary_min_contact_mm",
    "complementary_min_contact_ratio",
    "complementary_edge_match_tolerance_mm",
)


@dataclass(frozen=True)
class OrderedPairingParameters:
    """Effective tunable defaults governed by R4 module_nesting_policy."""

    small_area_ratio: float = SMALL_AREA_RATIO
    complementary_min_fill: float = COMPLEMENTARY_MIN_FILL
    complementary_min_fill_gain: float = COMPLEMENTARY_MIN_FILL_GAIN
    complementary_min_saving_mm2: float = COMPLEMENTARY_MIN_SAVING
    complementary_min_saving_ratio: float = COMPLEMENTARY_MIN_SAVING_RATIO
    complementary_min_contact_mm: float = COMPLEMENTARY_MIN_CONTACT_MM
    complementary_min_contact_ratio: float = COMPLEMENTARY_MIN_CONTACT_RATIO
    complementary_edge_match_tolerance_mm: float = (
        COMPLEMENTARY_EDGE_MATCH_TOL_MM
    )

    def __post_init__(self) -> None:
        validated: dict[str, float] = {}
        for name in ORDERED_PAIRING_PARAMETER_NAMES:
            value = getattr(self, name)
            if isinstance(value, bool):
                raise ValueError(f"{name} must be a finite number, not boolean")
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be a finite number") from exc
            if not math.isfinite(number):
                raise ValueError(f"{name} must be a finite number")
            validated[name] = number
        if not 0.0 < validated["small_area_ratio"] < 1.0:
            raise ValueError("small_area_ratio must be in (0, 1)")
        if not 0.0 < validated["complementary_min_fill"] <= 1.0:
            raise ValueError("complementary_min_fill must be in (0, 1]")
        if not 0.0 <= validated["complementary_min_fill_gain"] < 1.0:
            raise ValueError("complementary_min_fill_gain must be in [0, 1)")
        if validated["complementary_min_saving_mm2"] < 0.0:
            raise ValueError("complementary_min_saving_mm2 must be >= 0")
        if not 0.0 < validated["complementary_min_saving_ratio"] < 1.0:
            raise ValueError("complementary_min_saving_ratio must be in (0, 1)")
        if validated["complementary_min_contact_mm"] < 0.0:
            raise ValueError("complementary_min_contact_mm must be >= 0")
        if not 0.0 < validated["complementary_min_contact_ratio"] <= 1.0:
            raise ValueError("complementary_min_contact_ratio must be in (0, 1]")
        if validated["complementary_edge_match_tolerance_mm"] <= 0.0:
            raise ValueError(
                "complementary_edge_match_tolerance_mm must be > 0"
            )
        for name, value in validated.items():
            object.__setattr__(self, name, value)

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, Any] | None = None,
        *,
        defaults: "OrderedPairingParameters | None" = None,
    ) -> "OrderedPairingParameters":
        if values is None:
            values = {}
        if not isinstance(values, Mapping):
            raise ValueError(
                "ordered pairing parameters must be a JSON object"
            )
        unknown = sorted(set(values) - set(ORDERED_PAIRING_PARAMETER_NAMES))
        if unknown:
            raise ValueError(
                "unknown ordered pairing parameters: " + ", ".join(unknown)
            )
        merged: dict[str, Any] = (
            defaults.as_dict()
            if defaults is not None
            else {}
        )
        merged.update(dict(values))
        return cls(**merged)

    @classmethod
    def from_rule(
        cls,
        rule: "RuleVersion | None",
    ) -> "OrderedPairingParameters":
        """Derive defaults from the task-pinned R4 rule when available."""
        policy = getattr(rule, "module_nesting_policy", None)
        if policy is None:
            return cls()
        payload = {
            name: getattr(policy.parameters, name)
            for name in ORDERED_PAIRING_PARAMETER_NAMES
        }
        return cls.from_mapping(payload)

    def as_dict(self) -> dict[str, float]:
        return {
            key: float(value)
            for key, value in asdict(self).items()
        }


def _resolve_parameters(
    parameters: OrderedPairingParameters | Mapping[str, Any] | None,
    *,
    rule: "RuleVersion | None" = None,
) -> OrderedPairingParameters:
    defaults = OrderedPairingParameters.from_rule(rule)
    if parameters is None:
        return defaults
    if isinstance(parameters, OrderedPairingParameters):
        return parameters
    if isinstance(parameters, Mapping):
        return OrderedPairingParameters.from_mapping(
            parameters,
            defaults=defaults,
        )
    raise TypeError(
        "parameters must be OrderedPairingParameters, mapping or None"
    )


def resolve_ordered_pairing_parameters(
    parameters: OrderedPairingParameters | Mapping[str, Any] | None = None,
    *,
    rule: "RuleVersion | None" = None,
) -> OrderedPairingParameters:
    """Validate explicit overrides and merge them over pinned rule defaults."""
    return _resolve_parameters(parameters, rule=rule)


@dataclass(frozen=True)
class _ModuleRecord:
    id: int
    template: _BlockTemplate
    family: tuple
    category: str
    rotation_options: tuple[float, ...]
    unit_area: float


@dataclass
class _OrderedPlan:
    entries: list[tuple[_BlockTemplate, tuple, str]]
    family_pools: dict[tuple, list[Part]]
    family_bases: dict[tuple, Part]
    reference_bases: dict[tuple, Any]
    pair_template_count: int
    large_single_count: int
    small_pair_count: int
    small_single_count: int
    small_part_count: int
    complementary_pair_count: int
    complementary_fill_rates: list[float]


def _rigid_shape_signature(poly, decimals: int = 1):
    """Rigid congruence key without reflection.

    Rotating a polygon cycles its ``(edge length, turn)`` sequence, but a
    mirror reverses the chirality.  Keeping only cyclic rotations prevents a
    left-hand and right-hand panel from sharing a machining template.
    """
    if getattr(poly, "geom_type", "") != "Polygon":
        return None
    coords = list(poly.exterior.coords)[:-1]
    count = len(coords)
    if count < 3:
        return None
    signed_area = sum(
        coords[index][0] * coords[(index + 1) % count][1]
        - coords[(index + 1) % count][0] * coords[index][1]
        for index in range(count)
    )
    if signed_area < 0:
        coords = coords[::-1]
    pairs = []
    for index in range(count):
        x0, y0 = coords[index]
        x1, y1 = coords[(index + 1) % count]
        x2, y2 = coords[(index + 2) % count]
        edge_length = math.hypot(x1 - x0, y1 - y0)
        first_angle = math.atan2(y1 - y0, x1 - x0)
        second_angle = math.atan2(y2 - y1, x2 - x1)
        turn = math.degrees((second_angle - first_angle) % (2.0 * math.pi))
        pairs.append((round(edge_length, decimals), round(turn, decimals)))
    rotations = [pairs[index:] + pairs[:index] for index in range(count)]
    return tuple(min(rotations))


def _family_pools(parts: Iterable[Part]) -> dict[tuple, list[Part]]:
    pools: dict[tuple, list[Part]] = defaultdict(list)
    for part in sorted(
        parts,
        key=lambda item: (
            str(item.original_number or item.number),
            item.number,
            item.id,
        ),
    ):
        family = _rigid_shape_signature(part.outer_polygon)
        if family is None:
            # Degenerate input remains an independent single.
            family = ("single", part.id, part.number)
        pools[family].append(part)
    return dict(pools)


def _small_area_limit(
    parts: list[Part],
    ratio: float = SMALL_AREA_RATIO,
) -> float:
    """Relative small-part boundary: 30% of the largest single part."""
    return max((part.area for part in parts), default=0.0) * ratio


def _module_fits(
    template: _BlockTemplate,
    sheet_width: float,
    sheet_height: float,
) -> bool:
    margin = PACKING_MARGIN + EPS
    return (
        template.width + margin <= sheet_width
        and template.height + margin <= sheet_height
    ) or (
        template.height + margin <= sheet_width
        and template.width + margin <= sheet_height
    )


def _template_contact_length(template: _BlockTemplate) -> float:
    total = 0.0
    pieces = template.pieces
    for index in range(len(pieces)):
        for other_index in range(index + 1, len(pieces)):
            first = pieces[index].polygon.boundary
            second = pieces[other_index].polygon.boundary.buffer(0.01)
            total += float(first.intersection(second).length)
    return total


def _find_complementary_pairs(
    slots: list[tuple[tuple, str]],
    *,
    bases: dict[tuple, Any],
    single_templates: dict[tuple, _BlockTemplate],
    sheet_width: float,
    sheet_height: float,
    parameters: OrderedPairingParameters,
) -> tuple[list[tuple[_BlockTemplate, tuple, str, float]], set[int]]:
    """Greedily pair unlike leftover parts into near-rectangle modules.

    Only pieces left after homogeneous grouping participate.  Each accepted
    pair must improve the combined bounding box, retain high rectangular
    density, share a meaningful edge, and never disturb a homogeneous row.
    """
    footprints = {
        family: template.bbox_area
        for family, template in single_templates.items()
    }
    edge_lengths: dict[tuple, list[float]] = {}
    for family, base in bases.items():
        coords = list(base.exterior.coords)
        edge_lengths[family] = [
            math.dist(coords[index], coords[index + 1])
            for index in range(len(coords) - 1)
            if math.dist(coords[index], coords[index + 1]) > 1.0
        ]
    edges = []
    for left_index in range(len(slots)):
        left_family, _left_origin = slots[left_index]
        for right_index in range(left_index + 1, len(slots)):
            right_family, _right_origin = slots[right_index]
            if left_family == right_family:
                continue
            if not any(
                abs(left_length - right_length)
                <= parameters.complementary_edge_match_tolerance_mm
                for left_length in edge_lengths[left_family]
                for right_length in edge_lengths[right_family]
            ):
                continue
            families = tuple(sorted((left_family, right_family)))
            cache_key = (
                families,
                tuple(round(footprints[item], 3) for item in families),
                tuple(bases[item].wkb for item in families),
            )
            if cache_key not in _COMPLEMENT_CACHE:
                _COMPLEMENT_CACHE[cache_key] = _search_composition(
                    bases,
                    {left_family: 1, right_family: 1},
                    footprints,
                    beam=8,
                )
            state = _COMPLEMENT_CACHE[cache_key]
            if state is None:
                continue
            template = _template_from_pieces(state.pieces)
            if not _module_fits(template, sheet_width, sheet_height):
                continue
            fill = template.part_area / max(template.bbox_area, 1.0)
            left_single = single_templates[left_family]
            right_single = single_templates[right_family]
            baseline_bbox = (
                left_single.bbox_area + right_single.bbox_area
            )
            saving = baseline_bbox - template.bbox_area
            baseline_fill = (
                left_single.part_area + right_single.part_area
            ) / max(baseline_bbox, 1.0)
            fill_gain = fill - baseline_fill
            saving_ratio = saving / max(baseline_bbox, 1.0)
            if (
                fill < parameters.complementary_min_fill - 1e-9
                or saving < parameters.complementary_min_saving_mm2
                or fill_gain
                < parameters.complementary_min_fill_gain - 1e-9
                or saving_ratio
                < parameters.complementary_min_saving_ratio - 1e-9
            ):
                continue
            contact = _template_contact_length(template)
            short_perimeter = min(
                left_single.pieces[0].polygon.length,
                right_single.pieces[0].polygon.length,
            )
            if (
                contact < parameters.complementary_min_contact_mm
                or contact / max(short_perimeter, 1.0)
                < parameters.complementary_min_contact_ratio - 1e-9
            ):
                continue
            score = saving * fill * (0.5 + fill_gain)
            edges.append(
                (
                    score,
                    fill,
                    saving,
                    contact,
                    left_index,
                    right_index,
                    left_family,
                    right_family,
                    template,
                )
            )
    edges.sort(
        key=lambda item: (
            -round(item[0], 1),
            -round(item[1], 4),
            -round(item[2], 1),
            -round(item[3], 1),
            item[6],
            item[7],
        )
    )
    used: set[int] = set()
    pairs = []
    for (
        _score,
        fill,
        _saving,
        _contact,
        left_index,
        right_index,
        _left_family,
        _right_family,
        template,
    ) in edges:
        if left_index in used or right_index in used:
            continue
        used.update((left_index, right_index))
        family_tag = ("__complementary__", len(pairs))
        pairs.append((template, family_tag, "complementary_pair", fill))
    return pairs, used


def _build_plan(
    parts: list[Part],
    *,
    small_remainder_mode: str,
    complementary_pairing: bool = True,
    sheet_width: float = math.inf,
    sheet_height: float = math.inf,
    parameters: OrderedPairingParameters | dict[str, Any] | None = None,
) -> _OrderedPlan:
    effective_parameters = _resolve_parameters(parameters)
    pools = _family_pools(parts)
    bases = {
        family: _normalize_polygon(items[0].outer_polygon)
        for family, items in pools.items()
    }
    family_bases = {
        family: items[0]
        for family, items in pools.items()
    }
    pair_templates = {
        family: _make_pair_template(family, base)
        for family, base in bases.items()
        if len(pools[family]) >= 2
    }
    single_templates = {
        family: _make_single_template(family, base)
        for family, base in bases.items()
    }
    small_limit = _small_area_limit(
        parts,
        effective_parameters.small_area_ratio,
    )

    entries: list[tuple[_BlockTemplate, tuple, str]] = []
    pair_template_count = 0
    large_single_count = 0
    small_pair_count = 0
    small_single_count = 0
    small_part_count = 0
    leftover_slots: list[tuple[tuple, str]] = []

    # Large families: form every possible shared-edge pair first.  An odd
    # remainder stays single until small fillers have been processed.
    for family, items in sorted(
        pools.items(),
        key=lambda item: (-item[1][0].area, -len(item[1]), item[0]),
    ):
        if items[0].area < small_limit:
            continue
        pair_count = (
            len(items) // 2
            if family in pair_templates
            and _module_fits(
                pair_templates[family],
                sheet_width,
                sheet_height,
            )
            else 0
        )
        entries.extend(
            (pair_templates[family], family, "pair")
            for _ in range(pair_count)
        )
        pair_template_count += pair_count
        single_count = len(items) - pair_count * 2
        leftover_slots.extend((family, "large") for _ in range(single_count))

    # Small families fill the remaining capacity.  Both pairing and splitting
    # are evaluated as separate complete candidates by the caller.
    for family, items in sorted(
        pools.items(),
        key=lambda item: (-item[1][0].area, -len(item[1]), item[0]),
    ):
        if items[0].area >= small_limit:
            continue
        small_part_count += len(items)
        if small_remainder_mode == "single":
            entries.extend(
                (single_templates[family], family, "small_single")
                for _ in range(len(items))
            )
            small_single_count += len(items)
            continue
        pair_count = (
            len(items) // 2
            if family in pair_templates
            and _module_fits(
                pair_templates[family],
                sheet_width,
                sheet_height,
            )
            else 0
        )
        entries.extend(
            (pair_templates[family], family, "small_pair")
            for _ in range(pair_count)
        )
        small_pair_count += pair_count
        single_count = len(items) - pair_count * 2
        leftover_slots.extend((family, "small") for _ in range(single_count))

    complementary_pairs = []
    complementary_used: set[int] = set()
    if complementary_pairing and len(leftover_slots) >= 2:
        complementary_pairs, complementary_used = _find_complementary_pairs(
            leftover_slots,
            bases=bases,
            single_templates=single_templates,
            sheet_width=sheet_width,
            sheet_height=sheet_height,
            parameters=effective_parameters,
        )
    complementary_fill_rates = []
    for template, family_tag, category, fill in complementary_pairs:
        entries.append((template, family_tag, category))
        complementary_fill_rates.append(fill)
    for slot_index, (family, origin) in enumerate(leftover_slots):
        if slot_index in complementary_used:
            continue
        if origin == "large":
            entries.append((single_templates[family], family, "large_single"))
            large_single_count += 1
        else:
            entries.append((single_templates[family], family, "small_single"))
            small_single_count += 1

    return _OrderedPlan(
        entries=entries,
        family_pools=pools,
        family_bases=family_bases,
        reference_bases=bases,
        pair_template_count=pair_template_count,
        large_single_count=large_single_count,
        small_pair_count=small_pair_count,
        small_single_count=small_single_count,
        small_part_count=small_part_count,
        complementary_pair_count=len(complementary_pairs),
        complementary_fill_rates=complementary_fill_rates,
    )


def _orientation_candidates(
    plan: _OrderedPlan,
) -> list[dict[tuple, float]]:
    paired_families = sorted(
        {
            family
            for template, family, category in plan.entries
            if template.count > 1 and category != "complementary_pair"
        }
    )
    all_families = sorted(plan.family_pools)
    candidates: list[dict[tuple, float]] = []
    if len(paired_families) <= 8:
        for bits in itertools.product((0.0, 90.0), repeat=len(paired_families)):
            orientations = dict(zip(paired_families, bits))
            for family in all_families:
                orientations.setdefault(family, 0.0)
            candidates.append(orientations)
        return candidates

    # Larger catalogues avoid 2^N blowup: evaluate all-horizontal,
    # all-vertical, and every single-family flip from both baselines.
    for base_angle in (0.0, 90.0):
        base = {family: base_angle for family in all_families}
        candidates.append(base)
        for family in paired_families:
            flipped = dict(base)
            flipped[family] = 90.0 - base_angle
            candidates.append(flipped)
    unique = []
    seen = set()
    for candidate in candidates:
        key = tuple(candidate[family] for family in all_families)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _module_records(
    plan: _OrderedPlan,
    orientations: dict[tuple, float],
) -> list[_ModuleRecord]:
    records = []
    for index, (template, family, category) in enumerate(plan.entries):
        unit_area = template.part_area / template.count
        rotation_options = (
            (0.0, 90.0)
            if category == "complementary_pair"
            else (orientations.get(family, 0.0),)
        )
        records.append(
            _ModuleRecord(
                id=index,
                template=template,
                family=family,
                category=category,
                rotation_options=rotation_options,
                unit_area=unit_area,
            )
        )
    tier = {
        "pair": 0,
        "complementary_pair": 1,
        "large_single": 2,
        "small_pair": 3,
        "small_single": 4,
    }
    # Workshop hierarchy: homogeneous large pairs first, heterogeneous
    # complementary pairs second, then isolated large singles and small fill.
    records.sort(
        key=lambda record: (
            tier.get(record.category, 5),
            -record.unit_area,
            -record.template.count,
            -record.template.bbox_area,
            str(record.family),
            record.id,
        )
    )
    return records


def _pack_order(
    records: list[_ModuleRecord],
    mode: str,
    sheet_width: float,
    sheet_height: float,
) -> list[list[_BlockPlacement]]:
    free_by_sheet: list[list[tuple[float, float, float, float]]] = []
    placements: list[list[_BlockPlacement]] = []
    for record in records:
        candidates = []
        for rotation in record.rotation_options:
            width = (
                record.template.width
                if rotation == 0.0
                else record.template.height
            ) + PACKING_MARGIN
            height = (
                record.template.height
                if rotation == 0.0
                else record.template.width
            ) + PACKING_MARGIN
            for bin_index, free in enumerate(free_by_sheet):
                for x0, y0, x1, y1 in free:
                    if (
                        width > x1 - x0 + 1e-5
                        or height > y1 - y0 + 1e-5
                    ):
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
                            width
                            if x0 <= 0.01 or x1 >= sheet_width - 0.01
                            else 0.0
                        ) + (
                            height
                            if y0 <= 0.01 or y1 >= sheet_height - 0.01
                            else 0.0
                        )
                        score = (-contact, dx * dy, y0, x0)
                    else:
                        score = (dx * dy, y0, x0)
                    candidates.append(
                        (score, rotation, bin_index, x0, y0, width, height)
                    )
        if candidates:
            _score, rotation, bin_index, x, y, width, height = min(
                candidates,
                key=lambda item: item[0],
            )
            free_by_sheet[bin_index] = _split_free(
                free_by_sheet[bin_index],
                (x, y, x + width, y + height),
            )
        else:
            rotation = min(
                record.rotation_options,
                key=lambda item: (
                    max(
                        (
                            record.template.width
                            if item == 0.0
                            else record.template.height
                        )
                        / sheet_width,
                        (
                            record.template.height
                            if item == 0.0
                            else record.template.width
                        )
                        / sheet_height,
                    ),
                    item,
                ),
            )
            width = (
                record.template.width
                if rotation == 0.0
                else record.template.height
            ) + PACKING_MARGIN
            height = (
                record.template.height
                if rotation == 0.0
                else record.template.width
            ) + PACKING_MARGIN
            if width > sheet_width + EPS or height > sheet_height + EPS:
                raise ValueError(
                    "ordered pair module cannot fit on the usable sheet"
                )
            bin_index = len(free_by_sheet)
            x = y = 0.0
            free_by_sheet.append(
                _split_free(
                    [(0.0, 0.0, sheet_width, sheet_height)],
                    (0.0, 0.0, width, height),
                )
            )
            placements.append([])
        template = record.template
        placements[bin_index].append(
            _BlockPlacement(
                block=_BlockInstance(
                    id=record.id,
                    template=template,
                    width=template.width,
                    height=template.height,
                    area=template.bbox_area,
                ),
                rotation=rotation,
                x=x,
                y=y,
            )
        )
    return placements


def _layout_key(
    placements: list[list[_BlockPlacement]],
    sheet_area: float,
) -> tuple:
    fills = []
    for sheet in placements:
        part_area = sum(
            placed.block.template.part_area
            for placed in sheet
        )
        fills.append(part_area)
    total = sum(fills)
    mean = total / max(len(fills), 1)
    variance = sum((value - mean) ** 2 for value in fills)
    weak_sheets = sum(
        1
        for value in fills
        if value < 0.65 * sheet_area
    )
    # Total material area is fixed.  Under the same sheet count, avoid
    # concentrating all remaining parts on one nearly empty tail sheet:
    # first minimise the number of weak sheets, then balance fill levels.
    return (
        len(placements),
        weak_sheets,
        variance,
        -min(fills, default=0.0),
    )


def _solve_plan(
    plan: _OrderedPlan,
    sheet_width: float,
    sheet_height: float,
):
    best = None
    for orientations in _orientation_candidates(plan):
        records = _module_records(plan, orientations)
        for mode in _PACK_MODES:
            try:
                placements = _pack_order(
                    records,
                    mode,
                    sheet_width,
                    sheet_height,
                )
            except ValueError:
                continue
            key = _layout_key(placements, sheet_width * sheet_height)
            if best is None or key < best[0]:
                best = (key, placements, orientations, mode)
    if best is None:
        raise RuntimeError("ordered pair packer could not place all modules")
    return best


def nest_ordered_pairs(
    parts: list[Part],
    sheet_width: float,
    sheet_height: float,
    sheet_thickness: float = 20.0,
    *,
    unit: str = "metric",
    stats: dict | None = None,
    parameters: OrderedPairingParameters | Mapping[str, Any] | None = None,
    rule: "RuleVersion | None" = None,
) -> NestingResult:
    """Nest one material using large-pair-first orderly placement."""
    if not parts:
        raise ValueError("ordered-pair nesting requires at least one part")
    material_keys = {
        part.packing_group or part.material_group
        for part in parts
    }
    if len(material_keys) > 1:
        raise ValueError(
            "ordered-pair nesting accepts one material/packing group only"
        )
    effective_parameters = _resolve_parameters(parameters, rule=rule)

    candidates = []
    last_error = None
    for remainder_mode, complementary_pairing in (
        ("pair", True),
        ("pair", False),
        ("single", False),
    ):
        try:
            plan = _build_plan(
                parts,
                small_remainder_mode=remainder_mode,
                complementary_pairing=complementary_pairing,
                sheet_width=sheet_width,
                sheet_height=sheet_height,
                parameters=effective_parameters,
            )
            key, placements, orientations, mode = _solve_plan(
                plan,
                sheet_width,
                sheet_height,
            )
        except (RuntimeError, ValueError) as exc:
            last_error = exc
            continue
        # If both small-piece choices consume the same number of sheets,
        # prefer paired small pieces because they retain one shared cut path
        # and produce fewer loose parts to handle.
        preference = 0 if remainder_mode == "pair" else 1
        candidates.append(
            (
                (
                    key[0],
                    key[1],
                    preference,
                    -plan.complementary_pair_count,
                    key[2],
                    key[3],
                ),
                plan,
                placements,
                orientations,
                mode,
            )
        )
    if not candidates:
        raise last_error or RuntimeError(
            "ordered pair packer could not place all modules"
        )
    _key, plan, placements, orientations, mode = min(
        candidates,
        key=lambda item: item[0],
    )
    result = _materialize_blocks(
        placements,
        plan.family_pools,
        plan.family_bases,
        plan.reference_bases,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        sheet_thickness=sheet_thickness,
        unit=unit,
    )
    errors = validate_nesting(result, sheet_width, sheet_height)
    if errors:
        raise RuntimeError(
            "ordered-pair nesting validation failed: "
            + "; ".join(errors[:10])
        )
    if stats is not None:
        fills = [
            sum(part.area for part in sheet.parts)
            / (sheet_width * sheet_height)
            for sheet in result.sheets
        ]
        stats.update(
            {
                "ordered_pair_path": True,
                "ordered_pair_strategy": "large_pair_first_with_leftover_complements",
                "ordered_effective_parameters": (
                    effective_parameters.as_dict()
                ),
                "ordered_pair_templates": plan.pair_template_count,
                "ordered_complementary_pairs": (
                    plan.complementary_pair_count
                ),
                "ordered_complementary_fill_rates": [
                    round(value * 100.0, 2)
                    for value in plan.complementary_fill_rates
                ],
                "ordered_complementary_module_sizes_mm": [
                    [round(template.width, 1), round(template.height, 1)]
                    for template, _family, category in plan.entries
                    if category == "complementary_pair"
                ],
                "ordered_large_singles": plan.large_single_count,
                "ordered_small_parts": plan.small_part_count,
                "ordered_small_pairs": plan.small_pair_count,
                "ordered_small_singles": plan.small_single_count,
                "ordered_orientation_consistent": True,
                "ordered_sheet_fill_rates": [
                    round(value * 100.0, 2) for value in fills
                ],
                "ordered_pack_mode": mode,
                "ordered_repeated_sheet_patterns": _repeat_pattern_count(
                    result.sheets
                ),
            }
        )
    return result


def _repeat_pattern_count(sheets) -> int:
    """Number of sheets sharing their exact family/orientation layout."""
    counts: dict[tuple, int] = defaultdict(int)
    for sheet in sheets:
        signature = tuple(
            sorted(
                (
                    round(part.area, 0),
                    round(
                        (part.outer_polygon.bounds[2] - part.outer_polygon.bounds[0]),
                        1,
                    ),
                    round(
                        (part.outer_polygon.bounds[3] - part.outer_polygon.bounds[1]),
                        1,
                    ),
                )
                for part in sheet.parts
            )
        )
        counts[signature] += 1
    return max(counts.values(), default=0)


__all__ = [
    "ORDERED_PAIRING_PARAMETER_NAMES",
    "OrderedPairingParameters",
    "SMALL_AREA_RATIO",
    "nest_ordered_pairs",
    "resolve_ordered_pairing_parameters",
]
