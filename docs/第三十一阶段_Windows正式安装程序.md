# 80era 第三十一阶段：Windows 正式安装程序

## 本阶段交付

- Inno Setup 6 安装定义：`installer/80era.iss`
- Windows 构建及安装包脚本：`scripts/build-installer.ps1`
- 发布文件清单与 SHA-256 校验脚本：`scripts/verify-release-package.ps1`
- 桌面宿主程序集版本更新为 0.31.0。
- 安装目标为当前用户 `%LOCALAPPDATA%\\Programs\\80era`，无需管理员权限。
- 开始菜单快捷方式，桌面快捷方式可选。
- 卸载时保留 `%LOCALAPPDATA%\\80era` 用户数据。

## 构建前提

目标构建机需要：
- Windows 10 / 11 x64。
- Node.js LTS / npm。
- .NET 8 SDK（WPF Windows Desktop workload）。
- Microsoft WebView2 Runtime（目标用户机器需要）。
- Inno Setup 6（仅在要编译 Setup.exe 时需要）。

## 构建命令

在项目根目录 PowerShell 执行：
```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\build-installer.ps1 -SelfContained
```

如果已提前构建前端及桌面发布目录：
```powershell
.\scripts\build-installer.ps1 -SkipFrontendBuild -SkipDesktopPublish
```

若没有安装 Inno Setup 6，脚本仍会输出 portable ZIP，并提示无法生成 Setup.exe。安装 Inno Setup 6 后重新运行即可。

## 产物

- `artifacts/80era-0.31.0-win-x64-portable.zip`
- `artifacts/installer/80era-Setup-0.31.0-win-x64.exe`（仅在 Inno Setup 编译成功后出现）
- `artifacts/80era-0.31.0-release-manifest.csv`

## 安装行为

- 默认 per-user 安装，不要求管理员权限。
- 安装文件放入 `%LOCALAPPDATA%\\Programs\\80era`。
- 用户数据继续放在 `%LOCALAPPDATA%\\80era`，不与程序目录混放。
- 卸载程序不会删除项目、剧本、媒体、配置或数据库。
- 安装包只包含桌面发布目录中已经存在的文件；如果没有打包 FastAPI 后端运行时，安装后不会凭空拥有后端服务。

## WebView2 说明

安装脚本会提示 WebView2 Runtime 未能确认安装。正式交付前建议加入 Microsoft 官方 Evergreen Bootstrapper 或由安装器执行受控下载，并验证数字签名；当前版本不捆绑第三方 Runtime，也不伪造其已安装状态。

## 安全与发布

- SHA-256 manifest 只能用于完整性校验，不能代替 Authenticode 数字签名。
- 对外发布前必须使用组织控制的代码签名证书签署 Setup.exe，并在干净 Windows 环境验证签名。
- 不要把 API Key、模型服务令牌写入安装包。
- 不要把用户数据放在 `{app}` 程序目录。
- 更新时保留用户数据，并验证回滚方案。

## 验收步骤

1. 在干净 Windows 10/11 x64 虚拟机安装。
2. 首次启动，验证 WebView2 页面加载。
3. 检查快捷方式及启动参数。
4. 建立测试项目，确认数据写入 `%LOCALAPPDATA%\\80era`。
5. 覆盖安装升级，确认数据仍在。
6. 卸载程序，确认用户数据仍在。
7. 重新安装后确认项目可恢复。
8. 生成 SHA-256 manifest 并验证签名。

## 当前交付边界

本次交付安装器定义和构建脚本，不代表已生成可安装的 Setup.exe。当前执行环境并非 Windows 构建机，且未验证本机 .NET / Inno Setup 工具链；需在目标 Windows 构建机运行脚本后才能产出并验收安装包。正式发布还需完成 WebView2 检测逻辑验证、后端运行时打包、代码签名和干净系统测试。
