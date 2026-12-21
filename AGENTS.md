# Agent Instructions - 人造石加工规划系统

## Role
人造石加工规划系统，读取 CAD 导出的 DXF 文件，识别实线封闭图形作为规格件
（台面板、挡水条、异形件等），自动匹配原始编号，在指定尺寸大板内进行二维不规则
排样。业务默认只交付原位 DXF 和排板 DXF；材料统计 Excel 是否随附由用户明确选择，
未选择时不随附；Word/出材率报告仅在用户明确要求时生成，且保存目录必须由用户选择。
绘图前必须先询问用户如何编码：如有原始编码，必须询问是沿用原始编码还是作何改动，
不得自行决定。原位 DXF 默认只保留识别几何和用户确认的编码；尺寸、材料/厚度、
闭合提示、说明文字等均属按需内容，只有用户明确要求时才加入。
仅接受 DXF 输入，其他格式须先由用户自行转为 DXF。

## 长期目标

StoneBot 是一个平台无关的 DXF 审图与排板 Runtime，通过标准 MCP 和薄插件连接
Codex、DeepSeek Harness、Claude Code、Kimi Code 等对话平台。平台负责理解用户、
发起工具调用和展示结果；StoneBot Core 负责识别、校验、修正、排板、回滚和交付。

关键业务闭环必须由 StoneBot 的确定性 Python 状态机完成，不能依赖某个 Agent 的临场
规划能力。AI 只生成结构化意图、配置、解释和受约束的动作，不直接执行生产代码。
详见 `docs/product-direction-2026-10-30.md` 和 `docs/saas-architecture-goal.md`。

生产读图主链路以 DXF 为唯一确认输入。PDF 识图和 PDF→DXF 生成属于独立项目，
不在本项目内维护。

## Project Structure
```
stonebot_artificial_layout/
  AGENTS.md             # 本文件（业务与工艺约束）
  main.py               # CLI 入口：排板 / --audit 审图 / --list-nest 清单排板 / --agent
  requirements.txt      # Python 依赖
  Dockerfile            # api 镜像（uvicorn src.http_api:app）
  docker-compose.yml    # api + worker 两个服务，共享 /data
  .github/workflows/    # CI：pytest -q -m "not slow"
  portal/               # 静态前端：modules.json 注册、nesting/ 识图排板页、admin/ 模型运维页
  deploy/               # nginx 反代示例、识别模型定时运维模板
  scripts/              # 开发启动、识别模型训练/监控/归档、备份/复核/画像回填脚本
  src/
    # ── 适配层 adapter ──
    dxf_reader.py       # DXF 读取：封闭图形候选、层级（孔洞）、编号文本
    dxf_writer.py       # DXF 写入：排板结果、编号检查、GROUP、清单排板图
    spec_list.py        # 规格板尺寸清单（材料 x 区域 分组 + 图纸要求提取）
    slab_texture.py     # 人造石标准图案复用、实测抠图与原位纹理 DXF
    slab_pattern_library.py # 项目级人造石图案资产登记、列示与校验
    layout_adjustment.py # 人工调整排板DXF后，将样板板布局传播到同类大板
    drawing_preview.py  # 原位 DXF 在线预览（可点击实体 + target_id）
    visual_evidence.py  # 审图问题视觉证据（SVG 高亮）
    visual_renderer.py  # 整图 SVG 渲染
    acis_regions.py     # ACIS REGION 真曲线边界恢复（圆弧/开放折线配对）
    local_runtime.py    # 本地数据根、单实例锁、Runtime 目录布局
    task_capsule.py     # 可迁移任务胶囊、哈希校验、安全解压
    release_manifest.py # Ed25519 签名发布清单和文件哈希
    update_manager.py   # 发布下载、staging、原子切换和回滚
    licensing.py        # 本地设备身份、签名许可和交付准入检查
    license_service.py  # 账号、验证码、试用计数、订单和许可签发服务
    license_delivery.py # SMTP 邮件和 HTTPS 短信发送适配器
    license_client.py   # 本地登录会话、试用预留和订单激活客户端
    secure_storage.py   # Windows DPAPI 当前用户密钥保护
    # ── 领域/契约 domain ──
    models.py           # Part / Sheet / NestingResult
    constraints.py      # NestingProfile、预置模板、标准板规格
    nesting_contracts.py # SheetSpec / ProcessPolicy / NestingRequest / NestingRevision
    saw_process.py      # 圆盘锯让刀公式、内部凹切点局部可达性诊断
    saw_audit.py        # 既有排板DXF的圆盘锯邻板碰撞审计
    saw_repair.py       # 固定板数下的圆盘锯碰撞局部平移修复
    contracts.py        # 读图数据契约（Pydantic，审图/复检状态），SCHEMA_VERSION
    correction_contracts.py / recognized_contract.py / recognition_contracts.py
    project_config.py   # ProjectConfig（sheet/profile/optimizer/reader）
    rule_contracts.py   # RuleVersion / RuleBinding 与版本化业务规则契约
    rule_registry.py    # 规则目录加载、活动版本、摘要绑定与任务快照校验
    drawing_profile.py  # 图纸画像匹配、结构化读图、编号归属、审图
    profile_proposal.py # 画像提议/登记：候选画像自动产出、expected_counts 复算、入库
    case_backfill.py    # 历史回填：按 sha256 配对源图，补案例/指纹/expected_counts
    entity_classifier.py # 图层弱化的多证据实体分类（panel/hole/unknown）
    # ── 应用/排板 application ──
    nesting.py          # 桥切引擎：多轮贪心 BFD + LNS
    beam_nesting.py     # 桥切第二布局路径：逐板最佳填充束搜索（尺寸档/缺口回收/多板尾解）
    rect_pattern_optimizer.py # 固定朝向候选板型的整数配比优化（HiGHS）
    deepnest_engine.py  # 水刀/激光引擎：BLF + 滑动压实
    pairing.py          # 相同形状 180° 共边配对
    ordered_pair_nesting.py # 大面积先配对、同形统一方向规则排列、小件填缝
    list_parsing.py     # 清单解析适配层（.xlsx/.pdf -> ListItem）
    list_nesting.py     # 清单排板：配对贪心 + skyline + 窄条填充 + 多尺寸选板
    strip_packing.py    # 剩余窄条精确 packer（清单排板 v3）
    template_nesting.py # 已验证模板复用（哈希匹配）
    postprocess.py      # 后处理：推边/对齐/间距、刀缝材料校验
    nesting_reviewer.py # 排板回看减板
    workflow.py         # 读图->分组->排板->后处理准备（确定性执行主体）
    # ── 调度/Agent ──
    workflow_session.py # WorkflowStage 状态机（含 backtrack）
    agent_runtime.py    # 非阻塞运行时（CLI 与 HTTP 共用）
    agent_loop.py / agent_cli.py / orchestrator.py / worker.py
    tool_schemas.py     # 工具白名单注册表（阶段、schema、是否生产写入）
    tool_handlers.py    # 确定性工具实现（只改 JobContext）
    ai_planning.py / llm_plan_provider.py / openai_llm_client.py / llm_client.py
    # ── SaaS 基础设施 infrastructure ──
    http_api.py         # FastAPI：/conversations /jobs /admin 路由 + 门户挂载
    job_context.py      # 单任务内存状态（含契约与产物引用）
    unified_job_store.py # REST/MCP 统一任务元数据注册表
    unified_jobs.py     # REST/MCP 统一任务控制面
    job_repository.py / session_store.py / tenant_store.py / state_db.py
    task_queue.py / task_events.py / object_store.py / artifact_store.py
    conversation_planner.py / conversation_store.py
    job 相关：admin_ops.py / admin_audit.py / audit_cache.py / case_library.py
    # ── 识别学习闭环 ──
    recognition_memory.py / recognition_feedback.py / recognition_model.py
    recognition_operations.py / recognition_training_policy.py / recognition_retention.py
    # ── CLI 支撑 ──
    cli_audit.py        # 审图 CLI（从 main.py 抽出）
    cli_profile.py      # 画像提议/登记 CLI（--propose-profile / --register-profile）
    cli_paths.py        # 输出目录约定（时间戳_文件名）
    numbering.py / units.py / input_guard.py / active_learning.py
  drawing_profiles/     # 项目级图纸画像 JSON（validated_cases/、validated_templates/）
  rules/                # 版本化机器可读业务规则（当前基线 rules/r4.json）
  output/               # 运行产物（时间戳目录 + api_jobs；.gitignore 只保留三类文件）
  tests/                # 测试（pytest，CI 排除 slow 标记）
  docs/                 # 设计与改进计划文档，见下表
  _analysis/            # 工作日志（worklog_YYYY-MM-DD.md）与一次性分析脚本
  _archive/             # 归档遗留脚本与散落输出
```

> 注意：不存在 `sample/` 输入样本目录；回归样本以 `drawing_profiles/validated_cases/`
> 与 `output/` 中已生成的 DXF 为准。

## 文档索引

| 文档 | 内容 |
|---|---|
| `docs/product-direction-2026-10-30.md` | 当前产品方向：平台无关 Runtime、薄插件、确定性闭环与画像包 |
| `docs/execution-plan-2026-10-31.md` | 经营与技术执行总纲：服务化定位、确定性闭环优先级、90 天节奏 |
| `docs/saas-architecture-goal.md` | 平台长期架构与五个支柱（判断代码改动的标准） |
| `docs/core-scope.md` | StoneBot Core 的 DXF 输入边界及外部 PDF 项目交付要求 |
| `docs/recovery-and-rollback.md` | Git、任务版本、私有夹具和任意时间恢复的能力边界 |
| `docs/mcp-and-saas-roadmap.md` | MCP 优先、SaaS Harness 后续的双轨路线和验收门禁 |
| `docs/saas-setup.md` | 当前搭建/运行/环境变量/租户认证 |
| `docs/drawing-intake-subsystem.md` | 读图子系统设计（DXF 唯一输入） |
| `docs/insert-block-recognition.md` | INSERT/嵌套块/MINSERT 展开规则与画像开关 |
| `docs/local-runtime-foundation.md` | 本地数据根、单实例锁和任务胶囊基础 |
| `docs/secure-updates.md` | 签名发布清单、安全解压、原子更新和回滚 |
| `docs/local-licensing-foundation.md` | 本地设备、签名许可、试用/订阅状态和交付门禁 |
| `docs/license-service.md` | 账号验证码、三次试用、外部订单、激活码和许可签发 |
| `docs/process-aware-nesting-improvement-plan.md` | 统一工艺排板改进计划（契约、刀缝、版本重排） |
| `docs/ai-workflow-improvement-plan.md` | 对话式排板工作流 |
| `docs/constraint-externalization.md` | 约束外置到 JSON/YAML |
| `docs/agentization-improvement-plan.md` | Agent 化路线（本体 -> Harness -> Skill -> Loop -> 生产边界） |
| `docs/irregular-nesting-improvement-plan.md` | 不规则图形排板质量改进（当前排板重点） |
| `docs/bridge-template-learning.md` | 归纳参考排板的横带/配对/填充结构并热启动剩余件 |
| `docs/artificial-stone-texture.md` | 人造石标准大板图复用、纹理扣取与原位纹理 DXF |
| `docs/layout-adjustment-propagation.md` | 人工调整一张排板后，将布局传播到同类大板 |
| `docs/recognition-model-operations.md` | 识别模型训练/监控/回滚/保留 |
| `docs/modularization-plan.md` | 大文件拆分计划与安全规则 |
| `docs/drawing-profile-*.md` | 具体项目画像说明 |
| `docs/yuefu-elevation-extraction-rules.md` | 悦府立面审图/规格板提取/原位 DXF 制图规则 |

## 工作步骤

### Step 1: 读取 DXF，筛选实线封闭图形

