from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from src.agent_contract import (
    TOOL_PROFILES,
    agent_contract,
    tool_contract_digest,
    tool_definitions_for_profile,
)
from src.mcp_server import MCPServer, serve_stdio
from src.ordered_pair_nesting import OrderedPairingParameters
from src.plugin_protocol import TOOL_DEFINITIONS


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FakeService:
    def analyze_drawing(self, args):
        return {
            "ok": True,
            "job_id": "job-1",
            "stage": "audited",
            "dxf_path": args["dxf_path"],
        }

    def start_job(self, args):
        return {
            "ok": True,
            "job_id": "job-guided",
            "workflow": "audit_nest",
            "stage": "audited",
            "current_gate": "drawing",
            "next_action": "stonebot_advance_until_gate",
        }

    def generate_numbered_dxf(self, args):
        return {
            "ok": True,
            "job_id": "job-numbered",
            "workflow": "numbered_dxf",
            "delivery_status": "saved",
            "saved": True,
            "artifact": "C:/delivery/source_numbered_原位.dxf",
        }

    def list_jobs(self, args):
        return {"ok": True, "total": 1, "jobs": [{"job_id": "job-1"}]}

    def job_status(self, args):
        return {
            "ok": True,
            "job_id": args["job_id"],
            "stage": "audited",
            "next_actions": ["stonebot_confirm_drawing"],
        }

    def license_status(self, args):
        return {
            "ok": True,
            "enforced": True,
            "license": {
                "state": "active",
                "valid": True,
                "production_allowed": True,
            },
        }

    def get_agent_contract(self, args):
        return {"ok": True, **agent_contract(args.get("profile", "full"))}

    def generate_textured_drawing(self, args):
        return {
            "ok": True,
            "job_id": args["job_id"],
            "stage": "completed",
            "texture_package": {
                "output_directory": args["output_directory"],
                "texture_count": 1,
            },
        }

    def export_task_capsule(self, args):
        return {
            "ok": True,
            "job_id": args["job_id"],
            "capsule_path": args["destination"],
            "stage": "audited",
        }

    def export_capability_gap(self, args):
        return {
            "ok": True,
            "gap_id": args["gap_id"],
            "bundle_path": args["destination"],
            "file_count": 3,
        }

    def __getattr__(self, name):
        def unexpected(_args):
            raise AssertionError(f"unexpected tool: {name}")

        return unexpected


def test_mcp_initialize_and_tool_discovery():
    server = MCPServer(FakeService())

    initialized = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    listed = server.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )

    assert initialized["result"]["protocolVersion"] == "2025-06-18"
    assert initialized["result"]["capabilities"]["tools"]
    assert initialized["result"]["_meta"]["stonebot/toolProfile"] == "full"
    assert initialized["result"]["_meta"]["stonebot/contractDigest"]
    assert {
        tool["name"] for tool in listed["result"]["tools"]
    } == {tool["name"] for tool in TOOL_DEFINITIONS}


def test_dsh_plugin_exposes_localized_product_name():
    plugin_root = (
        PROJECT_ROOT
        / "integrations"
        / "deepseek_harness"
        / "dsh_plugin"
    )
    manifest = json.loads(
        (plugin_root / "package.json").read_text(encoding="utf-8")
    )

    assert manifest["version"] == "0.5.0"
    assert manifest["icon"] == "assets/stonebot_icon.png"
    assert manifest["exports"]["./client"] == "./client/client.js"
    assert manifest["exports"]["./preset"] == "./lib/preset.js"
    assert manifest["dsh"]["client"]["platform"] == "web"
    assert "locale" in manifest["files"]
    assert "prompts" in manifest["files"]
    assert "systemPrompt" in (
        plugin_root / "lib" / "preset.js"
    ).read_text(encoding="utf-8")
    patch = (plugin_root / "cordis.patch.yml").read_text(
        encoding="utf-8"
    )
    assert "stonebot-artificial-layout" in patch
    assert "preset-stonebot" in patch
    assert "stonebot-prompt" in patch
    assert "workflow" in patch
    assert "default: stonebot" not in patch
    assert "tool-pwsh" not in patch
    assert "tool-fs" not in patch
    prompt = (
        plugin_root / "prompts" / "stonebot.md"
    ).read_text(encoding="utf-8")
    assert "用户不需要知道 MCP" in prompt
    assert "按桥切机排" in prompt
    for language in ("en", "zh"):
        locale = json.loads(
            (plugin_root / "locale" / f"{language}.json").read_text(
                encoding="utf-8"
            )
        )
        assert (
            locale["meta"]["title"]
            == "stonebot_artificial_layout"
        )
        assert locale["meta"]["detail"] == "docs/DETAIL.md"


