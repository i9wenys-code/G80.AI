"""离线模型清单：随软件版本一起发布的「本机该有哪些模型」参照表。

改这个文件时要一起做三件事：给新条目补 `id/name/category/modality/integration`、
把 `CATALOG_VERSION` 改成当天日期、然后 `[a]` 重建后端（前端只影响提示卡样式）。

为什么不做联网查更新：HuggingFace / ModelScope / Civitai 在国内网络下不稳定，而且上游
仓库名会改、权重会重传，自动比对很容易给出假结论。这里只做一件事——把「这一版工作台
认得哪些模型」写死成清单，打开模型中心时和 `model_registry` 比一次，告诉你
「清单里有、本机还没登记」的是哪些。清单随版本走，升级后自然带出新条目。

四类 integration：
    registry —— 应该出现在模型中心、能被连接测试和绑定工作流（缺了就提示登记）
    pipeline —— 由 `workflows\\` 里的工作流直接驱动，不进模型中心（如 Qwen-Image 文生图）
    adapter  —— 由后端代码直接调用独立脚本，不绑工作流也不进模型中心（如 MuseTalk 1.5 嘴型修复）
    planned  —— 只是候选，本机没有工作流也没有适配器（提示「未接入」，不催登记）

**清单是快照，不是实时版本库。** `latest` 只代表写这份清单时认得的版本标签，
上游出了新版这里不会自己变。
"""
from __future__ import annotations

from typing import Any

# 清单版本：改动本文件时一起改，界面上会显示，方便判断「这份清单有多旧」。
CATALOG_VERSION = "2026-12-01"
CATALOG_NOTE = (
    "随软件版本内置的离线清单，不联网。上游发布新版不会自动出现在这里，"
    "升级工作台或手动补登记才会变。"
)

