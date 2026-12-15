"""HTTP API 请求模型。

从 ``src/http_api.py`` 按 ``docs/modularization-plan.md`` 的步骤 2 抽出。
``http_api`` 继续再导出这些名字，保持既有导入兼容。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from src.nesting_contracts import OversizeMode
from src.recognition_contracts import FeedbackScope


class JobCreateRequest(BaseModel):
    dxf_path: str
    tenant_id: str = "default"

    # 兼容旧接口：width/height 表示标称大板尺寸。
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    thickness_mm: float = Field(default=20.0, gt=0)

    # 新排板契约字段；未提供时可利用尺寸默认等于标称尺寸。
    usable_width_mm: float | None = Field(default=None, gt=0)
    usable_height_mm: float | None = Field(default=None, gt=0)
    oversize_enabled: bool = False
    oversize_mode: OversizeMode = OversizeMode.TOTAL
    oversize_width_mm: float = Field(default=0.0, ge=0)
    oversize_height_mm: float = Field(default=0.0, ge=0)
    kerf_mm: float = Field(default=0.0, ge=0)
    rotation_degrees: list[float] | None = None
    allow_shared_edge: bool = True

    unit: Literal["metric", "imperial"] = "metric"
    profile: str | None = None
    process: Literal["bridge", "waterjet", "laser"] | None = None
    provider: Literal["queue", "llm"] = "queue"
    trials: int = 1
    seed: int = 0
    budget: float = 0.0
    quick: bool = True
    pairing: bool = False
    beam: bool = True
    beam_width: int | None = Field(default=None, ge=1)
    compress: bool = True
    rect_fast: bool = True
    low_fill_rework: bool = False
    low_fill_threshold: float = Field(default=0.6, gt=0, le=1)
    candidate_mode: Literal["bbox", "nfp_lite"] = "bbox"
    skip_unnumbered: bool = True
    project_id: str | None = None

    # 模板布局复用与冷启动都是显式选择，默认只用算法 + 现有配置。
    use_template: bool = False
    cold_start: bool = False

    @model_validator(mode="after")
    def validate_process_parameters(self) -> "JobCreateRequest":
        if self.process == "bridge" and self.kerf_mm <= 0:
            raise ValueError("bridge process requires kerf_mm > 0")
        if self.low_fill_rework and self.process not in {"waterjet", "laser"}:
            raise ValueError(
                "low_fill_rework requires process=waterjet or process=laser"
            )
        if (
            self.candidate_mode != "bbox"
            and self.process not in {"waterjet", "laser"}
        ):
            raise ValueError(
                "candidate_mode=nfp_lite requires process=waterjet or laser"
            )
        if self.low_fill_rework and self.pairing:
            raise ValueError(
                "low_fill_rework cannot be combined with pairing"
            )
        return self


class ConfirmationRequest(BaseModel):
    decision: str
    feedback_scope: FeedbackScope = FeedbackScope.PROJECT
    output_directory: str | None = None
    overwrite: bool = False


class ReviewRequest(BaseModel):
    max_reductions: int = 1


class CorrectionRequest(BaseModel):
    instruction: str = Field(min_length=1)
    target_ids: list[str] = Field(default_factory=list)
    operations: list[dict[str, Any]] | None = None
    feedback_scope: FeedbackScope = FeedbackScope.PROJECT


class TextureGenerationRequest(BaseModel):
    pattern_manifest_path: str = Field(min_length=1)
    image_reference_mode: Literal["absolute", "relative"] = "absolute"
    archive: bool = True


class AdminOperationRequest(BaseModel):
    tenant_id: str | None = None
    dry_run: bool = True
    activate: bool = True
    apply_retention: bool = False
    force: bool = False


class ModelRollbackRequest(BaseModel):
    version: str = Field(min_length=1)


class ConversationCreateRequest(BaseModel):
    tenant_id: str = "default"


class ConversationMessageRequest(BaseModel):
    role: Literal["user", "assistant"] = "user"
    content: str
    attachments: list[dict[str, Any]] | None = None
    parameters: dict[str, Any] | None = None
