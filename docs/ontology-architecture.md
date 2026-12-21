# StoneBot 领域本体与执行契约

> 状态：实施基线（2026-12-17）
> 目标：让 StoneBot Core 的实体、关系、证据、生命周期和操作可执行、可验证、可回放。

## 1. 目标

StoneBot 不是一个脚本集合，而是一个平台无关的领域运行时。它的核心资产是
一组有身份、有版本、有关系、有证据、有生命周期的正式对象，以及只通过这些
对象和契约执行的确定性操作。

```text
用户意图
  -> Host Adapter / MCP / HTTP / CLI
  -> 版本化操作契约
  -> StoneBot Core 操作
  -> 领域实体、证据、修订和产物
  -> 校验、人工门、回读
  -> 可追溯交付
```

Agent 和模型负责理解意图、选择受约束动作和解释结果；业务正确性由 Core 的
契约、状态机、几何校验和回读门禁保证。

## 2. 核心原则

1. **可执行**：契约是 Python/Pydantic 模型和 JSON Schema，不是只存在文档里的
   实体关系图。
2. **单一事实来源**：同一业务对象只在一个模块定义，CLI、HTTP、MCP 和 UI
   共享同一份契约。
3. **不可变修订**：确认图纸和排板结果通过追加修订版本演进，不覆盖历史。
4. **证据优先**：每个识别结论、分组、修正和决策都能追溯到原始实体、规则、
   参数和工具版本。
5. **失败关闭**：画像歧义、未知图纸族、低置信度或版本不兼容必须阻塞，禁止
   静默猜测或把失败包装成成功。
6. **人工门不可绕过**：编号确认、板数确认和最终交付必须留下 `Decision`。
7. **生产运行时不自改代码**：新能力由离线开发环境产出，经回归、人工批准、
   签名和发布后才进入 Runtime。

## 3. 核心实体

| 层 | 实体 | 主要模块 |
|---|---|---|
| 身份 | `Project`、`Job` | `src/ontology_contracts.py`、`src/workflow_session.py` |
| 图纸 | `DrawingSource`、`DrawingRevision`、`RecognizedDrawing`、`RecognizedPanel`、`RecognizedHole`、`RecognizedText` | `src/contracts.py`、`src/recognized_contract.py` |
| 审图 | `DrawingIssue`、`ReviewState`、`RecheckSummary`、`CorrectionEvent`、`CorrectionPlan`、`CorrectionOperation`、`CorrectionResult` | `src/contracts.py`、`src/correction_contracts.py` |
| 规格组 | `SpecGroup`、`SpecGroupMember`、`SpecGroupExtraction` | `src/spec_group_contracts.py` |
| 确认 | `ConfirmedDrawing` | `src/contracts.py`、`src/confirmed_drawing.py` |
| 排板 | `SheetSpec`、`ProcessPolicy`、`CircularSawPolicy`、`NestingRequest`、`NestingRevision` | `src/nesting_contracts.py`、`src/nesting_revisions.py` |
| 规则 | `RuleVersion`、`RuleBinding` | `src/rule_contracts.py`、`src/rule_registry.py`、`rules/*.json` |
| 产物 | `ArtifactRecord` | `src/ontology_contracts.py`、`src/artifact_lineage.py`、`src/artifact_store.py` |
| 决策 | `Decision` | `src/ontology_contracts.py` |
| 证据 | `EvidenceRecord`、`DrawingIssue` | `src/ontology_contracts.py`、`src/contracts.py` |
| 学习 | `RecognitionFeedback`、`CandidateSnapshot`、`ProfilePatch` | `src/recognition_contracts.py`、`src/plugin_service.py` |
| 能力 | `CapabilityDescriptor`、`CapabilityGap` | `src/ontology_contracts.py`、`src/capability_registry.py`、`src/capability_gap_store.py` |

## 4. 关系模型

关系不是隐含在调用链里，而是通过 `src/ontology_registry.py` 声明的允许边：

