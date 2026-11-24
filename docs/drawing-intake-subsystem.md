# 读图子系统设计（当前第一里程碑）

> **输入边界**：当前阶段只接受 **DXF** 一种输入格式。
> PDF 识图与 PDF→DXF 生成由独立项目维护，不在 StoneBot 内实现；
> 用户须先获得 DXF，再进入本项目的读图、审图和排板链路。

## 目标

把当前单一的 `read_dxf()` 升级为可审计、可修正、可确认的读图子系统。输入支持
DXF（其他格式均已放弃，见文首范围调整）；输出包括标准加工规划数据、审图报告、
问题高亮图以及用户确认后的原位 DXF。

读图子系统是 `docs/saas-architecture-goal.md` 的第一个里程碑，先于排板、后处理和
SaaS 多租户能力建设。

## 输入优先级

| 优先级 | 格式 | 策略 |
|---|---:|---|
| 1 | DXF | ezdxf 原生解析，几何可信度最高 |

原则：AI 视觉只负责语义判断和候选标注，几何坐标必须由解析、矢量化和约束求解回填，
不能由模型直接生成。

## 主流程

1. 输入校验：只接受 DXF，记录源文件哈希和图纸版本。
2. 读图解析：提取图层、线型、块、标注、实体、单位和坐标。
3. 语义识别：识别规格件、孔洞、编号、材料、纹理方向、加工特征和数量关系。
4. 审图：发现封闭性、编号、材料、尺寸、重叠、单位、无效实体等问题。
5. 问题反馈：输出结构化审图报告、高亮 DXF 和问题视觉证据。
6. 用户修正：用户手动改 CAD 后重传，或系统按结构化规则生成修正候选。
7. 复检：修正后重新审图，按问题状态确认是否闭环。
8. 提取加工数据：输出标准几何、编号、孔洞、材料、数量、方向约束等数据契约。
9. 深化图纸：生成带标注、孔位表、图层标准的原位 DXF。
10. 用户确认：确认原位 DXF 后才进入排板、后处理和输出。

## 数据契约

读图阶段需要新增以下契约对象，并与现有 `Part`、`Sheet`、`NestingResult` 解耦：

- `DrawingSource`：源格式、文件哈希、转换器版本、原文件路径、图纸版本。
- `DrawingRevision`：修订号、父修订号、变更摘要、用户或 AI 修正来源。
- `RecognizedDrawing`：识别出的面板/孔洞/文字/标注/材料/方向及每条识别的置信度。
- `DrawingIssue`：问题类型、严重度、实体句柄、图层、坐标、证据图、建议、状态。
- `CorrectionEvent`：修正动作、作用实体、修正前摘要、修正后摘要、触发人。
- `ConfirmedDrawing`：用户确认后的图纸快照，作为后续排板唯一输入。

所有契约必须包含 `schema_version`、`revision`、`input_digest` 和 `output_digest`。

## 模块设计

- `IngestionService`：DXF 输入校验、原图存档和版本管理。
- `GeometryExtractor`：封闭图形、孔洞、圆弧、样条、块、标注、单位和坐标偏移。
- `SemanticRecognizer`：编号归属、材料前缀、文字-图形关联、加工特征识别。
- `AuditEngine`：复用并扩展 `drawing_profile.audit_drawing()`。
- `VisualEvidenceService`：问题定位、裁剪截图、渲染标注。
- `CorrectionService`：结构化修正、原图变更 diff、复检。
- `DrawingDataExtractor`：输出排板与加工规划所需的标准数据契约。

## 审图问题模型

当前 `audit_drawing()` 已有：未闭合、重复几何、无效几何、缺编号、无面板编号、
面板内编号冲突、可疑小面积、非面板文字、排除实体和排除线型。

建议补充以下问题类型：

- `scale_or_unit_mismatch`
- `dimension_geometry_mismatch`
- `self_intersecting_geometry`
- `open_chain`
- `duplicate_label`
- `material_conflict`
- `number_outside_panel`
- `hole_outside_panel`
- `unsupported_entity`
- `low_confidence_entity`

每个问题必须能回链到原图实体和坐标，并支持状态：

`new -> accepted -> fixed -> verified`

以及非闭环状态：

`ignored / needs_manual_fix`

## 人工修正与复检

- 当前第一版修正重传只接受 DXF；其他格式须由用户或独立项目先转换为 DXF。
- 用户在原 CAD 中修改后，建议直接导出 DXF 再上传，以保证实体句柄、坐标和图层
  可用于稳定比较。
