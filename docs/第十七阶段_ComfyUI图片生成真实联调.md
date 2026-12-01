# 80era 第十七阶段：ComfyUI 图片生成真实联调

## 前端交付

- 新增 `/comfyui` 页面。
- 导入 ComfyUI API Format JSON 工作流。
- 编辑工作流 JSON 并进行 JSON 语法校验。
- 将正向 / 负向提示词、宽高、采样步数和种子写入常见节点。
- 配置 ComfyUI 地址。
- 参考图选择、上传和授权确认。
- 提交 ComfyUI 图片生成任务。
- 查询任务状态并展示后端返回的图片 URL。
- 不用静态占位图伪造生成结果。

## API 契约

### 参考图上传

`POST /api/v1/media/upload` multipart/form-data：
- file
- purpose=comfyui_reference

返回 `media_id`。后端负责将文件安全存储，并在 ComfyUI 执行时映射到 input 目录。

### 工作流提交

`POST /api/v1/images/comfyui/submit`

```json
{
  "workflow_name": "my workflow",
  "comfyui_base_url": "http://127.0.0.1:8188",
  "workflow": {},
  "prompt": "positive prompt",
  "negative_prompt": "negative prompt",
  "width": 768,
  "height": 1360,
  "steps": 24,
  "seed": -1,
  "reference_media_id": null
}
```

建议返回：

```json
{
  "task_id": "80era-task-id",
  "status": "queued",
  "prompt_id": "comfyui-prompt-id",
  "outputs": []
}
```

### 任务查询

`GET /api/v1/tasks/{task_id}`

完成时建议返回：

```json
{
  "task_id": "80era-task-id",
  "status": "completed",
  "outputs": [
    {"url": "/media/generated/output.png", "media_id": "media-output-id"}
  ]
}
```

## 后端真实联调流程

1. 接收 API Format workflow JSON，限制请求体大小并校验节点结构。
2. 通过服务端配置的 ComfyUI 地址调用 `POST /prompt`，不要信任客户端任意传入的 URL。
3. 为每次任务生成 80era task_id，并持久化 ComfyUI prompt_id。
4. 轮询或订阅 ComfyUI `/history/{prompt_id}` 与 `/queue`，映射为统一任务状态。
5. 从 ComfyUI history 的 outputs 读取 filename、subfolder、type。
6. 通过 ComfyUI `/view` 获取图片，复制到 80era 媒体存储并生成 media_id。
7. 将输出图片关联项目、角色资产、工作流版本、提示词、模型 checkpoint、seed 和任务耗时。
8. 失败时保存 ComfyUI error、节点编号和脱敏日志，支持重新提交。
9. 参考图先由后端上传到受控存储，执行前映射至 ComfyUI input；禁止接受任意本机路径。
10. ComfyUI 服务仅监听 localhost 或受控内网；后端 URL 校验应防止 SSRF。

## 重要说明

本版本交付 ComfyUI 联调前端与接口契约，不代表当前机器已经连上 ComfyUI 或已生成图片。需要后端实现上述代理接口，并在本机安装模型、配置 checkpoint 和可用工作流后，才能完成真实生成验收。

导入的 starter JSON 只是常见节点结构示例；模型名称、节点 ID、采样器及参考图节点必须按本机实际安装的 ComfyUI 工作流调整。
