# 80era 第四十六阶段：GPU 显存智能调度中心

## 阶段目标

在现有任务队列与 DAG 调度器上增加 NVIDIA GPU 状态读取和显存准入控制。显存资源不足时，ComfyUI 工作流任务保留在队列，不盲目启动。

## 本阶段交付

### 1. GPU 实时状态

新增 `GET /api/v1/gpu/status`，通过 `nvidia-smi` 读取：
- GPU 型号与编号
- 显存总量、已用量、可用量
- GPU 利用率
- GPU 温度
- GPU 工作流排队数与运行数

如果命令不存在或驱动不可用，返回 `available=false` 和错误原因，不伪造硬件数据。

### 2. GPU 调度策略

新增 `PUT /api/v1/gpu/config`，持久化配置：
- `enabled`：是否启用 GPU 准入检查
- `reserve_vram_mb`：为桌面、驱动及其他程序保留的显存，范围 512–32768 MB
- `max_gpu_utilization`：允许新任务进入时的利用率上限，范围 10–100%
- `unknown_vram_policy`：无法读取 GPU 时 `queue`（默认）或 `allow`

### 3. Worker 显存准入

- 仅 `comfyui_workflow` 任务受 GPU 准入检查。
- 任务可在 payload 中填写 `estimated_vram_mb`。
- 启动条件：至少一张 GPU 的可用显存大于等于 `estimated_vram_mb + reserve_vram_mb`，且 GPU 利用率低于配置上限。
- 不满足时任务保持 queued，Worker 可继续寻找其他不需要 GPU 的任务。
- Piper TTS 与 FFmpeg 任务不受此规则阻塞。

### 4. 前端页面

- 路由：`/gpu-scheduler`
- 展示实际 GPU 型号、显存、利用率和温度。
- 展示 GPU 排队任务和执行任务数量。
- 编辑显存预留、利用率上限和未知状态策略。
- 明确提示当前硬件不可读时不展示虚构数值。

## Windows 使用要求

1. 安装适配显卡的 NVIDIA 驱动。
2. 在 PowerShell 运行 `nvidia-smi`，确认命令可以正常返回。
3. 启动 80era API 与 Worker。
4. 进入「GPU 显存智能调度」刷新状态。
5. 按实际模型工作流峰值显存设置 `estimated_vram_mb`。
6. 设置保留显存；RTX 5060 Ti 16GB 可先以 1536–2048 MB 为保守预留起点，再根据实际运行调整。

## API

- `GET /api/v1/gpu/status`
- `PUT /api/v1/gpu/config`

## 安全与能力边界

- 本阶段只实现任务启动前的显存准入门槛，不会主动卸载模型。
- `nvidia-smi` 的可用显存是瞬时快照，任务开始后其他程序仍可能占用显存，因此不能保证绝不 OOM。
- `estimated_vram_mb` 由任务配置者提供，当前不是自动测量值；建议按模型、分辨率、帧数、batch 和工作流记录实测峰值。
- 本阶段不实现 GPU 进程强制终止、显存碎片整理或模型热切换。
- 多 GPU 场景采用任一 GPU 满足条件即可派发；尚未将任务固定绑定到某张 GPU。
- 未检测到 NVIDIA GPU 时默认排队，用户可以显式选择 `allow`，但需承担 OOM 风险。

## 验收结果

- Python `py_compile` 检查通过。
- 模拟 16GB GPU、可用显存不足时，12GB 估算任务保持 queued。
- 模拟可用显存充足时，同一任务成功被 Worker 领取。
- GPU 状态 API 与配置范围验证通过。
- 未执行前端 Vite/TypeScript 构建和 Windows 实机硬件验收。
