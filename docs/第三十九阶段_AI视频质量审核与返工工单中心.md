# 80era 第三十九阶段：AI 视频质量审核与返工工单中心

## 本阶段交付

### 1. 技术媒体检测
- 使用 FFprobe 读取视频/音频容器、时长、流信息、编码、分辨率、帧率、采样率和声道。
- 使用 FFmpeg `blackdetect` 检测持续至少 0.5 秒的疑似黑场。
- 检查视频流、音频流是否存在。
- 检查视频时长和基础分辨率。
- 检查视频是否缺少音轨（仅作为提示，不代表一定是错误）。

### 2. 审核报告持久化
- `quality_reviews` SQLite 表。
- 保存项目名称、审核状态、评分、问题项、技术探测结果、限制说明。
- 提供审核历史列表和单份报告查询。

### 3. 返工工单
- 从审核问题创建 `manual_rework` 工单。
- 保存原审核 ID、问题、镜头 ID、返工建议。
- 工单状态为 `planned`，需要人工处理，不会假装自动重新生成。

### 4. 前端
- 复用现有 AI 质量审核中心。
- 显示真实返回的技术问题。
- 显示自动化能力边界与人工复核事项。
- 评分明确标记为仅技术检测评分，不代表人物一致性总分。

## API

- `POST /api/v1/quality/reviews`
- `GET /api/v1/quality/reviews?limit=20`
- `GET /api/v1/quality/reviews/{review_id}`
- `POST /api/v1/tasks/rework`
- 媒体上传：`POST /api/v1/media/upload`，支持 media_type 表单字段。

## Windows 环境配置

安装 FFmpeg，并确保 `ffmpeg.exe`、`ffprobe.exe` 位于 PATH；也可配置：

```powershell
[Environment]::SetEnvironmentVariable("FFMPEG_EXECUTABLE","C:\Tools\ffmpeg\bin\ffmpeg.exe","User")
[Environment]::SetEnvironmentVariable("FFPROBE_EXECUTABLE","C:\Tools\ffmpeg\bin\ffprobe.exe","User")
```

重启 API 服务后生效。

## 审核能力边界

本版可执行媒体容器/流信息探测和黑场检测。以下功能尚未接入专用模型：
- 人物脸部身份相似度、跨镜头变脸检测。
- 镜头语义连续性、道具/空间关系理解。
- 口型关键点与音频强制对齐。
- 字幕 OCR、错字检测和字幕时间码精确校验。
- 音频爆音、响度标准化和静音区间检测。

因此报告的 `score` 仅在选择 `technical` 时返回，并带 `score_scope=technical_checks_only`；不选择技术检测时分数为 null。`limitations` 会列出未自动执行的审核项目。不能将技术评分宣传为整片综合质量评分。

## 验收结果

- Python `py_compile` 检查通过。
- 使用本机 FFmpeg 生成 1 秒黑色视频样本，执行审核 API 函数成功。
- FFprobe 正确读取媒体流。
- FFmpeg blackdetect 检出疑似黑场。
- 报告返回 `completed_with_limitations`，包含技术评分和三项能力限制。
- 未执行 Windows 用户设备上的实机验收；前端生产构建尚未运行（依赖未安装）。
