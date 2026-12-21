"""HTTP boundary for the agent workflow.

The MVP intentionally accepts a server-local DXF path rather than an upload.
It exposes the same AgentRuntime state machine used by the CLI: create a job,
poll its stage, and confirm at the three human gates. Long work runs in a
daemon thread so the web process stays responsive.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from src.admin_audit import append_admin_audit, audit_log_path, list_admin_audit
from src.admin_ops import (
    recognition_admin_status,
    rollback_recognition_model,
    run_admin_operations,
)
from src.agent_loop import AgentLoopResult
from src.agent_runtime import AgentRuntime
from src.agent_contract import TOOL_DEFINITIONS, TOOL_PROFILES
from src.api_auth import (
    TenantAuth,
    _ensure_tenant_match,
    _normalize_credential,
    _require_role,
    get_authenticated_tenant,
    load_tenant_api_keys,
)
from src.api_models import (
    AdminOperationRequest,
    ConfirmationRequest,
    ConversationCreateRequest,
    ConversationMessageRequest,
    CorrectionRequest,
    JobCreateRequest,
    ModelRollbackRequest,
    ReviewRequest,
    TextureGenerationRequest,
)
from src.artifact_store import content_digest
from src.constraints import PROFILE_MIN_SHEETS, PROFILES
from src.correction_contracts import CorrectionPlan
from src.correction_planner import CorrectionPlanner
from src.conversation_planner import ConversationPlanner
from src.conversation_store import ConversationStore
from src.drawing_corrections import build_correction_context
from src.drawing_preview import build_drawing_preview
from src.dxf_writer import write_nested_dxf
from src.input_guard import DXFInputLimits, check_dxf_file
from src.job_repository import build_job_repository
from src.llm_client import LLMError
from src.mcp_remote import TenantBoundPluginService
from src.mcp_server import MCPServer
from src.mcp_audit import MCPToolCallStore, audit_record
from src.mcp_executor import RemoteToolExecutor
from src.mcp_sessions import RemoteMCPSessionStore
from src.recognition_contracts import FeedbackScope
from src.nesting_contracts import (
    CircularSawPolicy,
    ProcessPolicy,
    SheetSpec,
)
from src.nesting_config import (
    NestingConfigurationError,
    normalize_nesting_config,
)
from src.nesting_reviewer import find_reductions, load_nested_dxf
from src.nesting_notes import build_nesting_notes
from src.nesting_readback import sheets_payload_from_result, verify_nested_dxf
from src.object_store import build_object_store
from src.plugin_protocol import (
    MCP_PROTOCOL_VERSION,
    PLUGIN_VERSION,
    tool_result,
)
from src.plugin_service import PluginJobService, StonebotProtocolError
from src.rule_contracts import RuleBinding, RuleVersion
from src.rule_registry import (
    DEFAULT_RULE_REGISTRY,
    RuleSetRegistry,
    validate_rule_snapshot,
)
from src.session_store import (
    SqliteWorkflowSessionStore,
    WorkflowSessionStore,
    build_session_store,
)
from src.slab_texture import (
    generate_textured_package,
    load_texture_nesting_result,
)
from src.state_db import StateDatabase
from src.task_queue import SqliteTaskQueue, Task, build_task_queue
from src.task_events import TaskEventBroker, format_sse
from src.tenant_store import TenantError, build_tenant_store
from src.units import UnitSystem
from src.unified_jobs import UnifiedJobCatalog
from src.unified_job_store import UnifiedJobStore
from src.workflow_session import WorkflowStage


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PORTAL_NESTING_DIR = PROJECT_ROOT / "portal" / "nesting"
PORTAL_ADMIN_DIR = PROJECT_ROOT / "portal" / "admin"
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")
JOB_PARAMETER_KEYS = {
    "width_mm",
    "height_mm",
    "thickness_mm",
    "usable_width_mm",
    "usable_height_mm",
    "oversize_enabled",
    "oversize_mode",
    "oversize_width_mm",
    "oversize_height_mm",
    "kerf_mm",
    "rotation_degrees",
    "free_rotation",
    "usable_includes_oversize",
    "allow_shared_edge",
    "circular_saw_enabled",
    "circular_saw_diameter_mm",
    "saw_plunge_extra_mm",
    "saw_safety_margin_mm",
    "process",
    "profile",
    "uniform_sheet_mode",
    "target_sheet_count",
    "cad_output_profile",
    "beam",
    "beam_width",
    "compress",
    "rect_fast",
    "low_fill_rework",
    "low_fill_threshold",
    "candidate_mode",
    "pairing",
}

logger = logging.getLogger("stonebot.api")
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=os.environ.get("STONEBOT_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


class JobStateError(RuntimeError):
    """Raised when an API action is invalid for the current job state."""


def _build_profile(request: JobCreateRequest):
    profile = PROFILES.get(request.profile, PROFILE_MIN_SHEETS)
    if request.process is None:
        return profile
    processing_class = {
        "bridge": "bridge",
        "waterjet": "waterjet_laser",
        "laser": "waterjet_laser",
    }[request.process]
    return profile.with_overrides(processing_class=processing_class)


def _build_sheet_spec(request: JobCreateRequest) -> SheetSpec:
    return SheetSpec(
        nominal_width_mm=request.width_mm,
        nominal_height_mm=request.height_mm,
        usable_width_mm=request.usable_width_mm or request.width_mm,
        usable_height_mm=request.usable_height_mm or request.height_mm,
        thickness_mm=request.thickness_mm or 20.0,
        oversize_enabled=bool(request.oversize_enabled),
        oversize_mode=request.oversize_mode or "total",
        oversize_width_mm=float(request.oversize_width_mm or 0.0),
        oversize_height_mm=float(request.oversize_height_mm or 0.0),
        usable_includes_oversize=bool(request.usable_includes_oversize),
    )


def _build_process_policy(request: JobCreateRequest, profile) -> ProcessPolicy | None:
    if request.process is None:
        return None
    if request.process == "bridge":
        return ProcessPolicy.bridge(
            kerf_mm=float(request.kerf_mm or 0.0),
            min_gap_mm=profile.min_gap,
            rotation_degrees=request.rotation_degrees,
            allow_shared_edge=request.allow_shared_edge,
            circular_saw=(
                CircularSawPolicy(
                    diameter_mm=float(request.circular_saw_diameter_mm),
                    plunge_extra_mm=float(request.saw_plunge_extra_mm or 2.0),
                    safety_margin_mm=float(
                        request.saw_safety_margin_mm or 0.0
                    ),
                )
                if request.circular_saw_diameter_mm is not None
                else None
            ),
        )
    if request.process == "waterjet":
        return ProcessPolicy.waterjet(
            min_gap_mm=profile.min_gap,
            kerf_mm=float(request.kerf_mm or 0.0),
            allow_shared_edge=request.allow_shared_edge,
        )
    return ProcessPolicy.laser(
        min_gap_mm=profile.min_gap,
        kerf_mm=float(request.kerf_mm or 0.0),
        allow_shared_edge=request.allow_shared_edge,
    )


def _safe_project(value: str) -> str:
    safe = _SAFE_ID.sub("_", value).strip("_")
    return safe or "unnamed"


def _safe_upload_name(filename: str) -> str:
    raw_name = Path(filename).name
    if not raw_name.lower().endswith(".dxf"):
        raise HTTPException(status_code=400, detail="only .dxf input is accepted")
    stem = raw_name[: -len(".dxf")]
    safe_stem = _SAFE_ID.sub("_", stem).strip("_") or "upload"
    return f"{safe_stem}.dxf"


def _safe_texture_asset_name(filename: str) -> str:
    raw_name = Path(filename).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".json"}:
        raise HTTPException(
            status_code=400,
            detail="texture assets accept png/jpg/jpeg/webp/json only",
        )
    stem = raw_name[: -len(suffix)] or "asset"
    safe_stem = _SAFE_ID.sub("_", stem).strip("_") or "asset"
    return f"{safe_stem}{suffix}"


def _safe_download_name(filename: str) -> str:
    raw_name = Path(filename).name
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._")
    return safe_name or "artifact"


def _latest_attachment_path(conversation) -> str | None:
    """Return the newest local DXF path attached to a conversation."""
    for message in reversed(conversation.messages):
        for attachment in reversed(message.attachments or []):
            if not isinstance(attachment, dict):
                continue
            for key in ("dxf_path", "local_path", "path", "file_path"):
                value = attachment.get(key)
                if isinstance(value, str) and value.strip():
                    return value
    return None


# 会话动作的角色要求与同名 REST 端点保持一致：变更类动作需要 operator，
# 纯查询动作（get_job）不额外要求角色。
_CONVERSATION_ACTION_ROLES: dict[str, str | None] = {
    "create_job": "operator",
    "confirm_job": "operator",
    "run_job": "operator",
    "cancel_job": "operator",
    "correct_drawing": "operator",
    "review_job": "operator",
    "get_job": None,
}


def _resolve_conversation_job(conversation, intent: dict[str, Any],
                              auth: TenantAuth) -> str:
    """解析会话要操作的任务，并校验该任务属于当前租户。

    planner 可以在 intent 里显式给 ``job_id``，因此这里必须按
    ``/jobs/{job_id}/*`` 同一口径校验归属，否则只要知道别人的 job_id
    就能借会话接口跨租户查询、确认、回看或取消任务。
    """
    job_id = intent.get("job_id") or conversation.job_id
    if not job_id:
        raise HTTPException(status_code=400, detail="job_id is required")
    job_id = str(job_id)
    _require_job_tenant(job_id, auth)
    return job_id


class JobManager:
    """File-backed job registry that can reload AgentRuntime sessions."""

    def __init__(
        self,
        root: str | Path,
        *,
        rule_registry: RuleSetRegistry | None = None,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.rule_registry = rule_registry or DEFAULT_RULE_REGISTRY
        self.object_store = build_object_store(self.root / "object_store")
        if os.environ.get("STONEBOT_STATE_DB", "").strip().lower() == "unified":
            state_db = StateDatabase(self.root / "state.sqlite3")
            conn = state_db.conn
            self.unified_job_store = UnifiedJobStore(conn=conn)
            self._state_db = state_db
            self.tenant_store = build_tenant_store(
                self.root / "tenants",
                conn=conn,
            )
            self.job_repository = build_job_repository(self.root, conn=conn)
            self.session_store = build_session_store(
                self.root / "sessions",
                conn=conn,
            )
            self.task_queue = build_task_queue(self.root / "queue", conn=conn)
        else:
            self._state_db = None
            self.unified_job_store = UnifiedJobStore(
                self.root / "unified_jobs.sqlite3"
            )
            self.tenant_store = build_tenant_store(self.root / "tenants")
            self.job_repository = build_job_repository(self.root)
            self.session_store = build_session_store(self.root / "sessions")
            self.task_queue = build_task_queue(self.root / "queue")
        self._sqlite_sessions = isinstance(
            self.session_store,
            SqliteWorkflowSessionStore,
        )
        self.task_events = TaskEventBroker()
        self._worker_id = os.environ.get("STONEBOT_WORKER_ID")
        self._jobs: dict[str, AgentRuntime] = {}
        self._lock = threading.RLock()
        self._worker_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def _project_id(self, request: JobCreateRequest) -> str:
        return request.project_id or Path(request.dxf_path).stem

    def _output_dir(self, request: JobCreateRequest) -> Path:
        project_id = self._project_id(request)
        return self.tenant_store.project_dir(
            request.tenant_id,
            project_id,
        ) / "runs"

    def _session_store_for(self, request: JobCreateRequest):
        if self._sqlite_sessions:
            return self.session_store
        return WorkflowSessionStore(self._output_dir(request))

    def _make_runtime(
        self,
        request: JobCreateRequest,
        job_id: str,
        restore_session=None,
    ) -> AgentRuntime:
        unit = UnitSystem.IMPERIAL if request.unit == "imperial" else UnitSystem.METRIC
        profile = _build_profile(request)
        rule_binding = (
            RuleBinding.model_validate(request.rule_binding)
            if request.rule_binding is not None
            else None
        )
        rule_version = (
            RuleVersion.model_validate(request.rule_snapshot)
            if request.rule_snapshot is not None
            else None
        )
        runtime = AgentRuntime(
            request.dxf_path,
            request.width_mm,
            request.height_mm,
            float(request.thickness_mm or 20.0),
            unit,
            profile,
            provider_name=request.provider,
            sheet_spec=_build_sheet_spec(request),
            process_policy=_build_process_policy(request, profile),
            rule_binding=rule_binding,
            rule_version=rule_version,
            trials=request.trials,
            seed=request.seed,
            budget=request.budget,
            quick=request.quick,
            pairing=request.pairing,
            skip_unnumbered=bool(request.skip_unnumbered),
            beam=request.beam,
            beam_width=request.beam_width,
            compress=request.compress,
            rect_fast=request.rect_fast,
            low_fill_rework=request.low_fill_rework,
            low_fill_threshold=request.low_fill_threshold,
            candidate_mode=request.candidate_mode,
            ordered_pairing_parameters=request.ordered_pairing_parameters,
            object_store=self.object_store,
            artifact_object_prefix=f"jobs/{job_id}/artifacts",
            session_store=self._session_store_for(request),
            output_dir=self._output_dir(request),
            tenant_id=request.tenant_id,
            project_id=self._project_id(request),
            recognition_memory_path=(
                self.tenant_store.project_dir(
                    request.tenant_id,
                    self._project_id(request),
                )
                / "recognition_memory.json"
            ),
            recognition_model_path=(
                self.root / "recognition_models" / "current.json"
            ),
            global_feedback_dir=(
                self.root / "recognition_models" / "global_feedback"
            ),
            session_id=job_id,
            restore_session=restore_session,
            use_template=request.use_template,
            cold_start=request.cold_start,
        )
        runtime.context.uniform_sheet_mode = request.uniform_sheet_mode
        runtime.context.target_sheet_count = request.target_sheet_count
        runtime.context.cad_output_profile = (
            request.cad_output_profile or "r1_ac1027_utf8"
        )
        runtime.context.strict_numbering = rule_binding is not None
        return runtime

    def _write_manifest(
        self,
        runtime: AgentRuntime,
        request: JobCreateRequest,
    ) -> None:
        self.job_repository.save(
            runtime.session_id,
            request.model_dump(),
            time.time(),
        )
        stage = runtime.session.current_stage
        self.unified_job_store.upsert(
            job_id=runtime.session_id,
            tenant_id=request.tenant_id,
            project_id=self._project_id(request),
            source="rest",
            stage=stage,
            completed=stage == WorkflowStage.COMPLETED.value,
            blocked=stage == WorkflowStage.BLOCKED.value,
            confirmation_required=stage in {
                WorkflowStage.AUDITED.value,
                WorkflowStage.NESTED_REPORTED.value,
                WorkflowStage.POSTPROCESS_CONFIRMED.value,
            },
            updated_at=None,
            state_path=self._output_dir(request),
            manifest=request.model_dump(mode="json"),
        )

    def _load_runtime(self, job_id: str) -> AgentRuntime:
        payload = self.job_repository.get(job_id)
        if payload is None:
            raise JobStateError(f"job not found: {job_id}")
        request = JobCreateRequest(**payload["request"])
        if request.rule_binding is not None or request.rule_snapshot is not None:
            if request.rule_binding is None or request.rule_snapshot is None:
                raise JobStateError("RULE_SNAPSHOT_INVALID")
            binding = RuleBinding.model_validate(request.rule_binding)
            try:
                validate_rule_snapshot(binding, request.rule_snapshot)
            except Exception as exc:
                raise JobStateError(f"RULE_SNAPSHOT_INVALID: {exc}") from exc
        session_store = self._session_store_for(request)
        if not session_store.exists(job_id):
            raise JobStateError(f"job session missing: {job_id}")
        runtime = self._make_runtime(
            request,
            job_id,
            restore_session=session_store.load(job_id),
        )
        stage = WorkflowStage(runtime.session.current_stage)
        runtime.last_result = AgentLoopResult(
            session_id=job_id,
            stage=runtime.session.current_stage,
            completed=stage == WorkflowStage.COMPLETED,
            blocked=stage == WorkflowStage.BLOCKED,
            confirmation_required=stage in {
                WorkflowStage.AUDITED,
                WorkflowStage.NESTED_REPORTED,
                WorkflowStage.POSTPROCESS_CONFIRMED,
            },
            tool_results=[],
        )
        return runtime

    def tenant_for_job(self, job_id: str) -> str:
        payload = self.job_repository.get(job_id)
        if payload is None:
            raise JobStateError(f"job not found: {job_id}")
        return payload["request"].get("tenant_id", "default")

    def store_input(
        self,
        tenant_id: str,
        project_id: str,
        safe_name: str,
        data: bytes,
    ) -> tuple[Path, dict[str, object]]:
        """Persist an uploaded DXF in object storage and materialize a local copy."""
        self.tenant_store.create_project(tenant_id, project_id)
        object_key = (
            f"tenants/{tenant_id}/projects/{project_id}/inputs/{safe_name}"
        )
        object_ref = self.object_store.put_bytes(object_key, data)

        working_dir = self.tenant_store.project_dir(tenant_id, project_id) / "inputs"
        working_dir.mkdir(parents=True, exist_ok=True)
        digest = content_digest(data)
        path = working_dir / f"{Path(safe_name).stem}_{digest[:12]}.dxf"
        path.write_bytes(self.object_store.get_bytes(str(object_ref["key"])))
        return path, object_ref

    def store_texture_asset(
        self,
        tenant_id: str,
        project_id: str,
        safe_name: str,
        data: bytes,
    ) -> tuple[Path, dict[str, object]]:
        """Store an uploaded pattern image or manifest in tenant project storage."""
        self.tenant_store.create_project(tenant_id, project_id)
        digest = content_digest(data)
        asset_dir = (
            self.tenant_store.project_dir(tenant_id, project_id)
            / "texture_assets"
        )
        asset_dir.mkdir(parents=True, exist_ok=True)
        path = asset_dir / safe_name
        if path.exists() and content_digest(path.read_bytes()) != digest:
            raise JobStateError(
                f"texture asset already exists with different content: {safe_name}"
            )
        if not path.exists():
            path.write_bytes(data)
        object_key = (
            f"tenants/{tenant_id}/projects/{project_id}/"
            f"texture_assets/{digest[:16]}/{safe_name}"
        )
        object_ref = self.object_store.put_bytes(object_key, data)
        return path, object_ref

    def _track_runtime_artifact(
        self,
        runtime: AgentRuntime,
        key: str,
        path: Path,
    ) -> dict[str, Any]:
        project_id = runtime.context.project_id or runtime.dxf_path.stem
        ref = runtime.artifact_store.track(
            project_id,
            runtime.session.current_stage,
            path,
        )
        artifact = ref.to_dict()
        if runtime.object_store is not None:
            object_key = (
                f"{runtime.artifact_object_prefix}/{key}/{path.name}"
            )
            object_ref = runtime.object_store.put_bytes(
                object_key,
                path.read_bytes(),
            )
            artifact["object_key"] = object_ref["key"]
        runtime.session.artifacts[key] = artifact
        return artifact

    def generate_texture(
        self,
        job_id: str,
        *,
        pattern_manifest_path: str | Path,
        image_reference_mode: str = "absolute",
        archive: bool = True,
    ) -> dict[str, Any]:
        """Generate a texture package for a completed job."""
        runtime = self.get(job_id)
        if runtime.session.stage != WorkflowStage.COMPLETED:
            raise JobStateError("texture generation requires a completed job")
        manifest_path = Path(pattern_manifest_path).expanduser().resolve()
        if not manifest_path.is_file():
            raise JobStateError(
                f"texture pattern manifest not found: {manifest_path}"
            )
        numbered_path = runtime.context.numbered_dxf_path
        if numbered_path is None:
            artifact = runtime.session.artifacts.get("numbered_dxf") or {}
            numbered_path = (
                Path(str(artifact["path"]))
                if artifact.get("path")
                else None
            )
        if numbered_path is None or not Path(numbered_path).is_file():
            raise JobStateError("numbered in-place DXF is missing")

        result = runtime.context.result
        if result is None:
            nested_path = runtime.context.nested_dxf_path or runtime.nested_path
            if nested_path is None or not Path(nested_path).is_file():
                raise JobStateError("nested DXF is missing")
            result = load_texture_nesting_result(
                nested_path,
                numbered_path,
                thickness=runtime.context.thickness_mm,
            )

        output_dir = (
            runtime.output_dir
            / f"texture_{uuid.uuid4().hex[:10]}"
        )
        package = generate_textured_package(
            result,
            numbered_path,
            manifest_path,
            output_dir,
            image_reference_mode=image_reference_mode,
            create_archive=archive,
        )
        artifacts = {
            "textured_dxf": self._track_runtime_artifact(
                runtime,
                "textured_dxf",
                package.textured_dxf,
            ),
            "texture_manifest": self._track_runtime_artifact(
                runtime,
                "texture_manifest",
                package.manifest_path,
            ),
        }
        if package.portable_dxf is not None:
            artifacts["portable_texture_dxf"] = (
                self._track_runtime_artifact(
                    runtime,
                    "portable_texture_dxf",
                    package.portable_dxf,
                )
            )
        if package.archive_path is not None:
            artifacts["texture_archive"] = self._track_runtime_artifact(
                runtime,
                "texture_archive",
                package.archive_path,
            )
        runtime.store.save(runtime.session)
        return {
            "ok": True,
            "job_id": job_id,
            "stage": runtime.session.current_stage,
            "output_directory": str(package.output_dir),
            "textured_dxf": str(package.textured_dxf),
            "portable_dxf": (
                str(package.portable_dxf)
                if package.portable_dxf is not None
                else None
            ),
            "archive": (
                str(package.archive_path)
                if package.archive_path is not None
                else None
            ),
            "manifest": str(package.manifest_path),
            "texture_count": package.texture_count,
            "preview_count": len(package.preview_paths),
            "artifacts": artifacts,
        }

    def get_artifact_bytes(
        self,
        job_id: str,
        artifact_name: str,
    ) -> tuple[bytes, str]:
        """Read artifact bytes from object storage, falling back to local disk."""
        runtime = self.get(job_id)
        artifact = runtime.session.artifacts.get(artifact_name)
        if not isinstance(artifact, dict):
            raise JobStateError("artifact not found")

        object_key = artifact.get("object_key")
        if object_key and self.object_store.exists(str(object_key)):
            filename = Path(str(artifact.get("path", ""))).name or (
                f"{artifact_name}.dxf"
            )
            return self.object_store.get_bytes(str(object_key)), filename

        path = Path(str(artifact.get("path", "")))
        if not path.exists() or not path.is_file():
            raise JobStateError("artifact file missing")
        return path.read_bytes(), path.name

    def _task_handlers(self) -> dict[str, Any]:
        return {
            "start_job": lambda payload: self.get(
                payload["job_id"]
            ).start().to_dict(),
            "run_job": lambda payload: self.get(
                payload["job_id"]
            ).resume().to_dict(),
            "confirm_job": lambda payload: self.get(
                payload["job_id"]
            ).confirm(
                payload["decision"],
                feedback_scope=FeedbackScope(
                    payload.get("feedback_scope", "project")
                ),
            ).to_dict(),
            "review_job": lambda payload: self.review(
                payload["job_id"],
                int(payload.get("max_reductions", 1)),
            ),
            "generate_texture_job": lambda payload: self.generate_texture(
                payload["job_id"],
                pattern_manifest_path=payload["pattern_manifest_path"],
                image_reference_mode=payload.get(
                    "image_reference_mode",
                    "absolute",
                ),
                archive=bool(payload.get("archive", True)),
            ),
        }

    def _enqueue_action(
        self,
        task_type: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        task = self.task_queue.enqueue(
            Task(
                task_type=task_type,
                payload=payload,
                timeout_s=3600.0,
            )
        )
        self.task_events.publish(
            {
                "event": "task_enqueued",
                "job_id": payload.get("job_id"),
                "data": task.to_dict(),
            }
        )
        self._ensure_worker()
        return task.to_dict()

    def _publish_task_event(self, event: str, task: Task) -> None:
        self.task_events.publish(
            {
                "event": f"task_{event}",
                "job_id": task.payload.get("job_id"),
                "data": task.to_dict(),
            }
        )
        if event in {"succeeded", "failed", "timed_out", "dead_letter"}:
            self._publish_job_event(task.payload.get("job_id"))

    def _publish_job_event(self, job_id: str | None) -> None:
        if not job_id:
            return
        try:
            status = self.get(job_id).status()
        except JobStateError:
            return
        stage = status.get("stage")
        if status.get("completed") or stage == WorkflowStage.COMPLETED.value:
            event = "job_completed"
        elif status.get("blocked") or stage == WorkflowStage.BLOCKED.value:
            event = "job_blocked"
        elif stage == WorkflowStage.CANCELLED.value:
            event = "job_cancelled"
        else:
            return
        self.task_events.publish(
            {"event": event, "job_id": job_id, "data": status}
        )

    def iter_job_events(self, job_id: str):
        """Yield task snapshots and live progress events for one job."""
        subscriber = self.task_events.subscribe()
        try:
            yield {
                "event": "subscribed",
                "job_id": job_id,
                "data": {},
            }
            for task in self.list_tasks(job_id):
                yield {
                    "event": "task_snapshot",
                    "job_id": job_id,
                    "data": {"task": task},
                }
            while True:
                try:
                    event = subscriber.get(timeout=5.0)
                except queue.Empty:
                    yield {
                        "event": "keepalive",
                        "job_id": job_id,
                        "data": {},
                    }
                    continue
                if event.get("job_id") != job_id:
                    continue
                yield event
                if event.get("event") in {
                    "stream_end",
                    "job_completed",
                    "job_cancelled",
                    "job_blocked",
                }:
                    break
        finally:
            self.task_events.unsubscribe(subscriber)

    def _ensure_worker(self) -> None:
        if (
            os.environ.get("STONEBOT_WORKER_ENABLED", "1")
            .strip()
            .lower()
            in {"0", "false", "no"}
        ):
            return
        if (
            self._worker_thread is not None
            and self._worker_thread.is_alive()
        ):
            return

        def worker_loop() -> None:
            while not self._stop_event.wait(0.1):
                if not self.task_queue.has_pending():
                    continue
                if isinstance(self.task_queue, SqliteTaskQueue) and self._worker_id:
                    self.task_queue.run_all(
                        self._task_handlers(),
                        on_event=self._publish_task_event,
                        worker_id=self._worker_id,
                    )
                else:
                    self.task_queue.run_all(
                        self._task_handlers(),
                        on_event=self._publish_task_event,
                    )

        self._worker_thread = threading.Thread(
            target=worker_loop,
            daemon=True,
            name="job-task-worker",
        )
        self._worker_thread.start()

    def create(
        self,
        request: JobCreateRequest,
        *,
        run_in_background: bool = True,
    ) -> AgentRuntime:
        if request.skip_unnumbered:
            raise NestingConfigurationError(
                "NUMBERING_DECISION_REQUIRED",
                (
                    "生产排板入口不再允许 skip_unnumbered=true；"
                    "未知编号必须由用户确认归属后才能进入排板。"
                ),
            )
        active_rule = self.rule_registry.active()
        binding = self.rule_registry.bind(
            active_rule.ruleset_id,
            active_rule.version,
        )
        payload = request.model_dump(mode="json", exclude_none=True)
        payload.pop("rule_binding", None)
        payload.pop("rule_snapshot", None)
        payload.update(normalize_nesting_config(payload, rule=active_rule))
        payload["rule_binding"] = binding.model_dump(mode="json")
        payload["rule_snapshot"] = self.rule_registry.snapshot_for(binding)[
            "snapshot"
        ]
        request = JobCreateRequest.model_validate(payload)
        self.tenant_store.create_project(
            request.tenant_id,
            self._project_id(request),
        )
        runtime = self._make_runtime(
            request,
            f"job-{uuid.uuid4().hex}",
        )
        with self._lock:
            self._jobs[runtime.session_id] = runtime
            self._write_manifest(runtime, request)
            runtime.store.save(runtime.session)
        if run_in_background:
            self._enqueue_action(
                "start_job",
                {"job_id": runtime.session_id},
            )
        return runtime

    def get(self, job_id: str) -> AgentRuntime:
        with self._lock:
            runtime = self._jobs.get(job_id)
            if runtime is None:
                runtime = self._load_runtime(job_id)
                self._jobs[job_id] = runtime
            return runtime

    def list_jobs(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            job_ids = set(self.job_repository.list_job_ids())
            job_ids.update(self._jobs)
            if tenant_id is not None:
                job_ids = {
                    job_id
                    for job_id in job_ids
                    if self.tenant_for_job(job_id) == tenant_id
                }
            return [
                {
                    "job_id": job_id,
                    "stage": self.get(job_id).session.current_stage,
                    "completed": (
                        self.get(job_id).last_result.completed
                        if self.get(job_id).last_result
                        else False
                    ),
                    "blocked": (
                        self.get(job_id).last_result.blocked
                        if self.get(job_id).last_result
                        else False
                    ),
                }
                for job_id in sorted(job_ids)
            ]

    def list_tasks(self, job_id: str) -> list[dict[str, Any]]:
        return [
            task.to_dict()
            for task in self.task_queue.list_tasks()
            if task.payload.get("job_id") == job_id
        ]

    def retry_task(self, job_id: str, task_id: str) -> dict[str, Any]:
        task = self.task_queue.load(task_id)
        if task.payload.get("job_id") != job_id:
            raise JobStateError("task does not belong to job")
        retried = self.task_queue.retry_task(task_id)
        self._ensure_worker()
        return retried.to_dict()

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        if self._state_db is not None:
            self._state_db.close()

    def confirm(
        self,
        job_id: str,
        decision: str,
        *,
        feedback_scope: FeedbackScope = FeedbackScope.PROJECT,
        run_in_background: bool = True,
    ) -> AgentRuntime:
        runtime = self.get(job_id)
        normalized = decision.strip().lower()
        if normalized not in {"confirm", "yes", "y", "cancel", "reject", "no", "n"}:
            raise JobStateError(f"unknown confirmation decision: {decision!r}")
        if runtime.last_result is None or not runtime.last_result.confirmation_required:
            raise JobStateError("no confirmation gate is waiting")
        if run_in_background:
            self._enqueue_action(
                "confirm_job",
                {
                    "job_id": job_id,
                    "decision": decision,
                    "feedback_scope": feedback_scope.value,
                },
            )
        else:
            runtime.confirm(decision, feedback_scope=feedback_scope)
        return runtime

    def run(
        self,
        job_id: str,
        *,
        run_in_background: bool = True,
    ) -> AgentRuntime:
        runtime = self.get(job_id)
        stage = WorkflowStage(runtime.session.current_stage)
        if stage in {WorkflowStage.COMPLETED, WorkflowStage.CANCELLED}:
            raise JobStateError(f"job is terminal: {stage.value}")
        if stage == WorkflowStage.BLOCKED:
            raise JobStateError("blocked job must be recovered before running")
        if runtime.last_result and runtime.last_result.confirmation_required:
            raise JobStateError("job is waiting for confirmation; use /confirm")
        if run_in_background:
            self._enqueue_action(
                "run_job",
                {"job_id": job_id},
            )
        else:
            runtime.resume()
        return runtime

    def cancel(self, job_id: str) -> AgentRuntime:
        runtime = self.get(job_id)
        runtime.cancel()
        return runtime

    def correct(self, job_id: str, plan: CorrectionPlan) -> dict[str, Any]:
        runtime = self.get(job_id)
        return runtime.correct(plan)

    def review(
        self,
        job_id: str,
        max_reductions: int = 1,
    ) -> dict[str, Any]:
        """Run the post-nesting local reviewer against an existing nested DXF."""
        runtime = self.get(job_id)
        nested_path = Path(
            runtime.context.nested_dxf_path
            or runtime.nested_path
        )
        if not nested_path.exists():
            raise JobStateError("nested dxf artifact not found")

        result = load_nested_dxf(
            nested_path,
            thickness=runtime.context.thickness_mm,
        )
        profile = runtime.context.nesting_profile
        candidates, reduced = find_reductions(
            result,
            profile=profile,
            max_reductions=max_reductions,
        )
        if not candidates:
            return {
                "reviewed": False,
                "original_total_sheets": result.total_sheets,
                "reduced_total_sheets": result.total_sheets,
                "reductions": [],
                "artifacts": {},
            }

        stem = nested_path.stem
        out_dxf = runtime.output_dir / f"{stem}_reviewed.dxf"
        out_report = runtime.output_dir / f"{stem}_reviewed.json"
        active_revision = None
        if runtime.context.active_revision_id:
            active_revision = next(
                (
                    revision
                    for revision in runtime.context.nesting_revisions
                    if revision.revision_id
                    == runtime.context.active_revision_id
                ),
                None,
            )
        feedback = (
            active_revision.request.feedback
            if active_revision is not None
            else {}
        )
        notes_lines = build_nesting_notes(
            reduced,
            rule_version=runtime.context.rule_version,
            rule_binding=runtime.context.rule_binding,
            sheet_spec=runtime.context.sheet_spec,
            process_policy=runtime.context.process_policy,
            nesting_profile=runtime.context.nesting_profile,
            active_revision_id=runtime.context.active_revision_id,
            request_id=(
                active_revision.request.request_id
                if active_revision is not None
                else None
            ),
            algorithm=(
                active_revision.algorithm
                if active_revision is not None
                else "nesting-reviewer"
            ),
            seed=runtime.context.seed,
            optimizer=feedback.get("optimizer"),
            cad_output_profile=runtime.context.cad_output_profile,
        )
        write_nested_dxf(
            reduced,
            str(out_dxf),
            unit_system=result.unit,
            notes_lines=notes_lines,
            cad_output_profile=runtime.context.cad_output_profile,
        )
        readback_errors = verify_nested_dxf(
            out_dxf,
            sheets_payload_from_result(reduced),
            expected_notes=notes_lines,
        )
        if readback_errors:
            out_dxf.unlink(missing_ok=True)
            raise JobStateError(
                "reviewed DXF read-back failed: "
                + "; ".join(readback_errors[:3])
            )
        report_payload = {
            "original_total_sheets": result.total_sheets,
            "reduced_total_sheets": reduced.total_sheets,
            "reductions": [
                {
                    "removed_sheet_index": candidate.removed_sheet_index,
                    "moved_parts": candidate.moved_parts,
                    "target_sheets": candidate.target_sheets,
                }
                for candidate in candidates
            ],
        }
        out_report.write_text(
            json.dumps(report_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        project_id = runtime.context.project_id or runtime.dxf_path.stem
        artifacts = {}
        for key, path in (
            ("reviewed_dxf", out_dxf),
            ("review_report", out_report),
        ):
            ref = runtime.artifact_store.track(
                project_id,
                runtime.session.current_stage,
                path,
            )
            artifact = ref.to_dict()
            if runtime.object_store is not None:
                object_key = (
                    f"{runtime.artifact_object_prefix}/{key}/{path.name}"
                )
                object_ref = runtime.object_store.put_bytes(
                    object_key,
                    path.read_bytes(),
                )
                artifact["object_key"] = object_ref["key"]
            runtime.session.artifacts[key] = artifact
            artifacts[key] = artifact
        runtime.store.save(runtime.session)
        return {
            "reviewed": True,
            "original_total_sheets": result.total_sheets,
            "reduced_total_sheets": reduced.total_sheets,
            "reductions": report_payload["reductions"],
            "artifacts": artifacts,
        }


manager = JobManager(
    Path(
        os.environ.get(
            "STONEBOT_DATA_ROOT",
            str(PROJECT_ROOT / "output" / "api_jobs"),
        )
    )
)
conversation_store = ConversationStore(manager.root / "conversations")


_TOOL_DEFINITIONS_BY_NAME = {
    str(tool["name"]): tool for tool in TOOL_DEFINITIONS
}
_REMOTE_MCP_EXECUTOR = RemoteToolExecutor(PROJECT_ROOT)


def _unified_jobs() -> UnifiedJobCatalog | None:
    root = getattr(manager, "root", None)
    repository = getattr(manager, "job_repository", None)
    if root is None or repository is None:
        return None
    return UnifiedJobCatalog(
        root,
        manager,
        store=getattr(manager, "unified_job_store", None),
    )


def _unified_job_store() -> UnifiedJobStore:
    root = getattr(manager, "root", None)
    if root is None:
        raise RuntimeError("manager root is unavailable")
    store = getattr(manager, "unified_job_store", None)
    if store is not None:
        return store
    return UnifiedJobStore(Path(root) / "unified_jobs.sqlite3")


def _unified_job_store_path() -> str:
    store = _unified_job_store()
    if store.path is not None:
        return str(store.path)
    root = getattr(manager, "root", None)
    if root is None:
        raise RuntimeError("manager root is unavailable")
    return str(Path(root) / "state.sqlite3")


def _job_source(job_id: str, tenant_id: str) -> str | None:
    catalog = _unified_jobs()
    if catalog is None:
        return "rest"
    return catalog.source_for_job(job_id, tenant_id)


@asynccontextmanager
async def lifespan(app):
    yield
    manager.shutdown()


app = FastAPI(
    title="Stonebot Nesting Agent API",
    version="0.1.0",
    lifespan=lifespan,
)


def _require_job_tenant(job_id: str, auth: TenantAuth) -> None:
    catalog = _unified_jobs()
    source = (
        catalog.source_for_job(job_id, auth.tenant_id)
        if catalog is not None
        else "rest"
    )
    if source is None:
        raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
    if source == "rest":
        try:
            actual_tenant = manager.tenant_for_job(job_id)
        except JobStateError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _ensure_tenant_match(auth, actual_tenant)


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "stonebot-nesting-api",
        "version": PLUGIN_VERSION,
        "data_root": str(manager.root),
    }


def _remote_tenant_root(tenant_id: str) -> Path:
    return (
        manager.root
        / "tenants"
        / _safe_project(tenant_id)
    ).resolve()


def _new_remote_mcp_session(
    tenant_id: str,
    tool_profile: str,
) -> MCPServer:
    tenant_root = _remote_tenant_root(tenant_id)
    base_service = PluginJobService(
        tenant_root / "mcp_jobs",
        unified_job_store=_unified_job_store(),
    )
    scoped_service = TenantBoundPluginService(
        base_service,
        tenant_id=tenant_id,
        tenant_root=tenant_root,
        output_root=tenant_root / "mcp_outputs",
    )
    return MCPServer(scoped_service, tool_profile=tool_profile)


def _remote_mcp_session_store() -> RemoteMCPSessionStore:
    return RemoteMCPSessionStore(manager.root / "mcp_sessions")


def _mcp_tool_error(
    message: dict[str, Any],
    code: str,
    detail: str,
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": message.get("id"),
        "result": tool_result(
            {
                "ok": False,
                "error": {"code": code, "message": detail},
            },
            is_error=True,
        ),
    }


def _finalize_mcp_tool_call(
    *,
    payload: dict[str, Any],
    call_store: MCPToolCallStore,
    tenant_id: str,
    session_id: str,
    message: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
    key: str,
    replayed: bool,
    write_idempotency: bool,
    started: float,
) -> dict[str, Any]:
    if (
        write_idempotency
        and key
        and isinstance(payload, dict)
        and "result" in payload
    ):
        audit = audit_record(
            tenant_id=tenant_id,
            session_id=session_id,
            request_id=message.get("id"),
            tool=tool_name,
            arguments=arguments,
            response=payload,
            duration_ms=(time.perf_counter() - started) * 1000,
            replayed=False,
        )
        call_store.finish(
            tool=tool_name,
            arguments=arguments,
            key=key,
            response=payload,
            status=str(audit["status"]),
        )
    if isinstance(payload, dict) and "result" in payload:
        audit = audit_record(
            tenant_id=tenant_id,
            session_id=session_id,
            request_id=message.get("id"),
            tool=tool_name,
            arguments=arguments,
            response=payload,
            duration_ms=(time.perf_counter() - started) * 1000,
            replayed=replayed,
        )
        try:
            call_store.append_audit(audit)
        except OSError as exc:
            return {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {
                    "code": -32603,
                    "message": "MCP audit write failed",
                    "data": {"type": type(exc).__name__},
                },
            }
    return payload


def _sse_json(payload: dict[str, Any]) -> str:
    return (
        "event: message\n"
        f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


def _sse_progress(
    token: Any,
    progress: float,
    message: str,
) -> str:
    return _sse_json(
        {
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {
                "progressToken": token,
                "progress": round(progress, 3),
                "message": message,
            },
        }
    )


@app.post("/mcp")
async def remote_mcp_endpoint(
    request: Request,
    mcp_session_id: str = Header(default="", alias="Mcp-Session-Id"),
    protocol_version: str = Header(default="", alias="MCP-Protocol-Version"),
    tool_profile: str = Header(default="full", alias="X-StoneBot-Tool-Profile"),
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> Response:
    """Streamable-HTTP-compatible JSON-RPC endpoint for authenticated MCP clients."""
    profile = (tool_profile or "full").strip().casefold()
    if profile not in TOOL_PROFILES:
        raise HTTPException(status_code=400, detail="unknown MCP tool profile")
    try:
        message = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="invalid JSON request") from exc
    if not isinstance(message, dict):
        raise HTTPException(
            status_code=400,
            detail="MCP batch requests are not supported by this endpoint",
        )

    method = str(message.get("method") or "")
    session_id = (mcp_session_id or "").strip()
    session_store = _remote_mcp_session_store()
    if session_id:
        session = session_store.load(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="MCP session not found")
        if session.tenant_id != tenant.tenant_id:
            raise HTTPException(status_code=403, detail="MCP session tenant mismatch")
        if session.tool_profile != profile:
            raise HTTPException(status_code=409, detail="MCP session tool profile mismatch")
        if (
            protocol_version
            and protocol_version != MCP_PROTOCOL_VERSION
        ):
            raise HTTPException(
                status_code=400,
                detail="unsupported MCP protocol version",
            )
        session_store.touch(session)
        server = _new_remote_mcp_session(tenant.tenant_id, profile)
    else:
        if method != "initialize":
            raise HTTPException(
                status_code=400,
                detail="initialize with Mcp-Session-Id is required",
            )
        session_id = uuid.uuid4().hex
        session_store.create(
            session_id=session_id,
            tenant_id=tenant.tenant_id,
            tool_profile=profile,
        )
        server = _new_remote_mcp_session(tenant.tenant_id, profile)

    if method == "tools/call":
        params = message.get("params") or {}
        tool_name = str(params.get("name") or "") if isinstance(params, dict) else ""
        definition = _TOOL_DEFINITIONS_BY_NAME.get(tool_name)
        read_only = bool(
            definition
            and (definition.get("annotations") or {}).get("readOnlyHint")
        )
        if not read_only:
            _require_role(tenant, "operator")
    elif method == "notifications/cancelled":
        params = message.get("params") or {}
        if isinstance(params, dict):
            _REMOTE_MCP_EXECUTOR.cancel(
                tenant_id=tenant.tenant_id,
                session_id=session_id,
                request_id=params.get("requestId"),
                reason=str(params.get("reason") or "client cancelled"),
            )

    headers = {
        "Mcp-Session-Id": session_id,
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    }
    if method != "tools/call":
        payload = server.handle(message)
        if payload is None:
            return Response(status_code=202, headers=headers)
        return JSONResponse(payload, headers=headers)

    call_started = time.perf_counter()
    call_store = MCPToolCallStore(_remote_tenant_root(tenant.tenant_id))
    params = message.get("params") or {}
    arguments = params.get("arguments") or {}
    tool_name = str(params.get("name") or "")
    meta = params.get("_meta") if isinstance(params, dict) else {}
    progress_token = (
        meta.get("progressToken")
        if isinstance(meta, dict)
        else None
    )
    idempotency_key = call_store.extract_key(params)
    replayed = False
    write_idempotency = False
    try:
        idempotency = call_store.begin(
            tool=tool_name,
            arguments=arguments,
            key=idempotency_key,
        )
        write_idempotency = bool(
            idempotency and idempotency.get("status") == "running"
        )
        if idempotency and idempotency.get("status") == "complete":
            payload = idempotency["response"]
            replayed = True
            result = dict(payload.get("result") or {})
            result["_meta"] = {
                **(result.get("_meta") or {}),
                "stonebot/replayed": True,
            }
            payload = {**payload, "result": result}
            payload = _finalize_mcp_tool_call(
                payload=payload,
                call_store=call_store,
                tenant_id=tenant.tenant_id,
                session_id=session_id,
                message=message,
                tool_name=tool_name,
                arguments=arguments,
                key=idempotency_key,
                replayed=True,
                write_idempotency=False,
                started=call_started,
            )
            if progress_token is None:
                return JSONResponse(payload, headers=headers)

            async def replay_stream():
                yield _sse_json(payload)

            return StreamingResponse(
                replay_stream(),
                headers=headers,
                media_type="text/event-stream",
            )
    except StonebotProtocolError as exc:
        payload = {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "result": tool_result(exc.to_dict(), is_error=True),
        }
        payload = _finalize_mcp_tool_call(
            payload=payload,
            call_store=call_store,
            tenant_id=tenant.tenant_id,
            session_id=session_id,
            message=message,
            tool_name=tool_name,
            arguments=arguments,
            key=idempotency_key,
            replayed=False,
            write_idempotency=False,
            started=call_started,
        )
        return JSONResponse(payload, headers=headers)

    try:
        call = _REMOTE_MCP_EXECUTOR.start(
            tenant_root=_remote_tenant_root(tenant.tenant_id),
            tenant_id=tenant.tenant_id,
            session_id=session_id,
            profile=profile,
            message=message,
            unified_job_store_path=_unified_job_store_path(),
        )
    except Exception as exc:  # noqa: BLE001 - executor boundary
        payload = _mcp_tool_error(
            message,
            "TOOL_PROCESS_START_FAILED",
            f"{type(exc).__name__}: {exc}",
        )
        payload = _finalize_mcp_tool_call(
            payload=payload,
            call_store=call_store,
            tenant_id=tenant.tenant_id,
            session_id=session_id,
            message=message,
            tool_name=tool_name,
            arguments=arguments,
            key=idempotency_key,
            replayed=False,
            write_idempotency=write_idempotency,
            started=call_started,
        )
        return JSONResponse(payload, headers=headers)

    def completed_payload() -> dict[str, Any]:
        response = _REMOTE_MCP_EXECUTOR.wait(call)
        if response is None:
            reason = call.cancel_reason
            response = _mcp_tool_error(
                message,
                "CALL_CANCELLED" if reason else "TOOL_PROCESS_FAILED",
                (
                    f"MCP tool call cancelled: {reason}"
                    if reason
                    else "MCP tool process failed or timed out"
                ),
            )
        return _finalize_mcp_tool_call(
            payload=response,
            call_store=call_store,
            tenant_id=tenant.tenant_id,
            session_id=session_id,
            message=message,
            tool_name=tool_name,
            arguments=arguments,
            key=idempotency_key,
            replayed=False,
            write_idempotency=write_idempotency,
            started=call_started,
        )

    if progress_token is not None:
        async def progress_stream():
            try:
                yield _sse_progress(
                    progress_token,
                    0,
                    "MCP tool call started",
                )
                while call.process.poll() is None:
                    await asyncio.sleep(1.0)
                    yield _sse_progress(
                        progress_token,
                        time.monotonic() - call.started_at,
                        "MCP tool call running",
                    )
                payload = await asyncio.to_thread(completed_payload)
                yield _sse_json(payload)
            finally:
                if call.process.poll() is None:
                    _REMOTE_MCP_EXECUTOR.cancel(
                        tenant_id=tenant.tenant_id,
                        session_id=session_id,
                        request_id=message.get("id"),
                        reason="client disconnected",
                    )

        return StreamingResponse(
            progress_stream(),
            headers=headers,
            media_type="text/event-stream",
        )

    payload = await asyncio.to_thread(completed_payload)
    if payload is None:
        return Response(status_code=202, headers=headers)
    return JSONResponse(payload, headers=headers)


@app.delete("/mcp", status_code=204)
def close_remote_mcp_session(
    mcp_session_id: str = Header(default="", alias="Mcp-Session-Id"),
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> Response:
    session_id = (mcp_session_id or "").strip()
    session_store = _remote_mcp_session_store()
    session = session_store.load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="MCP session not found")
    if session.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=403, detail="MCP session tenant mismatch")
    session_store.delete(session_id)
    return Response(status_code=204)


def _remote_output_root(tenant_id: str) -> Path:
    return _remote_tenant_root(tenant_id) / "mcp_outputs"


@app.post("/mcp/inputs/{filename}", status_code=201)
async def upload_remote_mcp_input(
    filename: str,
    request: Request,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    safe_name = _safe_upload_name(filename)
    data = await request.body()
    limits = DXFInputLimits()
    if len(data) > limits.max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"file size exceeds {limits.max_bytes} bytes",
        )
    digest = content_digest(data)
    root = _remote_tenant_root(tenant.tenant_id) / "mcp_inputs"
    path = root / digest[:16] / safe_name
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.stem}.{uuid.uuid4().hex}.tmp.dxf"
    )
    temporary.write_bytes(data)
    violations = check_dxf_file(temporary, limits)
    if violations:
        temporary.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="; ".join(violations))
    os.replace(temporary, path)
    relative = path.relative_to(root).as_posix()
    return JSONResponse(
        status_code=201,
        content={
            "file_uri": (
                "stonebot://remote-input/"
                + quote(relative, safe="/")
            ),
            "digest": digest,
            "bytes": len(data),
        },
    )


@app.get("/mcp/artifacts")
def list_remote_mcp_artifacts(
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    root = _remote_output_root(tenant.tenant_id)
    root.mkdir(parents=True, exist_ok=True)
    files = [
        {
            "path": path.relative_to(root).as_posix(),
            "bytes": path.stat().st_size,
            "modified_at": path.stat().st_mtime,
        }
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    ][:1000]
    return {
        "files": files,
        "total": len(files),
        "root_uri": "stonebot://remote-artifacts/",
    }


@app.get("/mcp/artifacts/{artifact_path:path}")
def download_remote_mcp_artifact(
    artifact_path: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> FileResponse:
    root = _remote_output_root(tenant.tenant_id).resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = (root / artifact_path).resolve()
    if path != root and root not in path.parents:
        raise HTTPException(status_code=404, detail="artifact not found")
    if not path.is_file() or path.is_symlink():
        raise HTTPException(status_code=404, detail="artifact not found")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=path.name,
    )


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "%s %s -> %s %.1fms",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
    )
    return response


@app.post("/conversations", status_code=201)
def create_conversation(
    request: ConversationCreateRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _ensure_tenant_match(tenant, request.tenant_id)
    conversation = conversation_store.create(request.tenant_id)
    return JSONResponse(
        status_code=201,
        content=conversation.to_dict(),
    )


@app.get("/conversations")
def list_conversations(
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    return {
        "conversations": [
            conversation.to_dict()
            for conversation in conversation_store.list(tenant.tenant_id)
        ]
    }


@app.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    conversation = conversation_store.get(tenant.tenant_id, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return conversation.to_dict()


@app.get("/conversations/{conversation_id}/artifacts")
def get_conversation_artifacts(
    conversation_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    conversation = conversation_store.get(tenant.tenant_id, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    if not conversation.job_id:
        return {"job_id": None, "artifacts": {}}
    _require_job_tenant(conversation.job_id, tenant)
    try:
        status = manager.get(conversation.job_id).status()
    except JobStateError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "job_id": conversation.job_id,
        "artifacts": status.get("artifacts") or {},
        "session_artifacts": status.get("session_artifacts") or {},
    }


@app.post("/conversations/{conversation_id}/messages", status_code=201)
def add_conversation_message(
    conversation_id: str,
    request: ConversationMessageRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    message = conversation_store.add_message(
        tenant.tenant_id,
        conversation_id,
        role=request.role,
        content=request.content,
        attachments=request.attachments,
        parameters=request.parameters,
    )
    if message is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return JSONResponse(status_code=201, content=message.__dict__)


@app.post("/conversations/{conversation_id}/respond", status_code=202)
def respond_to_conversation(
    conversation_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    conversation = conversation_store.get(tenant.tenant_id, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")

    messages = [
        {
            "role": message.role,
            "content": message.content,
            "attachments": message.attachments,
            "parameters": message.parameters,
        }
        for message in conversation.messages
    ]
    attachments = [
        attachment
        for message in conversation.messages
        for attachment in message.attachments
    ]
    latest_parameters: dict[str, Any] = {}
    for message in reversed(conversation.messages):
        if message.role == "user" and message.parameters:
            latest_parameters = dict(message.parameters)
            break

    structured_create_ready = (
        not conversation.job_id
        and latest_parameters.get("width_mm") is not None
        and latest_parameters.get("height_mm") is not None
    )
    if structured_create_ready:
        intent = {
            "action": "create_job",
            **latest_parameters,
        }
    else:
        try:
            intent = ConversationPlanner().plan(
                messages,
                attachments=attachments,
            )
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if intent.get("action") == "create_job":
        intent.update(
            {
                key: value
                for key, value in latest_parameters.items()
                if key in JOB_PARAMETER_KEYS
            }
        )
    if intent.get("action") == "correct_drawing":
        if latest_parameters.get("target_ids") is not None:
            intent["target_ids"] = [
                str(item)
                for item in latest_parameters.get("target_ids", [])
            ]
        if latest_parameters.get("feedback_scope") is not None:
            intent["feedback_scope"] = str(
                latest_parameters.get("feedback_scope")
            )
    elif (
        intent.get("action") == "confirm_job"
        and latest_parameters.get("feedback_scope") is not None
    ):
        intent["feedback_scope"] = str(
            latest_parameters.get("feedback_scope")
        )

    action = intent["action"]
    required_role = _CONVERSATION_ACTION_ROLES.get(action)
    if required_role:
        _require_role(tenant, required_role)
    try:
        if action == "create_job":
            dxf_path = intent.get("dxf_path") or _latest_attachment_path(
                conversation
            )
            if not dxf_path:
                raise HTTPException(status_code=400, detail="dxf_path is required")
            request_payload: dict[str, Any] = {
                "dxf_path": str(dxf_path),
                "tenant_id": tenant.tenant_id,
                "width_mm": float(intent["width_mm"]),
                "height_mm": float(intent["height_mm"]),
                "allow_shared_edge": bool(
                    intent.get("allow_shared_edge", True)
                ),
                "unit": intent.get("unit", "metric"),
                "provider": intent.get("provider", "queue"),
                "trials": int(intent.get("trials", 1)),
                "seed": int(intent.get("seed", 0)),
                "budget": float(intent.get("budget", 0.0)),
                "quick": bool(intent.get("quick", True)),
                "pairing": bool(intent.get("pairing", False)),
                "beam": bool(intent.get("beam", True)),
                "compress": bool(intent.get("compress", True)),
                "rect_fast": bool(intent.get("rect_fast", True)),
                "low_fill_rework": bool(
                    intent.get("low_fill_rework", False)
                ),
                "low_fill_threshold": float(
                    intent.get("low_fill_threshold", 0.6)
                ),
                "candidate_mode": str(intent.get("candidate_mode", "bbox")),
                "skip_unnumbered": bool(
                    intent.get("skip_unnumbered", False)
                ),
            }
            if intent.get("profile") is not None:
                request_payload["profile"] = intent["profile"]
            for key in (
                "thickness_mm",
                "usable_width_mm",
                "usable_height_mm",
                "oversize_width_mm",
                "oversize_height_mm",
                "kerf_mm",
                "circular_saw_diameter_mm",
                "saw_plunge_extra_mm",
                "saw_safety_margin_mm",
                "target_sheet_count",
            ):
                if intent.get(key) is not None:
                    request_payload[key] = intent[key]
            for key in (
                "oversize_enabled",
                "oversize_mode",
                "free_rotation",
                "usable_includes_oversize",
                "circular_saw_enabled",
                "rotation_degrees",
                "process",
                "uniform_sheet_mode",
                "cad_output_profile",
            ):
                if intent.get(key) is not None:
                    request_payload[key] = intent[key]
            if intent.get("beam_width") is not None:
                request_payload["beam_width"] = intent["beam_width"]
            request = JobCreateRequest(**request_payload)
            runtime = manager.create(request, run_in_background=True)
            conversation_store.set_job_id(
                tenant.tenant_id,
                conversation_id,
                runtime.session_id,
            )
            assistant_content = (
                f"已创建识图排板任务 {runtime.session_id}，"
                f"当前阶段：{runtime.session.current_stage}"
            )
            result_payload = runtime.status()
        elif action == "review_job":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            result_payload = manager.review(
                job_id,
                max_reductions=int(intent.get("max_reductions", 1)),
            )
            assistant_content = (
                f"回看完成：{result_payload.get('original_total_sheets')} -> "
                f"{result_payload.get('reduced_total_sheets')} 张板"
            )
        elif action == "get_job":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            result_payload = manager.get(job_id).status()
            assistant_content = f"当前任务状态：{result_payload.get('stage')}"
        elif action == "confirm_job":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            runtime = manager.confirm(
                job_id,
                str(intent.get("decision", "")),
                feedback_scope=FeedbackScope(
                    str(intent.get("feedback_scope", "project"))
                ),
            )
            result_payload = runtime.status()
            assistant_content = (
                f"已确认任务 {job_id}，当前阶段："
                f"{result_payload.get('stage')}"
            )
        elif action == "run_job":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            runtime = manager.run(job_id)
            result_payload = runtime.status()
            assistant_content = (
                f"已继续任务 {job_id}，当前阶段："
                f"{result_payload.get('stage')}"
            )
        elif action == "correct_drawing":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            runtime = manager.get(job_id)
            plan = CorrectionPlanner().plan(
                str(intent["instruction"]),
                context=build_correction_context(runtime.context),
                target_ids=[
                    str(item)
                    for item in intent.get("target_ids", [])
                ],
            )
            feedback_scope = FeedbackScope(
                str(intent.get("feedback_scope", "project"))
            )
            if hasattr(plan, "model_copy"):
                plan = plan.model_copy(update={"feedback_scope": feedback_scope})
            else:
                plan.feedback_scope = feedback_scope
            correction = manager.correct(job_id, plan)
            result_payload = runtime.status()
            result_payload["correction"] = correction
            assistant_content = (
                f"已重新生成原位DXF第 {correction.get('revision')} 版，"
                "请继续检查或确认。"
            )
        elif action == "cancel_job":
            job_id = _resolve_conversation_job(conversation, intent, tenant)
            runtime = manager.cancel(job_id)
            result_payload = runtime.status()
            assistant_content = f"已取消任务 {job_id}"
        else:
            raise HTTPException(status_code=400, detail="unsupported action")
    except (JobStateError, LLMError, TenantError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    conversation_store.add_message(
        tenant.tenant_id,
        conversation_id,
        role="assistant",
        content=assistant_content,
    )
    return JSONResponse(
        status_code=202,
        content={
            "conversation_id": conversation_id,
            "intent": intent,
            "result": result_payload,
        },
    )


@app.post("/inputs/{filename}", status_code=201)
async def upload_input(
    filename: str,
    request: Request,
    tenant_id: str = "default",
    project_id: str = "uploads",
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _ensure_tenant_match(tenant, tenant_id)
    safe_name = _safe_upload_name(filename)
    data = await request.body()
    limits = DXFInputLimits()
    if len(data) > limits.max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"file size exceeds {limits.max_bytes} bytes",
        )

    digest = content_digest(data)
    try:
        path, object_ref = manager.store_input(
            tenant_id,
            project_id,
            safe_name,
            data,
        )
    except TenantError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    violations = check_dxf_file(path, limits)
    if violations:
        path.unlink(missing_ok=True)
        manager.object_store.delete(str(object_ref["key"]))
        raise HTTPException(status_code=400, detail="; ".join(violations))

    return JSONResponse(
        status_code=201,
        content={
            "dxf_path": str(path),
            "object_key": object_ref["key"],
            "bytes": len(data),
            "digest": digest,
        },
    )


@app.post("/texture-assets/{filename}", status_code=201)
async def upload_texture_asset(
    filename: str,
    request: Request,
    tenant_id: str = "default",
    project_id: str = "uploads",
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _ensure_tenant_match(tenant, tenant_id)
    safe_name = _safe_texture_asset_name(filename)
    data = await request.body()
    if len(data) > 256 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail="texture asset exceeds 256 MiB",
        )
    try:
        path, object_ref = manager.store_texture_asset(
            tenant_id,
            project_id,
            safe_name,
            data,
        )
    except (TenantError, JobStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(
        status_code=201,
        content={
            "path": str(path),
            "object_key": object_ref["key"],
            "bytes": len(data),
            "digest": content_digest(data),
        },
    )


@app.post("/jobs", status_code=202)
def create_job(
    request: JobCreateRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _ensure_tenant_match(tenant, request.tenant_id)
    try:
        runtime = manager.create(request)
    except NestingConfigurationError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            },
        ) from exc
    except (LLMError, TenantError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=runtime.status())


@app.get("/jobs")
def list_jobs(
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    catalog = _unified_jobs()
    return {
        "jobs": (
            catalog.list_jobs(tenant.tenant_id)
            if catalog is not None
            else manager.list_jobs(tenant.tenant_id)
        )
    }


@app.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_job_tenant(job_id, tenant)
    try:
        catalog = _unified_jobs()
        return (
            catalog.status(job_id, tenant.tenant_id)
            if catalog is not None
            else {
                **manager.get(job_id).status(),
                "source": "rest",
                "tenant_id": tenant.tenant_id,
            }
        )
    except (JobStateError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/events")
def stream_job_events(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> StreamingResponse:
    _require_job_tenant(job_id, tenant)
    catalog = _unified_jobs()
    source = _job_source(job_id, tenant.tenant_id)

    def event_stream():
        if source == "mcp" and catalog is not None:
            yield format_sse(
                {
                    "event": "job_snapshot",
                    "data": catalog.status(job_id, tenant.tenant_id),
                }
            )
            return
        try:
            manager.get(job_id)
        except JobStateError:
            return
        for event in manager.iter_job_events(job_id):
            yield format_sse(event)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/jobs/{job_id}/tasks")
def list_job_tasks(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_job_tenant(job_id, tenant)
    if _job_source(job_id, tenant.tenant_id) == "mcp":
        return {"job_id": job_id, "tasks": []}
    try:
        manager.get(job_id)
    except JobStateError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "job_id": job_id,
        "tasks": manager.list_tasks(job_id),
    }


@app.post("/jobs/{job_id}/tasks/{task_id}/retry", status_code=202)
def retry_job_task(
    job_id: str,
    task_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    if _job_source(job_id, tenant.tenant_id) == "mcp":
        raise HTTPException(
            status_code=409,
            detail="MCP jobs execute tools directly and have no REST task row",
        )
    try:
        task = manager.retry_task(job_id, task_id)
    except JobStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=task)


@app.get("/jobs/{job_id}/artifacts/{artifact_name}")
def download_artifact(
    job_id: str,
    artifact_name: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> Response:
    _require_job_tenant(job_id, tenant)
    try:
        catalog = _unified_jobs()
        data, filename = (
            catalog.artifact_bytes(
                job_id,
                artifact_name,
                tenant.tenant_id,
            )
            if catalog is not None
            else manager.get_artifact_bytes(job_id, artifact_name)
        )
    except (JobStateError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    safe_filename = _safe_download_name(filename)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_filename}"',
        },
    )


@app.get("/jobs/{job_id}/drawing-preview")
def get_drawing_preview(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    if _job_source(job_id, tenant.tenant_id) == "mcp":
        raise HTTPException(
            status_code=409,
            detail="MCP job preview is available through its MCP artifact/resource endpoints",
        )
    try:
        runtime = manager.get(job_id)
        return build_drawing_preview(runtime.context)
    except (JobStateError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/corrections")
def correct_job(
    job_id: str,
    request: CorrectionRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    catalog = _unified_jobs()
    if (
        catalog is not None
        and catalog.source_for_job(job_id, tenant.tenant_id) == "mcp"
    ):
        service = catalog.mcp_service(tenant.tenant_id)
        try:
            if request.operations:
                plan = CorrectionPlan(
                    instruction=request.instruction,
                    operations=request.operations,
                    feedback_scope=request.feedback_scope,
                )
            else:
                context = service.list_correction_targets(
                    {"job_id": job_id, "limit": 200}
                )
                plan = CorrectionPlanner().plan(
                    request.instruction,
                    context=context,
                    target_ids=request.target_ids,
                )
            correction = service.correct_drawing(
                {
                    "job_id": job_id,
                    "plan": plan.model_dump(mode="json"),
                }
            )
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (StonebotProtocolError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            **service.job_status({"job_id": job_id}),
            "correction": correction,
        }
    runtime = manager.get(job_id)
    try:
        if request.operations:
            plan = CorrectionPlan(
                instruction=request.instruction,
                operations=request.operations,
                feedback_scope=request.feedback_scope,
            )
        else:
            plan = CorrectionPlanner().plan(
                request.instruction,
                context=build_correction_context(runtime.context),
                target_ids=request.target_ids,
            )
            plan = plan.model_copy(
                update={"feedback_scope": request.feedback_scope}
            )
        correction = manager.correct(job_id, plan)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (JobStateError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = runtime.status()
    payload["correction"] = correction
    return payload


@app.post("/jobs/{job_id}/confirm")
def confirm_job(
    job_id: str,
    request: ConfirmationRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    catalog = _unified_jobs()
    if (
        catalog is not None
        and catalog.source_for_job(job_id, tenant.tenant_id) == "mcp"
    ):
        service = catalog.mcp_service(tenant.tenant_id)
        status = service.job_status({"job_id": job_id})
        stage = str(status.get("stage") or "")
        try:
            if stage == "audited":
                result = service.confirm_drawing(
                    {"job_id": job_id, "decision": request.decision}
                )
            elif stage == "nested_reported":
                result = service.confirm_nesting(
                    {"job_id": job_id, "decision": request.decision}
                )
            elif stage == "postprocess_confirmed":
                result = service.finalize_job(
                    {
                        "job_id": job_id,
                        "decision": request.decision,
                        "output_directory": request.output_directory,
                        "overwrite": request.overwrite,
                        "include_material_summary": (
                            request.include_material_summary
                        ),
                    }
                )
            else:
                raise StonebotProtocolError(
                    "NO_CONFIRMATION_GATE",
                    f"当前阶段 {stage} 没有可确认的门。",
                )
        except StonebotProtocolError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc
        return JSONResponse(status_code=202, content=result)
    try:
        runtime = manager.confirm(
            job_id,
            request.decision,
            feedback_scope=request.feedback_scope,
        )
    except JobStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=runtime.status())


@app.post("/jobs/{job_id}/run", status_code=202)
def run_job(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    if _job_source(job_id, tenant.tenant_id) == "mcp":
        raise HTTPException(
            status_code=409,
            detail="MCP jobs advance through an explicit MCP gate tool",
        )
    try:
        runtime = manager.run(job_id)
    except JobStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=runtime.status())


@app.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    try:
        catalog = _unified_jobs()
        return (
            catalog.cancel(job_id, tenant.tenant_id)
            if catalog is not None
            else manager.cancel(job_id).status()
        )
    except (JobStateError, KeyError, StonebotProtocolError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/review", status_code=202)
def review_job(
    job_id: str,
    request: ReviewRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    try:
        manager.get(job_id)
    except JobStateError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    manager._enqueue_action(
        "review_job",
        {
            "job_id": job_id,
            "max_reductions": request.max_reductions,
        },
    )
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job_id,
            "status": "review_queued",
        },
    )


@app.post("/jobs/{job_id}/textures", status_code=202)
def generate_job_textures(
    job_id: str,
    request: TextureGenerationRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> JSONResponse:
    _require_role(tenant, "operator")
    _require_job_tenant(job_id, tenant)
    try:
        runtime = manager.get(job_id)
    except JobStateError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if runtime.session.stage != WorkflowStage.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail="texture generation requires a completed job",
        )
    pattern_path = Path(request.pattern_manifest_path).expanduser()
    if not pattern_path.is_file():
        raise HTTPException(
            status_code=400,
            detail=f"texture pattern manifest not found: {pattern_path}",
        )
    task = manager._enqueue_action(
        "generate_texture_job",
        {
            "job_id": job_id,
            "pattern_manifest_path": str(pattern_path.resolve()),
            "image_reference_mode": request.image_reference_mode,
            "archive": request.archive,
        },
    )
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job_id,
            "status": "texture_generation_queued",
            "task": task,
        },
    )


@app.get("/admin/recognition-model/status")
def recognition_model_admin_status(
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "admin")
    return recognition_admin_status(manager.root)


@app.get("/admin/recognition-model/audit")
def recognition_model_admin_audit(
    limit: int = 100,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "admin")
    return {"events": list_admin_audit(manager.root, limit=min(max(limit, 1), 1000))}

@app.get("/admin/recognition-model/audit/export")
def export_recognition_model_admin_audit(
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> Response:
    _require_role(tenant, "admin")
    path = audit_log_path(manager.root)
    data = path.read_bytes() if path.exists() else b""
    return Response(content=data, media_type="application/x-ndjson", headers={"Content-Disposition": 'attachment; filename="recognition-model-audit.jsonl"'})

@app.post("/admin/recognition-model/operations")
def run_recognition_model_operations(
    request: AdminOperationRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
):
    _require_role(tenant, "admin")
    parameters = request.model_dump(mode="json")
    if request.dry_run:
        try:
            result = run_admin_operations(
                manager.root,
                tenant_id=request.tenant_id,
                dry_run=True,
                activate=request.activate,
                apply_retention=request.apply_retention,
                force=request.force,
            )
            append_admin_audit(
                manager.root,
                actor_tenant=tenant.tenant_id,
                action="operations_dry_run",
                status="success",
                details=parameters,
            )
            return result
        except Exception as exc:
            append_admin_audit(
                manager.root,
                actor_tenant=tenant.tenant_id,
                action="operations_dry_run",
                status="failed",
                details={**parameters, "error": str(exc)},
            )
            raise

    def _run_background_operations() -> None:
        try:
            run_admin_operations(
                manager.root,
                tenant_id=request.tenant_id,
                dry_run=False,
                activate=request.activate,
                apply_retention=request.apply_retention,
                force=request.force,
            )
            append_admin_audit(
                manager.root,
                actor_tenant=tenant.tenant_id,
                action="operations_run",
                status="success",
                details=parameters,
            )
        except Exception as exc:
            append_admin_audit(
                manager.root,
                actor_tenant=tenant.tenant_id,
                action="operations_run",
                status="failed",
                details={**parameters, "error": str(exc)},
            )

    thread = threading.Thread(
        target=_run_background_operations,
        daemon=True,
        name="recognition-model-admin-operation",
    )
    thread.start()
    return JSONResponse(
        status_code=202,
        content={"status": "started"},
    )


@app.post("/admin/recognition-model/rollback")
def rollback_recognition_model_version(
    request: ModelRollbackRequest,
    tenant: TenantAuth = Depends(get_authenticated_tenant),
) -> dict[str, Any]:
    _require_role(tenant, "admin")
    try:
        result = rollback_recognition_model(manager.root, request.version)
        append_admin_audit(
            manager.root,
            actor_tenant=tenant.tenant_id,
            action="model_rollback",
            status="success",
            details=result,
        )
        return result
    except ValueError as exc:
        append_admin_audit(
            manager.root,
            actor_tenant=tenant.tenant_id,
            action="model_rollback",
            status="failed",
            details={"version": request.version, "error": str(exc)},
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc

if PORTAL_ADMIN_DIR.exists():
    app.mount("/admin", StaticFiles(directory=PORTAL_ADMIN_DIR, html=True), name="portal-admin")
if PORTAL_NESTING_DIR.exists():
    app.mount("/", StaticFiles(directory=PORTAL_NESTING_DIR, html=True), name="portal-nesting")
