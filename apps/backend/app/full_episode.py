"""6 镜整集模板（30 秒）：从 5 秒单镜闭环扩展到可执行整集。

架构决策：
- 模板即数据：6 镜结构从本机 `06_六镜拍摄表与提示词.md` 与灵膳丹王设定转成后端单一
  数据源，通过 /templates 原样交给前端；前端不私自拼提示词，后端不按前端路径自由落盘。
- 任务异步：6 镜真实文生图约 3–5 分钟，同步 HTTP 会超时。POST 建 Job，后台线程执行，
  GET 轮询；Job 每次状态变更原子落盘，服务重启后可查看，不会把中断任务伪装成成功。
- 每镜独立产物：逐张 PNG、逐段 Ken Burns MP4 都登记 media_assets，可单独预览/归档。
- 诚实降级：本机缺少 Wan 自定义节点时，videos 用 FFmpeg 真实动态视频，并在 Job 中如实
  标注 `render_mode=ken_burns`；TTS 失败则静音出片并标注，不冒充配音成功。
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, find_media_binary, now
from app import quick_test

router = APIRouter(prefix="/api/v1/full-episode", tags=["full-episode"])

OUTPUT_ROOT = DATA_ROOT / "full_episode"
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
JOBS_ROOT = OUTPUT_ROOT / "jobs"
JOBS_ROOT.mkdir(parents=True, exist_ok=True)

MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "static")
VOICE_MODES = ("single", "per_shot")

# ---------------------------------------------------------------------------
# 模板：后端单一数据源
# ---------------------------------------------------------------------------
_COMMON_NEGATIVE = (
    "不要多人，不要重复人物，不要变脸，不要改变发型和服装，不要多余手指，"
    "不要畸形成肢，不要文字、水印、logo、字幕，不要拼图、分屏、边框，不要塑料皮肤。"
)

SIX_SHOT_TEMPLATES: dict[str, dict[str, Any]] = {
    "six_shot_30s": {
        "id": "six_shot_30s",
        "name": "30 秒六镜标准模板 · 雨夜书店",
        "source": "本机 ComfyUI/user/default/workflows/新人真人短剧_30秒6镜/06_六镜拍摄表与提示词.md",
        "aspect_ratio": "9:16", "width": 768, "height": 1280, "fps": 24,
        "negative_prompt": _COMMON_NEGATIVE,
        "character_lock": (
            "林夏，25 岁东亚女性。黑色齐肩短发，细眉，深棕色眼睛，肤色自然。"
            "固定服装：米白色中长风衣、深蓝色围巾、黑色短靴。固定配饰：左耳一枚小银色圆环耳饰。"
            "人物必须保持相同脸型、五官比例、发型和服装。"
        ),
        "scene_lock": (
            "夜晚旧书店门口。湿润街道、暖黄色橱窗灯、冷蓝色雨夜环境光。"
            "玻璃反射、霓虹招牌、细小雨丝。电影写实摄影，轻微胶片颗粒。"
        ),
        "shots": [
            {"id": "SHOT01", "title": "书店和雨夜建立",
             "image_prompt": "夜晚旧书店门口全景，湿润街道，暖黄橱窗，冷蓝雨夜，无人物，电影写实摄影",
             "motion_prompt": "镜头缓慢向前推进，雨丝落下，橱窗灯轻微闪烁，街道空旷",
             "voice_text": "雨夜的旧书店，招牌在湿漉漉的街面上晃。", "motion": "zoom_in", "duration_sec": 5},
            {"id": "SHOT02", "title": "林夏走入画面",
             "image_prompt": "林夏按角色锁定，穿米白风衣和蓝围巾，站在书店门前收伞，中景，9:16，电影写实",
             "motion_prompt": "她收下透明雨伞并抖掉雨水，抬头看向书店，动作自然，镜头保持中景",
             "voice_text": "她收起伞，抬头，招牌上有一行褪了色的字。", "motion": "pan_right", "duration_sec": 5},
            {"id": "SHOT03", "title": "她发现旧相机",
             "image_prompt": "林夏脸部中近景，站在暖黄橱窗前，目光向下，神情从平静变为疑惑，电影写实",
             "motion_prompt": "她先快速眨眼，然后视线缓慢下移，呼吸轻微，镜头轻微推进",
             "voice_text": "橱窗里，那台旧相机像是在等她。", "motion": "zoom_in", "duration_sec": 5},
            {"id": "SHOT04", "title": "相机特写",
             "image_prompt": "玻璃柜内一台旧相机特写，金属边缘磨损，镜头面有微弱反光，暖黄灯光",
             "motion_prompt": "相机镜头面出现一下短暂反光，灰尘在光中漂浮，镜头非常缓慢推进",
             "voice_text": "金属边缘磨损了，镜头却干净得不像话。", "motion": "zoom_out", "duration_sec": 5},
            {"id": "SHOT05", "title": "身后传来声音",
             "image_prompt": "林夏侧身回头，米白风衣和蓝围巾清楚可见，背景是雨夜书店，中景，电影写实",
             "motion_prompt": "她听到声音后肩膀停住，随后缓慢侧身回头，发梢轻微移动",
             "voice_text": "身后有人叫了她的名字。她停住了。", "motion": "pan_left", "duration_sec": 5},
            {"id": "SHOT06", "title": "悬念结尾",
             "image_prompt": "林夏正面近景，眼神警觉但保持克制，暖光从侧面照脸，背景虚化，电影写实",
             "motion_prompt": "她眼神逐渐收紧，嘴角没有明显动作，镜头缓慢靠近后在悬念中停住",
             "voice_text": "雨还在下，故事才刚开始。", "motion": "zoom_in", "duration_sec": 5},
        ],
    },
    "lingshan_ep01": {
        "id": "lingshan_ep01",
        "name": "30 秒六镜整集 · 灵膳丹王第 01 集",
        "source": "真实项目完整流程验证 / 灵膳丹王·第01集试播",
        "aspect_ratio": "9:16", "width": 768, "height": 1280, "fps": 24,
        "negative_prompt": _COMMON_NEGATIVE,
        "character_lock": (
            "苏膳，年轻厨师，粗布短褐，肩扛一柄巨大的旧铁勺；仙侠写实短剧风格，"
            "同一张脸、同一套服装、同一柄铁勺，不出现第二个人。"
        ),
        "scene_lock": "晨雾妖兽森林，侧逆光，暖色调，电影感，无字幕无水印。",
        "shots": [
            {"id": "SHOT01", "title": "妖兽森林建立",
             "image_prompt": "仙侠写实短剧画面：晨雾妖兽森林，湿润树根与苔藓，远处兽影，无人物，电影感",
             "motion_prompt": "镜头缓慢推进，雾气流动", "voice_text": "穿越第三天，我终于承认，这世界的妖兽确实好吃。",
             "motion": "zoom_in", "duration_sec": 5},
            {"id": "SHOT02", "title": "苏膳入场",
             "image_prompt": "粗布短褐的年轻厨师肩扛巨大旧铁勺，站在妖兽森林小径，侧逆光，面部清晰",
             "motion_prompt": "他抬眼扫视树林，铁勺在肩上轻轻晃动", "voice_text": "但厨具只有一口大勺，锅还得自己找。",
             "motion": "pan_right", "duration_sec": 5},
            {"id": "SHOT03", "title": "铁背狼扑来",
             "image_prompt": "铁背狼从雾中扑出，獠牙与蒸汽清晰，年轻厨师侧身闪避，电影写实动态构图",
             "motion_prompt": "狼影冲向镜头，厨师侧身让开", "voice_text": "铁背狼扑来。我侧身一让。",
             "motion": "zoom_in", "duration_sec": 5},
            {"id": "SHOT04", "title": "大勺一挥",
             "image_prompt": "巨大旧铁勺横挥的瞬间特写，金属反光，森林背景虚化，电影写实",
             "motion_prompt": "铁勺横扫画面，灰尘与雾气被掀起", "voice_text": "大勺一挥——",
             "motion": "pan_left", "duration_sec": 5},
            {"id": "SHOT05", "title": "狼愣住了",
             "image_prompt": "铁背狼停在半空，神情困惑，远处厨师扛勺而立，电影写实，无字幕",
             "motion_prompt": "狼的动作定住，镜头缓慢靠近它的眼睛", "voice_text": "狼愣住了。它大概没见过这么大的勺。",
             "motion": "zoom_out", "duration_sec": 5},
            {"id": "SHOT06", "title": "悬念收尾",
             "image_prompt": "年轻厨师正面近景，扛着旧铁勺，眼神冷静带一点冷幽默，晨雾侧逆光，电影写实",
             "motion_prompt": "镜头缓慢靠近后停住，雾气从画面边缘掠过", "voice_text": "下一顿，得先有口锅。",
             "motion": "zoom_in", "duration_sec": 5},
        ],
    },
}

# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
class ShotSpec(BaseModel):
    id: str = Field(default="", max_length=32)
    title: str = Field(default="", max_length=80)
    image_prompt: str = Field(min_length=1, max_length=2000)
    motion_prompt: str = Field(default="", max_length=1000)
    voice_text: str = Field(default="", max_length=300)
    motion: str = Field(default="zoom_in")
    duration_sec: int = Field(default=5, ge=2, le=15)


class FullEpisodeRequest(BaseModel):
    template_id: str | None = Field(default="six_shot_30s")
    title: str = Field(default="", max_length=120)
    shots: list[ShotSpec] | None = Field(default=None, max_length=12)
    # 留空 = 用项目参数表的规格（没设过规格的项目即 9:16 / 768×1280 / 24fps）。
    width: int | None = Field(default=None, ge=256, le=2048)
    height: int | None = Field(default=None, ge=256, le=2048)
    fps: int | None = Field(default=None, ge=8, le=60)
    with_voice: bool = True
    voice_mode: str = Field(default="single")
    voice_instruct: str = Field(default="清晰自然的普通话旁白，节奏平稳")
    project_id: str | None = None
    archive: bool = Field(default=False, description="成功后归档到项目文件夹并生成清单")


# ---------------------------------------------------------------------------
# Job 状态（内存 + 原子落盘）
# ---------------------------------------------------------------------------
_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE: set[str] = set()
_CANCELLED: set[str] = set()
_LOCK = threading.Lock()


def _job_path(job_id: str) -> Path:
    return JOBS_ROOT / (job_id + ".json")


def _persist(job: dict[str, Any]) -> None:
    target = _job_path(str(job["job_id"]))
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def _save(job: dict[str, Any]) -> None:
    job["updated_at"] = now()
    with _LOCK:
        _JOBS[str(job["job_id"])] = copy.deepcopy(job)
        _persist(job)


def _load_job(job_id: str) -> dict[str, Any]:
    # Keep disk loading and cache insertion together so cleanup cannot resurrect a removed job.
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            return job
        path = _job_path(job_id)
        if not path.is_file():
            raise HTTPException(404, "任务不存在")
        data = json.loads(path.read_text(encoding="utf-8"))
        _JOBS[job_id] = data
        return data



def _step(job: dict[str, Any], name: str, status: str, progress: int,
          detail: str = "", **extra: Any) -> None:
    record: dict[str, Any] = {"name": name, "status": status, "progress": progress,
                              "at": now(), "detail": detail[:1200]}
    record.update(extra)
    job["steps"].append(record)
    job["progress"] = progress
    job["phase"] = name
    _save(job)


def _cancelled(job_id: str) -> bool:
    return job_id in _CANCELLED


# ---------------------------------------------------------------------------
# 真实执行工具
# ---------------------------------------------------------------------------
def _run(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False,
                          encoding="utf-8", errors="replace")


def _probe(path: str | Path) -> dict[str, Any]:
    executable = find_media_binary("ffprobe")
    try:
        proc = _run([executable, "-v", "error", "-show_entries",
                     "format=duration,size,format_name:stream=codec_type,codec_name,width,height,r_frame_rate",
                     "-of", "json", str(path)], timeout=90)
        if proc.returncode != 0:
            return {"available": False, "error": (proc.stderr or "")[-500:]}
        return {"available": True, **json.loads(proc.stdout or "{}")}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": str(exc)[:500]}


def _duration_of(probe: dict[str, Any]) -> float:
    try:
        return float(probe.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        return 0.0


def _zoom_filter(width: int, height: int, fps: int, frames: int, motion: str) -> str:
    base = (f"scale={width*2}:{height*2}:force_original_aspect_ratio=increase,"
            f"crop={width*2}:{height*2},")
    expressions = {
        "zoom_in": "z='min(zoom+0.0005,1.08)'",
        "zoom_out": "z='if(eq(on,1),1.08,max(zoom-0.0005,1.0))'",
        "pan_left": "z='1.06':x='max(0,min(x+2,iw-iw/zoom))':y='ih/2-(ih/zoom/2)'",
        "pan_right": "z='1.06':x='if(eq(on,1),iw-iw/zoom,max(0,x-2))':y='ih/2-(ih/zoom/2)'",
        "static": "z='1.0'",
    }
    expr = expressions.get(motion, expressions["zoom_in"])
    return base + (f"zoompan={expr}:d={frames}:s={width}x{height}:fps={fps},format=yuv420p")


def _render_shot(image_path: str, target: Path, width: int, height: int,
                 fps: int, duration: int, motion: str) -> Path:
    """用 FFmpeg 把单张真实生成图变成有真实视频流的镜头（非图生视频模型）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [find_media_binary("ffmpeg"), "-y", "-loop", "1", "-i", str(image_path),
           "-vf", _zoom_filter(width, height, fps, max(2, fps * duration), motion),
           "-t", str(duration), "-an", "-c:v", "libx264", "-preset", "fast",
           "-crf", "22", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(target)]
    proc = _run(cmd, timeout=600)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("镜头视频合成失败：" + (proc.stderr or "")[-1200:])
    return target


