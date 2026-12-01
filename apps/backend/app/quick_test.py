"""5 秒测试片一键闭环（个人自用版主文档下一阶段优先级第 5 项）。

链路：文生图(ComfyUI) → 配音(ComfyUI Qwen3-TTS, 可选) → FFmpeg 合成 5 秒可播放 MP4。
设计原则：
- 全程真实调用，不伪造产物；任一步失败即返回明确错误和已完成步骤。
- 每步产物落盘 + 登记 media_assets 表，返回 media_id 与可访问 URL。
- 不依赖 Worker 队列（Worker 产物不回流 media_assets，闭环会断），短流程同步编排。
- 图生视频(Wan)作为可选增强端点，模型加载慢，默认不走，避免拖慢主闭环。
"""
from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, now

router = APIRouter(prefix="/api/v1/quick-test", tags=["quick-test"])

COMFY_URL = os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
OUTPUT_ROOT = DATA_ROOT / "quicktest"
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
MEDIA_ROOT = DATA_ROOT / "media_uploads"
MEDIA_ROOT.mkdir(parents=True, exist_ok=True)

# 工作流模板目录（本机 ComfyUI 用户工作流）
COMFY_WF_DIR = Path(os.environ.get(
    "80ERA_COMFY_WORKFLOW_DIR",
    r"D:/ComfyUI/user/default/workflows",
))
T2I_WORKFLOW = os.environ.get("80ERA_T2I_WORKFLOW", "z-image文生图.json")

# ffmpeg 自动探测：环境变量 > 本机已知路径 > PATH
def _find_ffmpeg(name: str) -> str:
    override = os.environ.get("FFMPEG_EXECUTABLE" if name == "ffmpeg" else "FFPROBE_EXECUTABLE")
    if override and Path(override).is_file():
        return override
    for base in (r"D:/python_80era/ffmpeg/bin", r"D:/_python_backup/ffmpeg_extract/ffmpeg-9.1-essentials_build/bin"):
        candidate = Path(base) / (name + ".exe")
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    return found or name


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def comfy_get(path: str, timeout: int = 25) -> dict:
    return json.load(_opener().open(COMFY_URL + path, timeout=timeout))


def comfy_post(path: str, data: dict, timeout: int = 25) -> dict:
    req = urllib.request.Request(
        COMFY_URL + path,
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return json.load(_opener().open(req, timeout=timeout))


def comfy_download(info: dict, target: Path) -> Path:
    params = urllib.parse.urlencode({
        "filename": info["filename"],
        "subfolder": info.get("subfolder", ""),
        "type": info.get("type", "output"),
    })
    req = urllib.request.Request(COMFY_URL + "/view?" + params)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _opener().open(req, timeout=120) as resp, target.open("wb") as out:
        out.write(resp.read())
    return target


_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
_GIF_EXTS = {".gif", ".webp"}
_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}


def _guess_kind(ext: str, fallback: str) -> str:
    low = (ext or "").lower()
    if low in _VIDEO_EXTS:
        return "videos"
    if low in _GIF_EXTS:
        return "gifs"
    if low in _AUDIO_EXTS:
        return "audio"
    return fallback


from app.compute_serial import serialized
from app.comfy_memory import commit_headroom_bytes as _commit_headroom_bytes
from app.comfy_memory import release_comfy_models_if_commit_low as _release_comfy_models_if_commit_low


