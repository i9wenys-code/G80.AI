# 80era 第五阶段：AI 短剧剧本生成引擎

## 本次 MVP 范围

- 从已导入小说文本进入“剧本生成”页签。
- 设置剧本名称和改编要求。
- 选择沿用当前本地 / 云端 / 混合模式。
- 云端或混合模式需要明确勾选本次正文上传授权。
- 调用预期接口 `POST /api/v1/story/script/generate`。
- API 未接通时创建明确标记的结构模板，不伪装成 AI 生成结果。
- 编辑分集标题、剧情概要、场景节点。
- 新增和删除分集、场景。
- 导出 Markdown 剧本草稿。

## 预期请求契约

```json
{
  "source_text": "小说正文",
  "source_file_name": "novel.docx",
  "title": "剧本名称",
  "instruction": "改编要求",
  "execution_mode": "local",
  "cloud_upload_authorized": false,
  "output_schema": "80era_script_v1",
  "target_format": "vertical_short_drama"
}
```

## 预期响应契约

```json
{
  "title": "剧本名称",
  "genre": "都市情感",
  "logline": "故事梗概",
  "characters": [{"name":"角色名","bio":"人物小传"}],
  "episodes": [
    {
      "title": "第一集",
      "logline": "本集概要",
      "scenes": ["场景一：地点、人物、动作和对白"]
    }
  ]
}
```

实际字段必须与 FastAPI OpenAPI 契约对齐。剧本结果应有版本号、来源模型、生成参数、时间戳和项目 ID；保存操作应由后端持久化。

## 下一步后端任务

1. 实现剧本生成 API。
2. 校验执行模式和云端授权。
3. 从模型中心选择支持长文本和结构化输出的模型。
4. 对模型输出做 JSON Schema 校验和修复重试。
5. 保存剧本版本并支持版本对比。
6. 将分集、场次和镜头作为独立实体存储。
7. 建立人工编辑和审核状态。
