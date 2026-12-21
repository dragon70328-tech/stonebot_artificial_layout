"""Non-interactive runtime for one agent workflow job.

This wraps the deterministic tool chain and AgentLoop so both the local CLI
and an HTTP service can drive the same state machine. It never blocks on
``input()``; callers inspect ``status()`` and call ``confirm()`` at gates.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from src.agent_cli import (
    build_agent_plan_provider,
    build_initial_plan,
    plan_after_confirmation,
)
from src.agent_loop import AgentLoop, AgentLoopResult
from src.ai_planning import ToolCall
from src.artifact_lineage import (
    ArtifactLineageGraph,
)
from src.artifact_store import ArtifactStore
from src.correction_contracts import CorrectionPlan
from src.drawing_corrections import build_correction_context
from src.job_context import JobContext
from src.recognition_contracts import FeedbackScope
from src.recognition_feedback import record_confirmation_feedback
from src.recognition_memory import load_recognition_memory
from src.recognition_model import load_recognition_model
from src.runtime_lineage import record_runtime_artifact_lineage
from src.nesting_contracts import ProcessPolicy, SheetSpec
from src.object_store import ObjectStore
from src.ontology_contracts import ArtifactRecord
from src.rule_contracts import RuleBinding, RuleVersion
from src.session_store import SqliteWorkflowSessionStore, WorkflowSessionStore
from src.tool_handlers import build_tool_handlers
from src.units import UnitSystem
from src.worker import Worker
from src.workflow_session import FORWARD_FLOW, WorkflowSession, WorkflowStage


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class AgentRuntime:
    def __init__(
        self,
        dxf_path: str,
        width_mm: float,
        height_mm: float,
        thickness_mm: float,
        unit: UnitSystem,
        profile,
        *,
        provider_name: str = "queue",
        sheet_spec: SheetSpec | None = None,
        process_policy: ProcessPolicy | None = None,
        rule_binding: RuleBinding | None = None,
        rule_version: RuleVersion | None = None,
        trials: int,
        seed: int,
        budget: float,
        quick: bool,
        pairing: bool,
        skip_unnumbered: bool,
        beam: bool = True,
        beam_width: int | None = None,
        compress: bool = True,
        rect_fast: bool = True,
        low_fill_rework: bool = False,
        low_fill_threshold: float = 0.6,
        candidate_mode: str = "bbox",
        ordered_pairing_parameters: dict[str, Any] | None = None,
        certified: bool = False,
        object_store: ObjectStore | None = None,
        artifact_object_prefix: str | None = None,
        session_store: WorkflowSessionStore | SqliteWorkflowSessionStore | None = None,
        output_dir: Path | None = None,
        tenant_id: str = "default",
        project_id: str | None = None,
        recognition_memory_path: Path | None = None,
        recognition_model_path: Path | None = None,
        global_feedback_dir: Path | None = None,
        session_id: str | None = None,
        restore_session: WorkflowSession | None = None,
        use_template: bool = False,
        cold_start: bool = False,
        numbered_dxf_options: dict[str, Any] | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.dxf_path = Path(dxf_path)
        self.output_dir = output_dir or self._make_output_dir()
        self.output_dir.mkdir(parents=True, exist_ok=True)

        stem = self.dxf_path.stem
        self.project_id = project_id or stem
        self.recognition_memory_path = (
            Path(recognition_memory_path)
            if recognition_memory_path is not None
            else self.output_dir / "recognition_memory.json"
        )
        self.global_feedback_dir = (
            Path(global_feedback_dir)
            if global_feedback_dir is not None
            else self.output_dir / "global_feedback"
        )
        self.recognition_model_path = (
            Path(recognition_model_path)
            if recognition_model_path is not None
            else self.output_dir / "recognition_model.json"
        )
        self.recognition_memory = load_recognition_memory(
            self.recognition_memory_path
        )
        self.recognition_model = load_recognition_model(
            self.recognition_model_path
        )
        self.numbered_path = str(self.output_dir / f"{stem}_numbered_原位.dxf")
        suffix = f"{int(width_mm)}x{int(height_mm)}"
        self.nested_path = str(self.output_dir / f"{stem}_nested_{suffix}.dxf")
        self.report_path = str(self.output_dir / f"{stem}_report_{suffix}.json")

        self.context = JobContext(
            dxf_path=str(self.dxf_path),
            tenant_id=tenant_id,
            project_id=self.project_id,
            unit=unit,
            nesting_profile=profile,
            sheet_spec=sheet_spec,
            process_policy=process_policy,
            rule_binding=rule_binding,
            rule_version=rule_version,
            width_mm=width_mm,
            height_mm=height_mm,
            thickness_mm=thickness_mm,
            trials=trials,
            seed=seed,
            budget=budget,
            quick=quick,
            certified=certified,
            pairing=pairing,
            beam=beam,
            beam_width=beam_width,
            compress=compress,
            rect_fast=rect_fast,
            low_fill_rework=low_fill_rework,
            low_fill_threshold=low_fill_threshold,
            candidate_mode=candidate_mode,
            ordered_pairing_parameters=(
                dict(ordered_pairing_parameters)
                if ordered_pairing_parameters is not None
                else None
            ),
            skip_unnumbered=skip_unnumbered,
            output_dir=self.output_dir,
            recognition_memory=self.recognition_memory,
            recognition_memory_path=self.recognition_memory_path,
            recognition_model=self.recognition_model,
            recognition_model_path=self.recognition_model_path,
            global_feedback_dir=self.global_feedback_dir,
            use_template=use_template and not cold_start,
            use_case_library=not cold_start,
        )
        options = dict(numbered_dxf_options or {})
        self.context.numbered_dxf_include_dimensions = bool(
            options.get("include_dimensions", False)
        )
        self.context.numbered_dxf_include_materials = bool(
            options.get("include_materials", False)
        )
        self.context.numbered_dxf_include_closure_checks = bool(
            options.get("include_closure_checks", False)
        )
        self.context.numbered_dxf_preserve_original_labels = bool(
            options.get("preserve_original_labels", True)
        )

        self.session_id = (
            session_id
            or f"agent-{stem}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
        )
        self.context.job_id = self.session_id
        self.session = restore_session or WorkflowSession(
            session_id=self.session_id
        )
        self.object_store = object_store
        self.artifact_object_prefix = (
            artifact_object_prefix or f"jobs/{self.session_id}/artifacts"
        ).rstrip("/")
        self.store = session_store or WorkflowSessionStore(self.output_dir)
        self.artifact_store = ArtifactStore(self.output_dir / "artifacts")
        self.lineage_store = ArtifactStore(
            Path(self.output_dir).resolve() / "artifacts" / "lineage"
        )
        self.lineage_snapshot_path = (
            Path(self.output_dir) / "artifacts" / "artifact_lineage.json"
        )
        self.lineage_validation: dict[str, Any] = {
            "ok": True,
            "record_count": len(self.session.artifact_lineage),
            "errors": [],
        }
        self.lineage_sync_errors: list[dict[str, Any]] = []
        self.provider = build_agent_plan_provider(provider_name)
        tool_timeout_s = float(
            os.environ.get("STONEBOT_TOOL_TIMEOUT_S", "1800")
        )
        self.worker = Worker(
            build_tool_handlers(self.context),
            default_timeout_s=tool_timeout_s,
        )
        self.loop = AgentLoop(
            self.session,
            self.worker,
            self.provider,
            store=self.store,
        )
        if provider_name == "queue" and restore_session is None:
            self.provider.enqueue(
                build_initial_plan(
                    str(self.dxf_path),
                    self.numbered_path,
                    skip_unnumbered=skip_unnumbered,
                    numbered_dxf_options=options,
                )
            )
        self.last_result: AgentLoopResult | None = None
        self.last_error: str | None = None
        # Latest artifact-sync failures, exposed through status(). The list is
        # rebuilt on every _record_artifacts() call so it always describes the
        # most recent attempt instead of accumulating stale errors.
        self.artifact_sync_errors: list[dict[str, Any]] = []

    def _make_output_dir(self) -> Path:
        stem = self.dxf_path.stem
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return PROJECT_ROOT / "output" / f"{timestamp}_{stem}"

    def run_next(self) -> AgentLoopResult:
        try:
            self.last_result = self.loop.run_next(self.context)
            self.last_error = None
        except Exception as exc:  # noqa: BLE001 - service boundary
            self.last_error = str(exc)
            self.session.block(f"runtime error: {exc}")
            self.last_result = AgentLoopResult(
                session_id=self.session.session_id,
                stage=self.session.current_stage,
                completed=False,
                blocked=True,
                confirmation_required=False,
                tool_results=[],
            )
        self._record_artifacts()
        self.store.save(self.session)
        return self.last_result

    def start(self) -> AgentLoopResult:
        """Start a newly created job without duplicating a queued plan."""
        if self.provider_name == "queue" and not getattr(
            self.provider,
            "has_pending_plans",
            False,
        ):
            self.provider.enqueue(
                build_initial_plan(
                    str(self.dxf_path),
                    self.numbered_path,
                    skip_unnumbered=self.context.skip_unnumbered,
                    numbered_dxf_options={
                        "include_dimensions": (
                            self.context.numbered_dxf_include_dimensions
                        ),
                        "include_materials": (
                            self.context.numbered_dxf_include_materials
                        ),
                        "include_closure_checks": (
                            self.context.numbered_dxf_include_closure_checks
                        ),
                        "preserve_original_labels": (
                            self.context.numbered_dxf_preserve_original_labels
                        ),
                    },
                )
            )
        return self.run_next()

    def confirm(
        self,
        decision: str,
        *,
        feedback_scope: FeedbackScope = FeedbackScope.PROJECT,
    ) -> AgentLoopResult:
        if self.last_result is None or not self.last_result.confirmation_required:
            raise RuntimeError("no confirmation gate is waiting")

        normalized = decision.strip().lower()
        if normalized in {"cancel", "reject", "no", "n"}:
            self.session.cancel("用户拒绝确认")
            self._record_artifacts()
            self.store.save(self.session)
            self.last_result = AgentLoopResult(
                session_id=self.session.session_id,
                stage=self.session.current_stage,
                completed=False,
                blocked=False,
                confirmation_required=False,
                tool_results=[],
            )
            return self.last_result

        if normalized not in {"confirm", "yes", "y"}:
            raise ValueError(f"unknown confirmation decision: {decision!r}")

        if (
            self.last_result.stage == WorkflowStage.AUDITED.value
            and not self.context.recognition_confirmation_recorded
        ):
            _feedback, feedback_path = record_confirmation_feedback(
                self.context,
                scope=FeedbackScope(feedback_scope),
            )
            self.context.recognition_confirmation_recorded = True
            self.context.recognition_confirmation_artifact_path = feedback_path
            self._record_artifacts()

        if self.provider_name == "queue":
            self.provider.enqueue(
                plan_after_confirmation(
                    self.last_result.stage,
                    width_mm=self.context.width_mm,
                    height_mm=self.context.height_mm,
                    thickness_mm=self.context.thickness_mm,
                    nested_path=self.nested_path,
                    report_path=self.report_path,
                    trials=self.context.trials,
                    seed=self.context.seed,
                    budget=self.context.budget,
                    quick=self.context.quick,
                    certified=self.context.certified,
                    pairing=self.context.pairing,
                    beam=self.context.beam,
                    beam_width=self.context.beam_width,
                    compress=self.context.compress,
                    rect_fast=self.context.rect_fast,
                    low_fill_rework=self.context.low_fill_rework,
                    low_fill_threshold=self.context.low_fill_threshold,
                    candidate_mode=self.context.candidate_mode,
                    ordered_pairing_parameters=(
                        self.context.ordered_pairing_parameters
                    ),
                )
            )
        return self.run_next()

    def correct(self, plan: CorrectionPlan) -> dict[str, Any]:
        """Apply a structured correction and return to the numbering gate."""
        if not self.context.parts:
            raise RuntimeError("no numbered drawing is available for correction")
        current_stage = self.session.stage
        allowed_stages = {
            WorkflowStage.AUDITED,
            WorkflowStage.NUMBERING_CONFIRMED,
            WorkflowStage.NESTED_REPORTED,
            WorkflowStage.POSTPROCESS_CONFIRMED,
        }
        if current_stage not in allowed_stages:
            raise RuntimeError(
                f"correction is not allowed in stage {current_stage.value}"
            )
        if current_stage != WorkflowStage.AUDITED:
            self.session.backtrack(
                WorkflowStage.AUDITED,
                reason="用户纠正原位DXF",
                artifact_id=plan.plan_id,
            )

        result = self.worker.execute(
            ToolCall(
                "apply_drawing_corrections",
                {"plan": plan.model_dump(mode="json")},
            ),
            stage=self.session.stage,
        )
        if not result.ok:
            raise RuntimeError(result.error or "drawing correction failed")
        self._record_artifacts()
        self.store.save(self.session)
        self.last_result = AgentLoopResult(
            session_id=self.session.session_id,
            stage=self.session.current_stage,
            completed=False,
            blocked=False,
            confirmation_required=True,
            tool_results=[result],
        )
        self.last_error = None
        return result.output

    def rollback_nesting(self, revision_id: str) -> dict[str, Any]:
        """把 active 排板版本切换到历史版本（不覆盖历史）。

        已校验版本回滚后可直接交付；后处理确认之后回滚会让会话退回到
        nested_reported，与编排器行为一致。
        """
        revision_id = str(revision_id or "").strip()
        if not revision_id:
            raise RuntimeError("rollback_nesting requires revision_id")
        allowed_stages = {
            WorkflowStage.NESTED_REPORTED,
            WorkflowStage.POSTPROCESS_CONFIRMED,
        }
        if self.session.stage not in allowed_stages:
            raise RuntimeError(
                "rollback_nesting is not allowed in stage "
                f"{self.session.stage.value}"
            )
        result = self.worker.execute(
            ToolCall("rollback_nesting", {"revision_id": revision_id}),
            stage=self.session.stage,
        )
        if not result.ok:
            raise RuntimeError(result.error or "rollback_nesting failed")
        if self.session.stage == WorkflowStage.POSTPROCESS_CONFIRMED:
            self.session.backtrack(
                WorkflowStage.NESTED_REPORTED,
                reason="rollback_nesting",
            )
        self._refresh_gate_result()
        self._record_artifacts()
        self.store.save(self.session)
        return result.output

    def renest(self, *, reason: str = "用户调整排板条件") -> AgentLoopResult:
        """按当前排板参数重排一次，不重新读图、不重新确认图纸。

        用于"同一张确认图纸，换一种排板条件再排一版"：旋转限制、
        让尺是否参与、大板尺寸、刀缝、工艺等。每次重排追加一个
        不可变 NestingRevision，旧版本全部保留，可随时回滚比对。

        重排失败（例如新尺寸放不下、参数组合非法）时不阻塞会话：
        恢复原阶段与原排板结果，把错误抛给调用方，用户改完条件
        可以直接再试。
        """
        allowed_stages = {
            WorkflowStage.NESTED_REPORTED,
            WorkflowStage.POSTPROCESS_CONFIRMED,
        }
        if self.session.stage not in allowed_stages:
            raise RuntimeError(
                "renest is not allowed in stage "
                f"{self.session.stage.value}"
            )
        if self.context.confirmed_drawing is None:
            raise RuntimeError(
                "renest requires a confirmed drawing snapshot"
            )
        previous_stage = self.session.stage
        context = self.context
        snapshot = {
            "result": context.result,
            "nesting_outcome": context.nesting_outcome,
            "active_revision_id": context.active_revision_id,
            "postprocess_revision_id": context.postprocess_revision_id,
            "validation_errors": list(context.validation_errors or []),
            "manufacturing_metrics": dict(context.manufacturing_metrics or {}),
            "kerf_metrics": context.kerf_metrics,
            "template_result": context.template_result,
            "template_name": context.template_name,
            "nested_dxf_path": context.nested_dxf_path,
            "report_path": context.report_path,
            "ordered_pairing_parameters": (
                dict(context.ordered_pairing_parameters)
                if context.ordered_pairing_parameters is not None
                else None
            ),
            "optimizer_stats": dict(context.optimizer_stats),
        }
        self.session.backtrack(
            WorkflowStage.NUMBERING_CONFIRMED,
            reason=reason,
        )
        # 旧的后处理结果与新版本无关，必须重新校验后才能出图。
        context.postprocess_revision_id = None
        context.nested_dxf_path = None
        context.report_path = None
        plan = plan_after_confirmation(
            WorkflowStage.NUMBERING_CONFIRMED.value,
            width_mm=context.width_mm,
            height_mm=context.height_mm,
            thickness_mm=context.thickness_mm,
            nested_path=self.nested_path,
            report_path=self.report_path,
            trials=context.trials,
            seed=context.seed,
            budget=context.budget,
            quick=context.quick,
            certified=context.certified,
            pairing=context.pairing,
            beam=context.beam,
            beam_width=context.beam_width,
            compress=context.compress,
            rect_fast=context.rect_fast,
            low_fill_rework=context.low_fill_rework,
            low_fill_threshold=context.low_fill_threshold,
            candidate_mode=context.candidate_mode,
            ordered_pairing_parameters=context.ordered_pairing_parameters,
        )
        if not plan:
            self._restore_after_failed_renest(snapshot, previous_stage)
            raise RuntimeError("no re-nesting plan could be built")
        result = self.worker.execute(plan[0], stage=self.session.stage)
        if not result.ok:
            self._restore_after_failed_renest(snapshot, previous_stage)
            raise RuntimeError(result.error or "re-nesting failed")
        # worker 只执行工具，不改会话阶段；推进与编排器保持一致。
        self.session.transition(
            WorkflowStage.NESTED_REPORTED,
            summary={"tool": plan[0].tool, "reason": "renest"},
        )
        self._refresh_gate_result()
        self._record_artifacts()
        self.store.save(self.session)
        return self.last_result

    def _restore_after_failed_renest(
        self,
        snapshot: dict[str, Any],
        previous_stage: WorkflowStage,
    ) -> None:
        """重排失败时把会话与排板结果恢复原样。

        会话停在 NUMBERING_CONFIRMED（已回溯），逐级前进回原阶段；
        JobContext 的排板结果/版本指针全部还原，旧版本仍可交付。
        """
        context = self.context
        context.result = snapshot["result"]
        context.nesting_outcome = snapshot["nesting_outcome"]
        context.active_revision_id = snapshot["active_revision_id"]
        context.postprocess_revision_id = snapshot["postprocess_revision_id"]
        context.validation_errors = snapshot["validation_errors"]
        context.manufacturing_metrics = snapshot["manufacturing_metrics"]
        context.kerf_metrics = snapshot["kerf_metrics"]
        context.template_result = snapshot["template_result"]
        context.template_name = snapshot["template_name"]
        context.nested_dxf_path = snapshot["nested_dxf_path"]
        context.report_path = snapshot["report_path"]
        context.ordered_pairing_parameters = snapshot[
            "ordered_pairing_parameters"
        ]
        context.optimizer_stats = snapshot["optimizer_stats"]
        target_index = FORWARD_FLOW.index(previous_stage)
        while True:
            current_index = FORWARD_FLOW.index(self.session.stage)
            if current_index >= target_index:
                break
            self.session.transition(
                FORWARD_FLOW[current_index + 1],
                reason="renest_failed_restore",
            )
        self._refresh_gate_result()
        self._record_artifacts()
        self.store.save(self.session)

    def _refresh_gate_result(self) -> None:
        """把待确认门状态同步成当前阶段。

        回滚/重排会改变会话阶段但不经过 loop，若不刷新，
        下一次 `confirm()` 会按旧的 last_result.stage 生成计划，
        把命令发到错误的阶段。
        """
        stage = self.session.stage
        self.last_result = AgentLoopResult(
            session_id=self.session.session_id,
            stage=stage.value,
            completed=stage == WorkflowStage.COMPLETED,
            blocked=stage == WorkflowStage.BLOCKED,
            confirmation_required=stage in AgentLoop.confirmation_stages,
            tool_results=[],
        )

    def resume(self) -> AgentLoopResult:
        """Continue a recovered non-gate session from its current stage."""
        if self.provider_name == "queue":
            plan = self._plan_for_current_stage()
            if plan:
                self.provider.enqueue(plan)
        return self.run_next()

    def _plan_for_current_stage(self) -> list[ToolCall]:
        stage = self.session.stage
        if stage == WorkflowStage.NUMBERING_CONFIRMED:
            return [
                ToolCall(
                    "nest_parts",
                    {
                        "sheet_width": self.context.width_mm,
                        "sheet_height": self.context.height_mm,
                        "thickness": self.context.thickness_mm,
                        "trials": self.context.trials,
                        "seed": self.context.seed,
                        "budget": self.context.budget,
                        "quick": self.context.quick,
                        "pairing": self.context.pairing,
                        "beam": self.context.beam,
                        "beam_width": self.context.beam_width,
                        "compress": self.context.compress,
                        "rect_fast": self.context.rect_fast,
                        "low_fill_rework": self.context.low_fill_rework,
                        "low_fill_threshold": self.context.low_fill_threshold,
                        "candidate_mode": self.context.candidate_mode,
                    },
                )
            ]

        tool_stages = {
            "analyze_drawing": WorkflowStage.UPLOADED,
            "match_profile": WorkflowStage.ANALYZED,
            "read_dxf": WorkflowStage.PROFILE_MATCHED,
            "audit_drawing": WorkflowStage.READ,
            "assign_numbers": WorkflowStage.AUDITED,
            "write_numbered_dxf": WorkflowStage.AUDITED,
        }
        current_index = FORWARD_FLOW.index(stage)
        return [
            call
            for call in build_initial_plan(
                str(self.dxf_path),
                self.numbered_path,
                skip_unnumbered=self.context.skip_unnumbered,
                numbered_dxf_options={
                    "include_dimensions": (
                        self.context.numbered_dxf_include_dimensions
                    ),
                    "include_materials": (
                        self.context.numbered_dxf_include_materials
                    ),
                    "include_closure_checks": (
                        self.context.numbered_dxf_include_closure_checks
                    ),
                    "preserve_original_labels": (
                        self.context.numbered_dxf_preserve_original_labels
                    ),
                },
            )
            if FORWARD_FLOW.index(tool_stages[call.tool]) >= current_index
        ]

    def cancel(self) -> None:
        self.session.cancel("用户取消任务")
        self._record_artifacts()
        self.store.save(self.session)

    def _record_artifacts(self) -> None:
        self.artifact_sync_errors = []
        candidates = {
            "numbered_dxf": self.context.numbered_dxf_path,
            "nested_dxf": self.context.nested_dxf_path,
            "report": self.context.report_path,
            "check": self.context.check_path,
            "confirmed_drawing": self.context.confirmed_drawing_path,
            "recognition_confirmation": (
                self.context.recognition_confirmation_artifact_path
            ),
        }
        for correction in self.context.correction_history:
            revision = correction.get("revision")
            artifact_path = correction.get("artifact_path")
            if revision is not None and artifact_path:
                candidates[f"numbered_dxf_r{revision}"] = Path(artifact_path)
            diff_path = correction.get("diff_artifact_path")
            if revision is not None and diff_path:
                candidates[f"correction_diff_r{revision}"] = Path(diff_path)
            feedback_path = correction.get("feedback_artifact_path")
            if revision is not None and feedback_path:
                candidates[f"recognition_feedback_r{revision}"] = Path(
                    feedback_path
                )
        project_id = self.context.project_id or self.dxf_path.stem
        for key, path in candidates.items():
            if path is None or not Path(path).exists():
                continue
            ref = self.artifact_store.track(
                project_id,
                self.session.current_stage,
                path,
            )
            artifact = ref.to_dict()
            if self.object_store is not None:
                object_key = (
                    f"{self.artifact_object_prefix}/{key}/{Path(path).name}"
                )
                try:
                    object_ref = self.object_store.put_bytes(
                        object_key,
                        Path(path).read_bytes(),
                    )
                    artifact["object_key"] = object_ref["key"]
                except Exception as exc:  # noqa: BLE001 - local path is fallback
                    # The local artifact stays usable, but the failure must be
                    # observable instead of silently swallowed.
                    message = f"{type(exc).__name__}: {exc}"
                    artifact["object_store_error"] = message
                    self.artifact_sync_errors.append(
                        {
                            "artifact": key,
                            "object_key": object_key,
                            "error": message,
                        }
                    )
            self.session.artifacts[key] = artifact
        self._update_artifact_lineage()

    def _update_artifact_lineage(self) -> None:
        """Record canonical output copies and their provenance edges."""
        self.lineage_validation, self.lineage_sync_errors = (
            record_runtime_artifact_lineage(
                session=self.session,
                context=self.context,
                dxf_path=self.dxf_path,
                project_id=self.project_id,
                lineage_store=self.lineage_store,
                snapshot_path=self.lineage_snapshot_path,
            )
        )

    def validate_artifact_lineage(
        self,
        *,
        verify_files: bool = True,
    ) -> dict[str, Any]:
        """Deep-validate persisted lineage on demand."""
        records = [
            ArtifactRecord.model_validate(raw)
            for raw in self.session.artifact_lineage
        ]
        report = ArtifactLineageGraph(records).validate(
            verify_files=verify_files
        )
        self.lineage_validation = report
        return {
            **report,
            "snapshot_path": (
                str(self.lineage_snapshot_path)
                if self.lineage_snapshot_path.is_file()
                else None
            ),
            "active_revision_id": self.context.active_revision_id,
            "postprocess_revision_id": (
                self.context.postprocess_revision_id
            ),
        }

    def status(self) -> dict[str, Any]:
        snapshot = self.context.snapshot()
        return {
            "job_id": self.session.session_id,
            "stage": self.session.current_stage,
            "completed": self.last_result.completed if self.last_result else False,
            "blocked": self.last_result.blocked if self.last_result else False,
            "confirmation_required": (
                self.last_result.confirmation_required
                if self.last_result
                else False
            ),
            "artifacts": snapshot["artifacts"],
            "session_artifacts": self.session.artifacts,
            "artifact_sync_errors": list(self.artifact_sync_errors),
            "lineage_sync_errors": list(self.lineage_sync_errors),
            "artifact_lineage": {
                **self.lineage_validation,
                "snapshot_path": (
                    str(self.lineage_snapshot_path)
                    if self.lineage_snapshot_path.is_file()
                    else None
                ),
                "active_revision_id": self.context.active_revision_id,
                "postprocess_revision_id": (
                    self.context.postprocess_revision_id
                ),
            },
            "correction_context": build_correction_context(self.context),
            "error": self.last_error,
            "session": self.session.to_dict(),
            "last_result": (
                self.last_result.to_dict() if self.last_result else None
            ),
        }
