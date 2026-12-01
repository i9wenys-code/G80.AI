"""第五十四阶段：5–10 镜头真实短剧试生产。

核心约束（与主文档一致）：
- 镜头级素材绑定是真相：关键帧 / 镜头视频 / 配音可以绑定到已登记的 media_assets。
- AI 生成只在真实 ComfyUI / Wan / LTX / Piper 可用时发生；否则按 source_mode 明确降级：
  `ai` 模式直接失败，`synthetic` 模式产出真实 FFmpeg 媒体并标注 synthetic/ken_burns。
- 字幕为真实 SRT 并烧录进成片；无声时生成真实静音轨，保证成片有音频流。
- 成片复制到 80era renders 目录，并调用第五十三版 ffprobe 验收逻辑，不伪报通过。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, find_media_binary, now
from app import full_episode, project_spec, quick_test, storyboards, visual_assets

router = APIRouter(prefix="/api/v1/trial-productions", tags=["trial-production"])

OUTPUT_ROOT = DATA_ROOT / "trial_productions"
RUNS_ROOT = OUTPUT_ROOT / "runs"
RENDER_ROOT = DATA_ROOT / "media_uploads" / "renders"
for _folder in (OUTPUT_ROOT, RUNS_ROOT, RENDER_ROOT):
    _folder.mkdir(parents=True, exist_ok=True)

_LOCK = threading.Lock()
_ACTIVE: set[str] = set()
_CANCELLED: set[str] = set()
MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "static")
# 图生图工作流按本机 ComfyUI 用户工作流命名约定配置；不存在时不假装能用。
I2I_WORKFLOW = os.environ.get("80ERA_I2I_WORKFLOW", "z-image图生图.json")
# 图生图的 denoise：太高等于重画（丢人物特征），太低等于贴图（不动镜头），0.65 是折中。
I2I_DENOISE = float(os.environ.get("80ERA_I2I_DENOISE", "0.65"))
REFERENCE_POLICIES = ("auto", "strict", "off", "dry_run")
DRY_RUN_ROOT = OUTPUT_ROOT / "i2i_dry_runs"
DRY_RUN_ROOT.mkdir(parents=True, exist_ok=True)

# 图生视频（i2v）：把本镜生成的关键帧当首帧交给视频工作流，而不是只用文字重生成一段视频。
# auto：有可用 i2v 工作流就用首帧，没有就退回文生视频/运镜并如实记录原因；
# i2v：必须是首帧图生视频，缺工作流或缺 LoadImage 直接失败，不静默换成文生视频；
# t2v：明确只做文生视频；ken_burns：明确只用 FFmpeg 运镜；dry_run：只预演不提交。
VIDEO_WORKFLOW = os.environ.get("80ERA_VIDEO_WORKFLOW", "Wan2.2图生视频.json")
# 文生视频用独立的无首帧工作流：同一 Wan2.2 TI2V 模型，但 Wan22ImageToVideoLatent
# 不接 start_image。不能拿图生视频工作流不传首帧来冒充 t2v——那会悄悄用 LoadImage 的
# 默认图（start.png）当首帧，生成的其实是「拿固定图做的 i2v」。
T2V_WORKFLOW = os.environ.get("80ERA_T2V_WORKFLOW", "Wan2.2文生视频.json")
# MiniMax H3 文生视频：独立工作流 + 独立执行路径。H3 的提示词在 MiniMaxH3ImageToVideo.prompt，
# 帧数须 17k+5、尺寸 16 倍数、24fps、自带 AAC 音频；与 Wan 的 4n+1/32 倍数/KSampler 注入完全不同，
# 所以不能复用 _run_video_workflow，避免把 Wan 的约束错误套到 H3 上。
H3_T2V_WORKFLOW = os.environ.get("80ERA_H3_T2V_WORKFLOW", "MiniMaxH3文生视频.json")
H3_I2V_WORKFLOW = os.environ.get("80ERA_H3_I2V_WORKFLOW", "MiniMaxH3图生视频.json")
VIDEO_POLICIES = ("auto", "i2v", "t2v", "h3_t2v", "h3_i2v", "ken_burns", "dry_run")
VIDEO_DRY_RUN_ROOT = OUTPUT_ROOT / "i2v_dry_runs"
VIDEO_DRY_RUN_ROOT.mkdir(parents=True, exist_ok=True)

# 分镜运镜 → 试生产可执行的运镜：不认识的运镜一律按固定镜头，不猜。
MOTION_BY_CAMERA = {
    "固定镜头": "static", "缓慢推进": "zoom_in", "缓慢拉远": "zoom_out",
    "横移": "pan_right", "跟拍": "pan_right", "摇镜": "pan_left",
    "俯拍": "zoom_out", "仰拍": "zoom_in", "手持": "pan_left",
}

_EXTRA_SHOTS = [
    {"id": "SHOT07", "title": "药鼎现身",
     "image_prompt": "晨雾散去，山谷中出现一口半埋的古铜药鼎，铜锈与灵气微光，电影写实",
     "motion_prompt": "镜头绕鼎缓慢移动，雾气从鼎沿流下", "voice_text": "山里还有一口鼎。看样子比我更值钱。",
     "motion": "pan_right", "duration_sec": 5},
    {"id": "SHOT08", "title": "第一炉试药",
     "image_prompt": "年轻厨师用巨大旧铁勺搅动药鼎，火光映脸，蒸汽升腾，电影写实",
     "motion_prompt": "火光跳动，蒸汽 rising，铁勺缓慢搅动", "voice_text": "先拿妖兽试一炉。糊了算我的。",
     "motion": "zoom_in", "duration_sec": 5},
    {"id": "SHOT09", "title": "香气惊兽",
     "image_prompt": "远处妖兽被香气吸引，成群从林间探出头，画面有张力但无字幕，电影写实",
     "motion_prompt": "兽群缓缓靠近，镜头轻微后拉", "voice_text": "香味飘出去，林子里的东西都醒了。",
     "motion": "zoom_out", "duration_sec": 5},
    {"id": "SHOT10", "title": "收勺定场",
     "image_prompt": "年轻厨师扛着大勺站在药鼎前，侧逆光，神情从容带一点冷幽默，电影写实",
     "motion_prompt": "镜头缓慢推进后停住，蒸汽从画面边缘掠过", "voice_text": "今晚有肉了。锅，也有了。",
     "motion": "zoom_in", "duration_sec": 5},
]


# ---------------------------------------------------------------------------
# 数据表与持久化
# ---------------------------------------------------------------------------
def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS trial_productions(
                 id TEXT PRIMARY KEY, title TEXT NOT NULL, project_id TEXT,
                 template_id TEXT, source_mode TEXT NOT NULL, status TEXT NOT NULL,
                 phase TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
                 width INTEGER NOT NULL, height INTEGER NOT NULL, fps INTEGER NOT NULL,
                 spec TEXT NOT NULL, shots TEXT NOT NULL,
                 final_media_id TEXT, final_url TEXT, renders_name TEXT,
                 validation TEXT, archive TEXT, report TEXT, error TEXT,
                 created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""
        )
        # 老库补列：单镜重跑失败时成片仍是上一次的，需要显式标注，不能让前端误以为是新片。
        columns = {row[1] for row in con.execute("PRAGMA table_info(trial_productions)")}
        if "stale_final" not in columns:
            con.execute("ALTER TABLE trial_productions ADD COLUMN stale_final INTEGER NOT NULL DEFAULT 0")


init_tables()

_COLUMNS: set[str] = set()


def _columns() -> set[str]:
    global _COLUMNS
    if not _COLUMNS:
        with connect() as con:
            _COLUMNS = {row[1] for row in con.execute("PRAGMA table_info(trial_productions)")}
    return _COLUMNS


def _load(trial_id: str) -> dict[str, Any]:
    with connect() as con:
        row = con.execute("SELECT * FROM trial_productions WHERE id=?", (trial_id,)).fetchone()
        if row:
            from app.project_access import ensure_active
            ensure_active(con,row['project_id'])
    if not row:
        raise HTTPException(404, "试生产任务不存在")
    item = dict(row)
    for key in ("spec", "shots", "validation", "archive", "report"):
        if item.get(key):
            try:
                item[key] = json.loads(item[key])
            except Exception:
                pass
    return item


def _save(record: dict[str, Any]) -> None:
    data = dict(record)
    for key in ("spec", "shots", "validation", "archive", "report"):
        if isinstance(data.get(key), (dict, list)):
            data[key] = json.dumps(data[key], ensure_ascii=False)
    columns = [k for k in data.keys() if k != "id" and k in _columns()]
    sql = "UPDATE trial_productions SET " + ",".join(f"{k}=?" for k in columns) + " WHERE id=?"
    with connect() as con:
        con.execute(sql, [data[k] for k in columns] + [data["id"]])


def _media_path(media_id: str) -> Path:
    with connect() as con:
        row = con.execute(
            "SELECT stored_name FROM media_assets WHERE id=?", (media_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "media_assets 中不存在该素材：" + media_id)
    path = DATA_ROOT / "media_uploads" / row["stored_name"]
    if not path.is_file():
        raise HTTPException(404, "素材文件已丢失：" + row["stored_name"])
    return path


# ---------------------------------------------------------------------------
# 模板
# ---------------------------------------------------------------------------
def _template_shots(template_id: str) -> dict[str, Any]:
    base_id = template_id.split(":")[0] if template_id else ""
    template = full_episode.SIX_SHOT_TEMPLATES.get(base_id)
    if not template:
        raise HTTPException(400, "模板不存在：" + str(template_id))
    shots = copy.deepcopy(template["shots"])
    count = int(template_id.split(":")[1]) if ":" in template_id else len(shots)
    if count > len(shots):
        need = count - len(shots)
        if need > len(_EXTRA_SHOTS):
            raise HTTPException(400, "镜头数最多支持 10")
        shots.extend(copy.deepcopy(_EXTRA_SHOTS[:need]))
    shots = shots[:count]
    return {"template": template, "shots": shots}


@router.get("/templates")
def list_templates() -> dict[str, Any]:
    items = []
    for count in (5, 6, 8, 10):
        for base in ("lingshan_ep01", "six_shot_30s"):
            tid = f"{base}:{count}"
            data = _template_shots(tid)
            items.append({"id": tid, "name": f"{count} 镜试生产 · {data['template']['name']}",
                          "shot_count": len(data["shots"]),
                          "shots": [{"id": s["id"], "title": s["title"],
                                     "voice_text": s.get("voice_text", "")} for s in data["shots"]]})
    return {"items": items, "note": "镜头数 5–10；ai 模式要求真实 ComfyUI，synthetic 模式产出 FFmpeg 合成素材并如实标注。"}


# ---------------------------------------------------------------------------
# 请求模型 / CRUD
# ---------------------------------------------------------------------------
class ShotBinding(BaseModel):
    keyframe_media_id: str | None = None
    video_media_id: str | None = None
    voice_media_id: str | None = None


class TrialShot(BaseModel):
    id: str = ""
    title: str = ""
    image_prompt: str
    motion_prompt: str = ""
    voice_text: str = ""
    motion: str = "zoom_in"
    duration_sec: int = 5
    bindings: ShotBinding = Field(default_factory=ShotBinding)
    # 镜头稳定 id 与镜号：试生产按 shot_uid 去读视觉资产绑定，镜号只用于展示。
    shot_uid: str = ""
    shot_code: str = ""
    episode: str = ""
    # 生成方式（D2）：ref_asset 用参考图生关键帧；i2v 直接用已绑定的首帧；
    # first_last 需要首尾两帧，本机尚未有对应工作流时应显式报错，不悄悄降级。
    control_mode: str = ""
    hero: bool = False


class TrialCreate(BaseModel):
    sample_mode:Literal['standard','representative']='standard'
    title: str = "5–10 镜试生产"
    project_id: str | None = None
    template_id: str | None = "lingshan_ep01:6"
    shots: list[TrialShot] | None = None
    source_mode: str = "ai"
    # 留空 = 用项目参数表的规格（没设过规格的项目即 9:16 / 768×1280 / 24fps）。
    # 显式传入才覆盖，且返回值里会标明这组尺寸来自哪里。
    width: int | None = None
    height: int | None = None
    fps: int | None = None
    with_voice: bool = True
    with_subtitles: bool = True
    voice_instruct: str = "清晰自然的普通话女声"
    # auto：有图生图工作流就用参考图，没有就退回文生图并如实记录原因；
    # strict：解析到参考图但无法用于图生图时直接失败，不静默换成文生图；
    # off：明确不使用资产参考图。
    reference_policy: Literal["auto", "strict", "off", "dry_run"] = "auto"
    # auto：有可用图生视频工作流就用关键帧当首帧，否则退回文生视频/运镜并记录原因；
    # i2v：必须首帧图生视频，缺工作流或缺 LoadImage 直接失败；t2v：只做文生视频；
    # h3_t2v：只做 MiniMax H3 文生视频（无首帧、自带音频）；
    # h3_i2v：只做 MiniMax H3 首帧图生视频（关键帧当首帧、自带音频）；
    # ken_burns：只做 FFmpeg 运镜；dry_run：图生视频只预演，成片仍用 FFmpeg 运镜。
    video_policy: Literal["auto", "i2v", "t2v", "h3_t2v", "h3_i2v", "ken_burns", "dry_run"] = "auto"
    t2v_workflow: str | None = None
    h3_t2v_workflow: str | None = None
    h3_i2v_workflow: str | None = None


@router.post("", status_code=201)
def create_trial(body: TrialCreate) -> dict[str, Any]:
    if body.project_id:
        from app.project_access import ensure_active
        with connect() as con:ensure_active(con,body.project_id)
    if body.source_mode not in {"ai", "synthetic"}:
        raise HTTPException(400, "source_mode 必须是 ai 或 synthetic")
    if body.shots is not None:
        shots = [s.model_dump() for s in body.shots]
        template_id = None
    else:
        data = _template_shots(body.template_id or "lingshan_ep01:6")
        shots = data["shots"]
        template_id = body.template_id
    minimum=1 if body.sample_mode=='representative' else 5
    if body.sample_mode=='representative' and body.source_mode!='ai' and body.video_policy=='i2v':raise HTTPException(400,'图生视频代表镜头需选择AI素材来源；合成测试不能冒充模型图生视频。')
    if not minimum <= len(shots) <= 10:
        raise HTTPException(400, f"试生产镜头数必须在 {minimum}–10 之间")
    total = 0
    seen_uids: dict[str, int] = {}
    for index, shot in enumerate(shots, 1):
        if not str(shot.get("image_prompt") or "").strip():
            raise HTTPException(400, f"第 {index} 镜缺少画面提示词")
        if shot.get("motion") not in MOTIONS:
            raise HTTPException(400, f"第 {index} 镜运镜非法")
        shot["id"] = str(shot.get("id") or f"SHOT{index:02d}")
        shot["shot_uid"] = str(shot.get("shot_uid") or "").strip()[:40]
        shot["shot_code"] = str(shot.get("shot_code") or "").strip()[:120]
        shot["episode"] = str(shot.get("episode") or "").strip()[:80]
        shot["control_mode"] = storyboards.normalize_control_mode(shot.get("control_mode"))
        shot["hero"] = bool(shot.get("hero"))
        if shot["shot_uid"]:
            # 同一个稳定 id 出现在两镜里，绑定会被两处同时读到，等于悄悄错位。
            if shot["shot_uid"] in seen_uids:
                raise HTTPException(
                    400,
                    f"第 {index} 镜与第 {seen_uids[shot['shot_uid']]} 镜使用了相同的镜头 id："
                    + shot["shot_uid"],
                )
            seen_uids[shot["shot_uid"]] = index
        shot["duration_sec"] = int(shot.get("duration_sec") or 5)
        if not 2 <= shot["duration_sec"] <= 15:
            raise HTTPException(400, f"第 {index} 镜时长需在 2–15 秒")
        total += shot["duration_sec"]
        bindings = shot.get("bindings") or {}
        for key in ("keyframe_media_id", "video_media_id", "voice_media_id"):
            if bindings.get(key):
                _media_path(str(bindings[key]))
        shot["bindings"] = bindings
        shot["status"] = "pending"
        shot["generated"] = {}
        shot["references"] = []
    if total > 120:
        raise HTTPException(400, "整集时长不能超过 120 秒")
    trial_id = "trial-" + uuid.uuid4().hex[:12]
    size = project_spec.resolve_size(body.project_id, body.width, body.height, body.fps)
    spec = {"title": body.title, "template_id": template_id, "source_mode": body.source_mode,'sample_mode':body.sample_mode,
            "width": size["width"], "height": size["height"], "fps": size["fps"],
            "size_source": size["source"],
            "with_voice": body.with_voice, "with_subtitles": body.with_subtitles,
            "voice_instruct": body.voice_instruct, "total_duration_sec": total,
            "reference_policy": body.reference_policy, "video_policy": body.video_policy,
            "t2v_workflow": body.t2v_workflow,
            "h3_t2v_workflow": body.h3_t2v_workflow,
            "h3_i2v_workflow": body.h3_i2v_workflow}
    ts = now()
    record = {"id": trial_id, "title": body.title, "project_id": body.project_id,
              "template_id": template_id, "source_mode": body.source_mode,
              "status": "draft", "phase": "created", "progress": 0,
              "width": size["width"], "height": size["height"], "fps": size["fps"],
              "spec": spec, "shots": shots, "final_media_id": None, "final_url": None,
              "renders_name": None, "validation": None, "archive": None, "report": None,
              "error": None, "created_at": ts, "updated_at": ts}
    data = dict(record)
    for key in ("spec", "shots", "validation", "archive", "report"):
        if isinstance(data.get(key), (dict, list)):
            data[key] = json.dumps(data[key], ensure_ascii=False)
    with connect() as con:
        con.execute(
            "INSERT INTO trial_productions(id,title,project_id,template_id,source_mode,status,phase,progress,"
            "width,height,fps,spec,shots,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (data["id"], data["title"], data["project_id"], data["template_id"], data["source_mode"],
             data["status"], data["phase"], data["progress"], data["width"], data["height"], data["fps"],
             data["spec"], data["shots"], data["created_at"], data["updated_at"]),
        )
    return _load(trial_id)


class DryRunShot(BaseModel):
    shot_uid: str = ""
    shot_code: str = ""
    image_prompt: str = ""


class I2IDryRunRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=80)
    shots: list[DryRunShot] = Field(default_factory=list)
    shot_uids: list[str] = Field(default_factory=list)
    workflow: str | None = None
    # 留空 = 用项目参数表的规格。
    width: int | None = None
    height: int | None = None


class I2VDryRunRequest(BaseModel):
    """图生视频空跑：首帧来自已跑过的试生产镜头关键帧，不凭空造图。"""
    trial_id: str = Field(min_length=1, max_length=80)
    shot_ids: list[str] = Field(default_factory=list)
    workflow: str | None = None
    # 留空 = 沿用该次试生产的尺寸（试生产创建时已按项目规格定好）。
    width: int | None = None
    height: int | None = None


class FromStoryboardRequest(BaseModel):
    sample_mode:Literal['standard','representative']='standard'
    board_id: str = Field(min_length=1, max_length=80)
    project_id: str | None = None
    episode_index: int = Field(default=0, ge=0, le=7)
    shot_ids: list[str] | None = None
    title: str = Field(default="", max_length=120)
    source_mode: Literal["ai", "synthetic"] = "synthetic"
    reference_policy: Literal["auto", "strict", "off", "dry_run"] = "auto"
    video_policy: Literal["auto", "i2v", "t2v", "h3_t2v", "h3_i2v", "ken_burns", "dry_run"] = "auto"
    t2v_workflow: str | None = None
    h3_t2v_workflow: str | None = None
    h3_i2v_workflow: str | None = None
    with_voice: bool = True
    with_subtitles: bool = True
    # 留空 = 用项目参数表的规格（与 TrialCreate 同一套解析）。
    width: int | None = None
    height: int | None = None
    fps: int | None = None


@router.post("/from-storyboard", status_code=201)
def create_from_storyboard(body: FromStoryboardRequest) -> dict[str, Any]:
    """把已保存的分镜变成试生产草稿：镜头 id 原样带过来，绑定才不会丢。

    只接受 5–10 镜：试生产的定位就是 5–10 镜抽样验证，超过 10 镜必须显式挑镜头，
    否则会悄悄截断，让人误以为整集都验过了。
    """
    with connect() as con:
        board = con.execute(
            "SELECT * FROM storyboard_boards WHERE id=?", (body.board_id,)
        ).fetchone()
        if not board:
            raise HTTPException(404, "分镜不存在：" + body.board_id)
        payload = json.loads(board["payload"] or "{}")
        project_id = body.project_id or board["project_id"]
        if body.project_id and board["project_id"] and body.project_id != board["project_id"]:
            raise HTTPException(400, "该分镜属于其他项目，请先切换回对应项目再试生产。")
        if project_id:
            if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                raise HTTPException(404, "项目不存在：" + project_id)

    episodes = payload.get("episodes") or []
    if body.episode_index >= len(episodes):
        raise HTTPException(400, f"分镜只有 {len(episodes)} 集，第 {body.episode_index + 1} 集不存在")
    episode = episodes[body.episode_index]
    episode_shots = episode.get("shots") or []
    if not episode_shots:
        raise HTTPException(400, "该集没有镜头，先补分镜再来试生产")

    if body.sample_mode=='representative' and not body.shot_ids:raise HTTPException(400,'代表镜头试拍必须明确勾选镜头，不自动截取整集。')
    if body.shot_ids is not None and len(body.shot_ids)!=len(set(body.shot_ids)):raise HTTPException(400,'试拍镜头不能重复选择。')
    if body.shot_ids:
        wanted = set(body.shot_ids)
        selected = [s for s in episode_shots if str(s.get("id")) in wanted]
        missing = wanted - {str(s.get("id")) for s in selected}
        if missing:
            raise HTTPException(400, "分镜里找不到这些镜头 id：" + "、".join(sorted(missing)[:5]))
    else:
        selected = list(episode_shots)
        if len(selected) > 10:
            raise HTTPException(
                400,
                f"该集有 {len(selected)} 个镜头，试生产上限 10 镜。请显式选择要试生产的镜头"
                "（shot_ids），不要把整集截断当成验证。",
            )
    minimum=1 if body.sample_mode=='representative' else 5
    if not minimum <= len(selected) <= 10:
        raise HTTPException(400, f"已选 {len(selected)} 个镜头，当前试生产要求 {minimum}–10 镜")

    episode_title = str(episode.get("title") or f"第{body.episode_index + 1}集")
    shots: list[dict[str, Any]] = []
    for index, shot in enumerate(selected, 1):
        description = str(shot.get("description") or "").strip()
        prompt = str(shot.get("prompt") or "").strip()
        camera = str(shot.get("camera_move") or "").strip()
        shots.append({
            "id": f"SHOT{index:02d}",
            "title": (str(shot.get("scene") or "").strip() or description[:18] or f"镜头 {index}"),
            "image_prompt": prompt or description,
            "motion_prompt": camera,
            "voice_text": str(shot.get("dialogue") or ""),
            "motion": MOTION_BY_CAMERA.get(camera, "static"),
            "duration_sec": max(2, min(15, int(shot.get("duration_sec") or 5))),
            "shot_uid": str(shot.get("id") or ""),
            "shot_code": f"E{body.episode_index + 1}-S{next(i for i,s in enumerate(episode_shots,1) if s['id']==shot['id']):03d}",
            "episode": episode_title,
            # D2：分镜上选的生成方式与代表作标记随镜头一起带进试生产。
            "control_mode": storyboards.normalize_control_mode(shot.get("control_mode")),
            "hero": bool(shot.get("hero")),
            "bindings": {},
        })

    created = create_trial(TrialCreate(
        sample_mode=body.sample_mode,
        title=body.title.strip() or f"{episode_title} · {len(shots)} 镜试生产",
        project_id=project_id,
        template_id=None,
        shots=[TrialShot(**s) for s in shots],
        source_mode=body.source_mode,
        width=body.width, height=body.height, fps=body.fps,
        with_voice=body.with_voice, with_subtitles=body.with_subtitles,
        reference_policy=body.reference_policy,
        video_policy=body.video_policy,
        t2v_workflow=body.t2v_workflow,
        h3_t2v_workflow=body.h3_t2v_workflow,
        h3_i2v_workflow=body.h3_i2v_workflow,
    ))
    # 创建时就把绑定解析结果带回去，前端无需再猜哪些镜头有参考图。
    with connect() as con:
        resolved = visual_assets.resolve_for_shots(con, project_id or "", created["shots"])
        for shot, item in zip(created["shots"], resolved):
            shot["references"] = item["bindings"]
            shot["reference_ready"] = item["reference_ready"]
        record = _load(created["id"])
        record["shots"] = created["shots"]
        _save(record)
    return record


@router.get("")
def list_trials(limit: int = 30) -> dict[str, Any]:
    with connect() as con:
        rows = con.execute(
            "SELECT id,title,project_id,source_mode,status,phase,progress,shots,created_at,updated_at "
            "FROM trial_productions ORDER BY created_at DESC LIMIT ?", (min(max(limit, 1), 100),)
        ).fetchall()
    # 列表只需要镜头数，不回传整份 shots；镜头内容仍以详情接口为准。
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["shot_count"] = len(json.loads(item.pop("shots") or "[]"))
        except Exception:
            item.pop("shots", None)
            item["shot_count"] = 0
        items.append(item)
    return {"items": items}


@router.get("/{trial_id}")
def get_trial(trial_id: str) -> dict[str, Any]:
    record = _load(trial_id)
    with _LOCK:active=trial_id in _ACTIVE
    if record['status'] in ('queued','running') and not active:
        record['status']='failed';record['phase']='interrupted'
        record['error']='执行器已退出，原服务端请求可能仍在运行；请先核对本机资源状态，再明确重试。已有素材保留。'
        record['stale_final']=bool(record.get('final_media_id'));_save(record)
    # 运行中每 2 秒轮询一次，不再重复查库；草稿/结束后把绑定解析结果一并带回前端。
    if record["status"] != "running":
        _refresh_references(record)
    return record


class BindUpdate(BaseModel):
    keyframe_media_id: str | None = None
    video_media_id: str | None = None
    voice_media_id: str | None = None


@router.post("/{trial_id}/shots/{shot_id}/bind")
def bind_shot_assets(trial_id: str, shot_id: str, body: BindUpdate) -> dict[str, Any]:
    record = _load(trial_id)
    if record["status"] == "running":
        raise HTTPException(409, "任务运行中，不能修改镜头绑定")
    shot = next((s for s in record["shots"] if s["id"] == shot_id), None)
    if not shot:
        raise HTTPException(404, "镜头不存在：" + shot_id)
    for key, value in body.model_dump().items():
        if value:
            _media_path(value)
            shot.setdefault("bindings", {})[key] = value
    record["updated_at"] = now()
    _save(record)
    return {"trial_id": trial_id, "shot_id": shot_id, "bindings": shot["bindings"]}


@router.post("/{trial_id}/cancel")
def cancel_trial(trial_id: str) -> dict[str, Any]:
    _load(trial_id)
    with _LOCK:
        _CANCELLED.add(trial_id)
    return {"trial_id": trial_id, "cancel_requested": True}


# ---------------------------------------------------------------------------
# 真实媒体工具
# ---------------------------------------------------------------------------
def _binary(name: str) -> str | None:
    value = find_media_binary(name)
    if Path(value).is_file():
        return value
    found = shutil.which(value)
    return found if found and Path(found).is_file() else None


def _run(cmd: list[str], timeout: int = 600, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False,
                          encoding="utf-8", errors="replace", input=stdin)


def _probe(path: Path) -> dict[str, Any]:
    ffmpeg_probe = _binary("ffprobe")
    if not ffmpeg_probe:
        return {"available": False, "error": "ffprobe 未安装"}
    proc = _run([ffmpeg_probe, "-v", "error", "-show_entries",
                 "format=duration,size:stream=codec_type,codec_name,width,height",
                 "-of", "json", str(path)], timeout=90)
    if proc.returncode != 0:
        return {"available": False, "error": (proc.stderr or "")[-500:]}
    return {"available": True, **json.loads(proc.stdout or "{}")}


def _synthetic_keyframe(target: Path, index: int, width: int, height: int) -> Path:
    """FFmpeg 真实生成的占位关键帧：不是 AI 生成，报告会标注 synthetic。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    colors = ["navy", "teal", "brown", "darkslateblue", "darkgreen", "saddlebrown", "slategray", "olive", "indigo", "dimgray"]
    color = colors[(index - 1) % len(colors)]
    box_w, box_h = width // 2, height // 3
    x, y = (width - box_w) // 2, (height - box_h) // 2
    vf = (f"drawbox=x={x}:y={y}:w={box_w}:h={box_h}:color=white:t=6,"
          f"drawbox=x={x+box_w//4}:y={y+box_h//3}:w={box_w//2}:h={box_h//3}:color={color}:t=-1")
    proc = _run([_binary("ffmpeg") or "ffmpeg", "-y", "-f", "lavfi",
                 "-i", f"color=c={color}:s={width}x{height}:d=1", "-vf", vf,
                 "-frames:v", "1", str(target)], timeout=120)
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError("synthetic 关键帧生成失败：" + (proc.stderr or "")[-800:])
    return target


