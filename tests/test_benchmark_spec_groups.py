"""Benchmark coverage for the contained spec-group extraction strategy."""

from __future__ import annotations

import importlib.util
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_benchmark():
    spec = importlib.util.spec_from_file_location(
        "benchmark_spec_groups",
        PROJECT_ROOT / "scripts" / "benchmark.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_synthetic_spec_group_case_passes_and_is_deterministic(tmp_path):
    module = _load_benchmark()
    cases = [
        case
        for case in module.build_synthetic_cases(tmp_path)
        if case["kind"] == "spec_group"
    ]
    assert len(cases) == 1
    case = cases[0]

    result = module.run_spec_group_case(case, case["path"])

    assert result["passed"] is True
    assert result["actual"] == case["expected"]
    assert result["deterministic"] is True
    assert result["digest"]
    assert result["mismatches"] == {}


def test_benchmark_cli_runs_synthetic_spec_group_case():
    module = _load_benchmark()

    code = module.main(["--names", "synthetic_contained_spec_groups"])

    assert code == 0


def test_registry_contains_private_riva_spec_group_cases():
    module = _load_benchmark()
    cases = {case["name"]: case for case in module.load_registry()}

    lh = cases["riva_lh_buh_spec_groups"]
    buh = cases["riva_buh_spec_groups"]
    assert lh["kind"] == "spec_group"
    assert lh["expected"] == {
        "groups": 51,
        "panel_geometries": 153,
        "material_counts": {"ST-1": 17, "ST-2": 34},
        "issue_count": 0,
    }
    assert buh["kind"] == "spec_group"
    assert buh["expected"] == {
        "groups": 1107,
        "panel_geometries": 3113,
        "material_counts": {"ST-1": 369, "ST-2": 738},
        "issue_count": 0,
    }
    assert "tests/" not in lh["input"]
    assert "tests/" not in buh["input"]


def test_missing_private_spec_group_fixture_is_skipped(
    tmp_path, monkeypatch, capsys
):
    module = _load_benchmark()
    monkeypatch.setattr(
        module,
        "load_registry",
        lambda: [
            {
                "name": "missing_spec_group_fixture",
                "kind": "spec_group",
                "input": str(tmp_path / "does_not_exist.dxf"),
                "spec_code": "BUH",
                "materials": ["ST-1"],
                "expected": {"groups": 1},
                "slow": True,
                "notes": "missing fixture test",
            }
        ],
    )

    code = module.main(
        ["--include-slow", "--names", "missing_spec_group_fixture"]
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "SKIP" in output
