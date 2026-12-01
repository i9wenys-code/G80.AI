"""资产定妆图生成：把资产卡里的文字设定变成一张能喂给图生图的图。

为什么要有这一块：角色卡填得再细，`cover_url` 和参考图组是空的，绑定解析就无图可喂，
试生产只能退回文生图——脸必然漂。原来的出路只有「去别处画一张再传回来」。

三条约束（与全站一致，别在这里破例）：
1. **不伪造**：本地没工作流、ComfyUI 没起、云端没 Key，直接报不可用和缺什么，
   不假装生成成功，也不拿一张占位图充数。
2. **不越权**：默认只生成、不写资产；要写入时走 `visual_assets.update_asset` 同一套规则，
   已锁定资产一律 409——定妆图不能被一次生成静默覆盖。
3. **可追溯**：每次生成落一行 `asset_portrait_jobs`（模型、角度、提示词、产物、结果），
   出片脸不像时能查到这张图是哪个模型、用什么词画的。

本地走 ComfyUI 的文生图工作流（复用 quick_test 的提交/下载链路）；云端走 OpenAI 兼容的
`POST {base_url}/images/generations`。MiniMax 官方图像接口不是这个格式，如实标未适配。
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.main import MEDIA_ROOT, connect, now
from app import asset_images, pipeline_workflows, project_spec, visual_assets, quick_test, workstation_bridge
from app.visual_assets import ANGLE_LABELS, ANGLE_ORDER, normalize_ref_images

router = APIRouter(prefix="/api/v1/asset-portraits", tags=["asset-portraits"])

# 与「正面 > 45° > 侧面」的取图顺序一致：这三张是工作流真正吃进去的。
GENERATABLE_ANGLES = ("front", "three_quarter", "side")

ANGLE_PROMPTS = {
    "front": "正面半身定妆照，面部正对镜头，表情自然，视线看向镜头。",
    "three_quarter": "45° 侧半身定妆照，脸略侧向镜头，能看清鼻梁与颧骨轮廓。",
    "side": "正侧脸定妆照，完整呈现侧面轮廓与发型走向。",
}

TYPE_INTRO = {
    "character": "角色定妆照（角色设定图），单人，背景干净中性，影棚柔光，真实肤质，电影级质感。",
    "scene": "场景概念图（空镜），空间锚点清晰，无人物出现在画面中，电影级质感。",
    "prop": "道具设定图，单一物件居中，纯净背景，材质与细节清晰。",
    "wardrobe": "服装造型设定图，完整呈现单品组合与配饰，纯净背景。",
    "style": "风格参考图，只体现色彩、光线与摄影质感，无文字、无人物特写。",
}

# 字段顺序即提示词顺序：主体 → 身份 → 外观 → 其他。外观排在最前是因为它最影响像不像。
FLAT_FIELDS: dict[str, str] = {
    "identity": "身份 / 剧情定位", "age": "年龄呈现", "personality": "性格",
    "appearance": "不可变视觉特征", "age_versions": "年龄版本", "notes": "连续性备注",
    "interior": "内外景", "location": "地点", "space": "空间结构",
    "lighting": "光线与色温", "time_versions": "昼夜 / 天气版本", "cameras": "可用机位",
    "category": "道具分类", "material": "材质", "color": "颜色", "size": "尺寸",
    "marks": "文字 / 图案 / 编号", "states": "状态版本", "owner": "归属角色 / 场景",
    "usage": "适用场次", "pieces": "单品组合", "palette": "色彩规范",
    "camera": "摄影风格", "reference": "参考来源",
}
FIELD_ORDER: dict[str, tuple[str, ...]] = {
    "character": ("identity", "age", "personality", "appearance", "age_versions", "notes"),
    "scene": ("interior", "location", "space", "lighting", "time_versions", "cameras"),
    "prop": ("category", "material", "color", "size", "marks", "states", "owner"),
    "wardrobe": ("owner", "usage", "pieces", "notes"),
    "style": ("palette", "lighting", "camera", "reference"),
}

BASE_NEGATIVE = ("低清，模糊，五官变形，多手多指，肢体错乱，画面撕裂，文字，水印，logo，边框，拼接")

# 云端返回的图可能是 b64，也可能是一个 URL（DALL·E 默认）。上限防止把内存打满。
MAX_CLOUD_BYTES = 64 * 1024 * 1024
# 档案里记几张参考图：和参考图组上限一致，多记没意义，还会让档案变长。
MAX_RECORDED_REFS = 8
CLOUD_SIZES = ("1024x1024", "1024x1536", "1536x1024")
ASPECT_TO_CLOUD = {"9:16": "1024x1536", "4:5": "1024x1536", "1:1": "1024x1024", "16:9": "1536x1024"}


# ---------------------------------------------------------------- 建表


def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS asset_portrait_jobs(
                 id TEXT PRIMARY KEY,
                 asset_id TEXT NOT NULL,
                 project_id TEXT,
                 mode TEXT NOT NULL,
                 model_id TEXT NOT NULL,
                 model_label TEXT DEFAULT '',
                 angle TEXT NOT NULL DEFAULT 'front',
                 prompt TEXT NOT NULL DEFAULT '',
                 negative TEXT NOT NULL DEFAULT '',
                 size TEXT DEFAULT '',
                 media_id TEXT,
                 url TEXT DEFAULT '',
                 applied TEXT DEFAULT 'none',
                 status TEXT NOT NULL DEFAULT 'succeeded',
                 error TEXT DEFAULT '',
                 created_at TEXT NOT NULL
               )"""
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_portrait_jobs_asset "
            "ON asset_portrait_jobs(asset_id, created_at)"
        )


