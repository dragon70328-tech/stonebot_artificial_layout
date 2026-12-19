# StoneBot native sidebar plugin for DeepSeek Harness

This bundle adds a `stonebot_artificial_layout` entry under Plugins in the DSH
sidebar. Clicking the StoneBot robot icon creates or reopens the local StoneBot
project workspace and enters a fresh conversation bound to the `stonebot`
Agent preset in the same DSH window.

The `stonebot` preset is scoped:

- it contains the StoneBot prompt, user-question tool and `workflow` MCP client;
- its tools are absent from ordinary `standard` sessions;
- it never overrides the profile's default preset;
- it contains no terminal, filesystem, web, skill or subagent tools.

The bundle does not duplicate drawing recognition or nesting logic. It uses
the local StoneBot project and Python environment materialized at build time.

Build a downloadable package for the current machine:

```powershell
python -X utf8 scripts\build_dsh_plugin.py `
  --project-root . `
  --python .\.venv\Scripts\python.exe `
  --data-root .\output\dsh_eval_data `
  --logo C:\path\to\stonebot_logo.png `
  --output-dir .\output\dsh_plugin_dist `
  --force
```

Install the generated `.tgz` into the DSH profile where the icon should appear:

```powershell
dsh plugin --profile desktop add .\output\dsh_plugin_dist\dsh-stonebot-artificial-stone-layout-0.3.1.tgz
```

The committed template resolves paths from `STONEBOT_PYTHON`,
`STONEBOT_LAUNCHER` and `STONEBOT_ROOT`; the build script replaces those
placeholders with concrete local paths and embeds the processed sidebar icon.
