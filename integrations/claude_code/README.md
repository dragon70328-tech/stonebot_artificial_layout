# Claude Code Adapter

This directory is a thin stdio MCP adapter for Claude Code. It contains no
drawing recognition, nesting or delivery logic.

## Project configuration

Copy or merge `integrations/claude_code/.mcp.json` into the repository root as
`.mcp.json`, then start Claude Code from the repository root. Claude Code only
discovers a project-scoped configuration at that location. The configuration
launches the shared Host adapter with the `compact` tool profile and keeps
Claude jobs under:

```text
output/mcp_jobs/claude_code
```

Set `STONEBOT_MCP_DATA_ROOT` before launching Claude Code to use a different
job root. Set `STONEBOT_PYTHON` if the repository virtual environment is not at
the standard `.venv` location.

For manual registration, run from the repository root with the resolved Python
path:

```powershell
claude mcp add --transport stdio --scope local stonebot -- `
  "$(Resolve-Path .\.venv\Scripts\python.exe)" -X utf8 `
  integrations\host_launcher.py --tool-profile compact --host-name claude_code
```

Load `../deepseek_harness/dsh_plugin/prompts/stonebot.md` as the persistent StoneBot
instruction. It requires explicit human decisions at the drawing, nesting and
final-delivery gates.

## Verification status

The declaration and shared launcher are covered by:

```powershell
.\.venv\Scripts\python.exe scripts\check_mcp_conformance.py `
  --json mcp_conformance_report.json
```

This proves configuration shape, UTF-8 stdio startup and tool-profile
consistency. It is not a Claude Code UI acceptance result. The real Host golden
case still requires a Claude Code installation and manual execution of the
shared drawing-to-DXF scenario.

## Security boundary

- Claude never edits DXF files or writes production artifacts directly.
- Human confirmations remain mandatory in the StoneBot workflow state machine.
- The final save directory must be selected by the user.
- Default output is exactly the in-place numbered DXF and nested DXF.
- A Word report is generated only after an explicit user request.
