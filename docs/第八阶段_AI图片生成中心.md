# 80era 第八阶段：AI 图片生成中心

## 本次 MVP 前端功能

- 图片生成工作台 `/image`。
- 本地 ComfyUI、云端、混合模式选择。
- 关联本地角色 / 场景 / 道具资产档案。
- 将资产文字设定带入提示词。
- 正向提示词、负面提示词。
- 画面比例与生成数量配置。
- 云端 / 混合模式显式授权。
- 调用预期后端 API `POST /api/v1/images/generate`。
- 接收任务 ID 和图片结果 URL。
- 结果展示与保存入口。
- API 不可用时显示明确错误，不用占位图片冒充生成结果。

## 预期 API 请求

```json
{
  "execution_mode": "local",
  "provider": "comfyui",
  "prompt": "电影感角色定妆照",
  "negative_prompt": "模糊，畸形",
  "aspect_ratio": "9:16",
  "count": 1,
  "asset_id": "asset-id-or-null",
  "reference_image_present": true,
  "cloud_upload_authorized": false,
  "output_schema": "80era_image_task_v1"
}
```

## 后端实施要求

- ComfyUI 应由后端通过配置好的 base URL 访问，不在前端暴露本地网络地址或凭证。
- 云端 API Key 仅保存在后端环境变量或密钥管理中。
- 如果发送参考图到云端，必须单独明确告知并获得授权；仅授权文字提示不代表授权上传图片。
- API 返回任务 ID 后，前端应通过任务中心或轮询接口获取状态，不能假设提交即完成。
- 图片结果应保存到项目资产目录，并记录模型、工作流版本、种子、尺寸、提示词、来源资产版本和生成时间。
- ComfyUI 工作流应使用白名单模板和参数映射，不接受任意用户工作流直接执行。

## 后续开发任务

1. FastAPI 图片任务 API 和任务状态查询。
2. ComfyUI 连接测试、工作流模板管理与队列状态。
3. GPT Image 云端 Provider。
4. 参考图上传授权、压缩与本地文件引用。
5. 结果回写角色 / 场景资产库。
6. 角色一致性、多参考图和身份锁定。
7. 生成失败重试、取消任务和任务日志。
