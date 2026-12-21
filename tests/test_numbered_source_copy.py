"""R2 原位 DXF：默认只重画识别几何与用户确认编码。

源图的辅助几何、填充、旧文字和旧标注不进入输出。尺寸、材料说明和闭合提示
仅在显式请求时加入。
"""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest
from shapely.geometry import box

from src.drawing_profile import DrawingProfile, read_dxf_with_profile
from src.dxf_writer import write_numbered_parts_dxf
from src.models import Part
from src.numbering import assign_numbers


PROFILE = {
    "name": "source_copy_probe",
    "version": "1.0.0",
    "panel_layer": "0",
    "panel_layers": ["0"],
    "network_mode": False,
    "network_layers": ["0"],
    "use_hatch": False,
    "hole_layers": ["0"],
    "build_hierarchy": True,
    "number_layers": [],
    "exclude_linetypes": [],
}


def _source(path: Path) -> None:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # 毫米
    doc.header["$DIMDEC"] = 2    # 两位小数
    msp = doc.modelspace()
    attribs = {"layer": "0"}

    panel = msp.add_lwpolyline(
        [(0, 0), (400, 0), (400, 200), (0, 200)], dxfattribs=attribs
    )
    panel.closed = True

    text = msp.add_text("台面 20mm 厚，圆边", dxfattribs={**attribs, "height": 12})
    text.set_placement((20, 230))

    dim = msp.add_linear_dim(
        base=(0, 260), p1=(0, 0), p2=(400, 0), dxfattribs=attribs
    )
    dim.render()

    hatch = msp.add_hatch(dxfattribs=attribs)
    hatch.set_pattern_fill("ANSI31", scale=2.0)
    hatch.paths.add_polyline_path(
        [(0, 0), (400, 0), (400, 200), (0, 200)], is_closed=True
    )
    doc.saveas(path)


def _numbered(tmp_path: Path, **writer_options):
    source = tmp_path / "source.dxf"
    _source(source)
    parts_data, _doc = read_dxf_with_profile(
        source, DrawingProfile.from_dict(PROFILE)
    )
    parts = assign_numbers(parts_data, skip_unnumbered=False)
    for part in parts:
        part.material_group = "ST-8"
    output = tmp_path / "numbered.dxf"
    write_numbered_parts_dxf(
        parts,
        str(output),
        source_path=str(source),
        material_headers=None,
        **writer_options,
    )
    return source, output, parts, ezdxf.readfile(output)


def test_default_output_contains_only_geometry_and_numbers(
    tmp_path,
):
    source_path, _output, _parts, doc = _numbered(tmp_path)
    msp = doc.modelspace()

    # 单位与精度随源文件保留
    assert doc.header["$INSUNITS"] == 4

    # 默认不生成尺寸、材料或闭合提示。
    assert list(msp.query('*[layer=="DIMENSIONS"]')) == []
    assert list(msp.query('*[layer=="MATERIALS"]')) == []
    assert list(msp.query('*[layer=="CHECK_CLOSURE"]')) == []
    assert list(msp.query('*[layer=="OUTER"]'))
    assert list(msp.query('TEXT[layer=="NUMBERS"]'))
    assert list(msp.query("MTEXT")) == []
    assert all(
        entity.dxf.text != "台面 20mm 厚，圆边"
        for entity in msp.query("TEXT")
    )
    assert len(list(ezdxf.readfile(source_path).modelspace().query("DIMENSION"))) == 1

    # 只保留识别结果，不复制源图的填充或辅助图形。
    assert list(msp.query("HATCH")) == []


def test_minimal_panel_is_white_without_material_layer(tmp_path):
    _source_path, _output, _parts, doc = _numbered(tmp_path)
    outers = list(doc.modelspace().query('*[layer=="OUTER"]'))
    assert len(outers) == 1
    assert outers[0].dxf.color == 7


def test_optional_annotations_are_added_only_when_requested(tmp_path):
    _source_path, _output, _parts, doc = _numbered(
        tmp_path,
        include_dimensions=True,
        include_materials=True,
        include_closure_checks=True,
    )
    msp = doc.modelspace()
    numbers = [e.dxf.text for e in msp.query('TEXT[layer=="NUMBERS"]')]
    assert numbers
    materials = [e.dxf.text for e in msp.query('TEXT[layer=="MATERIALS"]')]
    assert any("ST-8" in text and "20mm" in text for text in materials)
    assert len(list(msp.query('*[layer=="DIMENSIONS"]'))) == 2
    outers = list(msp.query('*[layer=="OUTER"]'))
    assert outers[0].dxf.color == 1


def test_default_thickness_noted_when_drawing_has_none(tmp_path):
    source = tmp_path / "plain.dxf"
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    panel = msp.add_lwpolyline([(0, 0), (300, 0), (300, 150), (0, 150)])
    panel.closed = True
    doc.saveas(source)

    parts_data, _doc = read_dxf_with_profile(
        source, DrawingProfile.from_dict(PROFILE)
    )
    parts = assign_numbers(parts_data, skip_unnumbered=False)
    assert parts[0].thickness_source == "default"
    assert parts[0].thickness_mm == pytest.approx(20.0)


def test_original_labels_are_repeated_verbatim_by_default(tmp_path):
    parts = []
    for index, x in enumerate((0.0, 500.0), start=1):
        polygon = box(x, 0, x + 300, 200)
        parts.append(
            Part(
                id=index,
                number="01B6" if index == 1 else "01B6-2",
                original_number="01B6",
                polygon=polygon,
                outer_polygon=polygon,
                label_position=(x + 150, 100),
            )
        )

    output = tmp_path / "original_codes.dxf"
    write_numbered_parts_dxf(parts, str(output))
    numbers = [
        entity.dxf.text
        for entity in ezdxf.readfile(output).modelspace().query(
            'TEXT[layer=="NUMBERS"]'
        )
    ]

    assert numbers == ["01B6", "01B6"]
