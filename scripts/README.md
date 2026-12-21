# StoneBot Scripts

`scripts/` 只放薄的命令行入口、运维入口和可复现检查工具。业务规则、几何算法、
排板、校验和契约必须留在 `src/`，脚本只负责解析参数、调用 Core、写结构化结果。

新增脚本时遵守三条规则：

1. 不在脚本里复制 `src/` 的业务实现；
2. 不写死个人目录或机器绝对路径，路径必须来自参数或受控 Runtime 配置；
3. 顶层不执行副作用，使用 `if __name__ == "__main__":` 保护入口。

`scripts/` 下的现有路径可能被 CI、测试、Docker 或旧文档直接引用。移动或重命名
前必须先更新调用方；`check_mcp_conformance.py`、`benchmark.py`、
`fetch_fixtures.py`、`api_worker.py`、`remote_mcp_worker.py` 属于稳定入口，不应
随意改名。

## 入口分类

| 分类 | 脚本 | 职责 |
|---|---|---|
| Runtime / 服务 | `api_worker.py` | 独立运行异步排板 worker |
| Runtime / 服务 | `run_local_runtime.py` | 启动本地 StoneBot MCP Runtime |
| Runtime / 服务 | `build_dsh_plugin.py` | 生成可下载安装的 StoneBot DSH 原生侧栏插件包 |
| Runtime / 服务 | `setup_dsh_profile.py` | 安装仅开放 StoneBot MCP 的 DeepSeek Harness 本地 profile |
| Runtime / 服务 | `run_license_service.py` | 启动许可服务 |
| Runtime / 服务 | `remote_mcp_worker.py` | 隔离执行一次租户级 MCP 工具调用 |
| Runtime / 服务 | `run_dev.ps1` | 开发环境启动脚本 |
| Runtime / 服务 | `dev_env.ps1` | 加载本地开发环境变量（忽略提交） |
| Runtime / 服务 | `dev_env.example.ps1` | 开发环境变量示例 |
| 业务工具 | `apply_layout_adjustment.py` | 将人工调整后的样板布局传播到同类大板 |
| 业务工具 | `audit_saw_clearance.py` | 审计已有排板 DXF 的圆盘锯邻板碰撞 |
| 业务工具 | `repair_saw_clearance.py` | 固定板数下局部修复圆盘锯让刀碰撞 |
| 业务工具 | `extract_elevation_panels.py` | 从立面 DXF 提取石材板、壁龛和门洞 |
| 业务工具 | `extract_material_panels.py` | 按材料列头/标签提取规格板 |
| 业务工具 | `generate_slab_texture.py` | 为排板生成人造石纹理包 |
| 业务工具 | `relocate_texture_dxf.py` | 纹理包移动后重定位 DXF 图片引用 |
| 业务工具 | `review_nesting.py` | 回看已有排板 DXF 并尝试局部减板 |
| 业务工具 | `nest_list_workbook.py` | 按配置优化工作簿清单多尺寸矩形排板，或回放固化板型方案 |
| 业务工具 | `slab_pattern_library.py` | 管理项目级人造石图案库 |
| 业务工具 | `split_numbered_dxf_by_material.py` | 按材料拆分原位编号 DXF |
| 验证与基准 | `benchmark.py` | 运行读图/排板金标准 benchmark |
| 验证与基准 | `check_mcp_conformance.py` | 校验 full/compact/workflow/minimal 与远程 MCP 业务一致性 |
| 验证与基准 | `check_output_cases.py` | 对 `output/` 历史案例做回归检查 |
| 验证与基准 | `check_parallel.py` | 检查本机排板多进程可用性 |
| 验证与基准 | `check_llm.py` | 检查 LLM 环境配置是否可用 |
| 验证与基准 | `profile_nesting_hotspots.py` | 合成数据诊断排板与后处理热点 |
| 验证与基准 | `clean_output_artifacts.py` | 按策略清理历史产物；支持 dry-run、重复任务识别、外部备份和 SHA-256 manifest |
| 验证与基准 | `reproduce_qide_sitea_nesting.py` | 按固化板型方案复现启德医院SiteA排板DXF并校验哈希 |
| 画像与识别学习 | `activate_recognition_model.py` | 激活或回滚识别模型版本 |
| 画像与识别学习 | `backfill_validated_cases.py` | 回填历史已确认案例和哈希元数据 |
| 画像与识别学习 | `monitor_recognition_model.py` | 评估当前识别模型并报告漂移 |
| 画像与识别学习 | `prune_recognition_feedback.py` | 归档过期全局识别反馈 |
| 画像与识别学习 | `run_recognition_model_ops.py` | 运行一次完整识别学习运维周期 |
| 画像与识别学习 | `schedule_recognition_training.py` | 运行计划中的识别模型训练周期 |
| 画像与识别学习 | `train_recognition_model.py` | 训练版本化全局识别模型 |
| 发布与更新 | `backup.py` | 生成项目目录 zip 备份 |
| 发布与更新 | `backup_runtime.py` | 创建带哈希校验的 Runtime 数据快照 |
| 发布与更新 | `restore_runtime_snapshot.py` | 将已验证快照恢复到空 Runtime 根目录 |
| 发布与更新 | `build_release_manifest.py` | 构建并签名发布清单 |
| 发布与更新 | `build_protected_windows_bundle.py` | 构建 Cython 编译、加密资源、离线许可和 Codex 本地市场的 Windows x64 ZIP |
| 发布与更新 | `check_update.py` | 检查签名发布源，不执行安装 |
| 发布与更新 | `install_update.py` | 下载、校验、暂存并激活发布 |
| 发布与更新 | `rollback_update.py` | 列出或回滚已验证发布 |
| 发布与更新 | `verify_release_health.py` | 检查发布健康状态并在失败时回滚 |
| 许可 | `license_activate.py` | 激活付费订单并保存本地许可 |
| 许可 | `license_login.py` | 登录许可服务并保存本地权益 |
| 许可 | `license_status.py` | 显示本地许可状态 |
| 许可 | `offline_license_client.py` | 客户端生成设备许可请求、导入签名许可或查询状态 |
| 许可 | `issue_offline_license.py` | 签发方生成 Ed25519 密钥并离线签发设备许可（禁止进入客户端包） |
| 夹具 | `fetch_fixtures.py` | 从私有对象存储按 SHA-256 拉取 DXF 夹具 |

