"""Unified task catalog and control-plane adapter for REST and MCP jobs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from src.mcp_remote import (
    REMOTE_ARTIFACT_URI,
    TenantBoundPluginService,
)
from src.plugin_service import PluginJobService
from src.unified_job_store import UnifiedJobStore


_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_id(value: str, fallback: str) -> str:
    safe = _SAFE_ID.sub("_", value).strip("._")
    return safe or fallback


class UnifiedJobCatalog:
    def __init__(
        self,
        root: str | Path,
        rest_manager,
        store: UnifiedJobStore | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.rest_manager = rest_manager
        self.store = store or UnifiedJobStore(
            self.root / "unified_jobs.sqlite3"
        )

    def tenant_root(self, tenant_id: str) -> Path:
        return (
            self.root
            / "tenants"
            / _safe_id(tenant_id, "default")
        ).resolve()

    def mcp_service(self, tenant_id: str) -> TenantBoundPluginService:
        tenant_root = self.tenant_root(tenant_id)
        return TenantBoundPluginService(
            PluginJobService(tenant_root / "mcp_jobs"),
            tenant_id=tenant_id,
            tenant_root=tenant_root,
            output_root=tenant_root / "mcp_outputs",
        )

    def _legacy_entries(self, tenant_id: str) -> list[dict[str, Any]]:
        jobs = [
            {
                **item,
                "source": "rest",
                "tenant_id": tenant_id,
            }
            for item in self.rest_manager.list_jobs(tenant_id)
        ]
        seen = {str(item["job_id"]) for item in jobs}
        manifests = (
            self.tenant_root(tenant_id)
            / "mcp_jobs"
            / "jobs"
        )
        for path in sorted(manifests.glob("*/manifest.json")):
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if manifest.get("tenant_id") != tenant_id:
                continue
            job_id = str(manifest.get("job_id") or "")
            if not job_id or job_id in seen:
                continue
            seen.add(job_id)
            jobs.append(
                {
                    "job_id": job_id,
                    "tenant_id": tenant_id,
                    "project_id": manifest.get("project_id"),
                    "stage": manifest.get("stage"),
                    "completed": manifest.get("stage") == "completed",
                    "blocked": manifest.get("stage") == "blocked",
                    "updated_at": manifest.get("updated_at"),
                    "source": "mcp",
                }
            )
        return sorted(jobs, key=lambda item: str(item["job_id"]))

    def sync_legacy(self, tenant_id: str) -> None:
        for item in self._legacy_entries(tenant_id):
            job_id = str(item["job_id"])
            source = str(item["source"])
            stage = str(item.get("stage") or "uploaded")
            state_path = None
            manifest: dict[str, Any] = {}
            if source == "mcp":
                state_path = (
                    self.tenant_root(tenant_id)
                    / "mcp_jobs"
                    / "jobs"
                    / _safe_id(job_id, "invalid")
                )
                manifest_path = state_path / "manifest.json"
                if manifest_path.is_file():
                    try:
                        manifest = json.loads(
                            manifest_path.read_text(encoding="utf-8")
                        )
                    except (OSError, ValueError, json.JSONDecodeError):
                        manifest = {}
            else:
                payload = self.rest_manager.job_repository.get(job_id)
                if payload is not None:
                    manifest = dict(payload.get("request") or {})
            self.store.upsert(
                job_id=job_id,
                tenant_id=tenant_id,
                project_id=item.get("project_id"),
                source=source,
                stage=stage,
                completed=bool(item.get("completed")),
                blocked=bool(item.get("blocked")),
                confirmation_required=bool(
                    item.get(
                        "confirmation_required",
                        stage in {
                            "audited",
                            "nested_reported",
                            "postprocess_confirmed",
                        },
                    )
                ),
                updated_at=item.get("updated_at"),
                state_path=state_path,
                manifest=manifest,
            )

    def list_jobs(self, tenant_id: str) -> list[dict[str, Any]]:
        self.sync_legacy(tenant_id)
        return [
            {
                key: value
                for key, value in item.items()
                if key not in {"manifest", "state_path"}
            }
            for item in self.store.list_jobs(tenant_id)
        ]

    def source_for_job(self, job_id: str, tenant_id: str) -> str | None:
        stored = self.store.get(job_id)
        if stored is not None and stored.get("tenant_id") == tenant_id:
            return str(stored.get("source") or "") or None
        payload = self.rest_manager.job_repository.get(job_id)
        if payload is not None:
            return "rest"
        manifest = (
            self.tenant_root(tenant_id)
            / "mcp_jobs"
            / "jobs"
            / _safe_id(job_id, "invalid")
            / "manifest.json"
        )
        if manifest.is_file():
            try:
                payload = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                return None
            if payload.get("tenant_id") == tenant_id:
                return "mcp"
        return None

    def status(self, job_id: str, tenant_id: str) -> dict[str, Any]:
        source = self.source_for_job(job_id, tenant_id)
        if source == "rest":
            return {
                **self.rest_manager.get(job_id).status(),
                "source": "rest",
                "tenant_id": tenant_id,
            }
        if source == "mcp":
            return {
                **self.mcp_service(tenant_id).job_status(
                    {"job_id": job_id}
                ),
                "source": "mcp",
                "tenant_id": tenant_id,
            }
        raise KeyError(job_id)

    def cancel(self, job_id: str, tenant_id: str) -> dict[str, Any]:
        source = self.source_for_job(job_id, tenant_id)
        if source == "rest":
            return {
                **self.rest_manager.cancel(job_id).status(),
                "source": "rest",
                "tenant_id": tenant_id,
            }
        if source == "mcp":
            return self.mcp_service(tenant_id).cancel_job(
                {"job_id": job_id}
            )
        raise KeyError(job_id)

    def artifact_bytes(
        self,
        job_id: str,
        artifact_name: str,
        tenant_id: str,
    ) -> tuple[bytes, str]:
        source = self.source_for_job(job_id, tenant_id)
        if source == "rest":
            return self.rest_manager.get_artifact_bytes(
                job_id,
                artifact_name,
            )
        if source != "mcp":
            raise KeyError(job_id)
        status = self.status(job_id, tenant_id)
        artifacts = status.get("artifacts") or {}
        value = artifacts.get(artifact_name)
        if value is None:
            for item in artifacts.values():
                if Path(str(item)).name == artifact_name:
                    value = item
                    break
        if not isinstance(value, str) or not value:
            raise KeyError(artifact_name)
        tenant_root = self.tenant_root(tenant_id)
        if value.startswith(REMOTE_ARTIFACT_URI):
            relative = unquote(value[len(REMOTE_ARTIFACT_URI):]).lstrip("/")
            path = (tenant_root / "mcp_outputs" / relative).resolve()
        else:
            path = Path(value).expanduser().resolve()
        if path != tenant_root and tenant_root not in path.parents:
            raise KeyError(artifact_name)
        if not path.is_file():
            raise KeyError(artifact_name)
        return path.read_bytes(), path.name
