"""Stable Agent-facing protocol for the Stonebot drawing and nesting plugin.

The protocol deliberately exposes a small set of business-level tools.  Agent
harnesses must not orchestrate internal implementation modules or write DXF
files directly.  The plugin service owns workflow gates and delegates all
deterministic work to the existing Stonebot runtime.
"""

from __future__ import annotations

from typing import Any

from src.rule_registry import DEFAULT_RULE_REGISTRY


PLUGIN_VERSION = "0.5.0"
SCHEMA_VERSION = "0.1.0"
MCP_CONTRACT_VERSION = "0.4.0"
MCP_PROTOCOL_VERSION = "2025-06-18"
_ACTIVE_NESTING_RULE = DEFAULT_RULE_REGISTRY.active()
_NESTING_REQUIRED_FIELDS = list(
    _ACTIVE_NESTING_RULE.required_nesting_parameters.required_fields
)

COMMON_TOOL_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": True,
    "properties": {
        "ok": {"type": "boolean"},
        "job_id": {"type": "string"},
        "stage": {"type": "string"},
        "blocked": {"type": "boolean"},
        "confirmation_required": {"type": "boolean"},
        "next_actions": {
            "type": "array",
            "items": {"type": "string"},
        },
        "errors": {
            "type": "array",
            "items": {"type": "string"},
        },
        "error": {
            "anyOf": [
                {
                    "type": "object",
                    "additionalProperties": True,
                },
                {"type": "null"},
            ],
        },
    },
}


def _object_schema(
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required or [],
    }


def _job_id() -> dict[str, str]:
    return {"type": "string", "minLength": 1}


def _decision() -> dict[str, Any]:
    return {
        "type": "string",
        "enum": ["confirm", "cancel"],
    }


def _include_material_summary() -> dict[str, Any]:
    return {
        "type": "boolean",
        "default": False,
        "description": (
            "Attach the optional material-summary XLSX to this delivery only "
            "when the user explicitly chooses to include it. Omit or pass "
            "false for the default two-DXF delivery."
        ),
    }


def _numbered_dxf_options() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "description": (
            "Optional annotations for the original-position DXF. Omit every "
            "field for the default minimal output: recognized geometry plus "
            "the user-confirmed numbering only."
        ),
        "properties": {
            "include_dimensions": {"type": "boolean", "default": False},
            "include_materials": {"type": "boolean", "default": False},
            "include_closure_checks": {"type": "boolean", "default": False},
            "preserve_original_labels": {"type": "boolean", "default": True},
        },
    }


