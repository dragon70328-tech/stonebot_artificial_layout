"""Tests for schema compatibility classification and version migrations."""

from __future__ import annotations

import pytest

from src.schema_migration import (
    IncompatibleSchemaError,
    MigrationNotFoundError,
    MigrationRegistry,
    MigrationStep,
    SpecGroupSummaryV01,
    SpecGroupSummaryV011,
    SpecGroupSummaryV02,
    assert_compatible,
    build_example_migration_registry,
    compare_schemas,
    migrate_spec_group_summary_0_1_0_to_0_1_1,
    version_tuple,
)


def test_adding_optional_field_is_compatible():
    comparison = compare_schemas(
        SpecGroupSummaryV01,
        SpecGroupSummaryV011,
    )

    assert comparison.compatible is True
    assert [change.kind for change in comparison.changes] == [
        "field_added_optional"
    ]
    assert comparison.changes[0].path == "$.source_strategy"
    guarded = assert_compatible(
        SpecGroupSummaryV01,
        SpecGroupSummaryV011,
    )
    assert guarded.compatible is True


def test_renaming_a_field_is_breaking():
    comparison = compare_schemas(
        SpecGroupSummaryV01,
        SpecGroupSummaryV02,
    )

    assert comparison.compatible is False
    breaking = {(change.path, change.kind) for change in comparison.breaking_changes}
    assert ("$.material", "field_removed") in breaking
    # material_code, source_strategy and container_handle are optional additions.
    assert {
        change.path
        for change in comparison.compatible_changes
        if change.kind == "field_added_optional"
    } == {
        "$.material_code",
        "$.source_strategy",
        "$.container_handle",
    }
    with pytest.raises(IncompatibleSchemaError):
        assert_compatible(SpecGroupSummaryV01, SpecGroupSummaryV02)


def test_identical_schema_has_no_changes():
    comparison = compare_schemas(
        SpecGroupSummaryV01.model_json_schema(),
        SpecGroupSummaryV01.model_json_schema(),
    )

    assert comparison.compatible is True
    assert comparison.changes == []


def test_required_field_changes_are_classified():
    old = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer"},
        },
        "required": ["a"],
    }
    new_required_added = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer"},
            "c": {"type": "boolean"},
        },
        "required": ["a", "c"],
    }
    new_becomes_required = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer"},
        },
        "required": ["a", "b"],
    }
    new_relaxed = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer"},
        },
        "required": [],
    }

    required_added = compare_schemas(old, new_required_added)
    assert {
        (change.kind, change.breaking)
        for change in required_added.changes
    } >= {("field_added_required", True)}
    assert required_added.compatible is False

    became_required = compare_schemas(old, new_becomes_required)
    assert any(
        change.kind == "field_became_required" and change.breaking
        for change in became_required.changes
    )
    assert became_required.compatible is False

    relaxed = compare_schemas(old, new_relaxed)
    assert any(
        change.kind == "field_became_optional" and not change.breaking
        for change in relaxed.changes
    )
    assert relaxed.compatible is True


def test_type_removal_and_nullability_changes():
    old = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "optional": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
            },
        },
        "required": ["value", "optional"],
    }
    type_changed = {
        "type": "object",
        "properties": {
            "value": {"type": "integer"},
            "optional": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
            },
        },
        "required": ["value", "optional"],
    }
    required_now = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "optional": {"type": "string"},
        },
        "required": ["value", "optional"],
    }

    changed = compare_schemas(old, type_changed)
    assert any(
        change.kind == "field_type_changed" and change.breaking
        for change in changed.changes
    )
    assert changed.compatible is False

    narrowed = compare_schemas(old, required_now)
    assert any(
        change.kind == "nullability_changed" and change.breaking
        for change in narrowed.changes
    )
    assert narrowed.compatible is False


def test_enum_widening_is_compatible_and_narrowing_is_breaking():
    old = {
        "type": "object",
        "properties": {"kind": {"type": "string", "enum": ["a", "b"]}},
    }
    widened = {
        "type": "object",
        "properties": {"kind": {"type": "string", "enum": ["a", "b", "c"]}},
    }
    narrowed = {
        "type": "object",
        "properties": {"kind": {"type": "string", "enum": ["a"]}},
    }

    assert compare_schemas(old, widened).compatible is True
    narrowed_comparison = compare_schemas(old, narrowed)
    assert any(
        change.kind == "enum_narrowed" and change.breaking
        for change in narrowed_comparison.changes
    )
    assert narrowed_comparison.compatible is False


