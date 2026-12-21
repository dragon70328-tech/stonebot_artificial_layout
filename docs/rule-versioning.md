# StoneBot 规则版本体系

> 状态：R4 有序互补排板、大板材料标识与中文输出规则生效（2026-12-21）；R1～R3 已退役并保留供历史任务回放
> 范围：规则定义、加载、任务绑定、快照校验与 Agent contract 投影

## 1. 目标

业务规则必须满足四个条件：

1. 机器可读，不只存在于提示词、聊天记录或代码注释；
2. 版本不可变，修改内容必须产生新版本；
3. 每个任务固定所用版本和内容摘要；
4. 历史任务始终能从自己的快照解释和复现，不随活动规则变化。

规则数据文件位于 `rules/`。当前活动基线是：

```text
rules/r4.json
ruleset_id = stonebot-core
version    = r4
```

R4 新增口径：

- 固化排板业务顺序：完整同形重复件先成组，只把不重复件和奇数余件送入
  互补配对池，不拆完整同形对；候选板数增加或同形方向被破坏时回退；
- 固化放置层级：同形双件→异形互补双件→孤立大件→小件双对→小件单件；
- 小件面积比例、互补矩形度、共边长度、外接框节省和边长预筛容差作为
  `ordered_pairing_parameters` 可覆盖默认值；显式任务配置优先，未知或
  非法字段失败关闭，实际生效值必须写入统计/报告；
- 每张大板在 `SHEET_BORDER` 层标注“材料编码-材料内两位板序号”，如
  `01B-01`、`02B-03`，材料序号按材料各自从 1 开始；
- 中文 TrueType 默认使用 `simhei.ttf`，同时写扩展字体族 `SimHei`，
  禁止只写字体文件名导致 CAD 回退到不支持中文的字体；
- R4 完整继承 R3 的 ACIS REGION 源几何保真门禁和 R2 的原位图/编号口径。

R3 新增口径：

- 当画像配置 `acis_region_layers` 时，每个源 `REGION` 必须与一个开放折线件
  一一匹配；漏配、多配或把真实圆弧用直线封口均失败关闭并阻塞出图；
- 识别后、写图前必须比对源 `REGION` 与识别轮廓的闭合边界、直线段、圆弧段、
  面积和边界 Hausdorff 偏差；
- 写出后必须重新打开 DXF，比对 GROUP 内真 `ARC` 的数量、圆心、半径、起止角，
  并用 `ARC + LWPOLYLINE` 重建闭合边界，再与源 `REGION` 边界比对；
- 数量、编码、端点自闭合或 DXF 可恢复均不能替代曲线保真比对；
- 默认容差：边界最大偏差 `0.2mm`、面积相对误差 `0.001`、圆心误差 `0.1mm`、
  半径误差 `0.1mm`、角度误差 `0.01°`；任一超限删除输出并报错；
- R2 文件只改变生命周期状态为 `retired`，其内容摘要和历史任务绑定保持不变。

R2 新增口径：

- 原位 DXF 默认只保留识别几何（外轮廓；识别到孔洞时保留孔洞）和用户确认的编码；
- 绘图前必须询问编码方式；存在原始编码时必须问清楚“沿用原始编码”还是“修改编码”；
- 用户选择原始编码时，重复编码逐件原样复写，不自动追加实例后缀；
- 尺寸、材料/厚度、闭合提示和说明文字均为显式按需项，不得自动加入；
- 既有 R1 文件保持不可变，历史任务继续用任务 manifest 内的 R1 快照解释。

## 2. 对象关系

```text
RuleVersion（完整不可变内容）
    ▲
    │ references
RuleBinding（ruleset_id + version + content_digest）
    ▲                         ▲
    │ pins                    │ uses
Job manifest             NestingRequest
    │
    └─ rules: { binding, snapshot }

Agent contract ── active_rules ── 当前活动 RuleVersion
```

核心模块：

- `src/rule_contracts.py`：`RuleVersion`、`RuleBinding` 及各类规则分段；
- `src/rule_registry.py`：目录加载、唯一性校验、活动版本选择、摘要核验和任务快照校验；
- `src/agent_contract.py`：把当前活动规则投射到平台无关 Agent contract。

## 3. 规则内容

R1 覆盖九类已确认口径：

- 原位编号 DXF：只从识别结果干净重画，不保留源辅助图和未识别几何；
- 默认交付：仅原位 DXF 与排板 DXF，其他产物按需生成；
- 排板 DXF `NOTES`：写板数、件数、规则绑定和工艺参数，且不得重叠；
- 普通排板必填参数及圆盘锯显式启用规则；
- 编号以用户决定为唯一依据，未知归属询问并阻塞；
- 新 DXF 统一 `AC1027 + UTF-8`，单位继承源图并在缺失时确认；
- 桥切 V1、水刀/激光 W1、多尺寸清单 L2 的目标排序；
- 固定 N 张均匀排板仅为显式模式；
- 规则治理：版本化、任务快照、审批、测试、回滚、生产 Agent 不可修改。

## 4. 不可变与生命周期

- `RuleVersion.content_digest()` 对规则内容计算 SHA-256；
- `status`（`draft / active / retired`）是生命周期元数据，不进入内容摘要；
- 修改任何规则内容必须新增版本文件；
- 同一 `(ruleset_id, version)` 重复注册直接失败；
- 同一规则集存在多个 `active` 版本时 `active()` 失败关闭；
- 任务 manifest 同时保存绑定与完整快照；
- 恢复任务时重新计算快照摘要，不匹配则返回 `RULE_SNAPSHOT_INVALID`；
- 旧任务没有规则快照时仍可读取，但不会伪装成已绑定新规则。