init_tables()


# ---------------------------------------------------------------- 模型清单


# 管线 05 声明的本地文生图，文件名是 <workflow>.workflow.json，界面上不显示扩展名。
_PIPELINE_LABELS = {
    "t2i-qwen": "Qwen-Image 2.1 文生图（管线 05·本地）",
}

# 管线 05 列过、但本机还没有适配器的云端生图。列出来是为了让「可选模型」和流程图一致；
# 一条也不标可用——没接入就是没接入，点了只会失败，不如把接入方式直接写在原因里。
_PIPELINE_CLOUD_IMAGE = (
    {"slug": "nano-banana", "label": "香蕉 Nano Banana", "vendor": "Google",
     "env": "NANO_BANANA_CLOUD_API_KEY", "note": "角色一致性与参考图融合"},
    {"slug": "midjourney", "label": "Midjourney", "vendor": "Midjourney",
     "env": "MIDJOURNEY_CLOUD_API_KEY", "note": "风格化与主视觉"},
    {"slug": "seedream", "label": "即梦 Seedream", "vendor": "字节跳动",
     "env": "SEEDREAM_CLOUD_API_KEY", "note": "国产文生图"},
    {"slug": "qwen-image", "label": "通义万相 Qwen-Image", "vendor": "阿里巴巴",
     "env": "QWEN_IMAGE_CLOUD_API_KEY", "note": "开源权重可本地部署"},
    {"slug": "ernie-vilg", "label": "文心一格 ERNIE-ViLG", "vendor": "百度",
     "env": "ERNIE_VILG_CLOUD_API_KEY", "note": "国产文生图"},
    {"slug": "cogview", "label": "智谱 CogView", "vendor": "智谱 AI",
     "env": "COGVIEW_CLOUD_API_KEY", "note": "开源权重可本地部署"},
)


def _local_workflows() -> list[Path]:
    """只认文件名里带「文生图 / t2i / txt2img / text2image」的工作流。

    图生图（z-image图生图.json）也在这个目录里，但它要参考图，拿它当定妆图生成器
    会立刻报「没有可注入的参考图」，所以按名字排除掉。
    """
    folder = Path(quick_test.COMFY_WF_DIR)
    if not folder.is_dir():
        return []
    out: list[Path] = []
    default = folder / quick_test.T2I_WORKFLOW
    if default.is_file():
        out.append(default)
    for path in sorted(folder.glob("*.json")):
        if path in out or not path.is_file():
            continue
        stem = path.stem.lower()
        if "图生图" in stem or "img2img" in stem or "i2i" in stem:
            continue
        if any(key in stem for key in ("文生图", "t2i", "txt2img", "text2image", "text-to-image")):
            out.append(path)
    return out