1. 遍历 modelspace 所有实体，按 dxftype() 分类
2. 线型过滤：只保留 linetype 为 CONTINUOUS 或 BYLAYER（所在层为实线）的实体
   排除 ZIGZAG（大样图标记）、DASHED（虚线）等非规格板图形
3. 封闭判断：LWPolyline.closed=True 或首尾点距离 < 0.01
4. 实体转 Polygon：LWPolyline -> 顶点坐标；Circle -> 64段近似；Spline -> flattening(0.1)
5. 若自动匹配到 `drawing_profiles/*.json` 图纸画像，则 `panel_layer`、
   `hatch_layer`、`use_hatch`、`exclude_entity_types`、`closed_tolerance`
   由画像提供，覆盖上述通用默认值。
6. `INSERT` 块引用（含嵌套块与 MINSERT 行列阵列）在读图阶段展开为虚拟实体：
   无画像的通用 `read_dxf` 默认展开；画像读图默认保持历史行为，只有画像显式
   设置 `expand_insert_blocks=true` 才展开，避免项目图中的注释块/符号块被误判。
   块内 `0` 层和 `BYBLOCK` 图层/颜色继承外层引用；每个实例生成稳定的虚拟
   handle。循环块、超过 32 层嵌套或超过 20 万展开实体必须 fail closed。
   原位 DXF 仍保留源图中的真实 `INSERT`，仅对有识别结果但没有直接源句柄的
   实例补 OUTER/HOLES 核对几何。

### Step 2: 构建面板层级（外轮廓 vs 孔洞）

核心：质心包容检测 + 交集面积比验证（不使用 shapely.contains，容错性差）

1. 所有实线封闭图形按面积降序排列
2. LWPOLYLINE 逐一处理：
   - 质心在已有外轮廓内 AND 交集面积 > 自身面积 * 90% -> 归类为孔洞
   - 否则 -> 作为新外轮廓
3. CIRCLE 永远是孔洞，分配给包含它的外轮廓（同上双条件）
4. 结果：203 外轮廓 + 306 孔洞（CGR45），100 外轮廓（countertop1 无孔洞）

### Step 3: 匹配原始编号

**绘图前必经用户决策门（R2，2026-12-20 起）**：在读取并准备写出原位 DXF 前，
必须先询问用户采用何种编码。若图中已有原始编码，必须明确询问用户是沿用原始编码，
还是要修改/重新编号；只有用户明确答复后才能出图，不得默认沿用、重排或替换。
本项目当前实例由用户确认：**按原始编码**。

自动匹配 `drawing_profiles/*.json` 图纸画像时，使用画像中的编号识别规则：

1. `number_layers`：从指定的多个 TEXT/MTEXT 图层收集候选编号
2. `label_pattern`：按正则识别并清洗编号，具体格式由画像定义
3. `assignment_mode=point_then_bbox`：先用编号点落入面板判断归属，
   再用文本包围盒与面板重叠比例补配
4. 一对一匹配编号与板件，冲突按画像 `conflict_resolution` 处理
5. 无匹配时保持原编号为空，由 `assign_numbers` 决定跳过或自动编号 `P-XXXX`
6. 用户选择“按原始编码”时，原位 DXF 的 `NUMBERS` 层逐件复写原始编码；
   相同原始编码的重复件保持同码，不自动追加 `-2`、`-3`。内部排板对象如需
   唯一实例号可另行维护，但不得改写原位图上的原始编码。

未匹配到图纸画像时，保留旧回退逻辑：

- 从含“编”字的图层或 `NUMBERS` 图层（本系统编号检查文件约定）收集短文本，
  或从所有 TEXT/MTEXT 中按常见编号形态过滤
- 每个外轮廓取最近未用编号，默认搜索半径可随图面坐标偏移调整（如 5000）
- 无匹配的自动编号 `P-XXXX`

注意：编号检查 DXF（`OUTER/HOLES/NUMBERS` 图层）回读依赖 `NUMBERS` 图层约定；
缺失该约定时会静默丢掉编号匹配不到的零件（2026-08-30 水星 950→1258 修复）。

### Step 4: 生成编号检查 DXF（原位）

输出文件：`output/{name}_numbered_原位.dxf`

- 单位制与原文件一致
- 面板外轮廓 + 孔洞（独立图层）+ 编号 TEXT（质心居中）
- 坐标保持原位，不做平移旋转
- 用途：用户检查面板识别和编号准确性

**原位 DXF = 最小干净重画**（R2，2026-12-20 起）：

默认只包含：

1. `OUTER`：已识别面板外轮廓（有真实源曲线时按源类型复写）；
2. `HOLES`：识别到孔洞时写出；
3. `NUMBERS`：用户确认的编码（选择“原始编码”时逐字保留并允许重复）。

以下内容均为**按用户明确要求才加入**，不得默认生成：

- `DIMENSIONS`：水平/垂直尺寸标注；
- `MATERIALS` / `MATERIAL_HEADER`：材料号、厚度（如默认回退的 20mm）和材料列头；
- `CHECK_CLOSURE`：未闭合缺口提示；
- `NOTES` 或其他说明文字。

对应写入开关为 `include_dimensions`、`include_materials`、
`include_closure_checks`，默认全部为 `false`；
`preserve_original_labels=true` 为默认原始编码口径。

`source_path` 仅在用户要求尺寸标注时用于参考源图标注格式，始终不复制源图旧文字、
辅助线、填充、图块或未识别几何。所有图形保持源坐标，并写出有效 extents、limits
和模型空间视图。原位 DXF 仍仅用于审图，下料只认排板 DXF。

厚度口径（仅用于排板/报告或用户要求材料信息时）：先按图纸文字识别
（"厚 18"、"18mm 厚"、"T=20" 等，只认明确语境，避免把 1200mm 长度误判）；
未注明或出现多个矛盾值时按常用 **20mm**，并标明为默认值。未要求材料信息时，
不得把 20mm 或材料文字写入原位 DXF。

注意：原位 DXF 只包含已识别结果，不包含完整原图辅助内容，也不能直接下料。
- 画像启用列头材料（`material_column_enabled`）且用户明确要求材料信息时，
  才写 `MATERIALS`（零件材料号，与零件同 GROUP）和 `MATERIAL_HEADER`
  （原图「材料：ST-x」列头标签按原坐标复写）；否则保持最小原位图。
- **源实体类型如实复写**（2026-10-16 用户要求）：源图里是 CIRCLE 的孔/外形
  写成真 CIRCLE、落在轮廓上的 ARC 写成真 ARC（都能在 CAD 里直接量半径），
  源图本身是多段线的（哪怕画成一个圆）**仍旧写多段线**。判断在读图阶段做
  （`dxf_reader.attach_source_curves` → `Part.outer_shape` / `outer_arcs` /
  `hole_shapes`），写入端不重新解析源图。雪花白洗手台结果：HOLES 4 个 CIRCLE
  （Ø25 龙头孔、Ø50 盆孔），OUTER 5 段 ARC（r25 台面圆角 ×4、r5 小圆角）+ 6 条
  折线（直线边界与立板）。

  **排板 DXF 同样如实复写圆弧**（2026-10-31 起，用户机床按 DXF 直接加工）：
  读图阶段额外把"带 bulge 圆弧段的 LWPOLYLINE"按 handle 记下来
  （`Part.outer_polyline` / `hole_shapes` 的 `type=polyline`），排板时随零件
  带上 `source_outer_polygon` + `placement_rot`，写入端按"源外轮廓 → 当前
  外包框"反推平移量（后处理只做平移）把圆弧映射到落位坐标。原位 DXF 与
  排板 DXF 都写真 ARC / 真 bulge 多段线，回滚交付同样保留（版本布局载荷
  序列化了曲线谱）。回读门禁改为按"零件组边界几何"比对（Hausdorff 2mm +
  周长 2%），能识别 ARC/CIRCLE/bulge，相邻共边零件不会被合并误判。
  门禁：`tests/test_arc_fidelity.py`。

  **椭圆与样条**（2026-10-31 起）：`ELLIPSE` 此前完全不参与识别，椭圆孔
  会被**静默丢掉**（实测 1 个椭圆孔读成 0 个），现已按参数展平参与识别与
  层级判定，并在原位/排板 DXF 写回真 ELLIPSE。闭合样条按原样复写
  （控制点 + 节点 + 权重 + 阶数；B 样条仿射不变，排板旋转平移精确），
  整段贴合轮廓的样条同样原样复写；源图声明 CLOSED 的样条即使展平首尾
  不重合也按闭合处理（部分 CAD 导出如此）。

  **不静默兜底**：识别到、贴合零件轮廓、却无法原样复写的曲线（目前主要
  是被裁剪的部分样条），写入端按折线近似的同时必须在审图报告里出
  `curve_not_reproduced` 警告并给出坐标与 handle；该检查不依赖图纸画像
  是否命中（无画像时仍执行）。门禁：`tests/test_ellipse_spline_fidelity.py`。

  **ACIS REGION 曲线恢复与强制几何比对**（R3，2026-12-21 起）：
  东莞奥特莱斯2 的 65 条
  未闭合 `LWPOLYLINE` 是直线近似，真实闭边界在 `石材箱号` 层的 `REGION`
  ACIS 数据中。画像通过 `acis_region_layers` 显式启用后，读图阶段读取
  ASM BinaryFile4 变换和 `ellipse-curve`（ratio=1 的圆弧），用真实直线 +
  `ARC` 替换开放折线；原位 DXF 和后续排板都必须保留真圆弧，禁止用直线
  封口冒充曲线连接。

  **强制门禁规则**：画像一旦配置 `acis_region_layers`，不能只核对件数、
  编码、GROUP、闭合标志或 DXF 可恢复；必须完成以下确定性比对，任一失败
  即 `fail_closed_block_output` 并删除输出：
  1. 源 `REGION` 与开放折线件全部一一匹配，不得漏配/多配；
  2. 写图前比对源 REGION 与识别轮廓的闭合边界、直线段、圆弧段、面积、
     边界 Hausdorff 偏差；
  3. 写图后重新打开 DXF，比对 GROUP 内真 `ARC` 数量、圆心、半径、起止角，
     再将 `ARC + LWPOLYLINE` 重建为闭合边界并与源 REGION 边界比对；
  4. 默认容差：边界最大偏差 `0.2mm`、面积相对误差 `0.001`、圆心/半径误差
     `0.1mm`、角度误差 `0.01°`。阈值与失败行为固化在活动规则
     `rules/r4.json`（继承自 R3）的
     `source_geometry_fidelity.acis_region_curves`。
  门禁：`tests/test_acis_regions.py`、`tests/test_rule_versions.py`。

  **立面图规格板提取与原位 DXF 制图**（2026-11-01 起，悦府项目沉淀）：
  规则详见 `docs/yuefu-elevation-extraction-rules.md`。要点：
  - 非实线（ZIGZAG/GAS_LINE/FENCELINE1）是边部做法，不能当废线过滤；
    两条斜线相连是洞口（Z=过道、V=窗），25° 等长平行线组是轴测示意。
  - 壁龛/凹槽按规则展开；分段总长不能整除时按**标注公称值**（如 1169），
    不取几何测量值（1168/1168/1170）。
  - 原位 DXF 只在用户指定的产出文件上就地修改，**绝不改原始图纸**；
    一图一确认，未确认前不生成完整原位 DXF。
  - 字体 `SimSun.ttf`，DXF R2000 + GBK + `$DWGCODEPAGE=ANSI_936`
    仅适用于明确要求旧版兼容的悦府立面项目；不得套用到默认排板 DXF。
  - 尺寸按建筑制图标准（ARCHTICK、延伸线 20/40、字高 80、青色）；
    文字注释不得压图或压尺寸线，图外注释用引线；**板号保留板内原位**。
  - 移动文字必须用 `set_placement` 同时更新 insert 与 align_point。

  **CAD 文件版本与编码总约束**（2026-11-26 起）：
  - 默认排板/加工 DXF 使用 `AC1027`（AutoCAD 2013+）+ **UTF-8**；
    AutoCAD 2007+ 的 DXF 字符串按 UTF-8 读取；禁止把 `AC1027` 文件
    用 GBK 编码保存，否则中文标签会导致 CAD 解码失败并回退到新图。
  - `$DWGCODEPAGE=ANSI_1252` 可作为现代 DXF 的声明值，但不能据此把文件
    写成 GBK。只有用户明确要求旧版兼容时，才单独输出
    `AC1015`（R2000）+ GBK + `$DWGCODEPAGE=ANSI_936`，且不得与现代
    UTF-8 文件混用。
  - 所有生成 DXF 必须声明 `$INSUNITS=4`（毫米），并写入有效的
    `$EXTMIN/$EXTMAX`、`$LIMMIN/$LIMMAX` 和模型空间视图；纸空间预览视口
    放在 `0` 层。否则 CAD 可能打开到 `1e20` 空视图。
  - 交付前必须用 `ezdxf.recover` 或等价恢复解析检查 0 个解码错误；
    有 AutoCAD 环境时，再运行 `AUDIT` 和 `ZOOM Extents`。
  - 中文说明放独立 `NOTES` 图层，不得压住板件轮廓、尺寸、编号或 GROUP；
    文字包围盒必须与全部图形实体不相交。
  - （R4 固化）排板 DXF 的每张大板必须在 `SHEET_BORDER` 标题标注“材料编码-两位材料内
    板序号”，如 `01B-01`、`02B-03`；材料编码取板内零件的 `material_group`，
    不得只写无材料的 `Sheet_n`。
  - （R4 固化）中文 TrueType 样式默认使用 `simhei.ttf`，并同时写入扩展字体族
    `SimHei`；不能只写 `simsun.ttc` 文件名而缺 TrueType 族名，否则部分 CAD
    会回退到不支持中文的字体并显示乱码。

  **两个必须避开的坑**（都是当天踩过、用户看图发现的）：

  1. "顶点属于哪段圆弧"要用**角度区间**判定，不能用"到采样折线的距离"：
     r25、32 段采样时第一个采样点离圆弧端点还有 1.3mm，端点和相邻直线的端点
     一起被判成"在圆弧上"→ **整条边被吃掉**（台面板左右两条边就是这么消失的）。
  2. 环的折线段要按**环形**扫描生成：从"覆盖 → 未覆盖"的边界起算，否则环首尾
     相接的那一段会被拆成"末尾一个点（被丢弃）+ 开头一段"，**同样丢一条边**。

  验收口径：把写出的 OUTER 实体拼回几何，按 5mm 采样比对识别轮廓，覆盖率
  应 ≈100%（台面板上剩下的 1.2% 是"真圆弧 vs 展平折线"的亚毫米差，
  即输出比识别环更准）。