## 5. 任务接入方式

创建任务时：

1. `PluginJobService` 从 `RuleSetRegistry` 取得当前唯一活动版本；
2. 生成 `RuleBinding`；
3. 把 `{"binding": ..., "snapshot": ...}` 写入 `manifest.json`；
4. 重建 `AgentRuntime` 时恢复并校验同一快照；
5. `JobContext` 保留 `RuleBinding` 与 `RuleVersion`；
6. 构建 `NestingRequest` 时写入 `rule_binding`，使 `request_id`/revision 血缘包含规则版本；
7. `job_status`、`list_jobs` 和 Agent contract 返回同一绑定信息。

## 6. 新版本发布流程

1. 新增 `rules/r4.json`，保留旧版本文件内容不变；
2. 新版本先以 `draft` 注册，通过契约、业务回放和黄金样本；
3. 将 R3 的 `status` 改为 `retired`，R4 改为 `active`；
4. 重新加载目录并检查 `active()` 只返回 R4；
5. 新任务绑定 R4，旧任务继续使用 manifest 中的 R1/R2/R3 快照。

## 7. 当前边界与后续接线

当前已接入：

- 桥切候选主竞争、LNS 接受键、束搜索两遍尾板比较统一消费 V1；
- 水刀/激光普通 DeepNest、低填充重排与配对预排统一消费 W1；
- 多尺寸清单跨候选选择与内部余料/窄条候选消费 L2；
- 任务 `RuleVersion` 从 `JobContext` 透传至三套排板入口。
- `PluginJobService` 的新任务入口用任务固定规则执行普通排板参数前置门：
  - 必填字段从 `RuleVersion.required_nesting_parameters` 派生；
  - 水刀/激光显式 `kerf_mm=0`、无让尺 `0/0/false` 合法，缺项拒绝；
  - 桥切必须显式提供 `circular_saw_enabled`，启用时三个锯片参数全部必填；
  - `usable_includes_oversize` 决定排板空间，并在 `SheetSpec` 中保留口径；
  - 缺参、数值矛盾、让尺/可利用尺寸不一致、非法旋转策略均结构化失败；
  - MCP 工具 schema 的 required/default 从活动 R1 派生，契约升至 `0.3.0`。
- 排板 DXF `NOTES` 已消费 R1 的展示要求：
  - 生产工具写出时由 active `NestingRevision.request` 生成说明，回滚到旧版本
    不会误用当前 context 的新配置；
  - 内容覆盖板数、件数、出材率、规则绑定与摘要、策略目标、加工/刀缝/让尺/
    旋转/圆盘锯参数、算法/种子/优化器口径；
  - 独立 `NOTES_TEXT` TrueType 中文字体样式，写在全部图元外围；
  - 写前和回读均校验 NOTES 内容、图层实体类型、不得入 GROUP、bbox 不得重叠；
  - 清单排板 DXF 使用同套 NOTES 机制，并统一输出 `AC1027 + UTF-8`。
- R4 的 `ordered_pairing_parameters` 已贯通 CLI、`ProjectConfig`、HTTP、MCP、
  `AgentRuntime`、任务 manifest、版本快照、报告与 NOTES：
  - 默认值从任务固定的 R4 `module_nesting_policy.parameters` 派生；
  - 只接受 pairing 水刀/激光任务中的 8 个已知数值字段，布尔值、非有限值、
    越界值和未知字段全部拒绝；
  - 保存的是合并后的完整生效参数，而不是局部覆盖值；重排、回滚和进程重启
    继续使用同一参数；
  - 清单排板和桥切任务传入该字段会明确失败，不会被静默忽略。

2026-12-19 收口后进一步落地：

- `src/nesting_config.py` 成为 Core 统一规范化入口，HTTP `/jobs`、插件/MCP 与
  新本地任务均绑定活动 `RuleVersion` 并保存完整任务快照；
- 原位编号 DXF 改为只从识别结果干净重画，源图只提供 DIMSTYLE 格式参考，
  输出重建水平/垂直尺寸；
- 生产入口移除 `skip_unnumbered=true` 旁路，未知编号缺省阻塞，只有显式
  `numbering_mode=auto_prefix` 或用户确认映射后才能继续；
- 固定 N 均匀模式已有确定性实现，目标小于最小合法板数或大于零件数时阻塞；
- 候选几何硬约束改为排序前过滤；压缩通道比较同子集全部少板候选的 V1 键；
- 新增 CAD 输出画像（默认 `AC1027 + UTF-8`，可选 `AC1032 + SimHei`），画像
  与定板数参数进入请求快照与 NOTES；
- 内置画像只读，新画像提议/登记写入用户画像区；MCP 新增画像提议、确认登记、
  显式工作簿清单排板与离线许可工具。

材料统计 XLSX 遵循用户显式选择：`stonebot_finalize_job` 和紧凑
`stonebot_advance_until_gate` 的最终门默认 `include_material_summary=false`，
只交付两张 DXF；只有用户明确选择随附并传 `include_material_summary=true`
时才生成并附加材料统计表。不得由 Agent 静默替用户决定。

仍保留的兼容边界：`main.py` 的旧开发者参数组合仍可按历史模板运行；刀缝材料
总量门禁继续在完整排板结果的后处理校验中执行，几何/边界/重叠/最小间距则在
候选进入评分前过滤。

后续每一步都应采用相同方式：先定义有版本的规则分段，再让唯一入口消费该分段，
并用“任务快照固定 + 旧版本可回放”测试验收。
