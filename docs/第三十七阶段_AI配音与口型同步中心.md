# 80era 第三十七阶段：AI 配音与口型同步中心

## 本阶段交付

### 角色音色档案
- `GET /api/v1/voice/profiles`
- `PUT /api/v1/voice/profiles`
- SQLite 持久化角色音色档案，包含角色、Provider、Voice ID、语速、音调、风格等字段。

### 本地 Piper TTS
- `POST /api/v1/voice/generate`：对白拆分为独立任务，进入 SQLite 队列。
- `POST /api/v1/voice/preview`：创建单条试听任务。
- Worker 新增 `piper_tts` 任务类型。
- 每条对白输出独立 WAV。
- 音频通过 `/audio/{task_id}/speech.wav` 提供本机预览。
- 任务详情可通过 `GET /api/v1/tasks/{task_id}` 查询状态与 result。

### 口型同步接口
- `POST /api/v1/lipsync/generate`
- `GET /api/v1/lipsync/tasks/{task_id}`

本版接口会对未配置的口型同步 Provider 明确返回 HTTP 501，不会假装生成视频，也不会将文件上传到云端。后续需要配置实际支持音频驱动口型的 ComfyUI 工作流或云端 Provider 后才能执行。

## Windows Piper 配置

1. 安装 Piper TTS 可执行程序及中文语音模型（Piper 兼容的 ONNX 模型）。
2. 设置 Piper 程序路径和模型路径：
```powershell
[Environment]::SetEnvironmentVariable("PIPER_EXECUTABLE","C:\Tools\piper\piper.exe","User")
[Environment]::SetEnvironmentVariable("PIPER_VOICE_MODEL","D:\AI\voices\zh_CN-model.onnx","User")
```
3. 重新打开终端并启动 API、Worker：
```powershell
.\scripts\run-backend.ps1
.\scripts\run-worker.ps1
```
4. 在「配音与口型同步」中选择本地模式，角色音色档案的 `voice_id` 可填写对应 `.onnx` 模型路径；若留空则使用 `PIPER_VOICE_MODEL`。
5. 提交对白生成任务。
6. 在任务详情中查看 `queued / running / succeeded / failed`；成功结果包含 `audio_url` 和 `audio_path`。

Piper CLI 的 `--length_scale` 由语速换算（速度越快 length_scale 越小）。音调和情绪字段目前保存在档案/任务中，但 Piper 通用 CLI 不会自动实现情绪表演或音高控制。

## 云端与口型同步边界

- 云端 TTS 未实现：即使用户确认授权，本版本也会返回 501，不发送文本、不产生费用。
- 口型同步模型未接入：本版不会声称已完成 Wav2Lip、MuseTalk、LatentSync 或其他口型生成。
- 不上传用户视频或音频到第三方服务。
- 需要后续版本实现 ComfyUI lip-sync workflow adapter、视频上传/媒体回收、口型质量审核。

## API 状态

- `GET/PUT /api/v1/voice/profiles`：已实现。
- `POST /api/v1/voice/generate`：本地 Piper 队列已实现。
- `POST /api/v1/voice/preview`：本地 Piper 试听队列已实现。
- `GET /api/v1/tasks/{task_id}`：复用任务详情接口。
- `POST /api/v1/lipsync/generate`：未配置 Provider 时明确 501。
- `GET /api/v1/lipsync/tasks/{task_id}`：查询已创建口型任务；尚无生成器创建此类任务。

## 验收标准

1. 角色音色档案保存后重启 API 仍可读取。
2. 本地对白提交后创建 `piper_tts` 队列任务。
3. Worker 找不到 Piper 或模型时任务进入 failed 并保存错误。
4. Piper 成功时输出非空 WAV，任务 result 包含音频 URL。
5. 云端模式明确返回 501，不发起远端请求。
6. 未配置口型同步 Provider 时返回 501，不伪造视频结果。
