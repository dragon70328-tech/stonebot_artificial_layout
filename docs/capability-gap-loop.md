# StoneBot 能力缺口与离线开发闭环

> 适用场景：生产 Runtime 已能确定性地审图、排板和校验，但遇到当前版本没有
> 覆盖的图纸结构、审图误判或工艺规则。Runtime 内不能临时改 Python 脚本。

## 1. 运行时发生什么

以 `ambiguous_profile` 为例：

1. `stonebot_analyze_drawing` 在创建 Job 前完成画像预检；
2. 两个强指纹画像分数接近时立即阻塞，不创建半成品任务或错误交付；
3. Runtime 返回结构化错误：错误码、候选画像、分数、指纹相似度、`gap_id` 和
   `CapabilityGap`；
4. 缺口记录按租户写入
   `{data_root}/tenants/{tenant}/capability_gaps/{gap_id}/`；相同输入、证据和
   候选版本得到确定性 `gap_id`；
5. `gap.json` 是可版本化领域对象，`reproduction.json` 保存候选画像完整配置、
   输入摘要、Python/平台环境和复现步骤。

这一步只记录“哪里不会、证据是什么”，不运行模型生成的新代码。

## 2. 导出复现包

调用：

```json
{
  "name": "stonebot_export_capability_gap",
  "arguments": {
    "gap_id": "gap-...",
    "destination": "diagnostics/ambiguous.zip"
  }
}
```

远程 MCP 中 `destination` 被限制在租户受控输出目录。导出包是纯 ZIP 数据：

```text
manifest.json       # bundle digest、逐文件 SHA-256、字节数
gap.json            # CapabilityGap、候选分数与指纹证据
reproduction.json   # 候选画像配置、环境、脱敏后的包内输入路径
input/source.dxf    # 原始输入副本
```

导出时会再次核对原始 DXF 的 SHA-256，文件已变化则拒绝导出。包内没有任何
可执行文件。

## 3. 离线 Codex/开发者如何修正

1. 在隔离工作区解包，使用 `input/source.dxf` 与 `reproduction.json` 的候选
   配置复现阻塞；
2. 先从成本最低处判断：
   - 画像指纹/图层规则是否不足；
   - 是否需要新的通用策略及其参数；
   - 最后才考虑 Core 几何或排板代码；
3. 把修正做成通用能力，禁止写文件名、房间号或单个 handle 特判；
4. 增加最小合成用例和真实私有样本基准，检查确定性、扰动稳定性和回读；
5. 产出新版本 `CapabilityDescriptor` 与能力包；旧版本保留，以便回滚。

## 4. 更新与回放

1. 在隔离测试环境运行契约测试、金标准、扰动测试和影子对比；
2. 人工审阅差异与风险；
3. 以签名发布清单更新 Runtime（见 `docs/secure-updates.md`）；
4. 用独立副本回放原 `gap_id` 的输入，确认阻塞转为可验证结果；
5. 恢复原任务前仍遵守所有人工确认门，灰度失败可回退旧能力版本。

生产 Runtime 永远不直接执行复现包里的配置或代码；更新只能通过受控发布链路
进入。该机制把“现场改脚本”转成“留下证据缺口 -> 离线开发 -> 测试审批 ->
版本化发布 -> 原输入回放”。

## 5. 当前覆盖与下一步

- 已自动记录：`ambiguous_profile`；
- 已提供：结构化 `CapabilityGap`、`EvidenceRecord`、租户隔离存储、可校验
  复现包、MCP full/compact/minimal 导出工具；
- 下一步：把 `unsupported_drawing_family`、`capability_not_available`、
  `invalid_geometry` 等阻塞也映射为同一种缺口对象；为公开错误增加
  `list_capability_gaps`；为能力包增加安装清单与回放校验器。
