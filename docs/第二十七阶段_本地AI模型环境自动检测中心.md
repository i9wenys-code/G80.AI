# 80era 第二十七阶段：本地 AI 模型环境自动检测中心

## 本次交付

- 新增 `/local-ai` 环境检测页面。
- 通过本地代理获取 GPU 型号、显存总量 / 占用、驱动版本和利用率。
- 检查 CUDA / PyTorch、Python、ComfyUI、模型磁盘空间。
- 展示模型文件扫描结果及本地 / 云端建议。
- 配置 ComfyUI 和模型根目录。
- 新增只读 PowerShell 扫描脚本 `scripts/scan-local-ai.ps1`。

## API 契约

### 状态查询
`GET /api/v1/desktop/ai-environment/status`

建议返回：
```json
{
  "gpu":{
    "name":"NVIDIA GeForce RTX 5060 Ti",
    "vram_total_mb":16384,
    "vram_used_mb":1024,
    "driver_version":"...",
    "utilization_percent":2
  },
  "probes":[
    {"id":"gpu","status":"passed","detail":"NVIDIA GPU detected"},
    {"id":"cuda","status":"warning","detail":"PyTorch CUDA build not verified"}
  ],
  "models":[
    {"id":"wan22-14b-q4","name":"Wan 2.2 14B Q4","mode":"local","requirement":"依赖具体 Q4 权重、VAE、文本编码器和工作流","status":"unknown","recommendation":"先检查模型文件和工作流，再进行低分辨率短片显存试跑"},
    {"id":"ltx-fast","name":"LTX Fast","mode":"local","requirement":"依赖确切版本、量化及节点","status":"unknown","recommendation":"以工作流声明的模型文件为准"},
    {"id":"minimax","name":"MiniMax 视频 API","mode":"cloud","requirement":"云端账号与 API 权限","status":"cloud","recommendation":"仅在用户配置密钥并确认费用后使用"}
  ]
}
```

### 执行只读扫描
`POST /api/v1/desktop/ai-environment/scan`

```json
{
  "scan_gpu":true,
  "scan_python":true,
  "scan_comfyui":true,
  "scan_models":true,
  "comfyui_path":null,
  "model_root":null,
  "read_only":true
}
```

### 保存路径
`PUT /api/v1/desktop/ai-environment/paths`

```json
{"comfyui_path":"D:\\AI\\ComfyUI","model_root":"D:\\AI\\Models"}
```

## Windows 本地扫描脚本

PowerShell 执行：
```powershell
.\scripts\scan-local-ai.ps1
```

脚本会尝试读取：
- `nvidia-smi` 的 GPU、显存、驱动和利用率。
- 当前 PATH 中 Python 的 PyTorch / CUDA 状态。
- 常见 ComfyUI 目录和本地 8188 健康接口。
- 常见模型目录的一级文件夹。

脚本是只读探测，不安装 Python、CUDA、ComfyUI 或模型权重。若 ComfyUI 安装在其他位置，请在工作台填写实际目录。

## 16GB 显存运行建议

不能仅凭“模型参数量”或“Q4”断言一定能运行。实际显存占用还取决于：
- 权重文件是否完整、量化格式是否被当前节点支持。
- 文本编码器、VAE、ControlNet / LoRA 等附加组件。
- 分辨率、帧数、批量大小和采样参数。
- attention 实现、显存卸载策略、系统共享显存和驱动开销。

建议在 RTX 5060 Ti 16GB 上先做低分辨率、低帧数、batch=1 的短任务验证，记录峰值显存和耗时，再逐步提高规格。Wan 2.2 14B Q4 不应被 UI 标记为保证可运行；若 OOM，应切换卸载、分阶段生成或云端。LTX 同样按准确模型版本及工作流测试。

## 安全要求

1. 代理只监听 `127.0.0.1`，请求需要本地会话令牌。
2. 不扫描用户目录以外的任意磁盘，除非用户明确配置路径。
3. 不读取或上传模型权重内容；只读取路径、文件名、大小和必要元数据。
4. 不自动下载模型或执行未知安装脚本。
5. 不将 API Key 写入扫描报告。
6. 云端模型调用前显示 Provider、预计费用和数据发送范围，并要求用户确认。

## 验收标准

- `nvidia-smi` 与界面 GPU / VRAM 数值一致。
- PyTorch CUDA 状态与本机 Python 环境一致。
- ComfyUI 在线 / 离线状态准确。
- 指定模型目录后能列出实际模型文件，并可标记缺失。
- 扫描不修改系统、不下载文件。
- 路径保存后重启仍有效。
- 对显存不足只给出风险提示，不声称模型必定可运行。

## 当前交付边界

本版交付前端检测中心、API 契约和 PowerShell 只读扫描脚本。真实硬件状态由 Windows 本地代理提供；本次尚未实现该代理的完整服务端，也未在当前环境执行用户 Windows GPU 检测。
