# 80era 第九阶段：AI 视频生成中心

## 本次 MVP 前端范围

- 独立视频工作台 `/video`。
- 本地 / 云端 / 混合模式切换。
- 模型选项：Wan 2.2 14B Q4、LTX-2.5 Fast、ComfyUI 自定义工作流、云端 Provider（后端配置）。
- 任务类型：T2V 文生视频、I2V 图生视频、首尾帧控制。
- 上传首帧 / 参考图，首尾帧模式另需尾帧。
- 提示词、负面提示词。
- 时长、分辨率、比例、帧率设置。
- 云端或混合模式明确授权。
- 调用预期 API `POST /api/v1/videos/generate`。
- 显示任务 ID、状态及后端返回的视频 URL。
- API 未接通时明确提示，不生成虚假视频。

## API 契约建议

采用 `multipart/form-data`，字段：

- `execution_mode`
- `model`
- `task_type`
- `prompt`
- `negative_prompt`
- `aspect_ratio`
- `duration_sec`
- `resolution`
- `fps`
- `cloud_upload_authorized`
- `reference_image`（可选）
- `last_frame_image`（可选）

响应建议：

```json
{
  "task_id": "task_xxx",
  "status": "queued",
  "provider": "comfyui",
  "video_url": null
}
```

实际 API 路径、字段、上传方式必须与后端 OpenAPI 一致。若现有 `api()` 包装器默认强制 JSON Content-Type，需调整为对 FormData 不设置 Content-Type，让浏览器生成 multipart boundary。

## 后端工程任务

1. 统一视频任务表和状态机：queued、running、succeeded、failed、cancelled。
2. ComfyUI Provider：提交 workflow、映射节点参数、获取 prompt_id、查询 history。
3. Wan / LTX 工作流模板及模型文件检查。
4. 云端 Provider 插件化，密钥只存后端。
5. 文件上传、校验、大小限制、临时文件清理。
6. 任务状态查询、取消、重试和超时处理。
7. 生成视频存入项目媒体目录，结果关联 episode_id / shot_id / asset_id。
8. 显存预检、队列并发限制、失败日志和资源释放。
9. 本地/云端数据边界、上传授权记录和素材授权信息。
10. 生成结果自动回写分镜，并进入后期剪辑素材池。

## 硬件与模型说明

界面提供模型选择不代表模型已经安装或可在目标机器稳定运行。RTX 5060 Ti 16GB 上应先对具体 ComfyUI 工作流、量化版本、分辨率、帧数和显存峰值做实机验证；不要在 UI 中承诺固定性能。