def _loopback(base_url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", (base_url or "").strip()))


def _pipeline_label(stem: str) -> str:
    return _PIPELINE_LABELS.get(stem, f"{stem}（管线本地）")


def _pipeline_raw() -> list[dict[str, Any]]:
    """管线目录里声明的本地能力（只读文件，不联网）。

    每条都带 label / detail / sizes / snap：界面直接用来显示「多大、几步」，
    生成时也用同一份 sizes 决定出图尺寸，不在前端再写一套。
    """
    out: list[dict[str, Any]] = []
    for item in pipeline_workflows.capability_entries("image.generate"):
        spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
        stem = str(item.get("workflow") or "").removesuffix(".workflow.json")
        models = spec.get("models") if isinstance(spec.get("models"), dict) else {}
        unet = str(models.get("unet") or "")
        sizes = spec.get("sizes") if isinstance(spec.get("sizes"), dict) else {}
        first = next((v for v in sizes.values() if isinstance(v, list) and len(v) == 2), None)
        bits: list[str] = []
        if first:
            bits.append(f"{int(first[0])}×{int(first[1])}")
        if spec.get("steps"):
            bits.append(f"{spec['steps']} 步")
        if isinstance(spec.get("cfg"), (int, float)):
            bits.append(f"cfg {spec['cfg']}")
        if "int8" in unet:
            bits.append("int8")
        out.append({
            **item,
            "label": _pipeline_label(stem),
            "engine": unet or stem,
            "detail": " · ".join(bits),
            "sizes": sizes,
            "snap": int(spec.get("snap") or 16),
            "steps": spec.get("steps"),
        })
    return out


def _ui_entries() -> list[dict[str, Any]]:
    """ComfyUI 用户工作流目录里的文生图（UI 格式，由工作流自己决定模型）。"""
    out: list[dict[str, Any]] = []
    for path in _local_workflows():
        out.append({
            "id": "local:" + path.name,
            "mode": "local",
            "kind": "ui",
            "workflow": path.name,
            "folder": str(path.parent),
            "label": path.stem,
            "engine": "",
            "detail": "ComfyUI 用户工作流",
            "available": True,
            "reason": "",
        })
    if out:
        return out
    folder = Path(quick_test.COMFY_WF_DIR)
    missing = folder / quick_test.T2I_WORKFLOW
    return [{
        "id": "local:" + quick_test.T2I_WORKFLOW,
        "mode": "local",
        "kind": "ui",
        "workflow": quick_test.T2I_WORKFLOW,
        "folder": str(folder),
        "label": Path(quick_test.T2I_WORKFLOW).stem,
        "engine": "",
        "detail": "ComfyUI 用户工作流",
        "available": False,
        "reason": f"未找到文生图工作流：{missing}（可在 ComfyUI 里另存一份工作流）",
    }]


def _probe_pipeline(entries: list[dict[str, Any]], object_info: dict[str, Any] | None = None) -> str:
    """ComfyUI 在跑时顺带核一次节点；不在跑就只提示「先启动」，不把条目判死。

    返回一句给界面看的说明（ComfyUI 未连上时非空）。
    """
    if not entries:
        return ""
    if object_info is None:
        try:
            object_info = quick_test.comfy_get("/object_info", timeout=2.5)
        except Exception:
            return "未检测到本机 ComfyUI（8188 未连上）；本地条目仍可选，生成前先启动 ComfyUI。"
    if not isinstance(object_info, dict) or not object_info:
        return "ComfyUI 返回的节点清单为空，无法核对本地工作流；生成时会再检查一次。"
    for entry in entries:
        if not entry.get("available"):
            continue
        try:
            workflow, _bind, _spec = pipeline_workflows.load(entry)
        except ValueError as exc:
            entry["available"] = False
            entry["reason"] = str(exc)
            continue
        missing = pipeline_workflows.missing_nodes(workflow, object_info)
        if missing:
            entry["available"] = False
            entry["reason"] = (
                "本机 ComfyUI 缺少工作流用到的节点：" + "、".join(missing[:6])
                + ("…" if len(missing) > 6 else "")
                + "。先更新对应自定义节点，或改选别的文生图工作流。"
            )
    return ""


def _probe_ui_prompt(entries: list[dict[str, Any]], object_info: dict[str, Any] | None) -> None:
    """用户工作流：先转成 API 再看提示词有没有地方可写。

    转一次就能提前发现「文本节点是孤岛」这类工作流——不标出来，用户点生成才撞 400。
    只标注不封杀：转换失败或节点认不全时保持可选项，真正的判断留给生成时的具体报错。
    """
    if not entries or not isinstance(object_info, dict) or not object_info:
        return
    from app.workflow_convert import convert_ui_to_api, load_ui_workflow
    from app.full_episode import has_prompt_entry, prompt_entry_points
    for entry in entries:
        if not entry.get("available"):
            continue
        path = Path(entry["folder"]) / entry["workflow"]
        try:
            wf = convert_ui_to_api(load_ui_workflow(path), object_info)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # 转换失败的原因由生成接口报，不在列表里猜
        if has_prompt_entry(wf):
            entry["prompt_ready"] = True
            continue
        hints = prompt_entry_points(wf)
        entry["prompt_ready"] = False
        entry["detail"] = (
            "ComfyUI 用户工作流 · 提示词没有写入点"
            + (f"（有 {'、'.join(hints[:3])}，但没连到采样器）" if hints else "（没有文本节点）")
        )


def _cloud_entries() -> list[dict[str, Any]]:
    """云端候选项：只列真实配置过的，缺 Key / 缺地址就带原因标不可用。

    这里不替用户猜模型名——`default_model` 为空时把输入交给界面，由用户填。
    """
    out: list[dict[str, Any]] = []
    defaults = {"openai": "gpt-image-1", "minimax": "", "custom": ""}
    labels = {"openai": "OpenAI 图像（gpt-image）", "minimax": "MiniMax 图像", "custom": "自定义 OpenAI 兼容接口"}
    for provider_id in ("openai", "custom", "minimax"):
        try:
            cfg = workstation_bridge._provider_config(provider_id)
        except Exception:  # pragma: no cover - 配置表异常不该拖垮整页
            continue
        base = (cfg.get("base_url") or "").strip()
        secret = workstation_bridge._secret(provider_id)
        model = (cfg.get("default_model") or "").strip() or defaults[provider_id]
        available = True
        reason = ""
        if provider_id == "minimax":
            # MiniMax 的图像接口是 /v1/image_generation + 自有字段，不是 OpenAI 兼容格式。
            available = False
            reason = "MiniMax 官方图像接口不是 OpenAI 兼容格式，暂未适配；可改用「自定义 OpenAI 兼容接口」。"
        elif not base:
            available = False
            reason = "尚未填写接口地址；到「本地 / 云端引擎」里配置。"
        elif not secret and not _loopback(base):
            available = False
            reason = "尚未保存 API Key；到「本地 / 云端引擎」里配置。"
        elif not model:
            available = False
            reason = "尚未填写模型名（例如 gpt-image-1 / 供应商的图像模型 ID）。"
        out.append({
            "id": f"cloud:{provider_id}",
            "mode": "cloud",
            "kind": "provider",
            "provider_id": provider_id,
            "label": labels[provider_id],
            "model": model,
            "base_url": base,
            "detail": ("已配置：" + base) if base else "未配置接口地址",
            "available": available,
            "reason": reason,
            "needs_model": not bool((cfg.get("default_model") or "").strip()) and provider_id != "minimax",
        })
    for item in _PIPELINE_CLOUD_IMAGE:
        env = item["env"]
        has_key = bool(os.environ.get(env))
        out.append({
            "id": "cloud:" + item["slug"],
            "mode": "cloud",
            "kind": "planned",
            "provider_id": item["slug"],
            "label": item["label"],
            "model": "",
            "base_url": "",
            "detail": f"{item['vendor']} · {item['note']}",
            "available": False,
            "reason": (
                f"已检测到 {env}，但 {item['vendor']} 的图像接口还没接入（各家协议不同）。"
                "现在要用：到「本地 / 云端引擎 → 自定义兼容接口」填该厂商的 OpenAI 兼容端点与图像模型 ID，再回这里选「自定义 OpenAI 兼容接口」。"
                if has_key else
                f"未接入：{item['vendor']} 的图像适配器还没实现，也没有 {env}。"
                "要现在用，请把「本地 / 云端引擎 → 自定义兼容接口」指向该厂商的 OpenAI 兼容端点。"
            ),
            "needs_model": False,
        })
    return out


@router.get("/models")
def list_models() -> dict[str, Any]:
    """可选生成模型：本地 = 管线 05 声明的文生图 + ComfyUI 用户工作流；云端 = Provider + 规划中的厂商。

    顺序有讲究：管线条目排在最前，因为那是流程图里写明的「05 主力」；用户自己另存的
    ComfyUI 工作流跟在后面，仍可随时切过去。
    """
    folder, _manifest = pipeline_workflows.find_manifest()
    pipeline = _pipeline_raw()
    ui = _ui_entries()
    # 有本地条目才去问 ComfyUI 要节点清单：没有条目时白等 2.5 秒超时。
    object_info = None
    if pipeline or ui:
        try:
            object_info = quick_test.comfy_get("/object_info", timeout=2.5)
        except Exception:
            object_info = None
    comfy_note = _probe_pipeline(pipeline, object_info)
    _probe_ui_prompt(ui, object_info)
    local = pipeline + ui
    if not folder:
        checked = "；".join(str(p) for p in pipeline_workflows.candidate_dirs()[:4])
        pipeline_note = (
            "未找到管线目录（workflows\\manifest.json），管线里声明的文生图不会出现在列表里。"
            f"已查：{checked}。可用环境变量 80ERA_WORKFLOW_DIR 指定目录。"
        )
    else:
        pipeline_note = f"管线目录：{folder}"
    cloud = _cloud_entries()
    default = next((x["id"] for x in local if x["available"]), "") \
        or next((x["id"] for x in cloud if x["available"]), "")
    return {
        "local": local,
        "cloud": cloud,
        "default": default,
        "default_size": "1024x1536",
        "sizes": list(CLOUD_SIZES),
        "angles": [{"id": a, "label": ANGLE_LABELS[a]} for a in GENERATABLE_ANGLES],
        "pipeline": {"found": bool(folder), "dir": str(folder or ""), "note": pipeline_note},
        "comfy_note": comfy_note,
        "routing": {
            "rule": "05 分流：Q1 隐私或不可上云 → 本地；Q2 主角 / 反复出场角色定妆 → 云端；"
                    "Q3 交付级画质、复杂多人同框 → 云端；都没命中的背景、草案、占位 → 本地。",
            "local": "本地池：隐私敏感素材、背景纹理道具、草图占位、批量初筛——离线、不产生费用。",
            "cloud": "云端池：主角与核心配角定妆、关键场景与封面、高一致性画面——按次计费。",
        },
        "note": "本地走 ComfyUI 文生图工作流，不产生费用；云端每次调用都会计费，需勾选确认后再生成。"
                "规划中的厂商条目只做登记，未接入前不会替你发起调用。",
    }


# ---------------------------------------------------------------- 提示词


def build_prompt(asset: dict[str, Any], angle: str = "front", extra: str = "") -> str:
    """按资产卡拼提示词。顺序固定，方便同一角色多次生成出片可比。"""
    asset_type = str(asset.get("asset_type") or "character")
    attrs = asset.get("attributes") or {}
    intro = TYPE_INTRO.get(asset_type, TYPE_INTRO["character"])
    parts: list[str] = [intro]

    name = str(asset.get("name") or "").strip()
    code = str(asset.get("code") or "").strip()
    head = f"主体：{name}（{code}）" if code else f"主体：{name}"
    summary = re.sub(r"\s+", " ", str(asset.get("summary") or "")).strip()
    if summary:
        head += "。" + summary.rstrip("。")
    parts.append(head + "。")

    for key in FIELD_ORDER.get(asset_type, FIELD_ORDER["character"]):
        value = re.sub(r"\s+", " ", str(attrs.get(key) or "")).strip()
        if value:
            parts.append(f"{FLAT_FIELDS.get(key, key)}：{value.rstrip('。')}。")

    parts.append(ANGLE_PROMPTS.get(angle, ANGLE_PROMPTS["front"]))
    if asset_type == "character":
        parts.append("画面只出现一个人，不要多余角色。")
    if str(extra or "").strip():
        parts.append(str(extra).strip())
    return "".join(parts)


def build_negative(asset: dict[str, Any], extra: str | None = None) -> str:
    """全局负面词 + 这张卡自己的禁用提示（策略为「不干预」时不并入）。"""
    if extra is not None and str(extra).strip():
        return str(extra).strip()
    attrs = asset.get("attributes") or {}
    avoid: list[str] = []
    if visual_assets.normalize_consistency(attrs.get("consistency")) != "off":
        avoid = visual_assets.asset_avoid(attrs.get("avoid"))
    return BASE_NEGATIVE + ("，" + "，".join(avoid) if avoid else "")


# ---------------------------------------------------------------- 生成


def _sniff_ext(data: bytes) -> tuple[str, str]:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return ".png", "image/png"


def _store_bytes(data: bytes) -> tuple[str, str]:
    """落盘 + 登记 media_assets，返回 (media_id, url)。与上传接口共用同一媒体目录。"""
    if not data:
        raise HTTPException(502, "生成服务返回了空文件")
    ext, mime = _sniff_ext(data)
    media_id = "ap-" + uuid.uuid4().hex[:12]
    stored = f"{media_id}{ext}"
    target = Path(MEDIA_ROOT) / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    with connect() as con:
        con.execute(
            "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (media_id, "定妆图" + ext, stored, mime, len(data), "asset-portrait", now()),
        )
    return media_id, f"/media/{stored}"


def _snap(value: float, step: int = 16, minimum: int = 256) -> int:
    return max(minimum, int(round(value / step)) * step)


def _local_generate(workflow_name: str, prompt: str, negative: str,
                    width: int, height: int, run_id: str) -> bytes:
    """跑一次本机文生图工作流，返回图片字节。每一步失败都带明确原因。"""
    from app.workflow_convert import convert_ui_to_api, load_ui_workflow, validate_api_workflow
    from app.full_episode import _inject_prompt, prompt_entry_points
    from app.trial_production import _workflow_has_text

    path = Path(quick_test.COMFY_WF_DIR) / workflow_name
    if not path.is_file():
        raise HTTPException(400, f"文生图工作流不存在：{path}")

    try:
        object_info = quick_test.comfy_get("/object_info", timeout=25)
    except Exception as exc:
        raise HTTPException(
            503, f"本机 ComfyUI 不可达：{quick_test.COMFY_URL}（{type(exc).__name__}）。请先启动 ComfyUI 再生成。"
        ) from exc

    try:
        wf = convert_ui_to_api(load_ui_workflow(path), object_info)
    except Exception as exc:
        raise HTTPException(400, f"工作流读取失败：{str(exc)[:400]}") from exc
    problems = validate_api_workflow(wf)
    if problems:
        raise HTTPException(400, "工作流校验失败：" + "; ".join(problems[:3]))

    wf = _inject_prompt(wf, prompt, negative, width, height, abs(hash(run_id)) % 100000, run_id)
    for node in wf.values():
        cls = str(node.get("class_type") or "")
        inputs = node.setdefault("inputs", {})
        # 不同模型的 latent 节点名字不一样（EmptyLatentImage / EmptySD3LatentImage / …），
        # 只改 EmptyLatentImage 会让别的模型一直按工作流里写死的尺寸出图。
        if "LatentImage" in cls and "width" in inputs and "height" in inputs:
            inputs["width"] = int(width)
            inputs["height"] = int(height)
    if not _workflow_has_text(wf, prompt):
        # 认得的入口已经从「KSampler 正向」扩到 guider 链与直写 prompt 的节点，
        # 还写不进去，就把这份工作流里实际有的文本节点列出来，用户才能对着改。
        hints = prompt_entry_points(wf)
        found = ("这份工作流里有文本节点（" + "、".join(hints[:4]) + "），"
                 "但没有一条通到采样器的提示词入口。"
                 if hints else "这份工作流里没有任何文本输入节点。")
        raise HTTPException(
            400, f"提示词写不进这份工作流（{workflow_name}）：" + found
                 + "请换一份文生图工作流"
                 "（管线里的 Qwen-Image，或带 KSampler 正/负向连线的 z-image文生图.json），"
                 "或者在 ComfyUI 里把文本节点接到采样器上再导出 API 格式。"
        )

    try:
        result = quick_test.comfy_run(wf, run_id, timeout_seconds=600)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"本机生成失败：{str(exc)[:600]}") from exc

    image = next((f for f in result.get("files", []) if f.get("kind") in ("images", "gifs")), None)
    if not image:
        raise HTTPException(502, "工作流执行完成但没有产出图片")
    return Path(image["path"]).read_bytes()


