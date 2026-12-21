# StoneBot-Artificial-Stone-Layout / MCP

## Scope

The first plugin milestone adds a stable Agent-facing boundary without changing
the existing CLI, API, portal, drawing profiles or nesting algorithms.

```text
Codex / DeepSeek Harness / Claude Code / Kimi Code / Web / CLI
  -> stonebot_* tools
  -> PluginJobService
  -> AgentRuntime + WorkflowSession
  -> existing deterministic Stonebot core
```

MCP 是主协议；各平台插件是薄适配器，不得复制 StoneBot 的识别、排板或校验逻辑。

## Stable workflow

```text
stonebot_analyze_drawing
  -> optional subject listing / correction loop
  -> stonebot_configure_nesting
  -> stonebot_confirm_drawing
  -> stonebot_confirm_nesting
  -> stonebot_finalize_job
```

The three confirmation calls correspond to the existing drawing, board-count
and final-output gates. Agent prose cannot bypass those gates.

## Circular-saw secondary policy

Bridge jobs may include `circular_saw_diameter_mm`, `saw_plunge_extra_mm`
(default 2) and `saw_safety_margin_mm` (default 0).  The core calculates:

```text
H = thickness + plunge_extra
clearance = sqrt(diameter * H - H * H) + safety_margin
```

The result is an internal-plunge clearance, not a global `min_gap` and not
kerf.  It is compared only after total sheet count: minimum sheets always win,
then same-count layouts with fewer insufficient reflex cut points win.  A
clearance deficit is reported but never silently adds another sheet.

## Harness portability

The plugin publishes a portable Agent contract at
`stonebot://agent-contract`. It has three tool profiles:

- `full`: Codex or a Harness with a reliable multi-step tool loop.
- `compact`: lower-level Harnesses that can select business tools but should
  use `stonebot_advance_until_gate` for each explicit human gate.
- `minimal`: weak models or highly constrained Harnesses, exposing only the
  drawing review, correction, nesting configuration, gate, status and delivery
  tools.

All profiles call the same `PluginJobService`, workflow state machine and
verification code.

The conformance gate:

```powershell
python -X utf8 scripts\check_mcp_conformance.py `
  --json mcp_conformance_report.json