```text
Project
  ├─ contains ── Job
  │               ├─ uses ── DrawingSource
  │               ├─ produces ── Decision
  │               ├─ produces ── ArtifactRecord
  │               ├─ produces ── CapabilityGap
  │               ├─ produces ── NestingRevision
  │               └─ pins ── RuleBinding ── references ── RuleVersion
  └─ contains ── DrawingSource
                  └─ produces ── DrawingRevision
                                  └─ produces ── RecognizedDrawing
                                                  ├─ contains ── RecognizedPanel
                                                  ├─ contains ── RecognizedText
                                                  ├─ raises ── DrawingIssue
                                                  └─ confirmed_as ── ConfirmedDrawing
                                                                     └─ consumed_by ── NestingRequest
                                                                                          ├─ uses ── SheetSpec
                                                                                          ├─ uses ── ProcessPolicy
                                                                                          └─ uses ── RuleBinding

NestingRevision ── satisfies ── NestingRequest
NestingRevision ── produces ── ArtifactRecord

DrawingRevision ── produces ── RecognizedDrawing
SpecGroupExtraction ── produces ── SpecGroup
SpecGroup ── contains ── SpecGroupMember
SpecGroup ── materializes ── RecognizedPanel
SpecGroup ── belongs_to ── DrawingRevision
Decision ── references ── ArtifactRecord
Decision ── confirms ── ConfirmedDrawing
RecognitionFeedback ── derived_from ── CorrectionResult
```

规则：关系两端必须是已注册实体；未声明关系不能被本体层接受。排板只能读取
`ConfirmedDrawing`，不得重新猜测原始 DXF 语义。

## 5. 生命周期

官方工作流阶段以 `src/workflow_session.py::WorkflowStage` 为准：

```text
uploaded
 -> analyzed
 -> profile_matched
 -> read
 -> audited
 -> numbering_confirmed
 -> nested_reported
 -> postprocess_confirmed
 -> completed
```

旁路状态：`blocked`、`cancelled`。历史版本通过新 revision 追加表达，不覆盖旧对象。

## 6. 不变量

1. 所有契约携带 `schema_version` 和稳定内容摘要；
2. `ConfirmedDrawing`、`NestingRevision`、`ArtifactRecord`、`Decision` 产生后不可覆盖；
3. 新排板请求必须引用完整 `ConfirmedDrawing`、`SheetSpec`、`ProcessPolicy` 和
   `RuleBinding`；历史请求可缺省规则绑定，但不得伪装成已绑定新规则；
4. 未通过校验的排板不得进入交付；
5. 未知/歧义图纸必须返回结构化阻塞，不能使用错误画像继续；
6. 生产写入必须经过人工确认，保存目录必须由用户选择；
7. 默认交付只有原位 DXF 和排板 DXF；材料统计 Excel 由用户明确选择是否随附，
   Word 报告需显式请求；
8. 任何新能力都必须声明输入/输出 Schema、前置条件、错误码和版本。
9. 原位编号 DXF 默认只含识别几何与用户确认编码；绘图前必须取得编码决策，
   有原始编码时必须询问沿用还是修改；尺寸、材料/厚度、闭合提示与说明文字仅在
   用户明确要求时加入。

## 7. Schema Registry 与版本化

`src/ontology_registry.py::DEFAULT_ONTOLOGY_REGISTRY` 是统一契约目录：

- 注册每个实体的 `schema_id`、`schema_version`、类别、不可变性和生命周期；
- 注册允许的实体关系；
- 导出 JSON Schema，包含 `$id` 和 `x-stonebot-schema-version`；
- 校验实例的 `schema_version` 与注册版本一致；
- 拒绝未注册实体和未声明关系。

契约变更遵循兼容性规则：

- 新增可选字段：兼容；
- 删除/改名字段、改变语义或收紧取值范围：需要迁移；
- 旧 artifact 必须可读或明确提示不可迁移；
- 变更必须有迁移测试和兼容性测试。

## 8. 能力扩展与离线开发闭环

生产 Runtime 不编辑 Python 代码。能力缺口按以下链路处理：

```text
运行时阻塞
  -> 结构化错误码 + 证据 + 输入摘要
  -> 可回放任务胶囊
  -> Codex/开发者在隔离环境分析
  -> 优先画像/配置，其次策略，最后 Core 代码
  -> 契约测试 + 金标准回归 + 扰动测试 + 影子对比
  -> 人工批准
  -> 签名能力包（CapabilityDescriptor + 版本）
  -> 灰度启用、回放原任务、可回滚
```