def _ordered_pairing_parameters() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "description": (
            "Optional R4 ordered-pairing threshold overrides. Only valid for "
            "waterjet/laser jobs with pairing=true. Omitted values inherit "
            "from the task-pinned rule and the fully resolved values are "
            "recorded in the manifest, revision, report and NOTES."
        ),
        "properties": {
            "small_area_ratio": {
                "type": "number",
                "exclusiveMinimum": 0,
                "exclusiveMaximum": 1,
            },
            "complementary_min_fill": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": 1,
            },
            "complementary_min_fill_gain": {
                "type": "number",
                "minimum": 0,
                "exclusiveMaximum": 1,
            },
            "complementary_min_saving_mm2": {
                "type": "number",
                "minimum": 0,
            },
            "complementary_min_saving_ratio": {
                "type": "number",
                "exclusiveMinimum": 0,
                "exclusiveMaximum": 1,
            },
            "complementary_min_contact_mm": {
                "type": "number",
                "minimum": 0,
            },
            "complementary_min_contact_ratio": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": 1,
            },
            "complementary_edge_match_tolerance_mm": {
                "type": "number",
                "exclusiveMinimum": 0,
            },
        },
    }


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "stonebot_propose_profile",
        "description": (
            "Analyze a new DXF and write a candidate drawing-profile draft "
            "into the writable user profile area. This never activates the "
            "profile; show questions and wait for explicit user confirmation."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
            },
            ["dxf_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_register_profile",
        "description": (
            "Register a previously proposed profile draft into the writable "
            "per-user profile overlay after explicit user confirmation. "
            "Requires confirmed=true and preserves built-in profiles."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "draft_path": {"type": "string", "minLength": 1},
                "confirmed": {"type": "boolean"},
                "force": {"type": "boolean", "default": False},
            },
            ["dxf_path", "draft_path", "confirmed"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_analyze_drawing",
        "description": (
            "Create a Stonebot job from a local DXF path, match a drawing "
            "profile, read geometry, audit the drawing, assign numbers and "
            "write an in-place numbered DXF. Returns the first human "
            "confirmation gate. Automatic numbering of unprofiled, "
            "label-rich drawings is blocked. Before calling, ask the user how "
            "parts should be coded; when original codes exist, explicitly ask "
            "whether to keep them or change them."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "tenant_id": {"type": "string", "default": "default"},
                "project_id": {"type": "string"},
                "cold_start": {"type": "boolean", "default": False},
                "use_template": {"type": "boolean", "default": False},
                "numbered_dxf_options": _numbered_dxf_options(),
            },
            ["dxf_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_start_job",
        "description": (
            "Guided workflow entry for lower-complexity models. Validates "
            "the complete nesting configuration, reads and audits the DXF, "
            "then stores the nesting parameters in one deterministic call. "
            "It stops at the drawing confirmation gate and never confirms or "
            "writes final deliverables by itself. Before calling, ask the user "
            "how parts should be coded; if original codes exist, ask whether "
            "to keep or change them."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "tenant_id": {"type": "string", "default": "default"},
                "project_id": {"type": "string"},
                "cold_start": {"type": "boolean", "default": False},
                "use_template": {"type": "boolean", "default": False},
                "numbered_dxf_options": _numbered_dxf_options(),
                "nesting": {
                    "type": "object",
                    "additionalProperties": True,
                    "required": _NESTING_REQUIRED_FIELDS,
                    "description": (
                        "Complete explicit nesting parameters from the "
                        "active RuleVersion. Zero is valid for kerf and "
                        "oversize fields but omission is rejected."
                    ),
                    "properties": {
                        "width_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "height_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "thickness_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "process": {
                            "type": "string",
                            "enum": ["bridge", "waterjet", "laser"],
                        },
                        "kerf_mm": {
                            "type": "number",
                            "minimum": 0,
                            "description": (
                                "Bridge requires > 0. Waterjet/laser must "
                                "explicitly pass 0."
                            ),
                        },
                        "circular_saw_enabled": {
                            "type": "boolean",
                            "description": (
                                "Bridge only and required for bridge: "
                                "explicitly enable or disable circular-saw "
                                "clearance. false forbids saw geometry fields."
                            ),
                        },
                        "circular_saw_diameter_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "saw_plunge_extra_mm": {
                            "type": "number",
                            "minimum": 0,
                        },
                        "saw_safety_margin_mm": {
                            "type": "number",
                            "minimum": 0,
                        },
                        "profile": {
                            "type": "string",
                            "enum": [
                                "textured",
                                "min_sheets",
                                "balanced",
                                "quick",
                                "waterjet",
                                "laser",
                            ],
                        },
                        "rotation_degrees": {
                            "type": "array",
                            "items": {"type": "number"},
                        },
                        "free_rotation": {
                            "type": "boolean",
                        },
                        "min_gap": {"type": "number", "minimum": 0},
                        "usable_width_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "usable_height_mm": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                        },
                        "oversize_enabled": {
                            "type": "boolean",
                            "default": False,
                        },
                        "oversize_mode": {
                            "type": "string",
                            "enum": ["total", "per_side"],
                            "default": "total",
                        },
                        "oversize_width_mm": {
                            "type": "number",
                            "minimum": 0,
                        },
                        "oversize_height_mm": {
                            "type": "number",
                            "minimum": 0,
                        },
                        "usable_includes_oversize": {
                            "type": "boolean",
                            "description": (
                                "Whether the planning area includes the "
                                "declared oversize allowance."
                            ),
                        },
                        "allow_shared_edge": {
                            "type": "boolean",
                            "default": True,
                        },
                        "group_mode": {
                            "type": ["string", "null"],
                            "enum": ["one_set_per_sheet", None],
                        },
                        "slide_to_edge": {
                            "type": "boolean",
                            "default": True,
                        },
                        "align_edges": {
                            "type": "boolean",
                            "default": True,
                        },
                        "first_part_left_edge": {
                            "type": "boolean",
                            "default": False,
                        },
                        "trials": {
                            "type": "integer",
                            "minimum": 1,
                            "default": 1,
                        },
                        "seed": {"type": "integer", "default": 0},
                        "budget": {"type": "number", "minimum": 0},
                        "quick": {"type": "boolean", "default": True},
                        "certified": {
                            "type": "boolean",
                            "default": False,
                        },
                        "pairing": {
                            "type": "boolean",
                            "default": False,
                        },
                        "ordered_pairing_parameters": (
                            _ordered_pairing_parameters()
                        ),
                        "beam": {
                            "type": "boolean",
                            "default": True,
                        },
                        "beam_width": {
                            "type": "integer",
                            "minimum": 1,
                        },
                        "compress": {
                            "type": "boolean",
                            "default": True,
                        },
                        "rect_fast": {
                            "type": "boolean",
                            "default": True,
                        },
                        "low_fill_rework": {
                            "type": "boolean",
                            "default": False,
                        },
                        "low_fill_threshold": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                            "maximum": 1,
                            "default": 0.6,
                        },
                        "candidate_mode": {
                            "type": "string",
                            "enum": [
                                "bbox",
                                "nfp_lite",
                                "contact_blocks",
                            ],
                            "default": "bbox",
                        },
                        "uniform_sheet_mode": {
                            "type": "string",
                            "enum": ["fixed_sheet_uniform"],
                        },
                        "target_sheet_count": {
                            "type": "integer",
                            "minimum": 1,
                        },
                        "cad_output_profile": {
                            "type": "string",
                            "enum": [
                                "r1_ac1027_utf8",
                                "autocad2023_chinese",
                            ],
                        },
                    },
                },
            },
            ["dxf_path", "nesting"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_generate_numbered_dxf",
        "description": (
            "Audit-only workflow for producing the original-position numbered "
            "DXF. Before drawing, the Host must ask the user how parts should "
            "be coded; when original codes exist, ask whether to keep them or "
            "change them, and never infer that choice. The default output "
            "contains only recognized geometry and the chosen codes; optional "
            "dimensions, material/thickness labels and closure notes are added "
            "only when explicitly requested. It then opens a native folder "
            "picker so the user "
            "manually chooses where to save it. No sheet size, thickness, "
            "process, kerf or rotation parameters are required and no nesting "
            "DXF is produced. If output_directory is explicitly supplied by "
            "the user, the picker is skipped; if omitted, the picker is "
            "mandatory."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "tenant_id": {"type": "string", "default": "default"},
                "project_id": {"type": "string"},
                "cold_start": {"type": "boolean", "default": False},
                "output_directory": {
                    "type": "string",
                    "description": (
                        "Optional user-selected absolute folder. Omit it "
                        "when the native folder picker should be shown."
                    ),
                },
                "overwrite": {"type": "boolean", "default": False},
                "numbered_dxf_options": _numbered_dxf_options(),
            },
            ["dxf_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_extract_spec_groups",
        "description": (
            "Extract specification groups from a DXF using a generic strategy. "
            "Call with preview_only=true first and show the preview to the user; "
            "only after explicit user confirmation call again with "
            "preview_only=false, confirmed_preview_digest and output_path to "
            "write the original-position DXF with readback verification."
        ),
        "inputSchema": _object_schema(
            {
                "dxf_path": {"type": "string", "minLength": 1},
                "strategy": {
                    "type": "string",
                    "enum": ["contained_spec_groups"],
                    "default": "contained_spec_groups",
                },
                "spec_code": {"type": "string", "minLength": 1},
                "materials": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "default": [],
                },
                "material_prefix": {
                    "type": "string",
                    "default": "材料：",
                },
                "material_y_tolerance": {
                    "type": "number",
                    "minimum": 0,
                    "default": 2,
                },
                "material_max_dx": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "default": 2500,
                },
                "geometry_max_area": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "default": 5000000,
                },
                "min_geometry_per_group": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                },
                "max_geometry_per_group": {
                    "type": "integer",
                    "minimum": 1,
                },
                "preview_only": {"type": "boolean", "default": True},
                "confirmed_preview_digest": {"type": "string"},
                "output_path": {"type": "string"},
                "report_path": {
                    "type": "string",
                    "description": (
                        "Optional JSON readback report path. "
                        "No report is written unless this is provided."
                    ),
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["dxf_path", "spec_code"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_nest_workbook",
        "description": (
            "Explicit workbook-list bridge nesting mode. Accepts an .xlsx "
            "workbook plus a project column-block config (or a pinned replay "
            "plan), binds the active R1 rule snapshot, writes the DXF and "
            "reproducible plan only into the user-supplied output_directory."
        ),
        "inputSchema": _object_schema(
            {
                "workbook_path": {"type": "string", "minLength": 1},
                "output_directory": {"type": "string", "minLength": 1},
                "config": {"type": "object"},
                "config_path": {"type": "string"},
                "replay_plan": {"type": "string"},
            },
            ["workbook_path", "output_directory"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_configure_nesting",
        "description": (
            "Set the sheet, process and optimizer parameters for this job. "
            "At the audited stage it only stores them (nesting starts at "
            "stonebot_confirm_drawing). After nesting has been reported it "
            "applies the new values and immediately re-nests the SAME "
            "confirmed drawing: use this to change rotation limits, sheet "
            "size, kerf, process, or whether the oversize allowance counts "
            "as usable area. Every re-nest appends an immutable revision; "
            "earlier revisions stay available for comparison and rollback. "
            "For bridge jobs, circular_saw_diameter_mm adds a same-sheet-count "
            "internal saw-clearance preference; it never increases sheet "
            "count automatically. "
            "To let the oversize allowance take part in planning, pass "
            "usable_width_mm/usable_height_mm equal to the physical size."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "width_mm": {"type": "number", "exclusiveMinimum": 0},
                "height_mm": {"type": "number", "exclusiveMinimum": 0},
                "thickness_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "process": {
                    "type": "string",
                    "enum": ["bridge", "waterjet", "laser"],
                },
                "kerf_mm": {
                    "type": "number",
                    "minimum": 0,
                    "description": (
                        "Bridge requires > 0. Waterjet/laser must explicitly "
                        "pass 0."
                    ),
                },
                "circular_saw_enabled": {
                    "type": "boolean",
                    "description": (
                        "Bridge only and required for bridge: explicitly "
                        "enable or disable circular-saw clearance."
                    ),
                },
                "circular_saw_diameter_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "saw_plunge_extra_mm": {
                    "type": "number",
                    "minimum": 0,
                },
                "saw_safety_margin_mm": {
                    "type": "number",
                    "minimum": 0,
                },
                "profile": {
                    "type": "string",
                    "enum": [
                        "textured",
                        "min_sheets",
                        "balanced",
                        "quick",
                        "waterjet",
                        "laser",
                    ],
                },
                "rotation_degrees": {
                    "type": "array",
                    "items": {"type": "number"},
                },
                "free_rotation": {"type": "boolean"},
                "min_gap": {"type": "number", "minimum": 0},
                "usable_width_mm": {"type": "number", "exclusiveMinimum": 0},
                "usable_height_mm": {"type": "number", "exclusiveMinimum": 0},
                "oversize_enabled": {"type": "boolean", "default": False},
                "oversize_mode": {
                    "type": "string",
                    "enum": ["total", "per_side"],
                    "default": "total",
                },
                "oversize_width_mm": {
                    "type": "number",
                    "minimum": 0,
                },
                "oversize_height_mm": {
                    "type": "number",
                    "minimum": 0,
                },
                "usable_includes_oversize": {
                    "type": "boolean",
                },
                "allow_shared_edge": {"type": "boolean", "default": True},
                "group_mode": {
                    "type": ["string", "null"],
                    "enum": ["one_set_per_sheet", None],
                },
                "slide_to_edge": {"type": "boolean", "default": True},
                "align_edges": {"type": "boolean", "default": True},
                "first_part_left_edge": {
                    "type": "boolean",
                    "default": False,
                },
                "trials": {"type": "integer", "minimum": 1, "default": 1},
                "seed": {"type": "integer", "default": 0},
                "budget": {"type": "number", "minimum": 0, "default": 0},
                "quick": {"type": "boolean", "default": True},
                "certified": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Certified deterministic mode: removes every "
                        "wall-clock branch from the nesting engine so the "
                        "same input in the same environment always produces "
                        "the identical layout. Bridge process only; slower."
                    ),
                },
                "pairing": {"type": "boolean", "default": False},
                "ordered_pairing_parameters": _ordered_pairing_parameters(),
                "beam": {"type": "boolean", "default": True},
                "beam_width": {"type": "integer", "minimum": 1},
                "compress": {"type": "boolean", "default": True},
                "rect_fast": {"type": "boolean", "default": True},
                "low_fill_rework": {"type": "boolean", "default": False},
                "low_fill_threshold": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "maximum": 1,
                    "default": 0.6,
                },
                "candidate_mode": {
                    "type": "string",
                    "enum": [
                        "bbox",
                        "nfp_lite",
                        "contact_blocks",
                    ],
                    "default": "bbox",
                },
                "uniform_sheet_mode": {
                    "type": "string",
                    "enum": ["fixed_sheet_uniform"],
                },
                "target_sheet_count": {
                    "type": "integer",
                    "minimum": 1,
                },
                "cad_output_profile": {
                    "type": "string",
                    "enum": [
                        "r1_ac1027_utf8",
                        "autocad2023_chinese",
                    ],
                },
            },
            ["job_id", *_NESTING_REQUIRED_FIELDS],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_list_drawing_issues",
        "description": (
            "Read a page of drawing audit issues. Use this instead of asking "
            "for all issues in the job status."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "type": {"type": "string"},
                "severity": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            },
            ["job_id"],
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_list_correction_targets",
        "description": (
            "Read a page of recognized panels, holes and unrecognized closed "
            "entities with stable target IDs for correction plans."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "query": {"type": "string"},
                "include_unrecognized": {
                    "type": "boolean",
                    "default": True,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            },
            ["job_id"],
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_correct_drawing",
        "description": (
            "Apply a structured CorrectionPlan to the numbered drawing and "
            "generate a new immutable revision. Only use target IDs returned "
            "by stonebot_list_correction_targets."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "plan": {
                    "type": "object",
                    "required": ["instruction", "operations"],
                    "properties": {
                        "plan_id": {"type": "string"},
                        "instruction": {"type": "string", "minLength": 1},
                        "operations": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"type": "object"},
                        },
                        "created_by": {
                            "type": "string",
                            "enum": ["user", "ai", "system"],
                        },
                        "feedback_scope": {
                            "type": "string",
                            "enum": ["project", "global"],
                        },
                    },
                },
            },
            ["job_id", "plan"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_rename_panels",
        "description": (
            "High-level correction for renaming several recognized panels. "
            "Use stable target IDs returned by "
            "stonebot_list_correction_targets."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "instruction": {
                    "type": "string",
                    "default": "按用户要求修正编号",
                },
                "renames": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["target_id", "new_number"],
                        "properties": {
                            "target_id": {"type": "string", "minLength": 1},
                            "new_number": {"type": "string", "minLength": 1},
                        },
                    },
                },
            },
            ["job_id", "renames"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_confirm_drawing",
        "description": (
            "Close the human drawing gate. A confirm decision also starts "
            "nesting using the parameters previously supplied to "
            "stonebot_configure_nesting."
        ),
        "inputSchema": _object_schema(
            {"job_id": _job_id(), "decision": _decision()},
            ["job_id", "decision"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_confirm_nesting",
        "description": (
            "Close the human board-count gate. A confirm decision runs "
            "postprocessing and deterministic geometry/process validation."
        ),
        "inputSchema": _object_schema(
            {"job_id": _job_id(), "decision": _decision()},
            ["job_id", "decision"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_rollback_nesting",
        "description": (
            "Switch the active nesting result to a previous immutable "
            "revision listed in nesting_revisions. History is never "
            "overwritten; a validated revision can be delivered again "
            "without re-validation."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "revision_id": {
                    "type": "string",
                    "description": (
                        "Target revision id (nr-...) from "
                        "nesting_revisions in the job state."
                    ),
                },
            },
            ["job_id", "revision_id"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_choose_output_directory",
        "description": (
            "Open a local folder picker so the user can choose where "
            "deliverables are saved. Call this before final DXF delivery, "
            "an explicitly requested Word report, or an artificial-stone "
            "texture package. The texture target must be empty. Never infer "
            "or silently reuse a save directory."
        ),
        "inputSchema": _object_schema(
            {
                "purpose": {
                    "type": "string",
                    "enum": ["delivery", "word_report", "texture"],
                    "default": "delivery",
                }
            }
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_finalize_job",
        "description": (
            "Close the final gate and copy the two required deliverables into "
            "the user-selected folder: the in-place numbered DXF and the "
            "nested DXF. A save directory is mandatory. Set "
            "include_material_summary=true only when the user explicitly "
            "chooses to also receive the material-summary XLSX; otherwise the "
            "delivery contains exactly two DXF files. No Word report is "
            "generated by this tool. The server blocks this action when hard "
            "validation fails."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "decision": _decision(),
                "output_directory": {
                    "type": "string",
                    "minLength": 1,
                },
                "overwrite": {"type": "boolean", "default": False},
                "include_material_summary": _include_material_summary(),
            },
            ["job_id", "decision", "output_directory"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_generate_textured_drawing",
        "description": (
            "After a job is completed, project reusable artificial-stone "
            "pattern images onto the active nesting and write a texture "
            "in-place DXF. Each pattern image represents the complete usable "
            "sheet area and excludes oversize allowance. The output package "
            "contains the textured DXF, per-part PNG files, previews and a "
            "manifest. Natural-stone per-sheet imaging and defect avoidance "
            "are not supported by this tool."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "pattern_manifest_path": {
                    "type": "string",
                    "minLength": 1,
                },
                "output_directory": {
                    "type": "string",
                    "minLength": 1,
                },
                "image_reference_mode": {
                    "type": "string",
                    "enum": ["absolute", "relative"],
                    "default": "absolute",
                },
                "archive": {"type": "boolean", "default": False},
            },
            ["job_id", "pattern_manifest_path", "output_directory"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_export_word_report",
        "description": (
            "Generate a Word nesting report only when the user explicitly "
            "requests a Word report. First ask for a save folder with "
            "stonebot_choose_output_directory."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "output_directory": {
                    "type": "string",
                    "minLength": 1,
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["job_id", "output_directory"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_propagate_layout_adjustment",
        "description": (
            "After the user saves a manually adjusted nested DXF, propagate "
            "the chosen reference Sheet_n layout to sheets with an identical "
            "part-shape inventory. Only whole-GROUP translations are applied; "
            "part geometry, numbering, holes and rotations are unchanged. "
            "Each target sheet is validated for bounds and overlap and is "
            "skipped atomically on failure. This never changes sheet count."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "adjusted_dxf_path": {
                    "type": "string",
                    "minLength": 1,
                },
                "reference_sheet": {
                    "type": "integer",
                    "minimum": 1,
                },
                "output_directory": {
                    "type": "string",
                    "minLength": 1,
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            [
                "job_id",
                "adjusted_dxf_path",
                "reference_sheet",
                "output_directory",
            ],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_audit_saw_clearance",
        "description": (
            "Audit a nested DXF for circular-saw neighbour-cutting risk. "
            "The check uses the blade half-chord at the requested cutting "
            "depth and tests pronounced outer reflex cut points against other "
            "parts on the same sheet. It returns structured hit pairs, sheet "
            "metrics and a conservative limitation note; it does not modify "
            "the DXF."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "nested_dxf_path": {"type": "string", "minLength": 1},
                "diameter_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "thickness_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "plunge_extra_mm": {
                    "type": "number",
                    "minimum": 0,
                    "default": 2,
                },
                "safety_margin_mm": {
                    "type": "number",
                    "minimum": 0,
                    "default": 0,
                },
            },
            ["job_id", "diameter_mm"],
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_repair_saw_clearance",
        "description": (
            "Move whole part GROUPs within the existing sheets to remove "
            "circular-saw neighbour-cutting risks. Sheet count, part count, "
            "geometry, numbering, holes and rotations are unchanged. Each "
            "candidate is checked for sheet bounds, overlap and optional "
            "minimum gap. Unsafe sheets remain unchanged and are reported as "
            "unresolved. Writes a new DXF and JSON repair manifest."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "nested_dxf_path": {"type": "string", "minLength": 1},
                "diameter_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "thickness_mm": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                },
                "plunge_extra_mm": {
                    "type": "number",
                    "minimum": 0,
                    "default": 2,
                },
                "safety_margin_mm": {
                    "type": "number",
                    "minimum": 0,
                    "default": 0,
                },
                "min_gap_mm": {
                    "type": "number",
                    "minimum": 0,
                    "default": 0,
                },
                "max_moves_per_sheet": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 12,
                },
                "output_directory": {
                    "type": "string",
                    "minLength": 1,
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["job_id", "diameter_mm", "output_directory"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_advance_until_gate",
        "description": (
            "Guided-workflow command for one explicit human confirmation. "
            "Omit gate to let Stonebot infer the only pending gate from the "
            "current stage; an explicit mismatch is rejected. It runs the "
            "same deterministic action as the corresponding confirm tool and "
            "stops at the next gate."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "gate": {
                    "type": "string",
                    "enum": ["drawing", "nesting", "final"],
                    "description": (
                        "Optional compatibility override. Omit it in guided "
                        "workflows so Stonebot derives the pending gate."
                    ),
                },
                "decision": _decision(),
                "output_directory": {"type": "string"},
                "overwrite": {"type": "boolean", "default": False},
                "include_material_summary": _include_material_summary(),
            },
            ["job_id", "decision"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_get_agent_contract",
        "description": (
            "Return the portable Stonebot Agent contract, including workflow "
            "gates, policies and tool profiles for Codex or a lower-level "
            "Harness adapter."
        ),
        "inputSchema": _object_schema(
            {
                "profile": {
                    "type": "string",
                    "enum": ["full", "compact", "minimal", "workflow"],
                    "default": "full",
                }
            }
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_list_profile_patches",
        "description": (
            "List project-scoped candidate profile patches generated from "
            "confirmed drawing corrections. Listing never activates a patch."
        ),
        "inputSchema": _object_schema(
            {
                "tenant_id": {"type": "string"},
                "project_id": {"type": "string"},
                "status": {
                    "type": "string",
                    "enum": [
                        "candidate",
                        "validated",
                        "active",
                        "rejected",
                    ],
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            }
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_accept_profile_patch",
        "description": (
            "Validate and activate one candidate profile patch as a "
            "project-scoped override. Call only after explicit user approval."
        ),
        "inputSchema": _object_schema(
            {"patch_id": {"type": "string", "minLength": 1}},
            ["patch_id"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_review_profile_patch",
        "description": (
            "Dry-run one candidate profile patch against the corrected "
            "source drawing and all available historical fixtures for the "
            "base profile. This never activates the patch."
        ),
        "inputSchema": _object_schema(
            {"patch_id": {"type": "string", "minLength": 1}},
            ["patch_id"],
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_reject_profile_patch",
        "description": (
            "Reject a candidate profile patch. Call only after explicit user "
            "decision."
        ),
        "inputSchema": _object_schema(
            {"patch_id": {"type": "string", "minLength": 1}},
            ["patch_id"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_list_profile_overrides",
        "description": (
            "List active project profile overrides and their activation "
            "history. This is read-only."
        ),
        "inputSchema": _object_schema(
            {
                "tenant_id": {"type": "string", "default": "default"},
                "project_id": {"type": "string", "minLength": 1},
                "base_profile_name": {"type": "string"},
            },
            ["project_id"],
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_rollback_profile_override",
        "description": (
            "Roll a project profile override back to its previous version or "
            "to the immutable base profile. Call only after explicit user "
            "approval."
        ),
        "inputSchema": _object_schema(
            {
                "tenant_id": {"type": "string", "default": "default"},
                "project_id": {"type": "string", "minLength": 1},
                "base_profile_name": {"type": "string", "minLength": 1},
                "target_patch_id": {"type": "string"},
            },
            ["project_id", "base_profile_name"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_job_status",
        "description": (
            "Return a compact job summary, validation state, next actions and "
            "artifact references."
        ),
        "inputSchema": _object_schema({"job_id": _job_id()}, ["job_id"]),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_license_status",
        "description": (
            "Return the local device entitlement state, expiry, grace period "
            "and whether production delivery is currently allowed."
        ),
        "inputSchema": _object_schema({}),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_import_license",
        "description": (
            "Import a vendor-signed offline license bound to this "
            "installation. Other business tools remain blocked until the "
            "license verifies successfully."
        ),
        "inputSchema": _object_schema(
            {"license_path": {"type": "string", "minLength": 1}},
            ["license_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_export_task_capsule",
        "description": (
            "Export the complete resumable job state, confirmed drawing, "
            "nesting revisions and referenced artifacts as one "
            "checksum-verified portable capsule. Use for moving a task to "
            "another computer or a user-selected backup location."
        ),
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "destination": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Absolute or working-directory path for the capsule archive.",
                },
            },
            ["job_id", "destination"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_export_capability_gap",
        "description": (
            "Export a blocked capability gap recorded by a structured error "
            "(for example ambiguous_profile) as a checksum-verified, "
            "code-free reproduction bundle. The bundle contains the gap "
            "evidence, candidate configuration and original DXF for offline "
            "development. It never modifies production code or state."
        ),
        "inputSchema": _object_schema(
            {
                "gap_id": {"type": "string", "minLength": 1},
                "destination": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Output path for the reproduction bundle ZIP."
                    ),
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["gap_id", "destination"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_import_task_capsule",
        "description": (
            "Verify and import a portable task capsule into this local "
            "Runtime. Restores the original job stage and rewrites artifact "
            "paths to the current installation. It never runs capsule code."
        ),
        "inputSchema": _object_schema(
            {
                "capsule_path": {
                    "type": "string",
                    "minLength": 1,
                },
            },
            ["capsule_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_list_jobs",
        "description": "List jobs stored by this Stonebot plugin service.",
        "inputSchema": _object_schema(
            {"tenant_id": {"type": "string"}},
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "stonebot_cancel_job",
        "description": "Cancel a job only when the user explicitly asks.",
        "inputSchema": _object_schema(
            {
                "job_id": _job_id(),
                "reason": {
                    "type": "string",
                    "default": "用户取消任务",
                },
            },
            ["job_id"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
]


def next_actions(stage: str, *, nesting_configured: bool) -> list[str]:
    if stage == "audited":
        actions: list[str] = []
        if not nesting_configured:
            actions.append("stonebot_configure_nesting")
        actions.extend(
            [
                "stonebot_list_drawing_issues",
                "stonebot_list_correction_targets",
                "stonebot_correct_drawing",
                "stonebot_list_profile_patches",
                "stonebot_confirm_drawing",
                "stonebot_advance_until_gate",
                "stonebot_cancel_job",
            ]
        )
        return actions
    if stage == "nested_reported":
        return [
            "stonebot_configure_nesting",
            "stonebot_rollback_nesting",
            "stonebot_audit_saw_clearance",
            "stonebot_repair_saw_clearance",
            "stonebot_confirm_nesting",
            "stonebot_advance_until_gate",
            "stonebot_cancel_job",
        ]
    if stage == "postprocess_confirmed":
        return [
            "stonebot_configure_nesting",
            "stonebot_rollback_nesting",
            "stonebot_audit_saw_clearance",
            "stonebot_repair_saw_clearance",
            "stonebot_choose_output_directory",
            "stonebot_finalize_job",
            "stonebot_advance_until_gate",
            "stonebot_cancel_job",
        ]
    if stage == "completed":
        return [
            "stonebot_generate_textured_drawing",
            "stonebot_propagate_layout_adjustment",
            "stonebot_audit_saw_clearance",
            "stonebot_repair_saw_clearance",
            "stonebot_job_status",
        ]
    if stage == "cancelled":
        return []
    if stage == "blocked":
        return ["stonebot_job_status", "stonebot_cancel_job"]
    return ["stonebot_job_status"]


def tool_result(
    structured: dict[str, Any],
    *,
    is_error: bool = False,
) -> dict[str, Any]:
    """Build an MCP tools/call result while keeping a text fallback."""
    import json

    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    structured,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
        ],
        "structuredContent": structured,
        "isError": is_error,
    }