```

runs one synthetic drawing through `full`, `compact` and remote `minimal`
transports and compares stages, parts, holes, numbered parts, sheet count,
yield, validation errors and artifact types. It verifies tool-contract
consistency. It also launches the Codex plugin launcher with the `minimal`
profile, checks the DSH adapter declaration, and verifies the Claude Code and
Kimi Code stdio configurations through the shared Host launcher. It does not
replace manual acceptance in each Host UI.

Every tool publishes an `outputSchema`, and the initialized MCP server reports
the current schema/version/tool-profile contract digest. `next_actions` is
filtered to tools available in the active profile, so a weak model is never
directed to a hidden tool.

The adapter matrix is Codex, DeepSeek Harness, Claude Code and Kimi Code.
Codex and DeepSeek Harness remain the Host UI reference implementations.
Claude Code and Kimi Code currently have verified stdio declarations and launch
tests under `integrations/`; their Host UI golden cases are still pending. A
new platform is supported only after it passes the shared golden cases and
delivery policy; listing or invoking tools alone is not sufficient.

## Adaptive profile learning

A confirmed correction can create a project-scoped `ProfilePatch` candidate.
The patch records before/after values, evidence counts, the source job and the
target corrected counts. Candidate patches are stored under the plugin data
root and do not change the live profile.

After explicit user approval, `stonebot_accept_profile_patch`:

1. re-reads the source drawing with the base and candidate profiles;
2. compares panel, hole and number counts to the corrected target;
3. replays every available validated fixture for the same base profile;
4. rejects candidates that regress the current drawing or historical cases;
5. writes a versioned project profile override while leaving the base profile
   unchanged.

`stonebot_review_profile_patch` performs the same validation as a dry run and
writes a self-contained HTML review containing rule differences, current
drawing counts and historical replay results. Activation always revalidates.

For weak Harnesses, `stonebot_rename_panels` provides a direct multi-panel
numbering operation and builds the underlying `CorrectionPlan` internally.

New jobs in that project use a matching override by drawing fingerprint. An
override can be rejected or superseded without changing `drawing_profiles/`.
`stonebot_list_profile_overrides` exposes active overrides and activation
history; `stonebot_rollback_profile_override` restores the previous version or
the immutable base profile.

## Number ownership

Profile learning changes recognition rules, not the business mapping between a
label and a panel. When a drawing contains valid labels, Stonebot preserves the
label position/containment mapping even when panel discovery order differs.
Agents must not relabel panels by array order.

For the Snow White fixture the verified mapping is `p0=XST-4`, `p1=XST-1`,
`p2=XST-2`, `p3=XST-3`, `p4=XST-5` and `p5=XST-6`. A plugin-service regression
test locks this mapping. Automatic `P-*` numbering and explicit
`stonebot_rename_panels` calls are reserved for missing or user-confirmed
labels.

## Delivery policy

The plugin never treats its internal staging folder as a user deliverable. At
the final gate the Agent must call `stonebot_choose_output_directory`, which
opens a native folder picker. Canceling the picker leaves the job at the final
gate and writes no deliverable.
The selected absolute directory is then required by
`stonebot_finalize_job` (or by the compact final gate).

Before any tool writes the original-position DXF, the Host must ask how parts
should be coded. If original codes exist, explicitly ask whether to preserve or
change them. The default original-position DXF contains only recognized
geometry and the chosen codes; dimensions, material/thickness labels, closure
notes and other annotations require `numbered_dxf_options` to be explicitly
enabled by user request.

Default delivery is exactly two files:

1. the in-place numbered DXF;
2. the nested DXF.

The material-summary XLSX is optional. Ask the user explicitly whether to
include it and pass `include_material_summary=true` only when chosen; omitted or
`false` must produce a two-DXF delivery with no XLSX.

No report file is generated by default. A Word report is produced only when
the user explicitly requests it, using a second user-selected directory and
`stonebot_export_word_report`. The DOCX writer is implemented with Python's
standard library so the plugin does not add an Office runtime dependency.

## Artificial-stone texture effect

After a job is completed, `stonebot_generate_textured_drawing` can project a
reusable artificial-stone pattern image onto the active nesting and write a
textured in-place DXF plus per-part PNG files and previews. The pattern image
covers the usable sheet area exactly and does not include the oversize
allowance. One pattern may be reused for every sheet of the mapped material.

This milestone does not support natural-stone per-sheet images, per-sheet
edge recognition or defect avoidance. Those belong to a separate future
workflow and must not be passed to the artificial-stone texture tool.

## Manual layout adjustment propagation

After completion, `stonebot_propagate_layout_adjustment` accepts a nested DXF
that the user saved after moving whole part GROUPs on one reference sheet.
The service:

- matches boards by sheet dimensions and the multiset of canonical part shapes;
- applies the reference sheet's relative translations to identical inventories;
- leaves part geometry, numbers, holes and rotations unchanged;
- validates bounds, overlap, label ownership and hole ownership before moving
  each target sheet;
- skips a target atomically when validation fails;
- writes a new DXF plus JSON manifest into a user-selected directory.

This never changes the sheet count and never edits the user's adjusted input.

## Circular-saw audit

`stonebot_audit_saw_clearance` audits an existing nested DXF without changing
it.  Given the blade diameter and sheet thickness, it calculates the half-chord
at `thickness + plunge_extra`, checks pronounced outer reflex cut points
against other parts on the same sheet, and returns:

- overall `safe` result and minimum neighbour clearance;
- sheet-level checked/insufficient counts;
- affected `part -> neighbour` pairs with coordinates and deficits;
- an explicit limitation note because this is not a full CAM simulation.

The same audit is available from the CLI:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\audit_saw_clearance.py `
  "排板.dxf" --diameter 350 --thickness 20 --fail-on-risk
```

`stonebot_repair_saw_clearance` performs deterministic local repair while
holding the sheet count and part inventory fixed.  It translates whole part
GROUPs, validates bounds/overlap/min-gap for every candidate, and writes a new
DXF only after all accepted sheet moves are planned.  A sheet that cannot be
improved is left unchanged and listed as unresolved.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\repair_saw_clearance.py `
  "排板.dxf" --diameter 350 --thickness 20 `
  --output-dxf "排板_让刀修复.dxf"
```

## Isolation

Development uses a separate workspace copy so the stable working repository
remains on `master`. Plugin jobs use `STONEBOT_MCP_DATA_ROOT`; the default is
`output/mcp_jobs`, not the normal live output location.

