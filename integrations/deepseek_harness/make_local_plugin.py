"""Materialize a DSH plugin using absolute paths for the current machine.

The committed DSH plugin template resolves runtime paths from environment
variables. This helper creates a separate local-only package with concrete
paths, a square sidebar icon derived from the supplied StoneBot logo, and a
matching workspace root for the browser-side sidebar entry.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
from pathlib import Path

from PIL import Image


PLUGIN_NAME = "dsh-stonebot-artificial-stone-layout"
PROJECT_ROOT_PLACEHOLDER = "__STONEBOT_PROJECT_ROOT_JSON__"
ICON_URL_PLACEHOLDER = "__STONEBOT_ICON_DATA_URL_JSON__"


def _yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def prepare_icon(logo: str | Path, destination: str | Path) -> Path:
    """Render a square, text-free 128px sidebar icon from the full logo."""
    source = Path(logo).expanduser().resolve()
    target = Path(destination).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"logo not found: {source}")
    with Image.open(source) as image:
        rgba = image.convert("RGBA")
        width, height = rgba.size
        if width < 64 or height < 64:
            raise ValueError("StoneBot logo must be at least 64x64")
        # The supplied 508x528 artwork contains the robot above the wordmark.
        # Crop a centered square around the robot so the 16-24px DSH sidebar
        # glyph stays recognizable without squeezing the StoneBot wordmark in.
        left = round(width * 0.059)
        top = 0
        right = round(width * 0.941)
        bottom = min(height, round(width * 0.882))
        square = rgba.crop((left, top, right, bottom))
        side = min(square.size)
        square = square.crop(
            (
                (square.width - side) // 2,
                (square.height - side) // 2,
                (square.width + side) // 2,
                (square.height + side) // 2,
            )
        )
        icon = square.resize((128, 128), Image.Resampling.LANCZOS)
        target.parent.mkdir(parents=True, exist_ok=True)
        icon.save(target, format="PNG", optimize=True)
    return target


def materialize_plugin(
    output: str | Path,
    *,
    python: str | Path,
    tool_profile: str = "workflow",
    project_root: str | Path | None = None,
    data_root: str | Path | None = None,
    logo: str | Path | None = None,
) -> Path:
    """Create one concrete local plugin bundle for the current machine."""
    if tool_profile not in {"full", "compact", "minimal", "workflow"}:
        raise ValueError(f"unsupported tool profile: {tool_profile}")
    repo_root = Path(__file__).resolve().parents[2]
    template = Path(__file__).resolve().parent / "dsh_plugin"
    project_root = Path(
        project_root or repo_root
    ).expanduser().resolve()
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    shutil.copytree(template, output)

    launcher = (
        project_root / "integrations" / "host_launcher.py"
    ).resolve()
    python = Path(python).expanduser().resolve()
    if not project_root.is_dir():
        raise FileNotFoundError(f"project root not found: {project_root}")
    if not launcher.exists():
        raise FileNotFoundError(f"launcher not found: {launcher}")
    if not python.exists():
        raise FileNotFoundError(f"python not found: {python}")

    logo_source = Path(
        logo or (template / "assets" / "stonebot_logo.png")
    ).expanduser()
    icon_path = prepare_icon(
        logo_source,
        output / "assets" / "stonebot_icon.png",
    )
    icon_bytes = icon_path.read_bytes()
    icon_url = "data:image/png;base64," + base64.b64encode(
        icon_bytes
    ).decode("ascii")

    client_path = output / "client" / "client.js"
    client_source = client_path.read_text(encoding="utf-8")
    client_source = client_source.replace(
        PROJECT_ROOT_PLACEHOLDER,
        json.dumps(project_root.as_posix(), ensure_ascii=False),
    ).replace(
        ICON_URL_PLACEHOLDER,
        json.dumps(icon_url, ensure_ascii=False),
    )
    if (
        PROJECT_ROOT_PLACEHOLDER in client_source
        or ICON_URL_PLACEHOLDER in client_source
    ):
        raise RuntimeError("client placeholders were not fully materialized")
    client_path.write_text(client_source, encoding="utf-8")

    stored_data_root = Path(
        data_root
        or (project_root / "output" / "dsh_eval_data")
    ).expanduser().resolve()

    patch = (
        "# Generated for this machine by make_local_plugin.py.\n"
        "- insert:\n"
        "    - id: stonebot-artificial-layout\n"
        f"      name: {_yaml_string(PLUGIN_NAME)}\n"
        "    - id: preset-stonebot\n"
        '      name: "@deepseek-ai/dsh-agent-preset"\n'
        "      config:\n"
        "        id: stonebot\n"
        "        name: StoneBot\n"
        "        description: 人造石 DXF 审图、规格组提取与排板\n"
        "        order: 10\n"
        "        plugins:\n"
        "          - id: persona\n"
        '            name: "@deepseek-ai/dsh-persona"\n'
        "            config:\n"
        "              prefix: >-\n"
        "                你是 StoneBot 人造石加工助手。所有 DXF 识别、规格组提取、\n"
        "                排板和交付只能通过 StoneBot MCP 工具完成；不得读写本地文件、\n"
        "                执行终端命令、修改代码或绕过 StoneBot 的确认门。\n"
        "          - id: latest-reminder\n"
        '            name: "@deepseek-ai/dsh-latest-reminder"\n'
        "          - id: tool-ask-user\n"
        '            name: "@deepseek-ai/dsh-tool-ask-user"\n'
        "          - id: stonebot-prompt\n"
        f"            name: {_yaml_string(PLUGIN_NAME + '/preset')}\n"
        "          - id: mcp-stonebot\n"
        '            name: "@deepseek-ai/dsh-mcp-client"\n'
        "            config:\n"
        "              serverName: stonebot\n"
        "              transport: stdio\n"
        f"              command: {_yaml_string(python.as_posix())}\n"
        "              args:\n"
        '                - "-X"\n'
        '                - "utf8"\n'
        f"                - {_yaml_string(launcher.as_posix())}\n"
        '                - "--tool-profile"\n'
        f"                - {_yaml_string(tool_profile)}\n"
        '                - "--host-name"\n'
        '                - "deepseek_harness"\n'
        '                - "--data-root"\n'
        f"                - {_yaml_string(stored_data_root.as_posix())}\n"
        f"              cwd: {_yaml_string(project_root.as_posix())}\n"
        "              failOnStartupError: true\n"
    )
    (output / "cordis.patch.yml").write_text(patch, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--project-root")
    parser.add_argument("--data-root")
    parser.add_argument("--logo")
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
            project_root=args.project_root,
            data_root=args.data_root,
            logo=args.logo,
        )
    except (FileExistsError, FileNotFoundError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
