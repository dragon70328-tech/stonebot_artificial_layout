# Schema 兼容性与版本迁移

> 模块：`src/schema_migration.py`
> 测试：`tests/test_schema_migration.py`
> 状态：A2 阶段基线（2026-12-16）

## 1. 目标

本体契约会持续增加字段、重命名字段或调整约束。为了避免契约变化破坏旧
artifact、旧任务和旧客户端，所有 schema 演进都要回答两个问题：

1. 这次变化是否兼容旧数据/旧调用方？
2. 如果不兼容，是否有明确、可测试、确定性的迁移路径？

本模块只依赖 Pydantic，不引入额外依赖；输入可以是 Pydantic 模型类、
`TypeAdapter` 或 JSON Schema 字典。

## 2. 兼容性判定

```python
from src.schema_migration import compare_schemas, assert_compatible

result = compare_schemas(OldModel, NewModel)
result.compatible
result.breaking_changes
result.compatible_changes
result.as_dict()
```

`assert_compatible(old, new)` 在存在破坏性变化时抛出
`IncompatibleSchemaError`，并携带完整 `SchemaComparison`。

### 2.1 兼容变化

- 新增可选字段（不在 `required` 中）；
- 字段从必填变为可选；
- 字段从非空变为允许 `null`；
- 枚举值增加（纯放宽）；
- 数值/长度/数量上下界放宽或删除；
- `pattern` 约束删除；
- `additionalProperties` 由禁止变为允许；
- 删除一条枚举限制或把带 schema 的 `additionalProperties` 放宽为自由对象。

### 2.2 破坏性变化

- 删除字段（重命名在 JSON Schema 上表现为删除旧字段 + 增加新字段，因此按
  破坏性处理，必须写迁移）；
- 字段从可选变为必填，或新增必填字段；
- 字段基础类型变化；
- 字段从可空变为不可空；
- 枚举值删除、替换或从无约束变为有枚举；
- 上下界收紧、新增 `pattern` 或修改 `pattern`；
- `additionalProperties` 收紧，或 `additionalProperties` 的子 schema 发生
  破坏性变化。

`title`、`description`、`default` 等纯文档或默认值变化不参与兼容性阻断。

## 3. 迁移机制

```python
from src.schema_migration import (
    MigrationRegistry,
    MigrationStep,
    build_example_migration_registry,
)

registry = build_example_migration_registry()
payload = registry.migrate(
    legacy_payload,
    from_version="0.1.0",
    to_version="0.2.0",
)
```

规则：

- 每个 `MigrationStep` 明确声明 `from_version -> to_version` 和一个纯函数
  `migrate(payload) -> mapping`；
- 迁移函数不得修改调用方传入的 dict；
- `MigrationRegistry` 按版本号确定性地寻找最短迁移链；
- 每一步成功后由 registry 统一写入 `schema_version = to_version`；
- 输入携带 `schema_version` 时，必须与 `from_version` 一致，否则拒绝迁移；
- 重复注册同一对版本、源/目标相同、找不到迁移链都会显式报错；
- 不支持隐式降级或破坏性迁移，回退应通过版本切换/artifact 回滚完成。

## 4. v0.1.0 → v0.2.0 示例

示例契约使用 `SpecGroupSummaryV01`、`SpecGroupSummaryV011`、
`SpecGroupSummaryV02` 三个模型：

```text
0.1.0: group_id, material, panel_count
0.1.1: + 可选 source_strategy              （兼容变化）
0.2.0: material -> material_code           （破坏性重命名）
       + 可选 source_strategy / container_handle
```

迁移链：

```text
0.1.0 --[add optional source_strategy]--> 0.1.1
0.1.1 --[rename material; add container_handle]--> 0.2.0
```

测试验证：

- `SpecGroupSummaryV01 -> V011` 判定为兼容；
- `SpecGroupSummaryV01 -> V02` 因 `material` 删除判定为破坏性；
- 旧 payload 经过两步迁移后可以 `SpecGroupSummaryV02.model_validate`；
- 迁移结果确定、不修改原始输入；
- 无路径、重复步骤、版本不匹配和非法版本号都显式失败。

## 5. 已知边界

1. 比较基于 Pydantic 导出的 JSON Schema，不执行自定义 validator；validator
   的业务语义变化仍需单独测试。
2. 多分支 `anyOf`/`oneOf` 使用规范化类型签名比较；各分支内部的复杂约束变化
   可能被保守地判为类型变化。
3. 所有无法证明为放宽的变化一律按破坏性处理（fail closed）；如果实际是兼容
   变化，应在测试中补充规则，而不是放宽默认判定。
4. 示例模型用于演示迁移 API；真实生产契约升级时应复用同一 registry，并把
   迁移测试绑定到对应 artifact 回放。
