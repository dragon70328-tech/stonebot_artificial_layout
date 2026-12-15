"""Write and read back an original-position DXF for extracted spec groups."""

from __future__ import annotations

import hashlib
import os
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf import bbox, units

from src.spec_group_contracts import SpecGroupExtraction


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _text_value(entity) -> str:
    if entity.dxftype() == "TEXT":
        return str(entity.dxf.text or "")
    return str(entity.plain_text())


def _entity_signature(entity) -> tuple:
    if entity.dxftype() == "LWPOLYLINE":
        points = tuple(
            (
                round(float(point[0]), 9),
                round(float(point[1]), 9),
                round(float(point[2]), 9),
            )
            for point in entity.get_points("xyb")
        )
        return ("LWPOLYLINE", points)
    extents = bbox.extents([entity])
    if extents.has_data:
        return (
            entity.dxftype(),
            round(float(extents.extmin.x), 6),
            round(float(extents.extmin.y), 6),
            round(float(extents.extmax.x), 6),
            round(float(extents.extmax.y), 6),
        )
    return (entity.dxftype(),)


def _configure_presentation(doc) -> tuple[float, float, float, float]:
    modelspace = doc.modelspace()
    extents = bbox.extents(list(modelspace))
    if not extents.has_data:
        raise RuntimeError("spec-group DXF has no drawable entities")
    xmin = float(extents.extmin.x)
    ymin = float(extents.extmin.y)
    xmax = float(extents.extmax.x)
    ymax = float(extents.extmax.y)
    center = ((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)
    view_height = max(
        (ymax - ymin) * 1.12,
        (xmax - xmin) / 1.65 * 1.12,
    )
    modelspace.dxf.extmin = (xmin, ymin, 0.0)
    modelspace.dxf.extmax = (xmax, ymax, 0.0)
    modelspace.dxf.limmin = (xmin, ymin)
    modelspace.dxf.limmax = (xmax, ymax)
    doc.set_modelspace_vport(view_height, center=center)

    if "Layout1" in doc.layouts:
        paper = doc.layouts.get("Layout1")
        paper.page_setup(
            size=(420.0, 297.0),
            margins=(5.0, 5.0, 5.0, 5.0),
            units="mm",
        )
        paper_viewports = [
            entity
            for entity in paper
            if entity.dxftype() == "VIEWPORT"
        ]
        paper_view_height = max(
            (ymax - ymin) * 1.12,
            (xmax - xmin) * (230.0 / 380.0) * 1.12,
        )
        if paper_viewports:
            viewport = paper_viewports[0]
            viewport.dxf.center = (210.0, 148.5, 0.0)
            viewport.dxf.width = 380.0
            viewport.dxf.height = 230.0
            viewport.dxf.view_center_point = (center[0], center[1], 0.0)
            viewport.dxf.view_height = paper_view_height
        else:
            viewport = paper.add_viewport(
                center=(210.0, 148.5),
                size=(380.0, 230.0),
                view_center_point=center,
                view_height=paper_view_height,
            )
        viewport.dxf.layer = "0"
        for entity in paper:
            if entity.dxftype() == "VIEWPORT":
                entity.dxf.layer = "0"
    return xmin, ymin, xmax, ymax


def _patch_saved_header(
    path: Path,
    values: dict[str, tuple[tuple[str, float], ...]],
) -> None:
    text = path.read_bytes().decode("utf-8")
    if "ANSI_936" in text:
        text = text.replace("ANSI_936", "ANSI_1252", 1)
    lines = text.splitlines()
    for name, assignments in values.items():
        index = lines.index(name)
        cursor = index + 1
        for code, value in assignments:
            while cursor < len(lines) and lines[cursor].strip() != code:
                cursor += 1
            if cursor + 1 >= len(lines):
                raise RuntimeError(f"DXF header {name} missing group {code}")
            lines[cursor + 1] = format(float(value), ".15g")
            cursor += 2
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _member_layer(member) -> str:
    if member.role == "panel":
        return "OUTER"
    if member.role == "hole":
        return "HOLES"
    if member.role == "label":
        kind = str((member.properties or {}).get("label_kind") or "")
        if kind == "material":
            return "MATERIALS"
        if kind == "spec_code":
            return "SPEC_CODE"
        return "TEXT"
    if member.role == "reference":
        if member.entity_type in {"TEXT", "MTEXT"}:
            return "TEXT"
        if member.entity_type == "DIMENSION":
            return "DIMENSIONS"
        return "OTHER"
    return "OTHER"


def _ensure_layers(doc) -> None:
    for layer_name, color in (
        ("OUTER", 1),
        ("HOLES", 5),
        ("MATERIALS", 3),
        ("SPEC_CODE", 5),
        ("TEXT", 7),
        ("DIMENSIONS", 4),
        ("OTHER", 8),
    ):
        if layer_name not in doc.layers:
            doc.layers.add(layer_name, color=color)


def write_spec_group_dxf(
    source_path: str | Path,
    extraction: SpecGroupExtraction,
    output_path: str | Path,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Filter source entities to extracted groups and write a verified DXF."""
    source = Path(source_path).expanduser().resolve()
    output = Path(output_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if source == output:
        raise ValueError("output DXF must differ from the source DXF")
    if output.exists() and not overwrite:
        raise FileExistsError(output)

    member_by_handle = {}
    for group in extraction.groups:
        for member in group.members:
            if member.role == "container" or not member.entity_handle:
                continue
            member_by_handle[str(member.entity_handle)] = member
    if not member_by_handle:
        raise ValueError("spec-group extraction has no selected members")

    source_digest = _sha256(source)
    doc = ezdxf.readfile(str(source))
    modelspace = doc.modelspace()
    entities_by_handle = {
        str(entity.dxf.handle): entity
        for entity in modelspace
    }
    missing = sorted(
        handle
        for handle in member_by_handle
        if handle not in entities_by_handle
    )
    if missing:
        raise ValueError(
            f"source DXF is missing selected handles: {missing[:5]}"
        )

    panel_snapshots = {
        handle: _entity_signature(entities_by_handle[handle])
        for handle, member in member_by_handle.items()
        if member.role == "panel"
    }
    label_values = {
        handle: _text_value(entities_by_handle[handle])
        for handle, member in member_by_handle.items()
        if member.role == "label"
    }
    _ensure_layers(doc)

    for entity in list(modelspace):
        handle = str(entity.dxf.handle)
        if handle not in member_by_handle:
            modelspace.delete_entity(entity)
            continue
        entity.dxf.layer = _member_layer(member_by_handle[handle])

    doc.dxfversion = "AC1027"
    doc.header["$DWGCODEPAGE"] = "ANSI_1252"
    doc.units = units.MM
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output.with_name(
        f".{output.name}.{uuid.uuid4().hex}.tmp.dxf"
    )
    previous_fixed_meta = ezdxf.options.write_fixed_meta_data_for_testing
    ezdxf.options.write_fixed_meta_data_for_testing = True
    try:
        xmin, ymin, xmax, ymax = _configure_presentation(doc)
        doc.saveas(str(temp_path), encoding="utf-8")
        _patch_saved_header(
            temp_path,
            {
                "$EXTMIN": (("10", xmin), ("20", ymin), ("30", 0.0)),
                "$EXTMAX": (("10", xmax), ("20", ymax), ("30", 0.0)),
                "$LIMMIN": (("10", xmin), ("20", ymin)),
                "$LIMMAX": (("10", xmax), ("20", ymax)),
            },
        )
        readback_doc = ezdxf.readfile(str(temp_path), encoding="utf-8")
        readback_msp = readback_doc.modelspace()
        readback_entities = list(readback_msp)
        readback_by_handle = {
            str(entity.dxf.handle): entity
            for entity in readback_entities
        }
        if set(readback_by_handle) != set(member_by_handle):
            raise RuntimeError("readback entity handles do not match selection")
        if readback_doc.dxfversion != "AC1027":
            raise RuntimeError("readback DXF version is not AC1027")
        if int(readback_doc.header.get("$INSUNITS") or 0) != 4:
            raise RuntimeError("readback DXF units are not millimetres")
        for handle, expected in panel_snapshots.items():
            actual = _entity_signature(readback_by_handle[handle])
            if actual != expected:
                raise RuntimeError(
                    f"panel geometry changed after readback: {handle}"
                )
        for handle, expected_text in label_values.items():
            actual_text = _text_value(readback_by_handle[handle])
            if actual_text != expected_text:
                raise RuntimeError(
                    f"label text changed after readback: {handle}"
                )
        if _sha256(source) != source_digest:
            raise RuntimeError("source DXF changed during extraction output")
        os.replace(temp_path, output)
    finally:
        ezdxf.options.write_fixed_meta_data_for_testing = previous_fixed_meta
        if temp_path.exists():
            temp_path.unlink()

    readback_doc = ezdxf.readfile(str(output), encoding="utf-8")
    readback_entities = list(readback_doc.modelspace())
    material_counts = Counter(
        group.material_code
        for group in extraction.groups
        if group.material_code
    )
    code_counts = Counter(group.spec_code for group in extraction.groups)
    return {
        "ok": True,
        "source": str(source),
        "source_sha256": source_digest,
        "output": str(output),
        "output_sha256": _sha256(output),
        "output_bytes": output.stat().st_size,
        "dxf_version": readback_doc.dxfversion,
        "units": int(readback_doc.header.get("$INSUNITS") or 0),
        "groups": len(extraction.groups),
        "panel_geometries": len(panel_snapshots),
        "selected_entities": len(member_by_handle),
        "material_counts": dict(material_counts),
        "code_counts": dict(code_counts),
        "readback_entity_types": dict(
            Counter(entity.dxftype() for entity in readback_entities)
        ),
        "readback_verified": True,
    }