def test_dsh_local_plugin_keeps_prompt_and_isolated_launcher(tmp_path):
    output = tmp_path / "stonebot-dsh"
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(
                PROJECT_ROOT
                / "integrations"
                / "deepseek_harness"
                / "make_local_plugin.py"
            ),
            "--python",
            sys.executable,
            "--output",
            str(output),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    patch = (output / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "stonebot-artificial-layout" in patch
    assert "preset-stonebot" in patch
    assert "stonebot-prompt" in patch
    assert "host_launcher.py" in patch
    assert "--host-name" in patch
    assert "deepseek_harness" in patch
    assert "default: stonebot" not in patch
    client = (output / "client" / "client.js").read_text(encoding="utf-8")
    assert "__STONEBOT_" not in client
    assert PROJECT_ROOT.as_posix() in client
    assert "data:image/png;base64," in client
    assert (output / "assets" / "stonebot_icon.png").is_file()
    manifest = json.loads(
        (output / "package.json").read_text(encoding="utf-8")
    )
    assert manifest["version"] == "0.5.0"
    assert (output / "prompts" / "stonebot.md").is_file()


def test_mcp_tool_call_returns_text_and_structured_content():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "stonebot_analyze_drawing",
                "arguments": {"dxf_path": "demo.dxf"},
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["stage"] == "audited"
    assert json.loads(result["content"][0]["text"]) == (
        result["structuredContent"]
    )


def test_mcp_dispatches_guided_start_job():
    server = MCPServer(FakeService(), tool_profile="workflow")
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 35,
            "method": "tools/call",
            "params": {
                "name": "stonebot_start_job",
                "arguments": {
                    "dxf_path": "demo.dxf",
                    "nesting": {
                        "width_mm": 3200,
                        "height_mm": 1600,
                        "process": "bridge",
                        "kerf_mm": 5,
                    },
                },
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["current_gate"] == "drawing"


def test_mcp_dispatches_numbered_dxf_only_without_nesting_parameters():
    server = MCPServer(FakeService(), tool_profile="workflow")
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 37,
            "method": "tools/call",
            "params": {
                "name": "stonebot_generate_numbered_dxf",
                "arguments": {"dxf_path": "demo.dxf"},
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["workflow"] == "numbered_dxf"
    assert result["structuredContent"]["saved"] is True



def test_mcp_dispatches_artificial_stone_texture_tool():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 31,
            "method": "tools/call",
            "params": {
                "name": "stonebot_generate_textured_drawing",
                "arguments": {
                    "job_id": "job-1",
                    "pattern_manifest_path": "patterns.json",
                    "output_directory": "D:/textures",
                },
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert (
        result["structuredContent"]["texture_package"]["texture_count"]
        == 1
    )


def test_mcp_dispatches_task_capsule_export():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 32,
            "method": "tools/call",
            "params": {
                "name": "stonebot_export_task_capsule",
                "arguments": {
                    "job_id": "job-1",
                    "destination": "C:/temp/job.capsule",
                },
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["capsule_path"].endswith(
        "job.capsule"
    )


def test_mcp_dispatches_capability_gap_export():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 34,
            "method": "tools/call",
            "params": {
                "name": "stonebot_export_capability_gap",
                "arguments": {
                    "gap_id": "gap-123",
                    "destination": "C:/temp/gap.zip",
                },
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["gap_id"] == "gap-123"
    assert result["structuredContent"]["bundle_path"] == "C:/temp/gap.zip"


def test_mcp_dispatches_license_status():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 33,
            "method": "tools/call",
            "params": {
                "name": "stonebot_license_status",
                "arguments": {},
            },
        }
    )

    result = response["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["license"]["state"] == "active"


def test_mcp_marks_blocked_stonebot_state_as_tool_error():
    class BlockedService(FakeService):
        def analyze_drawing(self, args):
            return {
                "ok": False,
                "job_id": "job-blocked",
                "stage": "blocked",
                "blocked": True,
                "errors": [
                    "numbering blocked: 0 panels matched original numbers",
                ],
            }

    server = MCPServer(BlockedService())
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "stonebot_analyze_drawing",
                "arguments": {"dxf_path": "blocked.dxf"},
            },
        }
    )

    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["blocked"] is True


def test_mcp_analyze_schema_does_not_expose_numbering_bypass():
    server = MCPServer(FakeService())
    listed = server.handle(
        {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}}
    )
    analyze = next(
        tool
        for tool in listed["result"]["tools"]
        if tool["name"] == "stonebot_analyze_drawing"
    )

    assert "skip_unnumbered" not in analyze["inputSchema"]["properties"]


def test_mcp_unknown_tool_is_a_structured_tool_error():
    server = MCPServer(FakeService())

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "missing_tool", "arguments": {}},
        }
    )

    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "UNKNOWN_TOOL"


