# DSH 原生 StoneBot 侧栏插件验收记录

> 日期：2026-12-16
>
> 结论：插件包已在 DSH `0.3.0-rc.2` 真实 UI 中验证。点击侧栏
> `stonebot_artificial_layout` 会在同一个 DSH 窗口内打开本地 StoneBot 工作区和
> `StoneBot` 预设会话；MCP 工具仅存在于该预设，普通标准会话保持原样。

## 实现方式

插件包：`dsh-stonebot-artificial-stone-layout@0.3.0`

- 侧栏：通过 `sidebar.panellist` 注册 `order=2` 的入口，显示从原始
  `stonebot_logo.png` 裁出的 128×128 无文字机器人图标和
  `stonebot_artificial_layout` 名称。
- 导航：点击后 `main` 启动页调用
  `ctx.workspaces.create({ path: PROJECT_ROOT })`，随后调用
  `ctx.uiWorkspace.openWorkspace(workspace.workspaceId, …, { agentPreset:
  "stonebot" })`。DSH 会自动清掉启动面板并切换到对话。
- 预设：`preset-stonebot` 内部包含 persona、latest-reminder、ask-user、
  `lib/preset.js` 提示词行和 `@deepseek-ai/dsh-mcp-client`。
- MCP：`mcp-stonebot` 位于 preset 内部，而不是全局 Host 行。它使用
  `--tool-profile workflow` 和 `failOnStartupError: true`。
- 默认预设：插件包不覆盖 `agent-preset-registry.default`；只有专用
  `stonebot` profile 在 profile patch 中设置默认值。
- 图标：原始 Logo 为 508×528 ARGB PNG；插件的 `assets/stonebot_icon.png`
  为裁去文字后的 128×128 透明 PNG，约 20 KiB。

## 安装与真实 UI 验收

1. 使用 `scripts/build_dsh_plugin.py` 生成：

   ```text
   output/dsh_plugin_dist/dsh-stonebot-artificial-stone-layout-0.3.0.tgz
   ```

2. 使用 DSH 官方插件命令安装到隔离的 Web 验收 profile：

   ```text
   dsh plugin --profile stonebot_native_web add <tarball>
   ```

3. 启动该 profile 并在真实 Web UI 检查：

   - 左侧栏“插件”下方显示机器人图标和 `stonebot_artificial_layout`；
   - 点击后仍是同一个 DSH 窗口，没有 PowerShell、第二个 DSH 或新浏览器页面；
   - 自动新增/选择工作区 `stonebot_artificial_layout_architecture`；
   - 顶部 Agent 预设显示 `StoneBot`，模型为 `DeepSeek-V4.1-Flash High`；
   - 输入框获得焦点并保持空白，可直接输入 DXF 与工艺参数。

4. 随后使用同一插件包通过官方命令安装到本机 `desktop` profile：

   ```text
   dsh plugin --profile desktop add <tarball>
   ```

   实际运行的 DSH Desktop 无需重启即加载新 bundle：左侧栏立即出现机器人图标与
   `stonebot_artificial_layout`。点击后在原桌面窗口内创建
   `stonebot_artificial_layout_architecture` 工作区并进入预设为 `StoneBot` 的
   空白会话，输入框已聚焦，可直接开始审图排板。

5. 工具隔离检查：

   - StoneBot 会话调用 `stonebot_get_agent_contract` 后确认
     `guided_profile="workflow"`，可见 `mcp__stonebot__*` 工具恰好 8 个；
   - 点击“新建会话”后，默认预设为“标准模式”；
   - 标准会话明确看到 `mcp__stonebot__*` 工具数量为 **0**。

6. 业务闭环检查：

   - 在同一原生 StoneBot 会话中请求 RIVA `LH+BUH` 预览；
   - 返回 51 组、153 面板几何、`ST-1: 17`、`ST-2: 34`、问题 0；
   - `preview_digest = 57eaad62a189a656c6d7784f80db46a374c3f00eb2d352889911b30c867f8196`；
   - 模型停在确认门，没有写出文件。

## 与上一版启动方式的比较

上一版通过 PowerShell 启动另一个 `dsh --profile stonebot`，再最小化 PowerShell；
它仍会创建第二套 DSH 与浏览器页面。本版在同一 DSH 中通过 preset 作用域切换完成
入口，满足“进入 DSH 对话界面准备接收审图排板”的原始目的，并保留普通标准会话。
