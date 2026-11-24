# 代码、数据与任务回退边界

## 1. Git 能回退什么

Git 可以把**代码、配置、文档和提交历史**恢复到任意已提交版本：

```text
Code@commit + config@commit + manifest@commit
```

但 Git 不保存：

- 客户上传的 DXF 原件；
- `output/` 中的运行产物；
- 对象存储中的任务工件；
- SQLite/PostgreSQL 中的任务、租户、会话与许可状态；
- 外部 bucket、邮件、短信和支付渠道的真实状态。

因此“代码能回到某个提交”不等于“整个系统能回到那个时间点”。

## 2. 当前已支持的回退

- `ConfirmedDrawing`：编号确认后的不可变图纸快照。
- `CorrectionRevision`：图纸修正版本链。
- `NestingRevision`：排板请求、算法版本、布局、验证结果和统计的不可变版本。
- `rollback_nesting`：切换当前生效的排板 revision，不覆盖旧版本。
- Runtime 更新版本链：`current.json` 保存 `active/previous/history`。
- `rollback_update.py` 可回退到上一版或指定历史版本。
- 更新回滚会重新验证签名清单和目标版本全部文件；校验失败不切换。
- 本地数据版本写入 `data/version.json`，缺失的旧目录按版本 1 处理。
- `backup_runtime.py` 创建带逐文件 SHA-256 清单的数据快照。
- SQLite 使用在线备份 API，不直接复制活跃数据库文件。
- `restore_runtime_snapshot.py` 只恢复到新的空 Runtime 根目录。
- 已确认图纸摘要变化后，旧排板 revision 会被拒绝回滚，避免跨图纸误用。
- 内容寻址的 artifact 保留摘要，同一内容幂等，不同版本不覆盖。
- 识别模型支持版本目录、备份和回滚。

这些能力支持**任务内按版本回退**，不是按任意墙钟时间恢复整个服务。

## 3. 任意时间恢复需要什么

要做到“回到某天某时”，必须形成一个可验证的系统快照：

1. Git commit SHA；
2. Python、Shapely、ezdxf、算法版本；
3. 图纸画像和项目配置摘要；
4. 数据库一致性备份；
5. bucket 版本 ID 或不可变对象清单；
6. 文件锁、任务队列和当前 worker 状态；
7. 密钥和许可证状态的安全备份；
8. 恢复演练记录。

当前安装更新时，除非显式跳过，必须在 staging 自检后、版本激活前创建数据快照。
快照失败则更新不会激活。备份期间如果业务进程仍在写入，非 SQLite 文件只能保证
复制时刻一致；生产升级应停止 API 和 worker 后执行。

建议使用：

- 对象存储开启版本控制或 Object Lock；
- 全部工件按 SHA-256 内容寻址；
- 数据库每日全量备份加持续增量归档；
- 每次发布记录代码、依赖、画像和配置摘要；
- 恢复环境与生产环境网络隔离；
- 每月至少执行一次恢复演练。

## 4. 私有夹具的恢复

客户 DXF 不进入 Git。恢复某个代码版本时：

1. checkout 对应 Git commit；
2. 读取该 commit 中的 `tests/fixtures/dxf/manifest.json`；
3. 运行 `scripts/fetch_fixtures.py --strict`；
4. 脚本按 manifest 的 SHA-256 从私有 bucket 拉取；
5. 字节数或哈希不一致时停止，不覆盖已存在的正确文件。

只要 bucket 保留对应的不可变对象，就能恢复该版本所需的测试输入；如果 bucket
删除对象且没有版本控制，即使 Git 能回到旧提交，也无法恢复客户数据。

## 5. 尚未执行的 Git 历史清理

从当前 Git 树移除客户 DXF 只能阻止后续提交继续携带这些文件。已经存在的提交
仍可能包含客户数据；远程仓库、旧克隆和缓存也可能保留对象。

要彻底清除历史，需要在所有相关分支和 tag 上重写 Git 历史，并协调强制更新远程
仓库、删除旧克隆和撤销可能泄露的凭据。该操作会改变所有后续 commit hash，
必须单独确认并提前备份，不能与普通功能提交一起执行。