def _pipeline_entry(model_id: str) -> dict[str, Any]:
    """按 model_id 找回管线条目。找不到就报 400，不拿别的模型凑数。"""
    for entry in _pipeline_raw():
        if entry["id"] == model_id:
            return entry
    raise HTTPException(400, "未知的管线工作流：" + (model_id or "空"))


def _pipeline_generate(entry: dict[str, Any], prompt: str, negative: str,
                       width: int, height: int, run_id: str) -> bytes:
    """跑一次管线声明的 API 格式工作流。

    与 UI 工作流那条路的区别：这里不做 UI→API 转换，参数靠同目录的 `.bind.json`
    写进指定节点的 inputs。没有绑定文件就没法把提示词送进去，直接说清楚。
    """
    from app.workflow_convert import validate_api_workflow
    from app.trial_production import _workflow_has_text

    try:
        workflow, bind, spec = pipeline_workflows.load(entry)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not bind:
        raise HTTPException(
            400, f"工作流缺少参数绑定：{entry.get('folder')}\\{entry.get('workflow')} 旁边没有 .bind.json。"
                 "没有绑定就无法写入提示词，请补上绑定文件再生成。"
        )

    try:
        object_info = quick_test.comfy_get("/object_info", timeout=25)
    except Exception as exc:
        raise HTTPException(
            503, f"本机 ComfyUI 不可达：{quick_test.COMFY_URL}（{type(exc).__name__}）。请先启动 ComfyUI 再生成。"
        ) from exc
    missing = pipeline_workflows.missing_nodes(workflow, object_info)
    if missing:
        raise HTTPException(
            400, "本机 ComfyUI 缺少工作流用到的节点：" + "、".join(missing[:6])
                 + "（先更新对应自定义节点，或改选别的文生图工作流）"
        )

    wf, _skipped = pipeline_workflows.apply_params(
        workflow, bind, spec, prompt, negative, width, height, abs(hash(run_id)) % 100000, run_id,
    )
    problems = validate_api_workflow(wf)
    if problems:
        raise HTTPException(400, "工作流校验失败：" + "; ".join(problems[:3]))
    if not _workflow_has_text(wf, prompt):
        raise HTTPException(
            400, f"提示词没有写进工作流（{entry.get('workflow')}）。"
                 "请检查 .bind.json 里 prompt 指向的节点/输入名是否与工作流一致。"
        )

    try:
        result = quick_test.comfy_run(wf, run_id, timeout_seconds=900)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"本机生成失败：{str(exc)[:600]}") from exc

    image = next((f for f in result.get("files", []) if f.get("kind") in ("images", "gifs")), None)
    if not image:
        raise HTTPException(502, "工作流执行完成但没有产出图片")
    return Path(image["path"]).read_bytes()


