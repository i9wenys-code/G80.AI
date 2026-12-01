# 80era 第三十四阶段：多模型统一调度与云端 Provider 中心

## 本阶段交付

- 新增模型注册表 `model_registry`，首次启动时登记 ComfyUI、Wan 2.2 Q4、LTX Fast、GPT Image、MiniMax 视频模型条目。
- 新增 `GET /api/v1/models`，支持按 modality 和 execution_mode 过滤。
- 新增 `GET /api/v1/providers/status`，只检查本机环境变量是否配置，不返回密钥。
- 新增 `GET /api/v1/models/{model_id}`。
- 新增 `POST /api/v1/models/{model_id}/workflow`，保存本地 ComfyUI API-format workflow 模板。
- 新增 `POST /api/v1/models/route`，检查模型执行模式、工作流和 Provider 凭据配置。
- 任务创建支持 `model_id`、`provider_id`、`confirm_cloud_cost`。
- 前端新增 `/model-orchestration` 模型注册与路由页面。

## Windows 配置

OpenAI / GPT Image 相关 API 凭据只通过 Windows 环境变量配置：
```powershell
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY","你的密钥","User")
```

MiniMax 凭据：
```powershell
[Environment]::SetEnvironmentVariable("MINIMAX_API_KEY","你的密钥","User")
```

设置后重新启动后端进程。不要将密钥写入前端、JSON 工作流、SQLite、日志或提交到 Git。

## ComfyUI 本地模型配置

1. 启动 ComfyUI。
2. 在 ComfyUI 中加载 Wan 2.2 或 LTX 对应工作流。
3. 导出 API-format JSON（不是普通 UI workflow JSON）。
4. 打开 80era「多模型统一调度」页面。
5. 选择 `wan22-local` 或 `ltx-fast-local`，粘贴 API JSON 并保存。
6. 使用 `POST /api/v1/models/route` 检查状态。
7. 创建 `comfyui_workflow` 任务并传入 model_id；若不传 payload.workflow，后端会读取已保存模板。
8. 启动 API、ComfyUI 和 Worker，查询任务详情与媒体结果。

## 路由状态说明

- `ready_for_local_worker`：本地模型配置满足进入 Worker 的基础条件。
- `blocked_workflow_missing`：尚未保存 ComfyUI API workflow。
- `blocked_provider_unconfigured`：云端凭据环境变量未配置。
- `blocked_adapter_not_implemented`：云端适配器未实现，不会发起计费请求。

## 当前云端适配边界

GPT Image 和 MiniMax 视频模型条目目前属于模型目录与路由占位。第三方图像/视频 API 的请求格式、模型可用性、账号权限、计费单位和结果下载协议可能不同。本阶段不会假装已完成云端生成，也不会对云端模型发起请求。后续需按官方当前 API 文档分别实现 adapter、费用预估、授权确认、任务轮询和媒体回收。

## 当前限制

- ComfyUI Worker 当前支持 `comfyui_workflow` 任务类型。
- Wan / LTX 需要用户本机已安装相应模型、节点、VAE、文本编码器和工作流。
- 模型目录中的条目不代表模型文件已安装。
- Provider 环境变量存在不代表 API Key 有效或远端服务可用。
- 尚未实现自动显存准入、任务取消/暂停、WebSocket 进度和多 Worker 租约。
- 没有在本次执行环境访问用户 Windows GPU 或实际 ComfyUI 服务。

## 验收标准

1. 首次启动数据库后 `/api/v1/models` 返回模型目录。
2. Provider 状态不回显任何密钥。
3. 无 workflow 的本地视频模型路由返回 `blocked_workflow_missing`。
4. 保存 API-format workflow 后路由返回 `ready_for_local_worker`。
5. 提交任务后 Worker 能按任务 payload 调用 ComfyUI。
6. 选择云端模型时明确返回 adapter 未实现，不产生第三方计费请求。
7. 本地任务生成的媒体文件存在且大小大于 0。