def test_mcp_stdio_uses_newline_delimited_json_rpc():
    incoming = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {},
            }
        )
        + "\n"
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            }
        )
        + "\n"
    )
    outgoing = io.StringIO()

    serve_stdio(
        service=FakeService(),
        stdin=incoming,
        stdout=outgoing,
    )

    responses = [
        json.loads(line)
        for line in outgoing.getvalue().splitlines()
    ]
    assert [item["id"] for item in responses] == [1, 2]
    assert len(responses[1]["result"]["tools"]) == len(TOOL_DEFINITIONS)


def test_mcp_exposes_job_resources():
    server = MCPServer(FakeService())

    listed = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/list",
            "params": {},
        }
    )
    read = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "resources/read",
            "params": {"uri": "stonebot://jobs/job-1"},
        }
    )

    uris = {
        item["uri"] for item in listed["result"]["resources"]
    }
    assert "stonebot://jobs/job-1" in uris
    payload = json.loads(read["result"]["contents"][0]["text"])
    assert payload["job_id"] == "job-1"


def test_compact_profile_uses_high_level_gate_tool():
    server = MCPServer(FakeService(), tool_profile="compact")

    listed = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/list",
            "params": {},
        }
    )
    rejected = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "stonebot_confirm_drawing",
                "arguments": {
                    "job_id": "job-1",
                    "decision": "confirm",
                },
            },
        }
    )

    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert names == set(TOOL_PROFILES["compact"])
    assert "stonebot_advance_until_gate" in names
    assert "stonebot_choose_output_directory" in names
    assert "stonebot_export_word_report" in names
    assert "stonebot_confirm_drawing" not in names
    assert rejected["result"]["isError"] is True
    assert (
        rejected["result"]["structuredContent"]["error"]["code"]
        == "TOOL_NOT_IN_PROFILE"
    )


def test_minimal_profile_exposes_only_gate_driven_tools():
    server = MCPServer(FakeService(), tool_profile="minimal")

    listed = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/list",
            "params": {},
        }
    )
    status = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "stonebot_job_status",
                "arguments": {"job_id": "job-1"},
            },
        }
    )

    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert names == set(TOOL_PROFILES["minimal"])
    assert "stonebot_advance_until_gate" in names
    assert "stonebot_confirm_drawing" not in names
    actions = status["result"]["structuredContent"]["next_actions"]
    assert actions == []


def test_tool_contract_has_output_schema_and_stable_digest():
    definitions = tool_definitions_for_profile("minimal")
    contract = agent_contract("minimal")

    assert definitions
    assert all("outputSchema" in tool for tool in definitions)
    error_schema = definitions[0]["outputSchema"]["properties"]["error"]
    assert {"type": "null"} in error_schema["anyOf"]
    assert contract["contract_digest"] == tool_contract_digest("minimal")
    assert set(contract["tool_profiles"]) == {
        "full",
        "compact",
        "minimal",
        "workflow",
    }


def test_mcp_exposes_explicit_material_summary_choice():
    definitions = {
        tool["name"]: tool
        for tool in tool_definitions_for_profile("full")
    }
    for name in ("stonebot_finalize_job", "stonebot_advance_until_gate"):
        schema = definitions[name]["inputSchema"]
        choice = schema["properties"]["include_material_summary"]
        assert choice["type"] == "boolean"
        assert choice["default"] is False
        assert "include_material_summary" not in schema["required"]

    contract = agent_contract("full")
    final_gate = next(
        gate
        for gate in contract["workflow"]["human_gates"]
        if gate["gate"] == "final"
    )
    assert final_gate["optional_deliverable_choice"] == (
        "include_material_summary"
    )
    assert final_gate["requires_material_summary_choice"] is True
    assert contract["policies"]["material_summary_default"] == "disabled"
    assert (
        contract["policies"]["material_summary_requires_user_request"]
        is True
    )