### Step 4.1: 规格板尺寸清单（审图参考，2026-10-16 起）

主流程与 `--audit` 在读取 DXF 后都会产出 `{name}_规格清单.csv/.json`
（`src/spec_list.py`），供人工审图参考：

- 按 **材料 × 区域** 分组列出规格板：长 x 宽、数量、单件净面积、面积小计、
  孔洞数、编号清单；末行合计。材料 = `Part.material_group`，
  区域 = `Part.material_column`（楼层列），都没有 = 空。
- **表面处理 / 磨边 / 纹理走向**：关键词扫描图纸 TEXT/MTEXT 提取
  （抛光/圆边/顺纹等），只提取原文不做推断，上下文窗口保留"不磨边"
  否定语境；**图纸未注明一律留空**；证据原文存 JSON `annotations_evidence`。
- 尺寸口径：外轮廓外包络跨度，长边在前（长>=宽），0.1mm 精度；
  异形件（外轮廓面积/外包络 < 0.98）备注列标"尺寸为外包络"。
- CSV 为 utf-8-sig（Excel/WPS 直接打开）；`--audit` 同批还产出原位 DXF
  （此前只有主流程有）；清单生成失败降级为警告，不阻断审图/排板主产物。

**材料统计 Excel**（2026-11-01 起）：同批产出 `{name}_材料统计.xlsx`
（材料名称 / 数量 / 长 / 宽 / 厚 / 单件面积 / 小计面积 / 编号清单 + 合计行），
按「材料 + 长×宽×厚」分组。用纯标准库写出（`src/xlsx_writer.py`，无第三方
依赖）。材料统计是否随附由用户明确选择：默认插件交付只放两张 DXF；
用户选择随附时才将统计表与两张 DXF 一起放进用户选择的文件夹；统计失败不阻断
DXF 交付。MCP 以 `include_material_summary` 显式记录该选择，不能静默默认包含。

**机床就绪检查**（2026-11-01 起，`src/machine_readiness.py`）：
- 单位未声明（`$INSUNITS` 为 0/缺失）→ 机床可能按英寸读，整图放大 25.4 倍；
- 零长度实体 → 走空刀或报错；
- 完全重复实体 → 重复切割（按图纸汇总成一条，带数量与样例 handle）；
- 有零件区域时只检查零件包围盒内的实体，图框/详图的重复线不制造噪音。
该检查在命中画像与未命中画像（`_audit_drawing` 不再直接 skipped）时都执行。

### Step 4.5: 材料分组（仅启用图纸画像的项目）

启用 `material_group_enabled` 的图纸画像，按材料前缀分别排板：

- `material_prefix_pattern` 提取材料前缀
- `allowed_material_prefixes` 限定允许排板的材料前缀集合
- 无允许材料前缀的零件不排板，直接跳过
- 每种材料单独进入排板引擎，不同材料绝不共板
- 画像可用 `material_equivalence_groups` 显式声明等价排板池，例如
  `{"ST-1+ST-2": ["ST/1", "ST/2"]}`。`Part.material_group` 保留原材料号，
  `Part.packing_group` 只用于排板隔离和共板校验；未声明的材料仍绝不共板。
- 报告中按 `material_group` 输出每组的件数、板数、出材率

### Step 5: 排板

后处理由独立的 PostProcessor 在校验前执行（可选），与排板算法解耦。

普通排板的新任务入口必须先通过 R1 显式参数门（`src/rule_gates.py`）：
大板标称长宽、厚度、加工方式、刀缝、`rotation_degrees`、`free_rotation`、
让尺长宽和 `usable_includes_oversize` 全部显式提供；桥切还必须显式给出
`circular_saw_enabled`，启用时三个锯片参数全部必填。缺少字段不得补默认值。
纯审图/纯原位编号流程不受排板参数门约束。

排板 DXF 交付必须写入独立 `NOTES` 图层，内容取自 active
`NestingRevision.request`（板数、件数、规则绑定/摘要、加工与让尺口径等），
使用独立中文 TrueType 样式，不得进入任何零件 GROUP，也不得与任何图元重叠。
写出和回读都执行 NOTES 内容与碰撞门禁。

布局来源必须是显式的（2026-09-23 起）：

- 模板布局复用（`--use-template`）默认**关闭**，默认只用算法排板；
  模板匹配键是「源 DXF sha256 + 大板尺寸」，命中即复刻历史布局并跳过算法，
  因此绝不能作为默认路径（`docs/process-aware-nesting-improvement-plan.md`）。
- `--cold-start` 进一步忽略 `drawing_profiles/validated_cases` 案例库与
  `output/.cache/audit` 审图缓存，只依赖原始 DXF + 画像配置。
- 报告、CLI 输出与工作流会话都要标注 `layout_source`
  （`algorithm`、`template:<名称>` 或 `bridge-template:<名称>`），避免把历史复刻当成算法能力。
- `--bridge-template <DXF>` 从参考排板提取零件组合与相对摆法，只在当前
  零件级旋转白名单下能完整复现的板型才作为热启动；剩余件仍跑正常搜索。
  它不强制组合零件共板，也不复制参考图中的编号或坐标。
  模板学习同时归纳互补配对、重复横带和可选填充槽；完整板型库存不足时
  最多移除两个可选填充件，核心相对姿态仍必须成立。人工参考 DXF 只作为
  当次运行时输入，不进入测试夹具或插件发布包。

加工方式由 `--process` 或 `NestingProfile.processing_class` 决定：

- `bridge`：走 `src/nesting.py`，多轮贪心 BFD + 大邻域搜索（LNS）
- 桥切目标按任务固定的 `RuleVersion` / R1 **V1**：件数完整、边界/重叠/刀缝等
  硬约束通过后，依次比较 `大板数最少` → `出材率最高` → `非通刀板最少` →
  `推边+通切共线最长` → `圆盘锯让刀更优` → `最弱板更易合并` → `更紧凑`；
  guillotine 可切序不能否决更省料的大板数方案。
  禁止旋转的纯矩形订单先走固定朝向 MaxRects 多策略候选（`rect_fast_layout`）；
  默认还会让逐板束搜索生成独立候选，两者按统一布局键竞争，快通道不再提前截断
  质量更优的束搜索方案。
- 统一候选评分由 `src/nesting_policy.py` 消费 `RuleVersion.strategy_policy_for()`；
  桥切 V1、水刀/激光 W1、多尺寸清单 L2 的排序均不写死在引擎内。
- 水刀/激光 **W1**：硬约束 → 大板数最少 → 出材率最高 → 共边配对收益更大 →
  最弱板更易合并 → 更紧凑。
- 多尺寸清单 **L2**：硬约束 → 板数最少 → 总板面积最小/出材率最高 →
  同面积优先多用小尺寸板。
- 报告必须同时列出每张板的 guillotine 状态、`edge_contact_mm` 和
  `through_cut_mm`；非通刀板必须说明是局部通切整理后仍受哪些几何约束。
- `waterjet` / `laser`：走 `src/deepnest_engine.py`，Bottom-Left Fill + 滑动压实
- `--pairing`（R4 `module_nesting_policy`）：水刀/激光走 `src/ordered_pair_nesting.py` 有序配对路径：
  大面积同形件先做 180° 共边双件，同形模块锁定统一方向并成行成列排列；
  完成同形分组后，不重复件及奇数余件再枚举轮廓互补配对，只有模块矩形度、
  矩形度增益、共边长度和外接框节省同时达标才采用，不为了凑对拆散完整
  同形双件；未配对的大件随后单放，小面积件最后填入剩余空间，按同板数
  布局质量选择配对或单件。整齐、方向一致和便于加工优先于局部多转一个
  角度或无条件构造 3～6 件混合块。
  参数默认值固化在 `rules/r4.json`，可通过
  `nest_ordered_pairs(..., parameters=...)` 显式覆盖；未知/非法值拒绝，
  实际生效值写入 `ordered_effective_parameters`。
- `--no-rotation`：强制 `rotation=[0]`、`arbitrary_rotation=False`
- `--kerf`：桥切刀路材料损耗（圆盘锯常 3~5mm），不计为零件间隙；零件净尺寸，
  排板仍按零间隙共边。水刀/激光按口径"刀缝可不计"，不做刀缝材料校验。
- `--circular-saw-diameter`（兼容别名 `--saw-diameter`）：圆盘锯直径 mm，
  当前只用于桥切。内部切点让刀宽度按实际几何计算：

  ```text
  下切深度 H = 板厚 + --saw-plunge-extra（默认 2mm）
  让刀宽度 = sqrt(直径 × H - H²) + --saw-safety-margin
  ```

  例如 350mm 锯片、20mm 板厚时，H=22mm，让刀宽度约 **84.95mm**。
  这不是锯片半径 175mm，也不是全局最小间距；板边入刀/出刀不套用内部让刀。
  诊断检查外轮廓凹顶点到同件非相邻边、同板其他零件的局部通道，矩形件不产生
  虚假内部切点；默认只认转角 ≥60° 的明显凹角，过滤圆弧展平产生的微小折角。
  当前只是保守的局部可达性诊断，不模拟完整刀路和夹具。