def _concat_file(paths: list[str], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["ffconcat version 1.0"]
    for path in paths:
        escaped = str(Path(path).as_posix()).replace("'", "'\\''")
        lines.append("file '" + escaped + "'")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _concat_videos(paths: list[str], target: Path) -> Path:
    listing = _concat_file(paths, target.with_suffix(".ffconcat"))
    proc = _run([find_media_binary("ffmpeg"), "-y", "-f", "concat", "-safe", "0",
                 "-i", str(listing), "-c", "copy", str(target)], timeout=600)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("六镜拼接失败：" + (proc.stderr or "")[-1200:])
    return target


def _concat_audio(paths: list[str], target: Path) -> Path:
    listing = _concat_file(paths, target.with_suffix(".ffconcat"))
    proc = _run([find_media_binary("ffmpeg"), "-y", "-f", "concat", "-safe", "0",
                 "-i", str(listing), "-c:a", "pcm_s16le", str(target)], timeout=600)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("逐镜配音拼接失败：" + (proc.stderr or "")[-1200:])
    return target


def _mux(video: str, audio: str | None, target: Path, total_duration: int) -> Path:
    if not audio:
        shutil.copy2(video, target)
        return target
    proc = _run([find_media_binary("ffmpeg"), "-y", "-i", str(video), "-i", str(audio),
                 "-af", "apad", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                 "-t", str(total_duration), "-movflags", "+faststart", str(target)], timeout=600)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("音画合成失败：" + (proc.stderr or "")[-1200:])
    return target


def _tts(text: str, instruct: str, run_id: str) -> dict:
    wf = {
        "1": {"class_type": "FB_Qwen3TTSVoiceDesign", "inputs": {
            "text": text, "instruct": instruct, "model_choice": "1.7B",
            "device": "auto", "precision": "bf16", "language": "Chinese",
        }},
        "2": {"class_type": "SaveAudio", "inputs": {
            "audio": ["1", 0], "filename_prefix": f"full_episode_{run_id}_",
        }},
    }
    result = quick_test.comfy_run(wf, run_id + "-tts", timeout_seconds=300, output_root=OUTPUT_ROOT)
    audio = next((f for f in result["files"] if f["kind"] == "audio"), None)
    if not audio:
        raise RuntimeError("Qwen3-TTS 没有产出音频文件")
    return audio


# 文本节点的输入名：SDXL 用 text_g/text_l，Flux 用 t5xxl/clip_l，其余多数是 text；
# 视频自定义节点（如 MiniMaxH3ImageToVideo）直接把整段提示词放在 prompt 上。
_TXT_KEYS = ("text", "prompt", "text_g", "t5xxl")
_TXT_KEYS_ALT = ("text_l", "clip_l")
_SAMPLER_CLASSES = ("KSampler", "KSamplerAdvanced", "SamplerCustom")


def _as_ref(value: Any) -> str | None:
    """API 格式里的连线是 [节点id, 输出槽]；不是连线（常量、字符串）返回 None。"""
    if isinstance(value, (list, tuple)) and len(value) == 2 \
            and isinstance(value[1], int) and isinstance(value[0], (str, int)):
        return str(value[0])
    return None


def _find_text_node(wf: dict, node_id: str, seen: set | None = None) -> tuple[str, list[str]] | None:
    """从采样器的一个输入出发，沿连线往上找到第一个「文字写在这里」的节点。

    中间可能串着 ConditioningSetArea / ConditioningCombine / ControlNetApply 之类的
    处理节点，所以必须递归，不能只看采样器的直接输入。
    """
    seen = set() if seen is None else seen
    if node_id in seen or node_id not in wf:
        return None
    seen.add(node_id)
    inputs = wf[node_id].get("inputs") or {}
    keys = [k for k in _TXT_KEYS + _TXT_KEYS_ALT if isinstance(inputs.get(k), str)]
    if keys:
        return str(node_id), keys
    for value in inputs.values():
        ref = _as_ref(value)
        if ref:
            hit = _find_text_node(wf, ref, seen)
            if hit:
                return hit
    return None


def _sampler_input_sets(wf: dict) -> list[dict]:
    """返回所有「带提示词入口」的采样器输入集合。

    除了 KSampler / KSamplerAdvanced，还要认得两族：
      - SamplerCustomAdvanced：正向/负向挂在 guider 上（BasicGuider.conditioning，
        CFGGuider.positive/negative），不在采样器自己身上；
      - 直写 prompt 的模型节点（MiniMaxH3ImageToVideo）。
    """
    out: list[dict] = []
    for node in wf.values():
        cls = node.get("class_type")
        inputs = node.get("inputs") or {}
        if cls in _SAMPLER_CLASSES:
            out.append(inputs)
        elif cls == "SamplerCustomAdvanced":
            gid = _as_ref(inputs.get("guider"))
            out.append((wf[gid].get("inputs") or {}) if gid and gid in wf else {})
    return out


def prompt_entry_points(wf: dict) -> list[str]:
    """只读：列出工作流里看起来能当提示词入口的节点，用来拼报错（不修改 wf）。"""
    out: list[str] = []
    for nid, node in wf.items():
        inputs = node.get("inputs") or {}
        keys = [k for k in _TXT_KEYS if isinstance(inputs.get(k), str)]
        if keys:
            out.append(f"{node.get('class_type')}#{nid}.{keys[0]}")
    return out


def has_prompt_entry(wf: dict) -> bool:
    """只读预判：这份工作流的提示词能不能被写进去（与 _inject_prompt 同一套查找规则）。

    用来在「选模型」时就把没有可写入口的工作流标出来，而不是等点下生成才报 400。
    """
    for inputs in _sampler_input_sets(wf):
        for key in ("positive", "conditioning", "negative"):
            ref = _as_ref(inputs.get(key))
            if ref and _find_text_node(wf, ref):
                return True
    return any(isinstance((n.get("inputs") or {}).get("prompt"), str) for n in wf.values())


def _inject_prompt(wf: dict, prompt: str, negative: str, width: int, height: int,
                   seed: int, run_id: str, length: int | None = None) -> dict:
    out = copy.deepcopy(wf)
    # 提示词按「采样器 → 上游文本节点」找，不再只认 KSampler：
    # 只认 KSampler 会让 SamplerCustomAdvanced + BasicGuider（MiniMax H3 等）这类
    # 结构完好的工作流一直报「找不到可写提示词的节点」。
    written: set[str] = set()
    for inputs in _sampler_input_sets(out):
        # 正向先写；BasicGuider 只有一根 conditioning，同样按正向处理。
        for key, text in (("positive", prompt), ("conditioning", prompt), ("negative", negative)):
            ref = _as_ref(inputs.get(key))
            if not ref or not (text or "").strip():
                continue
            hit = _find_text_node(out, ref)
            if not hit:
                continue
            nid, keys = hit
            # 正负向接到同一个文本节点的退化画法：只保留正向。先把负面词写进去，
            # 正向就被覆盖了，出图等于「只按负面词画」——比报错更难查。
            if key == "negative" and nid in written:
                continue
            for k in keys:
                out[nid]["inputs"][k] = text
            written.add(nid)
    # 兜底：没有采样器链路，但有节点自带 prompt 字符串（自定义模型节点）——
    # 那不是「猜」，prompt 字面就是提示词入口。
    if not written:
        for node in out.values():
            inputs = node.get("inputs") or {}
            if isinstance(inputs.get("prompt"), str):
                inputs["prompt"] = prompt
                break
    for node in out.values():
        inputs = node.setdefault("inputs", {})
        cls = node.get("class_type")
        if cls in _SAMPLER_CLASSES and "seed" in inputs:
            inputs["seed"] = int(seed)
        # H3 这类自定义采样器的种子在 RandomNoise.noise_seed 上。
        if "noise_seed" in inputs and cls in ("KSamplerAdvanced", "RandomNoise"):
            inputs["noise_seed"] = int(seed)
    for node in out.values():
        # 视频工作流的尺寸在 WanImageToVideo / Wan22ImageToVideoLatent 这类节点上，
        # 只改 EmptyLatentImage 会让 i2v 一直按工作流里写死的分辨率跑。
        if node.get("class_type") in ("EmptyLatentImage", "Wan22ImageToVideoLatent",
                                      "WanImageToVideo", "EmptyHunyuanLatentVideo",
                                      "EmptyLTXVLatentVideo"):
            if "width" in node.setdefault("inputs", {}):
                node["inputs"]["width"] = int(width)
                node["inputs"]["height"] = int(height)
            if length and "length" in node["inputs"]:
                node["inputs"]["length"] = int(length)
        if node.get("class_type") in ("SaveImage", "SaveImageWebsocket"):
            node["inputs"]["filename_prefix"] = f"full_episode_{run_id}_"
    return out


def _archive_result(job: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """复用 archive_center 已有函数，真实落盘后才返回归档结果。"""
    from fastapi import HTTPException as FastAPIHTTPException
    from app import archive_center

    project_id = str(spec.get("project_id") or "")
    if not project_id:
        return {"status": "skipped", "reason": "未提供 project_id"}
    with connect() as con:
        row = con.execute("SELECT id,name FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise RuntimeError("归档失败：项目不存在 " + project_id)
    archive_center.ensure_project_folder(archive_center.EnsureRequest(project_id=project_id))
    items: list[Any] = []
    for shot in job.get("shots", []):
        if shot.get("image_media_id"):
            items.append(archive_center.IngestRequest(
                media_id=shot["image_media_id"], category="05_generated", kind="KEYFRAME",
                note=shot.get("id", "")))
        if shot.get("video_media_id"):
            items.append(archive_center.IngestRequest(
                media_id=shot["video_media_id"], category="05_generated", kind="SHOT",
                note=shot.get("id", "")))
        if shot.get("voice_media_id"):
            items.append(archive_center.IngestRequest(
                media_id=shot["voice_media_id"], category="06_audio", kind="VOICE",
                note=shot.get("id", "")))
    if job.get("voice_media_id"):
        items.append(archive_center.IngestRequest(
            media_id=job["voice_media_id"], category="06_audio", kind="NARRATION"))
    if job.get("video_media_id"):
        items.append(archive_center.IngestRequest(
            media_id=job["video_media_id"], category="09_output", kind="FINAL"))
    try:
        batch = archive_center.ingest_batch(archive_center.IngestBatchRequest(
            project_id=project_id, items=items))
        manifest = archive_center.finalize_archive(project_id)
        validation = archive_center.validate_archive(project_id)
    except FastAPIHTTPException as exc:
        raise RuntimeError("归档失败：" + str(exc.detail)) from exc
    return {"status": "ok", "batch": batch, "manifest_path": manifest.get("manifest_path"),
            "valid": validation.get("ok"), "problems": validation.get("problems", [])}


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------
def _resolve_spec(req: FullEpisodeRequest) -> dict[str, Any]:
    if req.shots is not None:
        shots = [s.model_dump() for s in req.shots]
        template_id = None
    else:
        template = SIX_SHOT_TEMPLATES.get(req.template_id or "")
        if not template:
            raise HTTPException(400, "模板不存在：" + str(req.template_id))
        shots = copy.deepcopy(template["shots"])
        template_id = template["id"]
    if not 2 <= len(shots) <= 12:
        raise HTTPException(400, "镜头数必须在 2–12 之间")
    if req.voice_mode not in VOICE_MODES:
        raise HTTPException(400, "voice_mode 必须是 single 或 per_shot")
    total = 0
    for index, shot in enumerate(shots, 1):
        if not str(shot.get("image_prompt") or "").strip():
            raise HTTPException(400, f"第 {index} 镜缺少画面提示词")
        if shot.get("motion") not in MOTIONS:
            raise HTTPException(400, f"第 {index} 镜运镜方式非法：{shot.get('motion')}")
        shot["id"] = str(shot.get("id") or f"SHOT{index:02d}")
        shot["duration_sec"] = int(shot.get("duration_sec") or 5)
        total += shot["duration_sec"]
    if total > 120:
        raise HTTPException(400, "整集总时长不能超过 120 秒")
    # 尺寸同样只认一个来源：显式请求 > 项目参数表 > 全站默认，避免这一页又变成"第五处默认值"。
    from app import project_spec
    size = project_spec.resolve_size(req.project_id, req.width, req.height, req.fps)
    return {
        "template_id": template_id, "title": req.title, "shots": shots,
        "width": size["width"], "height": size["height"], "fps": size["fps"],
        "size_source": size["source"],
        "with_voice": req.with_voice, "voice_mode": req.voice_mode,
        "voice_instruct": req.voice_instruct, "project_id": req.project_id,
        "archive": bool(req.archive and req.project_id),
        "total_duration_sec": total,
    }


def _execute_job_inner(job_id: str) -> None:
    """后台执行体。任何异常都如实写入 Job，不把失败伪装成成功。"""
    job = _load_job(job_id)
    spec = job["spec"]
    if job["status"] == "cancelled" or _cancelled(job_id):
        return
    job["status"] = "running"
    _save(job)
    started = time.time()
    run_dir = OUTPUT_ROOT / "runs" / job_id
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        _step(job, "preflight", "running", 2, "检查 ComfyUI / 文生图工作流 / FFmpeg")
        oi = quick_test.comfy_get("/object_info", timeout=25)
        if not oi:
            raise RuntimeError("ComfyUI object_info 为空")
        if not (quick_test.COMFY_WF_DIR / quick_test.T2I_WORKFLOW).is_file():
            raise RuntimeError("文生图工作流不存在：" + str(quick_test.COMFY_WF_DIR / quick_test.T2I_WORKFLOW))
        wan_nodes = [k for k in oi if "Wan" in k and "Video" in k]
        from app.workflow_convert import load_ui_workflow, convert_ui_to_api, validate_api_workflow
        base_wf = convert_ui_to_api(
            load_ui_workflow(quick_test.COMFY_WF_DIR / quick_test.T2I_WORKFLOW), oi)
        problems = validate_api_workflow(base_wf)
        if problems:
            raise RuntimeError("工作流转换校验失败：" + "; ".join(problems[:3]))
        tts_ok = "FB_Qwen3TTSVoiceDesign" in oi
        job["render_mode"] = "ken_burns"
        job["wan_video"] = {"available": bool(wan_nodes), "nodes": wan_nodes[:10],
                            "note": "图生视频节点可用但未用于本模板" if wan_nodes
                            else "本机缺少可用 Wan 图生视频节点；本模板用 FFmpeg Ken Burns 生成真实动态镜头"}
        _step(job, "preflight", "ok", 5,
              f"ComfyUI 在线；TTS={'可用' if tts_ok else '不可用'}；Wan={len(wan_nodes)} 个节点",
              wan_video=job["wan_video"])

        video_paths: list[str] = []
        voice_paths: list[str] = []
        total = len(spec["shots"])
        for index, shot in enumerate(spec["shots"], 1):
            if _cancelled(job_id):
                job["status"] = "cancelled"
                _step(job, "cancelled", "ok", job.get("progress", 0), "用户取消")
                return
            shot_id = str(shot.get("id") or f"SHOT{index:02d}")
            progress = 5 + int(65 * (index - 1) / total)
            _step(job, f"shot_{shot_id}_image", "running", progress, "ComfyUI 文生图")
            wf = _inject_prompt(base_wf, shot["image_prompt"], _COMMON_NEGATIVE,
                                spec["width"], spec["height"], 1000 + index,
                                f"{job_id}-{shot_id}")
            result = quick_test.comfy_run(wf, f"{job_id}-{shot_id}", timeout_seconds=300,
                                          output_root=OUTPUT_ROOT)
            image = next((f for f in result["files"] if f["kind"] in ("images", "gifs")), None)
            if not image:
                raise RuntimeError(f"{shot_id} 文生图没有产出图片")
            image_id = quick_test.register_media(
                image["path"], "full-episode-image", f"{shot_id} 关键帧.png")
            record = {"id": shot_id, "title": shot.get("title", ""),
                      "image_prompt": shot["image_prompt"],
                      "motion_prompt": shot.get("motion_prompt", ""),
                      "motion": shot.get("motion", "zoom_in"),
                      "duration_sec": shot.get("duration_sec", 5),
                      "image_media_id": image_id}
            job.setdefault("shots", []).append(record)
            _step(job, f"shot_{shot_id}_image", "ok", progress + 2,
                  f"图片已生成并登记：{image_id}", media_id=image_id,
                  url=f"/api/v1/media/{image_id}/file")

            _step(job, f"shot_{shot_id}_video", "running", progress + 3, "FFmpeg Ken Burns 动态镜头")
            clip = _render_shot(image["path"], run_dir / f"{shot_id}.mp4",
                                spec["width"], spec["height"], spec["fps"],
                                record["duration_sec"], record["motion"])
            clip_id = quick_test.register_media(str(clip), "full-episode-shot", f"{shot_id} 镜头.mp4")
            record["video_media_id"] = clip_id
            video_paths.append(str(clip))
            _step(job, f"shot_{shot_id}_video", "ok", progress + 5,
                  f"镜头已合成并登记：{clip_id}", media_id=clip_id,
                  url=f"/api/v1/media/{clip_id}/file")

            if spec["with_voice"] and spec["voice_mode"] == "per_shot" and tts_ok \
                    and str(shot.get("voice_text") or "").strip():
                audio = _tts(shot["voice_text"], spec["voice_instruct"], f"{job_id}-{shot_id}")
                voice_id = quick_test.register_media(audio["path"], "full-episode-voice",
                                                     f"{shot_id} 旁白.wav")
                record["voice_media_id"] = voice_id
                voice_paths.append(audio["path"])

        total_duration = int(spec["total_duration_sec"])
        _step(job, "voice", "running", 72, "整集旁白生成")
        if spec["with_voice"] and not tts_ok:
            _step(job, "voice", "skipped", 75, "本机缺少 Qwen3-TTS 节点，成片为静音")
        elif spec["with_voice"] and spec["voice_mode"] == "single":
            text = "\n".join(str(s.get("voice_text") or "") for s in spec["shots"]).strip()
            if not text:
                _step(job, "voice", "skipped", 75, "未提供旁白文本，成片为静音")
            else:
                try:
                    audio = _tts(text, spec["voice_instruct"], job_id)
                    voice_id = quick_test.register_media(audio["path"], "full-episode-voice", "整集旁白.wav")
                    job["voice_media_id"] = voice_id
                    job["voice_url"] = f"/api/v1/media/{voice_id}/file"
                    voice_paths.append(audio["path"])
                    _step(job, "voice", "ok", 75, f"整集旁白已生成：{voice_id}", media_id=voice_id)
                except Exception as exc:  # noqa: BLE001
                    _step(job, "voice", "degraded", 75, "TTS 失败，成片降级为静音：" + str(exc)[:600])
        elif spec["with_voice"] and voice_paths:
            try:
                merged_audio = _concat_audio(voice_paths, run_dir / "narration.wav")
                voice_id = quick_test.register_media(str(merged_audio), "full-episode-voice", "整集旁白.wav")
                job["voice_media_id"] = voice_id
                job["voice_url"] = f"/api/v1/media/{voice_id}/file"
                _step(job, "voice", "ok", 75, f"逐镜旁白已拼接：{voice_id}", media_id=voice_id)
                voice_paths = [str(merged_audio)]
            except Exception as exc:  # noqa: BLE001
                _step(job, "voice", "degraded", 75, "旁白拼接失败，成片降级为静音：" + str(exc)[:600])
                voice_paths = []
        else:
            _step(job, "voice", "skipped", 75, "未启用配音，成片为静音")

        _step(job, "concat", "running", 80, "拼接六镜视频流")
        merged = _concat_videos(video_paths, run_dir / "merged.mp4")
        merged_probe = _probe(merged)
        if not merged_probe.get("available") or abs(_duration_of(merged_probe) - total_duration) > 1.5:
            raise RuntimeError("拼接结果时长异常，未继续合成：" + json.dumps(merged_probe, ensure_ascii=False)[:500])
        _step(job, "concat", "ok", 88, f"拼接完成，时长 {_duration_of(merged_probe):.2f}s",
              probe=merged_probe)

        _step(job, "mux", "running", 92, "音画合成与 ffprobe 校验")
        final = _mux(str(merged), voice_paths[0] if voice_paths else None,
                     run_dir / "final.mp4", total_duration)
        probe = _probe(final)
        duration = _duration_of(probe)
        streams = probe.get("streams", []) if probe.get("available") else []
        if not probe.get("available") or not any(s.get("codec_type") == "video" for s in streams):
            raise RuntimeError("成片 ffprobe 校验失败：" + json.dumps(probe, ensure_ascii=False)[:500])
        if abs(duration - total_duration) > 1.5:
            raise RuntimeError(f"成片时长异常：{duration:.2f}s，期望 {total_duration}s")
        video_id = quick_test.register_media(str(final), "full-episode-final",
                                             (spec.get("title") or "六镜整集") + ".mp4")
        job["video_media_id"] = video_id
        job["video_url"] = f"/api/v1/media/{video_id}/file"
        job["probe"] = probe
        job["duration_sec"] = round(duration, 3)
        job["size_bytes"] = final.stat().st_size
        _step(job, "mux", "ok", 96, f"成片已登记：{video_id}", media_id=video_id,
              url=job["video_url"], duration_sec=job["duration_sec"])

        if spec["archive"]:
            _step(job, "archive", "running", 97, "归档到项目文件夹并生成清单")
            job["archive"] = _archive_result(job, spec)
            _step(job, "archive", "ok", 99, "归档清单已生成并校验", archive=job["archive"])

        job["status"] = "succeeded"
        job["progress"] = 100
        job["phase"] = "done"
        job["elapsed_sec"] = round(time.time() - started, 1)
        job["note"] = ("六镜整集由逐镜文生图 + FFmpeg Ken Burns 动态镜头拼接而成，"
                       "不是图生视频模型输出；每镜产物与成片均已登记 media_assets。")
        _save(job)
    except Exception as exc:  # noqa: BLE001
        job["status"] = "failed"
        job["phase"] = "failed"
        job["error"] = str(exc)[:1500]
        job["elapsed_sec"] = round(time.time() - started, 1)
        job.setdefault("steps", []).append({"name": job.get("phase", "unknown"),
                                            "status": "failed", "progress": job.get("progress", 0),
                                            "at": now(), "detail": job["error"]})
        _save(job)
    finally:
        with _LOCK:
            _ACTIVE.discard(job_id)
            _CANCELLED.discard(job_id)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def _execute_job(job_id):
    from app.compute_serial import wait_run
    def waiting(message):
        job=_load_job(job_id);job['status']='queued';job['phase']='waiting_gpu';job['note']=message;_save(job)
    def cancelled():
        job=_load_job(job_id);job['status']='cancelled';job['phase']='cancelled';_save(job)
        with _LOCK:_ACTIVE.discard(job_id);_CANCELLED.discard(job_id)
    try:return wait_run(lambda:_execute_job_inner(job_id),'comfy','整集生产 · '+job_id,waiting,lambda:_cancelled(job_id),cancelled)
    except BaseException:
        with _LOCK:_ACTIVE.discard(job_id)
        raise

@router.get("/templates")
def list_templates() -> dict[str, Any]:
    return {"count": len(SIX_SHOT_TEMPLATES), "templates": list(SIX_SHOT_TEMPLATES.values()),
            "motions": list(MOTIONS), "voice_modes": list(VOICE_MODES),
            "note": "模板为后端单一数据源；镜头提示词可在提交任务时覆盖。"}


@router.get("/templates/{template_id}")
def get_template(template_id: str) -> dict[str, Any]:
    template = SIX_SHOT_TEMPLATES.get(template_id)
    if not template:
        raise HTTPException(404, "模板不存在")
    return template


@router.get("/capabilities")
def capabilities() -> dict[str, Any]:
    caps = quick_test.capabilities()
    wan_nodes: list[str] = []
    try:
        oi = quick_test.comfy_get("/object_info", timeout=25)
        wan_nodes = [k for k in oi if "Wan" in k and "Video" in k]
    except Exception as exc:  # noqa: BLE001
        caps["object_info_error"] = str(exc)[:300]
    note = (f"本机检测到 {len(wan_nodes)} 个 Wan 相关节点，但未绑定具体图生视频工作流与模型；"
            if wan_nodes else "本机未检测到可用的 Wan 图生视频节点；")
    return {**caps, "six_shot": {
        "template_count": len(SIX_SHOT_TEMPLATES),
        "wan_video_nodes": wan_nodes[:10],
        "wan_video_available": bool(wan_nodes),
        "render_mode": "ken_burns",
        "note": note + "整集模板统一用 FFmpeg Ken Burns 生成真实动态镜头，不冒充图生视频模型输出。",
    }}


def prepare_job(req: FullEpisodeRequest) -> dict[str, Any]:
    """只解析规格并落盘为 queued 任务，不启动执行线程。

    批量队列需要先建齐所有任务项再按并发上限放行；原 /jobs 端点仍走 create_job 立即执行。
    """
    spec = _resolve_spec(req)
    if spec.get('project_id'):
        from app.project_access import ensure_active
        with connect() as con:ensure_active(con,spec['project_id'])
    job_id = "full-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    job: dict[str, Any] = {
        "job_id": job_id, "status": "queued", "progress": 0, "phase": "queued",
        "created_at": now(), "updated_at": now(),
        "title": spec["title"] or (SIX_SHOT_TEMPLATES.get(spec["template_id"] or "", {}).get("name") or "六镜整集"),
        "template_id": spec["template_id"], "spec": spec, "steps": [], "shots": [],
        "render_mode": "ken_burns", "note": "",
    }
    _save(job)
    return job


def start_job(job_id: str) -> dict[str, Any]:
    """放行一个已落盘的 queued 任务。重复调用幂等，终态任务不会被重新执行。"""
    job = _load_job(job_id)
    if (job.get('spec') or {}).get('project_id'):
        from app.project_access import ensure_active
        with connect() as con:ensure_active(con,job['spec']['project_id'])
    if job.get("status") != "queued":
        return job
    with _LOCK:
        if job_id in _ACTIVE:
            return job
        _ACTIVE.add(job_id)
    try:
        threading.Thread(target=_execute_job, args=(job_id,), name="full-episode-" + job_id,
                         daemon=True).start()
    except Exception:
        with _LOCK:
            _ACTIVE.discard(job_id)
        raise
    return job


@router.post("/jobs")
def create_job(req: FullEpisodeRequest) -> dict[str, Any]:
    job = prepare_job(req)
    start_job(job["job_id"])
    spec = job["spec"]
    return {"job_id": job["job_id"], "status": "queued", "shot_count": len(spec["shots"]),
            "total_duration_sec": spec["total_duration_sec"],
            "poll_url": f"/api/v1/full-episode/jobs/{job['job_id']}"}


@router.get("/jobs")
def list_jobs(limit: int = 30) -> dict[str, Any]:
    with _LOCK:
        items = list(_JOBS.values())
    if not items:
        for path in JOBS_ROOT.glob("*.json"):
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    summaries = [{k: item.get(k) for k in ("job_id", "title", "status", "progress", "phase",
                                           "created_at", "updated_at", "duration_sec",
                                           "video_media_id", "error")} for item in items[:limit]]
    return {"count": len(summaries), "items": summaries}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = _load_job(job_id)
    with _LOCK:
        active = job_id in _ACTIVE
    if not active and job.get("status") in ("queued", "running"):
        job["status"] = "failed"
        job["phase"] = "interrupted"
        job["error"] = "服务重启或执行线程退出，任务被中断；未产生可信任的成片。"
        _save(job)
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, Any]:
    job = _load_job(job_id)
    if job.get("status") not in ("queued", "running"):
        return {"job_id": job_id, "status": job["status"], "note": "任务已结束，无需取消"}
    _CANCELLED.add(job_id)
    return {"job_id": job_id, "status": "cancelling",
            "note": "取消请求已记录，执行器会在当前步骤之间停止。"}