def _pipeline_size(entry: dict[str, Any], project_size: dict[str, Any]) -> tuple[int, int]:
    """按项目画幅取管线声明里的尺寸，再对齐到它要求的步长。"""
    sizes = entry.get("sizes") if isinstance(entry.get("sizes"), dict) else {}
    aspect = str(project_size.get("aspect_ratio") or "")
    pair = sizes.get(aspect)
    if isinstance(pair, list) and len(pair) == 2:
        width, height = int(pair[0]), int(pair[1])
    else:
        width, height = int(project_size["width"]), int(project_size["height"])
    snap = int(entry.get("snap") or 16)
    return _snap(width, snap), _snap(height, snap)


def _download(url: str, timeout: int = 120) -> bytes:
    """只允许 https 或本机回环：云端返回的地址不跟着跳到别处。"""
    if not (url.startswith("https://") or _loopback(url)):
        raise HTTPException(502, "云端返回的图片地址不是 https，已拒绝下载")
    request = urllib.request.Request(url, headers={"User-Agent": "80era-personal/0.56"})
    with quick_test._opener().open(request, timeout=timeout) as response:
        data = response.read(MAX_CLOUD_BYTES + 1)
    if len(data) > MAX_CLOUD_BYTES:
        raise HTTPException(502, "云端返回的图片超过 64 MB，已中止")
    return data


