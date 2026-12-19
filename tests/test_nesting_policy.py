"""Rule-driven V1/W1/L2 scoring contracts."""

from __future__ import annotations

import pytest
from shapely.geometry import box

from src.deepnest_engine import nest_parts_deepnest
from src.list_nesting import ListItem, nest_list_items
from src.models import NestingResult, Part, Sheet
from src.nesting import nest_parts
from src.nesting_policy import (
    build_layout_score,
    list_result_metrics,
    score_bridge_placements,
    score_deepnest_placements,
    score_list_result,
)
from src.rule_contracts import RuleVersion
from src.rule_registry import DEFAULT_RULE_REGISTRY


def _part(number: str, width: float, height: float) -> Part:
    poly = box(0.0, 0.0, width, height)
    return Part(
        id=abs(hash(number)) % 1_000_000,
        number=number,
        polygon=poly,
        outer_polygon=poly,
        area=poly.area,
    )


def _custom_rule(
    target: str,
    policy_id: str,
    *,
    reverse_objectives: bool = False,
) -> RuleVersion:
    payload = DEFAULT_RULE_REGISTRY.active().model_dump(mode="json")
    payload["version"] = f"test-{policy_id.lower()}"
    for policy in payload["strategy_policies"]:
        if target in policy["applies_to"]:
            policy["policy_id"] = policy_id
            if reverse_objectives:
                policy["objectives"] = list(
                    reversed(policy["objectives"])
                )
    return RuleVersion.model_validate(payload)


def test_v1_flattens_objectives_in_the_exact_rule_order():
    rule = DEFAULT_RULE_REGISTRY.active()
    policy = rule.strategy_policy_for("bridge")
    score = build_layout_score(
        policy,
        {
            "sheet_count": 2,
            "material_yield": 0.8,
            "non_through_cut_sheet_count": 1,
            "edge_and_through_cut_length": 100.0,
            "circular_saw_clearance": (-1.0, -2.0, -3.0, 80.0),
            "weakest_sheet_mergeability": -300.0,
            "compactness": -500.0,
        },
    )

    assert score.policy_id == "V1"
    assert score.key == (
        2,
        -0.8,
        1,
        -100.0,
        1.0,
        2.0,
        3.0,
        -80.0,
        300.0,
        500.0,
    )


def test_w1_order_prefers_pairing_before_mergeability_and_compactness():
    rule = DEFAULT_RULE_REGISTRY.active()
    policy = rule.strategy_policy_for("waterjet_laser")
    score = build_layout_score(
        policy,
        {
            "sheet_count": 2,
            "material_yield": 0.75,
            "shared_edge_pairing_benefit": 420.0,
            "weakest_sheet_mergeability": -100.0,
            "compactness": -900.0,
        },
    )

    assert score.policy_id == "W1"
    assert score.key == (2, -0.75, -420.0, 100.0, 900.0)


def test_l2_prefers_fewer_sheets_then_total_area_not_the_reverse():
    rule = DEFAULT_RULE_REGISTRY.active()
    policy = rule.strategy_policy_for("multi_size_list")
    score = build_layout_score(
        policy,
        {
            "sheet_count": 2,
            "total_sheet_area": 18000.0,
            "material_yield": 0.7,
            "small_sheet_preference": (-1, -1),
        },
    )

    assert score.policy_id == "L2"
    assert score.key == (2, 18000.0, -0.7, 1, 1)


def test_bridge_scorer_keeps_material_yield_and_saw_after_manufacturing():
    # Same one sheet and same parts.  The second layout has a greater printed
    # boundary + aligned-cut benefit; saw clearance is only consulted after it.
    placements = [
        type(
            "_P",
            (),
            {
                "part": _part("A", 100.0, 50.0),
                "poly": box(0.0, 0.0, 100.0, 50.0),
            },
        )()
    ]
    score = score_bridge_placements(
        [placements],
        sheet_width=200.0,
        sheet_height=100.0,
        saw_key=(2.0, 10.0, 3.0, -50.0),
    )

    assert score.policy_id == "V1"
    assert score.metrics["material_yield"] == 0.25
    assert score.metrics["circular_saw_clearance"] == (
        -2.0,
        -10.0,
        -3.0,
        50.0,
    )
    criteria = [
        item["criterion"]
        for item in (
            DEFAULT_RULE_REGISTRY.active()
            .strategy_policy_for("bridge")
            .model_dump(mode="json")["objectives"]
        )
    ]
    assert criteria.index("edge_and_through_cut_length") < criteria.index(
        "circular_saw_clearance"
    )


