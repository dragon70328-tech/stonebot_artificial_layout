# DeepSeek Harness Integration

StoneBot 通过同一个 MCP Server 接入 DeepSeek Harness，不维护第二套读图或排板
实现。当前有两种使用形态：

1. **原生侧栏插件（推荐日常使用）**：安装到现有 DSH profile 后，在“插件”下方
   显示机器人图标与 `stonebot_artificial_layout`。点击后在同一 DSH 窗口创建
   本地 StoneBot 工作区并进入 `StoneBot` 预设的空白对话，无需 PowerShell、第二套
   DSH 或浏览器页面。
2. **专用 `stonebot` profile（隔离运行）**：适合固定以 StoneBot 模式启动 DSH 的
   场景；默认预设为 StoneBot，其余标准会话不与它混用。

## 原生侧栏插件

构建当前机器可下载安装的插件包：

```powershell
python -X utf8 scripts\build_dsh_plugin.py `
  --project-root . `
  --python .\.venv\Scripts\python.exe `
  --data-root .\output\dsh_eval_data `
  --logo C:\Users\drago\Desktop\临时文件\stonebot_logo.png `
  --output-dir .\output\dsh_plugin_dist `
  --force
```

生成 `.tgz` 和展开目录后，通过 DSH 插件页的“添加插件”选择包，或使用官方命令：

```powershell
dsh plugin --profile desktop add .\output\dsh_plugin_dist\dsh-stonebot-artificial-stone-layout-0.4.0.tgz
```

插件不会覆盖 `standard` 默认预设；MCP client 位于 `stonebot` 预设内部，因此
StoneBot 工具只出现在 StoneBot 会话中。

## 专用 `stonebot` profile

在仓库根目录执行：

```powershell
python -X utf8 scripts\setup_dsh_profile.py `
  --profile-name stonebot `
  --python .\.venv\Scripts\python.exe `
  --data-root C:\path\to\stonebot-data
```

该脚本写入 profile 级默认预设 `stonebot`。然后启动：

```powershell
dsh --profile stonebot
```

安装器会生成一个自包含 profile：

- 注册 `dsh-stonebot-artificial-stone-layout` 插件与侧栏入口；
- 启动 `--tool-profile workflow`；
- profile 级默认 Agent 预设设为 `stonebot`，不暴露终端、文件读写、网页、技能
  或子代理工具；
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
  -> 询问用户是否随附材料统计
  -> stonebot_advance_until_gate（final，include_material_summary=用户选择）
```

默认只交付原位 DXF 和排板 DXF；只有用户明确选择随附材料统计 Excel 时，
最终门才传 `include_material_summary=true`。

仅生成原位编号 DXF（不排板）：

```text
stonebot_generate_numbered_dxf(dxf_path=用户提供的 DXF)
  -> 读图、审图、按原台面板内编号并生成原位 DXF
  -> 本机原生目录选择窗口，由用户手动选择保存目录
  -> 只交付原位编号 DXF
```

该入口不需要大板尺寸、厚度、加工方式、刀缝或旋转参数，也不会创建排板任务或
排板 DXF。原位编号 DXF 会删除源图旧编号文字、文字标注和尺寸标注，再写入
StoneBot 的居中编号与材料信息。远程 MCP 不能打开服务器本机目录选择器，必须
由用户提供当前租户受控的 `output_directory`。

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

`workflow` 工具档只包含上述闭环所需的 9 个工具；高级纠正、重排和制造诊断工具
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
- 原生侧栏插件在 DSH 0.3.0-rc.2 中通过真实 UI 验收：图标与名称显示在插件列表
  下方，点击后同窗口进入本地项目工作区和 `StoneBot` 预设；StoneBot 会话可见
  8 个 MCP 工具，随后新建的标准会话为 0 个 StoneBot MCP 工具，且默认预设仍为
  “标准模式”。
- 0.3.1 新增纯原位编号入口后，`workflow` 工具档为 9 个工具。`CGR45.dxf`
  在真实 DSH 会话中无需任何排板参数即可进入工具，识别 203 个台面板、306 个
  孔洞并保留 203 个原图台面板内编号；原生保存目录窗口弹出后只保存原位编号
  DXF，未生成排板 DXF。

完整记录见
[dsh-riva-acceptance-2026-12-16.md](../../docs/dsh-riva-acceptance-2026-12-16.md)
、
[dsh-native-plugin-acceptance-2026-12-16.md](../../docs/dsh-native-plugin-acceptance-2026-12-16.md)
和
[dsh-numbered-dxf-only-acceptance-2026-12-16.md](../../docs/dsh-numbered-dxf-only-acceptance-2026-12-16.md)。

## 模板插件

`dsh_plugin/` 是仓库内可分发模板。若只需为当前机器生成插件包：

```powershell
python -X utf8 integrations\deepseek_harness\make_local_plugin.py `
  --python .\.venv\Scripts\python.exe `
  --output output\dsh_plugin_local
```

模板中带 `!!js process.env...` 的路径由 DSH 运行时解析；本机自动安装优先使用
上面的 `setup_dsh_profile.py`。
