"""Execute one tenant-scoped MCP tool call in an isolated process."""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.mcp_remote import TenantBoundPluginService  # noqa: E402
from src.mcp_server import MCPServer  # noqa: E402
from src.plugin_service import PluginJobService  # noqa: E402
from src.unified_job_store import UnifiedJobStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        return 2
    request_path = Path(args[0])
    output_path = Path(args[1])
    payload = json.loads(request_path.read_text(encoding="utf-8"))
    try:
        tenant_root = Path(payload["tenant_root"]).resolve()
        tenant_id = str(payload["tenant_id"])
        profile = str(payload["profile"])
        message = payload["message"]
        store_path = payload.get("unified_job_store_path")
        base_service = PluginJobService(
            tenant_root / "mcp_jobs",
            unified_job_store=(
                UnifiedJobStore(store_path)
                if store_path
                else None
            ),
        )
        service = TenantBoundPluginService(
            base_service,
            tenant_id=tenant_id,
            tenant_root=tenant_root,
            output_root=tenant_root / "mcp_outputs",
        )
        response = MCPServer(
            service,
            tool_profile=profile,
        ).handle(message)
        if response is None:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "result": None,
            }
    except Exception as exc:  # noqa: BLE001 - worker process boundary
        traceback.print_exc(file=sys.stderr)
        response = {
            "jsonrpc": "2.0",
            "id": payload.get("message", {}).get("id"),
            "error": {
                "code": -32603,
                "message": "MCP worker failed",
                "data": {"type": type(exc).__name__},
            },
        }
    temporary = output_path.with_suffix(
        output_path.suffix + f".{os.getpid()}.tmp"
    )
    temporary.write_text(
        json.dumps(response, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
