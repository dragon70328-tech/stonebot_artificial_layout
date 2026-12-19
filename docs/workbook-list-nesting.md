# 工作簿清单多尺寸矩形桥切排板

> 状态：可复用能力（配置驱动 + 固化方案回放）

## 目的

把“项目多列块 Excel / 规格数量清单 / 两种以上矩形大板 / 桥切刀缝材料门禁 /
候选板型整数规划 / 彩色异形占位 / 中心编号 / NOTES”沉淀为 Core 能力。
每个新项目只新增或修改配置，不再复制一次性脚本。

## 组成

| 层 | 模块 | 职责 |
|---|---|---|
| 配置 | `configs/*.json` | 工作簿列块、材料、大板、让尺、刀缝、旋转、颜色、编号、策略、输出字体/版本 |
| 优化器 | `src/rect_pattern_nesting.py` | 随机 + beam 候选板型生成、刀缝材料门禁过滤、HiGHS 整数规划选板 |
| 任务执行 | `src/nesting_reproduction.py` | 解配置、解析工作簿、固化板型方案、生成各板、DXF 写出、回读与哈希校验 |
| CLI | `scripts/nest_list_workbook.py` | 优化新任务，或按固化方案逐字节回放 |
| 回放入口 | `scripts/reproduce_qide_sitea_nesting.py` | 启德 SiteA 固定复现入口 |

## 1. 新任务：配置后重新优化

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\nest_list_workbook.py `
  --input "<工作簿.xlsx>" `
  --config "configs\<项目配置>.json" `
  --output "output\<项目>\排板.dxf" `
  --plan-out "output\<项目>\排板_plan.json"
```

命令会：

1. 解析配置中声明的列块；
2. 按材料分别调用候选板型整数规划；
3. 把选中的板型、重复次数、每件坐标写入 `*_plan.json`；
4. 从方案生成排板 DXF 并做几何、刀缝、回读校验；
5. 把输出 DXF 的 SHA-256 和字节数写回方案的 `expected.outputs`。

## 2. 旧任务：固定方案回放

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\nest_list_workbook.py `
  --input "<原工作簿.xlsx>" `
  --replay-plan "output\<项目>\排板_plan.json" `
  --output "output\<项目>\排板_复现.dxf"
```

回放会校验工作簿 SHA-256，并使用方案内的完整配置快照和选中板型，不重新运行
求解器。成功时必须与方案中的 DXF SHA-256 和字节数完全一致。

## 3. 配置示例

当前完整示例见 `configs/qide_sitea_nesting.json`：

- `input.blocks`：列块定义，每组四列依次为材料、长、宽、数量；
- `materials`：材料顺序与分组；
- `slabs_mm`：标称大板规格列表；
- `kerf_mm` / `placement_gap_mm`：刀缝材料门禁与排板间隙，两者语义分离；
- `oversize`：每维度让尺及是否参与可利用尺寸；
- `rotations_degrees`：旋转白名单；
- `irregular`：异形占位模式、常规颜色与各材料异形颜色；
- `label.template`：中心编号模板；
- `strategy`：策略 ID 与 NOTES 口径；
- `optimizer`：候选板型搜索预算和 HiGHS 参数，使用节点预算而非墙钟时间；
- `output`：DXF 版本、UTF-8、字体、布局列数与间距。

## 4. 边界

- 当前能力适用于矩形规格件及“按表内长×宽占位”的异形件；
- 曲线/真实多边形异形件仍走 DXF 几何读图与轮廓排板路径；
- 默认输出遵循配置；项目 R1 的默认交付仍是 AC1027 + UTF-8；
- 发生新的工艺/几何约束时，应扩展通用模块和配置契约，而不是新增项目脚本。
