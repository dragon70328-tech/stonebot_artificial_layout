# _analysis 工作区说明

`_analysis/` 是历史工作日志、一次性诊断脚本和实验证据区，不是生产运行时目录，
也不是稳定的公开 CLI。生产代码只在 `src/`、`main.py` 和 `scripts/` 中。

## 目录约定

| 内容 | 约定 |
|---|---|
| `worklog_YYYY-MM-DD.md` | 按日期记录问题、结论、验证数据和下一步；必须保留 |
| 根目录 `*.py` | 历史一次性诊断/实验脚本；可能写死本机路径或依赖本地缓存，不作为生产接口 |
| `bisect_2026-10-16/` | 某次读图回归的二分排查证据和最小复现脚本 |
| `rea_youshi/` | REA 反编译分析结论、探针脚本；`targets/`、`tools/`、`proj/`、`decompiled/` 等原始反编译数据不入库 |
| `*.dxf` / `*.json` / `*.xlsx` / `*.pkl` / `*.png` / `*.svg` / `*.prof` | 实验产物，默认只留本地，不提交 Git |

## 当前体积与清理原则

2026-12-21 的均衡清理已将 `_analysis/` 收敛到约 5 MB：保留 Git 跟踪的脚本、
工作日志和结论文档，以及 `rea_youshi/FINDINGS.md` 与小型 `ident_*` / `members_*`
摘要 JSON。`rea_youshi` 的二进制、反编译树和 strings dump 约 112 MB 已删除，
可由安装的厂商软件和 `dump_evidence.ps1` 重建。

`_archive/analysis_outputs/fremont_texture_3400x1400_trial/` 原有约 1.15 GB、
907 个文件（708 张逐件纹理、194 张整板预览、3 份纹理 DXF、manifest 和日志）。
清理后本地只保留 `texture_manifest.json` 与 `plot.log`；3 份纹理 DXF 已移至
工作区外备份，PNG 可依据源图案、排板输入和 manifest 重新生成。

本次客户派生实验产物的备份位于：

```text
C:\Users\drago\stonebot_artificial_layout_backup\2026-12-21
```

备份根目录的 `cleanup_manifest.json` 记录每个备份路径、文件清单、字节数和
SHA-256。`output/replay_seeds/` 保留东莞奥特莱斯1与 Fremont 纹理试跑所需的
小型复现锚点；它们属于本地运行数据，不进入 Git。

## Git 跟踪边界

2026-12-15 起，`_analysis/` 在 Git 中只跟踪：

- `worklog_*.md`、`README.md` 与结论文档；
- `*.py` 实验/诊断脚本；
- 少量调查辅助脚本（`.ps1` / `.cmd`）。

PKL、PNG、XLSX、DXF、SVG、批量 JSON 结果等生成型文件不进入 Git；本次清理
只保留明确引用的复现锚点，其余客户派生输出已备份到工作区外。如果某份证据确实
需要长期版本化，应先把结论提炼成 Markdown 或经过筛选的小型 JSON，再显式加入 Git。

清理时遵循：

1. **先保留 worklog 和结论文档**，再考虑脚本和产物；
2. **生成型产物不进入 Git**，需要复现时用脚本重新生成；
3. **不因目录整洁而静默删除实验数据**；大目录清理应使用明确路径并先确认其已被忽略、
   且没有被活跃脚本引用；
4. **新增实验脚本**优先写成参数化 CLI，并在对应 worklog 中记录运行命令和输入 SHA-256；
5. **可复用的确定性逻辑**不要长期停留在 `_analysis/`，应下沉到 `src/` 并补测试。

## 与生产脚本的区别

`scripts/` 的入口、依赖关系和稳定路径见 `scripts/README.md`。`_analysis/` 中的脚本
可能引用个人桌面路径、历史 `output/` 目录或本地 `.pkl` 缓存；它们是调查证据，
不能直接作为自动化或客户交付入口。