@serialized('comfy','图像／视频／声音工作流')
def comfy_run(api_workflow: dict, run_id: str, timeout_seconds: int = 300,
              output_root: str | Path | None = None) -> dict:
    """提交 API 工作流并等结果，下载产物。返回 {prompt_id, files:[{path, kind, name}]}。

    output_root 可选：6 镜整集等长任务按 Job 隔离产物；默认仍写入 quicktest 目录，
    保持既有 5 秒闭环调用方不变。
    """
    _release_comfy_models_if_commit_low(COMFY_URL)
    root = Path(output_root) if output_root is not None else OUTPUT_ROOT
    submitted = comfy_post("/prompt", {
        "prompt": api_workflow,
        "client_id": "80era-quicktest-" + run_id,
    })
    prompt_id = submitted.get("prompt_id")
    if not prompt_id:
        raise RuntimeError("ComfyUI 未返回 prompt_id：" + json.dumps(submitted, ensure_ascii=False)[:300])
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        history = comfy_get("/history/" + urllib.parse.quote(prompt_id, safe=""))
        item = history.get(prompt_id)
        if item:
            status = item.get("status", {}) or {}
            if status.get("status_str") == "error":
                msg = ""
                for m in status.get("messages", []) or []:
                    if isinstance(m, list) and m and m[0] == "execution_error" and len(m) > 1:
                        msg = str(m[1].get("exception_message", ""))[:600]
                        break
                raise RuntimeError("ComfyUI 工作流失败：" + (msg or json.dumps(status, ensure_ascii=False)[:600]))
            files: list[dict] = []
            for node_id, node in (item.get("outputs") or {}).items():
                for kind in ("images", "gifs", "videos", "audio"):
                    for index, info in enumerate(node.get(kind, []) or []):
                        ext = Path(info.get("filename", "output.bin")).suffix or (".wav" if kind == "audio" else ".png")
                        # SaveVideo 的产物在 /history 里挂在 images 键下，
                        # 只按键名判类型会把 mp4 当成图片，调用方拿不到视频。
                        kind = _guess_kind(ext, kind)
                        target = root / run_id / f"node-{node_id}-{kind}-{index}{ext}"
                        comfy_download(info, target)
                        files.append({"path": str(target), "kind": kind, "name": target.name})
            if files:
                return {"prompt_id": prompt_id, "files": files}
            if status.get("completed"):
                raise RuntimeError("ComfyUI 执行完成但没有可下载产物")
        time.sleep(1.5)
    raise TimeoutError(f"ComfyUI 工作流超时（{timeout_seconds}s），prompt_id={prompt_id}")


def _mime(path: str) -> str:
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def register_media(path: str, purpose: str, filename: str | None = None) -> str:
    """产物登记到 media_assets，同时复制到媒体根以便 /media 静态访问。返回 media_id。"""
    src = Path(path)
    mid = "qt-" + uuid.uuid4().hex[:12]
    stored = f"{mid}-{src.name}"
    target = MEDIA_ROOT / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)
    with connect() as con:
        con.execute(
            "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (mid, filename or src.name, stored, _mime(str(src)), src.stat().st_size, purpose, now()),
        )
    return mid


class QuickTestRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000,
                        description="画面提示词")
    voice_text: str | None = Field(default=None, max_length=500,
                                   description="配音文本；为空则跳过配音")
    voice_instruct: str = "清晰自然的普通话女声"
    duration_sec: int = Field(default=5, ge=2, le=30)
    width: int = Field(default=512, ge=256, le=1920)
    height: int = Field(default=512, ge=256, le=1920)
    fps: int = Field(default=24, ge=8, le=60)
    with_voice: bool = Field(default=True, description="是否生成配音")


@router.get("/capabilities")
def capabilities() -> dict:
    """如实报告本机能力，不虚构。"""
    comfy_ok = False
    version = None
    try:
        stats = comfy_get("/system_stats", timeout=6)
        version = stats.get("system", {}).get("comfyui_version")
        comfy_ok = True
    except Exception:
        pass
    object_info_ok = False
    tts_available = False
    t2i_available = (COMFY_WF_DIR / T2I_WORKFLOW).is_file()
    if comfy_ok:
        try:
            oi = comfy_get("/object_info", timeout=25)
            object_info_ok = bool(oi)
            tts_available = "FB_Qwen3TTSVoiceDesign" in oi
        except Exception:
            pass
    return {
        "comfyui": {"reachable": comfy_ok, "url": COMFY_URL, "version": version,
                    "object_info_ok": object_info_ok},
        "text_to_image": {"available": t2i_available, "workflow": T2I_WORKFLOW},
        "tts": {"available": tts_available, "provider": "ComfyUI Qwen3-TTS (1.7B VoiceDesign)",
                "note": "本机无 Piper；配音走 ComfyUI Qwen3-TTS"},
        "ffmpeg": {"executable": _find_ffmpeg("ffmpeg"), "available": Path(_find_ffmpeg("ffmpeg")).is_file()},
        "note": "所有能力均来自本机真实探测，未配置即报不可用。",
    }


