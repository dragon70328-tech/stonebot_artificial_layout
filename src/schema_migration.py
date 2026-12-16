"""Schema compatibility checks and explicit version migrations.

This module is intentionally independent of the runtime registry.  It offers
two small building blocks for StoneBot's ontology evolution:

* :func:`compare_schemas` compares two Pydantic JSON Schemas and classifies
  compatible versus breaking changes;
* :class:`MigrationRegistry` chains explicit, deterministic payload migrations
  between schema versions.

Schema comparison is conservative: any change that could break an existing
consumer is reported as breaking unless it is a clearly compatible widening.
"""

from __future__ import annotations

import copy
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field


def _as_schema(
    value: Mapping[str, Any] | type[BaseModel] | Any,
) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return copy.deepcopy(dict(value))
    if isinstance(value, type) and issubclass(value, BaseModel):
        return value.model_json_schema()
    if hasattr(value, "model_json_schema"):
        return value.model_json_schema()
    if hasattr(value, "json_schema"):
        return value.json_schema()
    raise TypeError(
        "schema input must be a Pydantic model, TypeAdapter, or JSON Schema dict"
    )


@dataclass(frozen=True)
class SchemaChange:
    kind: str
    path: str
    message: str
    breaking: bool
    old: Any = None
    new: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "message": self.message,
            "breaking": self.breaking,
            "old": self.old,
            "new": self.new,
        }


@dataclass
class SchemaComparison:
    old_schema: dict[str, Any]
    new_schema: dict[str, Any]
    changes: list[SchemaChange]

    @property
    def compatible(self) -> bool:
        return not any(change.breaking for change in self.changes)

    @property
    def breaking_changes(self) -> list[SchemaChange]:
        return [change for change in self.changes if change.breaking]

    @property
    def compatible_changes(self) -> list[SchemaChange]:
        return [change for change in self.changes if not change.breaking]

    def as_dict(self) -> dict[str, Any]:
        return {
            "old_schema": self.old_schema.get("$id")
            or self.old_schema.get("title"),
            "new_schema": self.new_schema.get("$id")
            or self.new_schema.get("title"),
            "compatible": self.compatible,
            "changes": [change.as_dict() for change in self.changes],
        }


class IncompatibleSchemaError(ValueError):
    """Raised by :func:`assert_compatible` for a breaking schema change."""

    def __init__(self, comparison: SchemaComparison) -> None:
        self.comparison = comparison
        reasons = "; ".join(
            f"{change.path}: {change.kind}"
            for change in comparison.breaking_changes
        )
        super().__init__(f"incompatible schema change: {reasons}")


def _resolve_ref(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any] | None:
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    node: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return dict(node) if isinstance(node, Mapping) else None


def _enum_values(schema: dict[str, Any]) -> tuple[Any, ...] | None:
    if "enum" in schema and isinstance(schema["enum"], list):
        return tuple(schema["enum"])
    if "const" in schema:
        return (schema["const"],)
    return None


def _canonical_value(value: Any) -> str:
    import json

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


