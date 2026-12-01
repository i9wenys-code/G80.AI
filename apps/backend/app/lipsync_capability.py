"""口型能力总表：三条本地路线 + 每镜配音，能跑什么、缺什么，一次看全。

以前这里只有一句写死的 `avatar_lipsync_available: False`。权重其实早就落在
`data/models` 里，MuseTalk 的执行脚本也在，但没有任何接口说得清「哪条路线现在
能跑、卡在哪一步」。这个模块只做核对，不做生成：

- 只读本机文件与配置，不写库、不动媒体、不发请求（除非明确要求探测 ComfyUI）；
- 每条路线给出 `status`（ready / blocked / unverified）、缺什么、以及代码里
  实际执行的限制（时长、分辨率、帧率、音轨）；
- 「每镜链路」按分镜和试生产记录逐镜算：这一镜能走哪条路，为什么不能走；
- 全部结论只说明前置条件，**不代表口型质量合格**——两条路线产出的都是候选，
  自动质检恒为 false，必须人工对照原片。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/v1/lipsync", tags=["lipsync"])


def _main():
    """延迟导入：main.py 在启动时 include 本模块，模块级抓 connect 会绕成环。"""
    from app import main

    return main


def _now() -> str:
    return _main().now()


def _module(name: str):
    """先确保 main 已载入，再取子模块。

    `lip_repair` 等模块在 import 阶段就 `from app.main import ...`，直接先导入它们
    会撞上 main 还没建完的循环。main 一旦载入，这些模块就都在 sys.modules 里了。
    """
    import importlib

    _main()
    return importlib.import_module(f"app.{name}")

# 探测要哈希权重与脚本，几十毫秒到几百毫秒；前端一进页面就会问一次，所以缓存一会儿。
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 45

MUSETALK_LIMITS = [
    "只收 2～8 秒的单人短片，长片请先按镜头导出。",
    "最长边不超过 1280 像素，恒定 15～60fps；可变帧率不重定时。",
    "原音轨必须是 AAC；不自动转码，也不替换原声。",
    "只改嘴部，遮罩外的像素与原帧一致；产出独立候选，不覆盖原片。",
    "需要至少 6GB 空闲显存，且 ComfyUI 没有排队任务。",
]
SYNCNET_LIMITS = [
    "只测量「画面与声音是否对得上」，不修复、不判定合格。",
    "不检查音色是否属于该角色，也不检查帧间动作连续性。",
]
AVATAR_LIMITS = [
    "实验性音频驱动生成：成功出片不证明口型准确。",
    "只支持单人参考图与 0～8 秒音频；不是给已有视频后期改口型。",
    "需要 ComfyUI 在线并装齐 19 个节点、5 个权重与 ffmpeg/ffprobe。",
    "不自动下载模型，不调用云端；结果默认不纳入交付。",
]

CHAIN_GAPS = [
    "试生产产出的每镜配音已登记为 media_assets（purpose=trial-voice），但两条口型路线都不会自动读它："
    "MuseTalk 吃的是源片自带的 AAC 音轨，Avatar H3 要在页面上手动挑一个 0～8 秒音频素材。",
    "MuseTalk 只收 2～8 秒短片；整集成片不能直接修，要先按镜头导出。",
    "两条路线都只处理单人镜头，同一镜里两个人说话只能分开做，也不做多角色对口型。",
    "云端口型一家没接；这里列出的全部是本机路线。",
    "两条路线产出的都是候选：自动质检恒为 false，必须人工对照原片后才算过。",
]


def _blocked(base: dict[str, Any], reason: str) -> dict[str, Any]:
    return {**base, "status": "blocked", "ready": False, "blocking": [reason], "present": []}


def _musetalk() -> dict[str, Any]:
    """MuseTalk 1.5 候选：签名函数本身就是执行前的同一套校验，直接复用最诚实。"""
    base = {
        "id": "musetalk_candidate",
        "name": "MuseTalk 1.5 嘴型修复候选",
        "engine": "musetalk-1.5",
        "mode": "repair_existing_clip",
        "input": "已有 2～8 秒单人短片（自带 AAC 原音轨，最长边 ≤1280，恒定 15～60fps）",
        "output": "独立的候选母版与预览，不替换原片",
        "limits": MUSETALK_LIMITS,
        "evidence": {},
    }
    lip_repair = _module("lip_repair")

    try:
        signature = lip_repair.signature()
    except (OSError, ValueError) as exc:
        return _blocked(base, str(exc))
    manifest = Path(signature["models"]) / "manifest.json"
    try:
        files = json.loads(manifest.read_text(encoding="utf-8")).get("files", [])
    except (OSError, ValueError) as exc:
        return _blocked(base, f"模型清单读不出来：{exc}")
    return {
        **base,
        "status": "ready",
        "ready": True,
        "blocking": [],
        "present": [item["file"] for item in files],
        "evidence": {
            "python": signature["python"],
            "models_dir": str(signature["models"]),
            "manifest_sha256": signature["manifest_sha256"],
            "helper_sha256": signature["helper_sha256"],
            "weights": len(files),
            "bytes": sum(int(item.get("bytes") or 0) for item in files),
        },
    }


def _syncnet() -> dict[str, Any]:
    base = {
        "id": "syncnet_measure",
        "name": "SyncNet v2 口型区间测量",
        "engine": "syncnet-v2",
        "mode": "measure_only",
        "input": "已有关键帧/成片片段的音轨与画面",
        "output": "逐区间的口型偏移报告，不产出视频",
        "limits": SYNCNET_LIMITS,
        "evidence": {},
    }
    lip_review = _module("lip_review")

    try:
        signature = lip_review.signature()
    except (OSError, ValueError) as exc:
        return _blocked(base, str(exc))
    return {
        **base,
        "status": "ready",
        "ready": True,
        "blocking": [],
        "present": [Path(signature["model"]).name, Path(signature["face_model"]).name],
        "evidence": {
            "python": signature["python"],
            "model_sha256": signature["model_sha256"],
            "face_model_sha256": signature["face_model_sha256"],
            "helper_sha256": signature["helper_sha256"],
            "vendor_sha256": signature["vendor_sha256"],
        },
    }


def _media_tools() -> list[str]:
    import shutil

    find_media_binary = _main().find_media_binary
    missing = []
    for binary in ("ffmpeg", "ffprobe"):
        value = find_media_binary(binary)
        if not Path(value).is_file() and not shutil.which(value):
            missing.append(binary)
    return missing


def _avatar(probe_comfy: bool) -> dict[str, Any]:
    """Avatar H3 走 ComfyUI，节点和权重只有当 ComfyUI 在线才核对得了。

    不探测时如实标 unverified，不拿「文件没缺」冒充「能跑」。
    """
    local_avatar = _module("local_avatar")

    base = {
        "id": "avatar_h3",
        "name": "SelfLift Avatar H3 参考图＋音频生成",
        "engine": "selflift-avatar-h3",
        "mode": "generate_from_image_audio",
        "input": "单人参考图 + 0～8 秒音频",
        "output": "音频驱动的短视频，需人工审片",
        "limits": AVATAR_LIMITS,
        "evidence": {},
    }
    missing_tools = _media_tools()
    if missing_tools:
        return _blocked(base, "缺少本机媒体工具：" + "、".join(missing_tools))
    if not probe_comfy:
        return {
            **base,
            "status": "unverified",
            "ready": None,
            "blocking": [],
            "present": ["ffmpeg", "ffprobe"],
            "pending_checks": ["19 个 ComfyUI 节点", "5 个本地权重", "ComfyUI 是否在线"],
            "evidence": {"comfyui": "未探测（点「检查本机口型能力」才会连本机 ComfyUI）"},
        }
    capabilities = local_avatar.capabilities()
    return {
        **base,
        "status": "ready" if capabilities["available"] else "blocked",
        "ready": bool(capabilities["available"]),
        "blocking": capabilities.get("blocking", []),
        "present": ["ffmpeg", "ffprobe"] + [item["name"] for item in capabilities.get("clip_options", [])],
        "limits": AVATAR_LIMITS + list(capabilities.get("limits", [])),
        "evidence": {
            "route": capabilities.get("route"),
            "lip_sync_quality_verified": capabilities.get("lip_sync_quality_verified"),
            "reporting_retiming": capabilities.get("postproduction_video_retiming_supported"),
        },
    }


def _dialogue() -> dict[str, Any]:
    """每镜配音从哪来：Piper、ComfyUI Qwen3-TTS、云端 TTS。"""
    cloud_adapters = _module("cloud_adapters")
    trial_production = _module("trial_production")

    binary = trial_production._piper_binary()
    model = os.environ.get("PIPER_VOICE_MODEL", "")
    piper_ready = bool(binary and model and Path(model).expanduser().is_file())
    try:
        cloud = cloud_adapters.capabilities()
        cloud_tts = list(cloud.get("usable", {}).get("tts", []))
    except Exception as exc:  # 配置读不出来不该拖垮整张表
        cloud_tts = []
        cloud = {"notice": f"云端配置读取失败：{str(exc)[:120]}"}
    return {
        "per_shot": {
            "producer": "试生产（trial_production）逐镜生成",
            "registered_as": "media_assets，purpose=trial-voice",
            "sources": [
                {"id": "piper", "ready": piper_ready,
                 "detail": f"可执行文件 {binary or '未找到'}" + (f"；音色模型 {model}" if model else "；未设 PIPER_VOICE_MODEL")},
                {"id": "qwen3_tts", "ready": None,
                 "detail": "ComfyUI Qwen3-TTS（1.7B VoiceDesign）；是否装了节点要 ComfyUI 在线才能确认"},
            ],
        },
        "cloud": {
            "usable_tts_providers": cloud_tts,
            "notice": "云端配音只回到媒体库，同样不会自动接进口型路线。" if cloud_tts else "云端 TTS 还没配好，每镜配音只能走本机。",
        },
    }


def _chain() -> dict[str, Any]:
    return {
        "steps": [
            "分镜确认 → 试生产逐镜出关键帧、视频、配音（配音登记为 trial-voice）",
            "口型路线①MuseTalk：挑一镜 2～8 秒短片 → 生成候选 → 人工对照原片",
            "口型路线②Avatar H3：挑一张单人参考图和一段 0～8 秒音频 → 生成 → 人工审片",
            "口型路线③SyncNet：对已有片段测偏移 → 只当证据，不改片子",
        ],
        "gaps": CHAIN_GAPS,
    }


def capability(probe_comfy: bool = False) -> dict[str, Any]:
    """三条路线 + 配音来源。`probe_comfy=True` 才会去连本机 ComfyUI。"""
    key = "comfy" if probe_comfy else "local"
    hit = _CACHE.get(key)
    stamp = time.monotonic()
    if hit and hit[0] > stamp:
        return {**hit[1], "cached": True}
    routes = [_musetalk(), _syncnet(), _avatar(probe_comfy)]
    payload = {
        "checked_at": _now(),
        "cache_ttl_sec": _CACHE_TTL_SEC,
        "cached": False,
        "routes": routes,
        "dialogue": _dialogue(),
        "chain": _chain(),
        "notice": "这里只核对本机文件与配置，不发请求、不调用模型，也不代表口型质量合格。"
                  "三条路线里两条是人工候选，一条只测量。",
    }
    _CACHE[key] = (stamp + _CACHE_TTL_SEC, payload)
    return payload


def summary() -> dict[str, Any]:
    """给交接单用的精简版：有没有任何一条路线真的能跑。"""
    data = capability()
    routes = {route["id"]: {"status": route["status"], "blocking": route["blocking"][:2]}
              for route in data["routes"]}
    return {
        "available": any(route["status"] == "ready" for route in data["routes"]),
        "routes": routes,
        "gap_count": len(data["chain"]["gaps"]),
        "notice": "数字人口型可用性来自本机文件探测；能跑不等于口型质量已通过。",
    }


def shot_chain(con, project_id: str, run_id: str) -> dict[str, Any]:
    """逐镜核对：这一镜能不能走 MuseTalk / Avatar H3，卡在哪。"""
    agent = _module("agent_platform")
    trial_production = _module("trial_production")

    run = agent.fetch_run(con, project_id, run_id)
    board = con.execute("SELECT payload FROM storyboard_boards WHERE id=? AND project_id=?",
                        (run["board_id"], project_id)).fetchone() if run["board_id"] else None
    if not board:
        raise HTTPException(409, "本流程还没有分镜板；先完成分镜，再逐镜核对口型链路。")
    episodes = json.loads(board["payload"]).get("episodes") or []
    shots = [shot for episode in episodes for shot in episode.get("shots") or []]

    handoff = con.execute("SELECT * FROM agent_handoffs WHERE run_id=?", (run_id,)).fetchone()
    trial = {"linked": False, "status": "none", "trial_id": None}
    produced: dict[str, dict[str, Any]] = {}
    if handoff and handoff["trial_id"]:
        trial["trial_id"] = handoff["trial_id"]
        trial["status"] = handoff["status"]
        if handoff["status"] == "ready":
            trial["linked"] = True
            record = trial_production._load(handoff["trial_id"])
            produced = {shot.get("shot_uid"): shot for shot in record.get("shots") or []}

    rows = []
    for shot in shots:
        shot_id = shot.get("id")
        item = produced.get(shot_id) or {}
        generated = item.get("generated") or {}
        keyframe = generated.get("keyframe") or {}
        video = generated.get("video") or {}
        voice = generated.get("voice") or {}
        has_image = bool(keyframe.get("media_id") or keyframe.get("path"))
        has_video = bool(video.get("media_id") or video.get("path"))
        has_voice = bool(voice.get("media_id") or voice.get("path"))
        duration = float(shot.get("duration_sec") or 0)

        if not has_video:
            musetalk = (False, "这一镜还没有可修的视频；先在试生产出片，或绑定已有视频。")
        elif duration < 2:
            musetalk = (False, f"这一镜只有 {duration:g} 秒，MuseTalk 最少要 2 秒。")
        elif duration > 8.05:
            musetalk = (False, f"这一镜 {duration:g} 秒，MuseTalk 只收 2～8 秒；先按镜头剪短。")
        else:
            musetalk = (True, f"这一镜 {duration:g} 秒，满足 2～8 秒；提交后仍需人工对照原片。")

        if not has_image:
            avatar = (False, "没有这一镜的关键帧参考图。")
        elif not has_voice:
            avatar = (False, "还没有这一镜的配音；先在试生产生成，或绑定一条 0～8 秒音频。")
        elif duration > 8:
            avatar = (False, f"这一镜 {duration:g} 秒，Avatar H3 只收 0～8 秒音频。")
        else:
            avatar = (True, f"参考图与配音都在，镜头 {duration:g} 秒；出片后必须人工审片。")

        rows.append({
            "shot_id": shot_id,
            "duration_sec": duration,
            "has_keyframe": has_image,
            "has_video": has_video,
            "has_voice": has_voice,
            "voice_source": (voice.get("source") or "") if has_voice else "",
            "video_source": (video.get("source") or "") if has_video else "",
            "routes": {
                "musetalk_candidate": {"eligible": musetalk[0], "reason": musetalk[1]},
                "avatar_h3": {"eligible": avatar[0], "reason": avatar[1]},
            },
        })
    return {
        "run_id": run_id,
        "trial": trial,
        "shot_count": len(rows),
        "shots": rows,
        "notice": "时长取自分镜 duration_sec，是估算；实际能不能修以导出文件的时长、帧率和音轨为准。"
                  "试生产还没出片时，这里只能看到「缺视频/缺配音」。",
        "gaps": CHAIN_GAPS,
    }


@router.get("/capability")
def capability_endpoint(probe_comfy: bool = False, project_id: str = "", run_id: str = ""):
    data = capability(probe_comfy=probe_comfy)
    if project_id or run_id:
        if not (project_id and run_id):
            raise HTTPException(400, "逐镜核对需要同时给 project_id 和 run_id。")
        with _main().connect() as con:
            data = {**data, "shots": shot_chain(con, project_id, run_id)}
    return data