def _normalize_audio(src: str | Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = _run([_binary("ffmpeg") or "ffmpeg", "-y", "-i", str(src), "-ac", "2", "-ar", "44100",
                 "-c:a", "pcm_s16le", str(target)], timeout=180)
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError("音频归一化失败：" + (proc.stderr or "")[-600:])
    return target


def _silence(target: Path, seconds: int) -> Path:
    proc = _run([_binary("ffmpeg") or "ffmpeg", "-y", "-f", "lavfi",
                 "-i", "anullsrc=r=44100:cl=stereo", "-t", str(seconds),
                 "-c:a", "pcm_s16le", str(target)], timeout=120)
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError("静音轨生成失败：" + (proc.stderr or "")[-600:])
    return target


def _piper_binary() -> str | None:
    configured = os.environ.get("PIPER_EXECUTABLE", "piper")
    if Path(configured).is_file():
        return configured
    return shutil.which(configured)


def _piper_voice(text: str, model: str, target: Path) -> Path:
    executable = _piper_binary()
    if not executable:
        raise RuntimeError("Piper 可执行文件未配置")
    proc = _run([executable, "--model", model, "--output_file", str(target)], timeout=180, stdin=text)
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError("Piper 合成失败：" + (proc.stderr or "")[-600:])
    return target


def _video_workflow(name: str | None = None) -> Path | None:
    """本机视频工作流：显式配置 > model_registry 里登记的 wan/ltx > 约定文件名。

    只在文件真实存在时返回；返回 None 就代表“没有可提交的视频工作流”，
    调用方必须如实标注 ken_burns，而不是假装 AI 出片。
    """
    candidates: list[Path] = []
    raw = (name or "").strip()
    if raw:
        candidate = Path(raw)
        candidates.append(candidate if candidate.is_absolute()
                          else quick_test.COMFY_WF_DIR / candidate)
    else:
        with connect() as con:
            rows = con.execute(
                "SELECT workflow_path FROM model_registry "
                "WHERE enabled=1 AND (lower(name) LIKE '%wan%' OR lower(name) LIKE '%ltx%')"
            ).fetchall()
        candidates.extend(Path(r["workflow_path"]) for r in rows if r["workflow_path"])
        candidates.append(quick_test.COMFY_WF_DIR / VIDEO_WORKFLOW)
    for path in candidates:
        if path.is_file() and path.suffix.lower() in {".json", ".jsonc"}:
            return path
    return None


VIDEO_OUTPUT_TYPES = ("SaveVideo", "CreateVideo", "VHS_VideoCombine", "SaveAnimatedWEBP",
                      "SaveAnimatedPNG", "MiniMaxH3EasyOutput")


def _video_static_preview(path: Path) -> dict[str, Any]:
    """静态检查视频工作流：能不能吃首帧（LoadImage）、有没有视频输出节点。

    不联网、不猜节点参数；判断不了的字段就留空。
    """
    preview: dict[str, Any] = {"format": None, "node_count": 0, "load_image_nodes": [],
                               "video_output_nodes": [], "i2v_capable": False, "error": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        preview["error"] = f"视频工作流 JSON 解析失败：{str(exc)[:200]}"
        return preview
    nodes: list[tuple[str, str, Any]] = []
    if isinstance(data, dict) and isinstance(data.get("nodes"), list):
        preview["format"] = "ui"
        preview["node_count"] = len(data["nodes"])
        for node in data["nodes"]:
            nodes.append((str(node.get("id")), str(node.get("type") or ""),
                          node.get("widgets_values") or []))
    elif isinstance(data, dict) and any(
            isinstance(v, dict) and v.get("class_type") for v in data.values()):
        preview["format"] = "api"
        preview["node_count"] = len(data)
        for nid, node in data.items():
            nodes.append((str(nid), str(node.get("class_type") or ""), node.get("inputs") or {}))
    else:
        preview["error"] = "工作流既不是 UI 格式（nodes 数组）也不是 API 格式（class_type）"
        return preview
    for nid, ctype, values in nodes:
        if ctype in ("LoadImage", "LoadImageMask"):
            current = values.get("image") if isinstance(values, dict) else (
                values[0] if values else None)
            preview["load_image_nodes"].append({
                "id": nid, "class_type": ctype, "current_image": current})
        elif ctype in VIDEO_OUTPUT_TYPES:
            preview["video_output_nodes"].append({"id": nid, "class_type": ctype})
    preview["i2v_capable"] = bool(preview["load_image_nodes"] and preview["video_output_nodes"])
    return preview


def _inject_first_frame(wf: dict[str, Any], image_name: str) -> dict[str, Any]:
    """把关键帧写进视频工作流的 LoadImage 节点，作为首帧。"""
    loads = [n for n in wf.values() if n.get("class_type") in ("LoadImage", "LoadImageMask")]
    if not loads:
        raise RuntimeError("视频工作流缺少 LoadImage 节点，无法把关键帧作为首帧注入")
    loads[0].setdefault("inputs", {})["image"] = image_name
    return wf


def _workflow_has_text(wf: dict[str, Any], text: str) -> bool:
    """注入后回读：提示词是否真的落进了某个节点的文本输入。

    回读是通用的（任何节点的任何字符串输入），所以它不会替注入逻辑背书：注入没写进去
    就是 False，如实报缺口，而不是假装提示词生效了。
    """
    needle = (text or "").strip()
    if len(needle) < 4:
        return True
    for node in wf.values():
        for value in (node.get("inputs") or {}).values():
            if isinstance(value, str) and needle in value:
                return True
    return False


def _snap(value: float, step: int, minimum: int) -> int:
    """把宽高/帧数对齐到工作流要求的步长（Wan 的 latent 宽高必须能被 32 整除）。"""
    return max(minimum, int(round(float(value) / step)) * step)


def _video_frame_count(duration_sec: float, fps: int = 16) -> int:
    """秒数 → 帧数，对齐到 4n+1（Wan latent 的 length 约束），最少 9 帧。"""
    frames = max(9, int(round(float(duration_sec) * fps)))
    return 1 + 4 * max(2, int(round((frames - 1) / 4)))


def _load_video_workflow(path: Path, object_info: dict[str, Any]) -> dict[str, Any]:
    """读视频工作流：UI 格式（ComfyUI 用户工作流）或 API 格式（模型中心绑定 / workflows\\）。

    `_video_workflow()` 会优先用 model_registry 里登记的 `workflow_path`，而模型中心
    绑定时落盘的是 **API 格式**（`_sync_default_path` 直接写 api_format）。只认 UI 格式
    的话，一跑过 `[m] 配模型工作流`，图生视频就会报「不是 UI 格式工作流」——绑定反而
    把能用的工作流顶掉了。这里两种格式都吃，下游注入逻辑不变。
    """
    from app.workflow_convert import load_ui_workflow, convert_ui_to_api
    try:
        return convert_ui_to_api(load_ui_workflow(path), object_info)
    except (OSError, ValueError, KeyError, TypeError):
        pass  # 不是 UI 格式（或文件读不了）：按 API 格式再试一次，失败时给明确原因
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"视频工作流读不出来：{path}（{str(exc)[:120]}）") from None
    if isinstance(data, dict) and any(
            isinstance(node, dict) and node.get("class_type") for node in data.values()):
        return data
    raise RuntimeError(f"视频工作流既不是 UI 格式也不是 API 格式：{path}")


def _run_video_workflow(path: Path, object_info: dict[str, Any], prompt: str, negative: str,
                        run_id: str, output_root: Path, width: int, height: int,
                        first_frame: Path | None = None, duration_sec: float = 5.0) -> dict[str, Any]:
    """提交视频工作流；给了首帧就走图生视频，没给就是文生视频，结果里如实写明。"""
    from app.workflow_convert import validate_api_workflow
    wf = _load_video_workflow(path, object_info)
    problems = validate_api_workflow(wf)
    if problems:
        raise RuntimeError("视频工作流校验失败：" + "; ".join(problems[:3]))
    length = _video_frame_count(duration_sec)
    wf = full_episode._inject_prompt(wf, prompt, negative, _snap(width, 32, 256),
                                     _snap(height, 32, 256), 3000, run_id, length=length)
    if not _workflow_has_text(wf, prompt):
        hints = full_episode.prompt_entry_points(wf)
        raise RuntimeError(
            "视频工作流没有可写入提示词的节点"
            + ("（找到 " + "、".join(hints[:4]) + "，但没连到采样器）" if hints else "（整份工作流没有文本输入）")
            + "，提示词不会生效；请先在 ComfyUI 里确认工作流的提示词入口")
    image_name = None
    if first_frame is not None:
        image_name = _comfy_upload_image(Path(first_frame), f"{run_id}-first-frame.png")
        wf = _inject_first_frame(wf, image_name)
    result = quick_test.comfy_run(wf, run_id, timeout_seconds=600, output_root=output_root)
    video = next((f for f in result["files"] if f["kind"] in ("videos", "gifs")), None)
    if not video:
        raise RuntimeError("视频工作流未产出视频文件")
    return {**video, "mode": "i2v" if first_frame is not None else "t2v",
            "first_frame": image_name, "frames": length}


def _h3_frame_count(duration_sec: float, fps: int = 24) -> int:
    """H3 帧数须满足 17k+5（实测 124=17×7+5≈5.17s），不是 Wan 的 4n+1。"""
    target = max(22, int(round(float(duration_sec) * fps)))
    return 5 + 17 * max(1, int(round((target - 5) / 17)))


def _run_h3_t2v_workflow(path: Path, object_info: dict[str, Any], prompt: str,
                         run_id: str, output_root: Path, width: int, height: int,
                         duration_sec: float = 5.0) -> dict[str, Any]:
    """MiniMax H3 纯文生视频：独立执行路径，绝不复用 Wan 的约束。

    与 _run_video_workflow 的差异都是硬性的：
      - 提示词直写 MiniMaxH3ImageToVideo.prompt（H3 走 BasicGuider，不是 KSampler.positive）；
      - 帧数 17k+5、尺寸 16 倍数（Wan 是 4n+1 / 32 倍数）；
      - fps 24（工作流 CreateVideo.fps）；seed 在 RandomNoise.noise_seed；
      - 无 LoadImage / first_frame：提交前自检，防止拿固定图冒充文生视频；
      - 产物视频自带 AAC 音频，由 CreateVideo 的 audio 连线产生。
    """
    from app.workflow_convert import validate_api_workflow
    wf = _load_video_workflow(path, object_info)
    problems = validate_api_workflow(wf)
    if problems:
        raise RuntimeError("H3 文生视频工作流校验失败：" + "; ".join(problems[:3]))
    h3 = next((n for n in wf.values()
               if n.get("class_type") == "MiniMaxH3ImageToVideo"), None)
    if not h3:
        raise RuntimeError("H3 工作流缺少 MiniMaxH3ImageToVideo 节点")
    # 自检：无首帧入口，否则就是拿固定图冒充文生视频。
    for nid, node in wf.items():
        if node.get("class_type") in ("LoadImage", "LoadImageMask"):
            raise RuntimeError(f"H3 文生视频工作流不应含 LoadImage（节点 {nid}）")
        for key in ("first_frame", "last_frame"):
            if key in (node.get("inputs") or {}):
                raise RuntimeError(f"H3 文生视频节点 {nid} 不应含 {key}")
    length = _h3_frame_count(duration_sec, fps=24)
    w = _snap(width, 16, 16)
    h = _snap(height, 16, 16)
    needle = (prompt or "").strip()
    if len(needle) < 4:
        raise RuntimeError("H3 文生视频提示词为空，拒绝提交")
    h3["inputs"]["prompt"] = needle
    h3["inputs"]["width"] = w
    h3["inputs"]["height"] = h
    h3["inputs"]["length"] = length
    import zlib
    stable_seed = 3000 + (zlib.crc32(run_id.encode("utf-8")) & 0xffff)
    for node in wf.values():
        if node.get("class_type") == "RandomNoise" and "noise_seed" in node["inputs"]:
            node["inputs"]["noise_seed"] = stable_seed
        if node.get("class_type") == "CreateVideo" and "fps" in node["inputs"]:
            node["inputs"]["fps"] = 24
    if not _workflow_has_text(wf, needle):
        raise RuntimeError("H3 提示词未能写入工作流，拒绝提交")
    result = quick_test.comfy_run(wf, run_id, timeout_seconds=900, output_root=output_root)
    video = next((f for f in result["files"] if f["kind"] in ("videos", "gifs")), None)
    if not video:
        raise RuntimeError("H3 文生视频工作流未产出视频文件")
    return {**video, "mode": "t2v", "first_frame": None, "frames": length,
            "engine": "h3", "width": w, "height": h, "fps": 24}


def _run_h3_i2v_workflow(path: Path, object_info: dict[str, Any], prompt: str,
                         run_id: str, output_root: Path, width: int, height: int,
                         first_frame: Path, duration_sec: float = 5.0) -> dict[str, Any]:
    """MiniMax H3 首帧图生视频：独立执行路径，与 t2v 平行。

    硬约束与 _run_h3_t2v_workflow 完全相同（提示词直写 H3 节点、帧数 17k+5、
    尺寸 16 倍数、24fps、seed 在 RandomNoise、自带 AAC），唯一差异是：
      - 真上传本镜关键帧到 ComfyUI，命名可追溯；
      - 把 LoadImage 输出接进 MiniMaxH3ImageToVideo.first_frame——原
        i2v-h3.workflow.json 这根线是断的，必须在提交前补上并回读确认，
        否则 H3 会忽略首帧、退化成“拿固定图冒充图生视频”。
    """
    from app.workflow_convert import validate_api_workflow
    wf = _load_video_workflow(path, object_info)
    problems = validate_api_workflow(wf)
    if problems:
        raise RuntimeError("H3 图生视频工作流校验失败：" + "; ".join(problems[:3]))
    h3 = next((n for n in wf.values()
               if n.get("class_type") == "MiniMaxH3ImageToVideo"), None)
    if not h3:
        raise RuntimeError("H3 图生视频工作流缺少 MiniMaxH3ImageToVideo 节点")
    loads = [nid for nid, n in wf.items()
             if n.get("class_type") in ("LoadImage", "LoadImageMask")]
    if not loads:
        raise RuntimeError("H3 图生视频工作流缺少 LoadImage 节点，无法接首帧")
    load_id = loads[0]
    image_name = _comfy_upload_image(Path(first_frame), f"{run_id}-first-frame.png")
    wf[load_id].setdefault("inputs", {})["image"] = image_name
    # 关键：把首帧真接到 H3 的 first_frame（原工作流这根线是断的）。
    h3.setdefault("inputs", {})["first_frame"] = [load_id, 0]
    if (wf[load_id]["inputs"].get("image") != image_name
            or h3["inputs"].get("first_frame") != [load_id, 0]):
        raise RuntimeError("H3 首帧注入校验失败：LoadImage 或 first_frame 未正确写入")
    length = _h3_frame_count(duration_sec, fps=24)
    w = _snap(width, 16, 16)
    h = _snap(height, 16, 16)
    needle = (prompt or "").strip()
    if len(needle) < 4:
        raise RuntimeError("H3 图生视频提示词为空，拒绝提交")
    h3["inputs"]["prompt"] = needle
    h3["inputs"]["width"] = w
    h3["inputs"]["height"] = h
    h3["inputs"]["length"] = length
    import zlib
    stable_seed = 3000 + (zlib.crc32(run_id.encode("utf-8")) & 0xffff)
    for node in wf.values():
        if node.get("class_type") == "RandomNoise" and "noise_seed" in node["inputs"]:
            node["inputs"]["noise_seed"] = stable_seed
        if node.get("class_type") == "CreateVideo" and "fps" in node["inputs"]:
            node["inputs"]["fps"] = 24
    if not _workflow_has_text(wf, needle):
        raise RuntimeError("H3 提示词未能写入工作流，拒绝提交")
    result = quick_test.comfy_run(wf, run_id, timeout_seconds=900, output_root=output_root)
    video = next((f for f in result["files"] if f["kind"] in ("videos", "gifs")), None)
    if not video:
        raise RuntimeError("H3 图生视频工作流未产出视频文件")
    return {**video, "mode": "i2v", "first_frame": image_name, "frames": length,
            "engine": "h3", "width": w, "height": h, "fps": 24}


def _i2i_workflow(name: str | None = None) -> Path | None:
    """本机图生图工作流：只在文件真实存在时返回，否则按“不可用”处理。"""
    path = quick_test.COMFY_WF_DIR / (name or I2I_WORKFLOW)
    return path if path.is_file() and path.suffix.lower() in {".json", ".jsonc"} else None


def _comfy_upload_image(path: Path, name: str | None = None) -> str:
    """把参考图/首帧上传到 ComfyUI 的 input 目录，返回 LoadImage 可用的名称。

    name 用于给上传文件起可追溯的名字：ComfyUI 下载回来的产物常叫
    node-12-images-0.png，如果按原名再上传，报告里就分不清是哪一镜的首帧。
    """
    boundary = "----80era" + uuid.uuid4().hex
    filename = (name or path.name).replace('"', "")
    if not Path(filename).suffix:
        filename += path.suffix or ".png"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("utf-8")
    tail = (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue'
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    body = head + path.read_bytes() + tail
    request = urllib.request.Request(
        quick_test.COMFY_URL + "/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with quick_test._opener().open(request, timeout=120) as response:
        payload = json.load(response)
    name = str(payload.get("name") or "")
    if not name:
        raise RuntimeError("ComfyUI 上传参考图未返回文件名")
    subfolder = str(payload.get("subfolder") or "")
    return f"{subfolder}/{name}" if subfolder else name


def _inject_reference(wf: dict[str, Any], image_names: str | list[str], prompt: str, negative: str,
                      width: int, height: int, seed: int, run_id: str,
                      denoise: float = 0.65) -> tuple[dict[str, Any], dict[str, int]]:
    """把参考图按顺序写进工作流的 LoadImage 节点，并压低 denoise 保留人物/场景特征。

    多参考图时按「正面 > 45° > 侧面」的顺序依次填 LoadImage 节点：工作流有几个
    就填几个，多出来的图不硬塞——塞进不存在的节点只会让生成悄悄用错图。
    返回 (工作流, 注入统计)。统计必须单独返回：工作流里每个顶层键都被 ComfyUI
    当成节点 id，往里塞一个 "_reference_injection" 会让整次提交失败。
    """
    names = [image_names] if isinstance(image_names, str) else list(image_names)
    out = full_episode._inject_prompt(wf, prompt, negative, width, height, seed, run_id)
    loads = [n for n in out.values() if n.get("class_type") in ("LoadImage", "LoadImageMask")]
    if not loads:
        raise RuntimeError("图生图工作流缺少 LoadImage 节点，无法注入参考图")
    if not names:
        raise RuntimeError("没有可注入的参考图")
    injected = 0
    for node, name in zip(loads, names):
        node.setdefault("inputs", {})["image"] = name
        injected += 1
    stats = {"load_image_nodes": len(loads), "images_provided": len(names), "injected": injected}
    if denoise is not None:
        for node in out.values():
            if isinstance(node, dict) and node.get("class_type") in ("KSampler", "KSamplerAdvanced"):
                if "denoise" in node.setdefault("inputs", {}):
                    node["inputs"]["denoise"] = float(denoise)
    return out, stats


def _run_i2i_workflow(path: Path, object_info: dict[str, Any], references: list[Path], prompt: str,
                      negative: str, run_id: str, output_root: Path,
                      width: int, height: int) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.workflow_convert import load_ui_workflow, convert_ui_to_api, validate_api_workflow
    wf = convert_ui_to_api(load_ui_workflow(path), object_info)
    problems = validate_api_workflow(wf)
    if problems:
        raise RuntimeError("图生图工作流校验失败：" + "; ".join(problems[:3]))
    # 先看工作流有几个 LoadImage，再按节点数上传：多传的图既占上传时间也永远用不上。
    load_nodes = sum(1 for n in wf.values()
                     if n.get("class_type") in ("LoadImage", "LoadImageMask"))
    files = list(references)[:max(load_nodes, 1)]
    names = [_comfy_upload_image(Path(p), f"{run_id}-reference-{i}.png")
             for i, p in enumerate(files)]
    wf, stats = _inject_reference(wf, names, prompt, negative, width, height, 2000, run_id)
    result = quick_test.comfy_run(wf, run_id, timeout_seconds=300, output_root=output_root)
    image = next((f for f in result["files"] if f["kind"] in ("images", "gifs")), None)
    if not image:
        raise RuntimeError("图生图工作流未产出图片")
    # 统计跟着产物一起回传：出片脸漂时要能查到"这次到底喂了几张、工作流吃下几张"。
    return image, stats


def _sniff_image(path: Path) -> dict[str, Any]:
    """参考图体检：只读文件头，不依赖 Pillow；宽高拿不到就如实写 None。"""
    info: dict[str, Any] = {"exists": False, "bytes": 0, "format": None,
                            "width": None, "height": None}
    if not path.is_file():
        return info
    data = path.read_bytes()
    info.update(exists=True, bytes=len(data))
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        info["format"] = "png"
        info["width"] = int.from_bytes(data[16:20], "big")
        info["height"] = int.from_bytes(data[20:24], "big")
    elif data[:2] == b"\xff\xd8":
        info["format"] = "jpeg"
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                info["height"] = int.from_bytes(data[i + 5:i + 7], "big")
                info["width"] = int.from_bytes(data[i + 7:i + 9], "big")
                break
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    else:
        info["format"] = "unknown"
    return info


def _i2i_static_preview(path: Path) -> dict[str, Any]:
    """纯静态检查工作流文件本身：不需要 ComfyUI，也不猜测节点。"""
    preview: dict[str, Any] = {"format": None, "node_count": 0,
                               "load_image_nodes": [], "sampler_nodes": [], "error": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # 文件坏了要说清楚，而不是当作可用
        preview["error"] = f"工作流 JSON 解析失败：{str(exc)[:200]}"
        return preview
    if isinstance(data, dict) and isinstance(data.get("nodes"), list):
        preview["format"] = "ui"
        preview["node_count"] = len(data["nodes"])
        for node in data["nodes"]:
            ctype = str(node.get("type") or "")
            values = node.get("widgets_values") or []
            if ctype in ("LoadImage", "LoadImageMask"):
                preview["load_image_nodes"].append({
                    "id": str(node.get("id")), "class_type": ctype,
                    "current_image": values[0] if values else None})
            elif ctype in ("KSampler", "KSamplerAdvanced"):
                preview["sampler_nodes"].append({"id": str(node.get("id")), "class_type": ctype})
    elif isinstance(data, dict) and any(
            isinstance(v, dict) and v.get("class_type") for v in data.values()):
        preview["format"] = "api"
        preview["node_count"] = len(data)
        for nid, node in data.items():
            ctype = str(node.get("class_type") or "")
            inputs = node.get("inputs") or {}
            if ctype in ("LoadImage", "LoadImageMask"):
                preview["load_image_nodes"].append({
                    "id": str(nid), "class_type": ctype, "current_image": inputs.get("image")})
            elif ctype in ("KSampler", "KSamplerAdvanced"):
                preview["sampler_nodes"].append({
                    "id": str(nid), "class_type": ctype, "denoise": inputs.get("denoise")})
    else:
        preview["error"] = "工作流既不是 UI 格式（nodes 数组）也不是 API 格式（class_type）"
    return preview


def _i2i_dry_run(reference: Path | list[Path], prompt: str, negative: str, run_dir: Path, tag: str,
                 object_info: dict[str, Any] | None = None, width: int = 768,
                 height: int = 1280, workflow_name: str | None = None) -> dict[str, Any]:
    """图生图空跑：参考图 → 上传名 → 工作流注入全链路走一遍并落盘留证，但不提交生成。

    真跑要 ComfyUI 在线（object_info 才能把 UI 工作流转成 API 格式）；本机没有 ComfyUI 时
    只做静态检查，并把缺什么写进 blockers —— 不伪造一份“看起来能跑”的工作流。
    参考图可以是一张，也可以是按「正面 > 45° > 侧面」排好的多张。
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    path = _i2i_workflow(workflow_name)
    refs = [Path(reference)] if isinstance(reference, (str, Path)) else [Path(p) for p in reference]
    # 逐张体检：任何一张缺失都要点名，不能因为第一张好用就把坏图藏起来。
    infos = [_sniff_image(ref) for ref in refs]
    ref_info = infos[0] if infos else {"exists": False}
    blockers: list[str] = []

    record: dict[str, Any] = {
        "mode": "dry_run", "executed": False, "shot_tag": tag,
        "checked_at": now(), "workflow_name": workflow_name or I2I_WORKFLOW,
        "workflow_path": str(path) if path else str(quick_test.COMFY_WF_DIR / (workflow_name or I2I_WORKFLOW)),
        "workflow_exists": bool(path),
        "object_info_available": bool(object_info),
        "reference": {**ref_info, "path": str(refs[0]) if refs else ""},
        # 叫 reference_files 而不是 references：接口返回里 references 已被"资产角度图组"占用，
        # 同名会让前端分不清这是文件体检结果还是图组本身。
        "reference_files": [{**info, "path": str(ref)} for info, ref in zip(infos, refs)],
        "planned_upload_name": [f"{tag}-reference-{i}.png" for i in range(len(refs))],
        "denoise": I2I_DENOISE,
        "static": None, "api_saved": None, "validation_problems": [],
        "injected": None, "ready": False, "blockers": blockers,
    }

    if not refs:
        blockers.append("这一镜没有解析到任何参考图")
    for info, ref in zip(infos, refs):
        if not info["exists"]:
            blockers.append(f"参考图不存在：{ref}")
        elif info["format"] == "unknown":
            blockers.append(f"参考图不是 PNG/JPEG，ComfyUI LoadImage 可能读不出：{ref}")
        elif info["bytes"] <= 0:
            blockers.append(f"参考图是空文件：{ref}")

    if not path:
        blockers.append(f"图生图工作流不存在：{record['workflow_path']}")
        _dump_dry_run(record, run_dir, tag)
        return record

    static = _i2i_static_preview(path)
    record["static"] = static
    if static["error"]:
        blockers.append(static["error"])
    if not static["load_image_nodes"]:
        blockers.append("工作流没有 LoadImage 节点，参考图无处注入")
    if not static["sampler_nodes"]:
        blockers.append("工作流没有 KSampler/KSamplerAdvanced 节点，无法控制重绘强度")

    if not object_info:
        blockers.append("ComfyUI 未在线：拿不到 /object_info，无法转换工作流并核对注入结果（静态检查已通过部分不代表可执行）")
    elif not static["error"]:
        from app.workflow_convert import load_ui_workflow, convert_ui_to_api, validate_api_workflow
        try:
            if static["format"] == "api":
                api = json.loads(path.read_text(encoding="utf-8"))
            else:
                api = convert_ui_to_api(load_ui_workflow(path), object_info)
            problems = validate_api_workflow(api)
            record["validation_problems"] = problems
            if problems:
                blockers.append("工作流校验失败：" + "; ".join(problems[:3]))
            planned = [f"{tag}-reference-{i}.png" for i in range(len(refs))]
            wf, inject_stats = _inject_reference(api, planned, prompt, negative, width, height,
                                                 2000, tag, denoise=I2I_DENOISE)
            loads = [n for n in wf.values() if n.get("class_type") in ("LoadImage", "LoadImageMask")]
            samplers = [n for n in wf.values() if n.get("class_type") in ("KSampler", "KSamplerAdvanced")]
            denoise_after = next((n["inputs"].get("denoise") for n in samplers
                                  if "denoise" in (n.get("inputs") or {})), None)
            if denoise_after is None:
                blockers.append("工作流 KSampler 没有 denoise 参数，无法压低重绘强度保留人物特征")
            uncarried = inject_stats["images_provided"] - inject_stats["injected"]
            record["injected"] = {
                "load_image_node": str(loads[0].get("id", "")) if loads else None,
                "image": planned[0] if planned else None,
                "images": planned[:inject_stats["injected"]],
                "load_image_nodes": inject_stats["load_image_nodes"],
                # 工作流 LoadImage 不够时多出来的角度图不会进生成：如实计数，
                # 免得用户以为三张图都喂进去了。
                "uncarried_images": uncarried,
                "denoise": denoise_after,
                "positive_prompt_chars": len(prompt or ""),
                "node_count": len(wf),
            }
            api_path = run_dir / f"{tag}-i2i-workflow.json"
            api_path.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
            record["api_saved"] = str(api_path)
        except Exception as exc:  # 转换/注入失败就是阻塞，不吞掉
            blockers.append(f"工作流转换或注入失败：{str(exc)[:300]}")

    record["ready"] = not blockers
    _dump_dry_run(record, run_dir, tag)
    return record


def _dump_dry_run(record: dict[str, Any], run_dir: Path, tag: str) -> None:
    """把预演结果落盘，方便装好 ComfyUI 后逐项对照。"""
    try:
        (run_dir / f"{tag}-i2i-dry-run.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _video_dry_run(first_frame: Path, prompt: str, negative: str, run_dir: Path, tag: str,
                   object_info: dict[str, Any] | None = None, width: int = 768,
                   height: int = 1280, workflow_name: str | None = None) -> dict[str, Any]:
    """图生视频空跑：关键帧 → 上传名 → 工作流首帧注入全链路走一遍并落盘，但不提交生成。"""
    run_dir.mkdir(parents=True, exist_ok=True)
    path = _video_workflow(workflow_name)
    first_frame = Path(first_frame)
    frame_info = _sniff_image(first_frame)
    blockers: list[str] = []
    record: dict[str, Any] = {
        "mode": "dry_run", "executed": False, "shot_tag": tag, "checked_at": now(),
        "workflow_name": workflow_name or VIDEO_WORKFLOW,
        "workflow_path": str(path) if path else str(
            quick_test.COMFY_WF_DIR / (workflow_name or VIDEO_WORKFLOW)),
        "workflow_exists": bool(path),
        "object_info_available": bool(object_info),
        "first_frame": {**frame_info, "path": str(first_frame)},
        "planned_upload_name": f"{tag}-i2v-first-frame{first_frame.suffix or '.png'}",
        "static": None, "api_saved": None, "validation_problems": [],
        "injected": None, "ready": False, "blockers": blockers,
    }
    if not frame_info["exists"]:
        blockers.append(f"首帧关键帧不存在：{first_frame}")
    elif frame_info["format"] == "unknown":
        blockers.append("首帧不是 PNG/JPEG，ComfyUI LoadImage 可能读不出")
    elif frame_info["bytes"] <= 0:
        blockers.append("首帧是空文件")

    if not path:
        blockers.append(f"图生视频工作流不存在：{record['workflow_path']}")
        _dump_i2v_dry_run(record, run_dir, tag)
        return record

    static = _video_static_preview(path)
    record["static"] = static
    if static["error"]:
        blockers.append(static["error"])
    if not static["load_image_nodes"]:
        blockers.append("工作流没有 LoadImage 节点，关键帧无处作为首帧注入")
    if not static["video_output_nodes"]:
        blockers.append("工作流没有视频输出节点（SaveVideo/CreateVideo/VHS_VideoCombine 等）")

    if not object_info:
        blockers.append("ComfyUI 未在线：拿不到 /object_info，无法转换工作流并核对首帧注入"
                        "（静态检查通过不代表可执行）")
    elif not static["error"]:
        from app.workflow_convert import load_ui_workflow, convert_ui_to_api, validate_api_workflow
        try:
            if static["format"] == "api":
                api = json.loads(path.read_text(encoding="utf-8"))
            else:
                api = convert_ui_to_api(load_ui_workflow(path), object_info)
            problems = validate_api_workflow(api)
            record["validation_problems"] = problems
            if problems:
                blockers.append("工作流校验失败：" + "; ".join(problems[:3]))
            wf = full_episode._inject_prompt(api, prompt, negative, width, height, 3000, tag)
            if not _workflow_has_text(wf, prompt):
                blockers.append("工作流没有可写入提示词的节点（只识别 KSampler 链），"
                                "提交后提示词不会生效")
            # 注入真机会用的可追溯上传名，留证才和真机报告对得上
            upload_name = record["planned_upload_name"]
            wf = _inject_first_frame(wf, upload_name)
            loads = [n for n in wf.values() if n.get("class_type") in ("LoadImage", "LoadImageMask")]
            record["injected"] = {
                "load_image_node": str(loads[0].get("id", "")) if loads else None,
                "image": upload_name,
                "positive_prompt_chars": len(prompt or ""),
                "node_count": len(wf),
            }
            api_path = run_dir / f"{tag}-i2v-workflow.json"
            api_path.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
            record["api_saved"] = str(api_path)
        except Exception as exc:  # 转换/注入失败就是阻塞，不吞掉
            blockers.append(f"工作流转换或首帧注入失败：{str(exc)[:300]}")

    record["ready"] = not blockers
    _dump_i2v_dry_run(record, run_dir, tag)
    return record


def _dump_i2v_dry_run(record: dict[str, Any], run_dir: Path, tag: str) -> None:
    try:
        (run_dir / f"{tag}-i2v-dry-run.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _reference_brief(ref: dict[str, Any], applied: bool, reason: str = "") -> dict[str, Any]:
    """参考图使用记录。

    多参考图是以「正面 > 45° > 侧面」顺序进工作流的：把实际用到的张数与角度
    一并记下来，出片脸不像时才能判断"到底喂了几张、喂的是不是正面那张"。
    """
    images = ref.get("references") or []
    return {
        "asset_id": ref.get("asset_id"),
        "asset_version_no": ref.get("asset_version_no"),
        "name": ref.get("name"),
        "role": ref.get("role"),
        "asset_type": ref.get("asset_type"),
        "cover_url": ref.get("cover_url"),
        "reference_count": len(ref.get("reference_paths") or []),
        "reference_angles": [f"{x.get('angle_label') or ''}:{x.get('url')}" for x in images],
        "applied": applied,
        "reason": reason,
    }


def _refresh_references(record: dict[str, Any]) -> list[dict[str, Any]]:
    """按项目 + 镜头稳定 id 解析资产绑定，写回每个镜头。"""
    project_id = str(record.get("project_id") or "")
    with connect() as con:
        resolved = visual_assets.resolve_for_shots(con, project_id, record.get("shots") or [])
    for shot, item in zip(record.get("shots") or [], resolved):
        shot["references"] = item["bindings"]
        # reference_ready 是"这一镜实际能交给工作流的参考图张数"（跨资产、含角度图），
        # 不再只是"有几个资产有封面"。
        shot["reference_ready"] = item["reference_ready"]
    return resolved


def _srt_time(seconds: float) -> str:
    delta = timedelta(milliseconds=int(seconds * 1000))
    hours = int(delta.total_seconds() // 3600)
    minutes = int((delta.total_seconds() % 3600) // 60)
    secs = int(delta.total_seconds() % 60)
    millis = int(delta.microseconds / 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _write_srt(shots: list[dict[str, Any]], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    cursor = 0.0
    lines = []
    for index, shot in enumerate(shots, 1):
        duration = float(shot.get("duration_sec", 5))
        text = str(shot.get("voice_text") or shot.get("title") or f"镜头 {index}").replace("\n", " ")
        lines.extend([str(index), f"{_srt_time(cursor)} --> {_srt_time(cursor + duration)}",
                      text, ""])
        cursor += duration
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def _filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _compose(video_path: Path, audio_path: Path, srt_path: Path | None,
             target: Path, total: int) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Generated video can already contain unrelated speech. Always use the explicitly
    # selected narration input; FFmpeg's automatic stream selection may pick input 0.
    cmd = [_binary("ffmpeg") or "ffmpeg", "-y", "-i", str(video_path), "-i", str(audio_path),
           "-map", "0:v:0", "-map", "1:a:0", "-af", "apad"]
    if srt_path is not None:
        cmd.extend(["-vf", f"subtitles='{_filter_path(srt_path)}':force_style=FontName=Microsoft YaHei"])
    cmd.extend(["-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-t", str(total),
                "-movflags", "+faststart", str(target)])
    proc = _run(cmd, timeout=900)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("成片合成失败：" + (proc.stderr or "")[-1500:])
    return target


# ---------------------------------------------------------------------------
# 后台执行
# ---------------------------------------------------------------------------
def _cancelled(trial_id: str) -> bool:
    with _LOCK:
        return trial_id in _CANCELLED


def _prepare_context(record: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    """整批生产与单镜重跑共用的前置检查：只有真实可用的能力才写进 preflight。"""
    spec = record["spec"]
    ffmpeg = _binary("ffmpeg")
    ffprobe = _binary("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg/ffprobe 未找到，无法执行真实媒体链路")
    object_info: dict[str, Any] = {}
    comfy_reachable = False
    if spec["source_mode"] == "ai":
        try:
            object_info = quick_test.comfy_get("/object_info", timeout=25)
            comfy_reachable = bool(object_info)
        except Exception as exc:
            raise RuntimeError(f"ai 模式要求真实 ComfyUI 在线：{str(exc)[:300]}") from exc
        t2i = quick_test.COMFY_WF_DIR / quick_test.T2I_WORKFLOW
        if not t2i.is_file():
            raise RuntimeError("文生图工作流不存在：" + str(t2i))
        from app.workflow_convert import load_ui_workflow, convert_ui_to_api, validate_api_workflow
        base_wf = convert_ui_to_api(load_ui_workflow(t2i), object_info)
        problems = validate_api_workflow(base_wf)
        if problems:
            raise RuntimeError("工作流校验失败：" + "; ".join(problems[:3]))
        spec["base_workflow"] = json.dumps(base_wf, ensure_ascii=False)
    video_policy = str(spec.get("video_policy") or "auto")
    video_name = str(spec.get("video_workflow") or VIDEO_WORKFLOW)
    t2v_name = str(spec.get("t2v_workflow") or T2V_WORKFLOW)
    h3_t2v_name = str(spec.get("h3_t2v_workflow") or H3_T2V_WORKFLOW)
    h3_i2v_name = str(spec.get("h3_i2v_workflow") or H3_I2V_WORKFLOW)
    # 视频工作流与 ComfyUI 是否在线无关地如实探测：这样 synthetic/dry_run 也能说清缺哪个文件。
    # i2v 与 t2v 是两张不同的工作流：t2v 不能有 LoadImage，否则就是拿固定图冒充文生视频。
    video_path = _video_workflow(video_name)
    video_static = _video_static_preview(video_path) if video_path else None
    t2v_path = _video_workflow(t2v_name)
    t2v_static = _video_static_preview(t2v_path) if t2v_path else None
    h3_t2v_path = _video_workflow(h3_t2v_name)
    h3_t2v_static = _video_static_preview(h3_t2v_path) if h3_t2v_path else None
    h3_i2v_path = _video_workflow(h3_i2v_name)
    h3_i2v_static = _video_static_preview(h3_i2v_path) if h3_i2v_path else None
    wan_path = video_path if comfy_reachable else None
    t2v_ready_path = t2v_path if comfy_reachable else None
    h3_t2v_ready_path = h3_t2v_path if comfy_reachable else None
    h3_i2v_ready_path = h3_i2v_path if comfy_reachable else None
    h3_t2v_capable = bool(h3_t2v_static and h3_t2v_static.get("video_output_nodes")
                          and not h3_t2v_static.get("load_image_nodes"))
    # H3 图生视频与 t2v 相反：必须有 LoadImage 首帧入口 + 视频输出，才算能吃首帧。
    h3_i2v_capable = bool(h3_i2v_static and h3_i2v_static.get("video_output_nodes")
                          and h3_i2v_static.get("load_image_nodes"))
    piper = _piper_binary()
    piper_model = os.environ.get("PIPER_VOICE_MODEL", "")
    piper_ready = bool(piper and piper_model and Path(piper_model).expanduser().is_file())
    spec["preflight"] = {
        "comfyui_reachable": comfy_reachable, "wan_workflow": str(wan_path) if wan_path else None,
        "piper_ready": piper_ready, "ffmpeg": ffmpeg, "ffprobe": ffprobe,
    }
    # 镜头资产绑定：按 shot_uid 读绑定时的版本快照，取封面做参考图。
    reference_policy = str(spec.get("reference_policy") or "auto")
    i2i_name = str(spec.get("i2i_workflow") or I2I_WORKFLOW)
    # 工作流是否存在与模式无关地如实探测：synthetic + dry_run 也要能说清“缺哪个文件”。
    i2i_path = _i2i_workflow(i2i_name)
    resolved = _refresh_references(record)
    spec["reference_preflight"] = {
        "policy": reference_policy,
        "i2i_workflow": str(i2i_path) if i2i_path else str(quick_test.COMFY_WF_DIR / i2i_name),
        "i2i_available": bool(i2i_path),
        "i2i_object_info": bool(object_info),
        "i2i_executable": bool(i2i_path and object_info),
        "dry_run_planned": reference_policy == "dry_run",
        "shots_with_cover": sum(1 for item in resolved if item["cover_ready"]),
        "reference_images_total": sum(item["reference_ready"] for item in resolved),
    }
    t2v_capable = bool(t2v_static and t2v_static.get("video_output_nodes")
                       and not t2v_static.get("load_image_nodes"))
    spec["video_preflight"] = {
        "policy": video_policy,
        "workflow": str(video_path) if video_path else str(
            quick_test.COMFY_WF_DIR / video_name),
        "workflow_exists": bool(video_path),
        "i2v_capable": bool(video_static and video_static.get("i2v_capable")),
        "load_image_nodes": len(video_static["load_image_nodes"]) if video_static else 0,
        "video_output_nodes": len(video_static["video_output_nodes"]) if video_static else 0,
        "executable": bool(video_path and object_info and video_static
                           and video_static.get("i2v_capable")),
        "t2v_workflow": str(t2v_path) if t2v_path else str(
            quick_test.COMFY_WF_DIR / t2v_name),
        "t2v_workflow_exists": bool(t2v_path),
        "t2v_capable": t2v_capable,
        "t2v_load_image_nodes": len(t2v_static["load_image_nodes"]) if t2v_static else 0,
        "t2v_executable": bool(t2v_path and object_info and t2v_capable),
        "h3_t2v_workflow": str(h3_t2v_path) if h3_t2v_path else str(
            quick_test.COMFY_WF_DIR / h3_t2v_name),
        "h3_t2v_workflow_exists": bool(h3_t2v_path),
        "h3_t2v_capable": h3_t2v_capable,
        "h3_t2v_executable": bool(h3_t2v_path and object_info and h3_t2v_capable),
        "h3_i2v_workflow": str(h3_i2v_path) if h3_i2v_path else str(
            quick_test.COMFY_WF_DIR / h3_i2v_name),
        "h3_i2v_workflow_exists": bool(h3_i2v_path),
        "h3_i2v_capable": h3_i2v_capable,
        "h3_i2v_executable": bool(h3_i2v_path and object_info and h3_i2v_capable),
        "object_info_available": bool(object_info),
        "dry_run_planned": video_policy == "dry_run",
    }
    return {"run_dir": run_dir, "object_info": object_info, "wan_path": wan_path,
            "video_path": video_path, "video_policy": video_policy,
            "i2v_capable": bool(video_static and video_static.get("i2v_capable")),
            "t2v_path": t2v_ready_path, "t2v_capable": t2v_capable,
            "h3_t2v_path": h3_t2v_ready_path, "h3_t2v_capable": h3_t2v_capable,
            "h3_i2v_path": h3_i2v_ready_path, "h3_i2v_capable": h3_i2v_capable,
            "piper_ready": piper_ready, "piper_model": piper_model,
            "i2i_path": i2i_path, "i2i_workflow_name": i2i_name,
            "reference_policy": reference_policy}


def _produce_shot(record: dict[str, Any], shot: dict[str, Any], index: int,
                  ctx: dict[str, Any]) -> None:
    """生成单个镜头的关键帧 / 镜头视频 / 配音，整批生产与单镜重跑共用同一条链路。"""
    spec = record["spec"]
    run_dir: Path = ctx["run_dir"]
    object_info = ctx["object_info"]
    wan_path = ctx["wan_path"]
    piper_model = ctx["piper_model"]
    piper_ready = ctx["piper_ready"]
    i2i_path = ctx["i2i_path"]
    reference_policy = ctx["reference_policy"]
    shot_id = str(shot["id"])
    bindings = shot.setdefault("bindings", {})
    generated: dict[str, Any] = {}
    shot["generated"] = generated
    shot["reference_applied"] = False

    # 1) 关键帧：绑定素材 > 资产参考图图生图 > 文生图 / 合成占位
    refs = shot.get("references") or []
    primary = next((r for r in refs if r.get("cover_path")), None)
    # 多参考图：按资产优先级（角色 > 场景 > 道具…）把各资产的角度图组接起来，
    # 同一个文件只喂一次。工作流 LoadImage 有几个就吃几张，多的会在空跑记录里报出来。
    reference_paths: list[Path] = []
    for item in refs:
        for path in item.get("reference_paths") or ([item["cover_path"]] if item.get("cover_path") else []):
            candidate = Path(str(path))
            if candidate not in reference_paths:
                reference_paths.append(candidate)
    reference_record: dict[str, Any] = {}
    # D1：这一镜的正向/负向提示词 = 镜头提示词 + 所绑资产的一致性锁与禁用提示。
    # 空跑和真跑都用同一份，否则预演通过、真跑画错，预演就成了摆设。
    shot_prompt = visual_assets.compose_prompt(shot["image_prompt"], refs)
    shot_negative = visual_assets.compose_negative(full_episode._COMMON_NEGATIVE, refs)
    # D2：分镜里选的生成方式要真的生效，不能只是界面上的一个下拉。
    # 没设置时按素材推断（有绑定首帧 → i2v，有参考图 → ref_asset），并在记录里写明来源。
    explicit_mode = storyboards.normalize_control_mode(shot.get("control_mode"))
    control_mode = storyboards.effective_control_mode(
        explicit_mode, has_reference=bool(reference_paths),
        has_keyframe=bool(bindings.get("keyframe_media_id")))
    if explicit_mode == "first_last":
        # 首尾帧过渡需要起始帧与结束帧两张输入，本机工作流里没有对应入口。
        # 静默按 i2v 出片等于交付了另一个方案，这里直接停下并说清原因。
        raise RuntimeError(
            f"{shot.get('id') or '本镜'} 的生成方式是 First-Last（首尾帧过渡），"
            "但本机还没有首尾帧工作流。请改回 Ref-Asset 或 I2V，或先在 ComfyUI 里配好该工作流。")
    shot["control_mode_effective"] = control_mode
    # dry_run：把参考图 → 上传名 → 工作流注入全链路走一遍并落盘，但不提交生成。
    dry_run_record = None
    if reference_paths and reference_policy == "dry_run":
        dry_run_record = _i2i_dry_run(
            reference_paths, shot_prompt,
            shot_negative, run_dir, shot_id,
            object_info or None, record["width"], record["height"],
            ctx.get("i2i_workflow_name"))
    if bindings.get("keyframe_media_id"):
        keyframe = _media_path(str(bindings["keyframe_media_id"]))
        generated["keyframe"] = {"media_id": bindings["keyframe_media_id"],
                                 "source": "bound", "path": str(keyframe)}
        if primary:
            reference_record = _reference_brief(
                primary, False, "关键帧已直接绑定素材，参考图未参与生成")
    elif spec["source_mode"] == "ai":
        if reference_paths and reference_policy in ("auto", "strict") and i2i_path:
            # 图生图失败不静默退回文生图：那会让“用了角色定妆图”变成假话。
            # control_mode=i2v 表示这一镜要用已绑定的首帧，没有首帧就说清楚，别用参考图冒充。
            image, inject_stats = _run_i2i_workflow(
                i2i_path, object_info, reference_paths,
                shot_prompt, shot_negative,
                f"{record['id']}-{shot_id}-i2i", OUTPUT_ROOT,
                record["width"], record["height"])
            mid = quick_test.register_media(
                image["path"], "trial-keyframe", f"{shot_id} 关键帧(参考图).png")
            generated["keyframe"] = {"media_id": mid, "source": "comfyui_i2i",
                                     "path": image["path"]}
            provided, injected = inject_stats["images_provided"], inject_stats["injected"]
            if injected >= provided:
                reason = f"已注入 {injected} 张参考图"
            else:
                # 工作流 LoadImage 不够：如实说少喂了几张，别让报告默认"全都用上了"。
                reason = (f"工作流只有 {inject_stats['load_image_nodes']} 个 LoadImage 节点，"
                          f"只注入了 {injected}/{provided} 张参考图")
            reference_record = _reference_brief(primary, True, reason)
            reference_record["injected_count"] = injected
            reference_record["provided_count"] = provided
            reference_record["prompt_locked"] = [r.get("name") for r in refs
                                                 if visual_assets.normalize_consistency(r.get("consistency")) == "lock"]
            reference_record["avoid_applied"] = visual_assets.asset_avoid(
                [x for r in refs for x in (r.get("avoid") or [])])
        elif primary and reference_policy == "strict":
            raise RuntimeError(
                f"{shot_id} 绑定了参考图「{primary.get('name')}」v{primary.get('asset_version_no')}，"
                f"但本机没有可用的图生图工作流（{I2I_WORKFLOW}）。strict 策略拒绝退回文生图，"
                "请在 ComfyUI 保存该工作流或把策略改为 auto。")
        else:
            wf = full_episode._inject_prompt(
                json.loads(record["spec"]["base_workflow"]),
                shot_prompt, shot_negative,
                record["width"], record["height"], 1000 + index, f"{record['id']}-{shot_id}")
            result = quick_test.comfy_run(wf, f"{record['id']}-{shot_id}", timeout_seconds=300,
                                          output_root=OUTPUT_ROOT)
            image = next((f for f in result["files"] if f["kind"] in ("images", "gifs")), None)
            if not image:
                raise RuntimeError(f"{shot_id} 文生图未产出图片")
            mid = quick_test.register_media(image["path"], "trial-keyframe", f"{shot_id} 关键帧.png")
            generated["keyframe"] = {"media_id": mid, "source": "comfyui", "path": image["path"]}
            if primary:
                reference_record = _reference_brief(
                    primary, False,
                    "未配置图生图工作流，本镜按文生图执行" if reference_policy != "off"
                    else "reference_policy=off，本次不使用参考图")
    else:
        image_path = _synthetic_keyframe(
            run_dir / f"{shot_id}-keyframe.png", index, record["width"], record["height"])
        mid = quick_test.register_media(str(image_path), "trial-keyframe", f"{shot_id} 关键帧(synthetic).png")
        generated["keyframe"] = {"media_id": mid, "source": "synthetic", "path": str(image_path)}
        if primary:
            reference_record = _reference_brief(
                primary, False, "synthetic 模式不调用图像生成，参考图仅记录未使用")
    if explicit_mode == "ref_asset" and spec["source_mode"] == "ai" and not dry_run_record:
        # 用户明确要求「用参考图生这一镜」，就不能悄悄换成文生图：脸会直接漂掉。
        if not reference_paths:
            raise RuntimeError(
                f"{shot.get('id') or '本镜'} 的生成方式是 Ref-Asset，但这一镜没有解析到任何资产参考图。"
                "请先在分镜页给镜头绑定已锁定的角色/场景资产。")
        if reference_policy == "off":
            raise RuntimeError(
                f"{shot.get('id') or '本镜'} 的生成方式是 Ref-Asset，但试生产的参考图策略是 off。"
                "请把参考图策略改为 auto 或 strict。")
        if reference_policy in ("auto", "strict") and not i2i_path:
            raise RuntimeError(
                f"{shot.get('id') or '本镜'} 的生成方式是 Ref-Asset，但本机没有可用的图生图工作流"
                f"（{I2I_WORKFLOW}）。请在 ComfyUI 保存该工作流，或把生成方式改为 I2V。")
    if dry_run_record:
        generated["keyframe"]["i2i_dry_run"] = dry_run_record
        reference_record = _reference_brief(
            primary, False,
            "reference_policy=dry_run：图生图只做预演（已落盘工作流与注入参数），"
            "本镜关键帧不是参考图生成的")
    if reference_record:
        generated["keyframe"]["reference"] = reference_record
        shot["reference_applied"] = bool(reference_record.get("applied"))
    shot["image_media_id"] = generated["keyframe"]["media_id"]

    # 2) 镜头视频：绑定素材 > 关键帧首帧图生视频 > 文生视频 > FFmpeg 运镜
    video_policy = str(ctx.get("video_policy") or "auto")
    if control_mode == "i2v" and video_policy == "auto":
        # 分镜里选了 I2V：这一镜必须用首帧图生视频。工作流缺失时下面会显式报错，
        # 而不是悄悄退回 FFmpeg 运镜——那等于交付了另一个方案。
        video_policy = "i2v"
    i2v_capable = bool(ctx.get("i2v_capable"))
    keyframe_path = str(generated["keyframe"]["path"])
    i2v_dry: dict[str, Any] | None = None

    def _ken_burns(reason: str) -> dict[str, Any]:
        clip = full_episode._render_shot(
            keyframe_path, run_dir / f"{shot_id}.mp4",
            record["width"], record["height"], record["fps"],
            shot["duration_sec"], shot["motion"])
        mid = quick_test.register_media(str(clip), "trial-video", f"{shot_id} 镜头(ken_burns).mp4")
        return {"media_id": mid, "source": "ken_burns", "path": str(clip), "reason": reason}

    if bindings.get("video_media_id"):
        clip = _media_path(str(bindings["video_media_id"]))
        generated["video"] = {"media_id": bindings["video_media_id"],
                              "source": "bound", "path": str(clip)}
    elif video_policy == "dry_run":
        # 空跑只取证不提交；成片仍按真实 FFmpeg 运镜产出，并写明视频不是首帧生成的。
        i2v_dry = _video_dry_run(
            Path(keyframe_path), shot_prompt, shot_negative,
            run_dir, shot_id, object_info or None, record["width"], record["height"],
            str(record["spec"].get("video_workflow") or VIDEO_WORKFLOW))
        generated["video"] = _ken_burns(
            "video_policy=dry_run：图生视频只做预演（已落盘工作流与首帧注入），本镜视频不是 AI 生成的")
    elif video_policy == "ken_burns":
        generated["video"] = _ken_burns("video_policy=ken_burns：按要求只用 FFmpeg 运镜")
    elif video_policy == "h3_t2v":
        # MiniMax H3 文生视频：独立工作流与执行路径，不上传首帧、不复用 Wan 的约束。
        h3_path = ctx.get("h3_t2v_path")
        if not h3_path:
            raise RuntimeError(
                f"{shot_id} 的 video_policy=h3_t2v，但本机没有可用的 H3 文生视频工作流"
                f"（{record['spec'].get('h3_t2v_workflow') or H3_T2V_WORKFLOW}）。"
                "请先在 ComfyUI 保存该工作流，或把 video_policy 改为 auto/t2v。")
        try:
            video = _run_h3_t2v_workflow(
                h3_path, object_info, shot["image_prompt"],
                f"{record['id']}-{shot_id}-h3_t2v", OUTPUT_ROOT,
                record["width"], record["height"],
                duration_sec=float(shot["duration_sec"]))
        except Exception as exc:
            raise RuntimeError(
                f"{shot_id} H3 文生视频工作流执行失败（不静默降级）："
                f"{str(exc)[:600]}") from exc
        mid = quick_test.register_media(video["path"], "trial-video", f"{shot_id} H3镜头.mp4")
        generated["video"] = {"media_id": mid, "source": "h3_t2v", "path": video["path"],
                              "first_frame": None, "frames": video.get("frames"),
                              "reason": "MiniMax H3 纯文生视频（无首帧入口），自带 AAC 音频"}
    elif video_policy == "h3_i2v":
        # MiniMax H3 首帧图生视频：独立工作流与执行路径，关键帧真上传并接进 first_frame。
        h3_path = ctx.get("h3_i2v_path")
        if not h3_path:
            raise RuntimeError(
                f"{shot_id} 的 video_policy=h3_i2v，但本机没有可用的 H3 图生视频工作流"
                f"（{record['spec'].get('h3_i2v_workflow') or H3_I2V_WORKFLOW}）。"
                "请先在 ComfyUI 保存该工作流，或把 video_policy 改为 i2v/auto。")
        try:
            video = _run_h3_i2v_workflow(
                h3_path, object_info, shot["image_prompt"],
                f"{record['id']}-{shot_id}-h3_i2v", OUTPUT_ROOT,
                record["width"], record["height"], Path(keyframe_path),
                duration_sec=float(shot["duration_sec"]))
        except Exception as exc:
            raise RuntimeError(
                f"{shot_id} H3 图生视频工作流执行失败（不静默降级）："
                f"{str(exc)[:600]}") from exc
        mid = quick_test.register_media(video["path"], "trial-video", f"{shot_id} H3首帧镜头.mp4")
        generated["video"] = {"media_id": mid, "source": "h3_i2v", "path": video["path"],
                              "first_frame": video.get("first_frame"),
                              "frames": video.get("frames"),
                              "reason": "MiniMax H3 首帧图生视频（关键帧真接 first_frame），自带 AAC 音频"}
    elif video_policy in ("auto", "i2v", "t2v"):
        # i2v 与 t2v 用两张不同的工作流，各自判定可用性；t2v 必须是无首帧入口的那张。
        use_i2v = video_policy == "i2v" or (video_policy == "auto" and i2v_capable and wan_path)
        chosen = wan_path if use_i2v else ctx.get("t2v_path")
        if not chosen:
            if video_policy == "auto":
                generated["video"] = _ken_burns(
                    "没有可用的图生视频/文生视频工作流，本镜按 FFmpeg 运镜执行")
            else:
                raise RuntimeError(
                    f"{shot_id} 的 video_policy={video_policy}，但本机没有可用的"
                    f"{'图生视频（需含 LoadImage 首帧入口）' if video_policy == 'i2v' else '文生视频（需无首帧入口）'}工作流"
                    f"（i2v={record['spec'].get('video_workflow') or VIDEO_WORKFLOW}，"
                    f"t2v={record['spec'].get('t2v_workflow') or T2V_WORKFLOW}）。"
                    "请配置工作流或把 video_policy 改为 auto。")
        else:
            try:
                video = _run_video_workflow(
                    chosen, object_info, shot_prompt, shot_negative,
                    f"{record['id']}-{shot_id}-{'i2v' if use_i2v else 't2v'}", OUTPUT_ROOT,
                    record["width"], record["height"],
                    Path(keyframe_path) if use_i2v else None,
                    duration_sec=float(shot["duration_sec"]))
            except Exception as exc:
                raise RuntimeError(
                    f"{shot_id} {'图生视频' if use_i2v else '文生视频'}工作流执行失败（不静默降级）："
                    f"{str(exc)[:600]}") from exc
            source = "wan_i2v" if video["mode"] == "i2v" else "wan_ltx"
            mid = quick_test.register_media(video["path"], "trial-video", f"{shot_id} AI镜头.mp4")
            generated["video"] = {"media_id": mid, "source": source, "path": video["path"],
                                  "first_frame": video.get("first_frame"),
                                  "reason": ("关键帧作为首帧提交图生视频" if source == "wan_i2v"
                                             else "纯文生视频工作流（无首帧入口），不使用本镜关键帧")}
    else:
        generated["video"] = _ken_burns(
            "没有可用的图生视频/文生视频工作流，本镜按 FFmpeg 运镜执行" if video_policy == "auto"
            else "未配置可用视频工作流")
    if i2v_dry:
        generated["video"]["i2v_dry_run"] = i2v_dry
    shot["video_media_id"] = generated["video"]["media_id"]

    # 3) 配音
    generated["voice"] = {}
    if bindings.get("voice_media_id"):
        audio = _media_path(str(bindings["voice_media_id"]))
        generated["voice"] = {"media_id": bindings["voice_media_id"],
                              "source": "bound", "path": str(audio)}
    elif spec["with_voice"] and str(shot.get("voice_text") or "").strip():
        if piper_ready:
            try:
                audio = _piper_voice(
                    str(shot["voice_text"]), piper_model,
                    run_dir / f"{shot_id}-piper.wav")
                mid = quick_test.register_media(str(audio), "trial-voice", f"{shot_id} 配音.wav")
                generated["voice"] = {"media_id": mid, "source": "piper", "path": str(audio)}
            except Exception as exc:
                generated["voice"] = {"source": "failed", "error": str(exc)[:400]}
        elif spec["source_mode"] == "ai" and "FB_Qwen3TTSVoiceDesign" in object_info:
            try:
                audio = full_episode._tts(str(shot["voice_text"]), spec["voice_instruct"],
                                          f"{record['id']}-{shot_id}")
                mid = quick_test.register_media(audio["path"], "trial-voice", f"{shot_id} 配音.wav")
                generated["voice"] = {"media_id": mid, "source": "qwen3_tts", "path": audio["path"]}
            except Exception as exc:
                generated["voice"] = {"source": "failed", "error": str(exc)[:400]}
        else:
            generated["voice"] = {"source": "none", "reason": "未配置 Piper / Qwen3-TTS"}
    else:
        generated["voice"] = {"source": "none", "reason": "未提供配音文本"}
    if generated["voice"].get("path"):
        norm = _normalize_audio(generated["voice"]["path"], run_dir / f"{shot_id}-voice.wav")
        generated["voice"]["normalized_path"] = str(norm)
        shot["voice_media_id"] = generated["voice"].get("media_id")


def _compose_final(record: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """按当前镜头产物重新拼接、烧字幕、验收并归档成片。"""
    spec = record["spec"]
    run_dir: Path = ctx["run_dir"]
    total = int(sum(int(s.get("duration_sec") or 5) for s in record["shots"]))
    spec["total_duration_sec"] = total

    record["phase"] = "compose"
    record["progress"] = 78
    _save(record)
    videos: list[str] = []
    audios: list[str] = []
    for index, shot in enumerate(record["shots"], 1):
        generated = shot.get("generated") or {}
        video_path = (generated.get("video") or {}).get("path")
        if not video_path or not Path(str(video_path)).is_file():
            raise RuntimeError(
                f"第 {index} 镜缺少镜头文件（{video_path or '未生成'}），无法合成；请整批重跑")
        videos.append(str(video_path))
        voice = generated.get("voice") or {}
        if voice.get("path"):
            norm = Path(str(voice.get("normalized_path") or (run_dir / f"{shot['id']}-voice.wav")))
            if not norm.is_file():
                norm = _normalize_audio(voice["path"], run_dir / f"{shot['id']}-voice.wav")
                voice["normalized_path"] = str(norm)
            audios.append(str(norm))

    srt = _write_srt(record["shots"], run_dir / "episode.srt") if spec["with_subtitles"] else None
    merged = full_episode._concat_videos(videos, run_dir / "merged.mp4")
    probe = _probe(merged)
    duration = float((probe.get("format") or {}).get("duration") or 0)
    if not probe.get("available") or abs(duration - total) > 1.5:
        raise RuntimeError("拼接结果时长异常：" + json.dumps(probe, ensure_ascii=False)[:500])
    if audios:
        audio = full_episode._concat_audio(audios, run_dir / "narration.wav")
        audio_source = "shot_voice"
    else:
        audio = _silence(run_dir / "silence.wav", total)
        audio_source = "silence"
    final = _compose(merged, audio, srt, run_dir / "final.mp4", total)
    final_id = quick_test.register_media(str(final), "trial-final", spec["title"] + ".mp4")
    narration_id = (quick_test.register_media(str(audio), "trial-narration", spec["title"] + " 音轨.wav")
                    if audios else None)
    render_name = f"trial-{record['id']}.mp4"
    shutil.copy2(final, RENDER_ROOT / render_name)

    record["phase"] = "validate"
    record["progress"] = 92
    _save(record)
    from app.workstation_bridge import validate_render
    try:
        validation = validate_render(render_name)
    except HTTPException as exc:
        validation = {"valid": False, "error": str(exc.detail)}
    if not validation.get("valid"):
        raise RuntimeError("成片验收未通过：" + json.dumps(validation, ensure_ascii=False)[:600])

    # 先把成片字段落库再归档：旧实现归档时 final_media_id 还是 None，
    # 结果 FINAL 从未进入项目归档（只归档了镜头级产物）。
    record["final_media_id"] = final_id
    record["final_url"] = f"/api/v1/media/{final_id}/file"
    record["renders_name"] = render_name
    record["phase"] = "archive"
    record["progress"] = 96
    _save(record)
    archive: dict[str, Any] = {"status": "skipped", "reason": "未提供 project_id"}
    if record.get("project_id"):
        job = dict(record)
        job["video_media_id"] = final_id
        job["voice_media_id"] = narration_id
        archive = full_episode._archive_result(job, {**spec, "project_id": record["project_id"]})
    record["validation"] = validation
    record["archive"] = archive
    return {"validation": validation, "archive": archive, "audio_source": audio_source,
            "subtitle_burned": bool(srt), "duration_sec": total}


def _build_report(record: dict[str, Any], meta: dict[str, Any]) -> None:
    sources = [s.get("generated", {}).get("keyframe", {}).get("source") for s in record["shots"]]
    reference_rows = []
    dry_run_rows = []
    for shot in record["shots"]:
        keyframe = shot.get("generated", {}).get("keyframe", {})
        brief = keyframe.get("reference") or {}
        reference_rows.append({
            "shot_id": shot.get("id"), "shot_uid": shot.get("shot_uid", ""),
            "shot_code": shot.get("shot_code", ""),
            "bound_count": len(shot.get("references") or []),
            "asset_id": brief.get("asset_id"), "asset_version_no": brief.get("asset_version_no"),
            "asset_name": brief.get("name"), "role": brief.get("role"),
            "applied": bool(brief.get("applied")), "reason": brief.get("reason", ""),
        })
        dry = keyframe.get("i2i_dry_run")
        if dry:
            dry_run_rows.append({
                "shot_id": shot.get("id"), "shot_uid": shot.get("shot_uid", ""),
                "ready": bool(dry.get("ready")), "executed": bool(dry.get("executed")),
                "workflow_exists": bool(dry.get("workflow_exists")),
                "object_info_available": bool(dry.get("object_info_available")),
                "api_saved": dry.get("api_saved"), "blockers": dry.get("blockers") or [],
                "injected": dry.get("injected"),
            })
    preflight = record["spec"].get("reference_preflight") or {}
    video_preflight = record["spec"].get("video_preflight") or {}
    video_sources = [s.get("generated", {}).get("video", {}).get("source") for s in record["shots"]]
    video_rows = []
    i2v_dry_rows = []
    for shot in record["shots"]:
        video = shot.get("generated", {}).get("video", {})
        video_rows.append({
            "shot_id": shot.get("id"), "source": video.get("source"),
            "first_frame": video.get("first_frame"), "reason": video.get("reason", ""),
            "keyframe_source": shot.get("generated", {}).get("keyframe", {}).get("source"),
            # D2：分镜选的生成方式 vs 实际生效的方式，对不上时报告里一眼能看出来。
            "control_mode": shot.get("control_mode", ""),
            "control_mode_effective": shot.get("control_mode_effective", ""),
            "hero": bool(shot.get("hero")),
        })
        dry = video.get("i2v_dry_run")
        if dry:
            i2v_dry_rows.append({
                "shot_id": shot.get("id"), "ready": bool(dry.get("ready")),
                "executed": bool(dry.get("executed")),
                "workflow_exists": bool(dry.get("workflow_exists")),
                "object_info_available": bool(dry.get("object_info_available")),
                "api_saved": dry.get("api_saved"), "blockers": dry.get("blockers") or [],
                "injected": dry.get("injected"),
            })
    record["report"] = {
        "shot_count": len(record["shots"]), "duration_sec": meta["duration_sec"],
        "keyframe_sources": sources,
        "ai_generated_shots": sum(1 for x in sources if x in ("comfyui", "comfyui_i2i")),
        "img2img_shots": sum(1 for x in sources if x == "comfyui_i2i"),
        "synthetic_shots": sum(1 for x in sources if x == "synthetic"),
        "bound_shots": sum(1 for x in sources if x == "bound"),
        "video_sources": video_sources,
        "i2v_shots": sum(1 for x in video_sources if x == "wan_i2v"),
        "t2v_shots": sum(1 for x in video_sources if x == "wan_ltx"),
        "h3_t2v_shots": sum(1 for x in video_sources if x == "h3_t2v"),
        "h3_i2v_shots": sum(1 for x in video_sources if x == "h3_i2v"),
        "ken_burns_shots": sum(1 for x in video_sources if x == "ken_burns"),
        "video_policy": video_preflight.get("policy"),
        "control_modes": {str(s.get("id")): s.get("control_mode_effective", "") for s in record["shots"]},
        "hero_shots": [s.get("id") for s in record["shots"] if s.get("hero")],
        "video_details": video_rows,
        "video_preflight": {
            "workflow": video_preflight.get("workflow"),
            "workflow_exists": video_preflight.get("workflow_exists"),
            "i2v_capable": video_preflight.get("i2v_capable"),
            "load_image_nodes": video_preflight.get("load_image_nodes"),
            "video_output_nodes": video_preflight.get("video_output_nodes"),
            "object_info_available": video_preflight.get("object_info_available"),
            "executable": video_preflight.get("executable"),
            "t2v_workflow": video_preflight.get("t2v_workflow"),
            "t2v_workflow_exists": video_preflight.get("t2v_workflow_exists"),
            "t2v_capable": video_preflight.get("t2v_capable"),
            "t2v_executable": video_preflight.get("t2v_executable"),
            "h3_t2v_workflow": video_preflight.get("h3_t2v_workflow"),
            "h3_t2v_workflow_exists": video_preflight.get("h3_t2v_workflow_exists"),
            "h3_t2v_capable": video_preflight.get("h3_t2v_capable"),
            "h3_t2v_executable": video_preflight.get("h3_t2v_executable"),
            "h3_i2v_workflow": video_preflight.get("h3_i2v_workflow"),
            "h3_i2v_workflow_exists": video_preflight.get("h3_i2v_workflow_exists"),
            "h3_i2v_capable": video_preflight.get("h3_i2v_capable"),
            "h3_i2v_executable": video_preflight.get("h3_i2v_executable"),
        },
        "i2v_dry_run_shots": len(i2v_dry_rows),
        "i2v_dry_run_ready": sum(1 for r in i2v_dry_rows if r["ready"]),
        "i2v_dry_run_details": i2v_dry_rows,
        "voice_sources": [s.get("generated", {}).get("voice", {}).get("source") for s in record["shots"]],
        "audio_source": meta["audio_source"], "subtitle_burned": meta["subtitle_burned"],
        "reference_policy": preflight.get("policy"),
        "reference_bound_shots": sum(1 for r in reference_rows if r["bound_count"]),
        "reference_applied_shots": sum(1 for r in reference_rows if r["applied"]),
        "reference_details": reference_rows,
        "img2img_dry_run_shots": len(dry_run_rows),
        "img2img_dry_run_ready": sum(1 for r in dry_run_rows if r["ready"]),
        "i2i_preflight": {
            "workflow": preflight.get("i2i_workflow"),
            "workflow_exists": preflight.get("i2i_available"),
            "object_info_available": preflight.get("i2i_object_info"),
            "executable": preflight.get("i2i_executable"),
        },
        "i2i_dry_run_details": dry_run_rows,
        "revisions": {str(s.get("id")): int(s.get("revision") or 0) for s in record["shots"]},
        "validation": meta["validation"], "archive": meta["archive"],
        "note": "本报告的 source 字段来自真实执行分支；synthetic/ken_burns 不代表 AI 图生视频，"
                "reference.applied=false 表示本镜没有真正用上资产参考图；"
                "video_sources 里 wan_i2v 与 h3_i2v 才是“关键帧当首帧”的图生视频，"
                "wan_ltx 是 Wan 纯文生视频，h3_t2v 是 MiniMax H3 纯文生视频（无首帧）；"
                "两张 H3 视频链都自带 AAC 音频。"
                "i2i_dry_run_details / i2v_dry_run_details 都是空跑留证（executed=false），"
                "不代表已经生成过画面或视频。",
    }


def _execute_inner(trial_id: str) -> None:
    record = _load(trial_id)
    started = time.time()
    run_dir = RUNS_ROOT / trial_id
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        record["status"] = "running"
        record["phase"] = "preflight"
        record["progress"] = 2
        _save(record)

        ctx = _prepare_context(record, run_dir)
        record["phase"] = "shots"
        _save(record)

        count = max(1, len(record["shots"]))
        for index, shot in enumerate(record["shots"], 1):
            if _cancelled(trial_id):
                record["status"] = "cancelled"
                record["phase"] = "cancelled"
                _save(record)
                return
            shot["status"] = "running"
            record["progress"] = 5 + int(70 * (index - 1) / count)
            _save(record)
            _produce_shot(record, shot, index, ctx)
            shot["status"] = "ok"
            record["progress"] = 5 + int(70 * index / count)
            _save(record)

        meta = _compose_final(record, ctx)
        record["status"] = "succeeded"
        record["phase"] = "done"
        record["progress"] = 100
        record["stale_final"] = False
        _build_report(record, meta)
        record["error"] = None
        _save(record)
    except Exception as exc:  # noqa: BLE001
        record["status"] = "failed"
        record["phase"] = "failed"
        record["error"] = str(exc)[:1500]
        record["report"] = {"error": record["error"],
                            "note": "失败如实记录；没有生成成片就不会填写 final_media_id。"}
        _save(record)
    finally:
        with _LOCK:
            _ACTIVE.discard(trial_id)
            _CANCELLED.discard(trial_id)
        elapsed = round(time.time() - started, 1)
        report = record.get("report")
        if isinstance(report, dict):
            report["elapsed_sec"] = elapsed
        else:
            record["report"] = {"elapsed_sec": elapsed}
        _save(record)


def _regenerate_inner(trial_id: str, shot_id: str) -> None:
    """只重跑一个镜头，然后按新的镜头产物重新合成整片。"""
    record = _load(trial_id)
    started = time.time()
    run_dir = RUNS_ROOT / trial_id
    run_dir.mkdir(parents=True, exist_ok=True)
    previous = {key: record.get(key) for key in
                ("final_media_id", "final_url", "renders_name", "validation", "archive")}
    try:
        record["status"] = "running"
        record["phase"] = "shot"
        record["progress"] = 3
        record["error"] = None
        _save(record)

        ctx = _prepare_context(record, run_dir)
        shot = next((s for s in record["shots"] if s["id"] == shot_id), None)
        if not shot:
            raise RuntimeError("镜头不存在：" + shot_id)
        index = record["shots"].index(shot) + 1
        shot["status"] = "running"
        shot["revision"] = int(shot.get("revision") or 0) + 1
        shot["last_regenerated_at"] = now()
        for other in record["shots"]:
            if other is not shot and other.get("status") != "ok":
                raise RuntimeError(f"第 {record['shots'].index(other) + 1} 镜尚未生成成功，请先整批生产")
        _save(record)

        _produce_shot(record, shot, index, ctx)
        shot["status"] = "ok"
        record["progress"] = 75
        _save(record)

        meta = _compose_final(record, ctx)
        record["status"] = "succeeded"
        record["phase"] = "done"
        record["progress"] = 100
        record["stale_final"] = False
        _build_report(record, meta)
        record["report"]["last_regenerated_shot"] = shot_id
        record["error"] = None
        _save(record)
    except Exception as exc:  # noqa: BLE001
        # 重跑失败不能把上一次能看的成片一起弄丢：恢复旧字段，并明确标注 stale_final。
        record.update(previous)
        record["stale_final"] = bool(previous.get("final_media_id"))
        record["status"] = "failed"
        record["phase"] = "regenerate_failed"
        record["error"] = str(exc)[:1500]
        shot = next((s for s in record["shots"] if s["id"] == shot_id), None)
        if shot:
            shot["status"] = "failed"
        report = record.get("report")
        if not isinstance(report, dict):
            report = {}
        report["error"] = record["error"]
        report["last_regenerated_shot"] = shot_id
        report["note"] = ("单镜重跑失败；成片字段保留上一次成功版本，前端按 stale_final 标注为旧成片。"
                          if record["stale_final"] else "单镜重跑失败，当前没有可用成片。")
        record["report"] = report
        _save(record)
    finally:
        with _LOCK:
            _ACTIVE.discard(trial_id)
            _CANCELLED.discard(trial_id)
        elapsed = round(time.time() - started, 1)
        report = record.get("report")
        if not isinstance(report, dict):
            report = {"elapsed_sec": elapsed}
        report["last_regenerate_elapsed_sec"] = elapsed
        record["report"] = report
        _save(record)


class ShotRegenerateBody(BaseModel):
    image_prompt: str | None = None
    voice_text: str | None = None
    motion: str | None = None
    duration_sec: int | None = None


@router.post("/{trial_id}/shots/{shot_id}/regenerate")
def regenerate_shot(trial_id: str, shot_id: str, body: ShotRegenerateBody) -> dict[str, Any]:
    record = _load(trial_id)
    if record["status"] == "running":
        raise HTTPException(409, "任务运行中，不能重跑镜头")
    if not (record.get("spec") or {}).get("preflight"):
        raise HTTPException(400, "该任务还没有整批生产过；请先执行一次整批生产，再单镜重跑")
    shot = next((s for s in record["shots"] if s["id"] == shot_id), None)
    if not shot:
        raise HTTPException(404, "镜头不存在：" + shot_id)
    if body.image_prompt is not None:
        text = body.image_prompt.strip()
        if not text:
            raise HTTPException(400, "画面提示词不能为空")
        shot["image_prompt"] = text
    if body.voice_text is not None:
        shot["voice_text"] = body.voice_text.strip()
    if body.motion is not None:
        if body.motion not in MOTIONS:
            raise HTTPException(400, f"运镜必须是 {', '.join(MOTIONS)} 之一")
        shot["motion"] = body.motion
    if body.duration_sec is not None:
        seconds = int(body.duration_sec)
        if not 2 <= seconds <= 15:
            raise HTTPException(400, "镜头时长需在 2–15 秒")
        shot["duration_sec"] = seconds
    total = sum(int(s.get("duration_sec") or 5) for s in record["shots"])
    if total > 90:
        raise HTTPException(400, f"镜头总时长 {total}s 超过 90s 上限，请缩短后再重跑")
    with _LOCK:
        if trial_id in _ACTIVE:
            raise HTTPException(409, "任务已在队列中")
        _ACTIVE.add(trial_id)
    # 同步置为 queued：否则后台线程起来之前，前端轮询会看到上一次的 succeeded，
    # 误以为重跑已经完成。
    record["status"] = "queued"
    record["phase"] = "queued"
    record["progress"] = 0
    record["updated_at"] = now()
    _save(record)
    threading.Thread(target=_regenerate, args=(trial_id, shot_id), daemon=True,
                     name="80era-trial-regen-" + trial_id).start()
    return {"trial_id": trial_id, "shot_id": shot_id, "queued": True,
            "duration_sec": shot["duration_sec"], "total_duration_sec": total,
            "message": "单镜重跑已在后台启动，完成后会重新合成整片。"}


@router.post("/i2i/dry-run")
def i2i_dry_run(body: I2IDryRunRequest) -> dict[str, Any]:
    """图生图空跑：不建任务、不生成图片，只把参考图与工作流注入链路走一遍并留证。

    装了 ComfyUI 时同一接口会真实读取 /object_info 并把注入后的 API 工作流落盘，
    ready=true 表示“这条链可以真跑了”；没装时 ready=false 并逐条列出缺口。
    """
    shots_in: list[dict[str, str]] = [s.model_dump() for s in body.shots]
    if not shots_in and body.shot_uids:
        shots_in = [{"shot_uid": uid, "shot_code": "", "image_prompt": ""} for uid in body.shot_uids]
    if not shots_in:
        raise HTTPException(400, "至少提供一个镜头（shots 或 shot_uids）")

    object_info: dict[str, Any] = {}
    object_error = None
    try:
        object_info = quick_test.comfy_get("/object_info", timeout=30) or {}
    except Exception as exc:  # 没装 ComfyUI 是预期状态，不是错误
        object_error = str(exc)[:200]

    job_id = "i2i-" + uuid.uuid4().hex[:12]
    run_dir = DRY_RUN_ROOT / job_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # 空跑也用项目规格：否则预演的尺寸和真跑不一样，等于白预演。
    size = project_spec.resolve_size(body.project_id, body.width, body.height)
    with connect() as con:
        resolved = visual_assets.resolve_for_shots(con, body.project_id, shots_in)

    rows: list[dict[str, Any]] = []
    for shot, item in zip(shots_in, resolved):
        bindings = item["bindings"]
        # 和真跑同一条取图顺序：各资产的角度组按优先级接起来，去重后一起进工作流。
        paths: list[Path] = []
        for binding in bindings:
            for path in binding.get("reference_paths") or (
                    [binding["cover_path"]] if binding.get("cover_path") else []):
                candidate = Path(str(path))
                if candidate not in paths:
                    paths.append(candidate)
        # 按进工作流的顺序列出这一镜会用到的图：出片脸漂时先看这里喂了几张、哪几张。
        feed = [{"url": x.get("url"), "angle": x.get("angle"), "angle_label": x.get("angle_label"),
                 "asset_id": b.get("asset_id"), "asset_name": b.get("name")}
                for b in bindings for x in (b.get("references") or []) if x.get("path")]
        # 和真跑同一份提示词：锁定描述与禁用词都算进去，预演才代表真跑。
        prompt = visual_assets.compose_prompt(shot.get("image_prompt") or "", bindings)
        negative = visual_assets.compose_negative(full_episode._COMMON_NEGATIVE, bindings)
        base = {"shot_uid": shot.get("shot_uid", ""), "shot_code": shot.get("shot_code", ""),
                "bound_count": len(bindings), "reference_count": len(paths),
                "reference_images": feed,
                "prompt_chars": len(prompt),
                "locked_assets": [b.get("name") for b in bindings
                                  if visual_assets.normalize_consistency(b.get("consistency")) == "lock"],
                "avoid": visual_assets.asset_avoid([x for b in bindings for x in (b.get("avoid") or [])])}
        if not paths:
            rows.append({**base, "ready": False, "executed": False, "blockers": [
                "本镜没有可用的资产参考图（未绑定，或绑定资产的封面/角度图在本机都不存在）"]})
            continue
        record = _i2i_dry_run(
            paths, prompt, negative, run_dir,
            str(shot.get("shot_uid") or shot.get("shot_code") or "shot"),
            object_info or None, size["width"], size["height"], body.workflow)
        rows.append({**base, **{k: record.get(k) for k in
                                ("ready", "executed", "blockers", "injected", "api_saved",
                                 "static", "reference", "reference_files", "workflow_path",
                                 "workflow_exists")}})

    summary = {
        "job_id": job_id, "project_id": body.project_id, "created_at": now(),
        "workflow": body.workflow or I2I_WORKFLOW, "denoise": I2I_DENOISE,
        "object_info_available": bool(object_info), "object_info_error": object_error,
        "shot_count": len(rows),
        "ready_count": sum(1 for r in rows if r.get("ready")),
        "executed": False,
        "note": "空跑只验证链路，不提交 ComfyUI 生成；ready=true 表示接通 ComfyUI 后这条链可以真跑。",
        "shots": rows,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    summary["report_path"] = str(run_dir / "summary.json")
    return summary


@router.post("/i2v/dry-run")
def i2v_dry_run(body: I2VDryRunRequest) -> dict[str, Any]:
    """图生视频空跑：拿已完成试生产的镜头关键帧当首帧，验证首帧注入链路并留证。

    不提交生成；ready=true 表示装好 ComfyUI 后这条 i2v 链可以直接跑。
    """
    record = _load(body.trial_id)
    shots = record["shots"]
    if body.shot_ids:
        wanted = set(body.shot_ids)
        shots = [s for s in shots if str(s.get("id")) in wanted]
        if not shots:
            raise HTTPException(400, "该试生产里找不到这些镜头：" + "、".join(sorted(wanted)[:5]))
    if not shots:
        raise HTTPException(400, "该试生产没有镜头")

    object_info: dict[str, Any] = {}
    object_error = None
    try:
        object_info = quick_test.comfy_get("/object_info", timeout=30) or {}
    except Exception as exc:  # 没装 ComfyUI 是预期状态，不是错误
        object_error = str(exc)[:200]

    job_id = "i2v-" + uuid.uuid4().hex[:12]
    run_dir = VIDEO_DRY_RUN_ROOT / job_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # 不传尺寸时沿用该次试生产的规格：空跑必须和真跑同一个尺寸才有意义。
    width = int(body.width or record.get("width") or 768)
    height = int(body.height or record.get("height") or 1280)
    rows: list[dict[str, Any]] = []
    for shot in shots:
        keyframe = (shot.get("generated") or {}).get("keyframe") or {}
        frame_path = str(keyframe.get("path") or "")
        base = {"shot_id": shot.get("id"), "shot_uid": shot.get("shot_uid", ""),
                "keyframe_source": keyframe.get("source"),
                "keyframe_path": frame_path or None}
        if not frame_path or not Path(frame_path).is_file():
            rows.append({**base, "ready": False, "executed": False, "blockers": [
                "本镜没有可用的关键帧文件，图生视频没有首帧可注入"]})
            continue
        item = _video_dry_run(
            Path(frame_path), str(shot.get("image_prompt") or ""),
            full_episode._COMMON_NEGATIVE, run_dir,
            f"{body.trial_id}-{shot.get('id')}",
            object_info or None, width, height, body.workflow)
        rows.append({**base, **{k: item.get(k) for k in
                                ("ready", "executed", "blockers", "injected", "api_saved",
                                 "static", "first_frame", "workflow_path", "workflow_exists")}})

    summary = {
        "job_id": job_id, "trial_id": body.trial_id, "created_at": now(),
        "workflow": body.workflow or VIDEO_WORKFLOW,
        "object_info_available": bool(object_info), "object_info_error": object_error,
        "shot_count": len(rows), "ready_count": sum(1 for r in rows if r.get("ready")),
        "executed": False,
        "note": "空跑只验证首帧注入链路，不提交 ComfyUI 生成；"
                "ready=true 表示接通 ComfyUI 后这些镜头可以直接跑图生视频。",
        "shots": rows,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    summary["report_path"] = str(run_dir / "summary.json")
    return summary


def _coordinate_trial(trial_id,fn):
    from app.compute_serial import wait_run
    def waiting(message):
        record=_load(trial_id);record['status']='queued';record['phase']='waiting_gpu';record['error']=message;_save(record)
    def cancelled():
        record=_load(trial_id);record['status']='cancelled';record['phase']='cancelled';record['error']=None;_save(record)
        with _LOCK:_ACTIVE.discard(trial_id);_CANCELLED.discard(trial_id)
    try:return wait_run(fn,'comfy','试生产 · '+trial_id,waiting,lambda:trial_id in _CANCELLED,cancelled)
    except BaseException:
        with _LOCK:_ACTIVE.discard(trial_id)
        raise

def _execute(trial_id):return _coordinate_trial(trial_id,lambda:_execute_inner(trial_id))
def _regenerate(trial_id,shot_id):return _coordinate_trial(trial_id,lambda:_regenerate_inner(trial_id,shot_id))

@router.post("/{trial_id}/run")
def run_trial(trial_id: str) -> dict[str, Any]:
    record = _load(trial_id)
    if record["status"] in {"running", "succeeded"}:
        raise HTTPException(409, "任务正在运行或已成功；重跑单个镜头请用单镜重跑，整批重做请新建任务")
    with _LOCK:
        if trial_id in _ACTIVE:
            raise HTTPException(409, "任务已在队列中")
        _ACTIVE.add(trial_id)
    thread = threading.Thread(target=_execute, args=(trial_id,), daemon=True,
                              name="80era-trial-" + trial_id)
    thread.start()
    return {"trial_id": trial_id, "status": "queued", "message": "试生产已在后台启动，请轮询 /trial-productions/{id}。"}


@router.get("/{trial_id}/report")
def trial_report(trial_id: str) -> dict[str, Any]:
    record = _load(trial_id)
    return {"trial_id": trial_id, "status": record["status"], "phase": record["phase"],
            "progress": record["progress"], "report": record.get("report"),
            "validation": record.get("validation"), "final_url": record.get("final_url"),
            "error": record.get("error")}