def test_constraints_tightened_or_relaxed():
    old = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "minimum": 0, "maximum": 10},
            "name": {"type": "string", "minLength": 1},
        },
    }
    tightened = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "minimum": 1, "maximum": 9},
            "name": {"type": "string", "minLength": 2},
        },
    }
    relaxed = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "minimum": -1, "maximum": 20},
            "name": {"type": "string"},
        },
    }

    tight = compare_schemas(old, tightened)
    assert tight.compatible is False
    assert sum(
        change.kind == "constraint_tightened"
        for change in tight.changes
    ) == 3

    loose = compare_schemas(old, relaxed)
    assert loose.compatible is True
    assert any(
        change.kind == "constraint_relaxed"
        for change in loose.changes
    )


def test_nested_ref_changes_are_detected():
    old = {
        "type": "object",
        "$defs": {
            "Child": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            }
        },
        "properties": {"child": {"$ref": "#/$defs/Child"}},
        "required": ["child"],
    }
    new = {
        "type": "object",
        "$defs": {
            "Child": {
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "extra": {"type": "boolean"},
                },
                "required": ["value", "extra"],
            }
        },
        "properties": {"child": {"$ref": "#/$defs/Child"}},
        "required": ["child"],
    }

    comparison = compare_schemas(old, new)
    assert comparison.compatible is False
    assert any(
        change.kind == "field_added_required"
        and change.path == "$.child.extra"
        for change in comparison.changes
    )


def test_additional_properties_schema_changes_are_compared():
    old = {
        "type": "object",
        "additionalProperties": {"type": "string"},
    }
    tightened = {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }
    relaxed = {
        "type": "object",
        "additionalProperties": True,
    }

    assert compare_schemas(old, tightened).compatible is False
    assert compare_schemas(old, relaxed).compatible is True


def test_type_list_nullability_is_detected():
    old = {
        "type": "object",
        "properties": {
            "value": {"type": ["string", "null"]},
        },
    }
    new = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
        },
    }

    comparison = compare_schemas(old, new)
    assert any(
        change.kind == "nullability_changed" and change.breaking
        for change in comparison.changes
    )
    assert comparison.compatible is False


def test_chained_v01_to_v02_migration_is_deterministic():
    registry = build_example_migration_registry()
    legacy = {
        "schema_version": "0.1.0",
        "group_id": "g-1",
        "material": "ST-1",
        "panel_count": 2,
    }

    path = registry.find_path("0.1.0", "0.2.0")
    assert [(step.from_version, step.to_version) for step in path] == [
        ("0.1.0", "0.1.1"),
        ("0.1.1", "0.2.0"),
    ]

    migrated = registry.migrate(
        legacy,
        from_version="0.1.0",
        to_version="0.2.0",
    )
    model = SpecGroupSummaryV02.model_validate(migrated)
    assert model.schema_version == "0.2.0"
    assert model.material_code == "ST-1"
    assert model.source_strategy is None
    assert model.container_handle is None
    assert "material" not in migrated

    # Migration is deterministic and does not mutate the caller's payload.
    assert legacy["material"] == "ST-1"
    assert registry.migrate(
        legacy,
        from_version="0.1.0",
        to_version="0.2.0",
    ) == migrated


def test_migration_registry_rejects_invalid_paths_and_versions():
    registry = build_example_migration_registry()

    with pytest.raises(MigrationNotFoundError):
        registry.find_path("0.1.0", "9.0.0")
    with pytest.raises(ValueError, match="does not match"):
        registry.migrate(
            {"schema_version": "0.2.0", "group_id": "g"},
            from_version="0.1.0",
            to_version="0.2.0",
        )

    duplicate = MigrationRegistry()
    step = MigrationStep(
        "0.1.0",
        "0.1.1",
        migrate_spec_group_summary_0_1_0_to_0_1_1,
    )
    duplicate.register(step)
    with pytest.raises(ValueError, match="duplicate migration"):
        duplicate.register(step)
    with pytest.raises(ValueError, match="must differ"):
        duplicate.register(
            MigrationStep(
                "0.1.0",
                "0.1.0",
                migrate_spec_group_summary_0_1_0_to_0_1_1,
            )
        )
    with pytest.raises(ValueError, match="invalid schema version"):
        version_tuple("not-a-version")
    assert version_tuple("v0.1") == (0, 1, 0)
    assert version_tuple("0.1.0") == (0, 1, 0)
