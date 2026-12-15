"""Versioned capability catalog and negotiation over ontology schemas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.ontology_contracts import CapabilityDescriptor
from src.ontology_registry import (
    DEFAULT_ONTOLOGY_REGISTRY,
    SchemaRegistry,
)


@dataclass(frozen=True)
class CapabilityMatch:
    descriptor: CapabilityDescriptor

    def as_dict(self) -> dict[str, Any]:
        return self.descriptor.model_dump(mode="json")


class CapabilityRegistry:
    """In-memory registry for declared, versioned capabilities.

    The registry only admits descriptors whose declared input/output schemas
    exist in the ontology registry.  It does not execute code.
    """

    def __init__(
        self,
        ontology_registry: SchemaRegistry | None = None,
    ) -> None:
        self.ontology_registry = ontology_registry or DEFAULT_ONTOLOGY_REGISTRY
        self._items: dict[tuple[str, str], CapabilityDescriptor] = {}

    def register(self, descriptor: CapabilityDescriptor) -> CapabilityDescriptor:
        self.ontology_registry.entity(
            "CapabilityDescriptor"
        )
        known_schemas = set(self.ontology_registry.schema_ids())
        unknown = sorted(
            schema_id
            for schema_id in (
                list(descriptor.input_schemas)
                + list(descriptor.output_schemas)
            )
            if schema_id not in known_schemas
        )
        if unknown:
            raise ValueError(
                f"capability {descriptor.capability_id} references "
                f"unknown schemas: {unknown}"
            )
        key = (descriptor.capability_id, descriptor.version)
        if key in self._items:
            raise ValueError(
                f"duplicate capability version: "
                f"{descriptor.capability_id}@{descriptor.version}"
            )
        self._items[key] = descriptor
        return descriptor

    def get(
        self,
        capability_id: str,
        *,
        version: str | None = None,
    ) -> CapabilityDescriptor:
        if version is not None:
            try:
                return self._items[(capability_id, version)]
            except KeyError as exc:
                raise KeyError(
                    f"unknown capability version: {capability_id}@{version}"
                ) from exc
        candidates = [
            descriptor
            for (item_id, _item_version), descriptor in self._items.items()
            if item_id == capability_id
        ]
        if not candidates:
            raise KeyError(f"unknown capability: {capability_id}")
        return sorted(candidates, key=lambda item: item.version)[-1]

    def list_capabilities(
        self,
        *,
        kind: str | None = None,
    ) -> list[CapabilityDescriptor]:
        items = list(self._items.values())
        if kind is not None:
            items = [item for item in items if item.kind == kind]
        return sorted(
            items,
            key=lambda item: (item.capability_id, item.version),
        )

    def negotiate(
        self,
        *,
        kind: str,
        input_schema: str,
        output_schema: str | None = None,
    ) -> list[CapabilityMatch]:
        matches = []
        for descriptor in self.list_capabilities(kind=kind):
            if input_schema not in descriptor.input_schemas:
                continue
            if (
                output_schema is not None
                and output_schema not in descriptor.output_schemas
            ):
                continue
            matches.append(CapabilityMatch(descriptor))
        return matches

    def require(
        self,
        *,
        kind: str,
        input_schema: str,
        output_schema: str | None = None,
    ) -> CapabilityMatch:
        matches = self.negotiate(
            kind=kind,
            input_schema=input_schema,
            output_schema=output_schema,
        )
        if not matches:
            available = [
                f"{item.capability_id}@{item.version}"
                for item in self.list_capabilities(kind=kind)
            ]
            raise LookupError(
                {
                    "error_code": "capability_not_available",
                    "kind": kind,
                    "input_schema": input_schema,
                    "output_schema": output_schema,
                    "available": available,
                }
            )
        return matches[-1]

    def export(self) -> list[dict[str, Any]]:
        return [
            item.model_dump(mode="json")
            for item in sorted(
                self._items.values(),
                key=lambda descriptor: (
                    descriptor.capability_id,
                    descriptor.version,
                ),
            )
        ]


def build_default_capability_registry(
    ontology_registry: SchemaRegistry | None = None,
) -> CapabilityRegistry:
    """Build the baseline capability catalog for implemented Core paths."""
    registry = CapabilityRegistry(ontology_registry)
    schema = "stonebot://schemas/"
    registry.register(
        CapabilityDescriptor(
            capability_id="core.drawing_audit",
            version="0.1.0",
            kind="core",
            description="Deterministic DXF drawing audit and issue detection.",
            input_schemas=[f"{schema}DrawingRevision"],
            output_schemas=[f"{schema}DrawingIssue"],
            supported_error_codes=[
                "invalid_geometry",
                "ambiguous_profile",
            ],
            deterministic=True,
            requires_human_confirmation=True,
        )
    )
    registry.register(
        CapabilityDescriptor(
            capability_id="core.nesting.bridge",
            version="0.1.0",
            kind="core",
            description="Bridge-saw nesting from a confirmed drawing snapshot.",
            input_schemas=[f"{schema}NestingRequest"],
            output_schemas=[f"{schema}NestingRevision"],
            supported_error_codes=[
                "invalid_geometry",
                "capability_not_available",
            ],
            deterministic=True,
            requires_human_confirmation=True,
        )
    )
    registry.register(
        CapabilityDescriptor(
            capability_id="core.nesting.waterjet",
            version="0.1.0",
            kind="core",
            description="Waterjet/laser nesting from a confirmed drawing snapshot.",
            input_schemas=[f"{schema}NestingRequest"],
            output_schemas=[f"{schema}NestingRevision"],
            supported_error_codes=[
                "invalid_geometry",
                "capability_not_available",
            ],
            deterministic=True,
            requires_human_confirmation=True,
        )
    )
    registry.register(
        CapabilityDescriptor(
            capability_id="strategy.contained_spec_groups",
            version="0.1.0",
            kind="strategy",
            description=(
                "Extract specification groups contained in parent geometry "
                "using spec-code labels and adjacent material labels."
            ),
            input_schemas=[f"{schema}DrawingRevision"],
            output_schemas=[f"{schema}SpecGroupExtraction"],
            supported_error_codes=[
                "ambiguous_profile",
                "unsupported_drawing_family",
                "material_label_missing",
                "unexpected_group_geometry_count",
            ],
            deterministic=True,
            requires_human_confirmation=True,
        )
    )
    return registry


DEFAULT_CAPABILITY_REGISTRY = build_default_capability_registry()
