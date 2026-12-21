# StoneBot Rule Versions

This directory is the source of truth for versioned, machine-readable
StoneBot rules.

Rules:

- Each `*.json` file is one immutable `RuleVersion`.
- Publishing a rule change means adding a new version. Existing version
  content must not be edited in place.
- `status` (`draft`, `active`, `retired`) is lifecycle metadata and is excluded
  from `content_digest`, so an old task binding stays valid when a version is
  later retired.
- A production job stores both its `RuleBinding` and a full `RuleVersion`
  snapshot in `manifest.json`. History is resolved from that snapshot even if
  the active rule later changes.
- Prompts, adapters and UI code may explain rules, but must not become an
  alternative source of business truth.

The current baseline is `r4.json` (`stonebot-core` / `r4`).

- `r1` is retired and retained immutable for historical task snapshots.
- `r2` is retired and retained immutable for historical task snapshots. It
  makes the original-position DXF minimal by default: recognized geometry
  plus user-confirmed codes only. Notes, dimensions, material/thickness labels
  and closure checks require an explicit user request.
- `r2` also requires an explicit numbering decision before drawing: when
  original codes exist, ask whether to preserve or change them. Never infer.
- `r3` is retired and retained immutable. It adds mandatory source-curve
  fidelity. When a drawing profile configures
  `acis_region_layers`, every source ACIS `REGION` must match one recognized
  open-polyline part, and both the recognized geometry and written DXF must be
  compared against the true REGION boundary/ARC geometry. Counts, codes, or
  self-closed endpoints alone cannot pass. Any mismatch fails closed and
  blocks output.
- `r4` adds the durable orderly-nesting contract: homogeneous repeated parts
  pair first, only non-repeated/odd leftovers enter the complementary pool,
  complete homogeneous pairs are never split, and candidates fall back when
  sheet count or orientation consistency worsens. Numeric thresholds are
  configurable defaults and effective values must be recorded.
- `r4` also requires every sheet title to carry `material code + per-material
  sequence` (for example `02B-03`) and requires verified Chinese TrueType
  output (`simhei.ttf` + extended family `SimHei`).
