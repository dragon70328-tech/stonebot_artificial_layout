# DeepSeek Harness × StoneBot MCP 验收记录

> 日期：2026-12-16
>
> 结论：第二个模型 DeepSeek Harness 已通过受限 `workflow` MCP 工具档完成
> 普通审图/排板全流程和 RIVA 规格组提取，两套业务结果均与本地 benchmark /
> Codex 共用 Core 的结果一致。

## 环境

- 模型：DeepSeek-V4.1-Flash，推理等级 High
- Host：DeepSeek Harness Web profile `stonebot`
- StoneBot MCP：`--tool-profile workflow`
- 插件版本：`0.2.5`
- MCP contract：`0.2.3`
- 数据目录：`output/dsh_eval_data`
- RIVA 源图：
  `C:\Users\drago\iCloudDrive\Desktop\石英石\RIVA_\RIVA5&6.dxf`
- 源图 SHA-256：
  `b8e49633b651b7ee3cf2daabfaa3ff6d1b5af64cd354d5064fca92d6493d111e`

## Host 隔离

安装器生成的 DSH profile 默认 Agent 预设为 `stonebot`。`dsh --dump-config`
确认该预设只包含：

```text
persona
latest-reminder
tool-ask-user
```

MCP client 为全局 `mcp-stonebot`，使用 `workflow` 工具档。该档只暴露：

```text
stonebot_start_job
stonebot_advance_until_gate
stonebot_job_status
stonebot_choose_output_directory
stonebot_export_capability_gap
stonebot_cancel_job
stonebot_extract_spec_groups
stonebot_get_agent_contract
```

该预设不包含终端、文件系统编辑、网页、技能、子代理或插件管理工具；
`failOnStartupError=true` 保证 MCP 启动失败时不会继续执行。

## 真实交互

测试 conversation 由人工提示驱动，模型没有获得任何脚本或内部工具名以外的执行
路径：

1. 提示模型只调用 `stonebot_get_agent_contract`；模型实际调用了
   `mcp__stonebot__stonebot_get_agent_contract` 并汇报
   `guided_profile=workflow`。
2. 提示模型对 RIVA 执行 `contained_spec_groups` 预览：
   `spec_code=LH+BUH`、`materials=["ST-1","ST-2"]`、
   `min_geometry_per_group=2`、`max_geometry_per_group=3`。模型调用一次
   `stonebot_extract_spec_groups(preview_only=true)` 后停止并请求确认。
3. 用户确认预览摘要并给出受控输出目录。模型再次调用
   `stonebot_extract_spec_groups`，使用相同参数、预览摘要和输出路径，省略
   `overwrite`（默认 false）。

预览业务结果：

```text
groups=51
panel_geometries=153
material_counts={"ST-1": 17, "ST-2": 34}
issue_count=0
preview_digest=57eaad62a189a656c6d7784f80db46a374c3f00eb2d352889911b30c867f8196
```

## 写出与回读

DSH 最终输出：

```text
RIVA5&6_LH+BUH_原位.dxf
size=26097108
sha256=8aa66a9ab4ddc8855961bc9f39483d6dea8db8b8e4497be71f0dfa226e94cea3
dxf_version=AC1027
units=4 (mm)
```

```text
RIVA5&6_LH+BUH_readback.json
sha256=3001d376f481b97371e39ac69be8ca48ac5fe5ae32fc4f41168d847f1df99e8e
readback_verified=true
```

独立复核确认：

- DSH 写出文件包含 51 个 `LH+BUH` 规格组、153 个面板几何，选中实体 739 个；
- 回读报告中的 `preview_digest` 与 `confirmed_preview_digest` 完全相等；
- 源 RIVA DXF 的 SHA-256 前后不变；
- 同一输入在本地 benchmark / Codex 共用 Core 的预览摘要完全相等；
- 模型只调用了 StoneBot MCP 工具，没有调用终端、文件编辑或脚本。

输出文件位于 `output/dsh_riva_eval/`，属于本次验收生成物，不进入 Git。

## 普通审图与排板全流程

同一 DSH 受限 profile 另用真实 `雪花白洗手台（小利）1.8.dxf` 跑完整闭环：

1. 用户给出 DXF 路径、3200×1600 mm、厚 20 mm、桥切、刀缝 5 mm、
   `min_sheets`、`quick=true`、`budget=0`；模型调用一次
   `stonebot_start_job`，在 `drawing` 门停下。
2. 用户确认后，模型调用 `stonebot_advance_until_gate` 且省略 `gate`；服务端从
   `audited` 推断 `drawing`，完成排板并在 `nesting` 门停下。
3. 用户再次确认后，模型继续自动推断门并完成后处理，在 `final` 门停下；此时
   没有写出任何最终文件。
4. 用户在消息中明确选择 `output/dsh_riva_eval`；模型传入精确目录并完成最终
   交付。

验收结果：

```text
drawing_profile=snow_white_basin
parts=6
holes=4
numbered_parts=6
audit_warnings=1 (no error)
sheets=1
yield_rate=18.3%
validation_errors=0
stage=completed
```

交付物：

```text
雪花白洗手台（小利）1.8_numbered_原位.dxf
sha256=3edfbe18f0ce7dd68d3db8448d756dea979a9820498c9fe1ac767551a69ef065

雪花白洗手台（小利）1.8_nested_3200x1600.dxf
sha256=54e847698e73464bc110e5ff6bc655f13fac14b3989a02d7e6dc22ef31805516
EZdxf recover: AC1027, audit has_errors=false

雪花白洗手台（小利）1.8_材料统计.xlsx
sha256=e168652195c5359c674cfa585899942a1c3732ff935859dfb95b51610794d75c
```

对应 job 为 `stonebot-ed95cc2841b84553aac3e816115eaff8`，持久化 manifest
记录 `stage=completed`、`validation_errors=0`，排板 revision 含 1 张板、6 件、
出材率 18.2996%。整个会话 4 轮 9 步，模型只调用 StoneBot `workflow` 工具。

## 可复现检查

```powershell
python -X utf8 scripts\check_mcp_conformance.py
python -X utf8 scripts\setup_dsh_profile.py `
  --profile-name stonebot_eval `
  --python .\.venv\Scripts\python.exe `
  --mode headless `
  --data-root C:\path\to\isolated-data
```

自动化 conformance 比较 `full`、`compact`、`workflow` 和远程 `minimal`；
它负责证明四条路径调用同一 Core 后得到相同业务签名。上面的记录只证明 DSH
真实 Host UI 已经实际跑通，不把 HTML/文本存在本身当作业务结果证明。