`CapabilityDescriptor` 记录能力 ID、版本、输入/输出 Schema、错误码、确定性和
人工确认要求。项目特例只能进入画像配置或策略参数，不能进入 Core 的条件分支。

`src/capability_registry.py` 负责注册与协商能力：

- 只接受输入/输出 Schema 已在 `DEFAULT_ONTOLOGY_REGISTRY` 注册的能力；
- 按 `kind + input_schema + output_schema` 协商可用能力；
- 无匹配能力时返回结构化错误，而不是退回自由 Agent 流程；
- `CapabilityGap` 记录失败码、证据、输入摘要和下一步动作，作为离线 Codex
  开发与回归的输入；
- 失败码包括 `ambiguous_profile`、`unsupported_drawing_family`、
  `capability_not_available`、`invalid_geometry` 等。

当前可执行闭环（细节见 `docs/capability-gap-loop.md`）：

- `ambiguous_profile` 在创建生产 Job 之前阻塞，同时持久化租户隔离的
  `CapabilityGap`；文件位于
  `{mcp_data_root}/tenants/{tenant}/capability_gaps/{gap_id}/`；
- `gap.json` 保存失败码、输入摘要、候选画像排名/分数和指纹证据；
  `reproduction.json` 保存候选画像完整配置、运行环境与离线复现步骤；
- `stonebot_export_capability_gap` 把 `gap.json`、`reproduction.json` 和原始
  DXF 打成带逐文件 SHA-256 与 manifest digest 的纯数据 ZIP，供离线 Codex
  在隔离工作区复现；
- 复现包不包含可执行代码，生产 Runtime 不消费包内代码，也不自动激活画像或
  策略；只有通过测试并经过人工批准、签名发布后的版本化能力才能进入 Runtime。

### 规则版本与任务快照

业务规则的唯一事实来源是 `rules/*.json` 版本文件：

- `RuleVersion` 保存完整规则内容和稳定 `content_digest()`；
- `RuleBinding` 固定 `ruleset_id + version + content_digest`；
- 新任务在 `manifest.json` 中同时保存绑定和完整快照，并向 `NestingRequest`
  写入同一绑定；
- 重建运行时重新校验快照摘要，不匹配时以 `RULE_SNAPSHOT_INVALID` 失败关闭；
- 当前活动规则通过 Agent contract 的 `active_rules` 暴露，提示词不再承担唯一
  规则事实来源。

详见 `docs/rule-versioning.md`。当前已完成 R1 的定义、绑定、快照与契约基础，
桥切 V1、水刀/激光 W1 和多尺寸清单 L2 已由统一评分层读取；DXF 写图、编号门、
排板结果 `NOTES` 与回读门禁已接入，原位干净重画、编号门、后处理硬约束以及
CLI/HTTP 旧默认入口仍按后续迁移步骤接入。MCP/插件新任务的普通排板参数门已由
`src/rule_gates.py` 根据任务固定规则执行。

## 9. 验收与里程碑

### A1 最小核心本体（当前基线）

- 统一核心实体和关系注册；
- 每个新实体具有 `schema_version` 和稳定摘要；
- 关系注册拒绝未知端点和未声明边；
- 契约与注册表测试全绿。

### A2 Schema Registry 与迁移

- 完整 JSON Schema 导出；
- `v0.1 -> v0.2` 迁移样例与兼容性检查；
- 废弃字段和新增字段规则。

当前进度：

- `src/schema_migration.py` 实现 Pydantic/JSON Schema 保守兼容性比较
  （`compare_schemas`、`assert_compatible`）；
- `MigrationRegistry` / `MigrationStep` 提供显式、确定性、不可变输入的链式
  版本迁移；
- 提供 `SpecGroupSummary` 的 `0.1.0 -> 0.1.1 -> 0.2.0` 迁移样例，规则和
  边界见 `docs/schema-migration.md`。

### A3 Artifact 血缘

- `ArtifactRecord` 记录输入摘要、工具/能力版本、参数快照、代码环境、父产物；
- 回退等于切换 revision/artifact 指针；
- 重复执行相同 job key 可复现。

