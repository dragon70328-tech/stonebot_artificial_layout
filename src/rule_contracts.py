"""Versioned business-rule contracts.

Rules are data, not hidden defaults in prompts or individual engines.  A
production job pins one :class:`RuleBinding` and persists the full
:class:`RuleVersion` snapshot with the task so later rule releases cannot
change the meaning of historical jobs.
"""

from __future__ import annotations

from enum import Enum
from typing import Iterable, Literal

from pydantic import Field, model_validator

from src.contracts import Contract


class RuleStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class RuleScope(str, Enum):
    SYSTEM = "system"
    COMPANY = "company"
    PROJECT = "project"
    USER = "user"


class OrderedObjective(Contract):
    """One criterion in an ordered lexicographic objective vector."""

    criterion: str = Field(min_length=1)
    direction: Literal["minimize", "maximize"]
    note: str = ""


class StrategyPolicyRule(Contract):
    """Process-specific hard constraints and objective ordering."""

    policy_id: str = Field(min_length=1, pattern=r"^[A-Z][A-Z0-9_-]*$")
    applies_to: list[str] = Field(min_length=1)
    hard_constraints: list[str] = Field(min_length=1)
    objectives: list[OrderedObjective] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "StrategyPolicyRule":
        if len(set(self.applies_to)) != len(self.applies_to):
            raise ValueError("strategy applies_to must not contain duplicates")
        criteria = [item.criterion for item in self.objectives]
        if len(set(criteria)) != len(criteria):
            raise ValueError("strategy objectives must not repeat criteria")
        return self


class NumberedDxfPolicy(Contract):
    """What the review-only original-position DXF may contain."""

    output_mode: Literal["clean_recognized_redraw"]
    retained_content: list[str] = Field(min_length=1)
    optional_content: list[str] = Field(default_factory=list)
    excluded_content: list[str] = Field(min_length=1)
    preserve_part_coordinates: Literal[True]
    regenerate_part_dimensions: bool
    dimension_style_source: Literal["source_drawing"]
    review_only_not_for_production: Literal[True]

    @model_validator(mode="after")
    def validate_content_sets(self) -> "NumberedDxfPolicy":
        overlap = set(self.retained_content) & set(self.excluded_content)
        if overlap:
            raise ValueError(
                "numbered_dxf retained/excluded content overlap: "
                + ", ".join(sorted(overlap))
            )
        optional_overlap = set(self.optional_content) & set(
            self.excluded_content
        )
        if optional_overlap:
            raise ValueError(
                "numbered_dxf optional/excluded content overlap: "
                + ", ".join(sorted(optional_overlap))
            )
        return self


class DeliveryPolicy(Contract):
    """Default and explicitly requested deliverables."""

    default_artifacts: list[str] = Field(min_length=1)
    on_demand_artifacts: list[str] = Field(min_length=1)
    generate_on_demand_only: Literal[True]
    require_user_selected_directory: Literal[True]

    @model_validator(mode="after")
    def validate_disjoint_artifacts(self) -> "DeliveryPolicy":
        overlap = set(self.default_artifacts) & set(self.on_demand_artifacts)
        if overlap:
            raise ValueError(
                "default/on-demand deliverables overlap: "
                + ", ".join(sorted(overlap))
            )
        if len(set(self.default_artifacts)) != len(self.default_artifacts):
            raise ValueError("default_artifacts must not contain duplicates")
        return self


class NestingNotesPolicy(Contract):
    enabled: Literal[True]
    layer: str = Field(min_length=1)
    required_fields: list[str] = Field(min_length=1)
    non_overlap_required: Literal[True]


class RequiredNestingParametersPolicy(Contract):
    required_fields: list[str] = Field(min_length=1)
    explicit_zero_allowed_fields: list[str] = Field(min_length=1)
    saw_decision_field: str = Field(min_length=1)
    saw_activation: Literal["explicit_user_only"]
    saw_required_fields_when_enabled: list[str] = Field(min_length=1)
    audit_only_requires_nesting_parameters: Literal[False]


class NumberingPolicy(Contract):
    authority: Literal["user"]
    supported_modes: list[str] = Field(min_length=1)
    unmatched_behavior: Literal["ask_and_block"]
    auto_number_without_instruction: Literal[False]
    explicit_choice_before_numbered_dxf: bool = False
    original_codes_behavior: Literal[
        "ask_user", "use_original", "unspecified"
    ] = "unspecified"


class CadOutputPolicy(Contract):
    dxf_version: Literal["AC1027"]
    encoding: Literal["utf-8"]
    unit_inheritance: Literal["inherit_source_confirm_if_missing"]
    dimension_format_inheritance: Literal["source_drawing"]
    require_recover_validation: Literal[True]
    require_declared_units: Literal[True]


class AcisRegionCurvePolicy(Contract):
    """Mandatory comparison against authoritative source ACIS REGION curves."""

    enabled_when_profile_configures_region_layers: Literal[True]
    require_one_to_one_region_part_match: Literal[True]
    compare_before_drawing: Literal[True]
    compare_after_drawing: Literal[True]
    compared_geometry: list[str] = Field(min_length=1)
    forbid_straight_chord_substitution: Literal[True]
    require_true_arc_entities: Literal[True]
    quantity_or_closure_only_pass_allowed: Literal[False]
    max_boundary_deviation_mm: float = Field(gt=0)
    max_relative_area_error: float = Field(gt=0, lt=1)
    max_arc_center_error_mm: float = Field(gt=0)
    max_arc_radius_error_mm: float = Field(gt=0)
    max_arc_angle_error_deg: float = Field(gt=0)
    on_failure: Literal["fail_closed_block_output"]


class SourceGeometryFidelityPolicy(Contract):
    acis_region_curves: AcisRegionCurvePolicy