def test_deepnest_scorer_measures_real_shared_boundary_length():
    placements = [
        type(
            "_P",
            (),
            {
                "part": _part("A", 100.0, 50.0),
                "poly": box(0.0, 0.0, 100.0, 50.0),
            },
        )(),
        type(
            "_P",
            (),
            {
                "part": _part("B", 100.0, 50.0),
                "poly": box(100.0, 0.0, 200.0, 50.0),
            },
        )(),
    ]
    score = score_deepnest_placements(
        [placements],
        sheet_width=200.0,
        sheet_height=100.0,
        process_class="waterjet_laser",
    )

    assert score.policy_id == "W1"
    assert score.metrics["shared_edge_pairing_benefit"] == 50.0


def _result(sheet_sizes: list[tuple[float, float]]) -> NestingResult:
    sheets = []
    for index, (width, height) in enumerate(sheet_sizes, start=1):
        sheet = Sheet(
            index=index,
            width=width,
            height=height,
            thickness=20.0,
        )
        sheet.parts.append(_part(f"P{index}", 1.0, 1.0))
        sheets.append(sheet)
    return NestingResult(
        sheets=sheets,
        unit="metric",
        total_parts=len(sheets),
        total_sheets=len(sheets),
        total_part_area=sum(part.area for s in sheets for part in s.parts),
        total_sheet_area=sum(s.total_area for s in sheets),
    )


def test_l2_prefers_smaller_board_mix_when_count_and_area_are_equal():
    sizes = [(3.0, 3.0), (7.0, 1.0), (5.0, 1.0)]
    more_small = _result([(7.0, 1.0), (7.0, 1.0)])
    mixed = _result([(3.0, 3.0), (5.0, 1.0)])

    assert more_small.total_sheets == mixed.total_sheets == 2
    assert more_small.total_sheet_area == mixed.total_sheet_area == 14.0
    assert score_list_result(more_small, sizes).key < score_list_result(
        mixed,
        sizes,
    ).key
    metrics = list_result_metrics(more_small, sizes)
    assert metrics["small_sheet_preference"] == (0, -2, 0)


def test_changing_rule_objective_order_changes_the_computed_key():
    metrics = {
        "sheet_count": 2,
        "material_yield": 0.8,
        "non_through_cut_sheet_count": 1,
        "edge_and_through_cut_length": 100.0,
        "circular_saw_clearance": (-1.0, -2.0, -3.0, 80.0),
        "weakest_sheet_mergeability": -300.0,
        "compactness": -500.0,
    }
    default_policy = DEFAULT_RULE_REGISTRY.active().strategy_policy_for(
        "bridge"
    )
    custom_rule = _custom_rule(
        "bridge",
        "VX",
        reverse_objectives=True,
    )
    custom_policy = custom_rule.strategy_policy_for("bridge")

    default_key = build_layout_score(default_policy, metrics).key
    custom_key = build_layout_score(custom_policy, metrics).key

    assert default_key[0] == 2
    assert custom_key[0] == 500.0
    assert custom_key != default_key


def test_missing_required_metric_fails_closed():
    policy = DEFAULT_RULE_REGISTRY.active().strategy_policy_for("bridge")

    with pytest.raises(ValueError, match="material_yield"):
        build_layout_score(
            policy,
            {
                "sheet_count": 1,
                "non_through_cut_sheet_count": 0,
                "edge_and_through_cut_length": 10.0,
                "weakest_sheet_mergeability": -10.0,
                "compactness": -10.0,
            },
        )


def test_all_three_engines_accept_the_task_rule_version():
    bridge_stats: dict = {}
    bridge_rule = _custom_rule("bridge", "VX")
    bridge_parts = [
        _part("A", 400.0, 300.0),
        _part("B", 400.0, 300.0),
    ]
    bridge_result = nest_parts(
        bridge_parts,
        1000.0,
        800.0,
        20.0,
        improve_budget=0,
        beam=False,
        rect_fast=False,
        compress=False,
        stats=bridge_stats,
        rule=bridge_rule,
    )
    assert bridge_result.total_parts == 2
    assert bridge_stats["strategy_policy_id"] == "VX"

    deepnest_stats: dict = {}
    deepnest_rule = _custom_rule("waterjet_laser", "WX")
    deepnest_result = nest_parts_deepnest(
        [_part("C", 400.0, 300.0)],
        1000.0,
        800.0,
        20.0,
        rotations=(0, 90, 180, 270),
        stats=deepnest_stats,
        rule=deepnest_rule,
        process_class="waterjet_laser",
    )
    assert deepnest_result.total_parts == 1
    assert deepnest_stats["strategy_policy_id"] == "WX"

    list_stats: dict = {}
    list_rule = _custom_rule("multi_size_list", "LX")
    results = nest_list_items(
        [ListItem("A", 400.0, 300.0, 1, "m")],
        sheet_width_mm=1000.0,
        sheet_height_mm=800.0,
        rule=list_rule,
        stats=list_stats,
    )
    assert len(results) == 1
    assert results[0][2].total_parts == 1
    assert list_stats["strategy_policy_id"] == "LX"
