# Secure Local Updates

日期：2026-11-16

## 目标

为本地 StoneBot Runtime 建立可验证、可回滚的发布链：

- Ed25519 签名的发布清单；
- 发布物 SHA-256 和文件清单校验；
- 下载到临时目录；
- 安全解压到版本目录；
- 自检后原子切换；
- 保留上一版本并支持回滚；
- 正式安装器继续使用 Windows Authenticode 代码签名。

## 发布目录

```text
%LOCALAPPDATA%\StoneBot\
  versions/
    1.4.1/
    1.4.2/
  updates/
    downloads/
    staging/
    manifests/
  current.json
```

`current.json` 只指向已经验证并激活的版本，不参与业务计算。新版指针记录
`active`、`previous`、`history` 和单调递增的 `generation`。

## 发布清单

`src/release_manifest.py` 定义：

- 产品、渠道、版本和发布时间；
- 最低兼容版本和最低数据版本；
- 发布包文件名、大小和 SHA-256；
- 发布包解压后的完整文件清单；
- 签名算法、密钥 ID 和签名。

签名覆盖除 `signature` 外的规范化 JSON。修改版本号、文件哈希、最低数据版本或任何文件条目都会使签名失效。

私钥只保存在发布环境中，不进入安装包、Runtime 或 GitHub。Runtime 只保存可信 Ed25519 公钥。

## 更新器

`src/update_manager.py` 提供：

- 版本比较和候选更新判断；
- HTTPS 下载并校验发布包大小和 SHA-256；
- ZIP 路径穿越、绝对路径、符号链接、重复文件和文件数限制；
- 解压后逐文件哈希校验；
- 可选的无副作用自检回调；
- 安装 CLI 会运行新版本内置的 `src.release_selftest`；
- 解压到临时 staging 后原子重命名到 `versions/<version>`；
- 为每个版本保存签名清单到 `updates/manifests/<version>.json`；
- 原子写入 `current.json`；
- 记录已激活版本历史，回滚到上一版或任意已保存版本；
- 回滚前重新验证可信公钥、签名清单和该版本全部文件；
- 校验失败时保持当前版本不变。

更新器不执行发布清单中的任意命令。自检只能由 Runtime 内部可信代码提供。

发布包必须包含 `src/release_selftest.py`。自检在 staging 目录中以子进程运行，
检查合成 DXF 读图、编号确认、排板、`NestingRevision`、后处理、排板 DXF 写出
和回读。自检失败时不进入 `versions/<version>`，更不会切换 `current.json`。

## 命令

生成签名清单：

```powershell
python -X utf8 scripts\build_release_manifest.py `
  --release-dir .\dist\StoneBot-1.4.2 `
  --artifact .\dist\StoneBot-1.4.2.zip `
  --version 1.4.2 `
  --key-id stable-2026 `
  --private-key-file .\release-private-key.txt `
  --output .\dist\release.json
```

检查更新：

```powershell
python -X utf8 scripts\check_update.py `
  --manifest-url https://updates.example.com/stable/release.json `
  --public-key-file .\release-public-key.txt `
  --current-version 1.4.1
```

下载、校验、staging 并切换：

```powershell
python -X utf8 scripts\install_update.py `
  --manifest-url https://updates.example.com/stable/release.json `
  --public-key-file .\release-public-key.txt `
  --backup-dir "D:\StoneBotBackups"
```

除非显式传入 `--allow-no-data-backup`，安装器要求用户选择备份目录。备份发生在
staging 自检通过之后、版本激活之前；备份失败则不激活更新。

数据快照和 `current.json` 切换期间，安装器必须持有 Runtime 单实例锁。若服务仍在
运行，安装器返回退出码 `2`，不会激活新版本。可用 `--wait-lock-seconds` 等待服务
正常停止。

备份使用 SQLite 在线备份 API，并生成逐文件 SHA-256 清单：

```powershell
python -X utf8 scripts\backup_runtime.py `
  --root "$env:LOCALAPPDATA\StoneBot" `
  --destination "D:\StoneBotBackups" `
  --label manual
```

恢复只能写入新的空 Runtime 根目录，不允许原地覆盖正在使用的数据：

```powershell
python -X utf8 scripts\restore_runtime_snapshot.py `
  --snapshot "D:\StoneBotBackups\20261124T120000000000Z_manual" `
  --target-root "D:\StoneBotRecovered"
```

列出当前版本、历史版本和可回退版本：

```powershell
python -X utf8 scripts\rollback_update.py `
  --root "$env:LOCALAPPDATA\StoneBot" `
  --public-key-file .\release-public-key.txt `
  --list
```

回退到上一版本：

```powershell
python -X utf8 scripts\rollback_update.py `
  --root "$env:LOCALAPPDATA\StoneBot" `
  --public-key-file .\release-public-key.txt
```

回退到指定历史版本：

```powershell
python -X utf8 scripts\rollback_update.py `
  --root "$env:LOCALAPPDATA\StoneBot" `
  --public-key-file .\release-public-key.txt `
  --version 1.4.1
```

回退只切换程序版本指针，不回退 `data/`、数据库、任务 revision 或客户输出。
业务数据必须使用各自的快照、revision 和备份恢复。

新版本启动后，启动器应调用：

```powershell
python -X utf8 scripts\verify_release_health.py `
  --root "$env:LOCALAPPDATA\StoneBot" `
  --health-url http://127.0.0.1:8000/health `
  --public-key-file .\release-public-key.txt `
  --auto-rollback
```

退出码：

- `0`：健康且运行版本与 `current.json` 一致；
- `1`：健康失败，未执行回退；
- `2`：健康失败且已切换回上一版，启动器必须重启 Runtime。

激活时会写入 `updates/pending_health.json`。健康检查成功后才清除该标记；
自动或手动回退也会清除它。启动器应在标记存在时拒绝恢复业务任务。

## 尚未完成

- Windows Authenticode 证书申请和签名流水线；
- 模拟更新服务或 CDN；
- 桌面端“发现更新/一键更新”界面；
- 独立 updater helper 替换正在运行的主程序；
- 数据迁移脚本和兼容版本策略；
- 稳定版、Beta 和离线更新包发布流程；
- 公钥轮换和吊销清单。
