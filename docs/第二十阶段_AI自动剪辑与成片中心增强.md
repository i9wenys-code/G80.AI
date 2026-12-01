# 80era 第二十阶段：AI 自动剪辑与成片中心增强

## 本次交付

- 时间轴素材导入改为先上传到 80era 媒体服务。
- 视频、音频、字幕素材分别使用 purpose 标记。
- 时间轴 source 保存后端返回的 media_id，不再只存本机文件名。
- 导入后自动加入对应轨道，并选中片段。
- 支持保存时间轴工程 API。
- 支持提交 FFmpeg 渲染任务。
- 支持按 task_id 刷新渲染状态。
- 渲染完成后展示真实 output_url 下载入口。
- 时间轴片段选中状态可视化。

## API 契约

### 上传素材
`POST /api/v1/media/upload` multipart/form-data：
- file
- purpose: `editor_video` / `editor_audio` / `editor_subtitle`

返回：
```json
{"media_id":"media-uuid","filename":"shot_001.mp4","duration_sec":5,"mime_type":"video/mp4"}
```

### 保存时间轴
`POST /api/v1/editor/timelines`
```json
{
  "project_name":"80era 短剧成片",
  "aspect_ratio":"9:16",
  "resolution":"1080p",
  "fps":24,
  "clips":[
    {"clip_id":"clip-1","track":"video","source":"media-uuid","start":0,"duration":5,"trimIn":0,"volume":1}
  ]
}
```

### FFmpeg 渲染
`POST /api/v1/editor/render`
- 将 source 解析为已授权的 media_id。
- 校验文件类型、时长、轨道和输出参数。
- 生成可审计的 FFmpeg filter_complex / concat 渲染计划。
- 异步返回 task_id。

### 查询渲染
`GET /api/v1/editor/render/{task_id}`
返回 `status`、`progress`、`output_url`、`error`、`logs_summary`。

## 后端 FFmpeg Worker 要求

1. 只允许从媒体库 media_id 解析输入，禁止接受任意本机路径或任意 URL。
2. 先探测媒体流：编码、分辨率、帧率、时长、音轨和声道。
3. 对视频片段执行 trim / setpts，统一画布比例、分辨率、像素格式和帧率。
4. 对音频执行 atrim / asetpts / volume / adelay，并进行混音与响度标准化。
5. 字幕轨支持 SRT / ASS，支持软字幕和烧录字幕两种交付方式。
6. 处理转场时明确输出时长变化；默认先实现硬切，避免时间轴时长计算歧义。
7. 生成任务异步执行，持久化队列状态、进度、命令摘要和脱敏错误。
8. 使用参数数组调用 FFmpeg，不拼接 shell 命令字符串；对路径和滤镜参数做严格校验。
9. 输出 MP4 建议 H.264 + AAC、yuv420p、faststart；MOV 按需选择 ProRes 等编码。
10. 渲染完成后将输出复制到媒体库，生成 media_id 和可访问 output_url。
11. 支持取消、失败重试、临时文件清理和并发资源限制。
12. 保存工程时记录时间轴版本，渲染任务绑定不可变的 timeline revision。

## 验收标准

- 导入文件后真实上传并取得 media_id。
- 刷新页面或重启后，已保存时间轴可由后端重新读取（需实现 GET 接口）。
- 渲染任务返回真实 task_id。
- 能看到排队、渲染、成功或失败状态。
- 完成后能播放和下载真实 MP4。
- 音画同步、字幕位置、画幅和时长通过人工检查。

## 当前边界

本次交付增强了前端媒体上传、时间轴保存和渲染状态查询调用；实际剪辑、混音、字幕烧录与编码仍由后端 FFmpeg Worker 实现。未连接 Worker 前不会声称已经生成成片。