def _cloud_generate(provider_id: str, model: str, prompt: str, size: str,
                    run_id: str) -> bytes:
    """OpenAI 兼容的 /images/generations。失败时把供应商原文带回来，别翻译掉。"""
    if provider_id == "minimax":
        raise HTTPException(400, "MiniMax 官方图像接口不是 OpenAI 兼容格式，暂未适配")
    cfg = workstation_bridge._provider_config(provider_id)
    base = (cfg.get("base_url") or "").strip().rstrip("/")
    secret = workstation_bridge._secret(provider_id)
    if not base:
        raise HTTPException(400, f"{provider_id} 尚未配置接口地址")
    if not secret and not _loopback(base):
        raise HTTPException(400, f"{provider_id} 尚未保存 API Key")
    model = (model or cfg.get("default_model") or "").strip()
    if not model:
        raise HTTPException(400, "请填写云端模型名（例如 gpt-image-1）")

    body = {"model": model, "prompt": prompt, "n": 1, "size": size}
    request = urllib.request.Request(
        base + "/images/generations",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "80era-personal/0.56",
            **({"Authorization": f"Bearer {secret}"} if secret else {}),
        },
    )
    try:
        with quick_test._opener().open(request, timeout=180) as response:
            raw = response.read(MAX_CLOUD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = exc.read(4000).decode("utf-8", errors="replace")
        raise HTTPException(
            502, f"云端生成失败（HTTP {exc.code}）：{detail[:800] or exc.reason}"
        ) from exc
    except Exception as exc:
        raise HTTPException(502, f"云端生成失败：{type(exc).__name__}: {str(exc)[:400]}") from exc
    if len(raw) > MAX_CLOUD_BYTES:
        raise HTTPException(502, "云端返回内容超过 64 MB，已中止")

    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(502, "云端返回的不是 JSON，无法解析图片") from exc
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        message = payload.get("error", payload) if isinstance(payload, dict) else payload
        raise HTTPException(502, "云端没有返回图片：" + json.dumps(message, ensure_ascii=False)[:600])

    item = items[0] if isinstance(items[0], dict) else {}
    if item.get("b64_json"):
        try:
            return base64.b64decode(item["b64_json"])
        except Exception as exc:  # pragma: no cover - 供应商脏数据
            raise HTTPException(502, "云端返回的 b64 图片无法解码") from exc
    if item.get("url"):
        return _download(str(item["url"]))
    raise HTTPException(502, "云端返回结构里没有 b64_json 也没有 url")


# ---------------------------------------------------------------- 接口


class GenerateRequest(BaseModel):
    mode: Literal["local", "cloud"]
    model_id: str = Field(default="", max_length=200)
    angle: str = Field(default="front", max_length=20)
    prompt: str | None = Field(default=None, max_length=4000)
    negative: str | None = Field(default=None, max_length=2000)
    size: str = Field(default="", max_length=20)
    apply: Literal["none", "cover", "ref"] = "none"
    cloud_model: str = Field(default="", max_length=120)
    confirm_cloud: bool = False


def _has_image(media_id: str) -> bool:
    if not media_id:
        return False
    with connect() as con:
        return bool(con.execute("SELECT 1 FROM asset_images WHERE media_id=?", (media_id,)).fetchone())


def _asset_or_404(asset_id: str) -> dict[str, Any]:
    try:
        return visual_assets.get_asset(asset_id)["asset"]
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        raise HTTPException(404, "资产不存在：" + asset_id) from exc


def _picture_asset(asset_id: str) -> dict[str, Any]:
    """音色 / 配乐这类音频资产没有「定妆图」：直接说清楚，别拿角色的提示词套上去出一张人物照。"""
    asset = _asset_or_404(asset_id)
    if str(asset.get("asset_type") or "") == "audio":
        raise HTTPException(400, "音频资产（音色 / 配乐 / 音效）没有定妆图，请在资产设定里填写音色与使用说明。")
    return asset


def _job_dict(row) -> dict[str, Any]:
    item = dict(row)
    item["angle_label"] = ANGLE_LABELS.get(item.get("angle"), "正面")
    return item


def _refs_for_record(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    """记进图片档案的「参考图」：只存地址和角度，不存本地路径。

    路径会随数据目录搬家失效；地址是稳定的，取图时再解析。
    """
    return [
        {"url": img["url"], "angle": img.get("angle") or "", "note": img.get("note") or ""}
        for img in normalize_ref_images(attrs.get("ref_images"))[:MAX_RECORDED_REFS]
        if img.get("url")
    ]


def _sync_front(attrs: dict[str, Any], url: str) -> None:
    """换定妆图时把参考图组里的「正面」一起换掉。

    不做这一步会出现最难受的状态：界面显示的是新定妆图，工作流还在喂旧正面图，
    脸照样漂，而且从页面上看不出来。
    """
    images = normalize_ref_images(attrs.get("ref_images"))
    if not images or not any(x.get("angle") == "front" for x in images):
        return  # 没有正面图时，reference_images() 会自动拿封面当正面，不需要写
    replaced = False
    out: list[dict[str, Any]] = []
    for image in images:
        if image.get("url") == url:
            continue
        if image.get("angle") == "front" and not replaced:
            out.append({"url": url, "angle": "front", "note": "AI 生成"})
            replaced = True
        else:
            out.append(image)
    attrs["ref_images"] = out



@router.get("/{asset_id}/prompt")
def prompt_preview(asset_id: str, angle: str = Query(default="front"), extra: str = "") -> dict[str, Any]:
    """给界面看的提示词正文：与生成时同一段代码算出来，避免前后端各写一套。"""
    if angle not in GENERATABLE_ANGLES:
        raise HTTPException(400, "只支持预览正面 / 45° / 侧面三张的提示词：" + angle)
    asset = _picture_asset(asset_id)
    return {
        "angle": angle,
        "angle_label": ANGLE_LABELS[angle],
        "prompt": build_prompt(asset, angle, extra),
        "negative": build_negative(asset),
    }


@router.get("/{asset_id}/history")
def history(asset_id: str, limit: int = Query(default=12, ge=1, le=60)) -> dict[str, Any]:
    _asset_or_404(asset_id)
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM asset_portrait_jobs WHERE asset_id=? ORDER BY created_at DESC LIMIT ?",
            (asset_id, limit),
        ).fetchall()
    return {"items": [_job_dict(r) for r in rows]}


@router.post("/{asset_id}/generate")
def generate(asset_id: str, body: GenerateRequest) -> dict[str, Any]:
    """生成一张（单角度）。多角度由界面顺序发起，进度能一格一格显示。"""
    if body.angle not in GENERATABLE_ANGLES:
        raise HTTPException(400, "只支持生成正面 / 45° / 侧面三张（其余角度请手动补图）")
    asset = _picture_asset(asset_id)
    if asset.get("status") == "locked" and body.apply != "none":
        raise HTTPException(409, "资产已锁定，生成的图不能直接写入。请先解锁，或先生成但不写入。")
    if body.mode == "cloud" and not body.confirm_cloud:
        raise HTTPException(400, "云端生成会产生调用费用，请先勾选确认再生成。")

    project_id = asset.get("project_id") or ""
    spec = project_spec.resolve_size(project_id)
    prompt = (body.prompt or "").strip() or build_prompt(asset, body.angle)
    negative = (body.negative or "").strip() or build_negative(asset)
    run_id = "portrait-" + uuid.uuid4().hex[:10]

    if body.mode == "local":
        if body.model_id.startswith("local:pipeline:"):
            entry = _pipeline_entry(body.model_id)
            if not entry.get("available"):
                raise HTTPException(400, entry.get("reason") or ("管线工作流不可用：" + body.model_id))
            width, height = _pipeline_size(entry, spec)
            size = f"{width}x{height}"
            data = _pipeline_generate(entry, prompt, negative, width, height, run_id)
            model_id = entry["id"]
            model_label = entry["label"]
            workflow = entry["workflow"]
        else:
            workflow = body.model_id[len("local:"):] if body.model_id.startswith("local:") else body.model_id
            workflow = workflow or quick_test.T2I_WORKFLOW
            model_label = Path(workflow).stem
            width = _snap(spec["width"])
            height = _snap(spec["height"])
            size = f"{width}x{height}"
            data = _local_generate(workflow, prompt, negative, width, height, run_id)
            model_id = "local:" + workflow
    else:
        provider_id = body.model_id[len("cloud:"):] if body.model_id.startswith("cloud:") else body.model_id
        if provider_id not in ("openai", "minimax", "custom"):
            planned = next((x["label"] for x in _PIPELINE_CLOUD_IMAGE if x["slug"] == provider_id), "")
            if planned:
                raise HTTPException(
                    400, f"{planned} 的图像接口还没接入，不会替你发起调用。"
                         "要用的话，把「本地 / 云端引擎 → 自定义兼容接口」指向该厂商的 OpenAI 兼容端点。"
                )
            raise HTTPException(400, "未知的云端 Provider：" + (provider_id or "空"))
        size = body.size if re.fullmatch(r"\d{3,4}x\d{3,4}", body.size or "") else \
            ASPECT_TO_CLOUD.get(str(spec.get("aspect_ratio") or ""), "1024x1536")
        data = _cloud_generate(provider_id, body.cloud_model, prompt, size, run_id)
        model_id = "cloud:" + provider_id
        model_label = (body.cloud_model or workstation_bridge._provider_config(provider_id).get("default_model")
                       or provider_id)

    media_id, url = _store_bytes(data)
    applied = "none"
    updated_asset: dict[str, Any] | None = None
    # 生成出来的图先建档、但一律 pending：审核是人工动作，程序不替用户判定。
    image = asset_images.record_image(
        url=url, asset_type=str(asset.get("asset_type") or "character"),
        asset_id=asset_id, project_id=project_id or "",
        subject_name=str(asset.get("name") or ""),
        media_id=media_id, filename=url.rsplit("/", 1)[-1],
        role=body.angle, source="generate", model_id=model_id, model_label=model_label,
        prompt=prompt, negative=negative, ref_images=_refs_for_record(asset.get("attributes") or {}),
        note=f"{ANGLE_LABELS[body.angle]} · {model_label}",
    )

    if body.apply != "none":
        attrs = dict(asset.get("attributes") or {})
        if body.apply == "ref":
            images = normalize_ref_images(attrs.get("ref_images"))
            images = [x for x in images if x.get("url") != url]
            images.append({"url": url, "angle": body.angle, "note": "AI 生成"})
            attrs["ref_images"] = images
        else:
            _sync_front(attrs, url)
        # 走同一套更新入口：内容变化才产生新版本，锁定资产在 update_asset 里再拦一次。
        result = visual_assets.update_asset(
            asset_id,
            visual_assets.AssetUpdate(
                attributes=attrs,
                cover_url=url if body.apply == "cover" else None,
                version_note=f"AI 生成定妆图（{ANGLE_LABELS[body.angle]} · {model_label}）",
            ),
        )
        updated_asset = result["asset"]
        applied = body.apply
        # 写入封面/参考图后，把这一张标成当前图，并补登记更新后新出现的图
        # （比如「另存为参考图」会把旧正面图从封面位置挤下来，那张也得有档案）。
        if body.apply == "cover":
            # 只有设成封面才是「当前图」；加参考图不改封面。
            asset_images.mark_current(media_id, role=body.angle)
        asset_images.sync_from_asset(asset_id)

    ts = now()
    job_id = "apj-" + uuid.uuid4().hex[:12]
    with connect() as con:
        con.execute(
            "INSERT INTO asset_portrait_jobs(id,asset_id,project_id,mode,model_id,model_label,angle,"
            "prompt,negative,size,media_id,url,applied,status,error,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, asset_id, project_id, body.mode, model_id, model_label, body.angle,
             prompt, negative, size, media_id, url, applied, "succeeded", "", ts),
        )
        row = con.execute("SELECT * FROM asset_portrait_jobs WHERE id=?", (job_id,)).fetchone()
    return {"job": _job_dict(row), "asset": updated_asset, "image": image}


