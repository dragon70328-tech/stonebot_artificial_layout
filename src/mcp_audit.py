"""Persistent audit and idempotency storage for remote MCP tool calls."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.plugin_service import StonebotProtocolError


_AUDIT_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(payload: Any) -> str:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


class MCPToolCallStore:
    """Tenant-scoped idempotency records and append-only tool-call audit."""

    def __init__(self, tenant_root: str | Path) -> None:
        self.tenant_root = Path(tenant_root).resolve()
        self.idempotency_root = self.tenant_root / "mcp_idempotency"
        self.audit_path = self.tenant_root / "mcp_audit" / "tool_calls.jsonl"

    @staticmethod
    def extract_key(params: dict[str, Any]) -> str:
        meta = params.get("_meta")
        if not isinstance(meta, dict):
            return ""
        return str(
            meta.get("stonebot/idempotencyKey")
            or meta.get("idempotencyKey")
            or ""
        ).strip()

    def _path(self, tool: str, key: str) -> Path:
        identity = _digest({"tool": tool, "key": key})
        return self.idempotency_root / f"{identity}.json"

    def begin(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        key: str,
    ) -> dict[str, Any] | None:
        if not key:
            return None
        if len(key) > 200:
            raise StonebotProtocolError(
                "INVALID_IDEMPOTENCY_KEY",
                "idempotency key 长度不能超过 200。",
            )
        args_digest = _digest(arguments)
        path = self._path(tool, key)
        record = {
            "schema_version": 1,
            "tool": tool,
            "key": key,
            "arguments_sha256": args_digest,
            "status": "running",
            "started_at": _utc_now(),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError:
            existing = self._read(path)
            if existing.get("arguments_sha256") != args_digest:
                raise StonebotProtocolError(
                    "IDEMPOTENCY_CONFLICT",
                    "同一 idempotency key 被用于不同工具参数。",
                )
            if existing.get("status") == "complete":
                return existing
            raise StonebotProtocolError(
                "IDEMPOTENCY_IN_PROGRESS",
                "相同 idempotency key 的请求仍在执行。",
            )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(
                record,
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        return record

    def finish(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        key: str,
        response: dict[str, Any],
        status: str,
    ) -> None:
        if not key:
            return
        _atomic_json(
            self._path(tool, key),
            {
                "schema_version": 1,
                "tool": tool,
                "key": key,
                "arguments_sha256": _digest(arguments),
                "status": "complete",
                "tool_status": status,
                "completed_at": _utc_now(),
                "response": response,
            },
        )

    def append_audit(self, record: dict[str, Any]) -> None:
        path = self.audit_path
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        with _AUDIT_LOCK:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise StonebotProtocolError(
                "IDEMPOTENCY_RECORD_INVALID",
                "幂等记录无法读取。",
            ) from exc
        if not isinstance(payload, dict):
            raise StonebotProtocolError(
                "IDEMPOTENCY_RECORD_INVALID",
                "幂等记录格式错误。",
            )
        return payload


def audit_record(
    *,
    tenant_id: str,
    session_id: str,
    request_id: Any,
    tool: str,
    arguments: dict[str, Any],
    response: dict[str, Any],
    duration_ms: float,
    replayed: bool,
) -> dict[str, Any]:
    result = response.get("result")
    is_error = bool(
        isinstance(result, dict) and result.get("isError")
    )
    return {
        "timestamp": _utc_now(),
        "tenant_id": tenant_id,
        "session_id": session_id,
        "request_id": request_id,
        "tool": tool,
        "arguments_sha256": _digest(arguments),
        "status": "tool_error" if is_error else "ok",
        "response_sha256": _digest(response),
        "duration_ms": round(duration_ms, 3),
        "replayed": replayed,
    }
