"""End-to-end tests for the spec-group preview/confirm MCP tool."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import ezdxf
import pytest

from src.mcp_server import MCPServer
from src.plugin_service import PluginJobService, StonebotProtocolError


def _build_spec_group_dxf(path: Path) -> str:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (3000, 0), (3000, 2000), (0, 2000)],
        close=True,
    )
    msp.add_lwpolyline(
        [(100, 500), (500, 500), (500, 800), (100, 800)],
        close=True,
    )
    msp.add_lwpolyline(
        [(600, 500), (1000, 500), (1000, 800), (600, 800)],
        close=True,
    )
    msp.add_text(
        "LH+BUH",
        height=20,
        dxfattribs={"insert": (100, 100)},
    )
    msp.add_text(
        "材料：ST-1",
        height=20,
        dxfattribs={"insert": (120, 100)},
    )
    msp.add_text(
        "详图说明",
        height=15,
        dxfattribs={"insert": (300, 1200)},
    )
    doc.saveas(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _preview_args(source: Path) -> dict:
    return {
        "dxf_path": str(source),
        "strategy": "contained_spec_groups",
        "spec_code": "LH+BUH",
        "materials": ["ST-1"],
        "min_geometry_per_group": 2,
        "max_geometry_per_group": 3,
        "preview_only": True,
    }


def test_spec_group_preview_requires_user_confirmation_before_write(tmp_path):
    source = tmp_path / "riva_like.dxf"
    _build_spec_group_dxf(source)
    service = PluginJobService(tmp_path / "data")

    preview = service.extract_spec_groups(_preview_args(source))

    assert preview["ok"] is True
    assert preview["preview_only"] is True
    assert preview["approval_required"] is True
    assert preview["summary"]["groups"] == 1
    assert preview["summary"]["panel_geometries"] == 2
    assert preview["summary"]["material_counts"] == {"ST-1": 1}
    assert preview["preview_digest"]

    with pytest.raises(StonebotProtocolError) as missing:
        service.extract_spec_groups(
            {
                **_preview_args(source),
                "preview_only": False,
                "output_path": str(tmp_path / "out.dxf"),
            }
        )
    assert missing.value.code == "PREVIEW_CONFIRMATION_REQUIRED"

    with pytest.raises(StonebotProtocolError) as mismatch:
        service.extract_spec_groups(
            {
                **_preview_args(source),
                "preview_only": False,
                "confirmed_preview_digest": "wrong",
                "output_path": str(tmp_path / "out.dxf"),
            }
        )
    assert mismatch.value.code == "PREVIEW_DIGEST_MISMATCH"


def test_spec_group_confirmed_write_reads_back_and_preserves_source(tmp_path):
    source = tmp_path / "riva_like.dxf"
    source_digest = _build_spec_group_dxf(source)
    output = tmp_path / "selected" / "riva_spec_groups.dxf"
    report_path = tmp_path / "selected" / "riva_spec_groups_readback.json"
    service = PluginJobService(tmp_path / "data")

    preview = service.extract_spec_groups(_preview_args(source))
    result = service.extract_spec_groups(
        {
            **_preview_args(source),
            "preview_only": False,
            "confirmed_preview_digest": preview["preview_digest"],
            "output_path": str(output),
            "report_path": str(report_path),
        }
    )

    assert result["ok"] is True
    assert result["preview_only"] is False
    assert result["readback_verified"] is True
    assert result["groups"] == 1
    assert result["panel_geometries"] == 2
    assert result["dxf_version"] == "AC1027"
    assert result["units"] == 4
    assert output.is_file()
    assert result["report_path"] == str(report_path.resolve())
    assert result["report_sha256"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_digest
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["preview_digest"] == preview["preview_digest"]
    assert report["readback"]["readback_verified"] is True
    assert report["approval"] == {
        "preview_shown": True,
        "confirmed": True,
    }

    readback = ezdxf.readfile(str(output), encoding="utf-8")
    entities = list(readback.modelspace())
    layers = {entity.dxf.layer for entity in entities}
    assert {"OUTER", "SPEC_CODE", "MATERIALS", "TEXT"} <= layers
    assert readback.dxfversion == "AC1027"
    assert readback.header.get("$DWGCODEPAGE") == "ANSI_1252"
    assert readback.header.get("$INSUNITS") == 4
    assert len(list(readback.modelspace().query("LWPOLYLINE"))) == 2

    with pytest.raises(StonebotProtocolError) as exists:
        service.extract_spec_groups(
            {
                **_preview_args(source),
                "preview_only": False,
                "confirmed_preview_digest": preview["preview_digest"],
                "output_path": str(output),
            }
        )
    assert exists.value.code == "OUTPUT_FILE_EXISTS"


def test_spec_group_tool_is_exposed_and_dispatched_over_mcp(tmp_path):
    source = tmp_path / "riva_like.dxf"
    _build_spec_group_dxf(source)
    service = PluginJobService(tmp_path / "data")
    server = MCPServer(service, tool_profile="full")

    listed = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    )
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert "stonebot_extract_spec_groups" in names

    called = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "stonebot_extract_spec_groups",
                "arguments": _preview_args(source),
            },
        }
    )
    payload = called["result"]["structuredContent"]
    assert called["result"]["isError"] is False
    assert payload["ok"] is True
    assert payload["summary"]["groups"] == 1
    assert payload["preview_digest"]


def test_spec_group_unsupported_strategy_is_structured_error(tmp_path):
    source = tmp_path / "riva_like.dxf"
    _build_spec_group_dxf(source)
    service = PluginJobService(tmp_path / "data")

    with pytest.raises(StonebotProtocolError) as exc:
        service.extract_spec_groups(
            {**_preview_args(source), "strategy": "unknown_strategy"}
        )
    assert exc.value.code == "UNSUPPORTED_STRATEGY"


def test_spec_group_tool_is_in_full_and_compact_not_minimal(tmp_path):
    service = PluginJobService(tmp_path / "data")

    for profile, expected in (
        ("full", True),
        ("compact", True),
        ("minimal", False),
    ):
        server = MCPServer(service, tool_profile=profile)
        listed = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {},
            }
        )
        names = {
            tool["name"] for tool in listed["result"]["tools"]
        }
        assert ("stonebot_extract_spec_groups" in names) is expected
