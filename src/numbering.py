"""编号管理：识别 DXF 原有编号，或自动生成新编号"""

from src.models import Part


def assign_numbers(parts_data: list[dict],
                   force_renumber: bool = False,
                   skip_unnumbered: bool = False,
                   number_format: str = "P-{index:04d}") -> list[Part]:
    """
    为规格板分配编号。
    优先使用 DXF 原有编号，无编号则自动生成 P-0001 格式。
    force_renumber=True 时全部重新编号。
    skip_unnumbered=True 时跳过无原始编号的零件（只保留能匹配到编号层的台面板）。
    number_format 用于自定义格式，如 "A-{index:03d}" 表示 A-001。
    """
    parts = []
    index = 1
    used_numbers: set[str] = set()

    def unique_number(base: str) -> str:
        candidate = base
        suffix = 2
        while candidate in used_numbers:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used_numbers.add(candidate)
        return candidate

    for data in parts_data:
        if force_renumber:
            number = unique_number(number_format.format(index=index))
            index += 1
        elif skip_unnumbered and not data.get("original_number"):
            continue
        else:
            number = data.get("original_number")
            if not number:
                number = unique_number(f"P-{index:04d}")
                index += 1
            else:
                number = unique_number(number)

        part = Part(
            id=data["index"],
            number=number,
            polygon=data["polygon"],
            outer_polygon=data["outer_polygon"],
            holes=data.get("holes", []),
            original_number=data.get("original_number"),
            material_group=data.get("material_group"),
            material_column=data.get("material_column"),
            group_id=data.get("group_id"),
            area=data["area"],
            label_position=data["centroid"],
            outer_handle=data.get("outer_handle"),
            hole_handles=data.get("hole_handles", []),
            closure_gap=float(data.get("closure_gap", 0.0) or 0.0),
            outer_shape=data.get("outer_shape"),
            outer_arcs=data.get("outer_arcs") or [],
            hole_shapes=data.get("hole_shapes") or [],
            outer_polyline=data.get("outer_polyline"),
            outer_curve=data.get("outer_curve"),
            acis_curve_source=bool(data.get("acis_curve_source", False)),
            acis_region_handle=data.get("acis_region_handle"),
            thickness_mm=float(data.get("thickness_mm", 0.0) or 0.0),
            thickness_source=str(data.get("thickness_source") or "default"),
        )
        parts.append(part)

    return parts
