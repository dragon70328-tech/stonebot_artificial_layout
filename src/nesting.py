"""排板算法：多轮贪心 BFD + 多评分模式 + 滑动压实 + 精确校验

核心思路：
1. 候选位置来自"边对齐"：零件左边贴已放零件右边、底边贴已放零件顶边，
   以及凹角（缺口）顶点锚定，保证行/列能凑齐、L 形缺口能被利用。
2. 多种排序键（面积 / 短边 / 长边 / 随机扰动）× 多种评分模式
   （skyline 压低轮廓 / column 收窄横向 / contact 最大化贴合），
   多轮运行取最优，打破单次贪心的排序陷阱。
3. 每次放置后做 -x / -y 方向滑动压实（步长递减），消除浮空缝隙。
4. 每轮结果做精确校验（边界 + 两两重叠），只接受通过的方案。
"""

import math
import random
import time
from dataclasses import dataclass

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Point, Polygon

from src.models import Part, Sheet, NestingResult
from src.nesting_policy import (
    placement_edge_score,
    placement_manufacturability_score,
    placement_non_guillotine_sheets,
    placement_through_cut_score,
    placement_weakest_sheet_area,
    resolve_rule,
    score_bridge_placements,
)
from src.rule_contracts import RuleVersion

_DEFAULT_ROTATIONS = (0, 90, 180, 270)
EPS = 1e-6
GAP_TOL = 1e-3
# DE-9IM 模式：两多边形内部相交 = 存在面积重叠；边缘贴合（共边）不算重叠
_OVERLAP_PATTERN = "T********"
# 每个旋转角下，通过碰撞检测的候选点上限（评分再从中择优）
_MAX_VALID_PER_ROT = 8
# LNS 中改用束搜索求解的子问题件数上限（更大子集仍走贪心）
_LNS_BEAM_MAX_PARTS = 40
# 大单的贪心配置裁剪阈值：超过该件数且启用束搜索时，只保留一套贪心
# 作为兜底基线。2026-10-21 citizen 实测：单套贪心 ~130s、10 套 ~1300s，
# 而束搜索 98s 就能给出更少的板数（148 对 153）——大单上多跑贪心纯属浪费。
_LARGE_ORDER_GREEDY_MAX_PARTS = 400


# ---------------------------------------------------------------------------
# 内部数据结构
# ---------------------------------------------------------------------------

@dataclass
class _Placement:
    """一次放置记录（引用原始 Part，不做几何修改）"""
    part: Part
    rot: float               # 旋转角
    x: float                 # 放置后包围盒左下角 x
    y: float                 # 放置后包围盒左下角 y
    poly: Polygon            # 放置后的外轮廓多边形


# ---------------------------------------------------------------------------
# 几何工具
# ---------------------------------------------------------------------------

def _rotation_forms(part: Part, cache: dict, rotations: tuple = _DEFAULT_ROTATIONS) -> list:
    """零件的 4 个旋转形态（绕外轮廓质心旋转）。

    返回 [(rot, polygon, bounds, coords)]，coords 为外环坐标数组，
    供 _translate_coords 快速平移重建，避免 affinity.translate 的开销。
    """
    allowed = getattr(part, "allowed_rotations", None)
    if allowed is not None:
        rotations = tuple(float(value) for value in allowed)
    key = (id(part), tuple(rotations))
    forms = cache.get(key)
    if forms is None:
        outer = part.outer_polygon
        origin = (outer.centroid.x, outer.centroid.y)
        forms = []
        for a in rotations:
            rp = affinity.rotate(outer, a, origin=origin) if a else outer
            coords = np.asarray(rp.exterior.coords)
            # 中心对称形状（如矩形）的不同旋转角归一化后完全相同，
            # 去重避免对同一几何形态重复评估全部候选点
            normalized = coords - coords.min(axis=0)
            if any(np.array_equal(normalized, seen) for seen in
                   (f[3] - f[3].min(axis=0) for f in forms)):
                continue
            forms.append((a, rp, rp.bounds, coords))
        cache[key] = forms
    return forms


def _translate_coords(coords: np.ndarray, xoff: float, yoff: float) -> Polygon:
    """以坐标数组平移重建多边形，比 affinity.translate 快数倍。"""
    return shapely.polygons(coords + (xoff, yoff))


def _overlap_matrix(cbs: np.ndarray, boxes_arr: np.ndarray,
                    min_gap: float = 0.0) -> np.ndarray:
    """候选包围盒批量相交矩阵：hit[i, j] 表示候选 i 与已放零件 j 包围盒相交。

    与 _overlap_indices 相同的比较语义，一次性向量化所有候选，
    避免逐候选 numpy 调用的固定开销。
    """
    m = min_gap
    return (
        (boxes_arr[:, 0][None, :] <= cbs[:, 2:3] + m)
        & (boxes_arr[:, 2][None, :] >= cbs[:, 0:1] - m)
        & (boxes_arr[:, 1][None, :] <= cbs[:, 3:4] + m)
        & (boxes_arr[:, 3][None, :] >= cbs[:, 1:2] - m)
    )


