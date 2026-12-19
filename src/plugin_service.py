"""Business-level service used by the Agent plugin and MCP transport.

The service keeps the existing AgentRuntime and WorkflowSession as the source
of truth.  It only translates stable Agent-friendly commands into those
deterministic workflows, and deliberately does not duplicate geometry or
nesting algorithms.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.agent_contract import agent_contract
from src.agent_loop import AgentLoopResult
from src.agent_runtime import AgentRuntime
from src.capability_gap_store import (
    CapabilityGapError,
    CapabilityGapStore,
    build_development_environment,
    capability_gap_id,
    file_sha256,
)
from src.constraints import PROFILE_MIN_SHEETS, PROFILES
from src.correction_contracts import CorrectionPlan
from src.drawing_corrections import build_correction_context
from src.drawing_profile import (
    ambiguous_profile_candidates,
    analyze_drawing,
    load_profiles,
    rank_profiles,
)
from src.nesting_contracts import (
    CircularSawPolicy,
    OversizeMode,
    ProcessPolicy,
    SheetSpec,
)
from src.nesting_config import (
    NestingConfigurationError,
    normalize_nesting_config,
)
from src.nesting_reproduction import (
    ReproductionError,
    run_workbook_nesting,
)
from src.offline_license import OfflineLicenseRequired
from src.ontology_contracts import (
    CapabilityGap,
    EvidenceRecord,
    FailureCode,
)
from src.plugin_context import (
    context_snapshot as build_context_snapshot,
    save_context_snapshot,
    restore_context_snapshot,
)
from src.plugin_delivery import (
    choose_directory_dialog,
    deliver_dxf_artifacts,
    deliver_numbered_dxf,
    export_word_report,
    resolve_output_directory,
)
from src.profile_paths import load_merged_profiles
from src.profile_paths import user_profiles_dir
from src.profile_proposal import propose_profile, register_profile
from src.plugin_protocol import (
    MCP_CONTRACT_VERSION,
    PLUGIN_VERSION,
    SCHEMA_VERSION,
    next_actions,
)
from src.rule_contracts import RuleBinding, RuleVersion
from src.rule_gates import validate_nesting_parameters
from src.rule_registry import (
    DEFAULT_RULE_REGISTRY,
    RuleSetRegistry,
    validate_rule_snapshot,
)
from src.layout_adjustment import propagate_adjusted_layout
from src.licensing import (
    LicenseGuard,
    LicenseRequiredError,
    ProductionAuthorization,
)
from src.saw_audit import audit_nested_saw_clearance
from src.saw_repair import repair_nested_saw_clearance
from src.profile_learning import (
    accept_profile_patch,
    list_profile_overrides,
    list_profile_patches,
    load_profile_patch,
    matching_profile_override,
    override_root_for_project,
    propose_profile_patches,
    reject_profile_patch,
    review_profile_patch,
    rollback_profile_override,
)
from src.session_store import WorkflowSessionStore
from src.slab_texture import generate_textured_package
from src.spec_group_dxf import write_spec_group_dxf
from src.spec_group_extraction import (
    ContainedSpecGroupConfig,
    extract_contained_spec_groups,
)
from src.task_capsule import (
    create_task_capsule,
    extract_task_capsule,
    inspect_task_capsule,
    remap_json_paths,
)
from src.unified_job_store import UnifiedJobStore
from src.units import UnitSystem
from src.workflow_session import WorkflowSession, WorkflowStage


PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")
_GATE_BY_STAGE = {
    WorkflowStage.AUDITED.value: "drawing",
    WorkflowStage.NESTED_REPORTED.value: "nesting",
    WorkflowStage.POSTPROCESS_CONFIRMED.value: "final",
}
_NEXT_ACTION_BY_STAGE = {
    WorkflowStage.AUDITED.value: "stonebot_advance_until_gate",
    WorkflowStage.NESTED_REPORTED.value: "stonebot_advance_until_gate",
    WorkflowStage.POSTPROCESS_CONFIRMED.value: (
        "stonebot_choose_output_directory"
    ),
    WorkflowStage.BLOCKED.value: "stonebot_job_status",
    WorkflowStage.CANCELLED.value: "stonebot_job_status",
    WorkflowStage.COMPLETED.value: "stonebot_job_status",
}


class StonebotProtocolError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        allowed_actions: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.allowed_actions = allowed_actions or []

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "allowed_actions": self.allowed_actions,
            },
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_id(value: str, fallback: str) -> str:
    safe = _SAFE_ID.sub("_", value).strip("._")
    return safe or fallback


def _guided_state_fields(
    stage: str,
    *,
    nesting_configured: bool = True,
) -> dict[str, Any]:
    """Return the one pending human gate and the unique next tool."""
    next_action = _NEXT_ACTION_BY_STAGE.get(stage)
    if stage == WorkflowStage.AUDITED.value and not nesting_configured:
        next_action = "stonebot_configure_nesting"
    return {
        "workflow": "audit_nest",
        "current_gate": _GATE_BY_STAGE.get(stage),
        "next_action": next_action,
    }


class PluginJobService:
    """File-scoped plugin job facade around AgentRuntime."""

    def __init__(
        self,
        data_root: str | Path | None = None,
        *,
        directory_picker: Callable[[str], str | None] | None = None,
        license_guard: LicenseGuard | None = None,
        unified_job_store: UnifiedJobStore | None = None,
        rule_registry: RuleSetRegistry | None = None,
    ) -> None:
        configured = os.environ.get("STONEBOT_MCP_DATA_ROOT")
        self.data_root = Path(
            data_root
            or configured
            or PROJECT_ROOT / "output" / "mcp_jobs"
        ).resolve()
        self.jobs_root = self.data_root / "jobs"
        self.jobs_root.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, AgentRuntime] = {}
        self._manifests: dict[str, dict[str, Any]] = {}
        self._directory_picker = directory_picker or choose_directory_dialog
        self.license_guard = license_guard
        self.unified_job_store = unified_job_store
        self.rule_registry = rule_registry or DEFAULT_RULE_REGISTRY

    # ------------------------------------------------------------------
    # Public tool methods
    # ------------------------------------------------------------------

    def propose_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        dxf_path = Path(str(args.get("dxf_path") or "")).expanduser().resolve()
        if not dxf_path.is_file() or dxf_path.suffix.lower() != ".dxf":
            raise StonebotProtocolError(
                "DXF_INPUT_INVALID",
                "stonebot_propose_profile 需要存在的 .dxf 文件。",
            )
        name = str(args.get("name") or dxf_path.stem).strip()
        try:
            proposal = propose_profile(dxf_path, name=name)
        except Exception as exc:
            raise StonebotProtocolError(
                "PROFILE_PROPOSAL_FAILED",
                f"画像提议失败: {exc}",
                allowed_actions=["stonebot_propose_profile"],
            ) from exc
        drafts_dir = self.data_root / "profile_drafts"
        drafts_dir.mkdir(parents=True, exist_ok=True)
        draft_path = drafts_dir / f"{_safe_id(name, 'profile')}.json"
        draft_path.write_text(
            json.dumps(proposal.draft, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        payload = asdict(proposal)
        payload.update(
            {
                "ok": True,
                "draft_path": str(draft_path),
                "draft": proposal.draft,
                "confirmation_required": True,
                "next_actions": ["stonebot_register_profile"],
            }
        )
        return payload

    def register_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        dxf_path = Path(str(args.get("dxf_path") or "")).expanduser().resolve()
        draft_path = Path(
            str(args.get("draft_path") or "")
        ).expanduser().resolve()
        if not dxf_path.is_file() or dxf_path.suffix.lower() != ".dxf":
            raise StonebotProtocolError(
                "DXF_INPUT_INVALID",
                "stonebot_register_profile 需要存在的 .dxf 文件。",
            )
        if not draft_path.is_file():
            raise StonebotProtocolError(
                "PROFILE_DRAFT_MISSING",
                "必须先调用 stonebot_propose_profile 生成草稿。",
            )
        if not bool(args.get("confirmed", False)):
            raise StonebotProtocolError(
                "PROFILE_CONFIRMATION_REQUIRED",
                "登记画像前必须由用户明确确认，并传 confirmed=true。",
            )
        try:
            result = register_profile(
                dxf_path,
                draft_path,
                force=bool(args.get("force", False)),
                profiles_root=user_profiles_dir(),
            )
        except (ValueError, FileExistsError) as exc:
            raise StonebotProtocolError(
                "PROFILE_REGISTRATION_FAILED",
                f"画像登记失败: {exc}",
                allowed_actions=["stonebot_propose_profile"],
            ) from exc
        result = dict(result)
        result.update(
            {
                "ok": True,
                "profiles_root": str(user_profiles_dir()),
                "next_actions": ["stonebot_analyze_drawing"],
            }
        )
        return result

    def analyze_drawing(self, args: dict[str, Any]) -> dict[str, Any]:
        dxf_path = Path(str(args.get("dxf_path") or "")).expanduser()
        if not dxf_path.exists():
            raise StonebotProtocolError(
                "DXF_NOT_FOUND",
                f"DXF 文件不存在: {dxf_path}",
                allowed_actions=["stonebot_analyze_drawing"],
            )
        if dxf_path.suffix.casefold() != ".dxf":
            raise StonebotProtocolError(
                "INVALID_INPUT_FORMAT",
                "当前插件只接受 DXF 图纸，请先在 CAD 中导出 DXF。",
                allowed_actions=["stonebot_analyze_drawing"],
            )

        dxf_path = dxf_path.resolve()
        tenant_id = str(args.get("tenant_id") or "default")
        project_id = str(args.get("project_id") or dxf_path.stem)
        safe_tenant = _safe_id(tenant_id, "default")
        safe_project = _safe_id(project_id, "project")
        override = matching_profile_override(
            dxf_path,
            override_root_for_project(
                self.data_root,
                safe_tenant,
                safe_project,
            ),
        )
        if override is None:
            fingerprint: dict[str, Any] | None = None
            profiles = []
            ranked = []
            try:
                fingerprint = analyze_drawing(dxf_path)
                profiles = load_merged_profiles()
                ranked = rank_profiles(fingerprint, profiles)
                ambiguity = ambiguous_profile_candidates(
                    fingerprint,
                    ranked,
                )
            except Exception:  # noqa: BLE001 - preflight is fail-open
                ambiguity = None
            if ambiguity is not None:
                details = dict(ambiguity.details)
                try:
                    recorded = self._record_ambiguous_profile_gap(
                        dxf_path=dxf_path,
                        tenant_id=tenant_id,
                        project_id=project_id,
                        fingerprint=fingerprint,
                        profiles=profiles,
                        ranked=ranked,
                        ambiguity=ambiguity,
                    )
                    details.update(
                        {
                            "gap_id": recorded.gap_id,
                            "capability_gap": recorded.model_dump(
                                mode="json"
                            ),
                            "reproduction_bundle_action": (
                                "stonebot_export_capability_gap"
                            ),
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - never mask ambiguity
                    details["capability_gap_record_error"] = (
                        f"{type(exc).__name__}: {exc}"
                    )
                raise StonebotProtocolError(
                    "ambiguous_profile",
                    str(ambiguity),
                    details=details,
                    allowed_actions=[
                        "stonebot_analyze_drawing",
                        "stonebot_export_capability_gap",
                    ],
                )
        active_rule = self.rule_registry.active()
        rule_binding = self.rule_registry.bind(
            active_rule.ruleset_id,
            active_rule.version,
        )
        job_id = f"stonebot-{uuid.uuid4().hex}"
        output_dir = self.jobs_root / job_id / "run"
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "job_id": job_id,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "dxf_path": str(dxf_path),
            "output_dir": str(output_dir),
            "initial": {
                "skip_unnumbered": bool(args.get("skip_unnumbered", False)),
                "cold_start": bool(args.get("cold_start", False)),
                "use_template": bool(args.get("use_template", False)),
            },
            "rules": self.rule_registry.snapshot_for(rule_binding),
            "nesting": None,
            "nesting_configured": False,
            "correction_plans": [],
            "context_snapshot_version": 1,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "stage": WorkflowStage.UPLOADED.value,
        }
        self._manifests[job_id] = manifest
        runtime = self._make_runtime(manifest)
        if override is not None:
            profile_override, meta = override
            runtime.context.drawing_profile_override = profile_override
            runtime.context.drawing_profile_source = (
                f"project_override:{meta['patch_id']}"
            )
        self._jobs[job_id] = runtime
        self._save_manifest(manifest)

        runtime.run_next()
        self._sync_manifest(job_id, runtime)
        return self._public_state(runtime, manifest)

    def start_job(self, args: dict[str, Any]) -> dict[str, Any]:
        """Validate configuration and start one guided audit/nest job."""
        if bool(args.get("skip_unnumbered", False)):
            raise StonebotProtocolError(
                "NUMBERING_DECISION_REQUIRED",
                (
                    "新任务不再允许 skip_unnumbered=true；"
                    "未知编号必须由用户确认归属后才能进入排板。"
                ),
                allowed_actions=["stonebot_start_job"],
            )
        raw_nesting = args.get("nesting")
        if not isinstance(raw_nesting, dict):
            raise StonebotProtocolError(
                "NESTING_CONFIG_REQUIRED",
                "stonebot_start_job 必须提供完整 nesting 配置对象。",
                details={"required": ["width_mm", "height_mm", "process"]},
                allowed_actions=["stonebot_start_job"],
            )
        missing = [
            key
            for key in ("width_mm", "height_mm", "process")
            if raw_nesting.get(key) in (None, "")
        ]
        if missing:
            raise StonebotProtocolError(
                "NESTING_CONFIG_INCOMPLETE",
                "nesting 配置缺少必填字段: " + ", ".join(missing),
                details={"missing": missing},
                allowed_actions=["stonebot_start_job"],
            )
        try:
            normalized_nesting = self._normalize_nesting_config(
                raw_nesting,
                rule=self.rule_registry.active(),
            )
            profile = self._build_profile(normalized_nesting)
            self._build_sheet_spec(normalized_nesting)
            self._build_process_policy(normalized_nesting, profile)
        except StonebotProtocolError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise StonebotProtocolError(
                "INVALID_NESTING_CONFIG",
                f"nesting 配置无效: {exc}",
                allowed_actions=["stonebot_start_job"],
            ) from exc

        analysis_args = {
            key: args[key]
            for key in (
                "dxf_path",
                "tenant_id",
                "project_id",
                "cold_start",
                "use_template",
            )
            if key in args
        }
        analyzed = self.analyze_drawing(analysis_args)
        job_id = str(analyzed.get("job_id") or "").strip()
        if not job_id:
            return analyzed
        if not analyzed.get("ok") or analyzed.get("blocked"):
            analyzed.update(
                {
                    "workflow": "audit_nest",
                    "started_with": "stonebot_start_job",
                }
            )
            return analyzed
        try:
            state = self.configure_nesting(
                {"job_id": job_id, **raw_nesting}
            )
        except Exception:
            try:
                self.cancel_job(
                    {"job_id": job_id, "reason": "启动参数校验失败"}
                )
            except Exception:  # noqa: BLE001 - preserve original error
                pass
            raise
        state.update(
            {
                "started_with": "stonebot_start_job",
                "current_gate": "drawing",
                "next_action": "stonebot_advance_until_gate",
                "nesting_arguments": normalized_nesting,
            }
        )
        return state

    def generate_numbered_dxf(self, args: dict[str, Any]) -> dict[str, Any]:
        """Audit one DXF and save only its original-position numbered copy."""
        analysis_args = {
            key: args[key]
            for key in (
                "dxf_path",
                "tenant_id",
                "project_id",
                "cold_start",
            )
            if key in args
        }
        analyzed = self.analyze_drawing(analysis_args)
        job_id = str(analyzed.get("job_id") or "").strip()
        if not job_id:
            return analyzed
        if not analyzed.get("ok") or analyzed.get("blocked"):
            analyzed.update(
                {
                    "workflow": "numbered_dxf",
                    "delivery_status": "blocked",
                    "saved": False,
                    "canceled": False,
                    "confirmation_required": False,
                    "next_actions": [],
                }
            )
            return analyzed

        runtime, manifest = self._runtime_and_manifest(job_id)
        numbered_source = str(
            runtime.context.numbered_dxf_path or ""
        ).strip()
        if not numbered_source or not Path(numbered_source).is_file():
            raise StonebotProtocolError(
                "NUMBERED_DXF_NOT_GENERATED",
                "审图已完成，但原位编号 DXF 未生成，不能保存。",
                details={"job_id": job_id},
                allowed_actions=[
                    "stonebot_analyze_drawing",
                    "stonebot_job_status",
                ],
            )

        raw_output_directory = str(
            args.get("output_directory") or ""
        ).strip()
        used_picker = not raw_output_directory
        if used_picker:
            try:
                selected = self._directory_picker(
                    "选择 StoneBot 原位编号 DXF 的保存文件夹"
                )
            except Exception as exc:  # noqa: BLE001 - desktop boundary
                raise StonebotProtocolError(
                    "DIRECTORY_PICKER_UNAVAILABLE",
                    f"无法打开保存目录选择器: {exc}",
                    details={"job_id": job_id},
                    allowed_actions=[
                        "stonebot_generate_numbered_dxf",
                        "stonebot_job_status",
                    ],
                ) from exc
            if not selected:
                return {
                    **analyzed,
                    "workflow": "numbered_dxf",
                    "delivery_status": "cancelled",
                    "saved": False,
                    "canceled": True,
                    "numbered_dxf_ready": True,
                    "completed": False,
                    "confirmation_required": False,
                    "current_gate": None,
                    "next_action": "stonebot_generate_numbered_dxf",
                    "next_actions": ["stonebot_generate_numbered_dxf"],
                    "message": (
                        "用户取消了保存目录选择；原位编号 DXF 已生成但尚未交付，"
                        "可再次调用并选择目录。"
                    ),
                }
            raw_output_directory = str(selected)

        overwrite = bool(args.get("overwrite", False))
        source_path = Path(runtime.dxf_path)
        source_sha256 = (
            hashlib.sha256(source_path.read_bytes()).hexdigest()
            if source_path.is_file()
            else None
        )
        authorization = None
        if self.license_guard is not None:
            try:
                authorization = self.license_guard.begin_production(
                    job_id=job_id,
                    input_sha256=source_sha256,
                )
            except LicenseRequiredError as exc:
                raise StonebotProtocolError(
                    "LICENSE_REQUIRED",
                    "当前设备没有可用于生产交付的有效许可。",
                    details=exc.status.to_dict(),
                    allowed_actions=[
                        "stonebot_license_status",
                        "stonebot_job_status",
                    ],
                ) from exc

        try:
            delivered = deliver_numbered_dxf(
                numbered_source=numbered_source,
                output_directory=raw_output_directory,
                overwrite=overwrite,
            )
        except FileExistsError as exc:
            if self.license_guard is not None:
                self.license_guard.release_production(authorization)
            raise StonebotProtocolError(
                "OUTPUT_FILE_EXISTS",
                str(exc),
                details={
                    "job_id": job_id,
                    "output_directory": raw_output_directory,
                    "file_name": Path(numbered_source).name,
                },
                allowed_actions=["stonebot_generate_numbered_dxf"],
            ) from exc
        except Exception as exc:  # noqa: BLE001 - delivery boundary
            if self.license_guard is not None:
                self.license_guard.release_production(authorization)
            raise StonebotProtocolError(
                "OUTPUT_DELIVERY_FAILED",
                str(exc),
                details={
                    "job_id": job_id,
                    "output_directory": raw_output_directory,
                },
                allowed_actions=[
                    "stonebot_generate_numbered_dxf",
                    "stonebot_job_status",
                ],
            ) from exc

        if self.license_guard is not None and authorization is not None:
            try:
                self.license_guard.commit_production(authorization)
            except Exception as exc:  # noqa: BLE001 - licensing boundary
                manifest["license_usage_pending"] = {
                    "authorization_id": authorization.authorization_id,
                    "subscription": bool(authorization.subscription),
                    "error": str(exc),
                }

        artifact = Path(delivered["artifact"])
        output_sha256 = hashlib.sha256(
            artifact.read_bytes()
        ).hexdigest()
        delivered_at = _utc_now()
        manifest["numbered_delivery"] = {
            **delivered,
            "job_id": job_id,
            "source_dxf": str(source_path),
            "source_sha256": source_sha256,
            "output_sha256": output_sha256,
            "picker_used": used_picker,
            "overwrite": overwrite,
            "delivered_at": delivered_at,
        }
        manifest["workflow"] = "numbered_dxf"
        manifest["completed"] = True
        manifest["updated_at"] = delivered_at
        self._save_manifest(manifest)

        parts = runtime.context.parts or []
        numbered_count = sum(
            1
            for part in parts
            if str(getattr(part, "number", "") or "").strip()
        )
        return {
            **analyzed,
            "ok": True,
            "workflow": "numbered_dxf",
            "delivery_status": "saved",
            "saved": True,
            "canceled": False,
            "completed": True,
            "confirmation_required": False,
            "nesting_required": False,
            "current_gate": None,
            "next_action": "stonebot_job_status",
            "next_actions": [],
            "artifact": str(artifact),
            "artifacts": {"numbered_dxf": str(artifact)},
            "file_name": artifact.name,
            "output_directory": delivered["output_directory"],
            "sha256": output_sha256,
            "source_sha256": source_sha256,
            "picker_used": used_picker,
            "numbering": {
                "mode": "original_panel_labels",
                "total_parts": len(parts),
                "numbered_parts": numbered_count,
            },
            "message": (
                "原位编号 DXF 已生成并保存到用户选择的目录；"
                "未创建排板任务或排板 DXF。"
            ),
        }

    def _capability_gap_store(self, tenant_id: str) -> CapabilityGapStore:
        safe_tenant = _safe_id(tenant_id, "default")
        return CapabilityGapStore(
            self.data_root
            / "tenants"
            / safe_tenant
            / "capability_gaps"
        )

    def _record_ambiguous_profile_gap(
        self,
        *,
        dxf_path: Path,
        tenant_id: str,
        project_id: str,
        fingerprint: dict[str, Any] | None,
        profiles: list[Any],
        ranked: list[tuple[Any, float]],
        ambiguity: Any,
    ) -> CapabilityGap:
        input_digest = file_sha256(dxf_path)
        profile_by_name = {
            str(profile.name): (index, profile, score)
            for index, (profile, score) in enumerate(ranked)
        }
        fallback_profiles = {
            str(profile.name): profile for profile in profiles
        }
        candidate_profiles: list[dict[str, Any]] = []
        for candidate in ambiguity.candidates:
            name = str(candidate["profile"])
            ranked_item = profile_by_name.get(name)
            profile = (
                ranked_item[1]
                if ranked_item is not None
                else fallback_profiles.get(name)
            )
            candidate_profiles.append(
                {
                    "name": name,
                    "version": (
                        str(getattr(profile, "version", "") or "")
                    ),
                    "rank": (
                        ranked_item[0] + 1
                        if ranked_item is not None
                        else None
                    ),
                    "score": candidate["score"],
                    "fingerprint_similarity": candidate[
                        "fingerprint_similarity"
                    ],
                    "profile": (
                        asdict(profile) if profile is not None else None
                    ),
                }
            )
        safe_fingerprint = {
            key: value
            for key, value in (fingerprint or {}).items()
            if key != "path"
        }
        evidence = EvidenceRecord(
            evidence_id="ev-profile-ambiguity",
            kind="profile_ambiguity",
            description=str(ambiguity),
            metadata={
                "candidates": list(ambiguity.candidates),
                "score_margin": float(ambiguity.margin),
                "fingerprint": safe_fingerprint,
            },
        )
        failure_code = FailureCode.AMBIGUOUS_PROFILE.value
        gap_id = capability_gap_id(
            failure_code,
            input_digest,
            [evidence],
            candidate_profiles=candidate_profiles,
        )
        gap = CapabilityGap(
            gap_id=gap_id,
            drawing_id=f"drawing-{input_digest[:16]}",
            failure_code=FailureCode.AMBIGUOUS_PROFILE,
            message=str(ambiguity),
            capability_kind="profile",
            evidence=[evidence],
            input_digest=input_digest,
            next_actions=[
                "inspect_candidate_profiles",
                "export_reproduction_bundle",
                "resolve_ambiguity_in_isolated_development",
                "validate_and_publish_versioned_capability",
            ],
            metadata={
                "tenant_id": tenant_id,
                "project_id": project_id,
                "candidate_profiles": [
                    {
                        "name": item["name"],
                        "version": item["version"],
                        "score": item["score"],
                        "fingerprint_similarity": item[
                            "fingerprint_similarity"
                        ],
                    }
                    for item in candidate_profiles
                ],
                "export_tool": "stonebot_export_capability_gap",
            },
        )
        environment = {
            **build_development_environment(),
            "plugin_version": PLUGIN_VERSION,
            "mcp_contract_version": MCP_CONTRACT_VERSION,
        }
        store = self._capability_gap_store(tenant_id)
        recorded = store.record_gap(
            gap,
            source_path=dxf_path,
            candidate_profiles=candidate_profiles,
            environment=environment,
            reproduction_steps=[
                "在隔离开发工作区解包 reproduction bundle，不修改生产 Runtime。",
                "使用 input DXF 与 candidate_profiles 重现 ambiguous_profile。",
                "优先补充画像指纹或规则；确需代码能力时实现版本化策略并增加金标准。",
                "通过契约、回归、扰动与影子回放后，经人工批准发布能力包。",
            ],
        )
        return recorded["gap"]

    def export_capability_gap(self, args: dict[str, Any]) -> dict[str, Any]:
        """Export one recorded blocking gap as a code-free reproduction bundle."""
        gap_id = str(args.get("gap_id") or "").strip()
        if not gap_id:
            raise StonebotProtocolError(
                "CAPABILITY_GAP_ID_REQUIRED",
                "导出能力缺口前必须提供 gap_id。",
                allowed_actions=["stonebot_analyze_drawing"],
            )
        raw_destination = str(
            args.get("destination") or args.get("bundle_path") or ""
        ).strip()
        if not raw_destination:
            raise StonebotProtocolError(
                "CAPABILITY_GAP_DESTINATION_REQUIRED",
                "导出能力缺口必须提供 destination。",
                allowed_actions=["stonebot_export_capability_gap"],
            )
        tenant_id = str(args.get("tenant_id") or "default")
        store = self._capability_gap_store(tenant_id)
        try:
            exported = store.export_bundle(
                gap_id,
                raw_destination,
                overwrite=bool(args.get("overwrite", False)),
            )
        except FileExistsError as exc:
            raise StonebotProtocolError(
                "CAPABILITY_GAP_BUNDLE_EXISTS",
                f"复现包已存在: {exc}",
                details={
                    "gap_id": gap_id,
                    "destination": raw_destination,
                },
                allowed_actions=["stonebot_export_capability_gap"],
            ) from exc
        except FileNotFoundError as exc:
            if not store.gap_path(gap_id).exists():
                code = "CAPABILITY_GAP_NOT_FOUND"
                message = f"能力缺口记录不存在: {gap_id}"
            else:
                code = "CAPABILITY_GAP_SOURCE_MISSING"
                message = f"能力缺口的原始图纸不存在: {exc}"
            raise StonebotProtocolError(
                code,
                message,
                details={"gap_id": gap_id},
                allowed_actions=["stonebot_analyze_drawing"],
            ) from exc
        except CapabilityGapError as exc:
            raise StonebotProtocolError(
                "CAPABILITY_GAP_EXPORT_FAILED",
                str(exc),
                details={"gap_id": gap_id},
                allowed_actions=["stonebot_analyze_drawing"],
            ) from exc
        return {
            "ok": True,
            **exported,
            "next_actions": ["stonebot_analyze_drawing"],
        }

    def extract_spec_groups(self, args: dict[str, Any]) -> dict[str, Any]:
        """Preview or write a contained specification-group extraction DXF."""
        raw_path = str(args.get("dxf_path") or "").strip()
        if not raw_path:
            raise StonebotProtocolError(
                "DXF_PATH_REQUIRED",
                "必须提供 dxf_path。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        dxf_path = Path(raw_path).expanduser()
        if not dxf_path.exists():
            raise StonebotProtocolError(
                "DXF_NOT_FOUND",
                f"DXF 文件不存在: {dxf_path}",
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        if dxf_path.suffix.casefold() != ".dxf":
            raise StonebotProtocolError(
                "INVALID_INPUT_FORMAT",
                "当前只接受 DXF 输入。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        dxf_path = dxf_path.resolve()

        strategy = str(
            args.get("strategy") or "contained_spec_groups"
        ).strip()
        if strategy != "contained_spec_groups":
            raise StonebotProtocolError(
                "UNSUPPORTED_STRATEGY",
                f"不支持的规格组提取策略: {strategy}",
                details={"supported": ["contained_spec_groups"]},
                allowed_actions=["stonebot_extract_spec_groups"],
            )

        spec_code = str(args.get("spec_code") or "").strip()
        if not spec_code:
            raise StonebotProtocolError(
                "SPEC_CODE_REQUIRED",
                "必须提供 spec_code，例如 BUH 或 LH+BUH。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        raw_materials = args.get("materials") or []
        if isinstance(raw_materials, str):
            materials = [
                item.strip()
                for item in raw_materials.split(",")
                if item.strip()
            ]
        elif isinstance(raw_materials, list):
            materials = [
                str(item).strip()
                for item in raw_materials
                if str(item).strip()
            ]
        else:
            raise StonebotProtocolError(
                "INVALID_ARGUMENTS",
                "materials 必须是字符串数组或逗号分隔字符串。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )

        try:
            max_geometry = args.get("max_geometry_per_group")
            config = ContainedSpecGroupConfig(
                spec_code=spec_code,
                materials=tuple(materials),
                material_prefix=str(
                    args.get("material_prefix") or "材料："
                ),
                material_y_tolerance=float(
                    args.get("material_y_tolerance", 2.0)
                ),
                material_max_dx=float(
                    args.get("material_max_dx", 2500.0)
                ),
                geometry_max_area=float(
                    args.get("geometry_max_area", 5_000_000.0)
                ),
                min_geometry_per_group=int(
                    args.get("min_geometry_per_group", 1)
                ),
                max_geometry_per_group=(
                    int(max_geometry) if max_geometry is not None else None
                ),
            )
        except (TypeError, ValueError) as exc:
            raise StonebotProtocolError(
                "INVALID_ARGUMENTS",
                f"规格组提取参数无效: {exc}",
                allowed_actions=["stonebot_extract_spec_groups"],
            ) from exc
        if config.min_geometry_per_group < 1:
            raise StonebotProtocolError(
                "INVALID_ARGUMENTS",
                "min_geometry_per_group 必须大于等于 1。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        if (
            config.max_geometry_per_group is not None
            and config.max_geometry_per_group
            < config.min_geometry_per_group
        ):
            raise StonebotProtocolError(
                "INVALID_ARGUMENTS",
                "max_geometry_per_group 不能小于 min_geometry_per_group。",
                allowed_actions=["stonebot_extract_spec_groups"],
            )

        preview_only = bool(args.get("preview_only", True))
        try:
            extraction = extract_contained_spec_groups(
                dxf_path,
                config,
                preview_only=preview_only,
            )
        except Exception as exc:  # noqa: BLE001 - extraction boundary
            raise StonebotProtocolError(
                "SPEC_GROUP_EXTRACTION_FAILED",
                f"规格组提取失败: {exc}",
                details={"dxf_path": str(dxf_path)},
                allowed_actions=["stonebot_extract_spec_groups"],
            ) from exc

        if not extraction.groups:
            raise StonebotProtocolError(
                "NO_SPEC_GROUPS_FOUND",
                "没有提取到匹配的规格组。",
                details={
                    "spec_code": spec_code,
                    "materials": materials,
                    "issues": [
                        issue.to_dict()
                        for issue in extraction.issues[:20]
                    ],
                },
                allowed_actions=["stonebot_extract_spec_groups"],
            )

        material_counts: dict[str, int] = {}
        for group in extraction.groups:
            if group.material_code:
                material_counts[group.material_code] = (
                    material_counts.get(group.material_code, 0) + 1
                )
        panel_geometries = sum(
            1
            for group in extraction.groups
            for member in group.members
            if member.role == "panel"
        )
        groups_preview = [
            {
                "group_id": group.group_id,
                "spec_code": group.spec_code,
                "material_code": group.material_code,
                "container_handle": group.container_handle,
                "bounds": group.bounds,
                "panel_count": group.properties.get("panel_count", 0),
                "member_count": len(group.members),
                "evidence_count": len(group.evidence),
            }
            for group in extraction.groups[:20]
        ]
        issues = [issue.to_dict() for issue in extraction.issues[:50]]
        summary = {
            "groups": len(extraction.groups),
            "panel_geometries": panel_geometries,
            "material_counts": material_counts,
            "issue_count": len(extraction.issues),
            "spec_code": extraction.spec_code,
            "materials": list(extraction.materials),
        }
        response: dict[str, Any] = {
            "ok": True,
            "strategy": extraction.strategy_id,
            "strategy_version": extraction.strategy_version,
            "preview_only": preview_only,
            "preview_digest": extraction.output_digest,
            "approval_required": preview_only,
            "summary": summary,
            "groups_preview": groups_preview,
            "issues": issues,
            "next_actions": (
                ["stonebot_extract_spec_groups"] if preview_only else []
            ),
        }
        if preview_only:
            return response

        confirmed_digest = str(
            args.get("confirmed_preview_digest") or ""
        ).strip()
        if not confirmed_digest:
            raise StonebotProtocolError(
                "PREVIEW_CONFIRMATION_REQUIRED",
                "写入原位 DXF 前必须先展示预览并由用户确认；"
                "请提供 confirmed_preview_digest。",
                details={
                    "preview_digest": extraction.output_digest,
                    "preview_only": True,
                },
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        if confirmed_digest != extraction.output_digest:
            raise StonebotProtocolError(
                "PREVIEW_DIGEST_MISMATCH",
                "确认摘要与当前提取结果不一致，请重新预览后再确认。",
                details={
                    "expected_preview_digest": extraction.output_digest,
                    "provided_preview_digest": confirmed_digest,
                },
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        if extraction.issues:
            raise StonebotProtocolError(
                "SPEC_GROUP_EXTRACTION_HAS_ISSUES",
                "提取存在未解决的结构问题，不能写出原位 DXF。",
                details={"issues": issues},
                allowed_actions=["stonebot_extract_spec_groups"],
            )

        output_path = str(args.get("output_path") or "").strip()
        if not output_path:
            raise StonebotProtocolError(
                "OUTPUT_PATH_REQUIRED",
                "确认后必须提供 output_path。",
                details={"preview_digest": extraction.output_digest},
                allowed_actions=["stonebot_extract_spec_groups"],
            )
        report_path = str(args.get("report_path") or "").strip()
        if report_path:
            resolved_output = Path(output_path).expanduser().resolve()
            resolved_report = Path(report_path).expanduser().resolve()
            if resolved_report in {dxf_path, resolved_output}:
                raise StonebotProtocolError(
                    "INVALID_REPORT_PATH",
                    "report_path 不能与源 DXF 或输出 DXF 相同。",
                    details={"report_path": report_path},
                    allowed_actions=["stonebot_extract_spec_groups"],
                )
        overwrite = bool(args.get("overwrite", False))
        try:
            report = write_spec_group_dxf(
                dxf_path,
                extraction,
                output_path,
                overwrite=overwrite,
            )
        except FileExistsError as exc:
            raise StonebotProtocolError(
                "OUTPUT_FILE_EXISTS",
                f"输出文件已存在: {exc}",
                details={"output_path": output_path},
                allowed_actions=["stonebot_extract_spec_groups"],
            ) from exc
        except Exception as exc:  # noqa: BLE001 - DXF output boundary
            raise StonebotProtocolError(
                "SPEC_GROUP_DXF_WRITE_FAILED",
                f"原位 DXF 写出或回读失败: {exc}",
                details={"output_path": output_path},
                allowed_actions=["stonebot_extract_spec_groups"],
            ) from exc
        result = {
            **response,
            **report,
            "preview_only": False,
            "approval_required": False,
            "next_actions": [],
        }
        if report_path:
            audit_payload = {
                "schema_version": SCHEMA_VERSION,
                "extraction_id": extraction.extraction_id,
                "strategy": extraction.strategy_id,
                "strategy_version": extraction.strategy_version,
                "spec_code": extraction.spec_code,
                "materials": list(extraction.materials),
                "input_digest": extraction.input_digest,
                "preview_digest": extraction.output_digest,
                "confirmed_preview_digest": confirmed_digest,
                "summary": summary,
                "groups_preview": groups_preview,
                "issues": issues,
                "readback": report,
                "approval": {
                    "preview_shown": True,
                    "confirmed": True,
                },
                "confirmed_at": _utc_now(),
            }
            try:
                target = Path(report_path).expanduser().resolve()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    json.dumps(
                        audit_payload,
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            except OSError as exc:
                raise StonebotProtocolError(
                    "SPEC_GROUP_REPORT_WRITE_FAILED",
                    f"回读报告写入失败（DXF 已写出）: {exc}",
                    details={"output_path": str(report["output"])},
                    allowed_actions=["stonebot_extract_spec_groups"],
                ) from exc
            result["report_path"] = str(target)
            result["report_sha256"] = hashlib.sha256(
                target.read_bytes()
            ).hexdigest()
        return result

    def configure_nesting(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(
            runtime,
            {
                WorkflowStage.AUDITED,
                WorkflowStage.NESTED_REPORTED,
                WorkflowStage.POSTPROCESS_CONFIRMED,
            },
        )
        previous_stage = runtime.session.stage
        previous_config = dict(manifest.get("nesting") or {})

        _binding, rule_version = self._restore_rule_snapshot(manifest)
        config = self._normalize_nesting_config(
            args,
            rule=rule_version,
        )
        self._apply_nesting_config(runtime, config)
        manifest["nesting"] = config
        manifest["nesting_configured"] = True

        renested = previous_stage != WorkflowStage.AUDITED
        if renested:
            try:
                runtime.renest()
            except Exception as exc:  # noqa: BLE001 - service boundary
                # 重排失败：把配置退回上一版，会话与旧排板结果原样可用。
                if previous_config.get("width_mm") and previous_config.get(
                    "height_mm"
                ):
                    self._apply_nesting_config(runtime, previous_config)
                    manifest["nesting"] = previous_config
                raise StonebotProtocolError(
                    "RENEST_FAILED",
                    f"按新条件重排失败：{exc}",
                    details={
                        "stage": runtime.session.current_stage,
                        "nesting_revisions": len(
                            runtime.context.nesting_revisions
                        ),
                    },
                    allowed_actions=[
                        "stonebot_configure_nesting",
                        "stonebot_rollback_nesting",
                        "stonebot_job_status",
                    ],
                ) from exc
        self._sync_manifest(job_id, runtime)
        state = self._public_state(runtime, manifest)
        if renested:
            revisions = runtime.context.nesting_revisions
            state["renested"] = True
            state["previous_stage"] = previous_stage.value
            state["new_revision"] = (
                revisions[-1].revision_id if revisions else None
            )
        return state

    def list_drawing_issues(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, _manifest = self._runtime_and_manifest(job_id)
        issue_type = str(args.get("type") or "").strip().casefold()
        severity = str(args.get("severity") or "").strip().casefold()
        offset = max(0, int(args.get("offset", 0)))
        limit = min(200, max(1, int(args.get("limit", 50))))

        issues = list(runtime.context.audit_issues)
        if issue_type:
            issues = [
                issue
                for issue in issues
                if str(issue.type).casefold() == issue_type
            ]
        if severity:
            issues = [
                issue
                for issue in issues
                if str(issue.severity).casefold() == severity
            ]
        page = [
            issue.to_dict()
            for issue in issues[offset:offset + limit]
        ]
        return {
            "ok": True,
            "job_id": job_id,
            "stage": runtime.session.current_stage,
            "total": len(issues),
            "offset": offset,
            "limit": limit,
            "items": page,
        }

    def list_correction_targets(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, _manifest = self._runtime_and_manifest(job_id)
        if not runtime.context.parts:
            raise StonebotProtocolError(
                "DRAWING_NOT_READY",
                "当前任务尚未完成读图和编号，不能列出纠正目标。",
                allowed_actions=["stonebot_job_status"],
            )

        context = build_correction_context(runtime.context)
        query = str(args.get("query") or "").strip().casefold()
        include_unrecognized = bool(
            args.get("include_unrecognized", True)
        )
        offset = max(0, int(args.get("offset", 0)))
        limit = min(200, max(1, int(args.get("limit", 50))))

        parts = context.get("parts", [])
        unrecognized = (
            context.get("unrecognized_entities", [])
            if include_unrecognized
            else []
        )
        combined = [
            {**item, "kind": "recognized_target"}
            for item in parts
        ] + [
            {**item, "kind": "unrecognized_entity"}
            for item in unrecognized
        ]
        if query:
            combined = [
                item
                for item in combined
                if query in json.dumps(
                    item,
                    ensure_ascii=False,
                    default=str,
                ).casefold()
            ]
        return {
            "ok": True,
            "job_id": job_id,
            "stage": runtime.session.current_stage,
            "correction_revision": runtime.context.correction_revision,
            "total": len(combined),
            "recognized_target_count": len(parts),
            "unrecognized_entity_count": len(
                context.get("unrecognized_entities", [])
            ),
            "offset": offset,
            "limit": limit,
            "items": combined[offset:offset + limit],
        }

    def correct_drawing(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        plan_payload = args.get("plan")
        if not isinstance(plan_payload, dict):
            raise StonebotProtocolError(
                "INVALID_CORRECTION_PLAN",
                "plan 必须是结构化 CorrectionPlan 对象。",
            )
        try:
            plan = CorrectionPlan.model_validate(plan_payload)
        except Exception as exc:  # noqa: BLE001 - validation boundary
            raise StonebotProtocolError(
                "INVALID_CORRECTION_PLAN",
                f"纠正计划校验失败: {exc}",
            ) from exc
        try:
            runtime.correct(plan)
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "CORRECTION_FAILED",
                str(exc),
                allowed_actions=[
                    "stonebot_list_correction_targets",
                    "stonebot_job_status",
                ],
            ) from exc
        manifest.setdefault("correction_plans", []).append(
            plan.model_dump(mode="json")
        )
        patches = propose_profile_patches(
            runtime.context,
            data_root=self.data_root,
            tenant_id=_safe_id(
                str(manifest.get("tenant_id") or "default"),
                "default",
            ),
            project_id=_safe_id(
                str(manifest.get("project_id") or "project"),
                "project",
            ),
        )
        self._sync_manifest(job_id, runtime)
        state = self._public_state(runtime, manifest)
        state["profile_patches"] = patches
        return state

    def rename_panels(self, args: dict[str, Any]) -> dict[str, Any]:
        renames = args.get("renames")
        if not isinstance(renames, list) or not renames:
            raise StonebotProtocolError(
                "RENAMES_REQUIRED",
                "renames 必须是非空列表。",
            )
        operations = []
        for item in renames:
            if not isinstance(item, dict):
                raise StonebotProtocolError(
                    "INVALID_RENAMES",
                    "renames 的每一项必须是对象。",
                )
            target_id = str(item.get("target_id") or "").strip()
            new_number = str(item.get("new_number") or "").strip()
            if not target_id or not new_number:
                raise StonebotProtocolError(
                    "INVALID_RENAMES",
                    "target_id 和 new_number 不能为空。",
                )
            operations.append(
                {
                    "operation": "rename_number",
                    "target": target_id,
                    "value": new_number,
                    "reason": "通过 rename_panels 修正编号",
                }
            )
        return self.correct_drawing(
            {
                "job_id": args.get("job_id"),
                "plan": {
                    "instruction": str(
                        args.get("instruction") or "按用户要求修正编号"
                    ),
                    "operations": operations,
                    "created_by": "ai",
                    "feedback_scope": "project",
                },
            }
        )

    def confirm_drawing(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(runtime, {WorkflowStage.AUDITED})
        if not manifest.get("nesting_configured"):
            raise StonebotProtocolError(
                "NESTING_NOT_CONFIGURED",
                "确认图纸前必须先配置大板尺寸、加工方式和排板参数。",
                allowed_actions=["stonebot_configure_nesting"],
            )
        self._confirm(runtime, str(args.get("decision") or ""))
        self._sync_manifest(job_id, runtime)
        return self._public_state(runtime, manifest)

    def nest_workbook(self, args: dict[str, Any]) -> dict[str, Any]:
        """Explicit workbook-list bridge mode with a pinned rule snapshot."""
        workbook_raw = str(args.get("workbook_path") or "").strip()
        output_raw = str(args.get("output_directory") or "").strip()
        if not workbook_raw:
            raise StonebotProtocolError(
                "WORKBOOK_PATH_REQUIRED",
                "stonebot_nest_workbook 必须提供 workbook_path。",
            )
        if not output_raw:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "工作簿排板必须由用户明确选择 output_directory。",
            )
        workbook_path = Path(workbook_raw).expanduser().resolve()
        if workbook_path.suffix.lower() != ".xlsx" or not workbook_path.is_file():
            raise StonebotProtocolError(
                "WORKBOOK_INPUT_INVALID",
                "工作簿清单模式只接受存在的 .xlsx 文件。",
            )
        output_dir = Path(output_raw).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        config_path = args.get("config_path")
        config_payload = args.get("config")
        replay_plan = args.get("replay_plan")
        if replay_plan is None and config_payload is None and not config_path:
            raise StonebotProtocolError(
                "WORKBOOK_CONFIG_REQUIRED",
                "优化模式必须提供 config 或 config_path；回放模式提供 replay_plan。",
            )
        rule = self.rule_registry.active()
        binding = self.rule_registry.bind(
            rule.ruleset_id,
            rule.version,
        )
        rule_payload = self.rule_registry.snapshot_for(binding)
        output_path = output_dir / f"{workbook_path.stem}_list_nested.dxf"
        plan_path = output_dir / f"{workbook_path.stem}_nesting_plan.json"
        try:
            result = run_workbook_nesting(
                workbook_path,
                output_path,
                config=config_payload if config_payload is not None else config_path,
                plan_out=plan_path,
                replay_plan=replay_plan,
                rule_snapshot=rule_payload,
            )
        except (ReproductionError, ValueError, FileNotFoundError) as exc:
            raise StonebotProtocolError(
                "WORKBOOK_NESTING_FAILED",
                f"工作簿清单排板失败: {exc}",
                allowed_actions=["stonebot_nest_workbook"],
            ) from exc
        result.update(
            {
                "ok": True,
                "mode": "workbook_list_bridge",
                "rule_binding": binding.model_dump(mode="json"),
                "output_directory": str(output_dir),
            }
        )
        return result

    def confirm_nesting(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(runtime, {WorkflowStage.NESTED_REPORTED})
        self._confirm(runtime, str(args.get("decision") or ""))
        self._sync_manifest(job_id, runtime)
        return self._public_state(runtime, manifest)

    def rollback_nesting(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(
            runtime,
            {WorkflowStage.NESTED_REPORTED, WorkflowStage.POSTPROCESS_CONFIRMED},
        )
        revision_id = str(args.get("revision_id") or "").strip()
        if not revision_id:
            raise StonebotProtocolError(
                "REVISION_ID_REQUIRED",
                "revision_id 不能为空；可用版本见 nesting_revisions。",
                allowed_actions=["stonebot_job_status"],
            )
        try:
            output = runtime.rollback_nesting(revision_id)
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "ROLLBACK_FAILED",
                str(exc),
                allowed_actions=["stonebot_job_status"],
            ) from exc
        self._sync_manifest(job_id, runtime)
        state = self._public_state(runtime, manifest)
        state["rollback"] = output
        return state

    def choose_output_directory(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        purpose = str(args.get("purpose") or "delivery").strip()
        titles = {
            "delivery": "选择原位 DXF 和排板 DXF 的保存文件夹",
            "word_report": "选择 Word 排板报告的保存文件夹",
            "texture": "选择人造石纹理交付包的空文件夹",
        }
        title = titles.get(purpose, titles["delivery"])
        try:
            selected = self._directory_picker(title)
        except Exception as exc:  # noqa: BLE001 - desktop boundary
            raise StonebotProtocolError(
                "DIRECTORY_PICKER_UNAVAILABLE",
                f"无法打开保存目录选择器: {exc}",
                details={"purpose": purpose},
            ) from exc
        return {
            "ok": True,
            "canceled": selected is None,
            "output_directory": selected or "",
            "purpose": purpose,
        }

    def finalize_job(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        output_directory = str(
            args.get("output_directory") or ""
        ).strip()
        if not output_directory:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "最终出图前必须选择保存文件夹。",
                allowed_actions=["stonebot_choose_output_directory"],
            )
        overwrite = bool(args.get("overwrite", False))
        try:
            target_dir = resolve_output_directory(output_directory)
            summary_name = f"{Path(runtime.dxf_path).stem}_材料统计.xlsx"
            delivery_sources = [
                runtime.context.numbered_dxf_path,
                runtime.nested_path,
            ]
            candidate_targets = [
                target_dir / Path(source).name
                for source in delivery_sources
                if source
            ]
            candidate_targets.append(target_dir / summary_name)
            collisions = [
                str(path)
                for path in candidate_targets
                if path.exists()
                and not overwrite
            ]
            if collisions:
                raise FileExistsError(
                    "保存目录已有同名文件: "
                    + ", ".join(collisions)
                )
        except (OSError, ValueError) as exc:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_INVALID",
                str(exc),
                allowed_actions=[
                    "stonebot_choose_output_directory",
                ],
            ) from exc
        delivery = manifest.get("delivery")
        if (
            runtime.session.stage == WorkflowStage.COMPLETED
            and delivery
            and all(
                Path(path).is_file()
                for path in delivery.get("artifacts", {}).values()
            )
        ):
            self._retry_pending_license_commit(manifest)
            return self._public_state(runtime, manifest)
        authorization = None
        if self.license_guard is not None:
            try:
                input_sha256 = None
                recognized_drawing = getattr(
                    runtime.context,
                    "recognized_drawing",
                    None,
                )
                if recognized_drawing is not None:
                    input_sha256 = (
                        recognized_drawing.input_digest
                    )
                source_path = Path(runtime.dxf_path)
                if input_sha256 is None and source_path.is_file():
                    input_sha256 = hashlib.sha256(
                        source_path.read_bytes()
                    ).hexdigest()
                authorization = self.license_guard.begin_production(
                    job_id=job_id,
                    input_sha256=input_sha256,
                )
            except LicenseRequiredError as exc:
                raise StonebotProtocolError(
                    "LICENSE_REQUIRED",
                    "当前设备没有可用于生产交付的有效许可。",
                    details=exc.status.to_dict(),
                    allowed_actions=[
                        "stonebot_license_status",
                        "stonebot_job_status",
                    ],
                ) from exc
        try:
            if runtime.session.stage != WorkflowStage.COMPLETED:
                self._require_stage(
                    runtime,
                    {WorkflowStage.POSTPROCESS_CONFIRMED},
                )
                self._confirm(runtime, str(args.get("decision") or ""))
                self._sync_manifest(job_id, runtime)
            delivered = deliver_dxf_artifacts(
                numbered_source=(
                    runtime.context.numbered_dxf_path or ""
                ),
                nested_source=runtime.context.nested_dxf_path or "",
                output_directory=output_directory,
                overwrite=overwrite,
            )
        except Exception as exc:  # noqa: BLE001 - delivery boundary
            if self.license_guard is not None:
                self.license_guard.release_production(authorization)
            raise StonebotProtocolError(
                "OUTPUT_DELIVERY_FAILED",
                str(exc),
                details={
                    "job_id": job_id,
                    "output_directory": output_directory,
                },
                allowed_actions=[
                    "stonebot_choose_output_directory",
                    "stonebot_job_status",
                ],
            ) from exc
        if self.license_guard is not None and authorization is not None:
            try:
                self.license_guard.commit_production(authorization)
            except Exception as exc:  # noqa: BLE001 - licensing boundary
                manifest["license_usage_pending"] = {
                    "authorization_id": authorization.authorization_id,
                    "subscription": authorization.subscription,
                    "error": str(exc),
                }
        try:
            from src.material_summary import write_material_summary_xlsx

            summary_path = write_material_summary_xlsx(
                runtime.context.parts,
                target_dir / summary_name,
            )
            delivered["artifacts"]["material_summary"] = str(summary_path)
            delivered["file_names"].append(summary_path.name)
        except Exception as exc:  # noqa: BLE001 - 统计表失败不阻断 DXF 交付
            delivered["material_summary_error"] = str(exc)
        manifest["delivery"] = {
            **delivered,
            "delivered_at": _utc_now(),
        }
        self._save_manifest(manifest)
        return self._public_state(runtime, manifest)

    def _retry_pending_license_commit(
        self,
        manifest: dict[str, Any],
    ) -> None:
        pending = manifest.get("license_usage_pending")
        if self.license_guard is None or not pending:
            return
        authorization_id = str(pending.get("authorization_id") or "")
        if not authorization_id:
            manifest.pop("license_usage_pending", None)
            return
        try:
            self.license_guard.commit_production(
                ProductionAuthorization(
                    authorization_id=authorization_id,
                    subscription=bool(pending.get("subscription", False)),
                )
            )
        except Exception as exc:  # noqa: BLE001 - retry remains pending
            pending["error"] = str(exc)
        else:
            manifest.pop("license_usage_pending", None)
        self._save_manifest(manifest)

    def generate_textured_drawing(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(runtime, {WorkflowStage.COMPLETED})
        manifest_path = Path(str(
            args.get("pattern_manifest_path") or ""
        )).expanduser().resolve()
        if not manifest_path.is_file():
            raise StonebotProtocolError(
                "TEXTURE_MANIFEST_NOT_FOUND",
                f"人造石图案清单不存在: {manifest_path}",
                allowed_actions=["stonebot_generate_textured_drawing"],
            )
        output_directory = str(args.get("output_directory") or "").strip()
        if not output_directory:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "生成纹理包前必须选择一个空文件夹。",
                allowed_actions=["stonebot_choose_output_directory"],
            )
        if (
            runtime.context.result is None
            or runtime.context.numbered_dxf_path is None
        ):
            raise StonebotProtocolError(
                "TEXTURE_CONTEXT_MISSING",
                "当前任务缺少排板结果或原位编号 DXF。",
            )
        try:
            target_dir = resolve_output_directory(output_directory)
            package = generate_textured_package(
                runtime.context.result,
                runtime.context.numbered_dxf_path,
                manifest_path,
                target_dir,
                image_reference_mode=str(
                    args.get("image_reference_mode") or "absolute"
                ),
                create_archive=bool(args.get("archive", False)),
            )
        except Exception as exc:  # noqa: BLE001 - deterministic texture boundary
            raise StonebotProtocolError(
                "TEXTURE_GENERATION_FAILED",
                str(exc),
                details={
                    "job_id": job_id,
                    "pattern_manifest_path": str(manifest_path),
                },
                allowed_actions=[
                    "stonebot_choose_output_directory",
                    "stonebot_job_status",
                ],
            ) from exc
        manifest["texture_package"] = {
            "output_directory": str(package.output_dir),
            "textured_dxf": str(package.textured_dxf),
            "manifest": str(package.manifest_path),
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
            "texture_count": package.texture_count,
            "preview_paths": [
                str(path) for path in package.preview_paths
            ],
            "created_at": _utc_now(),
        }
        self._save_manifest(manifest)
        state = self._public_state(runtime, manifest)
        state["texture_package"] = manifest["texture_package"]
        return state

    def propagate_layout_adjustment(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Propagate one user-adjusted sheet to identical board inventories."""
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(runtime, {WorkflowStage.COMPLETED})
        adjusted_path = Path(
            str(args.get("adjusted_dxf_path") or "")
        ).expanduser().resolve()
        if not adjusted_path.is_file():
            raise StonebotProtocolError(
                "ADJUSTED_DXF_NOT_FOUND",
                f"调整后的排板 DXF 不存在: {adjusted_path}",
                allowed_actions=["stonebot_propagate_layout_adjustment"],
            )
        output_directory = str(
            args.get("output_directory") or ""
        ).strip()
        if not output_directory:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "传播布局前必须选择一个保存文件夹。",
                allowed_actions=["stonebot_choose_output_directory"],
            )
        try:
            output_dir = resolve_output_directory(output_directory)
            output_dxf = (
                output_dir
                / f"{adjusted_path.stem}_布局调整传播.dxf"
            )
            output_manifest = output_dxf.with_suffix(".json")
            overwrite = bool(args.get("overwrite", False))
            if output_dxf.exists() and not overwrite:
                raise FileExistsError(f"目标文件已存在: {output_dxf}")
            if output_manifest.exists() and not overwrite:
                raise FileExistsError(
                    f"目标清单已存在: {output_manifest}"
                )
            propagated = propagate_adjusted_layout(
                adjusted_path,
                int(args["reference_sheet"]),
                output_dxf,
            )
            payload = propagated.as_dict()
            output_manifest.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "LAYOUT_ADJUSTMENT_FAILED",
                f"布局调整传播失败：{exc}",
                details={
                    "adjusted_dxf_path": str(adjusted_path),
                    "reference_sheet": args.get("reference_sheet"),
                },
                allowed_actions=[
                    "stonebot_propagate_layout_adjustment",
                    "stonebot_job_status",
                ],
            ) from exc

        manifest["layout_adjustment"] = {
            **payload,
            "adjustment_manifest": str(output_manifest),
            "created_at": _utc_now(),
        }
        self._save_manifest(manifest)
        state = self._public_state(runtime, manifest)
        state["layout_adjustment"] = manifest["layout_adjustment"]
        return state

    def audit_saw_clearance(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Audit an existing nested DXF for neighbour-cutting risks."""
        job_id = self._require_job_id(args)
        runtime, _manifest = self._runtime_and_manifest(job_id)
        self._require_stage(
            runtime,
            {
                WorkflowStage.NESTED_REPORTED,
                WorkflowStage.POSTPROCESS_CONFIRMED,
                WorkflowStage.COMPLETED,
            },
        )
        nested_path = Path(
            str(args.get("nested_dxf_path") or runtime.nested_path or "")
        ).expanduser().resolve()
        if not nested_path.is_file():
            raise StonebotProtocolError(
                "NESTED_DXF_NOT_FOUND",
                f"排板 DXF 不存在: {nested_path}",
                allowed_actions=["stonebot_audit_saw_clearance"],
            )
        try:
            report = audit_nested_saw_clearance(
                nested_path,
                diameter_mm=float(args["diameter_mm"]),
                thickness_mm=float(
                    args.get("thickness_mm") or runtime.context.thickness_mm
                ),
                plunge_extra_mm=float(
                    args.get("plunge_extra_mm", 2.0)
                ),
                safety_margin_mm=float(
                    args.get("safety_margin_mm", 0.0)
                ),
            )
        except Exception as exc:  # noqa: BLE001 - audit boundary
            raise StonebotProtocolError(
                "SAW_AUDIT_FAILED",
                f"圆盘锯碰撞审计失败：{exc}",
                details={"nested_dxf_path": str(nested_path)},
                allowed_actions=["stonebot_audit_saw_clearance"],
            ) from exc
        return {
            "audit_completed": True,
            "safe": report["safe"],
            "audit": report,
        }

    def repair_saw_clearance(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Repair an existing nested DXF without changing its sheet count."""
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(
            runtime,
            {
                WorkflowStage.NESTED_REPORTED,
                WorkflowStage.POSTPROCESS_CONFIRMED,
                WorkflowStage.COMPLETED,
            },
        )
        nested_path = Path(
            str(args.get("nested_dxf_path") or runtime.nested_path or "")
        ).expanduser().resolve()
        if not nested_path.is_file():
            raise StonebotProtocolError(
                "NESTED_DXF_NOT_FOUND",
                f"排板 DXF 不存在: {nested_path}",
                allowed_actions=["stonebot_repair_saw_clearance"],
            )
        output_directory = str(
            args.get("output_directory") or ""
        ).strip()
        if not output_directory:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "修复让刀碰撞前必须选择保存文件夹。",
                allowed_actions=["stonebot_choose_output_directory"],
            )
        try:
            target_dir = resolve_output_directory(output_directory)
            output_dxf = target_dir / f"{nested_path.stem}_让刀修复.dxf"
            output_manifest = output_dxf.with_suffix(".json")
            overwrite = bool(args.get("overwrite", False))
            if output_dxf.exists() and not overwrite:
                raise FileExistsError(f"目标文件已存在: {output_dxf}")
            if output_manifest.exists() and not overwrite:
                raise FileExistsError(
                    f"目标清单已存在: {output_manifest}"
                )
            repaired = repair_nested_saw_clearance(
                nested_path,
                output_dxf,
                diameter_mm=float(args["diameter_mm"]),
                thickness_mm=float(
                    args.get("thickness_mm") or runtime.context.thickness_mm
                ),
                plunge_extra_mm=float(
                    args.get("plunge_extra_mm", 2.0)
                ),
                safety_margin_mm=float(
                    args.get("safety_margin_mm", 0.0)
                ),
                min_gap_mm=float(args.get("min_gap_mm", 0.0)),
                max_moves_per_sheet=int(
                    args.get("max_moves_per_sheet", 12)
                ),
            )
            payload = repaired.as_dict()
            output_manifest.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "SAW_REPAIR_FAILED",
                f"圆盘锯让刀修复失败：{exc}",
                details={"nested_dxf_path": str(nested_path)},
                allowed_actions=[
                    "stonebot_repair_saw_clearance",
                    "stonebot_audit_saw_clearance",
                ],
            ) from exc
        manifest["saw_repair"] = {
            **payload,
            "repair_manifest": str(output_manifest),
            "created_at": _utc_now(),
        }
        self._save_manifest(manifest)
        state = self._public_state(runtime, manifest)
        state["saw_repair"] = manifest["saw_repair"]
        return state

    def export_word_report(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._require_stage(runtime, {WorkflowStage.COMPLETED})
        output_directory = str(
            args.get("output_directory") or ""
        ).strip()
        if not output_directory:
            raise StonebotProtocolError(
                "OUTPUT_DIRECTORY_REQUIRED",
                "生成 Word 报告前必须选择保存文件夹。",
                allowed_actions=["stonebot_choose_output_directory"],
            )
        try:
            path = export_word_report(
                runtime.context,
                job_id=job_id,
                output_directory=output_directory,
                overwrite=bool(args.get("overwrite", False)),
            )
        except Exception as exc:  # noqa: BLE001 - report boundary
            raise StonebotProtocolError(
                "WORD_REPORT_EXPORT_FAILED",
                str(exc),
                details={"job_id": job_id},
                allowed_actions=[
                    "stonebot_choose_output_directory",
                    "stonebot_job_status",
                ],
            ) from exc
        manifest["word_report"] = {
            "path": path,
            "created_at": _utc_now(),
        }
        self._save_manifest(manifest)
        state = self._public_state(runtime, manifest)
        state["word_report"] = path
        return state

    def advance_until_gate(self, args: dict[str, Any]) -> dict[str, Any]:
        """Guided command using one explicit human gate decision."""
        job_id = self._require_job_id(args)
        runtime, _manifest = self._runtime_and_manifest(job_id)
        stage = runtime.session.current_stage
        pending_gate = _GATE_BY_STAGE.get(stage)
        requested_gate = str(args.get("gate") or "").strip().casefold()
        handlers = {
            "drawing": self.confirm_drawing,
            "nesting": self.confirm_nesting,
            "final": self.finalize_job,
        }
        gate = requested_gate or pending_gate or ""
        handler = handlers.get(gate)
        if handler is None:
            raise StonebotProtocolError(
                "INVALID_GATE",
                "gate 必须是 drawing、nesting 或 final。",
                allowed_actions=["stonebot_job_status"],
            )
        if pending_gate is None:
            raise StonebotProtocolError(
                "NO_PENDING_GATE",
                f"当前阶段 {stage} 没有待确认的人工门。",
                details={"stage": stage},
                allowed_actions=["stonebot_job_status"],
            )
        if requested_gate and requested_gate != pending_gate:
            raise StonebotProtocolError(
                "GATE_STAGE_MISMATCH",
                f"当前阶段 {stage} 只能确认 {pending_gate} 门，"
                f"不能确认 {requested_gate} 门。",
                details={
                    "stage": stage,
                    "expected_gate": pending_gate,
                    "provided_gate": requested_gate,
                },
                allowed_actions=["stonebot_job_status"],
            )
        return handler(
            {
                "job_id": args.get("job_id"),
                "decision": args.get("decision"),
                "output_directory": args.get("output_directory"),
                "overwrite": args.get("overwrite", False),
            }
        )

    def get_agent_contract(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = str(args.get("profile") or "full").casefold()
        try:
            payload = agent_contract(profile)
        except ValueError as exc:
            raise StonebotProtocolError(
                "UNKNOWN_TOOL_PROFILE",
                str(exc),
                allowed_actions=["stonebot_get_agent_contract"],
            ) from exc
        return {"ok": True, **payload}

    def list_profile_patches(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        patches = list_profile_patches(
            self.data_root,
            tenant_id=args.get("tenant_id"),
            project_id=args.get("project_id"),
            status=args.get("status"),
        )
        limit = min(200, max(1, int(args.get("limit", 50))))
        return {
            "ok": True,
            "total": len(patches),
            "items": patches[:limit],
        }

    def accept_profile_patch(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        patch_id = str(args.get("patch_id") or "").strip()
        if not patch_id:
            raise StonebotProtocolError(
                "PATCH_ID_REQUIRED",
                "缺少 patch_id。",
            )
        try:
            patch = load_profile_patch(self.data_root, patch_id)
            job_id = str(patch["evidence"]["job_id"])
            manifest = self._load_manifest(job_id)
            accepted = accept_profile_patch(
                self.data_root,
                patch_id=patch_id,
                source_path=manifest["dxf_path"],
                profiles_root=PROJECT_ROOT / "drawing_profiles",
            )
        except Exception as exc:  # noqa: BLE001 - validation boundary
            raise StonebotProtocolError(
                "PROFILE_PATCH_REJECTED",
                str(exc),
                allowed_actions=["stonebot_list_profile_patches"],
            ) from exc
        return {"ok": True, "patch": accepted}

    def review_profile_patch(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        patch_id = str(args.get("patch_id") or "").strip()
        if not patch_id:
            raise StonebotProtocolError(
                "PATCH_ID_REQUIRED",
                "缺少 patch_id。",
            )
        try:
            patch = load_profile_patch(self.data_root, patch_id)
            manifest = self._load_manifest(
                str(patch["evidence"]["job_id"])
            )
            reviewed = review_profile_patch(
                self.data_root,
                patch_id=patch_id,
                source_path=manifest["dxf_path"],
                profiles_root=PROJECT_ROOT / "drawing_profiles",
            )
        except Exception as exc:  # noqa: BLE001 - validation boundary
            raise StonebotProtocolError(
                "PROFILE_PATCH_REVIEW_FAILED",
                str(exc),
                allowed_actions=["stonebot_list_profile_patches"],
            ) from exc
        return {"ok": True, "patch": reviewed}

    def reject_profile_patch(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        patch_id = str(args.get("patch_id") or "").strip()
        if not patch_id:
            raise StonebotProtocolError(
                "PATCH_ID_REQUIRED",
                "缺少 patch_id。",
            )
        try:
            patch = reject_profile_patch(
                self.data_root,
                patch_id,
            )
        except FileNotFoundError as exc:
            raise StonebotProtocolError(
                "PROFILE_PATCH_NOT_FOUND",
                str(exc),
            ) from exc
        return {"ok": True, "patch": patch}

    def list_profile_overrides(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        tenant_id = str(args.get("tenant_id") or "default")
        project_id = str(args.get("project_id") or "").strip()
        if not project_id:
            raise StonebotProtocolError(
                "PROJECT_ID_REQUIRED",
                "缺少 project_id。",
            )
        payload = list_profile_overrides(
            self.data_root,
            tenant_id=_safe_id(tenant_id, "default"),
            project_id=_safe_id(project_id, "project"),
            base_profile_name=args.get("base_profile_name"),
        )
        return {"ok": True, **payload}

    def rollback_profile_override(
        self,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        tenant_id = str(args.get("tenant_id") or "default")
        project_id = str(args.get("project_id") or "").strip()
        base_profile_name = str(
            args.get("base_profile_name") or ""
        ).strip()
        if not project_id or not base_profile_name:
            raise StonebotProtocolError(
                "PROFILE_OVERRIDE_TARGET_REQUIRED",
                "project_id 和 base_profile_name 均为必填。",
            )
        try:
            payload = rollback_profile_override(
                self.data_root,
                tenant_id=_safe_id(tenant_id, "default"),
                project_id=_safe_id(project_id, "project"),
                base_profile_name=base_profile_name,
                target_patch_id=args.get("target_patch_id"),
            )
        except Exception as exc:  # noqa: BLE001 - persistence boundary
            raise StonebotProtocolError(
                "PROFILE_OVERRIDE_ROLLBACK_FAILED",
                str(exc),
                allowed_actions=["stonebot_list_profile_overrides"],
            ) from exc
        return {"ok": True, **payload}

    def job_status(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime = self._jobs.get(job_id)
        if runtime is not None:
            return self._public_state(runtime, self._manifests[job_id])
        manifest = self._load_manifest(job_id)
        numbered_delivery = manifest.get("numbered_delivery") or {}
        numbered_saved = bool(numbered_delivery.get("artifact"))
        public_artifacts: dict[str, Any] = {}
        if (
            numbered_saved
            and Path(str(numbered_delivery["artifact"])).is_file()
        ):
            public_artifacts["numbered_dxf"] = numbered_delivery["artifact"]
        stage = str(manifest.get("stage") or "")
        guided_fields = _guided_state_fields(
            stage,
            nesting_configured=bool(
                manifest.get("nesting_configured")
            ),
        )
        if numbered_saved:
            guided_fields.update(
                {
                    "workflow": "numbered_dxf",
                    "current_gate": None,
                    "next_action": "stonebot_job_status",
                }
            )
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "job_id": job_id,
            "stage": stage,
            **guided_fields,
            "completed": (
                numbered_saved or stage == WorkflowStage.COMPLETED.value
            ),
            "confirmation_required": (
                not numbered_saved
                and stage
                in {
                    WorkflowStage.AUDITED.value,
                    WorkflowStage.NESTED_REPORTED.value,
                    WorkflowStage.POSTPROCESS_CONFIRMED.value,
                }
            ),
            "nesting_configured": bool(
                manifest.get("nesting_configured")
            ),
            "summary": manifest.get("last_summary", {}),
            "artifacts": public_artifacts,
            "session_artifacts": public_artifacts,
            "numbered_delivery": numbered_delivery or None,
            "rule_binding": (manifest.get("rules") or {}).get("binding"),
            "next_actions": (
                []
                if numbered_saved
                else next_actions(
                    stage,
                    nesting_configured=bool(
                        manifest.get("nesting_configured")
                    ),
                )
            ),
            "context_available": self._context_path(job_id).exists(),
            "message": (
                "任务元数据和几何快照可恢复；确认、纠正或排板时"
                "将自动载入上下文。"
                if self._context_path(job_id).exists()
                else "任务元数据存在，但几何快照缺失。"
            ),
        }

    def list_jobs(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        tenant_id = str((args or {}).get("tenant_id") or "").strip()
        jobs: list[dict[str, Any]] = []
        for path in sorted(self.jobs_root.glob("*/manifest.json")):
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if tenant_id and manifest.get("tenant_id") != tenant_id:
                continue
            jobs.append(
                {
                    "job_id": manifest.get("job_id"),
                    "tenant_id": manifest.get("tenant_id"),
                    "project_id": manifest.get("project_id"),
                    "stage": manifest.get("stage"),
                    "updated_at": manifest.get("updated_at"),
                    "rule_binding": (
                        (manifest.get("rules") or {}).get("binding")
                    ),
                }
            )
        return {"ok": True, "total": len(jobs), "jobs": jobs}

    def cancel_job(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_job_id(args)
        runtime, manifest = self._runtime_and_manifest(job_id)
        try:
            runtime.cancel()
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "CANCEL_FAILED",
                str(exc),
                allowed_actions=["stonebot_job_status"],
            ) from exc
        self._sync_manifest(job_id, runtime)
        return self._public_state(runtime, manifest)

    def license_status(self, _args: dict[str, Any] | None = None) -> dict[str, Any]:
        status = (
            self.license_guard.status()
            if self.license_guard is not None
            else None
        )
        return {
            "ok": True,
            "enforced": self.license_guard is not None,
            "license": (
                status.to_dict()
                if status is not None
                else {
                    "state": "disabled",
                    "valid": True,
                    "production_allowed": True,
                    "reason": "no license guard configured",
                }
            ),
        }

    def authorize_tool(self, tool_name: str) -> None:
        """Gate protected-package tools before any business handler runs."""
        guard = self.license_guard
        if guard is None or not hasattr(guard, "require_tool_access"):
            return
        try:
            guard.require_tool_access(tool_name)
        except OfflineLicenseRequired as exc:
            raise StonebotProtocolError(
                "OFFLINE_LICENSE_REQUIRED",
                exc.status.reason or "离线设备许可未激活或已失效。",
                details={
                    **exc.status.to_dict(),
                    "request_path": str(
                        self.data_root / "license" / "offline-request.json"
                    ),
                },
                allowed_actions=[
                    "stonebot_license_status",
                    "stonebot_import_license",
                ],
            ) from exc

    def import_license(self, args: dict[str, Any]) -> dict[str, Any]:
        guard = self.license_guard
        if guard is None or not hasattr(guard, "import_license"):
            raise StonebotProtocolError(
                "LICENSE_IMPORT_UNAVAILABLE",
                "当前开发运行时未启用离线许可。",
            )
        license_path = str(args.get("license_path") or "").strip()
        if not license_path:
            raise StonebotProtocolError(
                "LICENSE_PATH_REQUIRED",
                "stonebot_import_license 必须提供 license_path。",
            )
        try:
            status = guard.import_license(license_path)
        except Exception as exc:
            raise StonebotProtocolError(
                "OFFLINE_LICENSE_INVALID",
                f"离线许可导入失败: {exc}",
                allowed_actions=[
                    "stonebot_license_status",
                    "stonebot_import_license",
                ],
            ) from exc
        return {
            "ok": True,
            "license": status.to_dict(),
            "next_actions": ["stonebot_get_agent_contract"],
        }

    def export_task_capsule(self, args: dict[str, Any]) -> dict[str, Any]:
        """Export the complete resumable job state as a portable capsule."""
        job_id = self._require_job_id(args)
        raw_destination = str(
            args.get("destination") or args.get("capsule_path") or ""
        ).strip()
        if not raw_destination:
            raise StonebotProtocolError(
                "CAPSULE_DESTINATION_REQUIRED",
                "导出任务胶囊必须提供 destination。",
                allowed_actions=["stonebot_export_task_capsule"],
            )
        destination = Path(raw_destination).expanduser()
        runtime, manifest = self._runtime_and_manifest(job_id)
        self._sync_manifest(job_id, runtime)

        source_path = Path(
            runtime.context.dxf_path or manifest.get("dxf_path") or ""
        )
        if not source_path.is_file():
            raise StonebotProtocolError(
                "CAPSULE_INPUT_MISSING",
                f"任务输入 DXF 不存在，不能生成可迁移胶囊: {source_path}",
                allowed_actions=["stonebot_job_status"],
            )

        files: dict[str, Path] = {"input_dxf": source_path}

        def add_file(role: str, raw_path: Any) -> None:
            if not raw_path:
                return
            candidate = Path(str(raw_path))
            if candidate.is_file():
                files[role] = candidate

        for role, raw_path in (
            ("numbered_dxf", runtime.context.numbered_dxf_path),
            ("nested_dxf", runtime.context.nested_dxf_path),
            ("report", runtime.context.report_path),
            ("check", runtime.context.check_path),
            (
                "recognition_confirmation",
                runtime.context.recognition_confirmation_artifact_path,
            ),
        ):
            add_file(role, raw_path)

        if runtime.context.confirmed_drawing is not None:
            add_file(
                "confirmed_drawing",
                runtime.context.confirmed_drawing.artifact_path,
            )
        for revision in runtime.context.nesting_revisions or []:
            revision_id = str(revision.revision_id)
            add_file(
                f"nesting_revision_{_safe_id(revision_id, 'revision')}",
                runtime.context.nesting_revision_paths.get(revision_id),
            )
        for correction in runtime.context.correction_history or []:
            revision = correction.get("revision")
            if revision is None:
                continue
            add_file(
                f"numbered_dxf_r{int(revision)}",
                correction.get("artifact_path"),
            )
            add_file(
                f"correction_diff_r{int(revision)}",
                correction.get("diff_artifact_path"),
            )
            add_file(
                f"recognition_feedback_r{int(revision)}",
                correction.get("feedback_artifact_path"),
            )
        for role, raw_path in (
            (manifest.get("delivery") or {}).get("artifacts") or {}
        ).items():
            add_file(f"delivery_{_safe_id(str(role), 'artifact')}", raw_path)
        add_file("word_report", (manifest.get("word_report") or {}).get("path"))
        for role, raw_path in (
            manifest.get("texture_package") or {}
        ).items():
            add_file(f"texture_{_safe_id(str(role), 'artifact')}", raw_path)

        # Canonical lineage copies can be distinct from the mutable display
        # paths above.  Reuse an existing role when the bytes are the same
        # file; otherwise ship the immutable copy under a deterministic role.
        exported_by_path = {
            Path(path).expanduser().resolve(): role
            for role, path in files.items()
        }
        for raw_record in runtime.session.artifact_lineage:
            raw_path = raw_record.get("path")
            artifact_id = str(raw_record.get("artifact_id") or "")
            if not raw_path or not artifact_id:
                continue
            candidate = Path(str(raw_path)).expanduser()
            if not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if resolved in exported_by_path:
                continue
            role = f"lineage_{_safe_id(artifact_id, 'artifact')}"
            files[role] = resolved
            exported_by_path[resolved] = role

        capsule_path = create_task_capsule(
            destination,
            job_manifest=manifest,
            context_snapshot=build_context_snapshot(runtime.context),
            files=files,
            state_payloads={
                "workflow_session": runtime.session.to_dict(),
            },
            runtime_metadata={
                "plugin_version": PLUGIN_VERSION,
                "schema_version": SCHEMA_VERSION,
                "active_revision_id": runtime.context.active_revision_id,
                "certified": bool(runtime.context.certified),
            },
        )
        info = inspect_task_capsule(capsule_path)
        return {
            "ok": True,
            "job_id": job_id,
            "capsule_path": str(capsule_path),
            "capsule_id": info.manifest.get("capsule_id"),
            "capsule_digest": info.manifest.get("capsule_digest"),
            "stage": info.stage,
            "file_count": len(info.files),
            "total_bytes": info.manifest.get("total_bytes"),
        }

    def import_task_capsule(self, args: dict[str, Any]) -> dict[str, Any]:
        """Import a verified capsule into this Runtime's local job store."""
        raw_capsule = str(args.get("capsule_path") or "")
        if not raw_capsule:
            raise StonebotProtocolError(
                "CAPSULE_PATH_REQUIRED",
                "导入任务胶囊必须提供 capsule_path。",
                allowed_actions=["stonebot_import_task_capsule"],
            )
        capsule_path = Path(raw_capsule).expanduser().resolve()
        try:
            info = inspect_task_capsule(capsule_path)
        except Exception as exc:  # noqa: BLE001 - untrusted archive boundary
            raise StonebotProtocolError(
                "CAPSULE_INVALID",
                f"任务胶囊校验失败: {exc}",
                allowed_actions=["stonebot_import_task_capsule"],
            ) from exc
        job_id = info.job_id
        if not job_id:
            raise StonebotProtocolError(
                "CAPSULE_INVALID",
                "任务胶囊缺少 job_id。",
            )
        job_dir = self.jobs_root / _safe_id(job_id, "invalid")
        if job_dir.exists():
            raise StonebotProtocolError(
                "CAPSULE_JOB_EXISTS",
                f"本机已经存在同 ID 任务: {job_id}",
                allowed_actions=["stonebot_job_status", "stonebot_list_jobs"],
            )

        try:
            imported = extract_task_capsule(capsule_path, job_dir)
            manifest_payload = json.loads(
                imported.manifest_path.read_text(encoding="utf-8")
            )
            context_path = imported.root / "state" / "context_snapshot.json"
            context_payload = json.loads(
                context_path.read_text(encoding="utf-8")
            )
            session_path = imported.state.get("workflow_session")
            if session_path is None:
                raise ValueError("workflow_session state is missing")
            session_payload = json.loads(
                session_path.read_text(encoding="utf-8")
            )
            session = WorkflowSession.from_dict(session_payload)
            if session.session_id != job_id:
                raise ValueError(
                    "session_id does not match capsule job_id"
                )
            input_path = imported.files.get("input_dxf")
            if input_path is None or not input_path.is_file():
                raise ValueError("input_dxf file is missing")

            output_dir = job_dir / "run"
            replacements: dict[str, str | Path] = {}
            for old_key, new_path in (
                (manifest_payload.get("dxf_path"), input_path),
                (manifest_payload.get("output_dir"), output_dir),
            ):
                if old_key:
                    replacements[str(old_key)] = new_path

            artifact_roles = {
                "numbered_dxf",
                "nested_dxf",
                "report",
                "check",
                "recognition_confirmation",
            }
            artifacts = context_payload.get("artifacts") or {}
            for role in artifact_roles:
                old_path = artifacts.get(role)
                new_path = imported.files.get(role)
                if old_path and new_path:
                    replacements[str(old_path)] = new_path
            for correction in context_payload.get(
                "correction_history"
            ) or []:
                revision = correction.get("revision")
                if revision is None:
                    continue
                for field, role_prefix in (
                    ("artifact_path", "numbered_dxf"),
                    ("diff_artifact_path", "correction_diff"),
                    ("feedback_artifact_path", "recognition_feedback"),
                ):
                    old_path = correction.get(field)
                    new_path = imported.files.get(
                        f"{role_prefix}_r{int(revision)}"
                    )
                    if old_path and new_path:
                        replacements[str(old_path)] = new_path

            confirmed = context_payload.get("confirmed_drawing") or {}
            if (
                confirmed.get("artifact_path")
                and imported.files.get("confirmed_drawing")
            ):
                replacements[str(confirmed["artifact_path"])] = imported.files[
                    "confirmed_drawing"
                ]

            revision_paths = context_payload.get("nesting_revision_paths") or {}
            for revision_id, old_path in revision_paths.items():
                role = (
                    "nesting_revision_"
                    + _safe_id(str(revision_id), "revision")
                )
                new_path = imported.files.get(role)
                if old_path and new_path:
                    replacements[str(old_path)] = new_path

            for role, old_path in (
                (manifest_payload.get("delivery") or {}).get("artifacts") or {}
            ).items():
                capsule_role = (
                    "delivery_" + _safe_id(str(role), "artifact")
                )
                new_path = imported.files.get(capsule_role)
                if old_path and new_path:
                    replacements[str(old_path)] = new_path
            word_report = manifest_payload.get("word_report") or {}
            if word_report.get("path") and imported.files.get("word_report"):
                replacements[str(word_report["path"])] = imported.files[
                    "word_report"
                ]
            for role, old_path in (
                manifest_payload.get("texture_package") or {}
            ).items():
                capsule_role = (
                    "texture_" + _safe_id(str(role), "artifact")
                )
                new_path = imported.files.get(capsule_role)
                if old_path and new_path:
                    replacements[str(old_path)] = new_path
            for raw_record in session_payload.get(
                "artifact_lineage"
            ) or []:
                old_path = raw_record.get("path")
                artifact_id = str(
                    raw_record.get("artifact_id") or ""
                )
                if not old_path or not artifact_id:
                    continue
                new_path = imported.files.get(
                    f"lineage_{_safe_id(artifact_id, 'artifact')}"
                )
                if new_path:
                    replacements[str(old_path)] = new_path
                else:
                    # Source and confirmed/revision files share an existing
                    # capsule role; add a resolved-path alias for them.
                    resolved_old = str(Path(str(old_path)).expanduser().resolve())
                    for known_old, known_new in list(replacements.items()):
                        if str(
                            Path(str(known_old)).expanduser().resolve()
                        ) == resolved_old:
                            replacements[str(old_path)] = known_new
                            break

            local_manifest = remap_json_paths(
                manifest_payload,
                replacements,
            )
            local_context = remap_json_paths(
                context_payload,
                replacements,
            )
            local_session = WorkflowSession.from_dict(
                remap_json_paths(session.to_dict(), replacements)
            )
            local_manifest["job_id"] = job_id
            local_manifest["dxf_path"] = str(input_path)
            local_manifest["output_dir"] = str(output_dir)
            local_manifest["stage"] = session.current_stage
            local_manifest["updated_at"] = _utc_now()
            local_manifest["imported_capsule"] = {
                "capsule_id": info.manifest.get("capsule_id"),
                "capsule_digest": info.manifest.get("capsule_digest"),
                "imported_at": _utc_now(),
            }
            output_dir.mkdir(parents=True, exist_ok=True)
            (job_dir / "manifest.json").write_text(
                json.dumps(local_manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (job_dir / "context.json").write_text(
                json.dumps(local_context, ensure_ascii=False),
                encoding="utf-8",
            )
            WorkflowSessionStore(output_dir).save(local_session)
            self._manifests[job_id] = local_manifest
            self._jobs.pop(job_id, None)
            runtime, manifest = self._runtime_and_manifest(job_id)
            lineage_validation = runtime.validate_artifact_lineage()
            if not lineage_validation["ok"]:
                raise ValueError(
                    "artifact lineage invalid after import: "
                    + "; ".join(lineage_validation["errors"])
                )
            state = self._public_state(runtime, manifest)
            state["imported_capsule"] = local_manifest["imported_capsule"]
            state["imported_artifact_lineage"] = lineage_validation
            return state
        except StonebotProtocolError:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        except Exception as exc:  # noqa: BLE001 - untrusted capsule boundary
            shutil.rmtree(job_dir, ignore_errors=True)
            raise StonebotProtocolError(
                "CAPSULE_IMPORT_FAILED",
                f"任务胶囊无法恢复: {exc}",
                allowed_actions=["stonebot_import_task_capsule"],
            ) from exc

    # ------------------------------------------------------------------
    # Runtime construction and configuration
    # ------------------------------------------------------------------

    def _make_runtime(
        self,
        manifest: dict[str, Any],
        *,
        restore_session=None,
    ) -> AgentRuntime:
        initial = manifest.get("initial") or {}
        config = manifest.get("nesting")
        width_mm = float((config or {}).get("width_mm", 3200))
        height_mm = float((config or {}).get("height_mm", 1600))
        thickness_mm = float((config or {}).get("thickness_mm", 20))
        profile = self._build_profile(config)
        sheet_spec = self._build_sheet_spec(config) if config else None
        process_policy = self._build_process_policy(config, profile)
        rule_binding, rule_version = self._restore_rule_snapshot(manifest)
        output_dir = Path(manifest["output_dir"])
        project_id = _safe_id(
            str(manifest.get("project_id") or "project"),
            "project",
        )
        tenant_id = _safe_id(
            str(manifest.get("tenant_id") or "default"),
            "default",
        )
        project_root = self.data_root / "tenants" / tenant_id / project_id
        job_id = str(manifest["job_id"])
        runtime = AgentRuntime(
            str(manifest["dxf_path"]),
            width_mm,
            height_mm,
            thickness_mm,
            UnitSystem.METRIC,
            profile,
            provider_name="queue",
            sheet_spec=sheet_spec,
            process_policy=process_policy,
            rule_binding=rule_binding,
            rule_version=rule_version,
            trials=int((config or {}).get("trials", 1)),
            seed=int((config or {}).get("seed", 0)),
            budget=float((config or {}).get("budget", 0)),
            quick=bool((config or {}).get("quick", True)),
            certified=bool((config or {}).get("certified", False)),
            pairing=bool((config or {}).get("pairing", False)),
            skip_unnumbered=bool(initial.get("skip_unnumbered", False)),
            beam=bool((config or {}).get("beam", True)),
            beam_width=(config or {}).get("beam_width"),
            compress=bool((config or {}).get("compress", True)),
            rect_fast=bool((config or {}).get("rect_fast", True)),
            low_fill_rework=bool(
                (config or {}).get("low_fill_rework", False)
            ),
            low_fill_threshold=float(
                (config or {}).get("low_fill_threshold", 0.6)
            ),
            candidate_mode=str(
                (config or {}).get("candidate_mode", "bbox")
            ),
            output_dir=output_dir,
            tenant_id=tenant_id,
            project_id=project_id,
            recognition_memory_path=(
                project_root / "recognition_memory.json"
            ),
            recognition_model_path=(
                self.data_root
                / "recognition_models"
                / "current.json"
            ),
            global_feedback_dir=(
                self.data_root
                / "recognition_models"
                / "global_feedback"
            ),
            session_id=job_id,
            restore_session=restore_session,
            use_template=bool(initial.get("use_template", False)),
            cold_start=bool(initial.get("cold_start", False)),
        )
        runtime.context.strict_numbering = bool(manifest.get("rules"))
        if config:
            runtime.context.uniform_sheet_mode = config.get(
                "uniform_sheet_mode"
            )
            runtime.context.target_sheet_count = config.get(
                "target_sheet_count"
            )
            runtime.context.cad_output_profile = str(
                config.get("cad_output_profile") or "r1_ac1027_utf8"
            )
        if restore_session is not None:
            stage = runtime.session.stage
            runtime.last_result = AgentLoopResult(
                session_id=job_id,
                stage=stage.value,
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

    @staticmethod
    def _restore_rule_snapshot(
        manifest: dict[str, Any],
    ) -> tuple[RuleBinding | None, RuleVersion | None]:
        """Restore and verify the rule version pinned by a job manifest."""
        payload = manifest.get("rules")
        if not payload:
            # Historical jobs created before rule snapshots remain readable.
            return None, None
        try:
            binding = payload["binding"]
            snapshot = payload["snapshot"]
            return validate_rule_snapshot(binding, snapshot)
        except Exception as exc:
            raise StonebotProtocolError(
                "RULE_SNAPSHOT_INVALID",
                f"任务固定的规则快照无法校验: {exc}",
                details={"job_id": manifest.get("job_id")},
                allowed_actions=["stonebot_job_status"],
            ) from exc

    def _normalize_nesting_config(
        self,
        args: dict[str, Any],
        *,
        rule: RuleVersion | None = None,
    ) -> dict[str, Any]:
        """Translate the shared Core configuration gate to MCP errors."""
        try:
            return normalize_nesting_config(
                args,
                rule=rule,
                allow_legacy=rule is None,
            )
        except NestingConfigurationError as exc:
            allowed_actions = [
                "stonebot_configure_nesting",
                "stonebot_start_job",
            ]
            code = (
                "NESTING_CONFIG_INCOMPLETE"
                if exc.code == "NESTING_PARAMETERS_REQUIRED"
                else exc.code
            )
            raise StonebotProtocolError(
                code,
                exc.message,
                details=exc.details,
                allowed_actions=allowed_actions,
            ) from exc

    def _normalize_nesting_config_legacy(
        self,
        args: dict[str, Any],
        *,
        rule: RuleVersion | None = None,
    ) -> dict[str, Any]:
        config = dict(args)
        config.pop("job_id", None)
        if rule is not None:
            violations = validate_nesting_parameters(rule, config)
            if violations:
                first = violations[0]
                allowed_actions = [
                    "stonebot_configure_nesting",
                    "stonebot_start_job",
                ]
                if first.code == "NESTING_PARAMETERS_REQUIRED":
                    raise StonebotProtocolError(
                        "NESTING_CONFIG_INCOMPLETE",
                        first.message,
                        details={
                            **first.details,
                            "missing": list(
                                first.details.get("missing_fields", [])
                            ),
                            "required": list(
                                rule.required_nesting_parameters.required_fields
                            ),
                        },
                        allowed_actions=allowed_actions,
                    )
                raise StonebotProtocolError(
                    first.code,
                    first.message,
                    details=first.details,
                    allowed_actions=allowed_actions,
                )
        config["width_mm"] = float(config["width_mm"])
        config["height_mm"] = float(config["height_mm"])
        config["thickness_mm"] = float(
            config["thickness_mm"]
            if rule is not None
            else config.get("thickness_mm", 20)
        )
        config["process"] = str(config["process"]).casefold()
        config["kerf_mm"] = float(
            config["kerf_mm"]
            if rule is not None
            else config.get("kerf_mm", 0)
        )
        config["free_rotation"] = bool(
            config["free_rotation"]
            if rule is not None
            else config.get("free_rotation", False)
        )
        config["usable_includes_oversize"] = bool(
            config["usable_includes_oversize"]
            if rule is not None
            else config.get("usable_includes_oversize", False)
        )
        oversize_w = float(
            config["oversize_width_mm"]
            if rule is not None
            else config.get("oversize_width_mm", 0)
        )
        oversize_h = float(
            config["oversize_height_mm"]
            if rule is not None
            else config.get("oversize_height_mm", 0)
        )
        config["oversize_width_mm"] = oversize_w
        config["oversize_height_mm"] = oversize_h
        if rule is not None:
            includes = config["usable_includes_oversize"]
            derived_usable_w = config["width_mm"] + (
                oversize_w if includes else 0.0
            )
            derived_usable_h = config["height_mm"] + (
                oversize_h if includes else 0.0
            )
            for key, derived in (
                ("usable_width_mm", derived_usable_w),
                ("usable_height_mm", derived_usable_h),
            ):
                if config.get(key) is not None and abs(
                    float(config[key]) - derived
                ) > 1e-6:
                    raise StonebotProtocolError(
                        "INVALID_USABLE_SIZE",
                        (
                            f"{key} 与标称尺寸、让尺及 "
                            "usable_includes_oversize 推导结果不一致。"
                        ),
                        details={"field": key, "expected": derived},
                        allowed_actions=[
                            "stonebot_configure_nesting",
                            "stonebot_start_job",
                        ],
                    )
            config["usable_width_mm"] = derived_usable_w
            config["usable_height_mm"] = derived_usable_h
            config["oversize_enabled"] = bool(
                oversize_w > 0 or oversize_h > 0
            )
            config["oversize_mode"] = "total"
        saw_enabled = (
            bool(config["circular_saw_enabled"])
            if rule is not None and config["process"] == "bridge"
            else config.get("circular_saw_diameter_mm") is not None
        )
        if saw_enabled and config.get("circular_saw_diameter_mm") is not None:
            config["circular_saw_diameter_mm"] = float(
                config["circular_saw_diameter_mm"]
            )
            config["saw_plunge_extra_mm"] = float(
                config["saw_plunge_extra_mm"]
                if rule is not None
                else config.get("saw_plunge_extra_mm", 2)
            )
            config["saw_safety_margin_mm"] = float(
                config["saw_safety_margin_mm"]
                if rule is not None
                else config.get("saw_safety_margin_mm", 0)
            )
        elif rule is not None:
            for key in (
                "circular_saw_diameter_mm",
                "saw_plunge_extra_mm",
                "saw_safety_margin_mm",
            ):
                config.pop(key, None)
        if rule is not None:
            config["circular_saw_enabled"] = saw_enabled
        config["certified"] = bool(config.get("certified", False))
        if config["width_mm"] <= 0 or config["height_mm"] <= 0:
            raise StonebotProtocolError(
                "INVALID_SHEET_SIZE",
                "大板长宽必须大于 0。",
            )
        if config["process"] not in {"bridge", "waterjet", "laser"}:
            raise StonebotProtocolError(
                "INVALID_PROCESS",
                "process 必须是 bridge、waterjet 或 laser。",
            )
        if config["process"] == "bridge" and config["kerf_mm"] <= 0:
            raise StonebotProtocolError(
                "BRIDGE_KERF_REQUIRED",
                "桥切排板必须提供大于 0 的 kerf_mm。",
            )
        if (
            config["process"] != "bridge"
            and config.get("circular_saw_diameter_mm") is not None
        ):
            raise StonebotProtocolError(
                "SAW_REQUIRES_BRIDGE",
                "圆盘锯让刀参数只适用于桥切（bridge）工艺。",
            )
        if (
            config["process"] == "bridge"
            and config.get("circular_saw_diameter_mm") is not None
        ):
            try:
                CircularSawPolicy(
                    diameter_mm=float(
                        config["circular_saw_diameter_mm"]
                    ),
                    plunge_extra_mm=float(
                        config.get("saw_plunge_extra_mm", 2)
                    ),
                    safety_margin_mm=float(
                        config.get("saw_safety_margin_mm", 0)
                    ),
                ).clearance_for_thickness(config["thickness_mm"])
            except ValueError as exc:
                raise StonebotProtocolError(
                    "INVALID_SAW_GEOMETRY",
                    f"圆盘锯参数无法形成有效让刀宽度：{exc}",
                ) from exc
        if config.get("low_fill_rework") and config["process"] == "bridge":
            raise StonebotProtocolError(
                "LOW_FILL_REQUIRES_DEEPNEST",
                "低填充板重排只适用于水刀或激光。",
            )
        if config.get("candidate_mode", "bbox") == "nfp_lite" and (
            config["process"] == "bridge"
        ):
            raise StonebotProtocolError(
                "NFP_REQUIRES_DEEPNEST",
                "NFP-lite 候选只适用于水刀或激光。",
            )
        if config.get("low_fill_rework") and config.get("pairing"):
            raise StonebotProtocolError(
                "INCOMPATIBLE_OPTIONS",
                "低填充重排不能与 pairing 同时启用。",
            )
        if config["certified"] and config["process"] != "bridge":
            raise StonebotProtocolError(
                "CERTIFIED_REQUIRES_BRIDGE",
                "认证确定性模式当前只支持桥切（bridge）工艺。",
            )
        return config

    def _apply_nesting_config(
        self,
        runtime: AgentRuntime,
        config: dict[str, Any],
    ) -> None:
        profile = self._build_profile(config)
        runtime.context.nesting_profile = profile
        runtime.context.sheet_spec = self._build_sheet_spec(config)
        runtime.context.process_policy = self._build_process_policy(
            config,
            profile,
        )
        runtime.context.width_mm = float(config["width_mm"])
        runtime.context.height_mm = float(config["height_mm"])
        runtime.context.thickness_mm = float(config["thickness_mm"])
        runtime.context.trials = int(config.get("trials", 1))
        runtime.context.seed = int(config.get("seed", 0))
        runtime.context.budget = float(config.get("budget", 0))
        runtime.context.quick = bool(config.get("quick", True))
        runtime.context.certified = bool(config.get("certified", False))
        runtime.context.pairing = bool(config.get("pairing", False))
        runtime.context.beam = bool(config.get("beam", True))
        runtime.context.beam_width = config.get("beam_width")
        runtime.context.compress = bool(config.get("compress", True))
        runtime.context.rect_fast = bool(config.get("rect_fast", True))
        runtime.context.low_fill_rework = bool(
            config.get("low_fill_rework", False)
        )
        runtime.context.low_fill_threshold = float(
            config.get("low_fill_threshold", 0.6)
        )
        runtime.context.candidate_mode = str(
            config.get("candidate_mode", "bbox")
        )
        runtime.context.uniform_sheet_mode = config.get(
            "uniform_sheet_mode"
        )
        runtime.context.target_sheet_count = config.get(
            "target_sheet_count"
        )
        runtime.context.cad_output_profile = str(
            config.get("cad_output_profile") or "r1_ac1027_utf8"
        )
        suffix = (
            f"{int(runtime.context.width_mm)}"
            f"x{int(runtime.context.height_mm)}"
        )
        stem = runtime.dxf_path.stem
        runtime.nested_path = str(
            runtime.output_dir / f"{stem}_nested_{suffix}.dxf"
        )
        runtime.report_path = str(
            runtime.output_dir / f"{stem}_report_{suffix}.json"
        )

    def _build_profile(self, config: dict[str, Any] | None):
        config = config or {}
        profile_name = str(config.get("profile") or "min_sheets")
        if profile_name not in PROFILES:
            raise StonebotProtocolError(
                "UNKNOWN_PROFILE",
                f"未知排板模板: {profile_name}",
            )
        profile = PROFILES[profile_name]
        process = config.get("process")
        overrides: dict[str, Any] = {}
        if process in {"waterjet", "laser"}:
            overrides["processing_class"] = "waterjet_laser"
        elif process == "bridge":
            overrides["processing_class"] = "bridge"
        if "min_gap" in config:
            overrides["min_gap"] = float(config["min_gap"])
        if "rotation_degrees" in config:
            overrides["rotation"] = [
                float(value)
                for value in config["rotation_degrees"]
            ]
            overrides["arbitrary_rotation"] = bool(
                config.get("free_rotation", False)
            )
        elif config.get("free_rotation"):
            overrides["arbitrary_rotation"] = True
        if "group_mode" in config:
            overrides["group_mode"] = config["group_mode"]
        if "slide_to_edge" in config:
            overrides["slide_to_edge"] = bool(config["slide_to_edge"])
        if "align_edges" in config:
            overrides["align_edges"] = bool(config["align_edges"])
        if "first_part_left_edge" in config:
            overrides["first_part_left_edge"] = bool(
                config["first_part_left_edge"]
            )
        overrides["sheet_thickness"] = float(
            config.get("thickness_mm", 20)
        )
        return profile.with_overrides(**overrides)

    def _build_sheet_spec(
        self,
        config: dict[str, Any] | None,
    ) -> SheetSpec | None:
        if not config:
            return None
        width = float(config["width_mm"])
        height = float(config["height_mm"])
        return SheetSpec(
            nominal_width_mm=width,
            nominal_height_mm=height,
            usable_width_mm=float(
                config.get("usable_width_mm") or width
            ),
            usable_height_mm=float(
                config.get("usable_height_mm") or height
            ),
            thickness_mm=float(config.get("thickness_mm", 20)),
            oversize_enabled=bool(
                config.get("oversize_enabled", False)
            ),
            oversize_mode=OversizeMode(
                str(config.get("oversize_mode", "total"))
            ),
            oversize_width_mm=float(
                config.get("oversize_width_mm", 0)
            ),
            oversize_height_mm=float(
                config.get("oversize_height_mm", 0)
            ),
            usable_includes_oversize=bool(
                config.get("usable_includes_oversize", False)
            ),
        )

    def _build_process_policy(
        self,
        config: dict[str, Any] | None,
        profile,
    ) -> ProcessPolicy | None:
        if not config or not config.get("process"):
            return None
        process = str(config["process"])
        kerf_mm = float(config.get("kerf_mm", 0))
        rotation_degrees = config.get("rotation_degrees")
        allow_shared_edge = bool(
            config.get("allow_shared_edge", True)
        )
        if process == "bridge":
            saw_diameter = config.get("circular_saw_diameter_mm")
            return ProcessPolicy.bridge(
                kerf_mm=kerf_mm,
                min_gap_mm=profile.min_gap,
                rotation_degrees=rotation_degrees,
                allow_shared_edge=allow_shared_edge,
                circular_saw=(
                    CircularSawPolicy(
                        diameter_mm=float(saw_diameter),
                        plunge_extra_mm=float(
                            config.get("saw_plunge_extra_mm", 2)
                        ),
                        safety_margin_mm=float(
                            config.get("saw_safety_margin_mm", 0)
                        ),
                    )
                    if saw_diameter is not None
                    else None
                ),
            )
        if process == "waterjet":
            return ProcessPolicy.waterjet(
                min_gap_mm=profile.min_gap,
                kerf_mm=kerf_mm,
                allow_shared_edge=allow_shared_edge,
            )
        return ProcessPolicy.laser(
            min_gap_mm=profile.min_gap,
            kerf_mm=kerf_mm,
            allow_shared_edge=allow_shared_edge,
        )

    # ------------------------------------------------------------------
    # State, persistence and summaries
    # ------------------------------------------------------------------

    def _runtime_and_manifest(
        self,
        job_id: str,
    ) -> tuple[AgentRuntime, dict[str, Any]]:
        runtime = self._jobs.get(job_id)
        manifest = self._manifests.get(job_id)
        if manifest is None:
            manifest = self._load_manifest(job_id)
            self._manifests[job_id] = manifest
        if runtime is None:
            session_path = WorkflowSessionStore(
                Path(manifest["output_dir"])
            ).path_for(job_id)
            if session_path.exists():
                session = WorkflowSessionStore(
                    Path(manifest["output_dir"])
                ).load(job_id)
                runtime = self._make_runtime(
                    manifest,
                    restore_session=session,
                )
                snapshot_path = self._context_path(job_id)
                if not snapshot_path.exists():
                    raise StonebotProtocolError(
                        "JOB_CONTEXT_UNAVAILABLE",
                        "任务会话存在，但几何上下文快照缺失，"
                        "不能安全继续。",
                        details={"job_id": job_id},
                        allowed_actions=[
                            "stonebot_analyze_drawing",
                            "stonebot_job_status",
                        ],
                    )
                try:
                    restore_context_snapshot(
                        runtime.context,
                        snapshot_path,
                    )
                except Exception as exc:  # noqa: BLE001 - persistence boundary
                    raise StonebotProtocolError(
                        "JOB_CONTEXT_INVALID",
                        f"几何上下文快照无法恢复: {exc}",
                        details={"job_id": job_id},
                        allowed_actions=[
                            "stonebot_analyze_drawing",
                            "stonebot_job_status",
                        ],
                    ) from exc
                self._jobs[job_id] = runtime
            else:
                raise StonebotProtocolError(
                    "JOB_CONTEXT_UNAVAILABLE",
                    "任务元数据存在，但当前进程没有可继续的几何上下文。",
                    details={"job_id": job_id},
                    allowed_actions=[
                        "stonebot_analyze_drawing",
                        "stonebot_job_status",
                    ],
                )
        return runtime, manifest

    def _sync_manifest(
        self,
        job_id: str,
        runtime: AgentRuntime,
    ) -> None:
        manifest = self._manifests[job_id]
        public = self._public_state(runtime, manifest)
        save_context_snapshot(
            runtime.context,
            self._context_path(job_id),
        )
        manifest["stage"] = runtime.session.current_stage
        manifest["updated_at"] = _utc_now()
        manifest["last_summary"] = public.get("summary", {})
        self._save_manifest(manifest)

    def _context_path(self, job_id: str) -> Path:
        return (
            self.jobs_root
            / _safe_id(job_id, "invalid")
            / "context.json"
        )

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        path = self.jobs_root / str(manifest["job_id"]) / "manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if self.unified_job_store is not None:
            stage = str(manifest.get("stage") or WorkflowStage.UPLOADED.value)
            numbered_saved = bool(
                (manifest.get("numbered_delivery") or {}).get("artifact")
            )
            self.unified_job_store.upsert(
                job_id=str(manifest["job_id"]),
                tenant_id=str(manifest.get("tenant_id") or "default"),
                project_id=manifest.get("project_id"),
                source="mcp",
                stage=stage,
                completed=(
                    stage == WorkflowStage.COMPLETED.value
                    or numbered_saved
                ),
                blocked=stage == WorkflowStage.BLOCKED.value,
                confirmation_required=(
                    not numbered_saved
                    and stage
                    in {
                        WorkflowStage.AUDITED.value,
                        WorkflowStage.NESTED_REPORTED.value,
                        WorkflowStage.POSTPROCESS_CONFIRMED.value,
                    }
                ),
                updated_at=manifest.get("updated_at"),
                state_path=path.parent,
                manifest=manifest,
            )

    def _load_manifest(self, job_id: str) -> dict[str, Any]:
        path = self.jobs_root / _safe_id(job_id, "invalid") / "manifest.json"
        if not path.exists():
            raise StonebotProtocolError(
                "JOB_NOT_FOUND",
                f"任务不存在: {job_id}",
                allowed_actions=["stonebot_list_jobs"],
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StonebotProtocolError(
                "JOB_MANIFEST_INVALID",
                f"任务清单损坏: {exc}",
            ) from exc
        return payload

    def _public_state(
        self,
        runtime: AgentRuntime,
        manifest: dict[str, Any],
    ) -> dict[str, Any]:
        status = runtime.status()
        snapshot = runtime.context.snapshot()
        parts = runtime.context.parts or []
        hole_count = sum(len(part.holes) for part in parts)
        numbered_count = sum(
            1
            for part in parts
            if str(getattr(part, "number", "") or "").strip()
        )
        issue_counts: dict[str, int] = {}
        for issue in runtime.context.audit_issues:
            issue_counts[issue.severity] = (
                issue_counts.get(issue.severity, 0) + 1
            )
        stage = runtime.session.current_stage
        summary = {
            "project_id": runtime.context.project_id,
            "dxf_path": runtime.context.dxf_path,
            "drawing_profile": snapshot.get("profile_name"),
            "drawing_profile_source": snapshot.get("profile_source"),
            "process": (
                getattr(
                    runtime.context.process_policy.process,
                    "value",
                    runtime.context.process_policy.process,
                )
                if runtime.context.process_policy is not None
                else None
            ),
            "sheet": snapshot.get("sheet"),
            "certified": bool(runtime.context.certified),
            "counts": {
                "parts": len(parts),
                "holes": hole_count,
                "numbered_parts": numbered_count,
                "audit_issues": len(runtime.context.audit_issues),
                "audit_issue_severity": issue_counts,
            },
            "nesting": snapshot.get("nesting"),
            "correction_revision": runtime.context.correction_revision,
            "confirmed_drawing": snapshot.get("confirmed_drawing"),
            "nesting_revisions": snapshot.get("nesting_revisions"),
            "rule_binding": snapshot.get("rule_binding"),
        }
        tool_errors = []
        if runtime.last_result is not None:
            tool_errors = [
                result.error
                for result in runtime.last_result.tool_results
                if not result.ok and result.error
            ]
        public_artifacts: dict[str, Any] = {}
        delivery = manifest.get("delivery") or {}
        numbered_delivery = manifest.get("numbered_delivery") or {}
        numbered_saved = bool(numbered_delivery.get("artifact"))
        if (
            numbered_delivery.get("artifact")
            and Path(str(numbered_delivery["artifact"])).is_file()
        ):
            public_artifacts["numbered_dxf"] = numbered_delivery["artifact"]
        if stage == WorkflowStage.COMPLETED.value:
            public_artifacts.update(
                delivery.get("artifacts") or {}
            )
            word_report = manifest.get("word_report") or {}
            if (
                word_report.get("path")
                and Path(str(word_report["path"])).is_file()
            ):
                public_artifacts["word_report"] = word_report["path"]
            texture_package = manifest.get("texture_package") or {}
            if (
                texture_package.get("textured_dxf")
                and Path(str(texture_package["textured_dxf"])).is_file()
            ):
                public_artifacts["textured_dxf"] = (
                    texture_package["textured_dxf"]
                )
            if (
                texture_package.get("manifest")
                and Path(str(texture_package["manifest"])).is_file()
            ):
                public_artifacts["texture_manifest"] = (
                    texture_package["manifest"]
                )
            if (
                texture_package.get("archive")
                and Path(str(texture_package["archive"])).is_file()
            ):
                public_artifacts["texture_archive"] = (
                    texture_package["archive"]
                )
        guided_fields = _guided_state_fields(
            str(getattr(stage, "value", stage)),
            nesting_configured=bool(
                manifest.get("nesting_configured")
            ),
        )
        if numbered_saved:
            guided_fields.update(
                {
                    "workflow": "numbered_dxf",
                    "current_gate": None,
                    "next_action": "stonebot_job_status",
                }
            )
        return {
            "ok": (
                runtime.last_error is None
                and not status.get("blocked", False)
            ),
            "schema_version": SCHEMA_VERSION,
            "job_id": runtime.session.session_id,
            "stage": stage,
            **guided_fields,
            "completed": (
                True if numbered_saved else status.get("completed", False)
            ),
            "blocked": status.get("blocked", False),
            "confirmation_required": (
                False
                if numbered_saved
                else status.get("confirmation_required", False)
            ),
            "nesting_configured": bool(
                manifest.get("nesting_configured")
            ),
            "license": (
                self.license_guard.status().to_dict()
                if self.license_guard is not None
                else None
            ),
            "summary": summary,
            "validation_errors": list(runtime.context.validation_errors),
            "errors": tool_errors,
            "error": runtime.last_error,
            "artifacts": public_artifacts,
            "session_artifacts": public_artifacts,
            "numbered_delivery": numbered_delivery or None,
            "rule_binding": (manifest.get("rules") or {}).get("binding"),
            "next_actions": (
                []
                if numbered_saved
                else next_actions(
                    stage,
                    nesting_configured=bool(
                        manifest.get("nesting_configured")
                    ),
                )
            ),
        }

    def _confirm(self, runtime: AgentRuntime, decision: str) -> None:
        normalized = decision.strip().casefold()
        if normalized not in {"confirm", "cancel"}:
            raise StonebotProtocolError(
                "INVALID_DECISION",
                "decision 必须是 confirm 或 cancel。",
            )
        try:
            runtime.confirm(normalized)
        except Exception as exc:  # noqa: BLE001 - service boundary
            raise StonebotProtocolError(
                "CONFIRMATION_FAILED",
                str(exc),
                details={"stage": runtime.session.current_stage},
                allowed_actions=["stonebot_job_status"],
            ) from exc

    def _require_stage(
        self,
        runtime: AgentRuntime,
        expected: set[WorkflowStage],
    ) -> None:
        if runtime.session.stage in expected:
            return
        expected_values = sorted(stage.value for stage in expected)
        raise StonebotProtocolError(
            "INVALID_JOB_STAGE",
            f"当前阶段 {runtime.session.current_stage} 不允许该操作；"
            f"需要 {expected_values}。",
            details={"stage": runtime.session.current_stage},
            allowed_actions=["stonebot_job_status"],
        )

    def _require_job_id(self, args: dict[str, Any]) -> str:
        job_id = str(args.get("job_id") or "").strip()
        if not job_id:
            raise StonebotProtocolError(
                "JOB_ID_REQUIRED",
                "缺少 job_id。",
                allowed_actions=["stonebot_list_jobs"],
            )
        return job_id

    def job_tenant(self, job_id: str) -> str:
        """Return the tenant recorded for a job without exposing internals."""
        manifest = self._load_manifest(str(job_id or "").strip())
        return str(manifest.get("tenant_id") or "default")