- 用户可以在 CAD 中修改后重新上传，系统按稳定实体 ID 生成 diff。
- 用户可以接受、忽略或标记问题，系统保留所有审图历史。
- AI 修正只能生成结构化候选，不直接改写源 DXF；用户确认后由工具执行。
- 修正完成后必须重新运行审图，只有问题状态全部闭环才能进入深化阶段。

## 当前代码对应关系

| 能力 | 当前实现 | 差距 |
|---|---|---|
| DXF 几何提取 | `src/dxf_reader.py` | 已覆盖当前生产需求的 DXF 实体 |
| 层级与孔洞 | `_build_part_hierarchy()` | 可用，但需增加置信度和证据 |
| 多图层编号 | `_collect_number_texts()` | 主流程可用，画像级 bbox 归属未接入 |
| 图纸画像 | `src/drawing_profile.py` | 画像匹配和审图已有，但未完全接入 `main.run()` |
| 审图报告 | `audit_drawing()` / `write_audit_json()` | 尚无 CLI 入口和问题状态管理 |
| 问题高亮 | `write_audit_dxf()` | 已实现，缺视觉截图和交互反馈 |
| 原位输出 | `write_numbered_parts_dxf()` | 当前主流程写 `numbered_check.dxf`，需统一命名 |

## 封闭多段线恢复（水星经验）

部分 CAD 图纸用 `closed=False` 的 LWPOLYLINE 表示视觉上已经封闭的 L 型台面板，
且顶点会多出冗余点。水星项目 `drawing_profiles/mercury.json` 的典型现象：

- 86 条 `closed=False` 多段线中，80 条是有效 L 型面板，6 条是 2 顶点残留线段。
- 80 条有效面板可归纳为两类多余顶点：
  1. 首点在前方重复，尾部再跟一个冗余点，例如 `[0,1,2,3,0,extra]`。
  2. 末点重复第二点，例如 `[0,1,2,3,1]`。
- 有些多段线还带连续重复点，直接 `Polygon(points)` 会产生自接触/无效几何。

当前 `src/dxf_reader.py` 已把该经验固化为通用逻辑：

- `_lwpolyline_points()`：展开 bulge 圆弧，并去掉首尾重复点。
- `_is_closed()` / `_is_recoverable_closed()`：先用实体 `closed` 标志和首尾距离判断，
  再识别“首点重复”和“末点落在已有边上”的自接触闭合。
- `_closed_loop_points()`：清理连续重复点，截断首点重复前缀或末点重复后缀，
  返回最小闭合环，避免直接追加首点造成错误几何。
- `_entity_to_polygon()`：无效 `Polygon` 用 `buffer(0)` 修复，`MultiPolygon` 取最大面。

画像侧只用一个配置即可适配不同项目：

```json
{
  "closed_tolerance": 0.1,
  "build_hierarchy": false,
  "expected_counts": {"panels": 1258, "holes": 0, "numbers": 1258}
}
```

新增图纸遇到同类“视觉闭合但 `closed=False`、顶点多”的多段线时，无需改 Python：

1. 先统计 LWPOLYLINE 数量、`closed=True/False` 数量、`closed_tolerance` 下的识别数。
2. 在项目画像中设置 `closed_tolerance`，并按真实面板数填写 `expected_counts`。
3. 运行 `read_dxf_with_profile()` 或审图，确认识别数与 `expected_counts` 一致。
4. 对仍被跳过且确实应识别的实体，导出最小样本到 `tests/test_dxf_reader_numbering.py`，
   补充为回归用例。

## 实施顺序

1. 先把原生 DXF 读图做强：接入 `audit_drawing()`，增加 CLI 审图入口。
2. 增加问题状态、视觉证据和修正复检闭环。
3. 把画像级 HATCH/LINE 提取和 `point_then_bbox` 归属接入主读图链路。
4. DWG、PDF 和手绘草图输入不属于本项目，由独立项目转换为 DXF。

当前进度：步骤 1、2 已完成（`main.py --audit` + `review_state.json` 复检闭环）。
步骤 3 为当前主攻方向。

## 验收标准

- 同一文件版本多次读图得到同一份结构化结果和审图报告。
- 每个审图问题都有原图坐标、实体句柄、视觉证据和修复建议。
- 编号、材料和面板归属都带置信度，低置信度必须提示用户确认。
- 用户重传修正图纸后，系统能识别新增、删除和保留实体，并复检问题状态。
- 用户确认后生成的原位 DXF 包含面板、孔洞、编号、材料和问题标记，坐标不变。
- 不支持的格式或超限文件给出明确错误，不进入排板流程。
