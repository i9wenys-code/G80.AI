# 80era 第三十八阶段：FFmpeg 自动剪辑与成片渲染中心

## 本阶段交付

1. 扩展媒体上传：支持图片、视频、音频、字幕文件。
2. 视频最大上传 1GB；其他媒体最大 200MB。
3. 上传文件以随机媒体 ID 保存到 80era 数据目录，并写入 SQLite 媒体索引。
4. 新增时间轴工程保存与列表接口。
5. 新增 FFmpeg 渲染任务 API，提交到本地 Worker 队列。
6. Worker 新增 `ffmpeg_render` 任务执行器。
7. 渲染输出 MP4，支持 9:16 / 16:9 / 1:1、720p / 1080p / 1440p、24/25/30 FPS。
8. 视频轨道按时间轴起始时间叠加；音频轨道按起始时间延迟、音量调整并混音。
9. 字幕轨道中的文本片段会生成 SRT 并尝试烧录到画面。
10. 成片通过 `/media/renders/<task_id>.mp4` 提供下载。

## API

- `POST /api/v1/media/upload`：上传图片/视频/音频/字幕文件。
- `GET /api/v1/media/{media_id}`：媒体元数据。
- `POST /api/v1/editor/timelines`：保存时间轴工程。
- `GET /api/v1/editor/timelines`：查询保存的时间轴。
- `POST /api/v1/editor/render`：提交 FFmpeg 渲染任务。
- `GET /api/v1/editor/render/{task_id}`：查询渲染任务和输出 URL。

## Windows 配置

安装 FFmpeg，并确保 `ffmpeg.exe` 在 PATH 中。也可设置：

```powershell
[Environment]::SetEnvironmentVariable("FFMPEG_EXECUTABLE","C:\Tools\ffmpeg\bin\ffmpeg.exe","User")
```

重新打开 PowerShell，再分别启动 API 和 Worker：

```powershell
.\scripts\run-backend.ps1
.\scripts\run-worker.ps1
```

建议先用 2 个短视频、1 条 WAV、1 条字幕进行 5-10 秒测试。确认任务 `succeeded` 后再渲染整集。

## 时间轴素材要求

- 视频/音频片段的 `source` 必须是 80era 上传接口返回的 `media_id`。
- 字幕片段的 `source` 是字幕文本，不是媒体 ID。
- `start`、`duration`、`trimIn` 使用秒。
- 音频 `volume` 为线性增益，建议 0 到 1。
- 当前渲染不保留源视频自带音轨；对白/音乐应作为独立音频轨道导入。
- 当前音频混音、视频叠加、字幕烧录由 FFmpeg Worker 执行。

## 当前限制

- 只输出 MP4/H.264 + AAC（有音频时）。
- MOV 选项目前由现有 UI 保留，但本版后端统一输出 MP4；后续需补充 MOV 编码封装适配。
- 不包含高级转场、关键帧动画、变速曲线、降噪、自动调色、响度标准化和多机位同步。
- 字幕烧录依赖 FFmpeg 编译时包含 subtitles/libass 支持；缺少该能力会明确报错。
- 本版本完成代码和 Python 语法检查，尚未在用户 Windows 设备上验证 FFmpeg 安装、GPU/CPU 编码及真实媒体组合。

## 验收步骤

1. 上传 MP4，确认返回 `media_id`。
2. 上传 WAV/MP3，确认返回 `media_id`。
3. 将两者加入时间轴并保存。
4. 提交渲染，确认任务进入 queued。
5. 启动 Worker，等待 succeeded 或 failed。
6. succeeded 时查询渲染详情，打开 `output_url`，确认 MP4 可播放。
7. 对含字幕的时间轴验证字幕烧录；若 FFmpeg 缺少 libass，任务应返回明确错误。
