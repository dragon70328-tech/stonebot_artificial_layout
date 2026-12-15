"""Contracts for generic specification groups and their extraction results.

``SpecGroup`` is a domain-level grouping of drawing members that belong to one
specification record.  Project-specific rules (for example RIVA ``LH+BUH``)
belong in a strategy/profile configuration; the contract itself stays generic.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import Field

from src.contracts import Contract, DrawingIssue
from src.ontology_contracts import EvidenceRecord


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SpecGroupMember(Contract):
    """One entity participating in a specification group."""

    member_id: str = Field(min_length=1)
    entity_handle: str | None = None
    entity_type: str = ""
    role: Literal[
        "panel",
        "hole",
        "label",
        "container",
        "reference",
        "other",
    ] = "panel"
    geometry_wkt: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)


class SpecGroup(Contract):
    """A group of drawing members belonging to one specification record."""

    group_id: str = Field(min_length=1)
    drawing_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    spec_code: str = ""
    material_code: str | None = None
    container_handle: str | None = None
    bounds: list[float] = Field(default_factory=list)
    members: list[SpecGroupMember] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    status: Literal[
        "extracted",
        "preview",
        "confirmed",
        "rejected",
    ] = "extracted"
    properties: dict[str, Any] = Field(default_factory=dict)


class SpecGroupExtraction(Contract):
    """Output of one generic spec-group extraction strategy run."""

    extraction_id: str = Field(min_length=1)
    drawing_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    strategy_version: str = Field(min_length=1)
    spec_code: str = ""
    materials: list[str] = Field(default_factory=list)
    groups: list[SpecGroup] = Field(default_factory=list)
    issues: list[DrawingIssue] = Field(default_factory=list)
    preview_only: bool = True
    input_digest: str | None = None
    output_digest: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
