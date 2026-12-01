# 80era 第四十五阶段：AI 自动化生产调度中心

## 阶段目标

引入可持久化的 DAG（有向无环图）生产计划。计划步骤可以并行执行；只有依赖步骤成功后，后续步骤才会进入 Worker 队列。支持暂停、恢复、取消和任务负载编辑。

## 本阶段交付

### 1. 生产计划管理
- 创建生产计划，绑定项目名称。
- 每个计划包含 1–100 个步骤。
- 每个步骤有唯一 ID、名称、任务类型、依赖列表和 JSON 任务负载。
- 创建时校验依赖是否存在、是否自依赖、是否形成循环。
- 计划和步骤状态持久化在 SQLite。

### 2. 依赖调度
- 无依赖步骤可并行派发。
- 有依赖的步骤等待全部上游步骤成功。
- Worker 完成步骤后，自动尝试派发下一批满足依赖的任务。
- Worker 仅处理当前已实现的任务类型：`comfyui_workflow`、`piper_tts`、`ffmpeg_render`。
- 云端任务不会由此调度器自动执行。

### 3. 计划控制
- 暂停：Worker 不会领取该计划新排队的任务。
- 恢复：重新允许 Worker 领取。
- 取消：取消尚未开始的排队任务和待执行步骤；正在执行的外部推理无法保证中断。
- 仅待执行步骤允许编辑任务负载。

### 4. API
- `POST /api/v1/orchestrations`：创建计划。
- `GET /api/v1/orchestrations`：计划列表。
- `GET /api/v1/orchestrations/{run_id}`：计划详情。
- `PUT /api/v1/orchestrations/{run_id}/steps/{step_id}`：更新待执行步骤负载。
- `POST /api/v1/orchestrations/{run_id}/dispatch`：派发依赖已满足的步骤。
- `POST /api/v1/orchestrations/{run_id}/pause`：暂停。
- `POST /api/v1/orchestrations/{run_id}/resume`：恢复。
- `POST /api/v1/orchestrations/{run_id}/cancel`：取消。

### 5. 前端页面
- 路由：`/orchestration`
- 创建三步示例计划：图片生成与配音并行，视频合成依赖前两步。
- 计划列表与步骤状态。
- 暂停、恢复、取消和手动派发。
- 编辑待执行步骤的 JSON 负载。

## 示例计划图

```text
图片生成 ─────┐
              ├──> 视频合成
角色配音 ─────┘
```

## 使用说明

1. 进入「AI 自动化生产调度」。
2. 创建示例计划并选择项目名称。
3. 逐个选择待执行步骤，编辑其 JSON 负载。
4. 图片步骤必须提供真实有效的 ComfyUI API-format workflow。
5. 配音步骤必须提供真实对白和可用 Piper 音色模型路径。
6. 合成步骤必须提供已上传媒体素材 ID 对应的有效时间轴。
7. 点击「派发就绪任务」，并确保 80era Worker 已运行。
8. Worker 完成上游步骤后，会自动尝试释放下游步骤。

## 安全与能力边界

- 本阶段只支持本地 Worker 已实现的三类任务。
- 示例 JSON 不是可直接生产的成品工作流，必须编辑后执行。
- 调度器不虚构媒体产物；真实输出由 ComfyUI、Piper、FFmpeg 产生。
- 暂停只阻止 Worker 领取新的该计划任务，不会强制终止已经运行的 ComfyUI/Piper/FFmpeg 进程。
- 取消不会保证停止已经开始的外部进程。
- 失败任务不会自动重试，避免重复消耗 GPU 或费用；修复输入后需建立新计划。
- 云端适配器、成本预算执行、自动备用模型切换和 GPU 并发配额尚未实现。

## 验收结果

- Python `py_compile` 检查通过。
- 隔离 SQLite 测试成功创建 DAG。
- 两个无依赖步骤可并行派发。
- 两个上游任务成功后，下游合成任务自动进入队列。
- 暂停期间 Worker 不领取该计划的排队任务；恢复后可领取。
- 循环依赖校验通过。
- 尚未执行前端 Vite/TypeScript 构建和 Windows 实机验收。
