# 80era 短剧工作台

Windows 本地优先的短剧 / 漫剧 / AI 视频生产工作台。React + TypeScript 前端（Vite），FastAPI 后端，
WPF + WebView2 桌面壳，图片 / 视频 / 配音由本地 ComfyUI 或云端模型执行。

本仓库只包含**源码**。运行时产生的数据库、媒体、模型与打包产物都不在仓库里（见 `.gitignore`）。

## 目录

```
apps/backend/     FastAPI 服务 + Worker（app/ 下文按能力分模块）
apps/web/         React + TypeScript 前端
apps/desktop/     WPF + WebView2 桌面壳（含系统 .NET 启动器）
scripts/          构建、打包、诊断脚本（PowerShell / Python）
docs/             分阶段开发说明
installer/        Inno Setup 打包脚本
```

ComfyUI 工作流不在本仓库里：`scripts/make_workflows.py` 能生成它们（默认写到
ComfyUI 的 `user/default/workflows`），生成后在工作台「模型中心 → 管理工作流」里导入并绑定。

## 环境

- Windows 10 / 11
- Python 3.13（后端打包依赖 `*.cp313-win_amd64.pyd`，其它版本打出来的包会崩）
- Node.js LTS
- .NET 8 SDK（桌面壳）
- ComfyUI（本地出图 / 出片时可选）

## 跑起来（开发）

```powershell
# 后端
cd apps/backend
pip install -r requirements.txt
python run_api.py            # http://127.0.0.1:8000

# 前端
cd apps/web
npm install
Copy-Item .env.example .env
npm run dev                  # http://127.0.0.1:5173
```

外部工具和本地 Python 解释器的路径都在环境变量里（见 `apps/backend/.env.example`）。
代码里的默认值是作者机器上的路径，换机器必须改，否则口型 / 对白 / 视觉复核这些
依赖本地模型的环节会报「缺少本机 Python 或权重」。

桌面壳（需要 .NET 8）：

```powershell
cd apps/desktop/80era.Desktop
dotnet run
```

## 数据放在哪

后端默认把数据写到可执行文件旁边的 `data\`；开发时可用 `80ERA_DATA_DIR` 指到别处。
数据库是 SQLite（`data\database\80era.db`），媒体在 `data\` 下按项目分目录。
**这些目录不属于源码，也不会进仓库。**

## 图片资产中心

图片不是文件，是资产：每张图有一条档案（所属资产 / 角色 / 分集 / 场景 / 镜头、模型、提示词、参考图、
版本、审核状态、是否锁定），审核通过才能锁成正式资产，同一资产只有一张「当前图」，也就是封面和
下一轮生成的参考图。换图用回滚，旧版不删。八类覆盖与缺图清单在「生产 → 图片资产中心」。
细节见 `docs/第五十阶段_图片资产中心.md`。

## 说明

模型调用、任务执行都要求真实配置（密钥走系统凭据库，不写进文件）。界面不会伪造「连接成功」
或「任务成功」——没配好就在界面上如实显示未连接。

## 许可

AGPL-3.0，见 `LICENSE`。如果你把它作为网络服务对外提供，需要同样开放修改后的源码。