## 命名与验证约定

- 新脚本优先使用描述性动词：`check_*`、`run_*`、`build_*`、`verify_*`。
- 脚本应可通过 `--help` 或函数参数独立执行；需要外部连接的脚本也应有清晰失败信息。
- 涉及生产写入的脚本必须显式接收输出路径，不能默认覆盖用户目录。
- 修改脚本后至少运行 `python -X utf8 -m pytest -q tests/test_scripts_hygiene.py`
  以及受影响的单元测试。

## 工作区清理策略

`clean_output_artifacts.py` 默认保持旧的保守模式，只扫描 `output/` 并保留
各项目最新交付。需要显式整理归档、分析产物或客户文件时，使用
`--policy` 指定项目相对路径策略；策略支持 `delete`、
`backup_then_delete`、`keep` 和 `duplicate_job_roots`。

```powershell
# 只读预览；不会创建备份目录或删除文件
.\.venv\Scripts\python.exe -X utf8 scripts\clean_output_artifacts.py `
  --policy configs\workspace_cleanup_2026-12-21.json `
  --backup-root "D:\StoneBotBackup\2026-12-21"

# 核对计划后执行：先复制并逐文件校验 SHA-256，全部成功才删除源路径
.\.venv\Scripts\python.exe -X utf8 scripts\clean_output_artifacts.py `
  --policy configs\workspace_cleanup_2026-12-21.json `
  --backup-root "D:\StoneBotBackup\2026-12-21" `
  --manifest output\cleanup_apply_manifest_2026-12-21.json --apply
```

`backup_root` 必须是工作区外的空目录；非空目录、路径越界、`keep` 冲突、
符号链接或不一致哈希都会失败关闭。清单中记录动作、来源、目标、文件大小、
逐文件 SHA-256、保留路径和总回收量。`output/replay_seeds/` 等忽略锚点
不会进入 Git，但在清理后继续支撑 `_analysis/` 中的复现脚本。