- **圆盘锯让刀优先级**：在 R1 V1 中位于板数、出材率、非通刀板与推边/通切之后，
  最弱板可并性和紧凑度之前。让刀不足不得静默通过，但不得自动增加大板数；
  用户可另行要求比较 N+1 张方案。刀缝、让尺和让刀空间是三个独立概念。
- **固定板数自动修复**：指定圆盘锯参数时，后处理和减板完成后执行局部平移修复。
  只移动整件规格板，保持形状、编号、孔洞和旋转；每个候选先校验边界、重叠和
  最小间距。无法改善的大板保持原样并列入 `unresolved_sheets`，总板数不增加。
- `--sheet-oversize`：大板让尺，如 `30` 或 `30,30`，**每维度总量 +30（不是每边
  +30）**。让尺是标称之外的实物余量，只为消化刀缝：默认既不进零件可利用尺寸，
  也不进 DXF 外框，只把刀缝材料校验的允许尺寸放宽到实物尺寸（可利用 + 让尺）。
- `--usable-includes-oversize`：显式声明本次排板"大板可利用尺寸包括让尺"
  （零件可用标称+让尺，此时实物不再有额外余量留给刀缝）。
- `--kerf-reserve`：`--sheet-oversize` 的兼容别名（默认 0）；两者都给时以
  `--sheet-oversize` 为准，不做叠加。
- `first_part_left_edge=True` 时，每张板首件最长直边贴大板左边缘；
  禁止旋转时若原图最长边不是竖直方向，该规则无法保证，会回退为普通左下放置

桥切机原算法：

1. 创建 Part 对象：outer_polygon 用于碰撞，holes 跟随变换
2. 两条布局路径同台竞争（先取板数最少；同板数再比非通刀板数量、推边/通切
   综合评分；启用圆盘锯参数时仍优先比较让刀可达性；之后才是尾板和紧凑度）：
   - 多轮贪心配置：sort（short/area/long/jitter）× mode（skyline/column/contact）× seed
   - 逐板束搜索（`beam_nesting.py`，默认开启）：每开一张新板用束搜索找
     "当前库存能摆出的最满布局"，强项是跨尺寸档的分组配方；
     `--no-beam` 关闭，`--beam-width` 调宽度（默认恒为 1000；
     `--quick` 只减少配置数与预算，**不再**把 beam 静默降到 400——
     2026-10-14 实测：同一张 CGR45 加 `--quick` 会从 50 张掉到 51 张）；
     `first_part_left_edge` 约束下自动跳过
3. improve_budget：120~180 秒大邻域搜索（LNS 子问题求解器已换为束搜索，
   子集 ≤40 件时启用，修复了旧版对 CGR45 零收益的问题）
   - **大单（>400 件）只保留 1 套贪心兜底**：单套贪心约 130s，10 套约 1300s，
     而束搜索 98s 就能给出更少的板数（citizen ST-6：148 对 153）。
   - **板型复用**（`--pattern-reuse`，默认 4）：一张板排完，同尺寸档配方
     还有库存就原地复制，最多 N 张；`reuse_min_fill=0.80` 以下的板型不复用。
     cap 调到 10 反而更慢（1988s 对 1634s），默认保持 4。
   - **两遍尾板精修**只在 ≤400 件时启用；citizen 实测第二遍 ~10s 但不改板数，
     大单直接跳过。`--beam-budget 0` = 束搜索不限时（质量优先）。
   - **并行**：`--parallel-workers N`（`src/parallel_nesting.py`）——按材料分组
     并行零损失；同材料 >500 件再按尺寸档分层切批，每批自带尾板（3 批约 +3 张），
     必须配尾部合并 + 回看补回。纯 Python 排板在多线程下被 GIL 限制，只能多进程。
     **多进程不可用时必须退回单批**（`probe_multiprocessing`）：顺序跑多批
     更慢且多耗板（citizen 149 张/361s 对 148 张/262s）。自检脚本
     `scripts/check_parallel.py`。
   - **束搜索的预算截断必须带 `greedy_fallback`**：2026-10-21 曾因漏传
     fallback，citizen 1543 件只排出 176 件仍显示"校验通过"。
     现在 `nest_parts` 与 `main.py` 都有件数强制校验，丢件直接报错。
4. 每轮按排列键贪心放置，旋转角度由 NestingProfile.rotation 控制
5. 精确校验：边界 + DE-9IM 重叠检测
6. 排板结束后先报告使用大板数量，用户确认后再执行后处理推板；`--no-confirm` 可跳过确认
7. 若指定 `--kerf`，排板后按每张板的贯穿通切刀数校验实际材料长度，
   材料长度 = 零件外包络跨度 + 通切刀数 × kerf，必须 ≤ 标称尺寸 + 让尺

**认证确定性模式**（`--certified`，2026-10-31 起）：解除排板链路的一切
墙钟分支——束搜索不限时、多板尾解无 deadline、LNS 只受迭代/耐心预算
控制——同一确认图纸 + 同一请求参数 + 同一算法/依赖环境下，结果逐位一致
（版本号、布局、交付 DXF 字节）。请求快照记录算法版本
（`src/nesting.py` 的 `ALGORITHM_VERSION`，改动布局逻辑必须 bump）+
python/shapely/ezdxf 版本 + 图纸画像内容摘要，任何一项变化都是不同的
排板血缘（不同 request_id）。当前仅支持桥切单批：deepnest 直接拒绝，
`--parallel-workers>1` 自动退回 1；运行更慢，只用于认证交付。认证模式
下若仍触发任何墙钟截断标志（lns_budget_exhausted / multi_tail_timeout /
beam_budget_exhausted）直接抛错 fail closed。探索性运行（默认）被墙钟
截断时在 stats / 工具输出里带 `determinism_hazards` 标志，不作为认证结果。
门禁：`tests/test_certified_determinism.py`（进程内双跑同版本号+同字节，
跨 PYTHONHASHSEED 子进程同布局签名）。

**对话式换条件重排**（2026-10-31 起）：`stonebot_configure_nesting`
在 `nested_reported` / `postprocess_confirmed` 阶段调用时，应用新参数
并立即用**同一份确认图纸**重排（不重读图、不重确认），返回
`renested: true`；每次重排追加一个不可变 NestingRevision，旧版本保留
可回滚比对。适用场景：改旋转限制、换大板尺寸、改刀缝/工艺、让尺是否
参与规划（`usable_width_mm/usable_height_mm` 设为实物尺寸即参与）。
重排失败（新尺寸放不下）返回 `RENEST_FAILED` 并恢复原配置与原布局，
会话不阻塞，改条件可直接重试。图纸修正后旧版本按 `confirmed_digest`
拦截，禁止回滚。确认快照与版本链已进插件上下文快照，MCP 进程重启后
仍可重排/回滚/按原样交付。

### Step 6: 生成排板 DXF

输出文件：`output/{name}_nested_{W}x{H}.dxf`

图层结构：
- SHEET_BORDER：大板外框（红色）+ Sheet 编号
- OUTER：台面板外轮廓（黑色）
- HOLES：盆孔/水龙头孔（蓝色），不参与排板但跟随面板
- NUMBERS：板件编号（居中）

每个面板 + 孔洞 + 编号组成 GROUP（`doc.groups.new(name).extend(entities)`），选中即全选。

### Step 6.1: 人工调整布局传播（2026-11-06 起）

用户可以另存一份排板 DXF，在 CAD 中整组移动规格板，并把调整后的文件重新交给
StoneBot。系统只传播平移，不改变规格板几何、编号、孔洞或旋转方向：

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\apply_layout_adjustment.py `
  "用户调整后.dxf" --reference-sheet 149
```

- 样板入口是 DXF 中的 `Sheet_n` 编号；源调整文件不得被覆盖。
- 板型匹配使用“大板尺寸 + 规格板规范形状多重集”，不依赖不同大板中的编号相同。
- 只有规格板库存完全相同的板才作为同类板；找不到或不一致的目标板明确跳过。
- 先计算整套目标布局，再做大板边界、组间重叠、编号文字、孔洞归属校验；整张板
  通过后才实际移动 GROUP 内实体。
- GROUP 内外轮廓、孔洞和编号一起移动，ARC/CIRCLE/bulge 等实体类型不变。
- 输出新 DXF 和 JSON 清单；旧排板 DXF 保留，不自动增减大板数。
- 当前先支持完全相同板型；部分相同板型的受控套用后续再开放。

## 约束系统（src/constraints.py）

### NestingProfile 参数

| 参数 | 类型 | 说明 |
|------|------|------|
| rotation | list[int] | 允许的旋转角度，如 [0] 或 [0,90,180,270] |
| arbitrary_rotation | bool | 是否允许任意角度旋转（水刀/激光 DeepNest） |
| min_gap | float | 最小切割间距 mm，0=不要求 |
| group_mode | str/None | "one_set_per_sheet" 或 None |
| slide_to_edge | bool | 排板后推边压实，空出内部切割通道 |
| align_edges | bool | 推边时尽量对齐相邻面板边缘 |
| sheet_thickness | float | 大板厚度 mm（记录用） |
| edge_margin | float | 面板距板边最小距离，通常 0 |
| processing_class | str | `bridge` 或 `waterjet_laser` |
| uses_deepnest | bool | 由 processing_class 推导，水刀/激光为 True |

### 预置模板

| 模板 | rotation | gap | 分组 | 旋转 | 用途 |
|------|----------|-----|------|------|------|
| textured | [0] | 100mm | 一套一板 | 禁止 | 纹路大板 |
| min_sheets | [0,90,180,270] | 0 | 无 | 允许 | 最少板数 |
| balanced | [0,90,180,270] | 60mm | 无 | 允许 | 折中 |
| quick | [0,90,180,270] | 0 | 无 | 允许 | 快速预览 |
| waterjet | [0,90,180,270] | 0 | 无 | 允许 | 水刀 DeepNest |
| laser | [0,90,180,270] | 0 | 无 | 允许 | 激光 DeepNest |

### 使用方式

```bash
# 预置模板
python main.py input.dxf 3200 1800 20 --profile textured
python main.py input.dxf 3200 1800 20 --profile min_sheets

# 覆盖参数
python main.py input.dxf 3200 1800 20 --profile textured --rotation "0,90" --min-gap 50

# 自由组合（不选模板，直接指定参数）
python main.py input.dxf 3200 1800 20 --rotation "0" --min-gap 100 --no-slide

# 排板后自动确认板数，直接进入后处理
python main.py input.dxf 3200 1800 20 --no-confirm

# 混合板尺寸：普通板 3200x1600，特殊板 3225x1625，先只报板数
python main.py input.dxf 3200 1600 20 --quick --special-size 3225x1625 --report-only

# 特殊板会自动尝试两张头尾相接共用一张；确认板数后继续后处理
python main.py input.dxf 3200 1600 20 --profile min_sheets --special-size 3225x1625 --quick --budget 30 --no-confirm

# 水刀 DeepNest（自动旋转）
python main.py input.dxf 3200 1600 20 --process waterjet --quick --budget 0 --no-confirm

# 水刀有序配对排板（大面积先配对成规则模组，小面积件最后填缝）
python main.py input.dxf 3200 1600 20 --process waterjet --pairing --quick --budget 0 --no-confirm

# 水刀低填充板联合重排（非配对模式，只接受板数减少的完整结果）
python main.py input.dxf 3200 1800 20 --process waterjet --quick \
    --low-fill-rework --low-fill-threshold 0.6 --budget 60 --no-confirm

# 水刀/激光 NFP-lite：增加轮廓顶点接触候选，用于进入 U/L 形凹槽
python main.py input.dxf 3200 1800 20 --process waterjet --quick \
    --candidate-mode nfp_lite --no-confirm

# 水刀 DeepNest，禁止旋转但启用共边配对
python main.py input.dxf 3200 1600 20 --process waterjet --no-rotation --pairing --quick --budget 0 --no-confirm

# 水刀 DeepNest，禁止旋转且不配对
python main.py input.dxf 3200 1600 20 --process waterjet --no-rotation --quick --budget 0 --no-confirm

# 冷启动：忽略历史模板/已验证案例/审图缓存，只依赖原始 DXF + 画像配置
python main.py input.dxf 3200 1800 20 --cold-start --profile quick --report-only

# 标准口径说明：3200x1800 大板、让尺各 30mm、刀缝 5mm、可利用尺寸不含让尺
# （零件排 3200x1800，刀缝校验允许 3230x1830，外框画 3200x1800）
python main.py input.dxf 3200 1800 20 --cold-start --drawing-profile canada3l \
    --profile min_sheets --budget 60 --kerf 5 --sheet-oversize 30,30 --no-confirm

# 同上，但本次"可利用尺寸包括让尺"：零件可用 3230x1830，刀缝没有额外余量
python main.py input.dxf 3200 1800 20 --drawing-profile canada3l \
    --profile min_sheets --kerf 5 --sheet-oversize 30,30 \
    --usable-includes-oversize --no-confirm

# 显式复用已验证模板布局（默认关闭，默认只用算法排板）
python main.py input.dxf 3200 1800 20 --use-template --no-confirm
```

