# 80era 第三十三阶段：Worker 与 ComfyUI 生产任务执行器

## 本阶段交付

- 新增独立 SQLite polling Worker：`apps/backend/app/worker.py`。
- Worker 原子领取 queued 任务，避免两个 Worker 同时领取同一条记录。
- 支持 `comfyui_workflow` 任务类型。
- 通过 ComfyUI `/prompt` 提交 API-format workflow。
- 轮询 `/history/{prompt_id}` 等待完成。
- 下载图片、GIF、视频和音频输出至 `%LOCALAPPDATA%/80era/media/{task_id}`。
- 任务状态持久化为 running / succeeded / failed。
- 新增任务详情 API：`GET /api/v1/tasks/{task_id}`。
- 任务列表返回结果产物元数据。
- 新增 Windows Worker 启动脚本。

## 启动顺序

终端 1：启动 ComfyUI（默认 `http://127.0.0.1:8188`）。

终端 2：启动 API：
```powershell
.\scripts\run-backend.ps1
```

终端 3：启动 Worker：
```powershell
.\scripts\run-worker.ps1
```

如 ComfyUI 地址不同：
```powershell
$env:80ERA_COMFYUI_URL = "http://127.0.0.1:8188"
.\scripts\run-worker.ps1
```

## 提交真实工作流任务

请求 `POST /api/v1/tasks`：
```json
{
  "task_type": "comfyui_workflow",
  "execution_mode": "local",
  "payload": {
    "workflow": {
      "...": {
        "class_type": "YOUR_NODE_CLASS",
        "inputs": {}
      }
    },
    "timeout_seconds": 1800
  }
}
```

`workflow` 必须是 ComfyUI 的 API-format JSON（不是前端 workflow 编辑器保存的普通 UI JSON）。需要在 ComfyUI 中导出 API 格式，并确保节点、模型及自定义节点已安装。

查询任务：
- `GET /api/v1/tasks`
- `GET /api/v1/tasks/{task_id}`

## 任务状态

`queued -> running -> succeeded | failed`

若 ComfyUI 不可用、workflow 无效、执行超时或没有媒体输出，任务会标记 failed 并保存错误信息。不会生成虚构产物。

## 输出路径与结果

默认媒体根目录：`%LOCALAPPDATA%\80era\media\{task_id}`

result 返回：
- provider
- prompt_id
- files：path、filename、size_bytes、type
- output_nodes

## 当前限制

- 目前只支持 ComfyUI API-format workflow，不支持 GPT Image、MiniMax 或其他云 Provider。
- Worker 是单进程轮询版本；尚未实现多 Worker 租约恢复、取消、暂停、进度 WebSocket、资源准入和幂等防重提交。
- ComfyUI 节点输出类型以常见 images / gifs / videos / audio 字段为主；自定义节点输出需适配。
- 当前 Worker 会把任务结果写入本机绝对路径，尚未建立媒体下载授权 API。
- 没有在本环境连接用户的 ComfyUI 或 GPU 实际执行工作流。

## 验收标准

1. ComfyUI 启动且 API 可访问。
2. API 和 Worker 使用同一个 `80ERA_DATA_DIR`。
3. 提交 API-format 工作流后任务从 queued 进入 running。
4. ComfyUI 完成后任务进入 succeeded。
5. result.files 中的本地文件存在且大小大于 0。
6. 无效 workflow 或服务不可用时任务进入 failed 并保留错误。
7. 重启 API 后任务和结果仍保存在 SQLite 中。
