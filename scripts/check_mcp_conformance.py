"""Run the same business scenario through multiple MCP tool profiles/transports."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import ezdxf
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import http_api  # noqa: E402
from src.agent_contract import TOOL_PROFILES  # noqa: E402
from src.mcp_server import MCPServer  # noqa: E402
from src.plugin_service import PluginJobService  # noqa: E402


def _make_dxf(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = ezdxf.new("R2010")
    doc.layers.add("PANEL")
    doc.layers.add("NUM")
    model = doc.modelspace()
    for x, number in ((0.0, "P-1"), (500.0, "P-2")):
        model.add_lwpolyline(
            [
                (x, 0),
                (x + 400, 0),
                (x + 400, 300),
                (x, 300),
            ],
            close=True,
            dxfattribs={"layer": "PANEL"},
        )
        label = model.add_text(number, dxfattribs={"layer": "NUM"})
        label.set_placement((x + 200, 150))
    doc.saveas(path)


def _structured(response: dict[str, Any] | None) -> dict[str, Any]:
    if not response or "result" not in response:
        raise RuntimeError(f"invalid MCP response: {response}")
    result = response["result"]
    if result.get("isError"):
        raise RuntimeError(
            f"MCP tool failed: {result.get('structuredContent')}"
        )
    payload = result.get("structuredContent")
    if not isinstance(payload, dict):
        raise RuntimeError("MCP response has no structured content")
    return payload


def _business_signature(
    analyzed: dict[str, Any],
    nested: dict[str, Any],
    validated: dict[str, Any],
    completed: dict[str, Any],
) -> dict[str, Any]:
    counts = analyzed["summary"]["counts"]
    nesting = nested["summary"].get("nesting") or {}
    return {
        "stages": [
            analyzed["stage"],
            nested["stage"],
            validated["stage"],
            completed["stage"],
        ],
        "parts": counts["parts"],
        "holes": counts["holes"],
        "numbered_parts": counts["numbered_parts"],
        "total_parts": nesting.get("total_parts"),
        "total_sheets": nesting.get("total_sheets"),
        "yield_rate": round(float(nesting.get("yield_rate") or 0), 6),
        "validation_errors": list(validated.get("validation_errors") or []),
        "artifact_keys": sorted((completed.get("artifacts") or {}).keys()),
    }


def _gate(
    call,
    request_id: int,
    job_id: str,
    gate: str | None,
    output_directory: str | None = None,
    *,
    include_material_summary: bool | None = None,
) -> dict[str, Any]:
    arguments = {
        "job_id": job_id,
        "decision": "confirm",
    }
    if gate is not None:
        arguments["gate"] = gate
    if output_directory is not None:
        arguments["output_directory"] = output_directory
    if include_material_summary is not None:
        arguments["include_material_summary"] = include_material_summary
    return _structured(
        call(
            request_id,
            "stonebot_advance_until_gate",
            arguments,
        )
    )


def _run_direct(profile: str, root: Path) -> dict[str, Any]:
    source = root / "source.dxf"
    _make_dxf(source)
    service = PluginJobService(root / "jobs")
    server = MCPServer(service, tool_profile=profile)
    next_id = 1

    def call(request_id: int, name: str, arguments: dict[str, Any]):
        return server.handle(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )

    nesting = {
        "width_mm": 1000,
        "height_mm": 800,
        "thickness_mm": 20,
        "process": "bridge",
        "kerf_mm": 3,
        "rotation_degrees": [0, 90, 180, 270],
        "free_rotation": False,
        "oversize_width_mm": 0,
        "oversize_height_mm": 0,
        "usable_includes_oversize": False,
        "circular_saw_enabled": False,
        "profile": "min_sheets",
        "quick": True,
        "budget": 0,
    }
    guided = profile == "workflow"
    if guided:
        analyzed = _structured(
            call(
                next_id,
                "stonebot_start_job",
                {
                    "dxf_path": str(source),
                    "project_id": "conformance",
                    "nesting": nesting,
                },
            )
        )
        job_id = analyzed["job_id"]
        nested = _gate(call, next_id + 1, job_id, None)
        validated = _gate(call, next_id + 2, job_id, None)
    else:
        analyzed = _structured(
            call(
                next_id,
                "stonebot_analyze_drawing",
                {"dxf_path": str(source), "project_id": "conformance"},
            )
        )
        job_id = analyzed["job_id"]
        _structured(
            call(
                next_id + 1,
                "stonebot_configure_nesting",
                {"job_id": job_id, **nesting},
            )
        )
        nested = _gate(call, next_id + 2, job_id, "drawing")
        validated = _gate(call, next_id + 3, job_id, "nesting")
    delivery = root / "delivery"
    delivery.mkdir(parents=True)
    completed = _gate(
        call,
        next_id + 4,
        job_id,
        "final",
        str(delivery),
        include_material_summary=True,
    )
    return _business_signature(analyzed, nested, validated, completed)


def _run_remote(root: Path) -> dict[str, Any]:
    source = root / "source.dxf"
    _make_dxf(source)
    old_manager = http_api.manager
    old_keys = os.environ.get("STONEBOT_TENANT_API_KEYS")
    http_api.manager = http_api.JobManager(root / "api")
    os.environ["STONEBOT_TENANT_API_KEYS"] = json.dumps(
        {"conformance": "conformance-key"}
    )
    headers = {
        "X-API-Key": "conformance-key",
        "X-Tenant-ID": "conformance",
        "X-StoneBot-Tool-Profile": "minimal",
    }
    try:
        with TestClient(http_api.app) as client:
            (
                http_api._remote_tenant_root("conformance")
                / "mcp_outputs"
                / "delivery"
            ).mkdir(parents=True, exist_ok=True)
            uploaded = client.post(
                "/mcp/inputs/source.dxf",
                headers=headers,
                content=source.read_bytes(),
            )
            uploaded.raise_for_status()
            dxf_uri = uploaded.json()["file_uri"]
            initialized = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                },
            )
            initialized.raise_for_status()
            session_id = initialized.headers["Mcp-Session-Id"]

            def call(request_id: int, name: str, arguments: dict[str, Any]):
                response = client.post(
                    "/mcp",
                    headers={**headers, "Mcp-Session-Id": session_id},
                    json={
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": name,
                            "arguments": arguments,
                        },
                    },
                )
                response.raise_for_status()
                return response.json()

            analyzed = _structured(
                call(
                    2,
                    "stonebot_start_job",
                    {
                        "dxf_path": dxf_uri,
                        "project_id": "conformance",
                        "nesting": {
                            "width_mm": 1000,
                            "height_mm": 800,
                            "thickness_mm": 20,
                            "process": "bridge",
                            "kerf_mm": 3,
                            "rotation_degrees": [0, 90, 180, 270],
                            "free_rotation": False,
                            "oversize_width_mm": 0,
                            "oversize_height_mm": 0,
                            "usable_includes_oversize": False,
                            "circular_saw_enabled": False,
                            "profile": "min_sheets",
                            "quick": True,
                            "budget": 0,
                        },
                    },
                )
            )
            job_id = analyzed["job_id"]
            nested = _gate(call, 3, job_id, None)
            validated = _gate(call, 4, job_id, None)
            completed = _gate(
                call,
                5,
                job_id,
                None,
                "delivery",
                include_material_summary=True,
            )
            return _business_signature(
                analyzed,
                nested,
                validated,
                completed,
            )
    finally:
        http_api.manager.shutdown()
        http_api.manager = old_manager
        if old_keys is None:
            os.environ.pop("STONEBOT_TENANT_API_KEYS", None)
        else:
            os.environ["STONEBOT_TENANT_API_KEYS"] = old_keys


def _check_codex_launcher(root: Path) -> dict[str, Any]:
    launcher = (
        PROJECT_ROOT
        / "integrations"
        / "codex_plugin"
        / "scripts"
        / "launch_mcp.py"
    )
    environment = os.environ.copy()
    environment["STONEBOT_MCP_DATA_ROOT"] = str(root / "codex-launcher")
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        },
    ]
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(launcher),
            "--tool-profile",
            "minimal",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        input="".join(
            json.dumps(item, ensure_ascii=False) + "\n"
            for item in requests
        ),
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    responses = [
        json.loads(line)
        for line in completed.stdout.splitlines()
        if line.strip()
    ]
    names = (
        {
            tool["name"]
            for tool in responses[-1]["result"]["tools"]
        }
        if len(responses) >= 2
        else set()
    )
    return {
        "returncode": completed.returncode,
        "tool_profile": "minimal",
        "tools_match": names == set(TOOL_PROFILES["minimal"]),
        "ok": completed.returncode == 0
        and names == set(TOOL_PROFILES["minimal"]),
    }


def _check_dsh_adapter() -> dict[str, Any]:
    adapter_root = PROJECT_ROOT / "integrations" / "deepseek_harness"
    adapter_path = adapter_root / "adapter.json"
    adapter = json.loads(adapter_path.read_text(encoding="utf-8"))
    plugin_root = adapter_root / "dsh_plugin"
    plugin_manifest = json.loads(
        (plugin_root / "package.json").read_text(encoding="utf-8")
    )
    plugin_source = (plugin_root / "lib" / "preset.js").read_text(
        encoding="utf-8"
    )
    has_client = (
        plugin_manifest.get("dsh", {})
        .get("client", {})
        .get("platform")
        == "web"
        and (plugin_root / "client" / "client.js").is_file()
    )
    plugin_patch = (plugin_root / "cordis.patch.yml").read_text(
        encoding="utf-8"
    )
    prompt_path = plugin_root / "prompts" / "stonebot.md"
    prompt = prompt_path.read_text(encoding="utf-8")
    command = list(adapter.get("command") or [])
    ok = (
        adapter.get("transport") == "mcp_stdio"
        and adapter.get("requested_tool_profile") == "workflow"
        and adapter.get("version") == plugin_manifest.get("version")
        and "src.mcp_server" in command
        and "workflow" in command
        and adapter.get("fallback", {}).get("gate_tool")
        == "stonebot_advance_until_gate"
        and prompt_path.is_file()
        and "用户不需要知道 MCP" in prompt
        and "按桥切机排" in prompt
        and "stonebot_start_job" in prompt
        and "stonebot_extract_spec_groups" in prompt
        and "systemPrompt.section" in plugin_source
        and "stonebot-artificial-layout" in plugin_patch
        and "preset-stonebot" in plugin_patch
        and "stonebot-prompt" in plugin_patch
        and "mcp-stonebot" in plugin_patch
        and "--host-name" in plugin_patch
        and "deepseek_harness" in plugin_patch
        and "default: stonebot" not in plugin_patch
        and "workflow" in plugin_patch
        and has_client
        and adapter.get("acceptance", {}).get("host_ui_verified") is True
    )
    return {
        "ok": ok,
        "version": adapter.get("version"),
        "tool_profile": adapter.get("requested_tool_profile"),
        "automatic_system_prompt": "systemPrompt.section" in plugin_source,
        "natural_language_prompt": prompt_path.is_file(),
        "client_sidebar_entry": has_client,
        "host_ui_verified": adapter.get("acceptance", {}).get(
            "host_ui_verified"
        ),
    }


def _launch_host_adapter(
    root: Path,
    host_name: str,
    tool_profile: str,
) -> dict[str, Any]:
    launcher = PROJECT_ROOT / "integrations" / "host_launcher.py"
    environment = os.environ.copy()
    environment["STONEBOT_MCP_DATA_ROOT"] = str(root / f"{host_name}-launcher")
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        },
    ]
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(launcher),
            "--tool-profile",
            tool_profile,
            "--host-name",
            host_name,
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        input="".join(
            json.dumps(item, ensure_ascii=False) + "\n"
            for item in requests
        ),
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    responses = [
        json.loads(line)
        for line in completed.stdout.splitlines()
        if line.strip()
    ]
    names = (
        {
            tool["name"]
            for tool in responses[-1]["result"]["tools"]
        }
        if len(responses) >= 2
        else set()
    )
    return {
        "returncode": completed.returncode,
        "tool_profile": tool_profile,
        "tools_match": names == set(TOOL_PROFILES[tool_profile]),
        "ok": completed.returncode == 0
        and names == set(TOOL_PROFILES[tool_profile]),
    }


def _check_stdio_host_adapter(
    root: Path,
    directory: str,
    expected_host_name: str,
) -> dict[str, Any]:
    adapter_root = PROJECT_ROOT / "integrations" / directory
    adapter = json.loads(
        (adapter_root / "adapter.json").read_text(encoding="utf-8")
    )
    config_name = adapter.get("config_file")
    config = json.loads(
        (adapter_root / str(config_name)).read_text(encoding="utf-8")
    )
    if "mcpServers" in config:
        config = config["mcpServers"]["stonebot"]
    command = [str(item) for item in config.get("command") or []]
    command = [command[0], *(config.get("args") or [])] if command else []
    expected_profile = adapter.get("requested_tool_profile")
    declaration_ok = (
        adapter.get("transport") == "mcp_stdio"
        and expected_profile in TOOL_PROFILES
        and adapter.get("server_module") == "src.mcp_server"
        and adapter.get("host_name") == expected_host_name
        and "integrations/host_launcher.py" in command
        and expected_profile in command
        and expected_host_name in command
        and config.get("transport", "stdio") == "stdio"
    )
    launcher = _launch_host_adapter(
        root,
        expected_host_name,
        str(expected_profile),
    )
    return {
        "ok": declaration_ok and launcher["ok"],
        "version": adapter.get("version"),
        "tool_profile": expected_profile,
        "declaration_ok": declaration_ok,
        "launcher_ok": launcher["ok"],
        "host_ui_verified": adapter.get("acceptance", {}).get(
            "host_ui_verified"
        ),
    }


def run_conformance() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(
        prefix="stonebot_mcp_conformance_"
    ) as temporary:
        root = Path(temporary)
        cases = {
            "codex_full": _run_direct("full", root / "codex"),
            "compact": _run_direct("compact", root / "compact"),
            "dsh_workflow": _run_direct("workflow", root / "dsh"),
            "remote_minimal": _run_remote(root / "remote"),
        }
        host_adapters = {
            "codex_launcher_minimal": _check_codex_launcher(root),
            "dsh_adapter_workflow": _check_dsh_adapter(),
            "claude_code_config_compact": _check_stdio_host_adapter(
                root,
                "claude_code",
                "claude_code",
            ),
            "kimi_code_config_compact": _check_stdio_host_adapter(
                root,
                "kimi_code",
                "kimi_code",
            ),
        }
    reference = cases["codex_full"]
    mismatches = {
        name: {
            "reference": reference,
            "actual": signature,
        }
        for name, signature in cases.items()
        if name != "codex_full" and signature != reference
    }
    return {
        "ok": not mismatches
        and all(
            item.get("ok")
            for item in host_adapters.values()
        ),
        "cases": cases,
        "mismatches": mismatches,
        "host_adapters": host_adapters,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check MCP business-result conformance across tool profiles.",
    )
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    payload = run_conformance()
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