@router.post("/run")
def run_quick_test(req: QuickTestRequest) -> dict:
    """一键跑 5 秒测试片：文生图 → 配音 → FFmpeg 合成。"""
    run_id = "run-" + uuid.uuid4().hex[:10]
    steps: list[dict] = []
    t0 = time.time()

    # 0) 前置探测
    caps = capabilities()
    if not caps["comfyui"]["reachable"]:
        return {"run_id": run_id, "status": "failed", "steps": steps,
                "error": f"ComfyUI 不可达：{COMFY_URL}", "elapsed_sec": round(time.time() - t0, 1)}
    if not caps["text_to_image"]["available"]:
        return {"run_id": run_id, "status": "failed", "steps": steps,
                "error": f"文生图工作流不存在：{COMFY_WF_DIR / T2I_WORKFLOW}", "elapsed_sec": round(time.time() - t0, 1)}
    if not caps["ffmpeg"]["available"]:
        return {"run_id": run_id, "status": "failed", "steps": steps,
                "error": f"FFmpeg 不可用：{caps['ffmpeg']['executable']}", "elapsed_sec": round(time.time() - t0, 1)}

    # 1) 文生图
    try:
        from app.workflow_convert import load_ui_workflow, convert_ui_to_api, patch_latent_size, validate_api_workflow
        ui = load_ui_workflow(COMFY_WF_DIR / T2I_WORKFLOW)
        oi = comfy_get("/object_info", timeout=25)
        wf = convert_ui_to_api(ui, oi)
        problems = validate_api_workflow(wf)
        if problems:
            raise RuntimeError("工作流转换校验失败：" + "; ".join(problems[:3]))
        wf = patch_latent_size(wf, req.width, req.height)
        # 注入提示词：找正向 CLIPTextEncode（被 KSampler.positive 引用，且 text 非负面词）
        ksampler = next((n for n in wf.values() if n.get("class_type") == "KSampler"), None)
        if ksampler:
            pos_ref = ksampler["inputs"].get("positive")
            if isinstance(pos_ref, list) and len(pos_ref) == 2 and str(pos_ref[0]) in wf:
                wf[str(pos_ref[0])]["inputs"]["text"] = req.prompt
        result = comfy_run(wf, run_id, timeout_seconds=300)
        img = next((f for f in result["files"] if f["kind"] in ("images", "gifs")), None)
        if not img:
            raise RuntimeError("文生图没有产出图片产物")
        img_id = register_media(img["path"], "quicktest-image", "测试片画面.png")
        steps.append({"name": "text_to_image", "status": "ok", "media_id": img_id,
                      "url": f"/api/v1/media/{img_id}", "file": img["name"]})
        image_path = img["path"]
    except Exception as exc:
        steps.append({"name": "text_to_image", "status": "failed", "error": str(exc)[:800]})
        return {"run_id": run_id, "status": "failed", "steps": steps,
                "error": "文生图失败：" + str(exc)[:800], "elapsed_sec": round(time.time() - t0, 1)}

    # 2) 配音（可选，ComfyUI Qwen3-TTS）
    audio_path: str | None = None
    if req.with_voice and req.voice_text:
        if not caps["tts"]["available"]:
            steps.append({"name": "tts", "status": "skipped",
                          "reason": "本机 ComfyUI 未提供 Qwen3-TTS VoiceDesign 节点"})
        else:
            try:
                tts_wf = {
                    "1": {"class_type": "FB_Qwen3TTSVoiceDesign", "inputs": {
                        "text": req.voice_text, "instruct": req.voice_instruct,
                        "model_choice": "1.7B", "device": "auto", "precision": "bf16",
                        "language": "Chinese",
                    }},
                    "2": {"class_type": "SaveAudio", "inputs": {
                        "audio": ["1", 0], "filename_prefix": f"quicktest_{run_id}_",
                    }},
                }
                tts_result = comfy_run(tts_wf, run_id + "-tts", timeout_seconds=300)
                aud = next((f for f in tts_result["files"] if f["kind"] == "audio"), None)
                if not aud:
                    raise RuntimeError("配音没有产出音频文件")
                audio_path = aud["path"]
                audio_id = register_media(audio_path, "quicktest-voice", "测试片配音.wav")
                steps.append({"name": "tts", "status": "ok", "media_id": audio_id,
                              "url": f"/api/v1/media/{audio_id}", "file": aud["name"]})
            except Exception as exc:
                steps.append({"name": "tts", "status": "failed", "error": str(exc)[:800]})
                # 配音失败不阻断出片，降级为静音但如实标注
                steps[-1]["degraded_to_silence"] = True
    else:
        steps.append({"name": "tts", "status": "skipped", "reason": "未提供配音文本或未启用"})

    # 3) FFmpeg 合成 5 秒片（静态图 + Ken Burns 缓慢推进 + 音轨）
    try:
        output = OUTPUT_ROOT / run_id / "testclip.mp4"
        output.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = _find_ffmpeg("ffmpeg")
        # 图片做 5 秒缓慢放大（Ken Burns），保证是真实视频流而非单帧
        vf = (f"scale={req.width*2}:{req.height*2}:force_original_aspect_ratio=increase,"
              f"crop={req.width*2}:{req.height*2},zoompan=z='min(zoom+0.0006,1.08)':"
              f"d={req.duration_sec*req.fps}:s={req.width}x{req.height}:fps={req.fps},format=yuv420p")
        cmd = [ffmpeg, "-y", "-loop", "1", "-i", str(image_path)]
        if audio_path:
            cmd += ["-i", str(audio_path)]
        cmd += ["-vf", vf, "-t", str(req.duration_sec)]
        if audio_path:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
        else:
            cmd += ["-an"]
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "22",
                "-movflags", "+faststart", str(output)]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300, check=False)
        if proc.returncode != 0:
            raise RuntimeError("FFmpeg 合成失败：" + proc.stderr.decode("utf-8", errors="replace")[-1200:])
        if not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError("FFmpeg 未生成有效 MP4")
        video_id = register_media(str(output), "quicktest-video", "5秒测试片.mp4")
        steps.append({"name": "ffmpeg_render", "status": "ok", "media_id": video_id,
                      "url": f"/api/v1/media/{video_id}", "file": output.name,
                      "size_bytes": output.stat().st_size})
    except Exception as exc:
        steps.append({"name": "ffmpeg_render", "status": "failed", "error": str(exc)[:800]})
        return {"run_id": run_id, "status": "failed", "steps": steps,
                "error": "视频合成失败：" + str(exc)[:800], "elapsed_sec": round(time.time() - t0, 1)}

    return {
        "run_id": run_id, "status": "succeeded",
        "video_url": f"/api/v1/media/{video_id}",
        "video_media_id": video_id,
        "duration_sec": req.duration_sec,
        "steps": steps,
        "elapsed_sec": round(time.time() - t0, 1),
        "note": "5 秒测试片为文生图 + Ken Burns 动态效果 + 配音合成；非图生视频模型生成。",
    }


