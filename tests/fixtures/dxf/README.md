# 金标准样本（抢救版）

> **存储边界**：客户 DXF 字节不进入 Git。`manifest.json` 保存文件名、
> SHA-256、字节数和期望计数；原始文件由 `scripts/fetch_fixtures.py`
> 从私有 S3/MinIO bucket 或私有挂载目录拉取并校验。

## 为什么在这里

`scripts/check_output_cases.py` 的 6 个回归 case 原本指向
`output/<时间戳>_<项目>/xxx_numbered_原位.dxf`。该目录被 `.gitignore`
的 `output/*_*/` 规则忽略，**不在版本控制内**。

2026-09-23 检查时发现 `output/` 下这些历史运行目录已不存在（只剩
`.cache/` 与 `api_jobs/`），6 个 case 的输入**全部失效**，CI 与本地都无法
再复现任何历史结论。本目录是从仍然存活的副本里抢救出来的样本。

## 当前内容

见 `manifest.json`（含 sha256、字节数、来源路径、关联画像、画像期望计数）。

| 文件 | 来源 | 可支撑的验证 |
|---|---|---|
| `CGR45final.dxf` | `output/api_jobs/.../uploads/inputs/` | 读图/编号/孔洞 + 桥切排板 |
| `countertop2.dxf` | 同上 | 无孔洞台面、层级构建关闭场景 |
| `mercury_numbered_原位.dxf` | `_archive/output_loose/` | 原位编号 DXF 直接进排板 |
| `加拿大3L.dxf` | 用户图纸目录（2026-10-16 回填入库） | 孔洞层级 96/144/96 + 案例库门禁 |
| `福州万象城1.dxf` | 用户图纸目录（2026-10-16 回填入库） | 区域/重复算量图层过滤场景（2026-10-16 回归已修：133/133，孔洞 35 见 `known_deltas`） |
| `加拿大IFC.dxf` | 用户图纸目录（2026-10-16 重新登记入库） | 编号层 767 文本 / 766 面板各匹配 1 个编号 + 案例库门禁 |
| `雪花白洗手台（小利）1.8.dxf` | 用户图纸目录（2026-10-16 经用户逐项核对后入库） | 双线绘制 + 按颜色排除磨边示意线：6 件 / 4 孔 / 6 编号 + 案例库门禁 |
| `Block D - 6F大堂地台石 廠方切石圖.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | 网格重建 52 件异形/矩形面板 |
| `东莞奥特莱斯1.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | 776 件面板、案例级 handle 排除 |
| `东莞奥特莱斯2.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | 1109 件异形水刀真实样本 |
| `福州万象城1.1.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | LINE 网格重建 8001 件 |
| `水星项目户型及排板.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | 水星原始图 1258 件 |
| `排版图 26.07.13.St. John Street Suites.ID Drawings.IFC FINAL.dxf` | 用户图纸目录（2026-11-14 按 SHA-256 找回） | IFC FINAL 754 件 |

## 仍然缺失（需要重新提供）

读图案例现在只剩 `citizen.dxf`（约 45MB）缺少源图，CI 仍显式 skip，
建议通过 `scripts/backfill_validated_cases.py --sources <目录>` 本地复核，
不把大体积原件放进 Git。

`check_output_cases.py` 中下列排板输入是“已编号原位 DXF”派生产物，不是本轮
找回的原始读图；可由原始 DXF 重新生成后再固化：

- `blockd_bridge`
- `outlets1_waterjet`
- `outlets2_waterjet`

## 私有 bucket

对象按内容寻址，默认 key 为：

```text
stonebot-fixtures/v1/sha256/<sha256>.dxf
```

CI 或本地应配置：

```text
STONEBOT_FIXTURE_BUCKET
STONEBOT_S3_ENDPOINT_URL
STONEBOT_S3_REGION
STONEBOT_S3_ACCESS_KEY_ID
STONEBOT_S3_SECRET_ACCESS_KEY
STONEBOT_FIXTURE_PREFIX       # 可选，默认取 manifest.storage.prefix
```

只验证本地已有文件：

```powershell
.\.venv\Scripts\python.exe scripts\fetch_fixtures.py --verify-only --strict
```

从 bucket 拉取并严格校验：

```powershell
.\.venv\Scripts\python.exe scripts\fetch_fixtures.py --strict
```

从私有挂载目录拉取：

```powershell
.\.venv\Scripts\python.exe scripts\fetch_fixtures.py `
  --source-dir D:\private-stonebot-fixtures --strict
```

列出需要上传到 bucket 的对象 key：

```powershell
.\.venv\Scripts\python.exe scripts\fetch_fixtures.py --list-keys
```

客户端下载会先写同目录临时文件，校验字节数和 SHA-256 后才原子替换目标；
校验失败不会覆盖已有文件。

## 使用方式

期望值集中在 `tests/fixtures/benchmark_cases.json`（不在代码里写死），由
`scripts/benchmark.py` 执行：

```bash
# 快车道（合成 + 可用的真实样本），CI 跑这个
python -X utf8 scripts/benchmark.py --json benchmark_report.json

# 本地完整回归（含 slow 的排板用例；缺样本即失败）
python -X utf8 scripts/benchmark.py --include-slow --strict

# 只跑指定用例
python -X utf8 scripts/benchmark.py --names cgr45_read,synthetic_layer_rename
```

用例覆盖：CGR45 读图金标准（203/306/203）、countertop2、mercury 原位 DXF、
以及不依赖外部文件的合成用例（嵌套多段线孔洞、图层扰动）。每个读取用例都会
跑两遍并比对结果摘要 digest，锁定确定性。