class ModuleNestingParameterPolicy(Contract):
    """Tunable defaults; explicit task values override and must be recorded."""

    configurable: Literal[True]
    override_channel: Literal["ordered_pairing_parameters"]
    override_precedence: Literal["task_explicit_over_rule_default"]
    record_effective_values: Literal[True]
    reject_unknown_or_invalid: Literal[True]
    small_area_ratio: float = Field(gt=0, lt=1)
    complementary_min_fill: float = Field(gt=0, le=1)
    complementary_min_fill_gain: float = Field(ge=0, lt=1)
    complementary_min_saving_mm2: float = Field(ge=0)
    complementary_min_saving_ratio: float = Field(gt=0, lt=1)
    complementary_min_contact_mm: float = Field(ge=0)
    complementary_min_contact_ratio: float = Field(gt=0, le=1)
    complementary_edge_match_tolerance_mm: float = Field(gt=0)


class ModuleNestingPolicy(Contract):
    """Durable business order for homogeneous grouping and remainder pairing."""

    policy_id: Literal["orderly_complementary_pairing_v1"]
    homogeneous_pairs_first: Literal[True]
    protect_complete_homogeneous_pairs: Literal[True]
    complementary_candidate_scope: Literal[
        "non_repeated_and_odd_leftovers_only"
    ]
    lock_one_orientation_per_repeated_family: Literal[True]
    placement_tiers: list[str] = Field(min_length=1)
    candidate_acceptance_order: list[str] = Field(min_length=1)
    reject_if_sheet_count_increases: Literal[True]
    reject_if_homogeneous_orientation_breaks: Literal[True]
    parameters: ModuleNestingParameterPolicy


class SheetAnnotationPolicy(Contract):
    enabled: Literal[True]
    layer: Literal["SHEET_BORDER"]
    label_format: Literal["{material_code}-{material_sequence:02d}"]
    sequence_scope: Literal["per_material"]
    separator: Literal["-"]
    sequence_digits: Literal[2]
    fallback_material_code: Literal["NA"]


class TextRenderingPolicy(Contract):
    encoding: Literal["utf-8"]
    chinese_font_file: Literal["simhei.ttf"]
    chinese_font_family: Literal["SimHei"]
    require_extended_font_data: Literal[True]
    forbid_unverified_ascii_fallback: Literal[True]


class FixedSheetUniformPolicy(Contract):
    mode_id: Literal["fixed_sheet_uniform"]
    activation: Literal["explicit_user_request_only"]
    default_enabled: Literal[False]
    require_sheet_count: Literal[True]
    strict_nonempty_sheet_count: Literal[True]
    reject_below_minimum: Literal[True]
    primary_balance_objective: Literal["material_utilization_spread"]
    secondary_balance_objective: Literal["part_count_spread"]
    final_tie_breaker: Literal["active_process_policy"]


class RuleGovernancePolicy(Contract):
    immutable_versions: Literal[True]
    task_snapshot_required: Literal[True]
    old_jobs_pin_version: Literal[True]
    production_agent_can_modify: Literal[False]
    require_approval: Literal[True]
    require_tests: Literal[True]
    support_rollback: Literal[True]


class RuleVersion(Contract):
    """One complete, immutable business-rule snapshot."""

    ruleset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    status: RuleStatus = RuleStatus.DRAFT
    scope: RuleScope = RuleScope.SYSTEM
    title: str = Field(min_length=1)
    description: str = ""
    effective_date: str = ""
    numbered_dxf: NumberedDxfPolicy
    delivery: DeliveryPolicy
    nesting_notes: NestingNotesPolicy
    required_nesting_parameters: RequiredNestingParametersPolicy
    numbering: NumberingPolicy
    cad_output: CadOutputPolicy
    source_geometry_fidelity: SourceGeometryFidelityPolicy | None = None
    module_nesting_policy: ModuleNestingPolicy | None = None
    sheet_annotation_policy: SheetAnnotationPolicy | None = None
    text_rendering_policy: TextRenderingPolicy | None = None
    strategy_policies: list[StrategyPolicyRule] = Field(min_length=1)
    fixed_sheet_uniform: FixedSheetUniformPolicy
    governance: RuleGovernancePolicy

    @model_validator(mode="after")
    def validate_strategy_ids(self) -> "RuleVersion":
        policy_ids = [item.policy_id for item in self.strategy_policies]
        if len(set(policy_ids)) != len(policy_ids):
            raise ValueError("strategy policy_id values must be unique")
        return self

    def content_digest(self) -> str:
        """Digest of rule content; lifecycle status is intentionally excluded."""
        return self.digest(exclude={"status"})

    def summary(self) -> dict[str, str]:
        return {
            "ruleset_id": self.ruleset_id,
            "version": self.version,
            "status": str(getattr(self.status, "value", self.status)),
            "scope": str(getattr(self.scope, "value", self.scope)),
            "digest": self.content_digest(),
        }

    def strategy_policy_for(self, process_class: str) -> StrategyPolicyRule:
        """Resolve exactly one declared objective policy for a process class."""
        matches = [
            policy
            for policy in self.strategy_policies
            if process_class in policy.applies_to
        ]
        if len(matches) != 1:
            raise ValueError(
                f"expected one strategy policy for {process_class!r}, "
                f"found {len(matches)}"
            )
        return matches[0]

    def missing_required_nesting_parameters(
        self,
        provided_fields: Iterable[str],
    ) -> list[str]:
        """Return missing fields in rule order; explicit zero counts as provided."""
        provided = set(provided_fields)
        return [
            field
            for field in self.required_nesting_parameters.required_fields
            if field not in provided
        ]


class RuleBinding(Contract):
    """Task-pinned reference to one exact rule version and its digest."""

    ruleset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    content_digest: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
