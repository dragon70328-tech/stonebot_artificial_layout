"""Tests for the strict CLI/audit profile resolution gate."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import ezdxf
import pytest

from src.drawing_profile import AmbiguousProfileError, DrawingProfile
from src.profile_resolution import (
    format_ambiguous_profile_error,
    resolve_drawing_profile,
)


def _fingerprint() -> dict:
    return {
        "layer_counts": {"0": 1},
        "entity_counts": {"LWPOLYLINE": 1},
        "linetype_counts": {"BYLAYER": 1},
        "has_hatch": False,
        "has_lwpolyline": True,
        "has_line": False,
        "has_circle": False,
        "dxf_version": "AC1027",
        "insunits": 4,
    }


def _profile(name: str, fingerprint: dict) -> DrawingProfile:
    return DrawingProfile(
        name=name,
        version="1.0.0",
        panel_layer="0",
        panel_layers=["0"],
        number_layers=["编号"],
        use_hatch=False,
        build_hierarchy=False,
        exclude_entity_types=[],
        exclude_linetypes=[],
        fingerprint=fingerprint,
    )


def test_strict_resolution_raises_structured_ambiguous_profile(
    monkeypatch,
):
    fingerprint = _fingerprint()
    alpha = _profile("alpha", fingerprint)
    beta = _profile("beta", fingerprint)
    monkeypatch.setattr(
        "src.profile_resolution.analyze_drawing",
        lambda path: fingerprint,
    )
    monkeypatch.setattr(
        "src.profile_resolution.load_profiles",
        lambda directory: [alpha, beta],
    )
    monkeypatch.setattr(
        "src.profile_resolution.load_cases",
        lambda directory: [],
    )
    monkeypatch.setattr(
        "src.profile_resolution.rank_profiles",
        lambda fp, profiles: [(alpha, 120.0), (beta, 115.0)],
    )

    with pytest.raises(AmbiguousProfileError) as exc:
        resolve_drawing_profile("dummy.dxf", use_case_library=False)

    assert exc.value.code == "ambiguous_profile"
    text = format_ambiguous_profile_error(exc.value)
    assert "ambiguous_profile" in text
    assert "alpha" in text and "beta" in text
    assert "--drawing-profile" in text


def test_validated_case_wins_before_ambiguity_check(monkeypatch):
    profile = _profile("validated", {})
    case = SimpleNamespace(case_id="case-1", profile_name="validated")
    monkeypatch.setattr(
        "src.profile_resolution.analyze_drawing",
        lambda path: _fingerprint(),
    )
    monkeypatch.setattr(
        "src.profile_resolution.load_profiles",
        lambda directory: [profile],
    )
    monkeypatch.setattr(
        "src.profile_resolution.load_cases",
        lambda directory: [case],
    )
    monkeypatch.setattr(
        "src.profile_resolution.match_case",
        lambda fp, cases, min_score: (case, 90.0),
    )
    monkeypatch.setattr(
        "src.profile_resolution.load_case_profile",
        lambda case, profiles: profile,
    )
    monkeypatch.setattr(
        "src.profile_resolution.rank_profiles",
        lambda fp, profiles: (_ for _ in ()).throw(
            AssertionError("validated case must skip ranking")
        ),
    )

    resolved = resolve_drawing_profile("dummy.dxf", use_case_library=True)

    assert resolved is profile


def test_audit_cli_exits_with_code_2_on_ambiguous_profile(
    tmp_path, monkeypatch, capsys
):
    import src.cli_audit as audit_cli

    source = tmp_path / "source.dxf"
    source.write_bytes(b"DXF")
    error = AmbiguousProfileError(
        [
            {
                "profile": "alpha",
                "score": 120.0,
                "fingerprint_similarity": 80.0,
            },
            {
                "profile": "beta",
                "score": 116.0,
                "fingerprint_similarity": 76.0,
            },
        ]
    )
    monkeypatch.setattr(
        audit_cli,
        "resolve_drawing_profile",
        lambda path: (_ for _ in ()).throw(error),
    )
    monkeypatch.setattr(
        audit_cli,
        "make_output_dir",
        lambda path: tmp_path,
    )

    with pytest.raises(SystemExit) as exit_info:
        audit_cli.run_audit(str(source))

    assert exit_info.value.code == 2
    output = capsys.readouterr().out
    assert "ambiguous_profile" in output
    assert "alpha" in output and "beta" in output


def test_main_cli_exits_with_code_2_on_ambiguous_profile(
    tmp_path, monkeypatch, capsys
):
    import main as app

    source = tmp_path / "source.dxf"
    doc = ezdxf.new("R2010")
    doc.saveas(source)
    error = AmbiguousProfileError(
        [
            {
                "profile": "alpha",
                "score": 120.0,
                "fingerprint_similarity": 80.0,
            },
            {
                "profile": "beta",
                "score": 116.0,
                "fingerprint_similarity": 76.0,
            },
        ]
    )
    monkeypatch.setattr(
        app,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["main.py", str(source), "1000", "800", "--no-confirm"],
    )

    with pytest.raises(SystemExit) as exit_info:
        app.main()

    assert exit_info.value.code == 2
    output = capsys.readouterr().out
    assert "ambiguous_profile" in output
    assert "--drawing-profile" in output