## Remote MCP transport

The SaaS API exposes an authenticated Streamable-HTTP-compatible endpoint at:

```text
POST   /mcp
DELETE /mcp
POST   /mcp/inputs/{filename}
GET    /mcp/artifacts
GET    /mcp/artifacts/{path}
```

The client must call `initialize` with tenant credentials. The response returns
`Mcp-Session-Id`; later requests must include that header and
`MCP-Protocol-Version`. Mutating tool calls require the `operator` role.

Session metadata is persisted under `<data-root>/mcp_sessions/`. Any API worker
sharing the data root can reload the tenant, tool profile and timestamps after a
service restart. Expired sessions are removed after 24 hours, with a default
maximum of 256 records.

REST and MCP jobs share one control plane:

- `GET /jobs` lists both sources and marks each entry as `rest` or `mcp`;
- `GET /jobs/{id}` resolves either source;
- confirmation, structured correction, cancellation and artifact download
  dispatch to the matching runtime;
- REST-only task rows/events return an explicit empty or conflict response for
  MCP jobs.

Their control-plane metadata is persisted in one SQLite registry:

```text
<data-root>/unified_jobs.sqlite3
```

REST and MCP creates/updates upsert the same `unified_jobs` table. Legacy job
directories are indexed automatically and remain readable through
`state_path`. Runtime payloads remain in their existing directories during this
compatibility phase, so the registry does not pretend that MCP jobs are
AgentRuntime jobs.

Remote sessions are tenant-bound:

- `tenant_id` is injected from authentication;
- a supplied different tenant is rejected;
- every job operation verifies the job tenant;
- input paths must remain inside the tenant root;
- output paths must remain inside the tenant-controlled `mcp_outputs` root;
- server-side folder pickers are disabled.

Each remote `tools/call` runs in an isolated Python subprocess. The call is
registered by tenant, MCP session and JSON-RPC request ID. A
`notifications/cancelled` message terminates the running process and the
original call returns `CALL_CANCELLED`.

When the call contains a progress token:

```json
{
  "_meta": {
    "progressToken": "client-progress-1"
  }
}
```

the response uses `text/event-stream`. The server emits
`notifications/progress` with elapsed running time and then the final JSON-RPC
response. Current progress values are an honest liveness indicator, not a
percentage of internal nesting phases.

Deliverables are listed and downloaded only through `/mcp/artifacts`, which is
scoped to the authenticated tenant.

Remote DXF inputs should be uploaded with `/mcp/inputs/{filename}`. The response
returns a tenant-local URI instead of a server path:

```text
stonebot://remote-input/<content-prefix>/<safe-name>
```

Tools accept this URI anywhere they accept an input path. Output paths inside
the tenant's `mcp_outputs` are returned in the same way:

```text
stonebot://remote-artifacts/<relative-path>
```

### Remote call audit and idempotency

Every `tools/call` is appended to the tenant audit log:

```text
<tenant>/mcp_audit/tool_calls.jsonl
```

The audit stores tenant, session, request ID, tool name, argument hash, result
hash, status, duration and replay state. Raw arguments and customer paths are
not stored.

Mutating clients may send an idempotency key in MCP metadata:

```json
{
  "name": "stonebot_correct_drawing",
  "arguments": {},
  "_meta": {
    "stonebot/idempotencyKey": "client-request-123"
  }
}
```

The same key and arguments return the stored first response with
`_meta["stonebot/replayed"] = true`. Reusing the key with different arguments
fails with `IDEMPOTENCY_CONFLICT`; a concurrent request fails with
`IDEMPOTENCY_IN_PROGRESS`.

## Current limitations

- MCP jobs use a versioned JSON/WKT context snapshot. Drawing parts, holes,
  correction revisions, nesting results, validation state and artifact paths
  can be restored after a process restart without pickling Shapely objects.
- All current Host adapters link to an external Python runtime; they are not yet
  self-contained cross-machine Runtime packages.
- Claude Code and Kimi Code declarations and shared-launcher checks are
  complete, but their real Host UI acceptance runs are still pending.
- Cloud profile-pack ingestion, validation, signing and rollback are not yet
  implemented.
- Cross-platform business-result conformance is the release gate; tool
  discovery alone is not considered successful integration.
