# 80era 第三十六阶段：AI 视频生产流水线与整集流程编排

## 本阶段交付

- 新增 `production_runs` SQLite 表，持久化整集生产运行。
- 实现生产预检、流程创建、历史列表、运行详情。
- 实现暂停、恢复、取消、人工审批、单步骤重试接口。
- 建立九阶段依赖图：剧本 → 分镜 → 资产 → 图片 → 视频 → 配音 → 剪辑 → 质检 → 发布。
- 流程步骤持久化执行模式、模块、审批要求、状态、任务 ID 和错误信息。
- API 与现有 `ProductionStudio` 页面接口路径对齐。

## API

- `POST /api/v1/production/preflight`
- `GET /api/v1/production/runs?limit=20`
- `POST /api/v1/production/runs`
- `GET /api/v1/production/runs/{run_id}`
- `POST /api/v1/production/runs/{run_id}/pause`
- `POST /api/v1/production/runs/{run_id}/resume`
- `POST /api/v1/production/runs/{run_id}/cancel`
- `POST /api/v1/production/runs/{run_id}/steps/{step_id}/approve`
- `POST /api/v1/production/runs/{run_id}/steps/{step_id}/retry`

## 阶段依赖

| 阶段 | 前置阶段 |
|---|---|
| story | 无 |
| storyboard | story |
| assets | storyboard |
| images | assets |
| videos | images |
| voice | videos |
| edit | videos + voice |
| quality | edit |
| publish | quality |

## 当前执行边界

本版本建立整集流程数据模型、预检、依赖检查、状态控制和人工审批，不代表九个生产阶段均已自动执行。当前 Worker 仅能执行已配置的 ComfyUI API-format workflow 任务；剧本生成、分镜生成、语音、剪辑、质量审核和发布阶段还需各自的真实 Provider / Worker 适配器。

创建流程时步骤初始为 `pending`，运行状态为 `planned`。不会把未执行的步骤标记为成功，也不会伪造图片或视频结果。云端步骤只给出适配器未完成提示，不会发起计费请求。

## Windows 启动

```powershell
.\scripts\run-backend.ps1
```

在 80era「全流程生产」页面：
1. 填写项目名称和集数。
2. 选择本地、云端或混合模式。
3. 启用生产步骤。
4. 点击预检，处理依赖警告。
5. 创建整集流程。
6. 查看流程历史、详情、审批和状态控制。

## 验收标准

1. 预检可识别未知阶段、重复阶段和缺失依赖。
2. 创建流程后数据库存在完整步骤记录。
3. 重启 API 后流程历史仍存在。
4. 暂停、恢复、取消能持久化状态。
5. 人工审批与步骤重试能更新对应步骤。
6. 任何未执行步骤都不得显示 succeeded。
7. 云端模型未适配时不会发出远端请求或产生费用。
