from __future__ import annotations

import threading
import time
from pathlib import Path

from src.mcp_executor import RemoteToolExecutor


def test_executor_terminates_running_tool_on_cancel(tmp_path: Path):
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "remote_mcp_worker.py").write_text(
        "import time\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    executor = RemoteToolExecutor(project)
    tenant_root = tmp_path / "tenant"
    call = executor.start(
        tenant_root=tenant_root,
        tenant_id="alpha",
        session_id="session-1",
        profile="minimal",
        message={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "slow", "arguments": {}},
        },
    )
    result = {}

    def wait_for_result():
        result["payload"] = executor.wait(call, timeout_seconds=20)

    thread = threading.Thread(target=wait_for_result)
    thread.start()
    time.sleep(0.2)
    assert executor.cancel(
        tenant_id="alpha",
        session_id="session-1",
        request_id=99,
        reason="user cancelled",
    )
    thread.join(timeout=10)

    assert result["payload"] is None
    assert call.cancel_reason == "user cancelled"
    assert call.process.poll() is not None