MODELS: list[dict[str, Any]] = [
    # ---------------- 图片 ----------------
    {
        "id": "qwen-image-2.1",
        "name": "Qwen-Image 2.1 文生图",
        "family": "Qwen-Image",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "2.1",
        "vram": "int8 约 12–13 GB",
        "integration": "pipeline",
        "workflow": "t2i-qwen",
        "note": "管线 05 的定妆图走这条；权重 qwen_image_2.1_int8_convrot，参数由 .bind.json 写进节点。",
    },
    {
        "id": "z-image-turbo",
        "name": "Z-Image Turbo 文生图",
        "family": "Z-Image",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "Turbo",
        "vram": "8–12 GB",
        "integration": "pipeline",
        "workflow": "z-image文生图",
        "note": "ComfyUI 用户工作流，5 秒测试片与快速出图用它；不进模型中心。",
    },
    {
        "id": "sdxl-local",
        "name": "Stable Diffusion XL",
        "family": "SDXL",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "1.0",
        "vram": "6–8 GB",
        "integration": "planned",
        "note": "生态最全（LoRA / ControlNet），做背景与草案够用；本机没有对应工作流。",
    },
    {
        "id": "sd15-local",
        "name": "Stable Diffusion 1.5",
        "family": "SD1.5",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "1.5",
        "vram": "3–4 GB",
        "integration": "planned",
        "note": "低显存兜底，原生 512。",
    },
    {
        "id": "flux1-dev-local",
        "name": "FLUX.1 dev",
        "family": "FLUX",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "dev",
        "vram": "Q4 约 12 GB / fp16 约 24 GB",
        "integration": "planned",
        "note": "高质量定稿图；16GB 显存要量化，本机没有对应工作流。",
    },
    {
        "id": "flux1-schnell-local",
        "name": "FLUX.1 schnell",
        "family": "FLUX",
        "category": "image",
        "modality": "image",
        "direction": "t2i",
        "latest": "schnell",
        "vram": "量化后约 10 GB",
        "integration": "planned",
        "note": "4 步出图，适合批量草案。",
    },
    # ---------------- 视频 ----------------
    {
        "id": "wan22-local",
        "name": "Wan 2.2 TI2V-5B",
        "family": "Wan",
        "category": "video",
        "modality": "video",
        "direction": "i2v",
        "latest": "2.2",
        "vram": "13.8 GB（fp16）",
        "integration": "registry",
        "workflow": "Wan2.2图生视频",
        "note": "默认 auto 路线的首选；512×288 / 41 帧 / 16fps。",
    },
    {
        "id": "wan22-t2v-local",
        "name": "Wan 2.2 文生视频",
        "family": "Wan",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "2.2",
        "vram": "13.8 GB（fp16）",
        "integration": "pipeline",
        "workflow": "Wan2.2文生视频",
        "note": "t2v 路线；工作流里不能带 LoadImage，否则就是拿固定图冒充。",
    },
    {
        "id": "wan22-i2v-14b-local",
        "name": "Wan 2.2 I2V-14B",
        "family": "Wan",
        "category": "video",
        "modality": "video",
        "direction": "i2v",
        "latest": "2.2",
        "vram": "fp8 约 11 GB，无音频",
        "integration": "planned",
        "note": "比 5B 画质好但慢；本机没有对应工作流，manifest 里记作备选。",
    },
    {
        "id": "h3-i2v-local",
        "name": "MiniMax H3 图生视频",
        "family": "H3",
        "category": "video",
        "modality": "video",
        "direction": "i2v",
        "latest": "H3",
        "vram": "int8 约 19.5 GB，重度 offload",
        "integration": "registry",
        "workflow": "MiniMaxH3图生视频",
        "note": "自带 AAC 音频；显式选 h3_i2v 才走这条。",
    },
    {
        "id": "h3-t2v-local",
        "name": "MiniMax H3 文生视频",
        "family": "H3",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "H3",
        "vram": "int8，重度 offload",
        "integration": "registry",
        "workflow": "MiniMaxH3文生视频",
        "note": "h3_t2v 路线，独立于 Wan 的约束。",
    },
    {
        "id": "ltx-fast-local",
        "name": "LTX-Video Fast",
        "family": "LTX",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "0.9.x",
        "vram": "8–12 GB",
        "integration": "registry",
        "note": "速度快、画质一般；本机没有 LTX 工作流文件。",
    },
    {
        "id": "hunyuanvideo-local",
        "name": "HunyuanVideo 1.5",
        "family": "HunyuanVideo",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "1.5",
        "vram": "原版高显存，需量化 / 整合包",
        "integration": "planned",
        "note": "国产开源里画质靠前，16GB 要量化。",
    },
    {
        "id": "cogvideox-local",
        "name": "清影 CogVideoX 5B",
        "family": "CogVideoX",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "5B",
        "vram": "需量化",
        "integration": "planned",
        "note": "国产开源，中文提示词友好。",
    },
    {
        "id": "mochi-local",
        "name": "Mochi 1",
        "family": "Mochi",
        "category": "video",
        "modality": "video",
        "direction": "t2v",
        "latest": "1",
        "vram": "约 60 GB，本机跑不动",
        "integration": "planned",
        "note": "16GB 显存直接归云端，只作清单记录。",
    },
    # ---------------- 音频 ----------------
    {
        "id": "qwen3-tts",
        "name": "Qwen3-TTS",
        "family": "Qwen3-TTS",
        "category": "audio",
        "modality": "audio",
        "direction": "tts",
        "latest": "3",
        "vram": "轻量",
        "integration": "pipeline",
        "workflow": "tts-qwen3",
        "note": "预设音色 + VoiceDesign 两条工作流。",
    },
    {
        "id": "indextts2",
        "name": "IndexTTS-2 零样本克隆",
        "family": "IndexTTS",
        "category": "audio",
        "modality": "audio",
        "direction": "tts",
        "latest": "2",
        "vram": "轻量",
        "integration": "pipeline",
        "workflow": "tts-indextts2",
        "note": "三个变体（基础 / v2 / v3 情感），按角色音色分配。",
    },
    {
        "id": "gpt-sovits-local",
        "name": "GPT-SoVITS",
        "family": "GPT-SoVITS",
        "category": "audio",
        "modality": "audio",
        "direction": "tts",
        "latest": "v2",
        "vram": "轻量，CPU 可跑",
        "integration": "planned",
        "note": "少样本音色复刻；manifest 里记作配音备选，本机没有工作流。",
    },
    {
        "id": "cosyvoice-local",
        "name": "CosyVoice",
        "family": "CosyVoice",
        "category": "audio",
        "modality": "audio",
        "direction": "tts",
        "latest": "2",
        "vram": "轻量",
        "integration": "planned",
        "note": "阿里开源，音色复刻。",
    },
    {
        "id": "chattts-local",
        "name": "ChatTTS",
        "family": "ChatTTS",
        "category": "audio",
        "modality": "audio",
        "direction": "tts",
        "latest": "1",
        "vram": "轻量，CPU 可跑",
        "integration": "planned",
        "note": "旁白够用，情感弱。",
    },
    # ---------------- 增强 / 口型 ----------------
    {
        "id": "seedvr2",
        "name": "SeedVR2 超分",
        "family": "SeedVR2",
        "category": "enhance",
        "modality": "video",
        "direction": "sr",
        "latest": "2",
        "vram": "按分辨率",
        "integration": "pipeline",
        "workflow": "sr-seedvr2",
        "note": "视频 / 图片都吃；工作流备好了，后端还没有调用方。",
    },
    {
        "id": "musetalk-1.5",
        "name": "MuseTalk 1.5 嘴型修复",
        "family": "MuseTalk",
        "category": "video",
        "modality": "video",
        "direction": "lipsync",
        "latest": "1.5",
        "vram": "≥6 GB 空闲显存",
        "integration": "adapter",
        "adapter": "app/lip_repair.py → scripts/local_video_lip_repair.py",
        "note": "只修已有 2～8 秒单人短片的嘴部，产出独立候选；权重在 data/models/musetalk，"
                "执行要用 D:\\python_80era\\python.exe，不进模型中心也不绑 ComfyUI 工作流。",
    },
    {
        "id": "infinitetalk",
        "name": "InfiniteTalk 对口型",
        "family": "InfiniteTalk",
        "category": "video",
        "modality": "video",
        "direction": "lipsync",
        "latest": "fp8",
        "vram": "fp8 约 12 GB",
        "integration": "planned",
        "note": "清单里记作口型环节；本机既没有 InfiniteTalk 工作流，也没接适配器。"
                "真正能跑的是 MuseTalk 1.5（musetalk-1.5）。",
    },
]


