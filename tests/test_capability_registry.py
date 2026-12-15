"""Capability catalog, negotiation and structured failure tests."""

from __future__ import annotations

import pytest

from src.capability_registry import (
    DEFAULT_CAPABILITY_REGISTRY,
    CapabilityRegistry,
)
from src.ontology_contracts import (
    CapabilityDescriptor,
    CapabilityGap,
    FailureCode,
)
from src.ontology_registry import DEFAULT_ONTOLOGY_REGISTRY


def test_default_capability_registry_declares_baseline_core_paths():
    items = DEFAULT_CAPABILITY_REGISTRY.list_capabilities(kind="core")
    ids = {item.capability_id for item in items}

    assert {
        "core.drawing_audit",
        "core.nesting.bridge",
        "core.nesting.waterjet",
    } <= ids
    assert all(item.deterministic for item in items)
    assert all(item.requires_human_confirmation for item in items)


def test_capability_negotiation_matches_input_and_output_schemas():
    matches = DEFAULT_CAPABILITY_REGISTRY.negotiate(
        kind="core",
        input_schema="stonebot://schemas/NestingRequest",
        output_schema="stonebot://schemas/NestingRevision",
    )

    assert {match.descriptor.capability_id for match in matches} == {
        "core.nesting.bridge",
        "core.nesting.waterjet",
    }
    selected = DEFAULT_CAPABILITY_REGISTRY.require(
        kind="core",
        input_schema="stonebot://schemas/NestingRequest",
        output_schema="stonebot://schemas/NestingRevision",
    )
    assert selected.descriptor.capability_id.startswith("core.nesting.")


def test_capability_registry_rejects_unknown_schema_and_duplicate_version():
    registry = CapabilityRegistry()
    invalid = CapabilityDescriptor(
        capability_id="strategy.unknown",
        version="0.1.0",
        kind="strategy",
        input_schemas=["stonebot://schemas/NotReal"],
        output_schemas=["stonebot://schemas/SpecGroupExtraction"],
    )
    with pytest.raises(ValueError, match="unknown schemas"):
        registry.register(invalid)

    valid = CapabilityDescriptor(
        capability_id="strategy.contained_spec_groups",
        version="0.1.0",
        kind="strategy",
        input_schemas=["stonebot://schemas/DrawingRevision"],
        output_schemas=["stonebot://schemas/SpecGroupExtraction"],
    )
    registry.register(valid)
    with pytest.raises(ValueError, match="duplicate capability version"):
        registry.register(valid)


def test_capability_registry_reports_missing_capability_structurally():
    with pytest.raises(LookupError) as exc_info:
        DEFAULT_CAPABILITY_REGISTRY.require(
            kind="adapter",
            input_schema="stonebot://schemas/DrawingRevision",
            output_schema="stonebot://schemas/SpecGroupExtraction",
        )

    payload = exc_info.value.args[0]
    assert payload["error_code"] == "capability_not_available"
    assert payload["kind"] == "adapter"
    assert payload["output_schema"] == (
        "stonebot://schemas/SpecGroupExtraction"
    )


def test_contained_spec_groups_capability_is_negotiable():
    match = DEFAULT_CAPABILITY_REGISTRY.require(
        kind="strategy",
        input_schema="stonebot://schemas/DrawingRevision",
        output_schema="stonebot://schemas/SpecGroupExtraction",
    )

    assert match.descriptor.capability_id == "strategy.contained_spec_groups"
    assert match.descriptor.deterministic is True
    assert match.descriptor.requires_human_confirmation is True


def test_capability_gap_is_a_structured_failure_record():
    gap = CapabilityGap(
        gap_id="gap-1",
        job_id="job-1",
        drawing_id="drawing-1",
        failure_code=FailureCode.AMBIGUOUS_PROFILE,
        message="multiple profiles match the drawing structure",
        capability_kind="profile",
        input_digest="digest-1",
        next_actions=["select_profile", "reexport_with_evidence"],
    )

    assert gap.failure_code == FailureCode.AMBIGUOUS_PROFILE
    assert CapabilityGap.from_json(gap.to_json()) == gap
    assert "CapabilityGap" in DEFAULT_ONTOLOGY_REGISTRY.entity_names()
    assert DEFAULT_ONTOLOGY_REGISTRY.is_allowed_relation(
        "Job", "produces", "CapabilityGap"
    )
