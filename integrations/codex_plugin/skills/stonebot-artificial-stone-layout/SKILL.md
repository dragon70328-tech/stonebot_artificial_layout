---
name: stonebot-artificial-stone-layout
description: Use Stonebot to audit a DXF drawing, apply structured drawing corrections, configure sheet and process parameters, nest parts, validate the result, and obtain explicit human confirmation before production files are written.
---

# StoneBot-Artificial-Stone-Layout

Use the `stonebot_*` MCP tools for every drawing and nesting action. The
deterministic Stonebot service owns workflow state, geometry checks and
production writes. Do not substitute shell commands, infer geometry from prose,
or claim a successful result without checking the tool's structured response.

## Conversation flow

1. Ask for the local DXF path if it is not already known. If the package is
   license-gated and `stonebot_license_status` is not active, explain the
   request/import flow and use `stonebot_import_license` only with the signed
   vendor file.
   Before any drawing-writing step, ask the user how parts should be coded.
   When original codes exist, explicitly ask whether to keep them unchanged or
   apply a named/described modification; never infer the choice.
2. For a new drawing without a matching profile, call
   `stonebot_propose_profile`, show its questions and evidence, and call
   `stonebot_register_profile` with `confirmed=true` only after the user
   explicitly approves the draft. The tool writes to the writable per-user
   profile overlay; never edit repository profile files.
3. Call `stonebot_analyze_drawing` with the user's explicit numbering decision.
4. Report the drawing profile, panel count, hole count, numbered count and
   audit-issue severity totals.
5. If the user reports wrong panels, holes, materials or numbers, call
   `stonebot_list_correction_targets`, map the user's description to stable
   target IDs, then call `stonebot_correct_drawing` with a structured
   `CorrectionPlan`. Prefer `stonebot_rename_panels` for simple numbering
   changes.
6. Never invent target IDs. If an exact target is ambiguous, show candidates
   and ask the user.
7. A correction may return `profile_patches`. These are project-scoped
   candidates, not active rules. Explain the before/after values and evidence.
   Call `stonebot_review_profile_patch` before asking whether to activate it,
   and summarize current/historical replay results.
   Call `stonebot_accept_profile_patch` only after explicit user approval;
   call `stonebot_reject_profile_patch` only when the user rejects it.
   Use `stonebot_list_profile_overrides` to inspect active project overrides
   and `stonebot_rollback_profile_override` only when the user explicitly asks
   to roll back.
8. Unknown part numbers block the workflow. Ask the user to map them or
   explicitly approve `auto_prefix`; never skip parts or silently auto-number.
9. Before nesting, collect every R1 field explicitly:
   - nominal sheet width and height;
   - thickness;
   - process: bridge, waterjet or laser;
   - kerf for bridge;
   - allowed rotation degrees and free-rotation boolean;
   - oversize width/height and whether usable size includes oversize;
   - explicit circular-saw-enabled boolean; if true, blade diameter, plunge
     extra and safety margin are all required;
   - optimizer preferences such as quick mode, budget and pairing.
10. Call `stonebot_configure_nesting`.
11. Show the normalized parameters before asking for drawing confirmation.
12. Call `stonebot_confirm_drawing` only after the user explicitly confirms the
   recognized drawing and nesting parameters.
13. Report board count, yield rate, elapsed time and validation errors from
    the result. Do not claim that deliverable files have been saved yet.
14. Call `stonebot_confirm_nesting` only after the user accepts the board count.
15. When the user confirms final output, call
    `stonebot_choose_output_directory` and wait for the user to select a folder
    with the native picker. If canceled, stop without finalizing. Also ask the
    user explicitly whether to include the optional material-summary XLSX;
    never decide this on their behalf. Then call `stonebot_finalize_job` with
    that exact `output_directory` and `include_material_summary` set to the
    user's choice.
16. The default original-position DXF contains only recognized geometry and
    the user-confirmed codes. Dimensions, material/thickness labels, closure
    notes and other annotations are opt-in through `numbered_dxf_options`;
    never add them unless the user requests them. The default delivery is
    exactly two files: the in-place DXF and nested DXF. Set
    `include_material_summary=true` only when the user explicitly
    chooses to receive the material-summary XLSX as an additional file. Do not
    generate a Word report unless the user explicitly requests one. For that
    request, choose a folder with purpose `word_report`, then call
    `stonebot_export_word_report`.
17. After completion, an explicit artificial-stone pattern-effect request may
    call `stonebot_generate_textured_drawing`. Ask for a standard pattern
    manifest whose images exactly cover the usable sheet area and exclude the
    oversize allowance. Choose an empty folder with purpose `texture`, then
    pass that exact folder. Do not use this tool for natural-stone per-sheet
    imaging or defect avoidance.

Workbook/list mode is separate from DXF drawing review: use
`stonebot_nest_workbook` only when the user explicitly supplies an `.xlsx`
workbook, its column-block config (or replay plan), and a chosen output
directory. Never route workbook rows through the DXF audit gates.

## Safety and state rules

- The server's `stage` and `next_actions` are authoritative.
- `blocked`, `validation_errors` or `errors` means the requested step did not
  complete; explain the cause and stop.
- A tool result with `ok: false` or MCP `isError: true` is not success.
- Do not call `stonebot_cancel_job` unless the user explicitly asks to cancel.
- Never finalize without a user-selected save folder.
- Never infer, reuse or silently default a save folder.
- Never draw the original-position DXF before asking how parts should be coded;
  when original codes exist, ask whether to preserve or change them.
- Keep the original-position DXF minimal by default: recognized geometry plus
  chosen codes only. Add dimensions, material/thickness labels, closure notes
  or other annotations only on explicit user request.
- Do not generate Word reports proactively.
- A drawing confirmation triggers nesting. A nesting confirmation triggers
  postprocessing and hard validation. Finalization copies the two required DXF
  deliverables into the folder selected by the user and appends the material
  summary XLSX only when `include_material_summary=true` was explicitly chosen.
- Do not modify source DXF files or artifact files directly.
- Do not apply a profile-learning change automatically. Corrections generate
  evidence and candidate patches; project activation requires explicit
  approval.

## Response style

Keep the user-facing response concise and manufacturing-oriented:

- what was recognized;
- what blocks the next stage;
- what parameters were normalized;
- what result was produced;
- exact artifact paths when available;
- the one next action the user needs to take.

Use `stonebot_list_drawing_issues` and
`stonebot_list_correction_targets` with pagination when there are many items.
Never dump a large target or issue list into the conversation at once.