def _brief(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "name": entry["name"],
        "family": entry.get("family"),
        "category": entry.get("category"),
        "modality": entry.get("modality"),
        "direction": entry.get("direction"),
        "latest": entry.get("latest"),
        "vram": entry.get("vram"),
        "integration": entry.get("integration", "planned"),
        "workflow": entry.get("workflow"),
        "adapter": entry.get("adapter"),
        "note": entry.get("note", ""),
    }


def compare(registry_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把清单和本机 model_registry 比一次。

    只回答三个问题，不做版本推断：
    - 清单里有、库里也有 → matched（附库里的状态，方便看红绿灯）
    - 清单里有、库里没有、但由 workflows\\ 或本地适配器直接驱动 → 已接入（不算缺）
    - 清单里有、库里没有、也没有工作流或适配器 → missing（提示登记或标注未接入）
    """
    by_id = {str(row.get("id")): row for row in registry_rows}
    matched: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    built_in: list[dict[str, Any]] = []
    for entry in MODELS:
        item = _brief(entry)
        row = by_id.get(entry["id"])
        if row:
            item["registered"] = True
            item["status"] = row.get("status")
            item["enabled"] = bool(row.get("enabled"))
            item["registry_version"] = row.get("version")
            item["workflow_path"] = row.get("workflow_path")
            matched.append(item)
        elif entry.get("integration") in ("pipeline", "adapter"):
            item["registered"] = False
            item["status"] = "ADAPTER" if entry.get("integration") == "adapter" else "PIPELINE"
            built_in.append(item)
        else:
            item["registered"] = False
            item["status"] = None
            missing.append(item)
    return {
        "version": CATALOG_VERSION,
        "note": CATALOG_NOTE,
        "total": len(MODELS),
        "matched": matched,
        "built_in": built_in,
        "missing": missing,
        "counts": {
            "total": len(MODELS),
            "matched": len(matched),
            "built_in": len(built_in),
            "missing": len(missing),
            "missing_actionable": sum(1 for i in missing if i["integration"] == "registry"),
        },
    }


def entry(entry_id: str) -> dict[str, Any] | None:
    for item in MODELS:
        if item["id"] == entry_id:
            return item
    return None