class _SchemaComparator:
    def __init__(self, old_root: dict[str, Any], new_root: dict[str, Any]) -> None:
        self.old_root = old_root
        self.new_root = new_root
        self.changes: list[SchemaChange] = []
        self._active: set[tuple[str, str]] = set()

    def _record(
        self,
        kind: str,
        path: str,
        message: str,
        *,
        breaking: bool,
        old: Any = None,
        new: Any = None,
    ) -> None:
        self.changes.append(
            SchemaChange(
                kind=kind,
                path=path,
                message=message,
                breaking=breaking,
                old=old,
                new=new,
            )
        )

    def _resolve(
        self,
        schema: dict[str, Any],
        root: dict[str, Any],
    ) -> dict[str, Any]:
        resolved = _resolve_ref(schema, root)
        if resolved is None:
            return schema
        # Merge non-structural sibling annotations such as description/title.
        merged = dict(resolved)
        for key, value in schema.items():
            if key in {"$ref", "description", "title"}:
                continue
            merged.setdefault(key, value)
        return merged

    def _expand_union(
        self,
        schema: dict[str, Any],
        root: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        raw_type = schema.get("type")
        if isinstance(raw_type, list) and "null" in raw_type:
            non_null_types = [item for item in raw_type if item != "null"]
            base = dict(schema)
            base["type"] = (
                non_null_types[0]
                if len(non_null_types) == 1
                else non_null_types
            )
            return base, True
        options = schema.get("anyOf") or schema.get("oneOf")
        if not isinstance(options, list):
            return schema, False
        nullable = any(
            isinstance(option, Mapping) and option.get("type") == "null"
            for option in options
        )
        non_null = [
            self._resolve(dict(option), root)
            for option in options
            if isinstance(option, Mapping) and option.get("type") != "null"
        ]
        if len(non_null) == 1:
            base = dict(non_null[0])
            # Keep local constraints (for example minLength) declared beside anyOf.
            for key in (
                "minLength",
                "maxLength",
                "pattern",
                "minimum",
                "maximum",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "minItems",
                "maxItems",
                "enum",
                "const",
                "default",
            ):
                if key in schema and key not in base:
                    base[key] = schema[key]
            return base, nullable
        return {"_union_options": non_null}, nullable

    def _type_signature(
        self,
        schema: dict[str, Any],
        root: dict[str, Any],
    ) -> tuple:
        schema, _nullable = self._expand_union(schema, root)
        if "_union_options" in schema:
            options = [
                self._type_signature(option, root)
                for option in schema["_union_options"]
            ]
            return ("union", tuple(sorted(options, key=repr)))
        if "_null_type" in schema:
            return ("null",)
        schema = self._resolve(schema, root)
        raw_type = schema.get("type")
        if isinstance(raw_type, list):
            return ("types", tuple(sorted(str(item) for item in raw_type)))
        if isinstance(raw_type, str):
            return (raw_type,)
        if "properties" in schema or "required" in schema:
            return ("object",)
        if "items" in schema:
            return ("array",)
        if "enum" in schema or "const" in schema:
            return ("enum",)
        if "$ref" in schema:
            return ("ref", str(schema["$ref"]))
        return ("any",)

    def _compare_enum(
        self,
        old: dict[str, Any],
        new: dict[str, Any],
        path: str,
    ) -> None:
        old_values = _enum_values(old)
        new_values = _enum_values(new)
        if old_values is None and new_values is None:
            return
        if old_values is None and new_values is not None:
            self._record(
                "enum_narrowed",
                path,
                "a previously unrestricted value now has an enum constraint",
                breaking=True,
                old=None,
                new=list(new_values),
            )
            return
        if old_values is not None and new_values is None:
            self._record(
                "enum_widened",
                path,
                "enum constraint was removed",
                breaking=False,
                old=list(old_values),
                new=None,
            )
            return
        old_set = {_canonical_value(value) for value in old_values}
        new_set = {_canonical_value(value) for value in new_values}
        if old_set == new_set:
            return
        if old_set < new_set:
            self._record(
                "enum_widened",
                path,
                "enum values were added",
                breaking=False,
                old=list(old_values),
                new=list(new_values),
            )
        elif new_set < old_set:
            self._record(
                "enum_narrowed",
                path,
                "enum values were removed",
                breaking=True,
                old=list(old_values),
                new=list(new_values),
            )
        else:
            self._record(
                "enum_changed",
                path,
                "enum values changed and are not a pure widening",
                breaking=True,
                old=list(old_values),
                new=list(new_values),
            )

    def _compare_constraints(
        self,
        old: dict[str, Any],
        new: dict[str, Any],
        path: str,
    ) -> None:
        lower_bounds = (
            "minimum",
            "exclusiveMinimum",
            "minLength",
            "minItems",
            "minProperties",
        )
        upper_bounds = (
            "maximum",
            "exclusiveMaximum",
            "maxLength",
            "maxItems",
            "maxProperties",
        )
        for key in lower_bounds:
            old_value = old.get(key)
            new_value = new.get(key)
            if old_value == new_value:
                continue
            if old_value is None and new_value is not None:
                self._record(
                    "constraint_tightened",
                    path,
                    f"new lower bound {key}={new_value}",
                    breaking=True,
                    old=None,
                    new=new_value,
                )
            elif old_value is not None and new_value is None:
                self._record(
                    "constraint_relaxed",
                    path,
                    f"lower bound {key} was removed",
                    breaking=False,
                    old=old_value,
                    new=None,
                )
            elif new_value > old_value:
                self._record(
                    "constraint_tightened",
                    path,
                    f"{key} increased from {old_value} to {new_value}",
                    breaking=True,
                    old=old_value,
                    new=new_value,
                )
            else:
                self._record(
                    "constraint_relaxed",
                    path,
                    f"{key} decreased from {old_value} to {new_value}",
                    breaking=False,
                    old=old_value,
                    new=new_value,
                )

        for key in upper_bounds:
            old_value = old.get(key)
            new_value = new.get(key)
            if old_value == new_value:
                continue
            if old_value is None and new_value is not None:
                self._record(
                    "constraint_tightened",
                    path,
                    f"new upper bound {key}={new_value}",
                    breaking=True,
                    old=None,
                    new=new_value,
                )
            elif old_value is not None and new_value is None:
                self._record(
                    "constraint_relaxed",
                    path,
                    f"upper bound {key} was removed",
                    breaking=False,
                    old=old_value,
                    new=None,
                )
            elif new_value < old_value:
                self._record(
                    "constraint_tightened",
                    path,
                    f"{key} decreased from {old_value} to {new_value}",
                    breaking=True,
                    old=old_value,
                    new=new_value,
                )
            else:
                self._record(
                    "constraint_relaxed",
                    path,
                    f"{key} increased from {old_value} to {new_value}",
                    breaking=False,
                    old=old_value,
                    new=new_value,
                )

        old_pattern = old.get("pattern")
        new_pattern = new.get("pattern")
        if old_pattern != new_pattern:
            if old_pattern is None and new_pattern is not None:
                self._record(
                    "constraint_tightened",
                    path,
                    "new pattern constraint",
                    breaking=True,
                    old=None,
                    new=new_pattern,
                )
            elif old_pattern is not None and new_pattern is None:
                self._record(
                    "constraint_relaxed",
                    path,
                    "pattern constraint was removed",
                    breaking=False,
                    old=old_pattern,
                    new=None,
                )
            else:
                self._record(
                    "pattern_changed",
                    path,
                    "pattern changed; treated as breaking",
                    breaking=True,
                    old=old_pattern,
                    new=new_pattern,
                )

        old_additional = old.get("additionalProperties", True)
        new_additional = new.get("additionalProperties", True)
        if old_additional != new_additional:
            if isinstance(old_additional, bool) and isinstance(new_additional, bool):
                if old_additional and not new_additional:
                    self._record(
                        "additional_properties_tightened",
                        path,
                        "additionalProperties changed from allowed to forbidden",
                        breaking=True,
                        old=old_additional,
                        new=new_additional,
                    )
                else:
                    self._record(
                        "additional_properties_relaxed",
                        path,
                        "additionalProperties relaxed",
                        breaking=False,
                        old=old_additional,
                        new=new_additional,
                    )
            elif isinstance(old_additional, bool) and isinstance(
                new_additional, Mapping
            ):
                if old_additional:
                    self._record(
                        "additional_properties_tightened",
                        path,
                        "free-form additional properties gained a schema",
                        breaking=True,
                        old=old_additional,
                        new=new_additional,
                    )
            elif isinstance(old_additional, Mapping) and isinstance(
                new_additional, bool
            ):
                if not new_additional:
                    self._record(
                        "additional_properties_tightened",
                        path,
                        "additional properties are now forbidden",
                        breaking=True,
                        old=old_additional,
                        new=new_additional,
                    )
                else:
                    self._record(
                        "additional_properties_relaxed",
                        path,
                        "additional property schema constraint was removed",
                        breaking=False,
                        old=old_additional,
                        new=new_additional,
                    )
            elif isinstance(old_additional, Mapping) and isinstance(
                new_additional, Mapping
            ):
                self._compare_node(
                    dict(old_additional),
                    dict(new_additional),
                    f"{path}.additionalProperties",
                )
            else:
                self._record(
                    "additional_properties_tightened",
                    path,
                    "additionalProperties schema shape changed",
                    breaking=True,
                    old=old_additional,
                    new=new_additional,
                )

    def _compare_node(
        self,
        old_schema: dict[str, Any],
        new_schema: dict[str, Any],
        path: str,
    ) -> None:
        old_ref = old_schema.get("$ref")
        new_ref = new_schema.get("$ref")
        guard = (str(old_ref or id(old_schema)), str(new_ref or id(new_schema)))
        if guard in self._active:
            return
        self._active.add(guard)
        try:
            old_base, old_nullable = self._expand_union(old_schema, self.old_root)
            new_base, new_nullable = self._expand_union(new_schema, self.new_root)
            if old_nullable != new_nullable:
                self._record(
                    "nullability_changed",
                    path,
                    (
                        "field became non-nullable"
                        if old_nullable and not new_nullable
                        else "field became nullable"
                    ),
                    breaking=bool(old_nullable and not new_nullable),
                    old=old_nullable,
                    new=new_nullable,
                )

            old_type = self._type_signature(old_base, self.old_root)
            new_type = self._type_signature(new_base, self.new_root)
            if old_type != new_type:
                self._record(
                    "field_type_changed",
                    path,
                    f"type changed from {old_type} to {new_type}",
                    breaking=True,
                    old=list(old_type),
                    new=list(new_type),
                )
                return

            old_resolved = self._resolve(old_base, self.old_root)
            new_resolved = self._resolve(new_base, self.new_root)
            self._compare_enum(old_resolved, new_resolved, path)
            self._compare_constraints(old_resolved, new_resolved, path)

            if old_type == ("object",) or (
                "properties" in old_resolved and "properties" in new_resolved
            ):
                old_properties = old_resolved.get("properties") or {}
                new_properties = new_resolved.get("properties") or {}
                old_required = set(old_resolved.get("required") or [])
                new_required = set(new_resolved.get("required") or [])

                for name in sorted(set(old_properties) - set(new_properties)):
                    self._record(
                        "field_removed",
                        f"{path}.{name}",
                        f"field {name!r} was removed",
                        breaking=True,
                    )
                for name in sorted(set(new_properties) - set(old_properties)):
                    is_required = name in new_required
                    self._record(
                        "field_added_required"
                        if is_required
                        else "field_added_optional",
                        f"{path}.{name}",
                        (
                            f"new required field {name!r}"
                            if is_required
                            else f"new optional field {name!r}"
                        ),
                        breaking=is_required,
                    )
                for name in sorted(set(old_properties) & set(new_properties)):
                    if name not in old_required and name in new_required:
                        self._record(
                            "field_became_required",
                            f"{path}.{name}",
                            f"field {name!r} became required",
                            breaking=True,
                        )
                    elif name in old_required and name not in new_required:
                        self._record(
                            "field_became_optional",
                            f"{path}.{name}",
                            f"field {name!r} became optional",
                            breaking=False,
                        )
                    self._compare_node(
                        dict(old_properties[name]),
                        dict(new_properties[name]),
                        f"{path}.{name}",
                    )

            if old_type == ("array",):
                old_items = old_resolved.get("items")
                new_items = new_resolved.get("items")
                if isinstance(old_items, Mapping) and isinstance(new_items, Mapping):
                    self._compare_node(
                        dict(old_items),
                        dict(new_items),
                        f"{path}[]",
                    )
        finally:
            self._active.discard(guard)


def compare_schemas(
    old: Mapping[str, Any] | type[BaseModel] | Any,
    new: Mapping[str, Any] | type[BaseModel] | Any,
) -> SchemaComparison:
    """Compare two schemas and return a structured compatibility report."""
    old_schema = _as_schema(old)
    new_schema = _as_schema(new)
    comparator = _SchemaComparator(old_schema, new_schema)
    comparator._compare_node(old_schema, new_schema, "$")
    return SchemaComparison(
        old_schema=old_schema,
        new_schema=new_schema,
        changes=comparator.changes,
    )


def assert_compatible(
    old: Mapping[str, Any] | type[BaseModel] | Any,
    new: Mapping[str, Any] | type[BaseModel] | Any,
) -> SchemaComparison:
    comparison = compare_schemas(old, new)
    if not comparison.compatible:
        raise IncompatibleSchemaError(comparison)
    return comparison


def version_tuple(value: str) -> tuple[int, ...]:
    raw = str(value).strip()
    if raw.lower().startswith("v"):
        raw = raw[1:]
    parts = raw.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        raise ValueError(f"invalid schema version: {value!r}")
    numbers = [int(part) for part in parts]
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


MigrationFunc = Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class MigrationStep:
    from_version: str
    to_version: str
    migrate: MigrationFunc
    description: str = ""


class MigrationNotFoundError(LookupError):
    """Raised when no registered migration chain reaches the target version."""


class MigrationRegistry:
    """Deterministic, explicitly registered schema migration paths."""

    def __init__(self) -> None:
        self._steps: dict[tuple[tuple[int, ...], tuple[int, ...]], MigrationStep] = {}

    def register(self, step: MigrationStep) -> MigrationStep:
        source = version_tuple(step.from_version)
        target = version_tuple(step.to_version)
        if source == target:
            raise ValueError("migration source and target versions must differ")
        key = (source, target)
        if key in self._steps:
            raise ValueError(
                f"duplicate migration: {step.from_version} -> {step.to_version}"
            )
        self._steps[key] = step
        return step

    def steps(self) -> list[MigrationStep]:
        return sorted(
            self._steps.values(),
            key=lambda step: (
                version_tuple(step.from_version),
                version_tuple(step.to_version),
            ),
        )

    def find_path(
        self,
        from_version: str,
        to_version: str,
    ) -> list[MigrationStep]:
        start = version_tuple(from_version)
        goal = version_tuple(to_version)
        if start == goal:
            return []
        queue: deque[tuple[tuple[int, ...], list[MigrationStep]]] = deque(
            [(start, [])]
        )
        visited = {start}
        while queue:
            current, path = queue.popleft()
            neighbors = sorted(
                (
                    step
                    for (source, _target), step in self._steps.items()
                    if source == current
                ),
                key=lambda step: version_tuple(step.to_version),
            )
            for step in neighbors:
                target = version_tuple(step.to_version)
                next_path = [*path, step]
                if target == goal:
                    return next_path
                if target not in visited:
                    visited.add(target)
                    queue.append((target, next_path))
        raise MigrationNotFoundError(
            f"no migration path from {from_version} to {to_version}"
        )

    def migrate(
        self,
        data: Mapping[str, Any],
        *,
        from_version: str,
        to_version: str,
    ) -> dict[str, Any]:
        payload = dict(data)
        current_version = payload.get("schema_version")
        if current_version is not None:
            if version_tuple(str(current_version)) != version_tuple(from_version):
                raise ValueError(
                    "payload schema_version does not match from_version: "
                    f"{current_version!r} != {from_version!r}"
                )
        for step in self.find_path(from_version, to_version):
            migrated = step.migrate(payload)
            if not isinstance(migrated, Mapping):
                raise TypeError(
                    f"migration {step.from_version}->{step.to_version} "
                    "must return a mapping"
                )
            payload = dict(migrated)
            payload["schema_version"] = step.to_version
        return payload


# ---------------------------------------------------------------------------
# Concrete v0.1.0 -> v0.2.0 example
# ---------------------------------------------------------------------------


class SpecGroupSummaryV01(BaseModel):
    """Legacy summary shape (v0.1.0)."""

    schema_version: str = "0.1.0"
    group_id: str
    material: str
    panel_count: int = Field(ge=0)


class SpecGroupSummaryV011(BaseModel):
    """Compatible addition of optional source_strategy (v0.1.1)."""

    schema_version: str = "0.1.1"
    group_id: str
    material: str
    panel_count: int = Field(ge=0)
    source_strategy: str | None = None


class SpecGroupSummaryV02(BaseModel):
    """Breaking rename plus optional container provenance (v0.2.0)."""

    schema_version: str = "0.2.0"
    group_id: str
    material_code: str | None = None
    panel_count: int = Field(ge=0)
    source_strategy: str | None = None
    container_handle: str | None = None


def migrate_spec_group_summary_0_1_0_to_0_1_1(
    data: Mapping[str, Any],
) -> dict[str, Any]:
    payload = dict(data)
    payload.setdefault("source_strategy", None)
    return payload


def migrate_spec_group_summary_0_1_1_to_0_2_0(
    data: Mapping[str, Any],
) -> dict[str, Any]:
    payload = dict(data)
    if "material" in payload:
        payload.setdefault("material_code", payload["material"])
        payload.pop("material", None)
    payload.setdefault("source_strategy", None)
    payload.setdefault("container_handle", None)
    return payload


def build_example_migration_registry() -> MigrationRegistry:
    registry = MigrationRegistry()
    registry.register(
        MigrationStep(
            from_version="0.1.0",
            to_version="0.1.1",
            migrate=migrate_spec_group_summary_0_1_0_to_0_1_1,
            description="add optional source_strategy",
        )
    )
    registry.register(
        MigrationStep(
            from_version="0.1.1",
            to_version="0.2.0",
            migrate=migrate_spec_group_summary_0_1_1_to_0_2_0,
            description="rename material to material_code; add optional container_handle",
        )
    )
    return registry