def _edge_segments(poly: Polygon) -> list:
    """Return exterior segments as ((x0, y0), (x1, y1))."""
    coords = list(poly.exterior.coords)
    return [(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]


def _edge_length(edge: tuple) -> float:
    (x0, y0), (x1, y1) = edge
    return math.hypot(x1 - x0, y1 - y0)


def _angle_allowed(angle, rotations):
    angle %= 360.0
    return any(abs((allowed % 360.0) - angle) <= 1e-6 or
               abs((allowed % 360.0) - angle - 360.0) <= 1e-6
               for allowed in rotations)


def _first_part_left_placement(part: Part, sheet_w: float, sheet_h: float,
                               cache: dict, rotations: tuple) -> _Placement | None:
    """Place the first part at bottom-left with its longest edge on the left edge."""
    outer = part.outer_polygon
    origin = (outer.centroid.x, outer.centroid.y)
    edges = _edge_segments(outer)
    if not edges:
        return None
    max_len = max(_edge_length(edge) for edge in edges)
    long_edges = [edge for edge in edges
                  if abs(_edge_length(edge) - max_len) <= 1e-6]

    best = None
    best_key = (-1.0, float("inf"), float("inf"))

    for edge in long_edges:
        (x0, y0), (x1, y1) = edge
        edge_angle = math.degrees(math.atan2(y1 - y0, x1 - x0))
        for target_angle in (90.0, -90.0):
            angle = target_angle - edge_angle
            if not _angle_allowed(angle, rotations):
                continue
            rotated = affinity.rotate(outer, angle, origin=origin)
            for candidate_edge in _edge_segments(rotated):
                (cx0, cy0), (cx1, cy1) = candidate_edge
                if abs(cx0 - cx1) > 1e-6:
                    continue
                if abs(_edge_length(candidate_edge) - max_len) > 1e-6:
                    continue
                x_on_left = cx0
                miny = rotated.bounds[1]
                poly = affinity.translate(
                    rotated,
                    xoff=-x_on_left,
                    yoff=-miny,
                )
                poly = shapely.set_precision(poly, 1e-6)
                b = poly.bounds
                if b[0] < -1e-6 or b[1] < -1e-6:
                    continue
                if b[2] > sheet_w + EPS or b[3] > sheet_h + EPS:
                    continue
                key = (-max_len, b[2], b[3])
                if best_key is None or key < best_key:
                    best_key = key
                    best = (angle, poly)

    if best is None:
        for rot, rp, rb, _coords in _rotation_forms(part, cache, rotations):
            pw = rb[2] - rb[0]
            ph = rb[3] - rb[1]
            if pw > sheet_w + EPS or ph > sheet_h + EPS:
                continue
            poly = affinity.translate(rp, xoff=-rb[0], yoff=-rb[1])
            poly = shapely.set_precision(poly, 1e-6)
            left_len = 0.0
            for (x0, y0), (x1, y1) in _edge_segments(poly):
                if abs(x0) <= 1e-6 and abs(x1) <= 1e-6:
                    left_len = max(left_len, abs(y1 - y0))
            if left_len + 1e-6 < max_len:
                continue
            b = poly.bounds
            key = (-left_len, b[2], b[3])
            if best_key is None or key < best_key:
                best_key = key
                best = (rot, poly)
        if best is None:
            return None

    rot, poly = best
    return _Placement(part=part, rot=rot, x=poly.bounds[0], y=poly.bounds[1], poly=poly)


def _reflex_vertices(poly: Polygon) -> list:
    """外轮廓的凹角顶点（内角 > 180°），用于缺口互嵌候选点"""
    coords = list(poly.exterior.coords)
    n = len(coords) - 1
    if n < 4:
        return []
    # 多边形环方向（顺时针时凹角判定取反）
    signed = sum((coords[i + 1][0] - coords[i][0]) *
                 (coords[i + 1][1] + coords[i][1]) for i in range(n))
    sign = 1.0 if signed > 0 else -1.0
    verts = []
    for i in range(n):
        x0, y0 = coords[(i - 1) % n]
        x1, y1 = coords[i]
        x2, y2 = coords[(i + 1) % n]
        cross = (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
        if cross * sign > 1e-6:
            verts.append((x1, y1))
    return verts


def _overlap_indices(cb: tuple, boxes_arr: np.ndarray,
                     min_gap: float = 0.0) -> np.ndarray:
    """已放零件中包围盒与候选包围盒（gap 外扩）相交的下标。

    与 STRtree 的包围盒相交语义一致（含边缘贴合），用向量化比较
    代替每次放置重建 STRtree。
    """
    x0, y0, x1, y1 = cb
    m = min_gap
    return np.nonzero(
        (boxes_arr[:, 0] <= x1 + m)
        & (boxes_arr[:, 2] >= x0 - m)
        & (boxes_arr[:, 1] <= y1 + m)
        & (boxes_arr[:, 3] >= y0 - m)
    )[0]


def _collides_precise(cand: Polygon, idxs: np.ndarray, geoms: list,
                      min_gap: float = 0.0) -> bool:
    """对包围盒相交的已放零件做精确重叠 / 间距检测。

    重叠判定用 prepared intersects + touches 组合：
    内部相交 ⟺ 相交且非仅边缘贴合，与 DE-9IM 模式 "T********" 等价，
    但已放零件已 shapely.prepare，重复判定快数倍。
    """
    for idx in idxs:
        other = geoms[idx]
        if other.intersects(cand) and not other.touches(cand):
            return True
        if min_gap > EPS and cand.distance(other) < min_gap - EPS:
            return True
    return False


# ---------------------------------------------------------------------------
# 候选点生成与评分
# ---------------------------------------------------------------------------

def _candidate_points(boxes: list, reflex: list,
                      sheet_w: float, sheet_h: float,
                      pw: float, ph: float,
                      min_gap: float = 0.0) -> list:
    """生成候选左下角位置（已按包围盒可行性过滤）"""
    xs = {0.0, sheet_w - pw}
    ys = {0.0, sheet_h - ph}
    for (x0, y0, x1, y1) in boxes:
        xs.add(x1 + min_gap)          # 候选左边贴已放零件右边 + gap
        xs.add(x0 - pw - min_gap)     # 候选右边贴已放零件左边 - gap
        ys.add(y1 + min_gap)          # 候选底边贴已放零件顶边 + gap
        ys.add(y0 - ph - min_gap)     # 候选顶边贴已放零件底边 - gap
    rights = sorted({b[2] + min_gap for b in boxes})
    tops = sorted({b[3] + min_gap for b in boxes})

    pts = set()
    for x in xs:
        pts.add((x, 0.0))
    for y in ys:
        pts.add((0.0, y))
    # 右边 × 顶边 网格：行/列对齐的主力候选
    for x in rights:
        for y in tops:
            pts.add((x, y))
    # 凹角锚定：候选包围盒四角对准已放零件的凹角，利用 L 形缺口
    for (vx, vy) in reflex:
        pts.add((vx, vy))
        pts.add((vx - pw, vy))
        pts.add((vx, vy - ph))
        pts.add((vx - pw, vy - ph))

    out = []
    for (x, y) in pts:
        if x < -EPS or y < -EPS:
            continue
        if x + pw > sheet_w + EPS or y + ph > sheet_h + EPS:
            continue
        out.append((x, y))
    return out


def _primary_key(mode: str, x: float, y: float, pw: float, ph: float):
    """候选点粗排序键（决定碰撞检测的遍历顺序，先检最优方向）"""
    if mode == "col":
        return (x + pw, y)
    return (y + ph, x)      # skyline / contact 统一先压低轮廓


def _contact_len(cb: tuple, boxes: list, sheet_w: float, sheet_h: float,
                 tol: float = 1.0) -> float:
    """候选包围盒与板边 / 已放零件包围盒的贴合边总长度（近似贴紧度）"""
    x0, y0, x1, y1 = cb
    c = 0.0
    if x0 <= tol:
        c += y1 - y0
    if y0 <= tol:
        c += x1 - x0
    if sheet_w - x1 <= tol:
        c += y1 - y0
    if sheet_h - y1 <= tol:
        c += x1 - x0
    for (px0, py0, px1, py1) in boxes:
        if abs(py1 - y0) <= tol:      # 底边贴对方顶边
            c += max(0.0, min(x1, px1) - max(x0, px0))
        if abs(py0 - y1) <= tol:      # 顶边贴对方底边
            c += max(0.0, min(x1, px1) - max(x0, px0))
        if abs(px1 - x0) <= tol:      # 左边贴对方右边
            c += max(0.0, min(y1, py1) - max(y0, py0))
        if abs(px0 - x1) <= tol:      # 右边贴对方左边
            c += max(0.0, min(y1, py1) - max(y0, py0))
    return c


def _full_score(mode: str, cb: tuple, boxes: list,
                sheet_w: float, sheet_h: float) -> tuple:
    """候选最终评分（越小越优）"""
    x0, y0, x1, y1 = cb
    if mode == "col":
        return (x1, y0)
    if mode == "contact":
        return (-_contact_len(cb, boxes, sheet_w, sheet_h), y1, x0)
    return (y1, x0)  # skyline


# ---------------------------------------------------------------------------
# 放置搜索
# ---------------------------------------------------------------------------

def _slide(coords: np.ndarray, rb: tuple, x: float, y: float,
           geoms: list, boxes_arr: np.ndarray | None,
           sheet_w: float, sheet_h: float,
           min_gap: float = 0.0) -> tuple:
    """滑动压实：交替向 -x / -y 方向以递减步长移动，直到贴紧"""
    pw, ph = rb[2] - rb[0], rb[3] - rb[1]
    ox, oy = x - rb[0], y - rb[1]
    for _ in range(2):
        for dx, dy in ((-1.0, 0.0), (0.0, -1.0)):
            step = 1024.0
            while step > 0.25:
                nx, ny = x + dx * step, y + dy * step
                if nx < -EPS or ny < -EPS:
                    step *= 0.5
                    continue
                collides = False
                if boxes_arr is not None:
                    cb = (nx, ny, nx + pw, ny + ph)
                    idxs = _overlap_indices(cb, boxes_arr, min_gap)
                    if idxs.size:
                        cand = _translate_coords(
                            coords, nx - rb[0], ny - rb[1]
                        )
                        collides = _collides_precise(
                            cand, idxs, geoms, min_gap
                        )
                if collides:
                    step *= 0.5
                else:
                    x, y = nx, ny
                    ox, oy = nx - rb[0], ny - rb[1]
    return x, y, _translate_coords(coords, ox, oy)


def _find_placement(part: Part, geoms: list, boxes: list, reflex: list,
                    sheet_w: float, sheet_h: float,
                    mode: str, cache: dict,
                    rotations: tuple = _DEFAULT_ROTATIONS,
                    min_gap: float = 0.0) -> _Placement | None:
    """为单个零件搜索最优放置位置，找不到返回 None"""
    boxes_arr = np.asarray(boxes) if boxes else None
    best = None
    best_score = None

    for rot, rp, rb, coords in _rotation_forms(part, cache, rotations):
        pw, ph = rb[2] - rb[0], rb[3] - rb[1]
        if pw > sheet_w + EPS or ph > sheet_h + EPS:
            continue
        pts = _candidate_points(
            boxes, reflex, sheet_w, sheet_h, pw, ph, min_gap
        )
        pts.sort(key=lambda pt: _primary_key(mode, pt[0], pt[1], pw, ph))

        valid = []
        hit = None
        if boxes_arr is not None and pts:
            cbs = np.asarray([(x, y, x + pw, y + ph) for (x, y) in pts])
            hit = _overlap_matrix(cbs, boxes_arr, min_gap)
            # 需要精确检测的候选统一批量构建多边形（单次 C 调用），
            # 避免逐候选 Polygon() 的 Python 固定开销
            need = [i for i in range(len(pts)) if hit[i].any()]
            cand_polys = (
                shapely.polygons(
                    coords[None, :, :]
                    + np.array(
                        [[pts[i][0] - rb[0], pts[i][1] - rb[1]] for i in need]
                    )[:, None, :]
                )
                if need
                else []
            )
            cand_iter = dict(zip(need, cand_polys))
        for i, (x, y) in enumerate(pts):
            if hit is not None:
                idxs = np.nonzero(hit[i])[0]
                if idxs.size:
                    if _collides_precise(cand_iter[i], idxs, geoms, min_gap):
                        continue
            valid.append((x, y, (x, y, x + pw, y + ph)))
            if len(valid) >= _MAX_VALID_PER_ROT:
                break
        if not valid:
            continue

        for (x, y, cb) in valid:
            score = _full_score(mode, cb, boxes, sheet_w, sheet_h)
            if best_score is None or score < best_score:
                best_score = score
                best = (rot, x, y, rb, coords)

    if best is None:
        return None
    rot, x, y, rb, coords = best
    # 滑动压实（只向 -x/-y 移动，不会变差）
    x, y, cand = _slide(
        coords, rb, x, y, geoms, boxes_arr, sheet_w, sheet_h, min_gap
    )
    return _Placement(part=part, rot=rot, x=x, y=y, poly=cand)


# ---------------------------------------------------------------------------
# 单轮贪心排板
# ---------------------------------------------------------------------------

def _nest_single(parts: list, sheet_w: float, sheet_h: float,
                 sort_key, mode: str, cache: dict,
                 max_sheets: int | None = None,
                 rotations: tuple = _DEFAULT_ROTATIONS,
                 first_part_left_edge: bool = False,
                 min_gap: float = 0.0) -> list | None:
    """单轮贪心：按 sort_key 排序，逐张填满大板。

    max_sheets：大板数量上限，超过则放弃本轮（返回 None）。
    """
    remaining = sorted(parts, key=sort_key)
    sheets = []  # list[list[_Placement]]

    while remaining:
        if max_sheets is not None and len(sheets) >= max_sheets:
            return None
        cur: list[_Placement] = []
        geoms: list = []
        boxes: list = []
        reflex: list = []
        nxt = []

        for part in remaining:
            if not cur and first_part_left_edge:
                pl = _first_part_left_placement(
                    part, sheet_w, sheet_h, cache, rotations
                )
                if pl is None:
                    pl = _find_placement(
                        part, geoms, boxes, reflex, sheet_w, sheet_h,
                        mode, cache, rotations, min_gap
                    )
            else:
                pl = _find_placement(
                    part, geoms, boxes, reflex, sheet_w, sheet_h,
                    mode, cache, rotations, min_gap
                )
            if pl is None:
                nxt.append(part)
                continue
            cur.append(pl)
            shapely.prepare(pl.poly)
            geoms.append(pl.poly)
            boxes.append(pl.poly.bounds)
            reflex.extend(_reflex_vertices(pl.poly))

        if not cur:
            numbers = [p.number for p in remaining]
            raise ValueError(
                f"以下零件无法放入 {sheet_w:.0f}x{sheet_h:.0f} 大板：{numbers}")
        sheets.append(cur)
        remaining = nxt

    return sheets


# ---------------------------------------------------------------------------
# 排序键与多轮配置
# ---------------------------------------------------------------------------

def _dims(part: Part) -> tuple:
    b = part.outer_polygon.bounds
    return b[2] - b[0], b[3] - b[1]


def _make_sort_key(name: str, seed: int):
    if name == "area":
        return lambda p: -p.area
    if name == "short":   # 短边降序：同高度档相邻，自然成行
        return lambda p: (-min(_dims(p)), -max(_dims(p)))
    if name == "long":    # 长边降序：先放超长件
        return lambda p: (-max(_dims(p)), -min(_dims(p)))
    if name == "jitter":  # 面积降序 + 随机扰动，打破排序僵局
        rng = random.Random(seed)
        jitter = {}

        def key(p):
            k = id(p)
            if k not in jitter:
                jitter[k] = rng.uniform(0.9, 1.1)
            return -p.area * jitter[k]
        return key
    raise ValueError(f"未知排序键: {name}")


def _default_configs(base_seed: int = 0) -> list:
    """多轮启动配置：(排序键, 评分模式, 随机种子)"""
    rng = random.Random(base_seed)
    return [
        ("short", "skyline", 0),
        ("short", "col", 0),
        ("area", "skyline", 0),
        ("area", "contact", 0),
        ("long", "col", 0),
        ("long", "skyline", 0),
        ("jitter", "skyline", rng.randrange(1000)),
        ("jitter", "col", rng.randrange(1000)),
        ("jitter", "contact", rng.randrange(1000)),
        ("short", "contact", 0),
    ]


def _sheet_used_area(pls: list) -> float:
    return sum(pl.part.area for pl in pls)


def _concentration(sheets_pl: list) -> float:
    """填充集中度：各板已用面积平方和。越大说明填充越向少数板集中，
    空板/半空板越多，越容易整板释放。"""
    return sum(_sheet_used_area(s) ** 2 for s in sheets_pl)


def _weakest_sheet_area(sheets_pl: list) -> float:
    """最弱板（已用面积最小的一张）的已用面积。

    板数相同的两个布局总浪费相同（总零件面积固定），所以"最弱板更轻"并不浪费
    材料，而是代表回看更容易把它并掉——作为尾板可并性的代理指标。
    """
    return placement_weakest_sheet_area(sheets_pl)


def _placement_non_guillotine_sheets(sheets_pl: list) -> int:
    """Count sheets whose part bounding boxes cannot be straight-sliced.

    This is a manufacturing-oriented tie-breaker, never a material-saving
    veto: sheet count remains the first key.  The bounding-box test is
    conservative for irregular parts and matches the public manufacturing
    metric reported after post-processing.
    """
    return placement_non_guillotine_sheets(sheets_pl)


def _layout_key(
    sheets_pl: list,
    *,
    manufacture_score: float | None = None,
    compact: float | None = None,
    saw_key: tuple[float, ...] | None = None,
    sheet_width: float | None = None,
    sheet_height: float | None = None,
    saw_clearance_mm: float | None = None,
    rule: RuleVersion | None = None,
) -> tuple:
    """V1 布局择优键；统一委托 ``nesting_policy`` 计算。

    顺序由任务固定的 ``RuleVersion`` 决定。未给板尺寸时省略出材率和自动
    制造评分，仅保留旧调用可用的板数/尾板/紧凑度等指标。
    """
    return score_bridge_placements(
        sheets_pl,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        saw_clearance_mm=saw_clearance_mm,
        saw_key=saw_key,
        manufacture_score=manufacture_score,
        compact=compact,
        rule=rule,
    ).key


def _balance_to_target_sheets(
    sheets_pl: list,
    target_sheet_count: int,
    *,
    sheet_width: float,
    sheet_height: float,
    rule: RuleVersion | None,
) -> list:
    """Split a legal layout into an exact, more uniform sheet count.

    Splitting only selects subsets of placements already proven to fit on one
    sheet and keeps their coordinates unchanged.  The operation therefore
    cannot introduce overlaps or boundary violations.  Candidate splits are
    ordered by the R1 uniform-mode objective: utilization spread, part-count
    spread, then the active process policy key.
    """
    if target_sheet_count < 1:
        raise ValueError("target_sheet_count must be positive")
    groups = [list(sheet) for sheet in sheets_pl]
    placed = sum(len(group) for group in groups)
    if len(groups) > target_sheet_count:
        raise RuntimeError(
            "固定板数不可满足：最少需要 "
            f"{len(groups)} 张，目标只有 {target_sheet_count} 张。"
        )
    if target_sheet_count > placed:
        raise RuntimeError(
            "固定板数不可满足：目标 "
            f"{target_sheet_count} 张超过零件数 {placed}，会产生空板。"
        )
    sheet_area = float(sheet_width) * float(sheet_height)
    if sheet_area <= 0:
        raise ValueError("sheet area must be positive")

    def objective(candidate: list[list]) -> tuple:
        utilizations = [
            sum(float(pl.poly.area) for pl in group) / sheet_area
            if group
            else 0.0
            for group in candidate
        ]
        counts = [len(group) for group in candidate]
        utilization_spread = (
            max(utilizations) - min(utilizations) if utilizations else 0.0
        )
        count_spread = max(counts) - min(counts) if counts else 0
        return (
            round(utilization_spread, 12),
            count_spread,
            _layout_key(
                candidate,
                sheet_width=sheet_width,
                sheet_height=sheet_height,
                rule=rule,
            ),
        )

    while len(groups) < target_sheet_count:
        best_candidate: list[list] | None = None
        best_key: tuple | None = None
        for index, group in enumerate(groups):
            if len(group) < 2:
                continue
            # Full bipartitions for normal sheets.  Large sheets use a
            # deterministic single-item peel plus a balanced half split so the
            # operation remains bounded on very large orders.
            partitions: list[list] = []
            if len(group) <= 12:
                size = len(group)
                for mask in range(1, (1 << size) - 1):
                    left = [
                        group[pos]
                        for pos in range(size)
                        if mask & (1 << pos)
                    ]
                    right = [
                        group[pos]
                        for pos in range(size)
                        if not (mask & (1 << pos))
                    ]
                    # Avoid evaluating a split and its mirrored duplicate.
                    if left[0] is not group[0]:
                        partitions.append([left, right])
            else:
                ordered = sorted(
                    group,
                    key=lambda pl: (
                        -float(pl.poly.area),
                        str(getattr(pl.part, "number", "")),
                    ),
                )
                partitions.append([[ordered[0]], ordered[1:]])
                half = len(ordered) // 2
                partitions.append([ordered[:half], ordered[half:]])
            for split in partitions:
                if not split[0] or not split[1]:
                    continue
                candidate = [
                    *(
                        list(existing)
                        for existing in groups[:index]
                    ),
                    list(split[0]),
                    list(split[1]),
                    *(list(existing) for existing in groups[index + 1 :]),
                ]
                if len(candidate) != len(groups) + 1:
                    continue
                key = objective(candidate)
                if best_key is None or key < best_key:
                    best_key = key
                    best_candidate = candidate
        if best_candidate is None:
            raise RuntimeError(
                f"无法把排板结果均匀拆分为 {target_sheet_count} 张非空大板。"
            )
        groups = best_candidate
    return groups


# 大邻域搜索的确定性预算：迭代数与连续无改进轮数优先，墙钟预算退化为护栏。
_LNS_DEFAULT_ITERATIONS = 40
_LNS_DEFAULT_PATIENCE = 12

# 桥切排板算法版本：任何影响布局结果的逻辑改动都要 bump，
# 认证确定性模式把它写进 NestingRequest 快照（digest 血缘），
# 同一版本 + 同一输入 + 同一依赖环境 ⇒ 结果逐位一致。
ALGORITHM_VERSION = "bridge-2026-12-17.1"


def _sheet_outer_area(pls: list) -> float:
    """一张板上零件的**外包络**面积和。

    压缩可行性必须用外包络：孔洞不占板面，而 `part.area` 是扣洞后的净面积
    （报告里的出材率用它）。CGR45 上两者差 12%（235.9 vs 210.1 m²），
    用净面积做可行性判断会高估能塞进去的量。
    """
    return sum(pl.poly.area for pl in pls)


# 显式压缩重排（P1，2026-10-14）：
# 把 k 张填充最低的板联合重排进 k-1 张。k 必须够大——压缩 k 张到 k-1 张需要
# Σ外包络 / ((k-1)·板面积) ≤ fill_cap，满板布局上 k=2/3 在算术上就不可能
# （CGR45 50 张布局：k=2 需 135%、k=3 需 103%，k=4 才降到 92%）。
_COMPRESS_SUBSET_SIZES = (4, 6, 8)
# 重排后 (k-1) 张板的平均外包络填充乐观上限（实测单板最高 96.8%）。
_COMPRESS_FILL_CAP = 0.95
_COMPRESS_SORT_MODES = (
    ("area", "skyline"), ("short", "contact"), ("long", "col"),
    ("area", "col"), ("short", "skyline"), ("area", "contact"),
)


def _subset_selections(sheets_pl: list, k: int, seed: int) -> list[list[int]]:
    """给出若干种"选哪 k 张板一起重排"的方案（都确定性）。

    只用"填充最低的 k 张"不够：那些板往往装着最大的件，凑在一起反而塞不进 k-1 张。
    所以另外给两种互补的组合——

    - ``parts``：最弱板 + 零件数最多的 k-1 张（零件多、粒度细，容易嵌合）；
    - ``mixed``：最弱板 + 由固定种子随机挑的 k-1 张（探索不同搭配）。
    """
    n = len(sheets_pl)
    k = min(k, n)
    fill_order = sorted(range(n), key=lambda i: _sheet_outer_area(sheets_pl[i]))
    weakest = fill_order[0]
    selections = [fill_order[:k]]

    by_parts = sorted(range(n), key=lambda i: (-len(sheets_pl[i]), i))
    parts_sel = [weakest] + [i for i in by_parts if i != weakest][:k - 1]
    if sorted(parts_sel) != sorted(selections[0]):
        selections.append(sorted(parts_sel))

    rng = random.Random(seed * 1000 + k)
    pool = [i for i in range(n) if i != weakest]
    if len(pool) >= k - 1:
        mixed = [weakest] + rng.sample(pool, k - 1)
        if sorted(mixed) not in [sorted(s) for s in selections]:
            selections.append(sorted(mixed))
    return selections


def _compress_sheets(sheets_pl: list, sheet_w: float, sheet_h: float,
                     cache: dict, *, rotations: tuple = _DEFAULT_ROTATIONS,
                     min_gap: float = 0.0, first_part_left_edge: bool = False,
                     subset_sizes=_COMPRESS_SUBSET_SIZES,
                     fill_cap: float = _COMPRESS_FILL_CAP,
                     beam_width: int = 150,
                     beam_part_cap: int = 60,
                     stats: dict | None = None,
                     rule: RuleVersion | None = None) -> list:
    """显式压缩：把 k 张最低填充板**联合重排进 k-1 张**（硬上限）。

    与 LNS 里那次"顺带压缩"的区别：`_lns_improve` 的判定是 `len(got) <= k`，
    并不要求少一张板，所以满板布局上几乎不会发生；这里用
    `_nest_single(max_sheets=k-1)` 硬性要求塞进 k-1 张（装不下返回 None），
    并且先用外包络面积算术筛掉不可能的 k。

    代价可控：子集只有 k 张板的零件（CGR45 上 k=8 约 32 件），每个候选
    排序×模式组合一次 `_nest_single`；`first_part_left_edge` 约束下跳过
    （重排会破坏"首件贴左边缘"）。

    "塞进 k-1 张"是硬可行性问题，贪心很弱（CGR45 上 18 组全失败），
    所以每组子集还会用子集**束搜索**再试一次：束搜索对小子集能做接近最优的
    分组，且天然会尽量少开板，`len(got) <= k-1` 即压缩成功。

    ``beam_part_cap``：子集零件数超过它时**不做束搜索兜底**（只跑贪心）。
    大图上子集会很大——东莞奥特莱斯2（1109 件 / 53 张板，每板约 21 件）k=8 的子集
    接近 170 件，束搜索要跑好几分钟且基本不会成功。确定性上限，但必须设，
    否则这个默认开启的通道会在大单上失控。
    """
    stats_state = {"attempts": 0, "accepted": 0, "skipped_area": 0,
                   "beam_skipped_large": 0}
    t0 = time.time()
    if not first_part_left_edge:
        from src.beam_nesting import beam_layout

        sheet_area = sheet_w * sheet_h
        while True:
            order = sorted(range(len(sheets_pl)),
                           key=lambda i: _sheet_outer_area(sheets_pl[i]))
            progressed = False
            current_key = _layout_key(
                sheets_pl,
                sheet_width=sheet_w,
                sheet_height=sheet_h,
                rule=rule,
            )
            for k in subset_sizes:
                if k > len(sheets_pl):
                    continue
                for sel in _subset_selections(sheets_pl, k, seed=0):
                    area = sum(_sheet_outer_area(sheets_pl[i]) for i in sel)
                    if area > (k - 1) * sheet_area * fill_cap:
                        stats_state["skipped_area"] += 1
                        continue
                    sub = [pl.part for i in sel for pl in sheets_pl[i]]
                    sel_set = set(sel)
                    remaining = [
                        pl
                        for i, pl in enumerate(sheets_pl)
                        if i not in sel_set
                    ]
                    best_candidate = None
                    best_candidate_key = None
                    for sort_name, mode in _COMPRESS_SORT_MODES:
                        stats_state["attempts"] += 1
                        res = _nest_single(
                            sub,
                            sheet_w,
                            sheet_h,
                            _make_sort_key(sort_name, 0),
                            mode,
                            cache,
                            max_sheets=k - 1,
                            rotations=rotations,
                            min_gap=min_gap,
                        )
                        if res is None or sum(len(s) for s in res) != len(sub):
                            continue
                        candidate = remaining + res
                        candidate_key = _layout_key(
                            candidate,
                            sheet_width=sheet_w,
                            sheet_height=sheet_h,
                            rule=rule,
                        )
                        if (
                            best_candidate_key is None
                            or candidate_key < best_candidate_key
                        ):
                            best_candidate_key = candidate_key
                            best_candidate = candidate
                    # 束搜索兜底：贪心装不下不代表装不下
                    if len(sub) > beam_part_cap:
                        stats_state["beam_skipped_large"] += 1
                    else:
                        stats_state["attempts"] += 1
                        try:
                            got = beam_layout(
                                sub,
                                sheet_w,
                                sheet_h,
                                cache,
                                beam_width=beam_width,
                                rotations=rotations,
                                min_gap=min_gap,
                                candidate_key=lambda layout: _layout_key(
                                    layout,
                                    sheet_width=sheet_w,
                                    sheet_height=sheet_h,
                                    rule=rule,
                                ),
                            )
                        except ValueError:
                            got = None
                        if got is not None and len(got) <= k - 1:
                            candidate = remaining + got
                            candidate_key = _layout_key(
                                candidate,
                                sheet_width=sheet_w,
                                sheet_height=sheet_h,
                                rule=rule,
                            )
                            if (
                                best_candidate_key is None
                                or candidate_key < best_candidate_key
                            ):
                                best_candidate_key = candidate_key
                                best_candidate = candidate
                    if (
                        best_candidate is not None
                        and best_candidate_key is not None
                        and best_candidate_key < current_key
                    ):
                        sheets_pl = best_candidate
                        stats_state["accepted"] += 1
                        progressed = True
                        break
                if progressed:
                    break
            if not progressed:
                break
    if stats is not None:
        stats.update({
            "compress_attempts": stats_state["attempts"],
            "compress_accepted": stats_state["accepted"],
            "compress_skipped_by_area": stats_state["skipped_area"],
            "compress_beam_skipped_large": stats_state["beam_skipped_large"],
            "compress_seconds": round(time.time() - t0, 3),
            "compress_left_edge_skipped": bool(first_part_left_edge),
        })
    return sheets_pl


def _lns_improve(sheets_pl: list, sheet_w: float, sheet_h: float,
                 cache: dict, budget_s: float = 40.0,
                 seed: int = 0, progress=None,
                 rotations: tuple = _DEFAULT_ROTATIONS,
                 first_part_left_edge: bool = False,
                 min_gap: float = 0.0,
                 warm_start: list | None = None,
                 sub_beam_width: int | None = 150,
                 max_iterations: int | None = _LNS_DEFAULT_ITERATIONS,
                 patience: int | None = _LNS_DEFAULT_PATIENCE,
                 saw_clearance_mm: float | None = None,
                 stats: dict | None = None,
                 rule: RuleVersion | None = None) -> list:
    """大邻域搜索：反复拆除利用率偏低的若干张板并重排，
    同数重排提升填充集中度（中性移动），偶尔直接压缩板数。

    子问题求解器（sub_beam_width 非 None 且子集不超过 _LNS_BEAM_MAX_PARTS
    件时）用逐板束搜索 beam_layout：贪心 _nest_single 只能按固定排序
    一趟摆放，几乎找不到跨板重排机会（CGR45 上 LNS 曾 180s 零收益）；
    束搜索对小子集能做接近最优的分组，是压缩板数的实际杠杆。
    束搜索结果是确定性的，按子集签名缓存避免重复求解。

    预算口径（2026-10-14）：``max_iterations`` 与 ``patience`` 是主控且确定；
    ``budget_s`` 降级为墙钟护栏，触发时在 ``stats`` 里标记
    ``lns_budget_exhausted``，表示本次结果不再保证同输入同输出。"""
    from src.beam_nesting import beam_layout

    rng = random.Random(seed)
    sheet_area = sheet_w * sheet_h
    active_rule = resolve_rule(rule)

    def candidate_key(layout: list) -> tuple:
        return _layout_key(
            layout,
            sheet_width=sheet_w,
            sheet_height=sheet_h,
            saw_clearance_mm=saw_clearance_mm,
            rule=active_rule,
        )

    cur = warm_start if warm_start is not None else sheets_pl
    cur_key = candidate_key(cur)
    best, best_key = cur, cur_key
    t0 = time.time()
    it = 0
    dry = 0
    budget_hit = False
    beam_cache: dict = {}

    while True:
        if max_iterations is not None and it >= max_iterations:
            break
        if patience is not None and dry >= patience:
            break
        if budget_s is not None and budget_s > 0 and time.time() - t0 >= budget_s:
            budget_hit = True
            break
        it += 1
        n = len(cur)
        k = min(rng.choice((2, 3, 3, 4, 4, 5, 6, 8)), n)
        # 偏向选取利用率低的板：最差板 + 从较差的一半中随机
        order = sorted(range(n), key=lambda i: _sheet_used_area(cur[i]))
        pool = order[:max(k * 2, 6)]
        sel = sorted(rng.sample(pool, min(k, len(pool))))
        sel_set = set(sel)
        sub = [pl.part for i in sel for pl in cur[i]]
        sub_area = sum(p.area for p in sub)

        res = None
        use_beam = sub_beam_width and len(sub) <= _LNS_BEAM_MAX_PARTS
        if use_beam:
            sig = tuple(sorted(id(p) for p in sub))
            got = beam_cache.get(sig, False)
            if got is False:
                sub = sorted(sub, key=lambda p: p.number)
                try:
                    got = beam_layout(
                        sub, sheet_w, sheet_h, cache,
                        beam_width=sub_beam_width, rotations=rotations,
                        min_gap=min_gap,
                        candidate_key=candidate_key)
                except ValueError:
                    got = None
                beam_cache[sig] = got
            if got is not None and len(got) <= k:
                res = got
        else:
            sort_name = rng.choice(("area", "short", "long", "jitter"))
            mode = rng.choice(("skyline", "col", "contact"))
            sort_key = _make_sort_key(sort_name, rng.randrange(1000))

            # 30% 概率尝试压缩板数（面积可行时）
            if rng.random() < 0.3 and sub_area <= (k - 1) * sheet_area:
                res = _nest_single(sub, sheet_w, sheet_h, sort_key, mode,
                                   cache, max_sheets=k - 1,
                                   rotations=rotations,
                                   first_part_left_edge=first_part_left_edge,
                                   min_gap=min_gap)
            if res is None:
                res = _nest_single(sub, sheet_w, sheet_h, sort_key, mode,
                                   cache, max_sheets=k,
                                   rotations=rotations,
                                   first_part_left_edge=first_part_left_edge,
                                   min_gap=min_gap)
        if res is None:
            dry += 1
            continue

        new = [s for i, s in enumerate(cur) if i not in sel_set] + res
        new_key = candidate_key(new)
        improved = False
        if new_key < cur_key:
            cur, cur_key = new, new_key
            if new_key < best_key:
                best, best_key = new, new_key
                improved = True
        dry = 0 if improved else dry + 1
        if progress and it % 20 == 0:
            progress(it, len(best))

    if stats is not None:
        stats.update({
            "lns_iterations": it,
            "lns_dry_rounds": dry,
            "lns_seconds": round(time.time() - t0, 3),
            "lns_budget_exhausted": budget_hit,
            "lns_max_iterations": max_iterations,
            "lns_patience": patience,
        })
    return best


# ---------------------------------------------------------------------------
# 结果组装与校验
# ---------------------------------------------------------------------------

def _materialize(sheets_pl: list, sheet_w: float, sheet_h: float,
                 thickness: float, unit: str, total_parts: int) -> NestingResult:
    """将内部放置记录转换为 NestingResult（Part 副本带最终几何）"""
    sheets = []
    for i, pls in enumerate(sheets_pl, start=1):
        sheet = Sheet(index=i, width=sheet_w, height=sheet_h,
                      thickness=thickness)
        for pl in pls:
            part = pl.part
            outer = part.outer_polygon
            origin = (outer.centroid.x, outer.centroid.y)
            # 与搜索一致的刚体变换：先绕质心旋转，再平移到目标包围盒
            if pl.rot:
                r_outer = affinity.rotate(outer, pl.rot, origin=origin)
            else:
                r_outer = outer
            ox = pl.x - r_outer.bounds[0]
            oy = pl.y - r_outer.bounds[1]

            def tf(g):
                g2 = affinity.rotate(g, pl.rot, origin=origin) if pl.rot else g
                return affinity.translate(g2, xoff=ox, yoff=oy)

            label_pt = tf(Point(part.label_position))
            placed = Part(
                id=part.id,
                number=part.number,
                polygon=tf(part.polygon),
                # reuse exact collision geometry to avoid float sliver overlap
                outer_polygon=pl.poly,
                holes=[tf(h) for h in part.holes],
                original_number=part.original_number,
                material_group=part.material_group,
                packing_group=part.packing_group,
                material_column=part.material_column,
                group_id=part.group_id,
                area=part.area,
                label_position=(label_pt.x, label_pt.y),
                outer_handle=part.outer_handle,
                hole_handles=list(part.hole_handles or []),
                closure_gap=part.closure_gap,
                # 源曲线谱原样带着走；落位坐标在写出时按
                # source_outer_polygon + placement_rot + 当前外包框反推。
                outer_shape=part.outer_shape,
                outer_arcs=list(part.outer_arcs or []),
                hole_shapes=list(part.hole_shapes or []),
                outer_polyline=part.outer_polyline,
                outer_curve=part.outer_curve,
                acis_curve_source=part.acis_curve_source,
                acis_region_handle=part.acis_region_handle,
                source_outer_polygon=part.outer_polygon,
                placement_rot=float(pl.rot or 0.0),
                allowed_rotations=part.allowed_rotations,
            )
            sheet.parts.append(placed)
        sheets.append(sheet)

    tpa = sum(pl.part.area for pls in sheets_pl for pl in pls)
    tsa = sum(s.total_area for s in sheets)
    return NestingResult(sheets=sheets, unit=unit, total_parts=total_parts,
                         total_sheets=len(sheets), total_part_area=tpa,
                         total_sheet_area=tsa)


def validate_nesting(result: NestingResult, sheet_w: float, sheet_h: float,
                     tol: float = 0.01, min_gap: float = 0.0) -> list:
    """精确校验排板结果：边界包含 + 两两面积重叠 + 最小间距。返回违规信息列表（空 = 通过）"""
    errors = []
    for sheet in result.sheets:
        polys = [p.outer_polygon for p in sheet.parts]
        nums = [p.number for p in sheet.parts]
        for num, poly in zip(nums, polys):
            b = poly.bounds
            if b[0] < -tol or b[1] < -tol or \
               b[2] > sheet_w + tol or b[3] > sheet_h + tol:
                errors.append(f"Sheet {sheet.index}: {num} 超出大板边界")
        for i in range(len(polys)):
            for j in range(i + 1, len(polys)):
                area = polys[i].intersection(polys[j]).area
                if area > 1e-6 and shapely.relate_pattern(
                        polys[i], polys[j], _OVERLAP_PATTERN):
                    errors.append(
                        f"Sheet {sheet.index}: {nums[i]} 与 {nums[j]} "
                        f"重叠 {area:.1f} mm²")
                elif min_gap > EPS and \
                        polys[i].distance(polys[j]) < min_gap - GAP_TOL:
                    gap = polys[i].distance(polys[j])
                    errors.append(
                        f"Sheet {sheet.index}: {nums[i]} 与 {nums[j]} "
                        f"间距 {gap:.3f} mm < 最小间距 {min_gap:.1f} mm")
    return errors


def _compactness(result: NestingResult) -> float:
    """紧凑度：各板最高占用点之和，越小越好（用于同板数时择优）"""
    return sum(
        max(
            (float(p.outer_polygon.bounds[3]) for p in sheet.parts),
            default=0.0,
        )
        for sheet in result.sheets
    )


def _placement_edge_score(sheets_pl: list, sheet_w: float, sheet_h: float,
                          tol: float = 1.0) -> float:
    """零件外轮廓与板边贴靠总长度。"""
    return placement_edge_score(
        sheets_pl,
        sheet_w,
        sheet_h,
        tol=tol,
    )


def _placement_through_cut_score(sheets_pl: list,
                                 snap_tol: float = 2.0) -> float:
    """同板内共线直边的对齐总长度，用于评估一刀通切潜力。"""
    return placement_through_cut_score(
        sheets_pl,
        snap_tol=snap_tol,
    )


def _placement_manufacturability_score(sheets_pl: list,
                                       sheet_w: float,
                                       sheet_h: float) -> float:
    """靠边 + 通切 综合制造评分，越大越好。"""
    return placement_manufacturability_score(
        sheets_pl,
        sheet_w,
        sheet_h,
    )


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def nest_parts(parts: list, sheet_width: float, sheet_height: float,
               sheet_thickness: float, unit: str = "metric",
               configs: list | None = None,
               improve_budget: float = 180.0,
               trials: int = 1,
               seed: int = 0,
               rotations: tuple = _DEFAULT_ROTATIONS,
               first_part_left_edge: bool = False,
               min_gap: float = 0.0,
               min_sheets: int | None = None,
               target_sheet_count: int | None = None,
               beam: bool = True,
               beam_width: int = 1000,
               progress=None,
               improve_iterations: int | None = None,
               improve_patience: int | None = None,
               compress: bool = True,
               rect_fast: bool = True,
               beam_budget: float | None = None,
               pattern_reuse: int = 4,
               stats: dict | None = None,
               saw_clearance_mm: float | None = None,
               certified: bool = False,
               rule: RuleVersion | None = None) -> NestingResult:
    """排板主入口：多轮贪心 + 多次试验取最优。

    configs：可选，自定义 [(排序键, 评分模式, 种子)] 列表；
    improve_budget：大邻域搜索的时间预算（秒），设 0 可关闭；
    beam：启用逐板最佳填充束搜索（见 src/beam_nesting.py），
    与贪心配置同台竞争取最优；first_part_left_edge 约束下自动跳过；
    beam_width：束搜索每层保留的布局数，越大越优越慢；
    trials：独立试验次数（每次不同随机种子），取最优；
    seed：随机种子基数，保证可复现；
    progress：可选回调 fn(当前轮次, 总轮次, 当前最优板数)；
    improve_iterations / improve_patience：LNS 的确定性预算（None 用默认值）；
    compress：LNS 之后做一次"多板联合重排压缩"（把 k 张最低填充板重排进 k-1 张，
    见 `_compress_sheets`）；`--no-compress` 可关闭；
    stats：可选 dict，回填本次运行的确定性诊断（迭代数/是否吃到墙钟护栏）。

    beam_budget：束搜索的时间上限（秒）。None=沿用 improve_budget；
    ≤0=不限（跑完整束搜索，质量最好但最慢）；
    pattern_reuse：板型复用上限（一张板排完后同配方可复制几张，含原板）；
    certified：认证确定性模式。开启后所有墙钟分支全部解除（束搜索不限时、
    多板尾解无 deadline、LNS 只受 max_iterations/patience 控制），
    同输入同环境必得同结果；若运行中仍触发任何墙钟截断标志，
    直接抛错（fail closed），绝不交付"不可复现却自称认证"的结果。
    探索性模式（默认）行为不变：墙钟预算仍在，stats 里记录是否被截断。
    rect_fast：全部零件近似矩形（bbox 填充率 ≥0.98）时，先走矩形快通道
    （尺寸档 + 行/列 guillotine 模式 + 束搜索，见 src/rect_nesting.py），
    命中即直接返回（毫秒级、版式可桥切，跳过贪心/束搜索/LNS/压缩）。
    ``--no-rect-fast`` 可关闭。
    """
    best_result = None
    best_key = None
    best_pl_global = None
    cache: dict = {}
    active_rule = resolve_rule(rule)
    if stats is not None:
        stats["strategy_policy_id"] = (
            active_rule.strategy_policy_for("bridge").policy_id
        )

    def _policy_layout_key(layout: list) -> tuple:
        return _layout_key(
            layout,
            sheet_width=sheet_width,
            sheet_height=sheet_height,
            saw_clearance_mm=saw_clearance_mm,
            rule=active_rule,
        )

    if certified and stats is not None:
        stats["certified_mode"] = True

    if rect_fast and not first_part_left_edge and min_gap <= 0:
        from src.rect_nesting import (
            rect_fast_layout,
            rectangles_are_guillotine,
        )
        from src.beam_nesting import beam_layout
        from src.rect_pattern_optimizer import optimize_pattern_counts

        rect_pl = rect_fast_layout(
            parts, sheet_width, sheet_height,
            rotations=rotations, min_gap=min_gap,
        )
        if rect_pl is not None:
            fixed_orientation = not any(
                abs(float(angle) % 360.0 - 90.0) <= 1e-9
                or abs(float(angle) % 360.0 - 270.0) <= 1e-9
                for angle in rotations
            )
            if stats is not None:
                stats["rect_fast_path"] = True
                stats["rect_fast_sheets"] = len(rect_pl)
                rect_fast_non_guillotine_sheets = 0
                for sheet in rect_pl:
                    rectangles = [
                        (
                            placement.poly.bounds[0],
                            placement.poly.bounds[1],
                            placement.poly.bounds[2]
                            - placement.poly.bounds[0],
                            placement.poly.bounds[3]
                            - placement.poly.bounds[1],
                        )
                        for placement in sheet
                    ]
                    if not rectangles_are_guillotine(rectangles):
                        rect_fast_non_guillotine_sheets += 1
                stats["rect_fast_guillotine_cuttable"] = (
                    rect_fast_non_guillotine_sheets == 0
                )
                stats["rect_fast_non_guillotine_sheets"] = (
                    rect_fast_non_guillotine_sheets
                )
                stats["rect_fast_fixed_orientation"] = fixed_orientation
                # rect_fast 通道无任何墙钟/随机分支，天然确定。
                stats["certified"] = bool(certified)
            if progress:
                progress(1, 2 if beam else 1, len(rect_pl))

            candidates = [("rect_fast", rect_pl)]
            if beam:
                if certified:
                    beam_time_limit = None
                elif beam_budget is None:
                    beam_time_limit = (
                        improve_budget
                        if improve_budget and improve_budget > 0
                        else None
                    )
                else:
                    beam_time_limit = (
                        beam_budget if beam_budget > 0 else None
                    )

                def _rect_beam_greedy_fallback(remaining):
                    return _nest_single(
                        remaining,
                        sheet_width,
                        sheet_height,
                        _make_sort_key("area", 0),
                        "skyline",
                        cache,
                        rotations=rotations,
                        first_part_left_edge=first_part_left_edge,
                        min_gap=min_gap,
                    )

                beam_pl = beam_layout(
                    parts,
                    sheet_width,
                    sheet_height,
                    cache,
                    beam_width=beam_width,
                    rotations=rotations,
                    min_gap=min_gap,
                    time_budget_s=beam_time_limit,
                    greedy_fallback=_rect_beam_greedy_fallback,
                    pattern_reuse=pattern_reuse,
                    reuse_min_fill=0.65 if fixed_orientation else 0.80,
                    stats=stats,
                    certified=certified,
                    candidate_key=_policy_layout_key,
                )
                candidates.append(("beam", beam_pl))
                if stats is not None:
                    stats["beam_competed_with_rect_fast"] = True
                    stats["beam_sheets"] = len(beam_pl)

            if fixed_orientation and len(parts) >= 64:
                pattern_optimization = optimize_pattern_counts(
                    parts,
                    [layout for _name, layout in candidates],
                    time_limit_s=None if certified else 5.0,
                )
                if pattern_optimization is not None:
                    candidates.append(
                        ("pattern_integer", pattern_optimization.placements)
                    )
                    if stats is not None:
                        stats["pattern_integer_available"] = True
                        stats["pattern_integer_sheets"] = (
                            pattern_optimization.objective_sheets
                        )
                        stats["pattern_integer_candidates"] = (
                            pattern_optimization.candidate_patterns
                        )
                        stats["pattern_integer_selected_patterns"] = (
                            pattern_optimization.selected_patterns
                        )

            selected_name, selected_pl = min(
                candidates,
                key=lambda item: _layout_key(
                    item[1],
                    sheet_width=sheet_width,
                    sheet_height=sheet_height,
                    saw_clearance_mm=saw_clearance_mm,
                    rule=active_rule,
                ),
            )
            if stats is not None:
                stats["selected_layout_path"] = selected_name
                stats["rect_fast_selected"] = selected_name == "rect_fast"
                stats["pattern_integer_selected"] = (
                    selected_name == "pattern_integer"
                )
                selected_non_guillotine = 0
                for sheet in selected_pl:
                    rectangles = [
                        (
                            placement.poly.bounds[0],
                            placement.poly.bounds[1],
                            placement.poly.bounds[2]
                            - placement.poly.bounds[0],
                            placement.poly.bounds[3]
                            - placement.poly.bounds[1],
                        )
                        for placement in sheet
                    ]
                    if not rectangles_are_guillotine(rectangles):
                        selected_non_guillotine += 1
                stats["guillotine_cuttable"] = (
                    selected_non_guillotine == 0
                )
                stats["non_guillotine_sheets"] = (
                    selected_non_guillotine
                )
            placed_count = sum(len(sheet) for sheet in selected_pl)
            if placed_count != len(parts):
                raise RuntimeError(
                    f"排板结果零件不完整：输入 {len(parts)} 件，"
                    f"输出只有 {placed_count} 件——引擎缺陷，请报告。"
                )
            if certified and stats is not None:
                hazards = [
                    flag for flag in (
                        "beam_budget_exhausted",
                        "multi_tail_timeout",
                    )
                    if stats.get(flag)
                ]
                if hazards:
                    raise RuntimeError(
                        "认证确定性模式触发了墙钟截断标志 "
                        f"{hazards}：结果不可复现，请报告。"
                    )
            if progress:
                progress(2 if beam else 1, 2 if beam else 1,
                         len(selected_pl))
            result = _materialize(
                selected_pl,
                sheet_width,
                sheet_height,
                sheet_thickness,
                unit,
                len(parts),
            )
            errors = validate_nesting(
                result,
                sheet_width,
                sheet_height,
                min_gap=min_gap,
            )
            if errors:
                raise RuntimeError(
                    "排板结果校验失败：" + "; ".join(errors)
                )
            return result

    if configs is None and beam and len(parts) > _LARGE_ORDER_GREEDY_MAX_PARTS:
        # 大单：贪心只留一套兜底，主力交给束搜索
        configs = [("short", "skyline", 0)]
        if stats is not None:
            stats["greedy_configs_used"] = 1
    for trial in range(trials):
        trial_seed = seed + trial
        trial_configs = _default_configs(trial_seed) if configs is None else configs
        best_pl = None
        trial_best_key = None

        for i, (sort_name, mode, cfg_seed) in enumerate(trial_configs, start=1):
            sort_key = _make_sort_key(sort_name, cfg_seed)
            sheets_pl = _nest_single(parts, sheet_width, sheet_height,
                                     sort_key, mode, cache,
                                     rotations=rotations,
                                     first_part_left_edge=first_part_left_edge,
                                     min_gap=min_gap)
            key = _layout_key(
                sheets_pl,
                sheet_width=sheet_width,
                sheet_height=sheet_height,
                saw_clearance_mm=saw_clearance_mm,
                rule=active_rule,
            )
            if trial_best_key is None or key < trial_best_key:
                trial_best_key = key
                best_pl = sheets_pl
            total_cfgs = trials * len(trial_configs)
            cur = i + trial * len(trial_configs)
            if progress:
                progress(cur, total_cfgs, best_key[0] if best_key else None)

        if beam and not first_part_left_edge:
            from src.beam_nesting import beam_layout
            # 束搜索本身也必须受预算约束：此前这里没传 time_budget_s，
            # 束搜索会无上限地跑（2026-10-20 酒店 332 件、束宽 1000 跑了 35
            # 分钟无输出）。超出预算后由 greedy_fallback 收尾，结果仍完整。
            # 认证模式：束搜索永不限时（fixed beam_width 下搜索本身确定）。
            if certified:
                beam_time_limit = None
            elif beam_budget is None:
                beam_time_limit = (improve_budget
                                   if improve_budget and improve_budget > 0
                                   else None)
            else:
                # 显式给 0 或负数 = 不限时（质量优先）
                beam_time_limit = (beam_budget if beam_budget > 0 else None)

            def _beam_greedy_fallback(remaining):
                # 束搜索超预算后的收尾：必须用确定性贪心把剩余零件排完，
                # 否则 _beam_pass 会在预算处截断并丢失未排零件
                # （2026-10-21 citizen ST-6：1367 件被静默丢弃）。
                return _nest_single(
                    remaining, sheet_width, sheet_height,
                    _make_sort_key("area", 0), "skyline", cache,
                    rotations=rotations,
                    first_part_left_edge=first_part_left_edge,
                    min_gap=min_gap)

            beam_pl = beam_layout(
                parts, sheet_width, sheet_height, cache,
                beam_width=beam_width, rotations=rotations,
                min_gap=min_gap, time_budget_s=beam_time_limit,
                greedy_fallback=_beam_greedy_fallback,
                pattern_reuse=pattern_reuse, stats=stats,
                certified=certified,
                candidate_key=_policy_layout_key)
            key = _layout_key(
                beam_pl,
                sheet_width=sheet_width,
                sheet_height=sheet_height,
                saw_clearance_mm=saw_clearance_mm,
                rule=active_rule,
            )
            if trial_best_key is None or key < trial_best_key:
                trial_best_key = key
                best_pl = beam_pl
            if progress:
                progress(total_cfgs, total_cfgs,
                         best_key[0] if best_key else None)

        # 认证模式：LNS 必须运行且只受确定性预算（迭代数/耐心）控制，
        # 墙钟护栏显式解除（budget_s=0 时 _lns_improve 不做时间检查）。
        if improve_budget > 0 or certified:
            best_pl = _lns_improve(best_pl, sheet_width, sheet_height, cache,
                                   budget_s=(0 if certified
                                             else improve_budget),
                                   seed=trial_seed,
                                   rotations=rotations,
                                   first_part_left_edge=first_part_left_edge,
                                   min_gap=min_gap,
                                   warm_start=best_pl_global,
                                   max_iterations=(
                                       _LNS_DEFAULT_ITERATIONS
                                       if improve_iterations is None
                                       else improve_iterations),
                                   patience=(
                                       _LNS_DEFAULT_PATIENCE
                                       if improve_patience is None
                                       else improve_patience),
                                   saw_clearance_mm=saw_clearance_mm,
                                   stats=stats,
                                   rule=active_rule)

        if compress:
            before = len(best_pl)
            best_pl = _compress_sheets(
                best_pl, sheet_width, sheet_height, cache,
                rotations=rotations,
                first_part_left_edge=first_part_left_edge,
                min_gap=min_gap, stats=stats,
                rule=active_rule)
            if stats is not None:
                stats.setdefault("compress_sheets_before", before)
                stats["compress_sheets_after"] = len(best_pl)

        if target_sheet_count is not None:
            best_pl = _balance_to_target_sheets(
                best_pl,
                int(target_sheet_count),
                sheet_width=sheet_width,
                sheet_height=sheet_height,
                rule=active_rule,
            )
            if stats is not None:
                stats["uniform_sheet_mode"] = active_rule.fixed_sheet_uniform.mode_id
                stats["target_sheet_count"] = int(target_sheet_count)
                stats["uniform_sheet_count"] = len(best_pl)

        placed_count = sum(len(sheet_pl) for sheet_pl in best_pl)
        if placed_count != len(parts):
            raise RuntimeError(
                f"排板结果零件不完整：输入 {len(parts)} 件，"
                f"输出只有 {placed_count} 件——引擎缺陷，请报告。"
            )
        result = _materialize(best_pl, sheet_width, sheet_height,
                              sheet_thickness, unit, len(parts))
        errors = validate_nesting(
            result, sheet_width, sheet_height, min_gap=min_gap
        )
        if errors:
            # Hard constraints are filters, not a post-scoring assertion.  A
            # rejected trial must never be allowed to win a layout comparison.
            if stats is not None:
                stats["hard_rejected_trials"] = (
                    int(stats.get("hard_rejected_trials", 0)) + 1
                )
                stats.setdefault("hard_reject_examples", []).extend(
                    errors[:3]
                )
            continue

        trial_key = _layout_key(
            best_pl,
            sheet_width=sheet_width,
            sheet_height=sheet_height,
            saw_clearance_mm=saw_clearance_mm,
            rule=active_rule,
        )
        if best_key is None or trial_key < best_key:
            best_key = trial_key
            best_result = result
            best_pl_global = best_pl

        if min_sheets is not None and result.total_sheets <= min_sheets:
            break

    if best_result is None:
        raise RuntimeError("未找到有效排板方案")
    if stats is not None:
        hazards = [
            flag for flag in (
                "lns_budget_exhausted",
                "multi_tail_timeout",
                "beam_budget_exhausted",
            )
            if stats.get(flag)
        ]
        if certified and hazards:
            # 认证模式设计上不可能触发墙钟截断；触发即说明引擎引入了
            # 新的时间相关分支——fail closed，禁止交付不可复现的结果。
            raise RuntimeError(
                "认证确定性模式触发了墙钟截断标志 "
                f"{hazards}：结果不可复现，引擎存在新的时间分支，请报告。"
            )
        stats["certified"] = bool(certified)
        if hazards:
            stats["determinism_hazards"] = hazards
    return best_result