## 关键经验

### 画像库积累：提议 → 核对 → 登记（2026-10-16 起）

读图是项目的核心竞争力：只有分析图纸准确才能排板。画像库是数据资产，
新画像**不再手写**，走三步流水线：

```bash
python main.py new.dxf --propose-profile            # 1. 自动提议候选画像
# 人工核对问题清单（件数/编号格式/排除项），必要时编辑草稿
python main.py new.dxf --register-profile <草稿路径> # 3. 复算后登记入库
```

- `--propose-profile` 自动产出：panel_layer(s)、number_layers、label_pattern
  （字符类游程归纳最紧正则，数字段+大写段自动命名 material/shape）、
  closed_tolerance（缝隙 p95）、small_area_threshold（面积断层 ≥8 倍）、
  build_hierarchy（有 CIRCLE 即 True）、exclude_linetypes（全部非实线）、
  expected_counts（候选参数实读结果，标"待确认"）。
- `--register-profile` 的硬门槛：登记前复算 expected_counts，**与草稿不一致
  默认拒绝**（`--force` 例外并写"[登记警告]"进 notes）；同名画像默认拒绝
  覆盖。写画像 JSON（含 fingerprint）+ `validated_cases/{name}.json`
  （含 source_sha256）。
- 入库标准：画像 + fingerprint + expected_counts + notes（写清取值依据，
  citizen.json 是范本）+ 已验证案例，五件齐才算积累完成。
- 库的健康度看两个收敛指标：新图纸**命中率**（已有画像直接读准的比例）
  应上升，**新增画像率**应下降。
- 冒烟验证：CGR45final 提议结果与手写画像逐项一致（203/306/203，
  正则功能等价）。

### 历史回填：把已核对过的项目补成完整资产（2026-10-16 起）

`scripts/backfill_validated_cases.py`（逻辑在 `src/case_backfill.py`）扫描
`output/*/*_recognized.json` 的 `input_digest`（源图 sha256）与 `profile_name`，
在 `--sources` 指定的目录里**按 sha256 内容配对**源图（源图不进仓库），
用生产读图链路复算件数与指纹，然后**只补缺口**：缺 fingerprint 补指纹、
缺 expected_counts 补件数、缺 source_sha256 补摘要、缺案例建案例。

```bash
python scripts/backfill_validated_cases.py --sources "D:\图纸"    # 只报告（默认）
python scripts/backfill_validated_cases.py --sources "D:\图纸" --write
python scripts/backfill_validated_cases.py --source mercury="D:\图纸\水星.dxf"
```

- 默认只报告，`--write` 落盘；`--verify-all` 连已完整的画像也复算（慢）。
- **绝不按文件名猜源图**：优先级为 显式 `--source` > 案例 source_sha256 >
  历史运行摘要 > 案例指纹记录的原图路径（按名称回找，必须通过指纹结构复核，
  复核不过就放弃绑定）。
- **不一致只报告**：已声明件数与复算不一致时，**带件数**的动作默认拦下
  （`--force` 才写并把"[回填警告]"留进 notes）；补指纹、补 sha256 这类
  **身份类**动作不受件数不一致影响。
- 一画像多源图（`dongguan_outlets` 对应东莞奥特莱斯1/2）时 expected_counts
  不猜测；指纹只跟"已解析的那张源图"的案例比，避免拿另一张图误报。

### 案例库立刻暴露的三处"声明值已过期"（2026-10-16 回填 + 复算二分定位）

第一次全库体检就报出：三个项目的 `expected_counts` 已经不能被当前代码复现。
**这不是工具误报，是"人类核对过的真值"与"现在的代码"之间的差**——正是把
validated_cases 纳入 CI 的意义。定位方法：用
`git archive <sha> src drawing_profiles | tar -x -C <树外目录>` 把历史提交的
代码树导出到仓库外（不动 `.git`），拿同一张源图复算，二分定位改动点。
结论是**两处真回归 + 一处源图改版**：

| 项目 | 声明 | 现算 | 根因（已定位到提交） |
|---|---|---|---|
| mercury 水星 | 1258 | 1243 | **回归**：`49da243`（09-19「分离闭合与清理容差」）把"末点落在已有边上 ⇒ 兜成闭合"这条判定也钳到 0.01mm，覆盖了画像声明的 `closed_tolerance: 0.1`。最小复现：末点距已有边 0.031mm 的 8 顶点轮廓，旧码读成 1 件、现码 0 件。水星 15 件（F-厨房 / F1-卫生间，L 形 2.06~2.27m²，均已分配房号编号）被静默丢弃 |
| fuzhou_wanxiangcheng1 | 133 / 36 / 133 | 143 / 268 / 143 | **回归（图层过滤）**：多出的 10 件来自画像明确排除的图层——`F-地材造型线` 5、`ST-02算量` 4、`现场实际间隔柱定位` 1；孔洞 36→268 由这些越界件带来。登记的 133 = ST-01水刀 28 + ST-02整砖 86 + ST-12整砖 19，与画像 notes 完全一致 |
| canada_ifc | 765 编号 | 766 | **源图改版（已重新登记）**：案例指纹与现行源图不是同一修订（LWPOLYLINE 779→766、编号层 749→767、多出 Defpoints 10），765 来自 09-02 之前的旧版图；而 09-02、09-19、HEAD 三个代码版本读现行文件都得 766。2026-10-16 按现行修订重新登记为 **766 / 0 / 766**（sha256 `43a415fc…`，源图入 `tests/fixtures/dxf/` 接入门禁），旧值 765 与两个修订的差别写进案例 notes 保留血缘 |

处理原则：**不自动改写**（会动人类核对过的基线）。canada_ifc 属"源图改版"，
按现行修订**重新登记**（而不是改代码）；水星与福州万象城1 是**读图回归**，
要修代码而不是改声明。

**两处回归已修（2026-10-16 当日）**：

| 项目 | 修复 | 验证 |
|---|---|---|
| mercury 水星 | 闭合判定的容差三分法（见下「DXF 容差三分法：缺口 / 重复顶点 / 退化残点」）+ `_point_on_segment` 量纲错配 | 真实图纸（sha256 与案例一致）复算 **1258 / 0 / 1258**；与原状态逐件比对是**严格超集**（+15 件、0 丢失，+32.7m²），解析式核对 6×2.057 + 9×2.266 m² 对得上 |
| fuzhou_wanxiangcheng1 | 画像新增 `exclude_layers` 字段（见下「画像 exclude_layers」） | 夹具复算回到 **133 / 133**（孔洞 35，见下） |

fuzhou 修好后孔洞是 **35** 而不是声明的 36，原因已定位（不是本次改动引入）：
实体 `198C`（ST-02整砖，56 顶点开口多段线、缝隙 598mm）按画像容差闭合后自接触，
`buffer(0)` 得**同向两瓣** 27.00 + 1.45 m²，而现行代码只保留最大瓣，落在被丢弃
那瓣里的 ⌀165 孔（handle 1885）随之丢失；`163B` 同类（0.89 → 0.47 m²，未带孔）。
口径待定（自接触环算一个零件还是两个），已按"不自动改写声明"原则登记进
`validated_cases/fuzhou_wanxiangcheng1.json` 的 `known_deltas`，门禁按登记值放行
并告警。

门禁状态（2026-10-16 起）：`tests/test_validated_cases.py` 把案例库与本地夹具
绑成读图门禁——有夹具的案例断言复算件数；**声明值与现行代码的差异必须写进案例
JSON 的 `known_deltas`**（不自动改写声明值），门禁按登记值放行并告警；差异一旦
被修掉（当前值回到声明值），该条登记立刻失效变红，逼着删掉登记、恢复严格断言。
客户 DXF 不进入 Git。`tests/fixtures/dxf/manifest.json` 只保存文件名、SHA-256、
字节数和期望计数；原始文件由 `scripts/fetch_fixtures.py` 从私有 S3/MinIO bucket
或私有挂载目录拉取。设置 `STONEBOT_REQUIRE_FIXTURES=1` 后，缺夹具直接失败，
不再通过 `skip` 掩盖覆盖缺口。`tests/fixtures/benchmark_cases.json` 另补了
`canada3l_read`。

### DXF 容差三分法：缺口 / 重复顶点 / 退化残点（2026-10-16 修复水星时确立）

一张图的 `closed_tolerance` 是**缺口**容差（"允许这么大的缝仍算闭合"），
不能顺手拿它当"顶点噪声"阈值——`fuzhou_wanxiangcheng1` 声明 1000mm，
拿它去去重会把整条多段线的顶点并掉（实体直接消失），拿它当残点阈值会把
正常边长裁掉（1000x1000 闭环被裁成三角形）。三件事必须分开：

| 判定 | 用哪个容差 | 代码位置 |
|---|---|---|
| 缺口算不算闭合（首尾距离、末点落在已有边上兜闭合） | 画像声明的 `closed_tolerance` | `dxf_reader._is_closed` / `_is_recoverable_closed` |
| 重复顶点（相邻重复点、首/末点与内部顶点重复） | 一律 0.01mm（`cleanup_tolerance`，上限钳死） | `dxf_reader._closed_loop_points` 分支 A/B/C |
| 退化残点（末点落在已有边上，CAD 收口残点） | `min(画像容差, 0.1mm)`（`_stub_tolerance`，制造噪声尺度） | `dxf_reader._closed_loop_points` 分支 D |

另外两条同批修的坑：

- `_point_on_segment` 的端点余量原本写成 `dot <= length_sq + tolerance`
  ——`dot`/`length_sq` 是**面积**量纲而 `tolerance` 是长度，量纲错配对不上，
  0.031mm 的收口误差需要 19.9 的"容差"才能判成落在边上，等于这条判据作废。
  现改为 `tolerance * 边长`。
- 实体自带闭合标记（`LWPolyline.closed` / `Polyline.is_closed`）时，顶点表
  就是环本身：**只去重不裁剪**（`_closed_loop_points(vertices_are_closed=True)`）。

### 画像 exclude_layers：显式排除图层，分类器不能"凭几何捡回来"（2026-10-16 起）

`panel_layers` 是"哪些图层是规格板"，`exclude_layers` 是"哪些图层明确不是几何
内容"（区域用料指示面板、重复算量图层、柱位/灯柱定位层、Defpoints 等）。
读图在 `hint` 模式下也会**无条件跳过** exclude 图层（`extract_closed_entity_candidates`
里排除判定不分模式），不再给分类器按几何形状把它们捡回来的机会——福州万象城1
多出的 10 件就是这么进来的。

- 只作用于**几何提取**（含孔洞归属）；编号/区域/列头材料等**文字收集不受影响**
  （福州万象城1 的编号在 0 层，0 层被排除的是几何）。
- 取值依据写进画像 `notes`，并由 `validated_cases` 的件数复算兜底。

