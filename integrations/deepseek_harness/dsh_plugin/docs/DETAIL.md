# stonebot_artificial_layout

这个插件在 DeepSeek Harness 侧栏“插件”下方加入 StoneBot 图标入口。点击后会：

1. 把本地 StoneBot 项目目录注册为 DSH 工作区；
2. 在当前 DSH 窗口中打开一个绑定 `stonebot` Agent 预设的空白会话；
3. 只在该会话中启用 StoneBot 的 `workflow` MCP 工具和业务提示。

普通 DSH 对话仍使用原来的 `standard` 预设，不会加载 StoneBot 工具。无需 PowerShell、
第二个 DSH 进程或浏览器页面。

在空白 StoneBot 对话中可直接输入 DXF 路径、大板尺寸、厚度、加工方式、刀缝和旋转要求。
系统会在图纸确认、排板确认与最终交付前停下来等待人工确认。

本插件使用本机已克隆的 StoneBot 项目和 Python 环境；安装包中的项目路径、Python 路径和
MCP 数据目录由 `scripts/setup_dsh_profile.py` 或 `scripts/build_dsh_plugin.py` 生成。
