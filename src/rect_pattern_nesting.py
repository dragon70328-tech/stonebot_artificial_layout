"""Candidate-pattern ILP optimizer for multi-slab rectangular nesting.

This module is the reusable capability behind high-yield bridge nesting:

* rectangular piece types + quantities;
* multiple nominal slab sizes;
* placement gap, kerf-material limit and per-dimension oversize;
* randomized/beam candidate-pattern generation;
* HiGHS integer program selecting pattern multiplicities with minimum slab area.

The optimizer is configuration driven and contains no project-specific files
or dimensions.  Project layouts live in ``configs/`` and task snapshots store
the selected patterns for exact replay.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import highspy
import numpy as np
from shapely.geometry import box

from src.models import Part, Sheet
from src.postprocess import validate_kerf_material


EPS = 1e-7


@dataclass(frozen=True)
class PatternNestingSettings:
    slab_sizes_mm: tuple[tuple[float, float], ...]
    placement_gap_mm: float = 0.0
    kerf_mm: float = 5.0
    oversize_x_mm: float = 30.0
    oversize_y_mm: float = 30.0
    trials: int = 400
    beam_width: int = 40
    max_depth: int = 9
    max_per_type_per_pattern: int = 12
    seed: int = 0
    mip_rel_gap: float = 0.0
    mip_max_nodes: int = 100_000
    threads: int = 1


@dataclass(frozen=True)
class Pattern:
    size_index: int
    counts: tuple[int, ...]
    placements: tuple[
        tuple[int, float, float, float, float, bool], ...
    ]
    area_mm2: float
    used_area_mm2: float


@dataclass
class _BeamState:
    free: tuple[tuple[float, float, float, float], ...]
    counts: tuple[int, ...]
    placements: tuple[
        tuple[int, float, float, float, float, bool], ...
    ]
    used_area_mm2: float


@dataclass(frozen=True)
class PieceType:
    length_mm: float
    width_mm: float
    quantity: int
    area_mm2: float = field(init=False)
    oris: tuple[tuple[float, float, bool], ...] = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "area_mm2", self.length_mm * self.width_mm)
        object.__setattr__(self, "oris", ())

    def orientations(self, gap_mm: float) -> tuple[tuple[float, float, bool], ...]:
        w = self.length_mm + gap_mm
        h = self.width_mm + gap_mm
        if abs(w - h) < EPS:
            return ((w, h, False),)
        return ((w, h, False), (h, w, True))


def _fit_score(rect, width: float, height: float):
    rx, ry, rw, rh = rect
    if width > rw + EPS or height > rh + EPS:
        return None
    lw, lh = rw - width, rh - height
    return (min(lw, lh), max(lw, lh), lw * lh)


def _split_free(free, placed):
    px, py, pw, ph = placed
    out = []
    for rect in free:
        rx, ry, rw, rh = rect
        if (
            px + pw <= rx + EPS
            or px >= rx + rw - EPS
            or py + ph <= ry + EPS
            or py >= ry + rh - EPS
        ):
            out.append(rect)
            continue
        if px > rx + EPS:
            out.append((rx, ry, px - rx, rh))
        if px + pw < rx + rw - EPS:
            out.append((px + pw, ry, rx + rw - (px + pw), rh))
        if py > ry + EPS:
            out.append((rx, ry, rw, py - ry))
        if py + ph < ry + rh - EPS:
            out.append((rx, py + ph, rw, ry + rh - (py + ph)))
    unique = []
    seen = set()
    for rect in out:
        if rect[2] <= EPS or rect[3] <= EPS:
            continue
        key = tuple(round(value, 6) for value in rect)
        if key not in seen:
            seen.add(key)
            unique.append(rect)
    pruned = []
    for index, first in enumerate(unique):
        contained = False
        for other_index, second in enumerate(unique):
            if index == other_index:
                continue
            if (
                first[0] >= second[0] - EPS
                and first[1] >= second[1] - EPS
                and first[0] + first[2] <= second[0] + second[2] + EPS
                and first[1] + first[3] <= second[1] + second[3] + EPS
            ):
                contained = True
                break
        if not contained:
            pruned.append(first)
    return pruned


def _place_one(
    free,
    types: list[PieceType],
    type_index: int,
    gap_mm: float,
):
    best = None
    for rect_index, rect in enumerate(free):
        for width, height, rotated in types[type_index].orientations(gap_mm):
            score = _fit_score(rect, width, height)
            if score is None:
                continue
            key = (*score, rect_index, rotated)
            if best is None or key < best[0]:
                best = (key, rect, width, height, rotated)
    if best is None:
        return None
    _key, rect, width, height, rotated = best
    placed = (rect[0], rect[1], width, height)
    return placed, width, height, rotated, _split_free(free, placed)


def _pack_pattern(
    types: list[PieceType],
    slab_sizes,
    gap_mm: float,
    size_index: int,
    order: list[int],
    forced: list[int],
    cap: list[int],
) -> Pattern | None:
    nominal_w, nominal_h = slab_sizes[size_index]
    bin_w, bin_h = nominal_w + gap_mm, nominal_h + gap_mm
    free = [(0.0, 0.0, bin_w, bin_h)]
    counts = [0] * len(types)
    placements = []
    for type_index in forced:
        if counts[type_index] >= cap[type_index]:
            continue
        result = _place_one(free, types, type_index, gap_mm)
        if result is None:
            continue
        (_x, _y, _w, _h), width, height, rotated, free = result
        x, y = result[0][0], result[0][1]
        counts[type_index] += 1
        placements.append((type_index, x, y, width, height, rotated))
    while True:
        placed_any = False
        for type_index in order:
            if counts[type_index] >= cap[type_index]:
                continue
            result = _place_one(free, types, type_index, gap_mm)
            if result is None:
                continue
            (x, y, width, height), _ow, _oh, rotated, free = result
            counts[type_index] += 1
            placements.append((type_index, x, y, width, height, rotated))
            placed_any = True
        if not placed_any:
            break
    if not placements:
        return None
    used_area = sum(types[type_index].area_mm2 for type_index, *_ in placements)
    return Pattern(
        size_index=size_index,
        counts=tuple(counts),
        placements=tuple(placements),
        area_mm2=nominal_w * nominal_h,
        used_area_mm2=used_area,
    )


def _hard_on_small(
    piece: PieceType,
    slab_sizes,
    gap_mm: float,
) -> bool:
    sw, sh = slab_sizes[0][0] + gap_mm, slab_sizes[0][1] + gap_mm
    oris = piece.orientations(gap_mm)
    fits = any(w <= sw + EPS and h <= sh + EPS for w, h, _ in oris)
    if not fits:
        return True
    pair = any(
        (2 * w <= sw + EPS and h <= sh + EPS)
        or (w <= sw + EPS and 2 * h <= sh + EPS)
        for w, h, _ in oris
    )
    return not pair


def _generate_random_patterns(
    types,
    demand,
    settings: PatternNestingSettings,
    patterns: dict[tuple, Pattern],
):
    rng = random.Random(settings.seed)
    gap = settings.placement_gap_mm
    n = len(types)
    cap = [
        min(quantity, settings.max_per_type_per_pattern)
        for quantity in demand
    ]
    hard = [
        index
        for index, piece in enumerate(types)
        if _hard_on_small(piece, settings.slab_sizes_mm, gap)
    ]

    def add(pattern: Pattern | None):
        if pattern is None:
            return
        key = (pattern.size_index, pattern.counts)
        old = patterns.get(key)
        if old is None or pattern.used_area_mm2 > old.used_area_mm2:
            patterns[key] = pattern

    trials = max(1, settings.trials)
    for size_index in range(len(settings.slab_sizes_mm)):
        for _ in range(trials):
            order = list(range(n))
            rng.shuffle(order)
            order.sort(
                key=lambda index: -(
                    types[index].area_mm2 * rng.uniform(0.55, 1.45)
                )
            )
            add(
                _pack_pattern(
                    types,
                    settings.slab_sizes_mm,
                    gap,
                    size_index,
                    order,
                    [],
                    cap,
                )
            )
        for hard_index in hard:
            for _ in range(max(40, trials // 20)):
                order = list(range(n))
                rng.shuffle(order)
                order.sort(
                    key=lambda index: -(
                        types[index].area_mm2 * rng.uniform(0.6, 1.4)
                    )
                )
                order = [index for index in order if index != hard_index]
                add(
                    _pack_pattern(
                        types,
                        settings.slab_sizes_mm,
                        gap,
                        size_index,
                        order,
                        [hard_index],
                        cap,
                    )
                )
            if size_index == len(settings.slab_sizes_mm) - 1:
                for _ in range(max(30, trials // 25)):
                    order = list(range(n))
                    rng.shuffle(order)
                    order.sort(
                        key=lambda index: -(
                            types[index].area_mm2 * rng.uniform(0.6, 1.4)
                        )
                    )
                    order = [index for index in order if index != hard_index]
                    add(
                        _pack_pattern(
                            types,
                            settings.slab_sizes_mm,
                            gap,
                            size_index,
                            order,
                            [hard_index, hard_index],
                            cap,
                        )
                    )


def _beam_candidates(
    types,
    settings: PatternNestingSettings,
    cap,
    size_index: int,
    states: list[_BeamState],
    beam_width: int,
    max_depth: int,
):
    nominal_w, nominal_h = settings.slab_sizes_mm[size_index]
    gap = settings.placement_gap_mm
    patterns: dict[tuple, Pattern] = {}
    frontier = list(states)
    for _ in range(max_depth):
        next_states: list[_BeamState] = []
        for state in frontier:
            target = None
            free_sorted = sorted(
                state.free,
                key=lambda rect: (
                    -(rect[2] * rect[3]),
                    -rect[3],
                    -rect[2],
                ),
            )
            for rect in free_sorted:
                if any(
                    state.counts[type_index] < cap[type_index]
                    and any(
                        w <= rect[2] + EPS and h <= rect[3] + EPS
                        for w, h, _ in types[type_index].orientations(gap)
                    )
                    for type_index in range(len(types))
                ):
                    target = rect
                    break
            if target is None:
                continue
            rx, ry, rw, rh = target
            for type_index, piece in enumerate(types):
                if state.counts[type_index] >= cap[type_index]:
                    continue
                for width, height, rotated in piece.orientations(gap):
                    if width > rw + EPS or height > rh + EPS:
                        continue
                    corners = {
                        (rx, ry),
                        (rx + rw - width, ry),
                        (rx, ry + rh - height),
                        (rx + rw - width, ry + rh - height),
                    }
                    for x, y in corners:
                        placed = (x, y, width, height)
                        counts = list(state.counts)
                        counts[type_index] += 1
                        counts_tuple = tuple(counts)
                        placements = state.placements + (
                            (
                                type_index,
                                x,
                                y,
                                width,
                                height,
                                rotated,
                            ),
                        )
                        used = state.used_area_mm2 + piece.area_mm2
                        key = (size_index, counts_tuple)
                        old = patterns.get(key)
                        if old is None or used > old.used_area_mm2:
                            patterns[key] = Pattern(
                                size_index=size_index,
                                counts=counts_tuple,
                                placements=placements,
                                area_mm2=nominal_w * nominal_h,
                                used_area_mm2=used,
                            )
                        next_states.append(
                            _BeamState(
                                free=tuple(
                                    _split_free(list(state.free), placed)
                                ),
                                counts=counts_tuple,
                                placements=placements,
                                used_area_mm2=used,
                            )
                        )
        dedup = {}
        for state in next_states:
            old = dedup.get(state.counts)
            if old is None:
                dedup[state.counts] = state
                continue
            old_max = max((r[2] * r[3] for r in old.free), default=0.0)
            new_max = max((r[2] * r[3] for r in state.free), default=0.0)
            if new_max > old_max + EPS:
                dedup[state.counts] = state
        ordered = sorted(
            dedup.values(),
            key=lambda state: (
                -state.used_area_mm2,
                -max((r[2] * r[3] for r in state.free), default=0.0),
            ),
        )
        frontier = ordered[:beam_width]
        if not frontier:
            break
    return patterns


def _generate_beam_patterns(
    types,
    demand,
    settings: PatternNestingSettings,
    patterns: dict[tuple, Pattern],
):
    gap = settings.placement_gap_mm
    n = len(types)
    cap = [
        min(quantity, settings.max_per_type_per_pattern)
        for quantity in demand
    ]
    beam_width = max(1, settings.beam_width)
    for size_index in range(len(settings.slab_sizes_mm)):
        nominal_w, nominal_h = settings.slab_sizes_mm[size_index]
        sw, sh = nominal_w + gap, nominal_h + gap
        global_states = [
            _BeamState(
                free=((0.0, 0.0, sw, sh),),
                counts=(0,) * n,
                placements=(),
                used_area_mm2=0.0,
            )
        ]
        for pattern in _beam_candidates(
            types,
            settings,
            cap,
            size_index,
            global_states,
            beam_width,
            settings.max_depth,
        ).values():
            key = (pattern.size_index, pattern.counts)
            old = patterns.get(key)
            if old is None or pattern.used_area_mm2 > old.used_area_mm2:
                patterns[key] = pattern

        for seed_index in range(n):
            placed = _place_one(
                [(0.0, 0.0, sw, sh)],
                types,
                seed_index,
                gap,
            )
            if placed is None:
                continue
            (x, y, width, height), _w, _h, rotated, free = placed
            counts = [0] * n
            counts[seed_index] = 1
            if counts[seed_index] > cap[seed_index]:
                continue
            seed_state = _BeamState(
                free=tuple(free),
                counts=tuple(counts),
                placements=(
                    (seed_index, x, y, width, height, rotated),
                ),
                used_area_mm2=types[seed_index].area_mm2,
            )
            key = (size_index, seed_state.counts)
            patterns[key] = Pattern(
                size_index=size_index,
                counts=seed_state.counts,
                placements=seed_state.placements,
                area_mm2=nominal_w * nominal_h,
                used_area_mm2=seed_state.used_area_mm2,
            )
            for pattern in _beam_candidates(
                types,
                settings,
                cap,
                size_index,
                [seed_state],
                max(12, beam_width // 2),
                max(1, settings.max_depth - 1),
            ).values():
                key = (pattern.size_index, pattern.counts)
                old = patterns.get(key)
                if old is None or pattern.used_area_mm2 > old.used_area_mm2:
                    patterns[key] = pattern


def _add_homogeneous_patterns(
    types,
    settings: PatternNestingSettings,
    patterns: dict[tuple, Pattern],
):
    gap = settings.placement_gap_mm
    n = len(types)
    for size_index, (nominal_w, nominal_h) in enumerate(
        settings.slab_sizes_mm
    ):
        sw, sh = nominal_w + gap, nominal_h + gap
        for type_index, piece in enumerate(types):
            oris = piece.orientations(gap)
            if not any(w <= sw + EPS and h <= sh + EPS for w, h, _ in oris):
                continue
            counts = [0] * n
            counts[type_index] = 1
            placed = _place_one(
                [(0.0, 0.0, sw, sh)],
                types,
                type_index,
                gap,
            )
            if placed is None:
                continue
            (x, y, width, height), _w, _h, rotated, _free = placed
            patterns[(size_index, tuple(counts))] = Pattern(
                size_index=size_index,
                counts=tuple(counts),
                placements=(
                    (type_index, x, y, width, height, rotated),
                ),
                area_mm2=nominal_w * nominal_h,
                used_area_mm2=piece.area_mm2,
            )
            best_grid = None
            for width, height, rotated in oris:
                cols = int(math.floor((sw + EPS) / width))
                rows = int(math.floor((sh + EPS) / height))
                count = cols * rows
                if count > 0 and (
                    best_grid is None or count > best_grid[0]
                ):
                    best_grid = (count, cols, rows, width, height, rotated)
            if best_grid:
                count, cols, rows, width, height, rotated = best_grid
                for copies in range(
                    1,
                    min(count, settings.max_per_type_per_pattern) + 1,
                ):
                    placements = []
                    for index in range(copies):
                        col = index % cols
                        row = index // cols
                        placements.append(
                            (
                                type_index,
                                col * width,
                                row * height,
                                width,
                                height,
                                rotated,
                            )
                        )
                    counts = [0] * n
                    counts[type_index] = copies
                    patterns[(size_index, tuple(counts))] = Pattern(
                        size_index=size_index,
                        counts=tuple(counts),
                        placements=tuple(placements),
                        area_mm2=nominal_w * nominal_h,
                        used_area_mm2=piece.area_mm2 * copies,
                    )


def pattern_passes_kerf_gate(
    pattern: Pattern,
    types: list[PieceType],
    settings: PatternNestingSettings,
) -> bool:
    nominal_w, nominal_h = settings.slab_sizes_mm[pattern.size_index]
    gap = settings.placement_gap_mm
    parts = []
    for next_id, (
        type_index,
        x,
        y,
        width,
        height,
        _rotated,
    ) in enumerate(pattern.placements, start=1):
        net_w = width - gap
        net_h = height - gap
        polygon = box(x, y, x + net_w, y + net_h)
        parts.append(
            Part(
                id=next_id,
                number=f"P-{next_id:05d}",
                polygon=polygon,
                outer_polygon=polygon,
                area=polygon.area,
            )
        )
    sheet = Sheet(
        index=1,
        width=nominal_w,
        height=nominal_h,
        thickness=0.0,
        parts=parts,
    )
    return not validate_kerf_material(
        [sheet],
        settings.kerf_mm,
        allowance_x_mm=settings.oversize_x_mm,
        allowance_y_mm=settings.oversize_y_mm,
    )


def generate_candidate_patterns(
    types: list[PieceType],
    demand: list[int],
    settings: PatternNestingSettings,
) -> list[Pattern]:
    patterns: dict[tuple, Pattern] = {}
    _generate_random_patterns(types, demand, settings, patterns)
    _generate_beam_patterns(types, demand, settings, patterns)
    _add_homogeneous_patterns(types, settings, patterns)
    return [
        pattern
        for pattern in patterns.values()
        if pattern_passes_kerf_gate(pattern, types, settings)
    ]


def solve_pattern_selection(
    patterns: list[Pattern],
    demand: list[int],
    settings: PatternNestingSettings,
):
    pattern_list = list(patterns)
    n_rows = len(demand)
    n_cols = len(pattern_list)
    matrix = highspy.HighsSparseMatrix()
    matrix.format_ = highspy.MatrixFormat.kColwise
    matrix.num_col_ = n_cols
    matrix.num_row_ = n_rows
    starts = [0]
    indices = []
    values = []
    for pattern in pattern_list:
        for row, count in enumerate(pattern.counts):
            if count:
                indices.append(row)
                values.append(float(count))
        starts.append(len(indices))
    matrix.start_ = np.asarray(starts, dtype=np.int32)
    matrix.index_ = np.asarray(indices, dtype=np.int32)
    matrix.value_ = np.asarray(values, dtype=float)

    problem = highspy.HighsLp()
    problem.num_col_ = n_cols
    problem.num_row_ = n_rows
    problem.col_cost_ = np.asarray(
        [pattern.area_mm2 / 1e6 + 1e-7 for pattern in pattern_list],
        dtype=float,
    )
    problem.col_lower_ = np.zeros(n_cols, dtype=float)
    problem.col_upper_ = np.full(n_cols, highspy.kHighsInf, dtype=float)
    demand_values = np.asarray(demand, dtype=float)
    problem.row_lower_ = demand_values
    problem.row_upper_ = np.full(n_rows, highspy.kHighsInf, dtype=float)
    problem.a_matrix_ = matrix
    problem.integrality_ = [highspy.HighsVarType.kInteger] * n_cols

    solver = highspy.Highs()
    solver.setOptionValue("output_flag", False)
    solver.setOptionValue("threads", int(settings.threads))
    solver.setOptionValue("random_seed", 0)
    solver.setOptionValue("mip_rel_gap", float(settings.mip_rel_gap))
    solver.setOptionValue("mip_max_nodes", int(settings.mip_max_nodes))
    status = solver.passModel(problem)
    if status != highspy.HighsStatus.kOk:
        raise RuntimeError("HiGHS passModel failed")
    solver.run()
    model_status = solver.getModelStatus()
    solution = solver.getSolution()
    selected = []
    for index, value in enumerate(solution.col_value):
        repeat = int(round(value))
        if repeat > 0:
            selected.append((pattern_list[index], repeat))
    return model_status, selected, float(solver.getObjectiveValue())


def optimize_rect_patterns(
    specs: list[dict[str, Any]],
    settings: PatternNestingSettings,
) -> dict[str, Any]:
    """Optimize one material's rectangular spec list.

    Each spec needs ``length_mm``, ``width_mm`` and ``quantity`` (or
    ``regular_quantity`` / ``irregular_quantity``).
    """
    types = []
    demand = []
    for spec in specs:
        quantity = spec.get("quantity")
        if quantity is None:
            quantity = int(spec.get("regular_quantity", 0)) + int(
                spec.get("irregular_quantity", 0)
            )
        quantity = int(quantity)
        if quantity <= 0:
            raise ValueError("每条规格数量必须大于 0")
        length = float(spec["length_mm"])
        width = float(spec["width_mm"])
        if length <= 0 or width <= 0:
            raise ValueError("规格尺寸必须大于 0")
        types.append(PieceType(length, width, quantity))
        demand.append(quantity)
    patterns = generate_candidate_patterns(types, demand, settings)
    if not patterns:
        raise RuntimeError("没有生成任何可行候选板型")
    status, selected, objective = solve_pattern_selection(
        patterns, demand, settings
    )
    selected = sorted(
        selected,
        key=lambda item: (
            item[0].size_index,
            -item[0].used_area_mm2,
            item[0].counts,
        ),
    )
    return {
        "solver_status": str(status),
        "objective_sheet_area_m2": round(objective, 6),
        "pattern_pool": len(patterns),
        "selected_patterns": [
            {
                "size_index": int(pattern.size_index),
                "repeat": int(repeat),
                "counts": [int(value) for value in pattern.counts],
                "placements": [
                    [
                        int(type_index),
                        float(x),
                        float(y),
                        float(width),
                        float(height),
                        bool(rotated),
                    ]
                    for (
                        type_index,
                        x,
                        y,
                        width,
                        height,
                        rotated,
                    ) in pattern.placements
                ],
            }
            for pattern, repeat in selected
        ],
    }
