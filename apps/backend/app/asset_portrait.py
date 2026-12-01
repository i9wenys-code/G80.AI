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
from app import project_spec, visual_assets, quick_test, workstation_bridge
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


def _cloud_entries() -> list[dict[str, Any]]:
    """云端候选项：只列真实配置过的，缺 Key / 缺地址就带原因标不可用。

    这里不替用户猜模型名——`default_model` 为空时把输入交给界面，由用户填。
    """
    out: list[dict[str, Any]] = []
    defaults = {"openai": "gpt-image-1", "minimax": "", "custom": ""}
    labels = {"openai": "OpenAI 图像", "minimax": "MiniMax 图像", "custom": "自定义 OpenAI 兼容接口"}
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
            "provider_id": provider_id,
            "label": labels[provider_id],
            "model": model,
            "base_url": base,
            "available": available,
            "reason": reason,
            "needs_model": not bool((cfg.get("default_model") or "").strip()) and provider_id != "minimax",
        })
    return out


@router.get("/models")
def list_models() -> dict[str, Any]:
    """可选生成模型：本地是 ComfyUI 工作流，云端是已配置的 Provider。"""
    workflows = _local_workflows()
    local: list[dict[str, Any]] = []
    for path in workflows:
        local.append({
            "id": "local:" + path.name,
            "mode": "local",
            "workflow": path.name,
            "label": path.stem,
            "available": True,
            "reason": "",
        })
    if not local:
        folder = Path(quick_test.COMFY_WF_DIR)
        local.append({
            "id": "local:" + quick_test.T2I_WORKFLOW,
            "mode": "local",
            "workflow": quick_test.T2I_WORKFLOW,
            "label": Path(quick_test.T2I_WORKFLOW).stem,
            "available": False,
            "reason": f"未找到文生图工作流：{folder / quick_test.T2I_WORKFLOW}（可在 ComfyUI 里另存一份 API 工作流）",
        })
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
        "note": "本地走 ComfyUI 文生图工作流，不产生费用；云端每次调用都会计费，需勾选确认后再生成。",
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
    from app.full_episode import _inject_prompt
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
        raise HTTPException(
            400, "工作流里找不到可写提示词的节点（没有 KSampler 的正/负向连线）。"
                 "请换一份 API 格式的文生图工作流。"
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


def _asset_or_404(asset_id: str) -> dict[str, Any]:
    try:
        return visual_assets.get_asset(asset_id)["asset"]
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        raise HTTPException(404, "资产不存在：" + asset_id) from exc


def _job_dict(row) -> dict[str, Any]:
    item = dict(row)
    item["angle_label"] = ANGLE_LABELS.get(item.get("angle"), "正面")
    return item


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
    asset = _asset_or_404(asset_id)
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
    asset = _asset_or_404(asset_id)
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
    return {"job": _job_dict(row), "asset": updated_asset}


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
    return {"asset": result["asset"], "version_no": result["version_no"], "applied": body.apply}
