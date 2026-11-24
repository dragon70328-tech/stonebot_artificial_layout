"""Process-isolated execution and cancellation for remote MCP tool calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class RunningToolCall:
    request_key: str
    tenant_id: str
    session_id: str
    process: subprocess.Popen
    output_path: Path
    started_at: float
    cancel_reason: str | None = None


class RemoteToolExecutor:
    """Run each remote tool call in its own process and terminate on cancel."""

    def __init__(self, project_root: str | Path) -> None:
        self.project_root = Path(project_root).resolve()
        self.worker_script = self.project_root / "scripts" / "remote_mcp_worker.py"
        self._calls: dict[tuple[str, str, str], RunningToolCall] = {}
        self._lock = threading.RLock()

    @staticmethod
    def request_key(request_id: Any) -> str:
        return json.dumps(
            request_id,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def start(
        self,
        *,
        tenant_root: str | Path,
        tenant_id: str,
        session_id: str,
        profile: str,
        message: dict[str, Any],
        unified_job_store_path: str | Path | None = None,
    ) -> RunningToolCall:
        tenant_root = Path(tenant_root).resolve()
        run_dir = tenant_root / "mcp_runs" / uuid.uuid4().hex
        run_dir.mkdir(parents=True)
        request_path = run_dir / "request.json"
        output_path = run_dir / "response.json"
        request_path.write_text(
            json.dumps(
                {
                    "tenant_root": str(tenant_root),
                    "tenant_id": tenant_id,
                    "profile": profile,
                    "message": message,
                    "unified_job_store_path": (
                        str(unified_job_store_path)
                        if unified_job_store_path is not None
                        else None
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(
                subprocess,
                "CREATE_NEW_PROCESS_GROUP",
                0,
            )
        process = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "utf8",
                str(self.worker_script),
                str(request_path),
                str(output_path),
            ],
            cwd=self.project_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=(os.name != "nt"),
        )
        key = self.request_key(message.get("id"))
        call = RunningToolCall(
            request_key=key,
            tenant_id=tenant_id,
            session_id=session_id,
            process=process,
            output_path=output_path,
            started_at=time.monotonic(),
        )
        with self._lock:
            identity = (tenant_id, session_id, key)
            if identity in self._calls:
                process.terminate()
                raise RuntimeError("duplicate running MCP request id")
            self._calls[identity] = call
        return call

    def wait(
        self,
        call: RunningToolCall,
        *,
        timeout_seconds: float = 1800.0,
    ) -> dict[str, Any] | None:
        identity = (call.tenant_id, call.session_id, call.request_key)
        try:
            returncode = call.process.wait(timeout=max(0.1, timeout_seconds))
        except subprocess.TimeoutExpired:
            self._terminate(call, "timeout")
            return None
        finally:
            with self._lock:
                self._calls.pop(identity, None)
        if returncode != 0 or not call.output_path.is_file():
            return None
        try:
            payload = json.loads(call.output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def cancel(
        self,
        *,
        tenant_id: str,
        session_id: str,
        request_id: Any,
        reason: str,
    ) -> bool:
        key = self.request_key(request_id)
        with self._lock:
            call = self._calls.get((tenant_id, session_id, key))
        if call is None:
            return False
        self._terminate(call, reason)
        return True

    @staticmethod
    def _terminate(call: RunningToolCall, reason: str) -> None:
        call.cancel_reason = reason
        if call.process.poll() is not None:
            return
        call.process.terminate()
        try:
            call.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            call.process.kill()
            call.process.wait(timeout=5)
