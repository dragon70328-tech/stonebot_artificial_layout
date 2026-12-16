"""Minimal StoneBot ontology contracts for project, job, artifact and decisions.

The existing drawing, correction and nesting contracts remain the source of
truth for those stages.  This module adds the cross-stage entities that tie
them into one traceable domain graph.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import Field

from src.contracts import ActorKind, Contract
from src.workflow_session import WorkflowStage


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Project(Contract):
    """A tenant-scoped project container."""

    project_id: str = Field(min_length=1)
    name: str = ""
    tenant_id: str = "default"
    description: str = ""
    created_at: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Job(Contract):
    """One business operation on a project, pinned to a drawing revision."""

    job_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    tenant_id: str = "default"
    drawing_source_id: str | None = None
    active_revision_id: str | None = None
    stage: WorkflowStage = WorkflowStage.UPLOADED
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ArtifactRecord(Contract):
    """A versioned, content-addressed artifact with provenance."""

    artifact_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    job_id: str | None = None
    stage: str = ""
    stage_version: str = ""
    artifact_type: str = ""
    content_digest: str = ""
    path: str | None = None
    media_type: str | None = None
    producer: str | None = None
    producer_version: str | None = None
    input_digest: str | None = None
    parent_artifact_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Decision(Contract):
    """A human or system decision recorded at a workflow gate."""

    decision_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    job_id: str | None = None
    gate: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    actor_kind: ActorKind = ActorKind.USER
    actor_id: str | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    rationale: str = ""
    input_digest: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceRecord(Contract):
    """Typed evidence supporting an entity, grouping or issue."""

    evidence_id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    source_entity_ids: list[str] = Field(default_factory=list)
    entity_handles: list[str] = Field(default_factory=list)
    coordinates: list[float] = Field(default_factory=list)
    description: str = ""
    rule_id: str | None = None
    artifact_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class CapabilityDescriptor(Contract):
    """Declarative description of a versioned Core/profile/strategy capability."""

    capability_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    kind: Literal["core", "strategy", "profile", "tool", "adapter"]
    description: str = ""
    input_schemas: list[str] = Field(default_factory=list)
    output_schemas: list[str] = Field(default_factory=list)
    supported_error_codes: list[str] = Field(default_factory=list)
    deterministic: bool = True
    requires_human_confirmation: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class FailureCode(str, Enum):
    """Stable machine-readable failure codes for fail-closed workflows."""

    AMBIGUOUS_PROFILE = "ambiguous_profile"
    UNSUPPORTED_DRAWING_FAMILY = "unsupported_drawing_family"
    CAPABILITY_NOT_AVAILABLE = "capability_not_available"
    LOW_CONFIDENCE = "low_confidence"
    INVALID_GEOMETRY = "invalid_geometry"
    NUMBER_ASSIGNMENT_FAILED = "number_assignment_failed"
    SCHEMA_INCOMPATIBLE = "schema_incompatible"
    VERSION_INCOMPATIBLE = "version_incompatible"


class CapabilityGap(Contract):
    """Structured record of a task blocked by a missing/unsupported capability.

    It is the bridge between the deterministic Runtime and the offline
    Codex/developer authoring workflow; it never contains executable code.
    """

    gap_id: str = Field(min_length=1)
    job_id: str | None = None
    drawing_id: str | None = None
    failure_code: FailureCode
    message: str = ""
    capability_kind: Literal[
        "core",
        "strategy",
        "profile",
        "tool",
        "adapter",
    ] | None = None
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    input_digest: str | None = None
    next_actions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)