### 双线图纸：外框成件（2026-10-16 起，`band_face_merge_mm`）

很多下单图是**双线绘制**的：台面/挡水按**外框**成件，外框内侧 20~26mm 处的
平行线只是"边缘加厚"的界线（不是孔洞、也不是另一件；清单里那些 32mm 宽的
石条就是加厚用料）。线网络读图会把这样一件拆成"内芯 + 一圈薄片"——
雪花白洗手台 `792x100` 的成品被拆成 `752x80` 内芯 + `752x20` 顶条 +
`20x80` 端帽 x2，`800x430` 的台面被拆成 `774x405` 内芯 + 一圈加厚带。

**首选：按颜色/线型排除示意线**（`exclude_colors` / `exclude_linetypes`）。
图纸通常用颜色区分"零件外框"与"磨边/示意线"——雪花白洗手台的外框是
BYLAYER（颜色 7），而磨边示意线是 `M_LINE` 颜色 **2**、`X5_LINE` 颜色 **6**、
`R_LINE` 颜色 **3**。不排除时，示意线与外框相交的角落会被当成缺口
（**立板两端各少一块 20x20**，成品面积比 792x100 少 0.0008m²）。
画像写 `exclude_colors: [2, 3, 6]` 后：**6 件 / 4 孔 / 6 编号**，
`792x100`、`405x100`、`417x100` 都是精确矩形（79200 / 40500 / 41700 mm²）。
`exclude_colors` 在 strict/hint/off 与线网络模式下都生效（256 = BYLAYER）。

**兜底：薄片合并**（颜色法不适用时）。画像声明 `band_face_merge_mm`（薄片
最小外包边阈值，mm；0 = 关闭）后，读图按下面的规则并回一件
（`drawing_profile._merge_band_faces`）：

* **薄片判据**：最小外包边 < 阈值，或 面积/外包面积 < 0.3（环形加厚带）；
* **归属**：薄片并回**相邻**（边界距离 ≤ 0.5mm）的**非薄片**面，相邻有多个时
  取面积最大的——两个相邻零件之间的端帽因此各归各家，不会被粘成一件；
* **结果**：取并集的外轮廓（内缩线不再算边界）。

参考案例（用户核对的成品尺寸，**已登记并接入门禁**：画像
`drawing_profiles/snow_white_basin.json` + 案例
`validated_cases/snow_white_basin.json`（6/4/6）+ 夹具 + 基准用例
`snow_white_basin_read`）：雪花白洗手台 → **6 件 / 4 孔**：
`XST-1 800x430`（Ø25 龙头孔 + Ø50 盆孔）、`XST-4 800x450`（同）、
`XST-2 792x100`、`XST-3 405x100`、`XST-5 792x100`、`XST-6 417x100`；
图纸自带的 6 个 `XST-*` 标签各落在一件里（点落图形内即可对上）。
被排除的噪声件（文字旁的一个造型框）用画像 `exclude_entity_handles`
点名（该字段现在在**线网络模式**下也生效）。

### 线网络模式的编号归属：显式开关（`network_assign_numbers`）

线网络模式默认**不做编号归属**（历史行为：避免把图面零碎文字乱挂到碎片上），
于是 `XST-*` 这类标签一个都匹配不上、原位 DXF 全是 `P-xxxx` 自动号。
画像声明 `network_assign_numbers: true` 后按 `assignment_mode` 正常匹配
（雪花白洗手台 6 个标签 6 件全中），审图也会走完整的编号问题检查。

### 提议工具：标签正则的组名按"出现先后"命名（2026-10-16 修正）

`_normalize_label` 按 `material-shape` 拼回标签，所以 `induce_label_pattern`
必须把**文本里第一个**（数字或大写字母）段命名 `material`、第二个命名
`shape`。原先按"先数字段 → material"命名时，`XST-1` 会被拼成 `1-XST`。
已知遗留：不带分隔符的标签（如 `A1`）会被规范化成 `A-1`（`_normalize_label`
固定用 `-` 拼接），遇到这类图纸需人工确认口径。

### 线型过滤是第一步
ZIGZAG 线型的大样图标记必须排除，否则会被误识别为规格板。
实线 = CONTINUOUS 或 BYLAYER（且所在层线型为实线）。

### 矩形快通道：尺寸档 + 行/列 guillotine 模式（2026-10-20 起）

**判据**：`nest_parts(rect_fast=True)`（默认）且全部零件 `is_rect_like`
（外轮廓/外包络 ≥ 0.98，带小倒角的矩形也满足）、`min_gap ≤ 0`、允许 90° 旋转、
未启用 `first_part_left_edge`。命中时直接走 `src/rect_nesting.py`，**跳过**
普通贪心配置、LNS 与压缩，报告 `parameters.optimizer.rect_fast_path=true`。
默认开启束搜索时，矩形快通道只产生一个候选，不直接返回；束搜索候选完成后按
「板数 → 圆盘锯让刀（启用时）→ 最弱尾板 → 制造评分 → 紧凑度」统一择优。
固定朝向还会把两套候选的
有效板型转成整数变量，在每种规格数量精确相等的前提下求最少板型配比。optimizer
stats 记录 `rect_fast_sheets`、`beam_sheets`、`pattern_integer_sheets` 和
`selected_layout_path`。ST-8 2018 件实测：快通道 585 张，逐板束搜索 580 张，
板型整数配比 578 张，最终选择 578 张。
CLI/Agent 工具可用 `--no-rect-fast`（`rect_fast=false`）强制关闭该通道，
便于和通用引擎做同口径 A/B。

**算法**：按外轮廓分尺寸档（长边/短边）→ 生成每张板的**行模式**（横带，带内
按长边排）与**列模式**（竖列，列内同类堆叠），两者都是 guillotine 切法 →
在"各档剩余数量"上做束搜索（按板数、剩余面积择优）→ 落成坐标
（`RectPlacement`，字段与 `_Placement` 一致）。

**实测（酒店 ST-201，332 件 / 3 个尺寸档 / 3200x1600 / 让尺 30 / 刀缝 5）**：
**50 张 / 79.82% / 排板 2.6s**（同口径贪心配置 90.8s、束搜索 35 分钟未完成）；
每板 30×5 件、15×10 件、4×6 件、1×8 件，**没有"1 件尾板"**（最低填充 62.1%）。
报告里的"理论最少 40 张"是纯面积下界、**不可达**：所有零件都有一条 635 的边，
1600 高的板最多放两排 635 或五列 635，余条装不下任何件，单板填充上限约
83~84%——48 张才是现实下界，50 张很可能已是最优（放宽束宽到 400、模式库 600
仍停在 50）。

**局限**：以"外包络近似矩形"为前提（T 形/L 形等填充率 <0.98 会自动回落到通用
引擎）；版式固定为行/列两段切法；LNS/压缩在这条路径上不执行（模式版式已经
是规整切法，压缩容易破坏可切性）。

### 孔洞检测不能用 shapely.contains()
`contains()` 对精度敏感，改用 centroid 包容 + 交集面积比（>90%）更可靠。

### 编号匹配需考虑坐标偏移
原图坐标可能很大（几十万单位），search_radius 默认 50 不够。按实际情况调整（如 5000）。

### 多编号图层不能只靠“编”字图层
同一图纸可能同时存在多个编号相关图层，必须用
`DrawingProfile.number_layers` 显式指定，不能只依赖图层名含“编”的旧逻辑。

### 材料前缀决定是否排板
启用 `material_group_enabled` 后，允许材料前缀集合由
`DrawingProfile.allowed_material_prefixes` 决定；没有允许材料前缀的零件
即使识别为封闭图形也不排板。

### 列头材料：按质心 x 归列，边界取楼层标签左边缘
多层平面图（如 citizen）x 方向每列 = 一个楼层，列头同时写 `L-XX LEVEL` 与
`材料：ST-x`。画像开 `material_column_enabled` 后，零件按**质心 x** 归属到
所在列，材料号写进 `Part.material_group`，原位 DXF 也据此标注。

- 列边界取楼层标签的**左边缘**（这些标签是左对齐 TEXT，`insert.x` 就是左边缘），
  与 `_analysis/material_usage_report.py` 同口径；用包围盒中心当边界会让每列
  右移半个字宽，边界附近的零件会被错分到相邻列、甚至落到第一列之外变成"无材料"
  （2026-10-14 踩过：3524/3525，`1002-01` 掉出列外）。
- `material_group_enabled`（按编号前缀取材料）与 `material_column_enabled`
  （按列取材料）是两条来源；`apply_material_grouping` 优先保留读图阶段已写入的
  `Part.material_group`，否则 citizen 这种"编号是房号"的图纸会被判无材料而整体跳过。
- `ST-7/ST-8` 表示该列两种料都用，图面没有拆分依据，只能整体记作一组，
  要落地"不同材料不共板"必须先由用户给出拆分方式。
- 分单排板用 `--material ST-6`（多个用逗号分隔）过滤零件：材料组找不到时
  直接报错并列出可用材料组，不静默排空；过滤后输出目录里的原位 DXF /
  排板 DXF / 报告只含该材料的零件。

### 禁止旋转时首件左贴边可能不满足
`first_part_left_edge` 要求首件最长直边贴大板左边缘；若 `--no-rotation`
且原图最长边不是竖直方向，系统会回退为普通左下放置，此时不能保证该规则。

### 水刀/激光引擎的角度策略：边对齐，不要等步长铺满 360°
`src/deepnest_engine.py` 默认 `angle_mode="edge"`：候选旋转角来自"让零件最长
直边与板边平行"（并始终包含 0/90/180/270），不再是等步长枚举。CGR45final
（203 件，3200x1800）实测：

| 角度集 | 板数 | 出材率 | 耗时 |
|---|---:|---:|---:|
| 4 角 (0/90/180/270) | 54 | 67.55% | 8.7s |
| 24 角 (15° 网格，旧 quick) | 61 | 59.80% | 35.4s |
| 72 角 (5° 网格，旧 full) | 61 | 59.80% | 104.3s |
| **边对齐，最长 8 边（现默认）** | **54** | **67.55%** | **10.0s** |

结论：**细化角度不但没有更密，反而更差**（贪心近视——更多旋转让它先把零件
放歪、堵住后续空间），5° 相对 15° 更是纯浪费（板数相同、多 69s）。
多轮排序也不是杠杆：4 角 1 轮 54 张 / 4 轮同样 54 张。

实现要点：

- 参与边对齐的直边按长度降序取前 `_MAX_EDGE_ANGLES=8` 条——上限 16 会退化到
  55 张且更慢，过短边带来的方向是噪声；
- 曲线兜底用「最长 8 条边占外轮廓周长的比例」判定（`_EDGE_COVERAGE_MIN=0.6`），
  **不能**用「边方向数」判定：CAD 导出的矩形常带几十个冗余顶点/微段，方向数
  很多但长边占比接近 1.0，属于多边形而非曲线件（CGR45 有 37 件如此，误判会
  多花 1 张板）；
- `angle_mode="grid"` 保留旧的等步长枚举（需要全角度扫描时显式使用），
  `"hybrid"` 为边对齐 ∪ 网格；`rotation_step` 只在 grid/hybrid 下生效；
- 未传 `part` 时 `angle_candidates()` 保持旧的网格行为，兼容既有调用方。

### 口径必须写清：标称尺寸 / 让尺 / 刀缝 / 可利用尺寸（2026-10-13 用户锁定）

用户今后按这个格式说明大板口径，四件事必须齐：

> 大板尺寸 3200x1600，长宽让尺各 30mm，刀缝 3mm，
> 本次排板大板可利用尺寸不包括让尺（或包括让尺）

规则：

- **大板尺寸 = 标称**（3200x1600），也是登记/对比时写的板尺寸；
- **让尺 = 标称之外的实物余量**，`30` 表示该维度总量 +30（实物 3230x1630），
  **不是每边 +30**（那是 3260x1660）；让尺存在的意义只有一条——消化切割刀缝；
