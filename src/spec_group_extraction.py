"""Generic ``contained_spec_groups`` extraction over a DXF drawing.

The strategy is deliberately project-agnostic.  Callers provide the spec code
and material codes; project rules stay in profile/configuration or thin CLI
wrappers.  The RIVA detail-drawing behavior is one parameterization of this
generic operator.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import ezdxf
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree

from src.contracts import DrawingIssue
from src.ontology_contracts import EvidenceRecord
from src.spec_group_contracts import (
    SpecGroup,
    SpecGroupExtraction,
    SpecGroupMember,
)

STRATEGY_ID = "contained_spec_groups"
STRATEGY_VERSION = "0.1.0"


@dataclass(frozen=True)
class ContainedSpecGroupConfig:
    """Parameters for one contained-spec-group extraction run."""

    spec_code: str
    materials: tuple[str, ...] = ()
    material_prefix: str = "材料："
    material_y_tolerance: float = 2.0
    material_max_dx: float = 2500.0
    geometry_max_area: float = 5_000_000.0
    min_geometry_per_group: int = 1
    max_geometry_per_group: int | None = None
    exclude_layers: tuple[str, ...] = ()


@dataclass
class _PolyEntry:
    entity: Any
    handle: str
    polygon: Polygon
    area: float
    bounds: tuple[float, float, float, float]


@dataclass
class _LabelEntry:
    entity: Any
    handle: str
    text: str
    point: Point


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text_value(entity) -> str:
    if entity.dxftype() == "TEXT":
        return str(entity.dxf.text or "")
    return str(entity.plain_text())


def _text_point(entity) -> Point:
    insert = entity.dxf.insert
    return Point(float(insert.x), float(insert.y))


def _polyline_entries(
    doc,
    *,
    exclude_layers: set[str],
) -> list[_PolyEntry]:
    entries: list[_PolyEntry] = []
    for entity in doc.modelspace():
        if entity.dxftype() != "LWPOLYLINE":
            continue
        layer = str(getattr(entity.dxf, "layer", "0") or "0")
        if layer in exclude_layers:
            continue
        points = [
            (float(x), float(y))
            for x, y, *_ in entity.get_points()
        ]
        if len(points) < 3:
            continue
        if points[0] != points[-1]:
            points.append(points[0])
        polygon = Polygon(points)
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        if polygon.is_empty or polygon.geom_type != "Polygon":
            continue
        if polygon.area <= 0.0:
            continue
        entries.append(
            _PolyEntry(
                entity=entity,
                handle=str(entity.dxf.handle),
                polygon=polygon,
                area=float(polygon.area),
                bounds=tuple(float(value) for value in polygon.bounds),
            )
        )
    return entries


def _material_prefixes(
    config: ContainedSpecGroupConfig,
) -> tuple[str, ...]:
    prefixes = {config.material_prefix}
    if "：" in config.material_prefix:
        prefixes.add(config.material_prefix.replace("：", ":"))
    return tuple(sorted(prefixes, key=len, reverse=True))


def _material_code_from_text(
    text: str,
    prefixes: tuple[str, ...],
) -> str | None:
    stripped = text.strip()
    for prefix in prefixes:
        if stripped.startswith(prefix):
            code = stripped[len(prefix):].strip()
            if code:
                return code
    return None


def _issue(
    issues: list[DrawingIssue],
    issue_type: str,
    message: str,
    *,
    entity_handle: str | None = None,
) -> None:
    issues.append(
        DrawingIssue(
            issue_id=f"extraction-issue-{len(issues) + 1}",
            issue_type=issue_type,
            entity_handle=entity_handle,
            message=message,
        )
    )


def _round_coords(coords, origin: tuple[float, float]) -> tuple:
    ox, oy = origin
    return tuple(
        (round(float(x) - ox, 3), round(float(y) - oy, 3))
        for x, y, *_ in coords
    )


def _relative_wkt(polygon: Polygon, origin: tuple[float, float]) -> str:
    rings = [polygon.exterior] + list(polygon.interiors)
    normalized_rings = []
    for ring in rings:
        coords = _round_coords(ring.coords, origin)
        normalized_rings.append(
            "(" + ", ".join(f"{x:g} {y:g}" for x, y in coords) + ")"
        )
    return "POLYGON (" + ", ".join(normalized_rings) + ")"


def _stable_group_id(
    *,
    spec_code: str,
    material_code: str,
    order_in_cell: int,
    cell_bounds: tuple[float, float, float, float],
    panel_polygons: list[Polygon],
    member_texts: list[str],
    reference_types: list[str],
) -> str:
    origin = (cell_bounds[0], cell_bounds[1])
    payload = {
        "spec_code": spec_code,
        "material_code": material_code,
        "order_in_cell": order_in_cell,
        "cell_size": [
            round(cell_bounds[2] - cell_bounds[0], 3),
            round(cell_bounds[3] - cell_bounds[1], 3),
        ],
        "panels": sorted(
            _relative_wkt(polygon, origin)
            for polygon in panel_polygons
        ),
        "texts": sorted(text for text in member_texts if text),
        "reference_types": sorted(reference_types),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sg-" + _sha256_bytes(canonical.encode("utf-8"))[:16]


def _member_sort_key(member: SpecGroupMember) -> tuple:
    role_order = {
        "container": 0,
        "label": 1,
        "panel": 2,
        "reference": 3,
        "hole": 4,
        "other": 5,
    }
    properties = member.properties or {}
    point = properties.get("point") or properties.get("reference_point") or []
    x = float(point[0]) if len(point) >= 2 else 0.0
    y = float(point[1]) if len(point) >= 2 else 0.0
    return (
        role_order.get(member.role, 9),
        round(x, 3),
        round(y, 3),
        member.entity_type,
        member.geometry_wkt or "",
        str(properties.get("text") or ""),
        member.entity_handle or "",
    )


def extract_contained_spec_groups_from_doc(
    doc,
    *,
    drawing_id: str,
    revision_id: str,
    config: ContainedSpecGroupConfig,
    input_digest: str | None = None,
    preview_only: bool = True,
) -> SpecGroupExtraction:
    """Extract contained spec groups from an already-open DXF document."""
    normalized_code = config.spec_code.strip().upper()
    if not normalized_code:
        raise ValueError("spec_code must not be empty")

    exclude_layers = set(config.exclude_layers)
    polylines = _polyline_entries(doc, exclude_layers=exclude_layers)
    cells = [entry.polygon for entry in polylines]
    tree = STRtree(cells) if cells else None

    texts = [
        entity
        for entity in doc.modelspace()
        if entity.dxftype() in {"TEXT", "MTEXT"}
        and str(getattr(entity.dxf, "layer", "0") or "0")
        not in exclude_layers
    ]
    material_prefixes = _material_prefixes(config)
    material_entities = [
        (
            entity,
            _material_code_from_text(_text_value(entity), material_prefixes),
        )
        for entity in texts
        if _material_code_from_text(_text_value(entity), material_prefixes)
    ]
    target_materials = {
        str(material).strip().upper()
        for material in config.materials
        if str(material).strip()
    }
    code_labels = [
        entity
        for entity in texts
        if _text_value(entity).strip().upper() == normalized_code
    ]

    issues: list[DrawingIssue] = []
    items: list[dict[str, Any]] = []
    if tree is None:
        _issue(issues, "no_closed_containers", "no candidate container polylines")
        code_labels = []

    for label in code_labels:
        label_point = _text_point(label)
        candidate_indexes = [
            int(index)
            for index in tree.query(label_point)
            if polylines[int(index)].polygon.covers(label_point)
        ]
        if not candidate_indexes:
            _issue(
                issues,
                "label_outside_container",
                f"{normalized_code} label is outside closed geometry",
                entity_handle=str(label.dxf.handle),
            )
            continue
        candidate_indexes.sort(key=lambda index: polylines[index].area)
        cell_index = candidate_indexes[0]

        matching_materials: list[tuple[float, Any, str]] = []
        for material_entity, material_code in material_entities:
            material_point = _text_point(material_entity)
            delta_x = material_point.x - label_point.x
            if (
                abs(material_point.y - label_point.y)
                < config.material_y_tolerance
                and 0.0 < delta_x < config.material_max_dx
            ):
                matching_materials.append(
                    (
                        delta_x,
                        material_entity,
                        str(material_code or ""),
                    )
                )
        matching_materials.sort(key=lambda item: item[0])
        if not matching_materials:
            _issue(
                issues,
                "material_label_missing",
                f"{normalized_code} label has no adjacent material label",
                entity_handle=str(label.dxf.handle),
            )
            continue
        _delta_x, material_entity, material_code = matching_materials[0]
        items.append(
            {
                "cell_index": cell_index,
                "cell": polylines[cell_index],
                "label": label,
                "material_entity": material_entity,
                "material_code": material_code,
            }
        )

    by_cell: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_cell[item["cell_index"]].append(item)

    text_points = [_text_point(entity) for entity in texts]
    text_tree = STRtree(text_points) if text_points else None
    reference_entities = [
        entity
        for entity in doc.modelspace()
        if entity.dxftype() in {"DIMENSION", "LINE"}
        and str(getattr(entity.dxf, "layer", "0") or "0")
        not in exclude_layers
    ]
    reference_points: list[Point] = []
    for entity in reference_entities:
        if entity.dxftype() == "DIMENSION":
            point = entity.dxf.defpoint
            reference_points.append(Point(float(point.x), float(point.y)))
        else:
            start = entity.dxf.start
            end = entity.dxf.end
            reference_points.append(
                Point(
                    (float(start.x) + float(end.x)) / 2.0,
                    (float(start.y) + float(end.y)) / 2.0,
                )
            )
    reference_tree = STRtree(reference_points) if reference_points else None

    geometry_by_cell: dict[int, list[int]] = {}
    texts_by_cell: dict[int, list[int]] = {}
    references_by_cell: dict[int, list[int]] = {}
    for cell_index in by_cell:
        cell_polygon = polylines[cell_index].polygon
        geometry_by_cell[cell_index] = [
            int(index)
            for index in tree.query(cell_polygon)
            if int(index) != cell_index
            and polylines[int(index)].area < config.geometry_max_area
            and cell_polygon.covers(
                polylines[int(index)].polygon.representative_point()
            )
        ]
        texts_by_cell[cell_index] = (
            [
                int(index)
                for index in text_tree.query(cell_polygon)
                if cell_polygon.covers(text_points[int(index)])
            ]
            if text_tree is not None
            else []
        )
        references_by_cell[cell_index] = (
            [
                int(index)
                for index in reference_tree.query(cell_polygon)
                if cell_polygon.covers(reference_points[int(index)])
            ]
            if reference_tree is not None
            else []
        )

    groups: list[SpecGroup] = []
    for cell_index, cell_items in sorted(by_cell.items()):
        cell_items.sort(
            key=lambda item: float(item["label"].dxf.insert.x)
        )
        cell_entry = polylines[cell_index]
        cell_bounds = cell_entry.bounds
        label_xs = [
            float(item["label"].dxf.insert.x)
            for item in cell_items
        ]
        for order, item in enumerate(cell_items):
            left = (
                cell_bounds[0]
                if order == 0
                else (label_xs[order - 1] + label_xs[order]) / 2.0
            )
            right = (
                cell_bounds[2]
                if order == len(cell_items) - 1
                else (label_xs[order] + label_xs[order + 1]) / 2.0
            )
            material_code = str(item["material_code"])
            if (
                target_materials
                and material_code.strip().upper() not in target_materials
            ):
                continue

            geometry_entries = []
            for geometry_index in geometry_by_cell[cell_index]:
                polygon = polylines[geometry_index].polygon
                centroid = polygon.centroid
                if (
                    left <= centroid.x <= right
                    and cell_bounds[1] <= centroid.y <= cell_bounds[3]
                ):
                    geometry_entries.append(polylines[geometry_index])

            geometry_count = len(geometry_entries)
            within_min = geometry_count >= config.min_geometry_per_group
            within_max = (
                config.max_geometry_per_group is None
                or geometry_count <= config.max_geometry_per_group
            )
            if not (within_min and within_max):
                _issue(
                    issues,
                    "unexpected_group_geometry_count",
                    (
                        f"group for {normalized_code} has {geometry_count} "
                        "panel geometries"
                    ),
                    entity_handle=item["label"].dxf.handle,
                )
                continue

            members: list[SpecGroupMember] = []
            panel_wkts: list[str] = []
            member_texts: list[str] = []
            reference_types: list[str] = []

            members.append(
                SpecGroupMember(
                    member_id=f"container:{cell_entry.handle}",
                    entity_handle=cell_entry.handle,
                    entity_type="LWPOLYLINE",
                    role="container",
                    geometry_wkt=cell_entry.polygon.wkt,
                    properties={
                        "area": round(cell_entry.area, 3),
                        "bounds": [round(value, 3) for value in cell_bounds],
                    },
                )
            )

            for entry in geometry_entries:
                panel_wkts.append(entry.polygon.wkt)
                members.append(
                    SpecGroupMember(
                        member_id=f"panel:{entry.handle}",
                        entity_handle=entry.handle,
                        entity_type="LWPOLYLINE",
                        role="panel",
                        geometry_wkt=entry.polygon.wkt,
                        properties={
                            "area": round(entry.area, 3),
                            "bounds": [
                                round(value, 3) for value in entry.bounds
                            ],
                        },
                    )
                )

            code_text = _text_value(item["label"]).strip()
            code_point = _text_point(item["label"])
            members.append(
                SpecGroupMember(
                    member_id=f"spec-label:{item['label'].dxf.handle}",
                    entity_handle=str(item["label"].dxf.handle),
                    entity_type=item["label"].dxftype(),
                    role="label",
                    properties={
                        "text": code_text,
                        "point": [
                            round(code_point.x, 3),
                            round(code_point.y, 3),
                        ],
                        "label_kind": "spec_code",
                    },
                )
            )
            member_texts.append(code_text)

            material_text = _text_value(item["material_entity"]).strip()
            material_point = _text_point(item["material_entity"])
            members.append(
                SpecGroupMember(
                    member_id=(
                        f"material-label:{item['material_entity'].dxf.handle}"
                    ),
                    entity_handle=str(item["material_entity"].dxf.handle),
                    entity_type=item["material_entity"].dxftype(),
                    role="label",
                    properties={
                        "text": material_text,
                        "point": [
                            round(material_point.x, 3),
                            round(material_point.y, 3),
                        ],
                        "label_kind": "material",
                    },
                )
            )
            member_texts.append(material_text)

            included_handles = {
                cell_entry.handle,
                str(item["label"].dxf.handle),
                str(item["material_entity"].dxf.handle),
                *(entry.handle for entry in geometry_entries),
            }
            for text_index in texts_by_cell[cell_index]:
                text_entity = texts[text_index]
                handle = str(text_entity.dxf.handle)
                if handle in included_handles:
                    continue
                point = text_points[text_index]
                if not (
                    left <= point.x <= right
                    and cell_bounds[1] <= point.y <= cell_bounds[3]
                ):
                    continue
                value = _text_value(text_entity).strip()
                members.append(
                    SpecGroupMember(
                        member_id=f"text:{handle}",
                        entity_handle=handle,
                        entity_type=text_entity.dxftype(),
                        role="reference",
                        properties={
                            "text": value,
                            "point": [round(point.x, 3), round(point.y, 3)],
                        },
                    )
                )
                member_texts.append(value)
                included_handles.add(handle)

            for reference_index in references_by_cell[cell_index]:
                reference_entity = reference_entities[reference_index]
                handle = str(reference_entity.dxf.handle)
                if handle in included_handles:
                    continue
                point = reference_points[reference_index]
                if not (
                    left <= point.x <= right
                    and cell_bounds[1] <= point.y <= cell_bounds[3]
                ):
                    continue
                entity_type = reference_entity.dxftype()
                members.append(
                    SpecGroupMember(
                        member_id=f"reference:{handle}",
                        entity_handle=handle,
                        entity_type=entity_type,
                        role="reference",
                        properties={
                            "reference_point": [
                                round(point.x, 3),
                                round(point.y, 3),
                            ]
                        },
                    )
                )
                reference_types.append(entity_type)
                included_handles.add(handle)

            members.sort(key=_member_sort_key)
            group_bounds = [
                round(left, 3),
                round(cell_bounds[1], 3),
                round(right, 3),
                round(cell_bounds[3], 3),
            ]
            group_id = _stable_group_id(
                spec_code=normalized_code,
                material_code=material_code,
                order_in_cell=order,
                cell_bounds=cell_bounds,
                panel_polygons=[
                    entry.polygon for entry in geometry_entries
                ],
                member_texts=member_texts,
                reference_types=reference_types,
            )
            evidence = [
                EvidenceRecord(
                    evidence_id=f"{group_id}:container",
                    kind="container_membership",
                    entity_handles=[cell_entry.handle],
                    description=(
                        "spec label and panel members are contained by the "
                        "same parent container"
                    ),
                ),
                EvidenceRecord(
                    evidence_id=f"{group_id}:material",
                    kind="material_association",
                    entity_handles=[
                        str(item["label"].dxf.handle),
                        str(item["material_entity"].dxf.handle),
                    ],
                    coordinates=[round(code_point.x, 3), round(code_point.y, 3)],
                    description=(
                        f"adjacent material label selects {material_code}"
                    ),
                ),
                EvidenceRecord(
                    evidence_id=f"{group_id}:interval",
                    kind="spatial_interval",
                    coordinates=group_bounds,
                    description="horizontal interval splits a parent container",
                ),
            ]
            groups.append(
                SpecGroup(
                    group_id=group_id,
                    drawing_id=drawing_id,
                    revision_id=revision_id,
                    spec_code=normalized_code,
                    material_code=material_code,
                    container_handle=cell_entry.handle,
                    bounds=group_bounds,
                    members=members,
                    evidence=evidence,
                    properties={
                        "group_order_in_container": order,
                        "panel_count": geometry_count,
                        "x_range": [round(left, 3), round(right, 3)],
                    },
                )
            )

    groups.sort(key=lambda group: (group.bounds[1], group.bounds[0], group.group_id))
    extraction = SpecGroupExtraction(
        extraction_id="pending",
        drawing_id=drawing_id,
        revision_id=revision_id,
        strategy_id=STRATEGY_ID,
        strategy_version=STRATEGY_VERSION,
        spec_code=normalized_code,
        materials=list(config.materials),
        groups=groups,
        issues=issues,
        preview_only=preview_only,
        input_digest=input_digest,
    )
    digest_payload = extraction.digest(
        exclude={
            "extraction_id",
            "output_digest",
            "created_at",
            "preview_only",
        }
    )
    extraction.extraction_id = f"ext-{digest_payload[:16]}"
    extraction.output_digest = digest_payload
    return extraction


def extract_contained_spec_groups(
    source_path: str | Path,
    config: ContainedSpecGroupConfig,
    *,
    preview_only: bool = True,
) -> SpecGroupExtraction:
    """Read a DXF and return its contained spec groups."""
    source = Path(source_path)
    raw = source.read_bytes()
    digest = _sha256_bytes(raw)
    doc = ezdxf.readfile(str(source))
    return extract_contained_spec_groups_from_doc(
        doc,
        drawing_id=f"drawing_{digest[:24]}",
        revision_id=f"revision_{digest[:24]}",
        config=config,
        input_digest=digest,
        preview_only=preview_only,
    )
