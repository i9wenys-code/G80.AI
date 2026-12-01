# 80era 第二十五阶段：Windows 正式桌面版与打包

## 本阶段目标

将 React + Vite 工作台装入 WPF + WebView2 桌面宿主。生产模式加载本地静态资源，不依赖 Vite 开发服务器。

## 本次交付

- WebView2 宿主从 `wwwroot` 加载打包后的前端。
- 使用 `https://80era.local` 虚拟主机映射，避免直接使用 `file://`。
- 开发模式可通过用户配置选择连接 `http://127.0.0.1:5173`。
- 可选启动同目录 `runtime/backend/80era-api.exe`。
- 关闭桌面程序时尝试优雅停止其启动的后端进程。
- 增加 PowerShell 开发启动与 Windows 发布构建脚本。
- 版本号更新为 `0.25.0`。

## Windows 环境要求

- Windows 10 / 11 x64。
- Node.js LTS（构建前端时需要）。
- .NET 8 SDK（开发和构建桌面宿主时需要）。
- Microsoft Edge WebView2 Runtime（目标电脑运行桌面程序时需要）。
- 可选：已打包的 FastAPI 后端可执行文件及其依赖。

## 开发运行

在仓库根目录 PowerShell 执行：

```powershell
.\scripts\run-dev.ps1
```

该脚本启动 Vite，再运行 WPF WebView2 宿主。

## 生产构建

在仓库根目录 PowerShell 执行：

```powershell
.\scripts\build-windows.ps1
```

自包含 .NET 发布（体积较大）：

```powershell
.\scripts\build-windows.ps1 -SelfContained
```

输出：
`artifacts/80era-Windows-0.25.0-win-x64.zip`

这是可部署目录 ZIP，不是 MSI / MSIX 安装包。真正的安装向导、签名、自动升级在后续阶段完成。

## WebView2 安全与运行设计

1. 生产模式通过 `SetVirtualHostNameToFolderMapping` 映射本地 `wwwroot`，不开放任意本机文件访问。
2. 默认关闭 DevTools 和默认右键菜单。
3. 不注册任意 HostObject，不向网页暴露任意进程执行能力。
4. 本地 API 建议仅监听 `127.0.0.1`，并使用本地随机会话令牌及 Origin 校验防止网页跨站调用。
5. 后端进程仅启动已随安装包部署的固定路径可执行文件；不得从不可信配置加载任意命令。
6. 后端启动后应做健康轮询，未就绪时 UI 显示服务启动中 / 失败，而不是假设已就绪。
7. WebView2 Runtime 缺失时显示明确安装提示；正式安装器应检测并引导安装 Evergreen Runtime。
8. 日志写入 `%LOCALAPPDATA%\\80era\\logs`，不得记录 API Key、访问令牌或敏感提示词。

## 后端打包边界

当前仓库没有完整 FastAPI 后端工程，因此本阶段不会伪造或捆绑 `80era-api.exe`。桌面宿主支持可选启动该固定路径程序，但实际后端打包、数据库迁移、模型依赖和服务守护需要在后续阶段完成。

## 验收清单

- `npm run build` 成功生成 `dist`。
- WPF 项目 `dotnet restore` 和 `dotnet publish` 成功。
- 桌面程序加载本地打包 UI，而非开发服务器。
- 没有 `wwwroot` 时显示明确错误。
- DevTools 默认关闭。
- 关闭桌面程序时正确清理其启动的后端进程。
- 在干净 Windows 10 / 11 x64 环境验证 WebView2 Runtime 提示。
- API 未启动时前端如实显示离线状态。
- 发布包不包含开发密钥或用户个人配置。

## 当前交付边界

本阶段完成 WebView2 本地资源加载、桌面启动配置与构建脚本。当前交付 ZIP 是源码工程包，不是已编译的 Windows 安装程序；必须在 Windows 环境执行脚本并通过测试后才能生成可运行发布包。
