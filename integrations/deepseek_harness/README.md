# DeepSeek Harness Adapter

StoneBot 通过同一个 MCP Server 接入 Codex 与 DeepSeek Harness，不维护第二套
读图或排板实现。DSH 使用固定的 `workflow` 工具档，模型只负责理解需求、调用
StoneBot 工具、汇报结果并等待人工确认。

## 推荐安装

在仓库根目录执行：

```powershell
python -X utf8 scripts\setup_dsh_profile.py `
  --profile-name stonebot `
  --python .\.venv\Scripts\python.exe `
  --data-root C:\path\to\stonebot-data
```

然后启动：

```powershell
dsh --profile stonebot
```

安装器会生成一个自包含 profile：

- 注册 `dsh-stonebot-artificial-stone-layout` 插件；
- 启动 `--tool-profile workflow`；
- 将默认 Agent 预设切换为 `stonebot`，不暴露终端、文件读写、网页、技能或
  子代理工具；
- 使用 `failOnStartupError: true`，MCP 启动失败时不会带着无工具状态继续；
- 默认模型路由沿用当前账号登录的 `deepseek-account`，可在 profile 的
  `cordis.patch.yml` 中调整。

使用 `--mode headless` 可生成一次性的 headless profile，但 DSH 的 account
provider 只允许在受信任的本地 Web 会话中使用；无界面环境需要自行配置 API key。

## 两种固定业务闭环

普通审图与排板：

```text
stonebot_start_job
  -> drawing gate：用户确认
  -> stonebot_advance_until_gate（省略 gate，由服务端推断）
  -> nesting gate：用户确认
  -> stonebot_choose_output_directory
  -> stonebot_advance_until_gate（final）
```

RIVA / 规格组提取：

```text
stonebot_extract_spec_groups(preview_only=true)
  -> 用户确认 preview_digest
  -> stonebot_extract_spec_groups(
       preview_only=false,
       confirmed_preview_digest=...,
       output_path=用户选择目录下的文件
     )
  -> 原位 DXF 写出与回读验证
```

`workflow` 工具档只包含上述闭环所需的 8 个工具；高级纠正、重排和制造诊断工具
留给 Codex 或 `compact` / `full` 工具档。

## 人工验收记录

2026-12-16 使用本机 DSH Web 会话与 `DeepSeek-V4.1-Flash / High` 完成：

- DSH 默认预设显示为 `stonebot`，组合配置中没有终端、文件编辑或网页工具；
- 模型通过 MCP 调用 `stonebot_extract_spec_groups` 预览 RIVA 私有图纸；
- 预览返回 `51` 组、`153` 个面板几何、`ST-1: 17`、`ST-2: 34`、问题 `0`，
  `preview_digest = 57eaad62a189a656c6d7784f80db46a374c3f00eb2d352889911b30c867f8196`；
- 模型停下等待确认；第二次调用沿用相同参数与摘要后写出 `AC1027` 原位 DXF；
- 回读结果 `readback_verified=true`，源图 SHA-256 未变化；
- 该预览摘要与本地 benchmark / Codex 共用 Core 的结果完全一致。
- 另以 `雪花白洗手台（小利）1.8.dxf` 完成普通审图/排板闭环：6 板件、4 孔洞、
  1 张 3200×1600 大板、出材率 18.3%、校验错误 0、`stage=completed`，模型全程
  仅调用 `workflow` 工具。

完整记录见 [dsh-riva-acceptance-2026-12-16.md](../../docs/dsh-riva-acceptance-2026-12-16.md)。

## 模板插件

`dsh_plugin/` 是仓库内可分发模板。若只需为当前机器生成插件包：

```powershell
python -X utf8 integrations\deepseek_harness\make_local_plugin.py `
  --python .\.venv\Scripts\python.exe `
  --output output\dsh_plugin_local
```

模板中带 `!!js process.env...` 的路径由 DSH 运行时解析；本机自动安装优先使用
上面的 `setup_dsh_profile.py`。
