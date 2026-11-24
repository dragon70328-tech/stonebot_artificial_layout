from __future__ import annotations

from pathlib import Path

from src.release_selftest import run_release_selftest, staged_release_selftest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_release_selftest_exercises_core_pipeline() -> None:
    result = run_release_selftest()

    assert result["ok"] is True
    assert "dxf_read" in result["checks"]
    assert "nesting_revision" in result["checks"]
    assert result["versions"]["algorithm"]


def test_staged_selftest_requires_release_module(tmp_path: Path) -> None:
    assert staged_release_selftest(tmp_path) is False


def test_staged_selftest_runs_from_staged_root() -> None:
    assert staged_release_selftest(PROJECT_ROOT) is True
