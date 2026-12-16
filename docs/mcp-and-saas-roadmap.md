# MCP 与独立 SaaS 双轨路线

状态：2026-11-24 确立

## 总原则

两条产品路径共享同一套 StoneBot Core 和同一份工具契约：

```text
外部 MCP Host ─┐
SaaS Harness ──┼─> 统一 Tool Gateway -> PluginJobService -> StoneBot Core
CLI/API ────────┘
```

不允许 SaaS Harness 复制识别、排板、校验、修正或交付逻辑，也不允许它绕过
MCP 工具契约直接调用内部实现。

## 第一轨：完成 MCP

### MCP v1 已完成

- MCP stdio 传输；
- JSON-RPC 2.0；
- 工具发现和调用；
- 三类业务工具档：
  - `full`：完整多步 Host；
  - `compact`：使用统一 gate 工具的中间层；
  - `minimal`：弱模型/强约束 Host；
- 工具输入 Schema 和输出 Schema；
- read-only、destructive、idempotent、open-world 注解；
- 结构化错误、`next_actions` 和文本回退；
- 按当前工具档过滤 `next_actions`；
- 插件版本、MCP 契约版本和契约摘要；
- Agent contract 资源和任务资源。

### MCP v1 剩余门禁

1. Claude Code、Kimi Code 在真实 Host UI 中执行共享黄金用例；
2. Codex 与 DSH 的普通审图/排板完整 Host UI 黄金用例仍保留为发布步骤；
3. 评估是否将 REST/MCP 运行时载荷也从独立目录迁移到统一对象存储；

已完成：stdin/stdout 之外的远程 `/mcp` 会话、多租户认证、租户绑定、
受控 input/output 路径、operator 角色门禁、租户产物下载、持久化调用审计
和幂等重放、远程输入文件 URI、租户产物 URI、SSE progress、子进程执行和
真实进程终止式取消、跨服务重启可恢复的持久化 MCP session，以及
full/compact/remote-minimal 的合成业务一致性门禁、Codex 启动器检查和
DSH 适配声明检查、Claude Code/Kimi Code 的 stdio 配置与共享启动器检查，
以及 REST/MCP 统一任务列表、状态、确认、修正、取消和
产物下载控制面。REST/MCP 的新旧任务元数据现在统一写入
`unified_jobs.sqlite3`，运行载荷通过 `state_path` 兼容引用。

2026-12-16 新增 `workflow` 工具档和 `stonebot_start_job`，并通过 DSH Web
真实 Host UI 完成 RIVA `LH+BUH` 规格组预览、人工确认、原位 DXF 写出和回读
验证；模型只获得固定 MCP 工具，默认预设不开放终端、文件、网页或子代理。
详见 `docs/dsh-riva-acceptance-2026-12-16.md`。

同日后半段将 DSH 入口收敛为单窗口原生侧栏插件：点击
`stonebot_artificial_layout` 直接在当前 DSH 中创建本地项目工作区与 StoneBot
预设会话；提示词和 MCP client 作用域限定在该预设，`standard` 会话保持默认且
看不到 StoneBot 工具。实现不再需要 PowerShell、第二个 DSH 或新浏览器页面。
详见 `docs/dsh-native-plugin-acceptance-2026-12-16.md`。

满足以上门禁后，MCP 才能称为 v1 完成。

## 第二轨：独立 SaaS Harness

MCP 完成前，SaaS 只做接入准备，不复制业务状态机。

### SaaS Harness v1 范围

- `ModelProvider` 抽象；
- OpenAI-compatible、BYOK 和租户级模型配置；
- 对话上下文裁剪和结构化上下文包；
- 工具档选择；
- `Observe -> Plan -> Execute -> Verify`；
- 有界 `Diagnose -> Replan -> Retry`；
- Token、耗时、步骤和成本预算；
- 人工确认门不可绕过；
- 结构化审计和可回放轨迹；
- 模型不可用时失败关闭或降级到结构化操作。

### SaaS 业务 UI

- 用户上传 DXF；
- 查看审图问题和视觉证据；
- 确认编号图；
- 确认排板板数；
- 提交自由文本修正；
- 比较排板 revision；
- 选择目录并下载两张 DXF；
- 查看任务、模型调用、错误和人工操作历史。

## 开发顺序

1. 完成 MCP 远程传输和租户认证。
2. 完成 MCP progress/cancel/audit。
3. 完成 Codex 与 DSH 的 MCP v1 黄金用例。
4. 接入并验证 Claude Code、Kimi Code。
5. 开始 SaaS `ModelProvider` 和 BYOK。
6. 完成有界自修复 Harness。
7. 完成 SaaS 对话 UI、成本和审计页面。
8. 完成部署、监控、备份、限流和恢复演练。

## 双轨共享验收

- 业务结果只由 Core 产生；
- 所有生产写入经过工具和阶段门禁；
- 所有成功都基于结构化验证和回读；
- 所有修正生成不可变 revision；
- 所有更新和任务都可回退；
- 客户数据不进入 Git；
- 模型和 Host 的差异不能改变业务结果。
