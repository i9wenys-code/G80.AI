"""整集流水线 9 阶段的单一数据源。

从 main.py 抽出，供整集流水线端点与批量生产队列共用，避免路由挂载处的循环导入。
阶段定义只描述"门禁要求"，不代表阶段已完成；真实产物必须由各模块登记 media_assets。
"""

EPISODE_PIPELINE_STAGES = [
    {"id": "story", "name": "小说与剧本", "module": "/story", "required": ["script_text"]},
    {"id": "storyboard", "name": "分集与分镜", "module": "/storyboards", "required": ["storyboard_ref"]},
    {"id": "assets", "name": "人物与场景资产", "module": "/assets", "required": ["asset_refs"]},
    {"id": "images", "name": "AI 图片与关键帧", "module": "/image", "required": ["image_refs"]},
    {"id": "videos", "name": "AI 视频镜头", "module": "/video", "required": ["video_refs"]},
    {"id": "voice", "name": "配音与口型", "module": "/voice", "required": ["audio_refs"]},
    {"id": "edit", "name": "FFmpeg 剪辑", "module": "/editor", "required": ["timeline_ref", "render_ref"]},
    {"id": "quality", "name": "质量审核", "module": "/quality", "required": ["quality_review_ref"]},
    {"id": "publish", "name": "合规与发布", "module": "/publish", "required": ["delivery_ref"]},
]
