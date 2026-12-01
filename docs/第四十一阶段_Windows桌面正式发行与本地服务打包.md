# 80era 第四十一阶段：Windows 桌面正式发行与本地服务打包

## 目标

将 React/WebView2 桌面 UI、FastAPI 本地 API 和任务 Worker 统一打包，避免用户必须分别手动启动开发服务器和 Python 命令。

## 本阶段实现

1. 新增 `apps/backend/run_api.py`：本地 API 发行入口，日志写入 `%LOCALAPPDATA%\\80era\\logs\\backend.log`。
2. 新增 `apps/backend/run_worker.py`：Worker 发行入口，日志写入 `%LOCALAPPDATA%\\80era\\logs\\worker.log`。
3. 新增 `scripts/build-backend-windows.ps1`：使用 PyInstaller 分别构建 API 与 Worker 目录。
4. 将 API 和 Worker 复制到 WebView2 宿主的 `runtime/backend` 目录。
5. 桌面宿主启动时先检查本地 API 健康状态；未运行时启动内置 API 并等待健康检查通过。
6. API 就绪后启动内置 Worker。
7. 关闭桌面应用时，停止本次由宿主启动的 Worker 和 API 进程。
8. 安装包与便携 ZIP 版本统一为 `0.41.0`。
9. 发布验证脚本检查 EXE、前端资源、API 和 Worker 文件，并生成 SHA-256 清单。

## Windows 构建要求

- Windows 10/11 x64。
- Node.js LTS + npm。
- .NET 8 SDK。
- Python 3.11（构建本地 API/Worker 时通过 `py -3.11` 调用）。
- Inno Setup 6（仅生成 Setup.exe 时需要）。
- WebView2 Evergreen Runtime（目标设备需安装；如用户系统已有 Edge WebView2 通常无需重复安装）。

## 构建命令

在项目根目录 PowerShell 执行：

```powershell
# 先检查构建环境
.\\scripts\\check-windows-prerequisites.ps1

# 构建前端、API、Worker、WebView2 Host 和安装包
.\\scripts\\build-installer.ps1 -Configuration Release -Runtime win-x64

# 推荐：自包含 .NET 桌面运行时，安装包体积会更大
.\\scripts\\build-installer.ps1 -Configuration Release -Runtime win-x64 -SelfContained

# 检查发布目录并生成 SHA-256 文件清单
.\\scripts\\verify-release-package.ps1
```

如果没有 Inno Setup 6，构建脚本仍会生成便携 ZIP，并提示安装 Inno Setup 后再次构建 Setup.exe。

## 发行目录结构

```text
artifacts/
  windows/
    80era.exe
    wwwroot/
      index.html
      assets/
    runtime/
      backend/
        80era-api.exe
        *.dll
        worker/
          80era-worker.exe
          *.dll
  installer/
    80era-Setup-0.41.0-win-x64.exe
  80era-0.41.0-win-x64-portable.zip
  80era-0.41.0-release-manifest.csv
```

## 运行行为

- 桌面 UI 使用 WebView2 虚拟主机 `https://80era.local` 加载本地静态资源。
- API 绑定 `127.0.0.1:8000`，不应暴露到局域网。
- 桌面宿主等待 `/api/v1/health` 成功后再加载 UI。
- Worker 通过本地数据库轮询任务队列；ComfyUI 仍需由用户安装并启动，地址由 `80ERA_COMFYUI_URL` 配置。
- FFmpeg、模型权重和 ComfyUI 不包含在桌面安装包中，避免安装包膨胀；它们由本地 AI 环境中心检查与配置。
- 用户项目、数据库、媒体与日志存放在 `%LOCALAPPDATA%\\80era`，卸载程序不删除用户数据。

## 安全与限制

- API 仅监听回环地址 `127.0.0.1`。
- 本阶段未开放任意本机文件系统 HostObject。
- 云端 Provider 仍按各自连接配置与授权规则工作。
- SHA-256 清单用于完整性核对，不等于代码签名；正式公开分发仍建议使用组织代码签名证书签署安装包。
- PyInstaller、.NET、WebView2 在目标 Windows 机器上的兼容性必须通过实际构建与安装验收。

## 验收状态

本次代码交付已完成脚本与宿主改造；当前运行环境不是 Windows，未执行 Windows PyInstaller、dotnet publish、Inno Setup 编译或实际安装验收。因此本阶段提供的是可在 Windows 构建的发行工程，不宣称已经产出经过实机验证的 Setup.exe。
