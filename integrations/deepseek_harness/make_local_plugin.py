"""Materialize a DSH plugin using absolute paths for the current machine.

The committed DSH plugin template resolves runtime paths from environment
variables. This helper creates a separate local-only package with concrete
paths, which is easier to install through the DSH plugin UI or CLI.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


def _yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def materialize_plugin(
    output: str | Path,
    *,
    python: str | Path,
    tool_profile: str = "workflow",
    data_root: str | Path | None = None,
) -> Path:
    """Create one concrete local plugin bundle for the current machine."""
    if tool_profile not in {"full", "compact", "minimal", "workflow"}:
        raise ValueError(f"unsupported tool profile: {tool_profile}")
    root = Path(__file__).resolve().parents[2]
    template = Path(__file__).resolve().parent / "dsh_plugin"
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    shutil.copytree(template, output)

    launcher = (root / "integrations" / "host_launcher.py").resolve()
    python = Path(python).expanduser().resolve()
    if not launcher.exists():
        raise FileNotFoundError(f"launcher not found: {launcher}")
    if not python.exists():
        raise FileNotFoundError(f"python not found: {python}")

    extra_args = ""
    if data_root is not None:
        extra_args = (
            '          - "--data-root"\n'
            f"          - {_yaml_string(Path(data_root).expanduser().resolve().as_posix())}\n"
        )

    patch = (
        "# Generated for this machine by make_local_plugin.py.\n"
        "- id: agent-preset-registry\n"
        "  name: \"@deepseek-ai/dsh-agent-preset-registry\"\n"
        "  config:\n"
        "    default: stonebot\n"
        "- insert:\n"
        "    - id: preset-stonebot\n"
        "      name: \"@deepseek-ai/dsh-agent-preset\"\n"
        "      config:\n"
        "        id: stonebot\n"
        "        order: 0\n"
        "        plugins:\n"
        "          - id: persona\n"
        "            name: \"@deepseek-ai/dsh-persona\"\n"
        "            config:\n"
        "              prefix: >-\n"
        "                你是 StoneBot 人造石加工助手。所有 DXF 识别、规格组提取、\n"
        "                排板和交付只能通过 StoneBot MCP 工具完成；不得读写本地文件、\n"
        "                执行终端命令、修改代码或绕过 StoneBot 的确认门。\n"
        "          - id: latest-reminder\n"
        "            name: \"@deepseek-ai/dsh-latest-reminder\"\n"
        "          - id: tool-ask-user\n"
        "            name: \"@deepseek-ai/dsh-tool-ask-user\"\n"
        "    - id: stonebot-agent-extension\n"
        '      name: "dsh-stonebot-artificial-stone-layout"\n'
        "    - id: mcp-stonebot\n"
        '      name: "@deepseek-ai/dsh-mcp-client"\n'
        "      config:\n"
        "        serverName: stonebot\n"
        "        transport: stdio\n"
        f"        command: {_yaml_string(python.as_posix())}\n"
        "        args:\n"
        '          - "-X"\n'
        '          - "utf8"\n'
        f"          - {_yaml_string(launcher.as_posix())}\n"
        '          - "--tool-profile"\n'
        f"          - {_yaml_string(tool_profile)}\n"
        '          - "--host-name"\n'
        '          - "deepseek_harness"\n'
        f"{extra_args}"
        "        failOnStartupError: true\n"
    )
    (output / "cordis.patch.yml").write_text(patch, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--tool-profile",
        choices=["full", "compact", "minimal", "workflow"],
        default="workflow",
    )
    args = parser.parse_args()
    try:
        output = materialize_plugin(
            args.output,
            python=args.python,
            tool_profile=args.tool_profile,
        )
    except (FileExistsError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from exc
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
