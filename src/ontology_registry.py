"""Executable schema and relation registry for the StoneBot domain ontology.

The registry gives every versioned contract a stable schema ID, category and
allows only declared entity-to-entity relations.  It is intentionally small:
geometry and workflow behavior remain in their existing modules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from src.contracts import (
    ConfirmedDrawing,
    Contract,
    CorrectionEvent,
    DrawingIssue,
    DrawingRevision,
    DrawingSource,
    RecognizedDrawing,
    RecognizedHole,
    RecognizedPanel,
    RecognizedText,
    RecheckSummary,
    ReviewState,
    SCHEMA_VERSION,
)
from src.correction_contracts import (
    CorrectionOperation,
    CorrectionPlan,
    CorrectionResult,
)
from src.nesting_contracts import (
    CircularSawPolicy,
    NestingRequest,
    NestingRevision,
    ProcessPolicy,
    SheetSpec,
)
from src.ontology_contracts import (
    ArtifactRecord,
    CapabilityDescriptor,
    CapabilityGap,
    Decision,
    EvidenceRecord,
    Job,
    Project,
)
from src.recognition_contracts import CandidateSnapshot, RecognitionFeedback
from src.rule_contracts import RuleBinding, RuleVersion
from src.spec_group_contracts import (
    SpecGroup,
    SpecGroupExtraction,
    SpecGroupMember,
)
from src.workflow_session import WorkflowStage


@dataclass(frozen=True)
class EntityDescriptor:
    model: type[Contract]
    schema_id: str
    category: str
    description: str = ""
    immutable: bool = True
    lifecycle: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.model.__name__

    @property
    def schema_version(self) -> str:
        field_info = self.model.model_fields.get("schema_version")
        default = field_info.default if field_info is not None else None
        return str(default or SCHEMA_VERSION)


@dataclass(frozen=True)
class RelationDescriptor:
    source: str
    predicate: str
    target: str
    cardinality: str = "many"
    required: bool = False
    description: str = ""


@dataclass
class SchemaRegistry:
    entities: dict[str, EntityDescriptor] = field(default_factory=dict)
    relations: list[RelationDescriptor] = field(default_factory=list)

    def register_entity(
        self,
        model: type[Contract],
        *,
        category: str,
        description: str = "",
        immutable: bool = True,
        lifecycle: Iterable[str] = (),
    ) -> EntityDescriptor:
        name = model.__name__
        if name in self.entities:
            raise ValueError(f"duplicate ontology entity: {name}")
        descriptor = EntityDescriptor(
            model=model,
            schema_id=f"stonebot://schemas/{name}",
            category=category,
            description=description,
            immutable=immutable,
            lifecycle=tuple(lifecycle),
        )
        self.entities[name] = descriptor
        return descriptor

    def register_relation(
        self,
        source: str,
        predicate: str,
        target: str,
        *,
        cardinality: str = "many",
        required: bool = False,
        description: str = "",
    ) -> RelationDescriptor:
        if source not in self.entities:
            raise ValueError(f"unknown relation source: {source}")
        if target not in self.entities:
            raise ValueError(f"unknown relation target: {target}")
        relation = RelationDescriptor(
            source=source,
            predicate=predicate,
            target=target,
            cardinality=cardinality,
            required=required,
            description=description,
        )
        self.relations.append(relation)
        return relation

    def entity(self, name: str) -> EntityDescriptor:
        try:
            return self.entities[name]
        except KeyError as exc:
            raise KeyError(f"unknown ontology entity: {name}") from exc

    def schema_ids(self) -> list[str]:
        return sorted(item.schema_id for item in self.entities.values())

    def entity_names(self) -> list[str]:
        return sorted(self.entities)

    def relations_for(self, entity_name: str) -> list[RelationDescriptor]:
        self.entity(entity_name)
        return [
            relation
            for relation in self.relations
            if relation.source == entity_name or relation.target == entity_name
        ]

    def is_allowed_relation(
        self,
        source: str,
        predicate: str,
        target: str,
    ) -> bool:
        return any(
            relation.source == source
            and relation.predicate == predicate
            and relation.target == target
            for relation in self.relations
        )

    def describe_relation(
        self,
        source: str,
        predicate: str,
        target: str,
    ) -> RelationDescriptor:
        for relation in self.relations:
            if (
                relation.source == source
                and relation.predicate == predicate
                and relation.target == target
            ):
                return relation
        raise KeyError(
            f"undeclared ontology relation: {source}.{predicate}->{target}"
        )

    def validate_instance(self, instance: Contract) -> EntityDescriptor:
        descriptor = self.entities.get(type(instance).__name__)
        if descriptor is None:
            raise KeyError(
                f"contract is not registered: {type(instance).__name__}"
            )
        if instance.schema_version != descriptor.schema_version:
            raise ValueError(
                f"schema_version mismatch for {descriptor.name}: "
                f"{instance.schema_version!r} != {descriptor.schema_version!r}"
            )
        return descriptor

    def export_json_schemas(self) -> dict[str, dict[str, Any]]:
        exported: dict[str, dict[str, Any]] = {}
        for name in self.entity_names():
            descriptor = self.entities[name]
            schema = descriptor.model.model_json_schema()
            schema = dict(schema)
            schema["$id"] = (
                f"{descriptor.schema_id}/{descriptor.schema_version}"
            )
            schema["x-stonebot-schema-version"] = descriptor.schema_version
            exported[descriptor.schema_id] = schema
        return exported

    def summary(self) -> dict[str, Any]:
        categories: dict[str, int] = {}
        for descriptor in self.entities.values():
            categories[descriptor.category] = (
                categories.get(descriptor.category, 0) + 1
            )
        return {
            "entity_count": len(self.entities),
            "relation_count": len(self.relations),
            "categories": dict(sorted(categories.items())),
        }


def build_default_registry() -> SchemaRegistry:
    """Build the project-wide registry from existing and new contracts."""
    registry = SchemaRegistry()

    registry.register_entity(
        Project,
        category="identity",
        description="租户内的项目容器",
        immutable=False,
    )
    registry.register_entity(
        Job,
        category="identity",
        description="一次项目任务及其当前阶段",
        immutable=False,
        lifecycle=tuple(stage.value for stage in WorkflowStage),
    )
    registry.register_entity(
        DrawingSource,
        category="drawing",
        description="原始图纸来源与输入摘要",
    )
    registry.register_entity(
        DrawingRevision,
        category="drawing",
        description="图纸的不可变修订版本",
    )
    registry.register_entity(
        RecognizedDrawing,
        category="drawing",
        description="一次确定性读图与识别结果",
    )
    registry.register_entity(
        RecognizedPanel,
        category="drawing",
        description="识别出的规格件",
    )
    registry.register_entity(
        RecognizedHole,
        category="drawing",
        description="规格件内的孔洞",
    )
    registry.register_entity(
        RecognizedText,
        category="drawing",
        description="图纸文字及其归属关系",
    )
    registry.register_entity(
        ReviewState,
        category="review",
        description="一次审图的持久化状态",
        immutable=False,
    )
    registry.register_entity(
        RecheckSummary,
        category="review",
        description="纠正复检后的差异摘要",
    )
    registry.register_entity(
        DrawingIssue,
        category="review",
        description="审图问题",
        immutable=False,
    )
    registry.register_entity(
        CorrectionEvent,
        category="review",
        description="用户或系统对问题的处理事件",
    )
    registry.register_entity(
        CorrectionOperation,
        category="review",
        description="可执行的单个确定性纠正动作",
    )
    registry.register_entity(
        CorrectionPlan,
        category="review",
        description="一组结构化纠正操作",
    )
    registry.register_entity(
        CorrectionResult,
        category="review",
        description="纠正执行后的可审计结果",
    )
    registry.register_entity(
        ConfirmedDrawing,
        category="confirmation",
        description="编号确认后的不可变制造输入快照",
    )
    registry.register_entity(
        SpecGroupMember,
        category="spec_group",
        description="规格组中的一个成员实体",
    )
    registry.register_entity(
        SpecGroup,
        category="spec_group",
        description="归属同一规格记录的成员集合与证据",
    )
    registry.register_entity(
        SpecGroupExtraction,
        category="spec_group",
        description="一次规格组提取策略的完整输出",
    )
    registry.register_entity(
        CircularSawPolicy,
        category="nesting",
        description="桥切圆盘锯让刀策略",
    )
    registry.register_entity(
        RuleVersion,
        category="rules",
        description="不可变、可校验的业务规则版本内容",
    )
    registry.register_entity(
        RuleBinding,
        category="rules",
        description="任务固定的规则集版本与内容摘要",
    )
    registry.register_entity(
        SheetSpec,
        category="nesting",
        description="大板标称、可利用尺寸与让尺口径",
    )
    registry.register_entity(
        ProcessPolicy,
        category="nesting",
        description="加工方法与工艺硬约束",
    )
    registry.register_entity(
        NestingRequest,
        category="nesting",
        description="排板请求的完整输入快照",
    )
    registry.register_entity(
        NestingRevision,
        category="nesting",
        description="不可变排板版本",
    )
    registry.register_entity(
        CandidateSnapshot,
        category="learning",
        description="学习样本中的面板或孔洞快照",
    )
    registry.register_entity(
        RecognitionFeedback,
        category="learning",
        description="用户确认后的识别反馈样本",
    )
    registry.register_entity(
        ArtifactRecord,
        category="artifact",
        description="带摘要、血缘和生产者信息的内容寻址产物",
    )
    registry.register_entity(
        Decision,
        category="decision",
        description="人工或系统在确认门作出的决策",
    )
    registry.register_entity(
        EvidenceRecord,
        category="evidence",
        description="支持实体、分组或问题的结构化证据",
    )
    registry.register_entity(
        CapabilityDescriptor,
        category="capability",
        description="版本化 Core/画像/策略/工具能力描述",
    )
    registry.register_entity(
        CapabilityGap,
        category="capability",
        description="阻塞任务的离线能力缺口记录",
    )

    relations = [
        ("Project", "contains", "Job", "many", True),
        ("Project", "contains", "DrawingSource", "many", False),
        ("Job", "uses", "DrawingSource", "one", False),
        ("Job", "produces", "Decision", "many", False),
        ("Job", "produces", "ArtifactRecord", "many", False),
        ("Job", "produces", "NestingRevision", "many", False),
        ("Job", "produces", "SpecGroupExtraction", "many", False),
        ("Job", "produces", "CapabilityGap", "many", False),
        ("Job", "pins", "RuleBinding", "one", True),
        ("DrawingSource", "produces", "DrawingRevision", "many", True),
        ("DrawingRevision", "produces", "RecognizedDrawing", "many", False),
        ("RecognizedDrawing", "contains", "RecognizedPanel", "many", False),
        ("RecognizedDrawing", "contains", "RecognizedText", "many", False),
        ("RecognizedDrawing", "raises", "DrawingIssue", "many", False),
        ("CorrectionEvent", "resolves", "DrawingIssue", "many", False),
        ("CorrectionPlan", "contains", "CorrectionOperation", "many", True),
        ("CorrectionPlan", "produces", "CorrectionResult", "many", False),
        (
            "RecognizedDrawing",
            "confirmed_as",
            "ConfirmedDrawing",
            "many",
            False,
        ),
        (
            "ConfirmedDrawing",
            "consumed_by",
            "NestingRequest",
            "many",
            True,
        ),
        ("NestingRequest", "uses", "SheetSpec", "one", True),
        ("NestingRequest", "uses", "ProcessPolicy", "one", True),
        ("NestingRequest", "uses", "RuleBinding", "one", False),
        ("RuleBinding", "references", "RuleVersion", "one", True),
        ("NestingRevision", "satisfies", "NestingRequest", "many", True),
        ("NestingRevision", "produces", "ArtifactRecord", "many", False),
        ("ArtifactRecord", "derived_from", "ArtifactRecord", "many", False),
        ("Decision", "references", "ArtifactRecord", "many", False),
        ("Decision", "confirms", "ConfirmedDrawing", "one", False),
        ("RecognitionFeedback", "derived_from", "CorrectionResult", "many", False),
        ("SpecGroup", "belongs_to", "DrawingRevision", "one", True),
        ("SpecGroup", "contains", "SpecGroupMember", "many", True),
        ("SpecGroup", "materializes", "RecognizedPanel", "many", False),
        ("SpecGroupExtraction", "produces", "SpecGroup", "many", True),
    ]
    for source, predicate, target, cardinality, required in relations:
        registry.register_relation(
            source,
            predicate,
            target,
            cardinality=cardinality,
            required=required,
        )
    return registry


DEFAULT_ONTOLOGY_REGISTRY = build_default_registry()
