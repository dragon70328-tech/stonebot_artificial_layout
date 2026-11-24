"""Shared metadata registry for REST and MCP task sources."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class UnifiedJobStore:
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if path is None and conn is None:
            raise ValueError("path or conn is required")
        self.path = Path(path).resolve() if path is not None else None
        self._shared_conn = conn
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS unified_jobs (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT,
                    source TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    completed INTEGER NOT NULL,
                    blocked INTEGER NOT NULL,
                    confirmation_required INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    state_path TEXT,
                    manifest_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_unified_jobs_tenant_updated
                ON unified_jobs(tenant_id, updated_at);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _connection(self):
        owns_connection = self._shared_conn is None
        conn = self._shared_conn or self._connect()
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            if owns_connection:
                conn.close()

    def upsert(
        self,
        *,
        job_id: str,
        tenant_id: str,
        project_id: str | None,
        source: str,
        stage: str,
        completed: bool,
        blocked: bool,
        confirmation_required: bool,
        updated_at: str | None,
        state_path: str | Path | None,
        manifest: dict[str, Any],
    ) -> None:
        payload = (
            updated_at
            or datetime.now(timezone.utc).isoformat()
        )
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO unified_jobs (
                    job_id, tenant_id, project_id, source, stage,
                    completed, blocked, confirmation_required,
                    updated_at, state_path, manifest_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    tenant_id=excluded.tenant_id,
                    project_id=excluded.project_id,
                    source=excluded.source,
                    stage=excluded.stage,
                    completed=excluded.completed,
                    blocked=excluded.blocked,
                    confirmation_required=excluded.confirmation_required,
                    updated_at=excluded.updated_at,
                    state_path=excluded.state_path,
                    manifest_json=excluded.manifest_json
                """,
                (
                    str(job_id),
                    str(tenant_id),
                    project_id,
                    str(source),
                    str(stage),
                    int(bool(completed)),
                    int(bool(blocked)),
                    int(bool(confirmation_required)),
                    payload,
                    str(state_path) if state_path is not None else None,
                    json.dumps(
                        manifest,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                ),
            )

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM unified_jobs WHERE job_id = ?",
                (str(job_id),),
            ).fetchone()
        return self._row(row) if row is not None else None

    def list_jobs(
        self,
        tenant_id: str,
        *,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM unified_jobs
                WHERE tenant_id = ?
                ORDER BY updated_at DESC, job_id
                LIMIT ?
                """,
                (str(tenant_id), max(1, min(int(limit), 5000))),
            ).fetchall()
        return [self._row(row) for row in rows]

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": row["job_id"],
            "tenant_id": row["tenant_id"],
            "project_id": row["project_id"],
            "source": row["source"],
            "stage": row["stage"],
            "completed": bool(row["completed"]),
            "blocked": bool(row["blocked"]),
            "confirmation_required": bool(
                row["confirmation_required"]
            ),
            "updated_at": row["updated_at"],
            "state_path": row["state_path"],
            "manifest": json.loads(row["manifest_json"]),
        }