- **刀缝**：圆盘锯（桥切）常 3~5mm；**水刀刀缝可不计**，不做刀缝材料校验；
- **可利用尺寸 = 零件实际能占的范围**，**默认 = 标称（不含让尺）**；
  只有用户明确说"可利用尺寸包括让尺"时才 = 标称 + 让尺。

代码落点（`main.resolve_sheet_caliber` 是唯一口径入口）：

- 排板空间 = 可利用尺寸；
- 刀缝校验允许 = 实物尺寸 = 可利用尺寸 + 让尺（让尺只计一次）；
- DXF 外框 = 可利用尺寸（默认即标称 3200x1600）；
- 报告 `sheet_dimensions` 必须能还原口径：`width/height`（标称）、
  `sheet_oversize_x/y`（让尺）、`usable_width/height`（可利用）、
  `usable_includes_oversize`、`physical_width/height`（实物 = 标称 + 让尺）、
  `kerf_allowance_x/y_mm`（= 实物 − 可利用）。
- API/agent 路径（`src/tool_handlers.py`）：排板空间取契约的 `SheetSpec.usable_*`
  （工具参数 `sheet_width/sheet_height` 只在没有契约时回退）；桥切刀缝材料校验
  在 `postprocess` 阶段执行，失败写进 `ctx.validation_errors` → `write_dxf`
  拒绝出图；水刀/激光跳过（刀缝可不计）。

**清单排板（`--list-nest`）是已确认的例外：可利用尺寸包括让尺**（可用尺寸 =
标称 + 让尺，`--oversize` 就是这个让尺）。结论文本会打印
`大板口径: 标称 …，让尺 …（每维度总量），可利用尺寸 …（含让尺），刀缝 …`，
并另外给出标称计价口径。两条路径的默认口径不同，**不要互相"修"成一致**。

历史数字必须带口径才可比，且注意口径变更会作废旧数字：

- 东莞奥特莱斯2 的 53 张 / 68.86% 是 **3200x1600** 口径，与 3200x1800 不可比；
- 加拿大3L 的 **22 张 / 76.68%** 是在旧行为（让尺当"更大的料"、零件排进
  3230x1830）下测的，与现在的口径不可比；同口径（3200x1800）的实测是
  **24 张 / 72.13%**。要复现 22 张必须显式声明"可利用尺寸包括让尺"。

### 桥切排板质量的杠杆在"分组"，不在放置准则（2026-09-25 束搜索改造）

CGR45 的诊断结论：算法 52 张的填充分布**均匀**（53~79%，无一张差板），
模板 50 张分布形状相同、只是整体高 ~3pp——差距在"哪些零件共享一张板"
（跨尺寸档互锁配方，如 `1892x978 横 + 978x1791 竖 + 1819x648 横`），
所以拆板重排（LNS/回看）的小邻域在结构上补不上，此前所有 2→1 / 3→2
穷举失败都是这个原因。

解法（`src/beam_nesting.py`，桥切第二布局路径，默认开启）：

- 每开一张新板用束搜索找"当前库存能摆出的最满布局"：状态 = 各尺寸档
  剩余 + 空闲矩形 + 已放，扩展 = 空闲矩形 × 尺寸档 × 取向，按 bbox 已用
  面积保留前 beam_width 个布局；
- **尺寸档必须带形状签名**：同 bbox 但缺口方向不同的镜像 L 件必须分档，
  否则按代表件算出的缺口空区套到镜像件上会造成重叠（已有回归测试）；
- L 形件 bbox 内、多边形外的矩形缺口**回收为空闲矩形**，小件可直接
  放进缺口；合法性由"空闲矩形减法"构造保证，精校验在主流程兜底；
- 难排件两遍法（尾板件加权先排，两遍取较优）+ 多板耦合尾解
  （库存 ≤24 件时剩余件同时排进 K 张板，消灭尾部卡死）；
- LNS 子问题求解器同步换为束搜索（子集 ≤40 件，签名缓存），修复旧版
  "贪心子求解器找不到跨板重排机会"导致的零收益。

CGR45 @ 3200x1800 冷启动：贪心 52 → **束搜索 51 → 回看 50 / 72.95%
（纯算法追平已验证模板）**。已验证无效的方向：按剩余面积摊匀的
自适应 cap、"可用空闲面积"评分（56 张，更差）、最差板子集压缩穷举
（最差 3→2 到 6→5 需 95%+ 填充，几何不可行；混合选择 0/12）。
压缩靠"干净尾板 + 多边形精确回看"，不是靠子集重排。

### 布局择优要带"尾板项"；预算要确定而非墙钟（2026-10-14 P0）

最少大板数是**离散目标、有平台期**：板数相同的布局总浪费完全一样，真正的分界在
"最弱的那张板能不能被并掉"。因此：

- `nesting._layout_key` = **（板数 → 圆盘锯让刀（启用时）→ 最弱板已用面积
  升序 → 制造评分 → 紧凑度）**，
  贪心配置之间、束搜索与贪心之间、以及多次 trial 之间都用同一个键择优；
  此前尾板完全不参与择优，50 张是"撞"出来的。
- `nesting._lns_improve` 的预算改为 **迭代数 + 连续无改进轮数**（默认 40 / 12）
  为主控且确定；`--budget`（墙钟）降级为护栏，触发时在报告
  `parameters.optimizer.lns_budget_exhausted` 标记"本次不可复现"。
- 回看（`nesting_reviewer.find_reductions`）默认**不再设墙钟上限**：
  `--review-budget` 默认 `0`，只受 `max_reductions=5` / `max_donor_attempts=8` /
  `max_donor_parts=6` / `max_nodes_per_donor=3000` 这些确定性上限约束。
  旧的 120s 截断会让同一张图的回看结果随机器负载漂移（实测 quick 那次正是跑满
  120s 被切断）。上限必须同时限"试几个 donor"和"单个 donor 的节点数"：donor 拆除
  的代价 ≈ 零件数 × 目标板数 × 每件候选数，50+ 张板的单子上单 donor 就能吃掉几十秒
  （实测东莞奥特莱斯2：不设上限时回看 >10 分钟未完成，收紧后 ~10s）。
- `--quick` 只影响配置数与预算，不改变搜索空间（见 Step 5 的 beam 宽度说明）。

验收（CGR45final @3200x1800 冷启动）：`--profile min_sheets --budget 60` 连跑两次
**逐件完全一致**（51 → 回看减 sheet[40] → **50 张 / 72.95%**，
`lns_iterations=25`、`budget_exhausted=False`），`--quick` 也同样是 50 张。

### 水刀路径的零件外轮廓可能是 MultiPolygon（2026-10-14 修复）

`deepnest_engine._edge_segments` 直接取 `poly.exterior`，遇到被强制闭合或被 CAD
合成一个实体的**复合轮廓**（MultiPolygon）会抛
`AttributeError: 'MultiPolygon' object has no attribute 'exterior'`，
`--process waterjet --pairing` 在东莞奥特莱斯2 上必崩。现已按几何类型展开子多边形。

同单水刀基线（1109 件 / 3200x1600 / `--pairing --kerf 5 --sheet-oversize 30,30 --quick`）：
**53 张 / 68.86% / 123.1s**（理论最少 39 张），与 9-19 同结果但快约 3 倍；
每材料 01B 1 / 02B 6 / 03B 9 / 04B 13 / 05B 24 张。异形路径目前**没有搜索层**
（单趟 BLF + 滑动压实，`improve_budget`/`configs` 是死参数），是下一步的主要杠杆。

### 多板联合重排压缩：通道已建，但当前两单不触发（2026-10-14 P1）

`nesting._compress_sheets`：把 k 张填充最低的板**联合重排进 k-1 张**（`--no-compress` 关闭）。
它补上了 LNS 的一个机制缺口——LNS 里那次压缩的判定是 `len(got) <= k`，**并不要求少一张板**，
所以满板布局上几乎不会发生。新通道用 `_nest_single(max_sheets=k-1)` 硬性要求塞进 k-1 张，
并用子集束搜索兜底（贪心塞不下不代表塞不下）；`first_part_left_edge` 约束下跳过。

**口径陷阱（必读）**：可行性要用**外包络**面积（`_sheet_outer_area` = `pl.poly.area`），
不能用 `part.area`——后者是扣孔洞后的净面积（报告出材率用它）。CGR45 上两者差 12%
（外包络 235.9 m² vs 净 210.1 m²），用净面积会把可行性高估。

实测结果（离线探测已存布局，`_analysis/rea_youshi/probe_compress_offline.py`，
所有输入的"压缩前几何自检"均通过）：

| 布局 | 结果 | 尝试 | 耗时 |
|---|---|---:|---:|
| CGR45 50 张（桥切） | 50 → 50 未触发 | 28 | 7.9s |
| citizen ST-6 148 张（桥切） | 148 → 148 未触发 | 28 | 15.9s |
| 加拿大IFC 68 张（桥切） | 68 → 68 未触发 | 27 | 10.0s |
| 加拿大3L 24 张（桥切） | 24 → 24 未触发 | 42 | 56.3s |
| **东莞奥特莱斯2 53 张（水刀）** | **53 → 51 触发，几何校验通过** | 19 | 61.4s |

桥切四单不触发的根因是算术，不是记账：

| | 现状平均外包络填充 | 少一张板所需 | 子集压缩最低门槛 |
|---|---:|---:|---:|
| CGR45（50→49） | 81.9% | **83.57%** | k=4 需 92.1% / k=6 需 83.9% |
| citizen（148→147） | 87.6% | **88.21%** | k=3 需 83.5% |

回看也不是没搜尽：把上限放大到 120 donors × 20 万节点 × 400 候选仍是"未找到"
（`probe_review_budget.py`，26.9s 穷尽）。所以"少一张板"缺的是**打包效率**（平均填充 +1.2~1.7pp），
不是板数记账；CGR45 的人工验证模板同样落在 50 张，是同一结论的旁证。

**水刀单能触发**：该布局填充极不均（最低 **3.5%** —— 几乎空的一张尾板，中位 72.9%），
BLF 留下了可观的合并余地。注意：管线目前**只在桥切路径接入了 compress**
（`nest_parts_deepnest*` 还没有这个参数），所以这 −2 张目前只能离线复现；
把它接进异形路径是下一步的小改动。压缩重排会打散"共边配对"的摆法，
但零件本身是单独切割的，几何校验通过即合法。

**两个必须记住的坑**：

1. `beam_part_cap=60`：子集零件数超过它就不做束搜索兜底。东莞那张每板约 21 件，
   k=8 的子集接近 170 件——不做这个上限，这个默认开启的通道会在大单上跑 8 分钟以上。
2. 校验探测结果必须复用生产代码的 `_materialize` + `validate_nesting`：
   自己手写"平移 + 两两相交"时把内部约定的 `(x, y)` 当成 0 处理，会把整张板的零件
   挪到原点，凭空造出 1.1 万处"重叠"（本次真实踩过，差点误报一个假发现）。

### 加工方式与场景：台面走桥切，异形才走水刀/激光
**只有不规则的规格板（异形件）才用水刀/激光；台面板以圆盘锯（桥切）为主。**

- 桥切（bridge）是主路径，CGR45（203 件台面板）属于这一类；
- 水刀/激光只用于异形件（弧边、造型边）；拿台面图纸去比水刀引擎能力是错误对比；
- 当前 `Part` 模型**没有加工方式字段**，`NestingProfile.processing_class` 是
  整单唯一开关 → 同一张图里台面 + 异形混排时只能人工拆图，或整单用一种工艺
  （按件分派是待确认的架构改动）。

### 水刀搜索参数与低填充板重排（2026-10-22 更新）

