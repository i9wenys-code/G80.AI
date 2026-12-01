# 80era 第十九阶段：AI 配音与口型同步中心增强

## 本次交付

在现有配音中心基础上增强角色音色管理和后期交付：

- 页面启动时读取角色音色档案。
- 刷新音色列表。
- 保存角色音色配置。
- 对指定 Provider Voice ID 发起短句试听。
- 导出按开始时间排序的 SRT 字幕文件。
- 查询口型同步任务状态。
- 返回口型同步视频时提供预览。
- 保留本地 / 云端 / 混合执行模式和云端授权检查。

## API 契约

### 读取音色档案
`GET /api/v1/voice/profiles`

建议返回：
```json
{"items":[{"id":"voice-1","name":"主角音色","character":"主角","provider":"local-tts","voice_id":"voice-id","speed":1,"pitch":0,"style":"自然"}]}
```

### 保存音色档案
`PUT /api/v1/voice/profiles`
```json
{"profiles":[{"id":"voice-1","name":"主角音色","character":"主角","provider":"local-tts","voice_id":"voice-id","speed":1,"pitch":0,"style":"自然"}]}
```

### 音色试听
`POST /api/v1/voice/preview`
```json
{"provider":"local-tts","voice_id":"voice-id","text":"你好，这里是角色声音试听。","speed":1,"pitch":0,"style":"自然"}
```
建议返回 `audio_url`、`duration_sec`、`provider`。音色克隆或上传声音样本必须另行取得授权。

### 口型同步任务查询
`GET /api/v1/lipsync/tasks/{task_id}`
建议返回 `status`、`video_url` / `result_url`、`error`。

## SRT 导出说明

当前 SRT 导出根据台词开始时间排序，并以字符数估算结束时间，仅作为粗略字幕初稿。正式逐字字幕应使用 TTS 返回的 word-level / segment-level timestamps，并在音频或视频时间轴中校正。

## 后端实现要求

1. 音色档案按项目 / 用户权限持久化。
2. 不回传 API Key；Provider 凭据仅由后端保管。
3. 试听接口设置文本长度、并发、超时和费用限制。
4. TTS 结果记录采样率、声道、编码、时长和音色版本。
5. 多句对白按 line_id 回传独立音频或统一混音结果，并返回精确时间戳。
6. 口型同步任务需持久化任务状态，支持查询、取消、重试和错误诊断。
7. 云端发送文本、声音样本、视频之前，必须校验用户本次授权。
8. 导出的字幕需支持人工校正，不把估算时间标记为精准字幕。

## 验收标准

- 可读取并保存角色音色档案。
- 可为已配置的 voice_id 生成试听音频。
- 可批量生成多角色对白并回传真实音频地址。
- 可导出 SRT 初稿。
- 可提交并查询口型同步任务。
- 口型同步完成后可预览和下载真实视频。

## 交付边界

本版完成前端增强与 API 契约；真实 TTS 和口型同步能力取决于后端服务、模型、Provider 与工作流配置。
