# Kimi Code Adapter

This directory is a thin stdio MCP adapter for Kimi Code. The installed Kimi
Work UI can add a custom stdio MCP server directly; it does not need a second
StoneBot engine.

## Add the server

In `设置 > MCP 服务器 > 添加服务器`, enter:

| Field | Value |
|---|---|
| Name | `stonebot` |
| Transport | `stdio` |
| Command | `python` |
| Args | `-X utf8 integrations/host_launcher.py --tool-profile compact --host-name kimi_code` |
| CWD | the absolute StoneBot repository root |
| Env | leave empty unless an isolated job root or Python path is required |

`mcp_server.json` records the same values for review and migration. Do not
paste the literal `<repository-root>` placeholder into Kimi; replace it with
the absolute repository path in the UI.

The default job root is:

```text
output/mcp_jobs/kimi_code
```

Set `STONEBOT_MCP_DATA_ROOT` in the MCP server environment to override it.
Load `../deepseek_harness/dsh_plugin/prompts/stonebot.md` as Kimi's persistent
StoneBot instruction.

## Verification status

The declaration and shared launcher are checked by
`scripts/check_mcp_conformance.py`. This verifies the exported stdio contract
and the active tool set. It does not claim that the Kimi Work UI golden case has
been executed. That acceptance remains pending until the drawing, confirmation
gates and two-DXF delivery are run manually in Kimi.

## Security boundary

- Kimi must call StoneBot MCP tools instead of reproducing recognition or
  nesting logic in prompts or shell commands.
- Drawing, nesting and final-delivery confirmations cannot be inferred.
- Kimi must not write a deliverable outside the user-selected directory.
- The default delivery contains only the in-place DXF and nested DXF.