`nest_parts_deepnest(configs=...)` 现在会实际驱动排序、放置准则、候选顺序与
凹角候选；`configs` 优先于 `trials`。`improve_budget` 是墙钟护栏，只在开始
下一套完整配置或低填充重排子问题前检查，不会截断单次结果，因此不会丢件。

CLI 的 `--low-fill-rework` 开启有界低填充板联合重排：先尝试全部低填充板，
再尝试“最弱板 + donor 板”的小子集，用多套排序/放置准则重排；只有板数
严格减少时才接受。`--low-fill-threshold` 默认 0.6。搜索同时受固定尝试上限
（96 次）和 `--budget` 约束。它暂不支持与 `--pairing` 组合，CLI 会明确报错，
不会静默忽略。

CGR45final 203 件 @3200x1800 实测：

| 模式 | 板数 | 出材率 | 耗时 |
|---|---:|---:|---:|
| 单套边对齐基线 | 54 | 67.55% | 10.7s |
| `--low-fill-rework --budget 60` | **53** | **68.82%** | 45.6s |

水刀仍没有跨全部板面的 LNS；低填充重排是定位碎板、按子集压缩的安全增量，
不是解决东莞类大单的完整搜索层。

### NFP-lite 顶点接触候选（2026-10-22）

水刀/激光可显式使用 `--candidate-mode nfp_lite`（API/工具字段
`candidate_mode`）。它不是完整 Minkowski NFP，而是在现有包围盒候选之外增加
“待放轮廓顶点与已放轮廓顶点接触”的平移候选：

- 去掉重复点和共线冗余点，单方向候选上限 8000；
- 所有候选仍经过现有 DE-9IM 精确重叠检测，共边不算重叠；
- 只用于水刀/激光；桥切、矩形快通道保持 `bbox`；
- U 形凹槽合成回归：默认候选 2 张板，NFP-lite **1 张板**；
- CGR45 203 件 A/B 不退化：两种模式均为 54 张 / 67.55%，耗时约
  10.7–11.8s（候选检查有轻微开销）。

下一步要在真实异形大单上验证，并增加按“几何签名 + 旋转角”的候选/NFP
缓存。当前没有把它设为默认。

已隔离验证过、对 CGR45 板数**无效**的开关（保留为显式实验入口，默认 legacy）：
`score_mode`（bottom_left/skyline/column/contact）、`candidate_order`、
`use_reflex`、`low_fill_rework`。该案例的板数由贪心"换板后不回头"的结构决定；
要再降板数需要批量候选构建 + 统一滑动，或真正的 LNS 跨板重排。

### 会话接口取 job_id 的地方必须校验任务归属
`/conversations/{id}/respond` 的 job 动作允许 planner 在 intent 里显式给 `job_id`，
所以取 job_id 的 `_resolve_conversation_job()` 必须调用 `_require_job_tenant()`；
角色按 `_CONVERSATION_ACTION_ROLES` 与同名 REST 端点对齐（变更类动作 = operator，
`get_job` 与 `GET /jobs/{job_id}` 一样不要求角色）。漏掉这一步时，只要知道别的
租户的 job_id（形如 `agent-<文件名>-<时间戳>`）就能查询、确认、继续、回看、纠正
或取消其任务（2026-09-29 全系统核对发现，2026-10-13 修复，回归测试
`tests/test_conversation_api.py::test_respond_rejects_job_of_another_tenant`）。

### 画像排序用指纹分层，不能只看图层名
`rank_profiles()` 只按"图层名是否命中"打分时，同一类图纸（0 层 + 编号层 +
建层级）会得到完全相同的分数，并列后按 `load_profiles` 的字典序取第一个，
结果 CGR45 被误配成 canada3l 画像。现在的规则：

- 画像带 `fingerprint` 且与图纸指纹相似度 ≥ `FINGERPRINT_MATCH_THRESHOLD`（60）
  时进入优先层；低于阈值**完全不加分**（否则该画像会对所有结构相近的图纸
  产生虚假优势）；
- 结构性布尔特征不一致必须**扣分**：`has_circle` 不一致 −15（有无盆孔/
  龙头孔是工艺上区分度最大的特征），`has_lwpolyline` / `has_line` 不一致 −5。
  只做集合 Jaccard 时 CGR45 与 countertop2 的相似度仍有 64.8，会互相抢占；
- 排名出现同分时**必须打印并列告警**，不能静默按文件名选；
- 画像 `fingerprint` 与图纸指纹同源（`drawing_profiles/validated_cases/*.json`），
  回填前要用 sha256 核对该案例对应的就是这份图纸（mercury 的案例指纹对应原始
  图纸，与编号后样本不一致，不回填）。

### 层级归并的 children 索引必须用 hierarchy 取值
`_build_part_hierarchy()` 返回的 `children` 是**按面积降序排列后的序号**，
取子级必须 `hierarchy[child_index]["poly"]`（对照 `dxf_reader.read_dxf` 的正确
写法）；并且被父轮廓直接包含的子轮廓在几何上就是孔洞，**不能再用分类器的
`role == "hole"` 二次过滤**。两者叠加会让孔洞被静默丢弃：CGR45 曾把 153 个
画成闭合多段线的盆孔整体丢掉（识别结果 holes 153/306，出材率被高估、
排板 DXF 漏孔）。画像 `expected_counts` 必须进入自动化断言。

### CIRCLE 实体单独处理
CIRCLE 永远是孔洞（水龙头/盆孔），不能作为外轮廓，但必须包含在层级检测中。

### GROUP 组织面板
排板 DXF 中每个面板外框+孔洞+编号用 GROUP 绑定，方便后续 CNC 操作时选中。

### 出材率解读
出材率 = 面板净面积 / 大板总面积。面板净面积已扣除孔洞，所以出材率会比看起来低一些。
实际材料消耗看大板张数，出材率主要用于不同方案间比较。

## 后处理（src/postprocess.py）

排板引擎只负责放置和优化，后处理作为独立的几何变换管道在校验前执行。

### PostProcessor 操作

| 操作 | 说明 |
|------|------|
| maximize_edge_clearance | 在不改变角度和大板归属的前提下，将面板重排到四边，最大化中央空区；使用 50mm 周缘候选点，失败时退回逐板滑动 |
| align_edges | 将相邻面板边缘对齐到同一直线（snap_tol=2mm），方便圆盘锯直线切割 |
| enforce_min_gap | 强制面板间最小间距，逐对推开过近的面板 |

### 执行顺序

排板完成 → 报告板数 → 用户确认 → maximize_edge_clearance → align_edges → enforce_min_gap

由 NestingProfile 参数控制是否启用。

## 特殊板头尾相接

普通板与特殊板分开排板：普通板用名义大板尺寸，特殊板用 `--special-size`。
特殊板排板不修改 `src/nesting.py`，而是在 `main.py` 中先尝试两张一组：

1. 搜索两块特殊板各自旋转后能否在同一张大板内无重叠放置。
2. 可配对则两张一张；不可配对则单独一张。
3. 该逻辑只处理特殊板，普通板仍走原有排板引擎。

## 清单排板（Excel/PDF 规格尺寸与数量）

仅从 `.xlsx` / `.pdf` 清单提取矩形规格件尺寸和数量，按材料自动分组排板，
输出文字结论（不输出 DXF）：

```bash
python main.py input.xlsx 3200 1800 20 --list-nest
python main.py input.pdf 2500 1400 20 --list-nest --no-rotation

# 同时指定两种可用大板，优先最小总板面积（最高出材率）；
# 总板面积相同时优先多用小尺寸板，再按板数最少选择
python main.py input.xlsx --sizes 2400x1200,2500x1400 --list-nest
python main.py input.xlsx 2400 1200 --special-size 2500x1400 --list-nest

# 生产口径：锯缝 5mm（零件为净尺寸），大板让尺 30mm/边
# 可用尺寸 2430x1230 与 2530x1430，报告同时给出标称计价口径
python main.py input.xlsx --sizes 2400x1200,2500x1400 --list-nest --kerf 5 --oversize 30
```

- Excel 列名支持 材料编号/长度(mm)/宽度(mm)/数量(件) 等自动识别。
- PDF 使用 PyMuPDF 表格检测。
- 口径：**可利用尺寸包括让尺**（可用尺寸 = 标称 + 让尺，`--oversize` 即让尺，
  用户 2026-10-13 确认）；与 DXF 排板默认口径相反，别照搬家口径去"统一"。
  结论里会打印标称/让尺/可利用尺寸/刀缝四项，并另给标称计价口径。
- 材料分组：材料列存在重复值时按材料分板；编号列值唯一时合并为同一组。
- Excel 工作表可能横向重复多组“成品尺寸/数量”列；解析时必须先按数量列
  拆成多个列组，再逐组识别，不能只读第一组。
- 矩形清单先按 PDF 参考排板逻辑配对：规格件旋转后横向并排，不设固定件数，
  只要总宽不超板宽、总高不超板高；先贪心选择利用率最高的配对模式。
- 大批量重复模式先固定；剩余小批量零件再用带记忆的回溯搜索精确优化，
  目标仍是总板面积最小、其次板数最少。
- 横向组合数量过大时停止全量枚举并回退 skyline，避免窄条/多规格清单卡死。
- skyline 回退路径按“大件先排 → 剩余空间先填短窄条 → 剩余长窄条短边竖排、
  优先开小尺寸新板”的顺序执行；这适用于 ST-104 这类大面积板 + 大量 95mm 窄条清单。
- 清单排板新增“大面积规格板先配对 → 窄条填入已排板剩余矩形 → 剩余窄条另排”
  候选（v3，含 `src/strip_packing.py` 精确剩余窄条 packer），
  `ST-104` 名义口径当前结果 121 张/98.4%（2400x1200 60 张、2500x1400 61 张，
  人工参考 121 张/98.9%）；生产口径 `--kerf 5 --oversize 30`
  结果 122 张（2430x1230 60 张、2530x1430 62 张，标称计价 389.8 m²），
  几何校验：越界 0、重叠 0、件间净间距恰为 5mm。
- kerf 化通过放大空间实现：件 +kerf、板 +kerf、零间隙相邻 = 件间 kerf 缝；
  `_fill_free_rect_renba` 的窄条节距必须用调用方传入的 `lane_width`，
  不能硬编码 95，否则放大空间会多放一排/一列导致越界和压叠。
- 窄条填入剩余矩形前，`_subtract_occupied_rect` 使用上下左右四块互不重叠的分区；
  旧的最大矩形表示会重叠，导致个别板件利用率超过 100% 或板件互相压叠。
- 清单排板默认自动生成 DXF；可用 `--output-dxf` 指定路径，或用 `--no-dxf` 关闭。
  `write_list_nesting_dxf` 会把布局相同的大板归为一组，只画一张代表图，
  并在图旁标注“数量 x N”。
- 配对结果与 skyline/混合尺寸候选一起比较，仍按总板面积最小、板数最少选择。
- 当前结论以完整清单为准：`ST-101规格板清单.xlsx` 解析为 14 行 562 件，
  大板 `2400x1200 + 2500x1400` 排板结果为 200 + 81 = 281 张，出材率 96.5%。

## 依赖

- Python 3.10+（部署镜像 `python:3.10-slim`；CI 跑 3.10 + 3.11 矩阵）
- ezdxf（DXF 读写）、shapely（几何计算）、numpy
- pymupdf（清单 PDF 解析）、fastapi + uvicorn（SaaS API）、pydantic（数据契约）

本地环境 2026-10-13 起固定（此前一直裸用系统 Python，没有虚拟环境）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

三份依赖文件的分工：`requirements.txt` 是**允许的版本区间**（人工维护的唯一来源）；
`requirements.lock.txt` 是**实测版本快照**（CI 与 Docker 构建用它锁版本）；
`requirements-dev.txt` = lock + `pytest` + `httpx`。
**测试依赖也是依赖**：`pytest` / `httpx` 长期漏声明，本地靠机器上恰好装着才绿，
CI 从第一次跑就是红的；改依赖时三份文件要一起看。
