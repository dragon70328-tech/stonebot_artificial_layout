"""Write and verify non-overlapping NOTES blocks in generated DXF files."""

from __future__ import annotations

from typing import Any, Iterable

from ezdxf import bbox
from ezdxf.enums import TextEntityAlignment
from shapely.geometry import box


NOTES_LAYER = "NOTES"
NOTES_TEXT_STYLE = "NOTES_TEXT"
NOTES_FONT = "simhei.ttf"
_FONT_FAMILIES = {
    "simhei.ttf": "SimHei",
    "simsun.ttc": "SimSun",
    "msyh.ttc": "Microsoft YaHei",
}
_NOTE_HEIGHT = 42.0
_NOTE_LINE_SPACING = 70.0
_NOTE_VERTICAL_MARGIN = 120.0


def _notes_lines(lines: Iterable[str]) -> list[str]:
    normalized = [str(line) for line in lines if str(line).strip()]
    return normalized


def _entity_box(entity):
    extents = bbox.extents([entity])
    if not extents.has_data:
        return None
    return box(
        float(extents.extmin.x),
        float(extents.extmin.y),
        float(extents.extmax.x),
        float(extents.extmax.y),
    )


def write_notes_block(
    doc,
    lines: Iterable[str],
    *,
    font: str | None = None,
) -> list:
    """Append NOTES below all existing modelspace geometry and verify layout."""
    normalized = _notes_lines(lines)
    if not normalized:
        return []
    if NOTES_LAYER not in doc.layers:
        doc.layers.add(NOTES_LAYER, color=2)
    if NOTES_TEXT_STYLE not in doc.styles:
        style = doc.styles.add(NOTES_TEXT_STYLE, font=font or NOTES_FONT)
    else:
        style = doc.styles.get(NOTES_TEXT_STYLE)
        if font is not None:
            style.dxf.font = font
    selected_font = str(style.dxf.font)
    family = _FONT_FAMILIES.get(selected_font.casefold())
    if family:
        # AutoCAD needs both the font file and the TrueType family in extended
        # font data; without the latter it may fall back to an SHX/ASCII font
        # and display Chinese as boxes or mojibake.
        style.set_extended_font_data(family)
    msp = doc.modelspace()
    existing = list(msp)
    extents = bbox.extents(existing)
    x0 = float(extents.extmin.x) if extents.has_data else 0.0
    y_min = float(extents.extmin.y) if extents.has_data else 0.0
    first_y = y_min - _NOTE_VERTICAL_MARGIN - _NOTE_HEIGHT
    entities = []
    for index, line in enumerate(normalized):
        entity = msp.add_text(
            line,
            dxfattribs={
                "layer": NOTES_LAYER,
                "color": 2,
                "height": _NOTE_HEIGHT,
                "style": NOTES_TEXT_STYLE,
            },
        )
        entity.set_placement(
            (x0, first_y - index * _NOTE_LINE_SPACING),
            align=TextEntityAlignment.BOTTOM_LEFT,
        )
        entities.append(entity)
    errors = notes_overlap_errors(doc)
    if errors:
        for entity in entities:
            msp.delete_entity(entity)
        raise RuntimeError(
            "NOTES 与已有图形重叠，拒绝写出: " + "; ".join(errors[:3])
        )
    return entities


def notes_overlap_errors(doc) -> list[str]:
    """Validate NOTES ownership and return bbox-overlap errors."""
    msp = doc.modelspace()
    notes: list[tuple[int, Any, Any]] = []
    others: list[tuple[int, Any, Any]] = []
    errors: list[str] = []
    grouped_handles: set[str] = set()
    try:
        for _name, entities in doc.groups:
            for entity in entities:
                grouped_handles.add(str(entity.dxf.handle))
    except Exception:  # noqa: BLE001 - malformed groups handled by readback
        grouped_handles = set()
    for index, entity in enumerate(msp):
        if entity.dxf.layer == NOTES_LAYER:
            if entity.dxftype() not in {"TEXT", "MTEXT"}:
                errors.append(
                    f"NOTES 层只允许 TEXT/MTEXT，发现 {entity.dxftype()}"
                )
                continue
            if str(entity.dxf.handle) in grouped_handles:
                errors.append(
                    f"NOTES #{index + 1} 不得加入零件 GROUP"
                )
            entity_box = _entity_box(entity)
            if entity_box is not None:
                notes.append((index, entity, entity_box))
        else:
            entity_box = _entity_box(entity)
            if entity_box is not None:
                others.append((index, entity, entity_box))
    for note_index, note, note_box in notes:
        for other_index, other, other_box in others:
            if note_box.intersects(other_box):
                errors.append(
                    f"NOTES #{note_index + 1} 与图元 #{other_index + 1} "
                    f"({other.dxftype()}/{other.dxf.layer}) 重叠"
                )
        for later_index, _later, later_box in notes:
            if later_index <= note_index:
                continue
            if note_box.intersects(later_box):
                errors.append(
                    f"NOTES #{note_index + 1} 与 NOTES #{later_index + 1} 重叠"
                )
    return errors


def notes_texts(doc) -> list[str]:
    """Read text values from the dedicated NOTES layer in modelspace."""
    values: list[str] = []
    for entity in doc.modelspace():
        if entity.dxf.layer != NOTES_LAYER:
            continue
        if entity.dxftype() == "TEXT":
            values.append(str(entity.dxf.text))
        elif entity.dxftype() == "MTEXT":
            values.append(str(entity.plain_text()))
    return values
