"""Launch the StoneBot MCP server for a specific conversational Host.

The Host configuration stays intentionally small.  This launcher resolves the
repository runtime, selects one MCP tool profile and isolates the Host's job
data without duplicating any StoneBot business logic.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path


_HOST_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _default_python(repo_root: Path) -> str:
    configured = os.environ.get("STONEBOT_PYTHON")
    if configured:
        return configured
    if os.name == "nt":
        candidate = repo_root / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = repo_root / ".venv" / "bin" / "python"
    return str(candidate) if candidate.exists() else sys.executable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch StoneBot MCP stdio for one conversational Host.",
    )
    parser.add_argument(
        "--tool-profile",
        choices=["full", "compact", "minimal", "workflow"],
        default=os.environ.get("STONEBOT_TOOL_PROFILE", "compact"),
    )
    parser.add_argument(
        "--host-name",
        required=True,
        help="Stable Host key used for the default isolated data directory.",
    )
    parser.add_argument(
        "--data-root",
        help="Explicit job data directory; overrides Host isolation.",
    )
    args = parser.parse_args(argv)

    if not _HOST_NAME_PATTERN.fullmatch(args.host_name):
        parser.error(
            "--host-name must contain only lowercase letters, digits, '_' or '-'"
        )

    repo_root = Path(__file__).resolve().parents[1]
    data_root = (
        args.data_root
        or os.environ.get("STONEBOT_MCP_DATA_ROOT")
        or str(repo_root / "output" / "mcp_jobs" / args.host_name)
    )
    python = _default_python(repo_root)
    command = [
        python,
        "-X",
        "utf8",
        "-m",
        "src.mcp_server",
        "--tool-profile",
        args.tool_profile,
        "--data-root",
        data_root,
    ]
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["STONEBOT_MCP_DATA_ROOT"] = data_root
    environment["STONEBOT_TOOL_PROFILE"] = args.tool_profile
    return subprocess.call(command, cwd=repo_root, env=environment)


if __name__ == "__main__":
    raise SystemExit(main())
