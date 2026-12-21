"""数据模型定义：规格板（Part）、大板（Sheet）"""

from dataclasses import dataclass, field
from typing import Optional
from shapely.geometry import Polygon


@dataclass
class Part:
    """规格板：一个大封闭图形（含挖孔）"""
    id: int                          # 内部唯一标识
    number: str                      # 编号（P-0001 或原编号）
    polygon: Polygon                 # 带洞多边形（已减去挖孔）
    outer_polygon: Polygon           # 外轮廓多边形（不含挖孔）
    holes: list[Polygon] = field(default_factory=list)  # 挖孔列表
    original_number: Optional[str] = None  # DXF 中原有编号
    material_group: Optional[str] = None   # 材料分组，例如 01B/02B
    # 排板池由画像的等价材料配置映射得到；原 material_group 始终保留。
    packing_group: Optional[str] = None
    material_column: Optional[str] = None  # 列头归属（如楼层 L-10），来自列头材料
    group_id: Optional[str] = None         # 同套/同户型分组，用于 one_set_per_sheet
    area: float = 0.0                # 有效面积（外轮廓面积 - 挖孔面积）
    label_position: tuple[float, float] = (0.0, 0.0)  # 编号标注位置
    outer_handle: str | None = None       # 原DXF中外轮廓实体handle
    hole_handles: list[str] = field(default_factory=list)  # 原DXF中孔洞实体handle
    closure_gap: float = 0.0         # 原图轮廓未闭合的缺口(mm)，0=正常闭合
    # 源实体类型（原位 DXF 如实复写用）：源图是圆就写圆、源图是圆弧就写圆弧，
    # 源图本身是多段线的仍旧写多段线。见 dxf_reader.attach_source_curves。
    outer_shape: dict | None = None        # 整件就是一个圆时的圆心/半径
    outer_arcs: list[dict] = field(default_factory=list)   # 落在外轮廓上的圆弧
    hole_shapes: list[dict | None] = field(default_factory=list)  # 与 holes 一一对应
    # 源图外轮廓是一条带 bulge 圆弧段的多段线时，按原样复写（原位/排板 DXF）
    outer_polyline: dict | None = None
    # 整件就是一条椭圆 / 样条时按原样复写
    outer_curve: dict | None = None
    # 真实边界由 ACIS REGION 恢复时的来源标记，供写出后与源 REGION 几何比对。
    acis_curve_source: bool = False
    acis_region_handle: str | None = None
    # 材料厚度（mm）与来源：drawing=图纸注明，default=未注明按常用值
    thickness_mm: float = 0.0
    thickness_source: str = "default"
    # 排板时用于把源曲线元数据映射到落位坐标：源外轮廓 + 施加的旋转角。
    # 后处理只做平移，写入端据当前外包框反推平移量。
    source_outer_polygon: Polygon | None = None
    placement_rot: float = 0.0
    # 零件级旋转白名单。None 沿用本次排板的全局 rotation；
    # 非空时，该零件只能使用这里列出的角度。
    allowed_rotations: tuple[float, ...] | None = None

    def __post_init__(self):
        if self.area == 0.0:
            self.area = self.polygon.area


@dataclass
class Sheet:
    """大板：一块矩形板材"""
    index: int                       # 大板序号（1-based）
    width: float                     # X 方向长度
    height: float                    # Y 方向宽度
    thickness: float                 # 厚度
    parts: list[Part] = field(default_factory=list)
    remaining_area: float = 0.0      # 剩余面积

    def __post_init__(self):
        if self.remaining_area == 0.0:
            self.remaining_area = self.width * self.height

    @property
    def total_area(self) -> float:
        return self.width * self.height

    @property
    def used_area(self) -> float:
        return sum(p.area for p in self.parts)


@dataclass
class NestingResult:
    """排板结果"""
    sheets: list[Sheet]
    unit: str                        # 单位制：metric / imperial
    total_parts: int
    total_sheets: int
    total_part_area: float
    total_sheet_area: float

    @property
    def yield_rate(self) -> float:
        """出材率"""
        if self.total_sheet_area == 0:
            return 0.0
        return self.total_part_area / self.total_sheet_area * 100
