"""Local CLI agent loop.

This is the first human-facing consumer of the agent architecture. It keeps
the existing deterministic tool chain, but drives it through AgentLoop and
pauses at the three confirmation gates.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from src.ai_planning import ToolCall
from src.llm_client import LLMError
from src.llm_plan_provider import LLMPlanProvider
from src.openai_llm_client import OpenAICompatibleClient
from src.units import UnitSystem
from src.workflow_session import WorkflowSession, WorkflowStage


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class QueuePlanProvider:
    def __init__(self) -> None:
        self.queue: list[list[ToolCall]] = []

    @property
    def has_pending_plans(self) -> bool:
        return bool(self.queue)

    def enqueue(self, plan: list[ToolCall]) -> None:
        self.queue.append(plan)

    def plan(self, session: WorkflowSession, context: Any) -> list[ToolCall]:
        if not self.queue:
            return []
        return self.queue.pop(0)


def build_agent_plan_provider(provider_name: str):
    if provider_name == "llm":
        client = OpenAICompatibleClient()
        if not client.api_key:
            raise LLMError(
                "OPENAI_API_KEY is not configured for --agent-provider llm"
            )
        return LLMPlanProvider(client)
    if provider_name != "queue":
        raise ValueError(f"unknown agent provider: {provider_name}")
    return QueuePlanProvider()


def _make_output_dir(dxf_path: str) -> Path:
    stem = Path(dxf_path).stem
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = PROJECT_ROOT / "output" / f"{timestamp}_{stem}"
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def build_initial_plan(
    dxf_path: str,
    numbered_path: str,
    *,
    skip_unnumbered: bool,
    numbered_dxf_options: dict[str, Any] | None = None,
) -> list[ToolCall]:
    write_args = {"path": numbered_path, **(numbered_dxf_options or {})}
    return [
        ToolCall("analyze_drawing", {"path": dxf_path}),
        ToolCall("match_profile", {"path": dxf_path}),
        ToolCall("read_dxf", {"path": dxf_path}),
        ToolCall("audit_drawing", {"path": dxf_path}),
        ToolCall(
            "assign_numbers",
            {
                "path": dxf_path,
                "numbering_mode": (
                    "auto_prefix" if skip_unnumbered else "original"
                ),
            },
        ),
        ToolCall("write_numbered_dxf", write_args),
    ]


def plan_after_confirmation(
    stage: str,
    *,
    width_mm: float,
    height_mm: float,
    thickness_mm: float,
    nested_path: str,
    report_path: str,
    trials: int,
    seed: int,
    budget: float,
    quick: bool,
    pairing: bool,
    beam: bool = True,
    beam_width: int | None = None,
    compress: bool = True,
    rect_fast: bool = True,
    low_fill_rework: bool = False,
    low_fill_threshold: float = 0.6,
    candidate_mode: str = "bbox",
    certified: bool = False,
    ordered_pairing_parameters: dict[str, Any] | None = None,
) -> list[ToolCall]:
    nest_args: dict[str, Any] = {
        "sheet_width": width_mm,
        "sheet_height": height_mm,
        "thickness": thickness_mm,
        "trials": trials,
        "seed": seed,
        "budget": budget,
        "quick": quick,
        "certified": certified,
        "pairing": pairing,
        "beam": beam,
        "beam_width": beam_width,
        "compress": compress,
        "rect_fast": rect_fast,
        "low_fill_rework": low_fill_rework,
        "low_fill_threshold": low_fill_threshold,
        "candidate_mode": candidate_mode,
    }
    if ordered_pairing_parameters is not None:
        nest_args["ordered_pairing_parameters"] = dict(
            ordered_pairing_parameters
        )
    nest_call = ToolCall(
        "nest_parts",
        nest_args,
    )
    if stage == WorkflowStage.AUDITED.value:
        return [
            ToolCall("confirm_numbering", {"decision": "confirmed"}),
            nest_call,
        ]
    # 图纸已确认、只是换了排板条件（旋转/让尺/大板尺寸…）：
    # 直接重排，不重新读图也不重新确认图纸。新版本追加进版本链，
    # 旧版本保留可回滚。
    if stage == WorkflowStage.NUMBERING_CONFIRMED.value:
        return [nest_call]
    if stage == WorkflowStage.NESTED_REPORTED.value:
        return [ToolCall("postprocess", {"result": {}})]
    if stage == WorkflowStage.POSTPROCESS_CONFIRMED.value:
        return [
            ToolCall("write_dxf", {"path": nested_path}),
            ToolCall("write_report", {"path": report_path}),
        ]
    return []


def run_agent_mode(
    dxf_path: str,
    width_mm: float,
    height_mm: float,
    thickness_mm: float,
    unit: UnitSystem,
    profile,
    agent_provider: str = "queue",
    *,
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
    certified: bool = False,
    ordered_pairing_parameters: dict[str, Any] | None = None,
) -> int:
    from src.agent_runtime import AgentRuntime

    output_dir = _make_output_dir(dxf_path)
    try:
        runtime = AgentRuntime(
            dxf_path,
            width_mm,
            height_mm,
            thickness_mm,
            unit,
            profile,
            provider_name=agent_provider,
            trials=trials,
            seed=seed,
            budget=budget,
            quick=quick,
            certified=certified,
            pairing=pairing,
            skip_unnumbered=skip_unnumbered,
            beam=beam,
            beam_width=beam_width,
            compress=compress,
            rect_fast=rect_fast,
            low_fill_rework=low_fill_rework,
            low_fill_threshold=low_fill_threshold,
            candidate_mode=candidate_mode,
            ordered_pairing_parameters=ordered_pairing_parameters,
            output_dir=output_dir,
        )
    except (LLMError, ValueError) as exc:
        print(f"[agent] {exc}")
        return 1

    result = runtime.run_next()
    while True:
        print(f"[agent] stage={result.stage} blocked={result.blocked} "
              f"completed={result.completed}")

        if result.blocked:
            print("Agent loop blocked.")
            return 1
        if result.completed:
            print(f"DXF: {runtime.nested_path}")
            print(f"报告: {runtime.report_path}")
            return 0
        if not result.confirmation_required:
            print("Agent loop stopped without a confirmation gate or terminal state.")
            return 1

        if result.stage == WorkflowStage.AUDITED.value:
            prompt = "编号确认通过后开始排板？[y/N]: "
        elif result.stage == WorkflowStage.NESTED_REPORTED.value:
            prompt = "是否接受当前板数并开始后处理？[y/N]: "
        elif result.stage == WorkflowStage.POSTPROCESS_CONFIRMED.value:
            prompt = "后处理检查通过，是否生成最终 DXF/报告？[y/N]: "
        else:
            prompt = "是否继续？[y/N]: "

        answer = input(prompt).strip().lower()
        if answer not in ("y", "yes"):
            runtime.cancel()
            print("已取消。")
            return 1

        result = runtime.confirm("yes")
