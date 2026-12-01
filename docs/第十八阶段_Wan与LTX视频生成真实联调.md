# 80era 第十八阶段：Wan / LTX 视频生成真实联调

## 前端交付

- 新增 `/video-engine` 视频模型联调中心。
- 支持本地、云端、混合执行模式。
- 模型选择：Wan 2.2 14B Q4、LTX-2.5 Fast、云端 Provider。
- 上传统一人物参考图。
- 统一动作提示词、负面提示词和基准测试 ID。
- 设置时长、分辨率、画面比例、帧率和随机种子。
- 云端 / 混合模式要求明确授权上传参考图和提示词。
- 提交真实视频生成任务、刷新任务状态、预览和下载输出。
- 展示后端返回的耗时、峰值显存、Provider 和模型。
- 当前会话内记录对比结果；正式版需后端持久化。

## 统一基准测试

- 固定机位、中景。
- 同一张人物参考图。
- 5 秒、24 FPS。
- 先以 480p 作为显存与流程验证起点。
- 动作：自然眨眼、微笑、轻微转头。
- 评价：身份一致性、脸部稳定、动作自然度、背景稳定、闪烁与伪影。
- 不同模型应尽量使用同一输入图和语义等价提示词；模型原生参数差异需记录。

## API 契约

### 提交

`POST /api/v1/videos/benchmark/submit` multipart/form-data：

- execution_mode
- model
- task_type=i2v
- reference_image
- prompt
- negative_prompt
- duration_sec
- resolution
- aspect_ratio
- fps
- seed
- cloud_upload_authorized
- benchmark_id

建议响应：

```json
{
  "task_id": "task-id",
  "status": "queued",
  "provider": "comfyui",
  "model": "wan2.2-14b-q4"
}
```

### 查询

`GET /api/v1/videos/benchmark/{task_id}`

建议完成响应：

```json
{
  "task_id": "task-id",
  "status": "completed",
  "video_url": "/media/video/result.mp4",
  "duration_sec": 5,
  "elapsed_sec": 182,
  "vram_peak_gb": 14.2,
  "provider": "comfyui",
  "model": "wan2.2-14b-q4"
}
```

## 后端实现要点

1. 建立 Wan、LTX 各自独立的 ComfyUI API workflow adapter，不能假设两个模型使用相同节点或参数。
2. 依据已安装模型和工作流版本校验能力；缺少模型时返回明确错误。
3. 任务统一进入队列，持久化 80era task_id、ComfyUI prompt_id、模型版本、参数和输入媒体 ID。
4. 对 ComfyUI 队列与 history 做状态同步，完成后回收视频文件并保存为媒体资产。
5. 使用 NVML / nvidia-smi 采集显存峰值；若无法采集，返回 null，不推测。
6. 记录生成耗时、输出帧数、实际时长、分辨率、FPS、文件大小和错误日志。
7. RTX 5060 Ti 16GB 的可运行性依赖量化、工作流、分辨率、帧数、CPU offload、显存优化和环境；不承诺特定模型一定运行成功。
8. 混合模式切换云端前必须校验用户授权，并提示可能产生费用；不得静默上传参考图。
9. 提供任务取消、重试、超时和显存不足错误分类。
10. 将基准测试记录持久化，支持相同参考图下横向比较和人工评分。

## 验收标准

- 提交后获得真实 task_id。
- 能读取排队、运行、成功或失败状态。
- 成功时能播放并下载实际生成的视频。
- 显存峰值与耗时来自后端真实采集。
- 失败时显示模型 / 节点错误原因。
- 不把前端默认参数或估算数值冒充实测数据。

## 交付边界

本版本完成前端联调界面与 API 契约。真实生成需后端实现接口、安装对应模型和工作流并完成本机测试。
