# StoneBot Windows x64 受保护离线交付

> 状态：构建、安装、许可和便携启动器已实现；正式发布需在 Windows 构建机
> 准备固定 Python 3.10.11 x64 嵌入式运行时与 MSVC Build Tools。

## 交付物

构建输出：

```text
dist/StoneBot-<version>-windows-x64-offline.zip
```

包内包含：

- `payload/app/src/*.pyd`：Cython 编译的第一方模块，不含第一方 `.py/.pyc`；
- `payload/assets.pak`：AES-256-GCM 加密的规则、画像和配置资源；
- `payload/runtime/python/`：固定 Python 运行时和锁定第三方依赖；
- `payload/license-public-key.txt`：只用于验证离线许可的 Ed25519 公钥；
- `marketplace/`：Codex 本地插件市场；
- 安装、卸载、验证与离线激活脚本；
- 带逐文件 SHA-256 的 `release.json`。

## 构建

只在受控 Windows 构建机执行，安装 `requirements-build.txt` 后运行：

```powershell
python -X utf8 scripts\build_protected_windows_bundle.py `
  --version 0.5.0 `
  --python-runtime "C:\stonebot-build\python-3.10.11-embed-amd64" `
  --license-public-key-file "C:\stonebot-keys\license-public-key.txt" `
  --output-dir dist
```

`--python-runtime` 必须包含 `python.exe` 和 `Lib\site-packages` 中的锁定依赖。
生产构建省略 `--precompiled-app`，构建器会调用 Cython；任何模块编译失败都会
阻断发布，绝不回退为可读 Python。`--precompiled-app` 仅用于打包结构测试。

签发许可私钥不得放在仓库、构建机发布目录或客户端包中。建议使用独立密钥：
发布完整性密钥与离线许可签发密钥分开管理。

## 目标电脑安装

前提：Windows 10/11 x64、已安装并登录 Codex，不需要管理员权限或 Python。

1. 解压离线包。
2. 运行 `install.ps1`。安装器校验全部文件后原子展开到
   `%LOCALAPPDATA%\StoneBot\versions\<version>`，保留 `data\`，再调用：
   - `codex plugin marketplace add "%LOCALAPPDATA%\StoneBot\marketplace"`
   - `codex plugin add stonebot-artificial-stone-layout@stonebot-offline`
3. 重开 Codex。未激活许可时只允许查看状态和导入许可。

## 离线设备许可

在目标电脑生成请求：

```powershell
%LOCALAPPDATA%\StoneBot\bin\stonebot-activate.cmd request `
  --name "Office-PC" --output "D:\transfer\stonebot-request.json"
```

把请求文件交回签发方，在持有私钥的电脑签发：

```powershell
python -X utf8 scripts\issue_offline_license.py issue `
  --request D:\transfer\stonebot-request.json `
  --private-key C:\stonebot-keys\license-private-key.txt `
  --key-id prod-2026-01 `
  --output D:\transfer\stonebot-license.json
```

把许可文件送回目标电脑并导入：

```powershell
%LOCALAPPDATA%\StoneBot\bin\stonebot-activate.cmd import `
  --public-key-file "%LOCALAPPDATA%\StoneBot\versions\0.5.0\license-public-key.txt" `
  --license D:\transfer\stonebot-license.json
```

也可以在已注册的 Codex 工具中调用 `stonebot_import_license`。许可默认永久，
签发时可显式给出 `--plan subscription --expires-at <ISO8601>`。设备秘密由
Windows DPAPI CurrentUser 保护，并与机器指纹共同派生安装 ID；将许可或数据
复制到另一安装会失败关闭。

## 升级、卸载与验证

- 运行新版本安装包并行安装，`current.json` 切换活动版本；失败恢复旧指针。
- `data\` 中的任务、画像覆盖、客户文件和许可不被升级覆盖。
- `uninstall.ps1` 默认只移除程序和 Codex 注册；只有 `-PurgeData` 才删除数据。
- `verify.ps1` 检查嵌入式 Python、加密资源、编译模块以及源码泄漏。
- 开发工作区直接运行 `python -m src.mcp_server` 或现有测试时不启用许可门。

## 验收边界

正式发布前必须在没有系统 Python 的干净 Windows x64 环境完成：

1. 导入离线许可后，通过 Codex 对新 DXF 完成画像提议/确认登记、审图、排板和
   两张 DXF 交付，并分别验证“不随附材料统计”和“用户明确选择随附材料统计”
   两条交付路径；同时验证绘图前编码询问门，以及默认原位图仅含识别几何和原始
   编码、附加标注须显式选择。
2. 断网状态下完成上述全套本地流程。
3. 将程序与数据复制到第二安装后被设备许可阻止。
4. 篡改 `.pyd`、`assets.pak` 或许可文件时失败关闭。
5. 升级保留数据与许可；卸载默认保留数据。

纯离线客户端不能被证明“绝对不可破解”。本方案通过原生编译、加密资源、
完整性清单、DPAPI 设备身份和签名许可提高逆向与复制成本；需要更强控制时应
把核心迁到受控服务端。
