"""Persistent metadata for tenant-bound remote MCP sessions."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


_SESSION_ID = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True)
class RemoteMCPSessionRecord:
    session_id: str
    tenant_id: str
    tool_profile: str
    created_at: float
    last_seen: float


class RemoteMCPSessionStore:
    def __init__(
        self,
        root: str | Path,
        *,
        ttl_seconds: float = 24 * 60 * 60,
        max_sessions: int = 256,
    ) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_sessions = max(1, int(max_sessions))

    def _path(self, session_id: str) -> Path:
        if not _SESSION_ID.fullmatch(session_id):
            raise ValueError("invalid MCP session id")
        return self.root / f"{session_id}.json"

    def create(
        self,
        *,
        session_id: str,
        tenant_id: str,
        tool_profile: str,
    ) -> RemoteMCPSessionRecord:
        now = time.time()
        record = RemoteMCPSessionRecord(
            session_id=session_id,
            tenant_id=tenant_id,
            tool_profile=tool_profile,
            created_at=now,
            last_seen=now,
        )
        self._write(record)
        self.prune()
        return record

    def load(self, session_id: str) -> RemoteMCPSessionRecord | None:
        path = self._path(session_id)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            record = RemoteMCPSessionRecord(
                session_id=str(payload["session_id"]),
                tenant_id=str(payload["tenant_id"]),
                tool_profile=str(payload["tool_profile"]),
                created_at=float(payload["created_at"]),
                last_seen=float(payload["last_seen"]),
            )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None
        if record.session_id != session_id:
            return None
        if time.time() - record.last_seen > self.ttl_seconds:
            path.unlink(missing_ok=True)
            return None
        return record

    def touch(self, record: RemoteMCPSessionRecord) -> RemoteMCPSessionRecord:
        updated = RemoteMCPSessionRecord(
            **{
                **asdict(record),
                "last_seen": time.time(),
            }
        )
        self._write(updated)
        return updated

    def delete(self, session_id: str) -> bool:
        path = self._path(session_id)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed

    def prune(self) -> None:
        now = time.time()
        records: list[RemoteMCPSessionRecord] = []
        for path in self.root.glob("*.json"):
            try:
                session_id = path.stem
                record = self.load(session_id)
            except ValueError:
                continue
            if record is None:
                continue
            if now - record.last_seen > self.ttl_seconds:
                path.unlink(missing_ok=True)
                continue
            records.append(record)
        overflow = len(records) - self.max_sessions
        if overflow <= 0:
            return
        for record in sorted(records, key=lambda item: item.last_seen)[:overflow]:
            self.delete(record.session_id)

    def _write(self, record: RemoteMCPSessionRecord) -> None:
        path = self._path(record.session_id)
        temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    **asdict(record),
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
