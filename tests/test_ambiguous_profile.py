"""Regression tests for structured ambiguous_profile blocking."""

from __future__ import annotations

from pathlib import Path
import json
import zipfile

import ezdxf
import pytest

from src.drawing_profile import (
    AmbiguousProfileError,
    DrawingProfile,
    ambiguous_profile_candidates,
)
from src.mcp_server import MCPServer
from src.plugin_service import PluginJobService, StonebotProtocolError
from src.capability_gap_store import inspect_capability_gap_bundle
from src.spec_group_extraction import (
    ContainedSpecGroupConfig,
    extract_contained_spec_groups_from_doc,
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


def test_ambiguous_profile_candidates_detect_strong_near_tie_only():
    fingerprint = _fingerprint()
    alpha = _profile("alpha", fingerprint)
    beta = _profile("beta", fingerprint)

    error = ambiguous_profile_candidates(
        fingerprint,
        [(alpha, 120.0), (beta, 115.0)],
    )
    assert isinstance(error, AmbiguousProfileError)
    assert error.code == "ambiguous_profile"
    assert [item["profile"] for item in error.candidates] == [
        "alpha",
        "beta",
    ]

    assert ambiguous_profile_candidates(
        fingerprint,
        [(alpha, 120.0), (beta, 105.0)],
    ) is None

    no_fingerprint_a = _profile("a", {})
    no_fingerprint_b = _profile("b", {})
    assert ambiguous_profile_candidates(
        fingerprint,
        [(no_fingerprint_a, 100.0), (no_fingerprint_b, 100.0)],
    ) is None


def _write_small_dxf(path: Path) -> None:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (100, 0), (100, 100), (0, 100)],
        close=True,
    )
    doc.saveas(path)


def test_plugin_service_blocks_ambiguous_profile_before_creating_job(
    tmp_path, monkeypatch
):
    source = tmp_path / "ambiguous.dxf"
    _write_small_dxf(source)
    fingerprint = _fingerprint()
    alpha = _profile("alpha", fingerprint)
    beta = _profile("beta", fingerprint)
    monkeypatch.setattr(
        "src.plugin_service.analyze_drawing",
        lambda path: fingerprint,
    )
    monkeypatch.setattr(
        "src.plugin_service.load_profiles",
        lambda directory: [alpha, beta],
    )
    monkeypatch.setattr(
        "src.plugin_service.rank_profiles",
        lambda fp, profiles: [(alpha, 120.0), (beta, 115.0)],
    )
    service = PluginJobService(tmp_path / "data")

    with pytest.raises(StonebotProtocolError) as exc:
        service.analyze_drawing({"dxf_path": str(source)})

    assert exc.value.code == "ambiguous_profile"
    assert [item["profile"] for item in exc.value.details["candidates"]] == [
        "alpha",
        "beta",
    ]
    assert list(service.jobs_root.glob("*/manifest.json")) == []
    gap = exc.value.details["capability_gap"]
    assert gap["failure_code"] == "ambiguous_profile"
    assert gap["capability_kind"] == "profile"
    assert gap["input_digest"]
    assert exc.value.details["gap_id"] == gap["gap_id"]
    assert "stonebot_export_capability_gap" in exc.value.allowed_actions

    bundle = tmp_path / "ambiguous-repro.zip"
    exported = service.export_capability_gap(
        {
            "gap_id": gap["gap_id"],
            "destination": str(bundle),
        }
    )
    assert exported["ok"] is True
    assert inspect_capability_gap_bundle(bundle)["gap_id"] == gap["gap_id"]
    with zipfile.ZipFile(bundle) as archive:
        reproduction = json.loads(
            archive.read("reproduction.json").decode("utf-8")
        )
        bundle_names = archive.namelist()
    assert "gap.json" in bundle_names
    assert [item["name"] for item in reproduction["candidate_profiles"]] == [
        "alpha",
        "beta",
    ]


def test_mcp_returns_structured_ambiguous_profile_error(
    tmp_path, monkeypatch
):
    source = tmp_path / "ambiguous.dxf"
    _write_small_dxf(source)
    fingerprint = _fingerprint()
    alpha = _profile("alpha", fingerprint)
    beta = _profile("beta", fingerprint)
    monkeypatch.setattr(
        "src.plugin_service.analyze_drawing",
        lambda path: fingerprint,
    )
    monkeypatch.setattr(
        "src.plugin_service.load_profiles",
        lambda directory: [alpha, beta],
    )
    monkeypatch.setattr(
        "src.plugin_service.rank_profiles",
        lambda fp, profiles: [(alpha, 120.0), (beta, 115.0)],
    )
    service = PluginJobService(tmp_path / "data")
    server = MCPServer(service, tool_profile="full")

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "stonebot_analyze_drawing",
                "arguments": {"dxf_path": str(source)},
            },
        }
    )

    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == (
        "ambiguous_profile"
    )
    assert result["structuredContent"]["error"]["details"]["candidates"]
    assert result["structuredContent"]["error"]["details"]["capability_gap"][
        "failure_code"
    ] == "ambiguous_profile"


def test_riva_spec_group_strategy_does_not_require_handle_identity(tmp_path):
    """Guard the strategy contract against project-specific handle assumptions."""
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (2000, 0), (2000, 1000), (0, 1000)],
        close=True,
    )
    msp.add_lwpolyline(
        [(100, 500), (500, 500), (500, 800), (100, 800)],
        close=True,
    )
    msp.add_text(
        "BUH",
        dxfattribs={"insert": (100, 100)},
    )
    msp.add_text(
        "材料：ST-1",
        dxfattribs={"insert": (120, 100)},
    )
    result = extract_contained_spec_groups_from_doc(
        doc,
        drawing_id="d",
        revision_id="r",
        config=ContainedSpecGroupConfig(
            spec_code="BUH",
            materials=("ST-1",),
            min_geometry_per_group=1,
        ),
    )

    assert len(result.groups) == 1
    assert result.groups[0].material_code == "ST-1"
