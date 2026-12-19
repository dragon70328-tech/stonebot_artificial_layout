# StoneBot 规则版本体系

> 状态：R1 基础闭环已落地（2026-12-17）
> 范围：规则定义、加载、任务绑定、快照校验与 Agent contract 投影

## 1. 目标

业务规则必须满足四个条件：

1. 机器可读，不只存在于提示词、聊天记录或代码注释；
2. 版本不可变，修改内容必须产生新版本；
3. 每个任务固定所用版本和内容摘要；
4. 历史任务始终能从自己的快照解释和复现，不随活动规则变化。

规则数据文件位于 `rules/`。当前基线是：

```text
rules/r1.json
ruleset_id = stonebot-core
version    = r1
```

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

1. 新增 `rules/r2.json`，保留旧版本文件内容不变；
2. 新版本先以 `draft` 注册，通过契约、业务回放和黄金样本；
3. 将 R1 的 `status` 改为 `retired`，R2 改为 `active`；
4. 重新加载目录并检查 `active()` 只返回 R2；
5. 新任务绑定 R2，旧任务继续使用 manifest 中的 R1 快照。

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

仍保留的兼容边界：`main.py` 的旧开发者参数组合仍可按历史模板运行；刀缝材料
总量门禁继续在完整排板结果的后处理校验中执行，几何/边界/重叠/最小间距则在
候选进入评分前过滤。

后续每一步都应采用相同方式：先定义有版本的规则分段，再让唯一入口消费该分段，
并用“任务快照固定 + 旧版本可回放”测试验收。