def test_mcp_requires_numbering_decision_and_minimal_numbered_dxf():
    definitions = {
        tool["name"]: tool
        for tool in tool_definitions_for_profile("full")
    }
    for name in (
        "stonebot_analyze_drawing",
        "stonebot_start_job",
        "stonebot_generate_numbered_dxf",
    ):
        options = definitions[name]["inputSchema"]["properties"][
            "numbered_dxf_options"
        ]
        properties = options["properties"]
        assert properties["include_dimensions"]["default"] is False
        assert properties["include_materials"]["default"] is False
        assert properties["include_closure_checks"]["default"] is False
        assert properties["preserve_original_labels"]["default"] is True
        assert options["additionalProperties"] is False

    contract = agent_contract("workflow")
    drawing_gate = next(
        gate
        for gate in contract["workflow"]["human_gates"]
        if gate["gate"] == "drawing"
    )
    assert drawing_gate["requires_numbering_choice_before_drawing"] is True
    assert (
        contract["policies"][
            "numbering_choice_required_before_numbered_dxf"
        ]
        is True
    )
    assert contract["policies"]["numbered_dxf_default_content"] == [
        "recognized_geometry",
        "user_confirmed_codes",
    ]
    assert (
        contract["policies"][
            "numbered_dxf_optional_content_requires_user_request"
        ]
        is True
    )


def test_mcp_exposes_r4_ordered_pairing_parameter_override():
    definitions = {
        tool["name"]: tool
        for tool in tool_definitions_for_profile("full")
    }
    for name in ("stonebot_start_job", "stonebot_configure_nesting"):
        schema = definitions[name]["inputSchema"]
        field_name = (
            "nesting"
            if name == "stonebot_start_job"
            else None
        )
        properties = (
            schema["properties"][field_name]["properties"]
            if field_name
            else schema["properties"]
        )
        override = properties["ordered_pairing_parameters"]
        assert override["type"] == "object"
        assert override["additionalProperties"] is False
        assert set(override["properties"]) == set(
            OrderedPairingParameters().as_dict()
        )
        assert "ordered_pairing_parameters" not in schema["required"]


def test_workflow_profile_exposes_only_guided_business_tools():
    server = MCPServer(FakeService(), tool_profile="workflow")
    listed = server.handle(
        {"jsonrpc": "2.0", "id": 36, "method": "tools/list", "params": {}}
    )
    names = {tool["name"] for tool in listed["result"]["tools"]}

    assert names == set(TOOL_PROFILES["workflow"])
    assert "stonebot_start_job" in names
    assert "stonebot_generate_numbered_dxf" in names
    assert "stonebot_advance_until_gate" in names
    assert "stonebot_extract_spec_groups" in names
    assert "stonebot_job_status" in names
    assert "stonebot_configure_nesting" not in names
    assert "stonebot_correct_drawing" not in names


def test_agent_contract_resource_is_harness_neutral():
    server = MCPServer(FakeService(), tool_profile="compact")

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "resources/read",
            "params": {"uri": "stonebot://agent-contract"},
        }
    )

    payload = json.loads(response["result"]["contents"][0]["text"])
    assert payload["tool_profile"] == "compact"
    assert payload["policies"]["server_is_source_of_truth"] is True
    assert payload["policies"]["agent_may_edit_dxf"] is False
    assert payload["openai_compatible_tools"]
    assert len(payload["workflow"]["human_gates"]) == 3


def test_codex_plugin_manifest_points_to_mcp_and_skill():
    plugin_root = (
        Path(__file__).parents[1]
        / "integrations"
        / "codex_plugin"
    )
    manifest = json.loads(
        (plugin_root / ".codex-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    mcp_config = json.loads(
        (plugin_root / ".mcp.json").read_text(encoding="utf-8")
    )

    assert manifest["name"] == "stonebot-artificial-stone-layout"
    assert manifest["mcpServers"] == "./.mcp.json"
    assert manifest["skills"] == "./skills/"
    assert mcp_config["mcpServers"]["stonebot"]["command"] == "powershell.exe"
    assert any(
        "launch_mcp.ps1" in arg
        for arg in mcp_config["mcpServers"]["stonebot"]["args"]
    )
    assert (
        plugin_root
        / "skills"
        / "stonebot-artificial-stone-layout"
        / "SKILL.md"
    ).exists()
