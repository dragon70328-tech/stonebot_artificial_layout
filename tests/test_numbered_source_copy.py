"""R1 原位 DXF：只重画已识别零件并重建必要尺寸。

源图的辅助几何、填充、旧文字和旧标注不进入输出；源图只用于读取标注样式。
输出按语义分层，并重新生成编号、材料说明和长宽尺寸。
"""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from src.drawing_profile import DrawingProfile, read_dxf_with_profile
from src.dxf_writer import write_numbered_parts_dxf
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


def _numbered(tmp_path: Path):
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
    )
    return source, output, parts, ezdxf.readfile(output)


def test_source_auxiliary_geometry_is_not_copied_and_dimensions_are_rebuilt(
    tmp_path,
):
    source_path, _output, _parts, doc = _numbered(tmp_path)
    msp = doc.modelspace()

    # 单位与精度随源文件保留
    assert doc.header["$INSUNITS"] == 4
    assert doc.header["$DIMDEC"] == 2

    # 源图旧尺寸/旧文字不复制，但已识别零件会重新生成两个必要尺寸。
    rebuilt_dimensions = list(msp.query('*[layer=="DIMENSIONS"]'))
    assert len(rebuilt_dimensions) == 2
    assert {entity.dxftype() for entity in rebuilt_dimensions} == {"DIMENSION"}
    assert list(msp.query("*[layer=='TEXT']")) == []
    assert list(msp.query("MTEXT")) == []
    assert all(
        entity.dxf.text != "台面 20mm 厚，圆边"
        for entity in msp.query("TEXT")
    )
    assert len(list(ezdxf.readfile(source_path).modelspace().query("DIMENSION"))) == 1

    # 只保留识别结果，不复制源图的填充或辅助图形。
    assert list(msp.query("HATCH")) == []


def test_panel_is_relayered_and_colored_by_material(tmp_path):
    _source_path, _output, _parts, doc = _numbered(tmp_path)
    outers = list(doc.modelspace().query('*[layer=="OUTER"]'))
    assert len(outers) == 1
    # 单一材料 → 调色板第一个颜色（红）
    assert outers[0].dxf.color == 1


def test_numbers_and_material_thickness_are_annotated(tmp_path):
    _source_path, _output, _parts, doc = _numbered(tmp_path)
    msp = doc.modelspace()
    numbers = [e.dxf.text for e in msp.query('TEXT[layer=="NUMBERS"]')]
    assert numbers
    materials = [e.dxf.text for e in msp.query('TEXT[layer=="MATERIALS"]')]
    assert any("ST-8" in text and "20mm" in text for text in materials)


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