class I2VRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    image_media_id: str | None = Field(default=None, description="已登记的图片 media_id；不传则用最近一次测试片画面")
    duration_sec: int = Field(default=5, ge=2, le=10)


@router.post("/image-to-video")
def image_to_video(req: I2VRequest) -> dict:
    """可选增强：图生视频（Wan）。图片需先放入 ComfyUI input 目录。"""
    # 图生视频依赖本机特定节点/模型，探测后再执行，避免虚构成功
    caps = capabilities()
    if not caps["comfyui"]["reachable"]:
        return {"status": "failed", "error": "ComfyUI 不可达"}
    try:
        oi = comfy_get("/object_info", timeout=25)
    except Exception as exc:
        return {"status": "failed", "error": "无法读取 object_info：" + str(exc)[:300]}
    candidates = [k for k in oi if k in {"WanImageToVideo", "Wan3ImageToVideoApi", "WanImageToVideoApi"}]
    if not candidates:
        return {"status": "failed", "error": "本机 ComfyUI 未安装可用的图生视频节点",
                "available_wan_nodes": [k for k in oi if "Wan" in k and "Video" in k][:20]}
    return {"status": "not_implemented",
            "error": "图生视频需绑定具体工作流与模型版本，尚未纳入 5 秒测试片默认闭环",
            "candidate_nodes": candidates,
            "note": "默认闭环用文生图 + Ken Burns 生成真实 5 秒动态视频，稳定且快。"}