当前进度：

- `src/artifact_lineage.py` 提供 `artifact_record_from_file`、
  `artifact_record_from_ref`、`ArtifactLineageGraph` 和原子快照写出；
- 支持祖先/后代追踪、缺失父引用检测、循环检测、文件存在性与 SHA-256
  摘要漂移检测；
- `src/runtime_lineage.py` 统一把源图、编号 DXF、修正产物、确认图纸、排板
  revision、最终排板 DXF、报告和检查文件写入不可变内容寻址副本；`AgentRuntime`
  只负责调用记录器，自动生成父子边、活动 revision 指针与
  `artifact_lineage.json` 快照；
- `WorkflowSession` 持久化 `artifact_lineage`，兼容未包含该字段的旧会话；
- 任务胶囊导出会携带血缘副本，导入后既重映射 `session.artifacts` 和上下文
  路径，也重映射血缘路径，并在恢复后执行文件摘要校验；
- 尚未接入 HTTP 纹理/复核与 PluginService 纹理/布局传播/修锯/Word 等扩展写盘点，
  统一 job-key 缓存也仍待实现。

### A4 垂直切片与 Golden Harness

- RIVA `SpecGroup` 提取、预览、确认、原位 DXF、回读；
- 平移、乱序、handle 重生成扰动测试；
- Codex/DSH/远端 minimal 同业务摘要；
- CGR45、Citizen ST-6/ST-8、RIVA、水刀异形和清单排板固定基准。

当前进度：

- `src/spec_group_extraction.py` 已实现通用 `contained_spec_groups` 策略；
- 策略只依赖配置中的 `spec_code`、材料列表和容器/标签规则，不包含项目文件名特判；
- `group_id` 以容器相对几何、文字和组序号生成，整图平移、实体乱序和 handle
  重生成后保持稳定；
- 已用 RIVA 源图验证两种配置：`LH+BUH` 得到 51 组 / 153 面板，
  `BUH` 得到 1107 组 / 3113 面板；
- `stonebot_extract_spec_groups` 已接入 MCP：先返回预览摘要与
  `preview_digest`，用户确认后凭摘要写出原坐标、AC1027、UTF-8、毫米单位
  的原位 DXF，并完成实体/坐标/标签/单位回读；
- 画像自动匹配在拓扑/结构指纹强命中且前两名分数接近时返回
  `ambiguous_profile`，在创建任务前阻塞；RIVA 源图实测由 `citizen` 与
  `countertop2` 近并列触发阻塞，而不是误入 `citizen`；
- CLI 默认排板入口与 `--audit` 入口改用 `src/profile_resolution.py` 的严格
  画像解析；遇到强指纹近并列时打印候选画像并以退出码 2 阻塞。
- `stonebot_extract_spec_groups` 暴露于 `full` / `compact`，不暴露给弱模型
  `minimal` 档；Codex/DSH/远程 minimal 的既有共享一致性门禁保持通过。
- 远程 MCP 将 `dxf_path` 映射到租户输入 URI、将 `output_path` / `report_path`
  限制到租户受控输出目录；本地 full 与远程 full 共享同一预览摘要与回读逻辑；
- 提供可选 `report_path`：仅当用户显式要求时写出确认后的回读 JSON 报告，
  默认仍只交付原位 DXF。
- `scripts/benchmark.py` 已支持 `kind="spec_group"`；合成用例进入默认
  benchmark，RIVA `LH+BUH` / `BUH` 私有真实图纸用例进入注册表并在样本缺失时
  skipped，不把私有图纸放入 Git；公共严格模式不会因私有样本缺失误报失败，
  显式设置 `STONEBOT_REQUIRE_PRIVATE_FIXTURES=1` 才要求私有样本必须存在。
- 尚待补充 RIVA 真实图纸在不同 Host UI 中的人工验收记录。

## 10. 非目标

- 不做通用企业知识图谱或 OWL/RDF 平台；
- 不建设通用 Agent 框架；
- 不让模型在生产任务中直接修改代码或画像；
- 不用静态架构图替代可执行契约和回归测试；
- 不把“拆了多少文件”当作本体进度。
