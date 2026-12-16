# StoneBot-Artificial-Stone-Layout for DeepSeek Harness

This bundle mounts `@deepseek-ai/dsh-mcp-client` against StoneBot MCP and
registers the conversational StoneBot system prompt. It does not duplicate
drawing recognition or nesting logic.

The bundle also installs a `stonebot` agent preset containing only the persona,
latest reminder and user-question tool. It does not include terminal,
filesystem, web, skill, subagent or workflow-authoring tools.

For normal local installation, run:

```powershell
python -X utf8 scripts\setup_dsh_profile.py `
  --profile-name stonebot `
  --python .\.venv\Scripts\python.exe
```

The installer materializes concrete absolute paths and copies this dependency-
free bundle into the selected DSH profile. When using the template directly,
set `STONEBOT_PYTHON` and `STONEBOT_LAUNCHER` in the DSH process environment.
The template starts MCP with `--tool-profile workflow`.
