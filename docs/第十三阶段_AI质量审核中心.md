# 80era 第十三阶段：AI 质量审核中心

## 本次前端功能

- `/quality` 质量审核工作台。
- 四类审核规则：人物一致性、镜头连续性、音画字幕同步、视频技术质量。
- 添加视频 / 图片 / 音频审核素材。
- 关联镜头编号、角色名称和媒体 ID。
- 素材上传接口：`POST /api/v1/media/upload`。
- 审核提交接口：`POST /api/v1/quality/reviews`。
- 展示后端返回的综合评分、问题分类、严重程度、镜头编号和修复建议。
- 单条问题转返工任务：`POST /api/v1/tasks/rework`。
- 后端不可用时明确提示，不编造审核分数或问题。

## API 契约建议

审核请求：

```json
{
  "project_name": "项目名",
  "media_items": [{
    "item_id": "item_1",
    "name": "镜头 01",
    "type": "video",
    "mediaId": "media_123",
    "shotId": "EP01-SC01-SH01",
    "expectedCharacter": "角色A",
    "notes": ""
  }],
  "checks": ["identity", "continuity", "avsync", "technical"],
  "character_reference_notes": "",
  "report_schema": "80era_quality_report_v1"
}
```

报告响应建议：

```json
{
  "review_id": "review_123",
  "status": "completed",
  "overall_score": 86,
  "findings": [{
    "id": "finding_1",
    "category": "identity",
    "severity": "high",
    "shotId": "EP01-SC01-SH01",
    "title": "角色服装与设定不一致",
    "detail": "检测描述与证据",
    "suggestion": "重新生成该镜头并引用正确服装资产版本"
  }]
}
```

## 后端检测设计

1. 人物一致性：角色参考图、脸部特征向量、服装 / 发型属性检测；跨镜头比对需记录模型、阈值和置信度。
2. 镜头连续性：按分镜顺序分析场景、人物位置、道具状态、动作衔接和光线变化。
3. 音画字幕同步：ASR、TTS alignment、字幕时间戳、口型同步模型结果联合检查。
4. 技术质量：FFprobe 检查容器和流信息；FFmpeg / OpenCV 检查黑帧、冻结帧、异常帧、响度和峰值。
5. 报告证据：每条问题保存时间码、帧截图、置信度、规则版本和人工复核状态。
6. 返工闭环：finding 关联 project / episode / shot / source asset，生成新的图片或视频任务；旧结果保留版本记录。

## 重要约束

- 质量评分必须来自实际检测结果，不能仅凭模型自由生成一个总分。
- 人物一致性是概率判断，低置信度应进入人工复核，不应自动判定失败。
- 不同模型的相似度阈值需使用项目样本校准。
- 媒体上传需进行格式、大小、时长和安全校验。
- 返工任务应保留原始素材和审核报告，支持前后对比。