class ApplyRequest(BaseModel):
    apply: Literal["cover", "ref"]
    angle: str = Field(default="front", max_length=20)


@router.post("/jobs/{job_id}/apply")
def apply_job(job_id: str, body: ApplyRequest) -> dict[str, Any]:
    """把历史里某一张挂到资产上。生成时选了「只生成」，之后还能回填。"""
    if body.angle not in ANGLE_ORDER:
        raise HTTPException(400, "angle 不合法：" + body.angle)
    with connect() as con:
        job = con.execute("SELECT * FROM asset_portrait_jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "生成记录不存在：" + job_id)
    if not job["url"]:
        raise HTTPException(400, "这条记录没有可用的产物")
    asset = _asset_or_404(job["asset_id"])
    if asset.get("status") == "locked":
        raise HTTPException(409, "资产已锁定，不能写入定妆图。请先解锁。")

    attrs = dict(asset.get("attributes") or {})
    if body.apply == "ref":
        images = normalize_ref_images(attrs.get("ref_images"))
        images = [x for x in images if x.get("url") != job["url"]]
        images.append({"url": job["url"], "angle": body.angle, "note": "AI 生成"})
        attrs["ref_images"] = images
    else:
        _sync_front(attrs, job["url"])
    result = visual_assets.update_asset(
        asset["id"],
        visual_assets.AssetUpdate(
            attributes=attrs,
            cover_url=job["url"] if body.apply == "cover" else None,
            version_note=f"采用 AI 生成的定妆图（{ANGLE_LABELS[body.angle]}）",
        ),
    )
    with connect() as con:
        con.execute("UPDATE asset_portrait_jobs SET applied=? WHERE id=?", (body.apply, job_id))
    # 回填时如果这张图还没有档案（老生成记录），这里补登记；再把它标成当前图。
    if not _has_image(str(job["media_id"] or "")):
        asset_images.record_image(
            url=job["url"], asset_type=str(asset.get("asset_type") or "character"),
            asset_id=asset["id"], project_id=str(asset.get("project_id") or ""),
            subject_name=str(asset.get("name") or ""),
            media_id=str(job["media_id"] or ""), filename=str(job["url"]).rsplit("/", 1)[-1],
            role=body.angle, source="adopt", model_id=str(job["model_id"] or ""),
            model_label=str(job["model_label"] or ""), prompt=str(job["prompt"] or ""),
            negative=str(job["negative"] or ""),
            ref_images=_refs_for_record(asset.get("attributes") or {}),
            note="从生成历史采用", image_id="ai-" + job_id,
        )
    if body.apply == "cover":
        asset_images.mark_current(str(job["media_id"] or ""), role=body.angle)
    asset_images.sync_from_asset(asset["id"])
    return {"asset": result["asset"], "version_no": result["version_no"], "applied": body.apply}
