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

The current baseline is `r1.json` (`stonebot-core` / `r1`).
