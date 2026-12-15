"""Contract and registry tests for the minimal StoneBot domain ontology."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.contracts import ActorKind
from src.ontology_contracts import (
    ArtifactRecord,
    CapabilityDescriptor,
    Decision,
    EvidenceRecord,
    Job,
    Project,
)
from src.ontology_registry import (
    DEFAULT_ONTOLOGY_REGISTRY,
    SchemaRegistry,
)
from src.spec_group_contracts import (
    SpecGroup,
    SpecGroupExtraction,
    SpecGroupMember,
)
from src.workflow_session import WorkflowStage


def test_default_registry_covers_core_entities_and_relations():
    summary = DEFAULT_ONTOLOGY_REGISTRY.summary()

    assert summary["entity_count"] >= 30
    assert summary["relation_count"] >= 25
    assert {
        "Project",
        "Job",
        "DrawingSource",
        "DrawingRevision",
        "RecognizedDrawing",
        "DrawingIssue",
        "ConfirmedDrawing",
        "SpecGroup",
        "SheetSpec",
        "ProcessPolicy",
        "NestingRequest",
        "NestingRevision",
        "ArtifactRecord",
        "Decision",
        "CapabilityDescriptor",
    } <= set(DEFAULT_ONTOLOGY_REGISTRY.entity_names())

    assert DEFAULT_ONTOLOGY_REGISTRY.is_allowed_relation(
        "Project", "contains", "Job"
    )
    assert DEFAULT_ONTOLOGY_REGISTRY.is_allowed_relation(
        "ConfirmedDrawing", "consumed_by", "NestingRequest"
    )
    assert not DEFAULT_ONTOLOGY_REGISTRY.is_allowed_relation(
        "Project", "contains", "NestingRevision"
    )


def test_relation_registration_rejects_unknown_endpoints():
    registry = SchemaRegistry()
    registry.register_entity(Project, category="identity")

    with pytest.raises(ValueError, match="unknown relation target"):
        registry.register_relation("Project", "contains", "Job")

    registry.register_entity(Job, category="identity")
    relation = registry.register_relation(
        "Project",
        "contains",
        "Job",
        cardinality="many",
        required=True,
    )
    assert relation.source == "Project"
    assert registry.describe_relation("Project", "contains", "Job").required
    with pytest.raises(KeyError):
        registry.describe_relation("Project", "contains", "NestingRevision")


def test_default_registry_exports_json_schemas_with_versions():
    schemas = DEFAULT_ONTOLOGY_REGISTRY.export_json_schemas()

    assert "stonebot://schemas/ConfirmedDrawing" in schemas
    assert "stonebot://schemas/SpecGroup" in schemas
    assert "stonebot://schemas/CapabilityDescriptor" in schemas
    for descriptor in DEFAULT_ONTOLOGY_REGISTRY.entities.values():
        schema = schemas[descriptor.schema_id]
        assert schema["$id"] == (
            f"{descriptor.schema_id}/{descriptor.schema_version}"
        )
        assert schema["x-stonebot-schema-version"] == descriptor.schema_version
        assert "properties" in schema


def test_new_ontology_contracts_round_trip_and_have_stable_digests():
    project = Project(project_id="p-1", name="Demo", tenant_id="tenant-a")
    job = Job(
        job_id="j-1",
        project_id="p-1",
        tenant_id="tenant-a",
        stage=WorkflowStage.AUDITED,
    )
    artifact = ArtifactRecord(
        artifact_id="nesting:nested_dxf:abc",
        project_id="p-1",
        job_id="j-1",
        stage="nesting",
        stage_version="r1",
        artifact_type="nested_dxf",
        content_digest="abc123",
        producer="nesting.bridge",
        producer_version="bridge-2026-11-26.1",
    )
    decision = Decision(
        decision_id="d-1",
        project_id="p-1",
        job_id="j-1",
        gate="numbering_confirmed",
        decision="approve",
        actor_kind=ActorKind.USER,
        artifact_ids=[artifact.artifact_id],
    )

    assert project.schema_version == "0.1.0"
    assert job.stage == WorkflowStage.AUDITED
    assert callable(artifact.digest)
    assert Project.from_json(project.to_json()).digest() == project.digest()
    assert Job.from_json(job.to_json()) == job
    assert ArtifactRecord.from_json(artifact.to_json()) == artifact
    assert Decision.from_json(decision.to_json()) == decision

    with pytest.raises(ValidationError):
        Job(job_id="j-2", project_id="p-1", stage="not_a_stage")


def test_spec_group_contract_is_generic_and_round_trips():
    member = SpecGroupMember(
        member_id="m-1",
        entity_handle="A1",
        entity_type="LWPOLYLINE",
        role="panel",
        geometry_wkt="POLYGON ((0 0, 10 0, 10 10, 0 10, 0 0))",
    )
    evidence = EvidenceRecord(
        evidence_id="ev-1",
        kind="container_membership",
        entity_handles=["A1", "A0"],
        description="member is contained by parent container",
    )
    group = SpecGroup(
        group_id="sg-1",
        drawing_id="drawing-1",
        revision_id="revision-1",
        spec_code="LH+BUH",
        material_code="ST-1",
        container_handle="A0",
        bounds=[0.0, 0.0, 10.0, 10.0],
        members=[member],
        evidence=[evidence],
    )
    extraction = SpecGroupExtraction(
        extraction_id="ext-1",
        drawing_id="drawing-1",
        revision_id="revision-1",
        strategy_id="contained_spec_groups",
        strategy_version="0.1.0",
        spec_code="LH+BUH",
        materials=["ST-1"],
        groups=[group],
        preview_only=True,
    )

    assert SpecGroup.from_json(group.to_json()) == group
    restored = SpecGroupExtraction.from_json(extraction.to_json())
    assert restored == extraction
    assert restored.groups[0].members[0].role == "panel"


def test_capability_descriptor_captures_release_contract():
    capability = CapabilityDescriptor(
        capability_id="strategy.contained_spec_groups",
        version="0.1.0",
        kind="strategy",
        description="Group panel members by contained specification record",
        input_schemas=["stonebot://schemas/DrawingRevision"],
        output_schemas=["stonebot://schemas/SpecGroupExtraction"],
        supported_error_codes=["ambiguous_profile", "unsupported_drawing_family"],
        deterministic=True,
        requires_human_confirmation=True,
    )

    assert capability.kind == "strategy"
    assert capability.requires_human_confirmation is True
    assert (
        CapabilityDescriptor.from_json(capability.to_json()) == capability
    )
