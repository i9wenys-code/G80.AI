"""多项目 / 多集批量生产队列：把 6 镜整集执行器接入可调度闭环。

架构边界：
- Worker 的 tasks 表只处理三种单步任务；整集 Job 内部同时占用 GPU（文生图/TTS）
  与 CPU（FFmpeg），因此批次队列单独建表，不混入 tasks 的并发统计。
- 批次/任务项状态落 SQLite（可聚合、可重启恢复）；逐镜步骤与产物仍由
  full_episode 的 Job 文件保存。两边的 final 状态由调度器单向同步。
- 每个任务项关联一条 9 阶段整集流水线。没有真实素材的阶段标 skipped，
  绝不把"已登记流程"伪装成"已完成生成"。
- 质检、归档、备份都调用现有实现；失败如实记录，不做静默成功。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import connect, init_db, now
from app import project_spec
from app.pipeline_stages import EPISODE_PIPELINE_STAGES

router = APIRouter(prefix="/api/v1/batch-production", tags=["batch-production"])

SETTINGS_KEY = "batch_scheduler_config"
TERMINAL_JOB = {"succeeded", "failed", "cancelled"}
TERMINAL_ITEM = {"succeeded", "failed", "cancelled", "skipped"}
TERMINAL_BATCH = {"completed", "failed", "cancelled"}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "max_concurrent": 1,
    "max_retries": 1,
    "retry_delay_sec": 10,
    "poll_interval_sec": 3,
    "auto_quality": True,
    "auto_backup": True,
    "max_items_per_batch": 50,
}

_STOP = threading.Event()
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_THREAD: threading.Thread | None = None


# ---------------------------------------------------------------------------
# 表与配置
# ---------------------------------------------------------------------------
def init_tables() -> None:
    init_db()
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS batch_runs(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
          template_id TEXT, project_count INTEGER NOT NULL, episode_count INTEGER NOT NULL,
          config TEXT NOT NULL, context TEXT NOT NULL, summary TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          started_at TEXT, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS batch_items(
          id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, seq INTEGER NOT NULL,
          project_id TEXT, project_name TEXT NOT NULL, episode_name TEXT NOT NULL,
          job_id TEXT NOT NULL, pipeline_id TEXT NOT NULL,
          status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          quality_review_id TEXT, archive_ok INTEGER NOT NULL DEFAULT 0,
          video_media_id TEXT, error TEXT, result TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_batch_items_batch ON batch_items(batch_id, seq);
        CREATE INDEX IF NOT EXISTS idx_batch_items_status ON batch_items(status);
        """)


def get_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,)).fetchone()
    if row:
        try:
            cfg.update(json.loads(row["value"]))
        except (ValueError, TypeError):
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (SETTINGS_KEY, json.dumps(cfg, ensure_ascii=False), now()),
        )
    return cfg


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
class BatchEpisode(BaseModel):
    episode_no: int | None = Field(default=None, ge=1, le=10000)
    episode_name: str = Field(default="", max_length=80)
    title: str = Field(default="", max_length=120)
    voice_text: str = Field(default="", max_length=20000)
    shots: list[dict[str, Any]] | None = Field(default=None, max_length=12)


class BatchProject(BaseModel):
    project_id: str | None = None
    project_name: str = Field(min_length=1, max_length=120)
    episodes: list[BatchEpisode] | None = Field(default=None, max_length=50)


class BatchRequest(BaseModel):
    name: str = Field(default="", max_length=120)
    template_id: str = Field(default="six_shot_30s", max_length=64)
    projects: list[BatchProject] = Field(min_length=1, max_length=20)
    start_episode: int = Field(default=1, ge=1, le=10000)
    count: int = Field(default=1, ge=1, le=50)
    # 留空 = 每个项目读自己的参数表（没设过规格的项目即 768×1280 / 24fps）。
    # 批量可能跨项目，所以尺寸按项目逐个解析，不能在这里写死一个默认值。
    width: int | None = Field(default=None, ge=256, le=2048)
    height: int | None = Field(default=None, ge=256, le=2048)
    fps: int | None = Field(default=None, ge=8, le=60)
    with_voice: bool = True
    voice_mode: str = Field(default="single")
    voice_instruct: str = Field(default="清晰自然的普通话旁白，节奏平稳", max_length=300)
    source_text: str = Field(default="", max_length=2_000_000)
    storyboard_ref: str = Field(default="", max_length=120)
    asset_refs: list[str] = Field(default_factory=list, max_length=20)
    archive: bool = True
    auto_quality: bool | None = None
    auto_backup: bool | None = None
    max_retries: int | None = Field(default=None, ge=0, le=3)


# ---------------------------------------------------------------------------
# 持久化辅助
# ---------------------------------------------------------------------------
def _save_batch(row: dict[str, Any]) -> None:
    with connect() as con:
        con.execute(
            "UPDATE batch_runs SET status=?,config=?,context=?,summary=?,updated_at=?,"
            "started_at=?,finished_at=? WHERE id=?",
            (row["status"], json.dumps(row["config"], ensure_ascii=False),
             json.dumps(row["context"], ensure_ascii=False),
             json.dumps(row["summary"], ensure_ascii=False),
             row["updated_at"], row.get("started_at"), row.get("finished_at"), row["batch_id"]),
        )


def _batch_obj(row: Any, with_items: bool = False) -> dict[str, Any]:
    obj = {
        "batch_id": row["id"], "name": row["name"], "status": row["status"],
        "template_id": row["template_id"], "project_count": row["project_count"],
        "episode_count": row["episode_count"],
        "config": json.loads(row["config"]), "context": json.loads(row["context"]),
        "summary": json.loads(row["summary"]),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "started_at": row["started_at"], "finished_at": row["finished_at"],
    }
    if with_items:
        with connect() as con:
            items = con.execute("SELECT * FROM batch_items WHERE batch_id=? ORDER BY seq",
                                (row["id"],)).fetchall()
        obj["items"] = [_item_obj(x) for x in items]
    return obj


def _item_obj(row: Any) -> dict[str, Any]:
    return {
        "item_id": row["id"], "batch_id": row["batch_id"], "seq": row["seq"],
        "project_id": row["project_id"], "project_name": row["project_name"],
        "episode_name": row["episode_name"], "job_id": row["job_id"],
        "pipeline_id": row["pipeline_id"], "status": row["status"],
        "attempts": row["attempts"], "quality_review_id": row["quality_review_id"],
        "archive_ok": bool(row["archive_ok"]), "video_media_id": row["video_media_id"],
        "error": row["error"], "result": json.loads(row["result"]) if row["result"] else None,
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
    }


def _load_batch(batch_id: str) -> dict[str, Any]:
    with connect() as con:
        row = con.execute("SELECT * FROM batch_runs WHERE id=?", (batch_id,)).fetchone()
    if not row:
        raise HTTPException(404, "批次不存在")
    return _batch_obj(row, with_items=True)


def _update_item(item_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now()
    assignments = ",".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE batch_items SET {assignments} WHERE id=?",
                    (*fields.values(), item_id))


def _summarize(items: list[dict[str, Any]]) -> dict[str, int]:
    summary = {"total": len(items)}
    for item in items:
        summary[item["status"]] = summary.get(item["status"], 0) + 1
    return summary


def _refresh_batch(batch_id: str) -> dict[str, Any]:
    batch = _load_batch(batch_id)
    batch["summary"] = _summarize(batch["items"])
    batch["updated_at"] = now()
    if batch["status"] in TERMINAL_BATCH:
        _save_batch(batch)
        return batch
    if all(item["status"] in TERMINAL_ITEM for item in batch["items"]):
        batch["status"] = "completed" if batch["summary"].get("succeeded") else "failed"
        batch["finished_at"] = now()
    _save_batch(batch)
    return batch


# ---------------------------------------------------------------------------
# 批次展开
# ---------------------------------------------------------------------------
def _split_voice(text: str, shot_count: int) -> list[str]:
    """整段旁白放首镜；用 | 或换行分隔时逐镜分配，供 single 模式拼回。"""
    parts = [p.strip() for p in re.split(r"[|\n]", text or "") if p.strip()]
    if 2 <= len(parts) <= shot_count:
        return parts + [""] * (shot_count - len(parts))
    return ([text] + [""] * (shot_count - 1)) if text else [""] * shot_count


def _media_exists(media_id: str) -> bool:
    if not media_id:
        return False
    with connect() as con:
        return con.execute("SELECT 1 FROM media_assets WHERE id=?", (media_id,)).fetchone() is not None


def _create_pipeline(project_name: str, episode_name: str, source_text: str,
                     con: Any | None = None) -> str:
    stages = []
    for item in EPISODE_PIPELINE_STAGES:
        stages.append({**item, "status": "pending", "artifacts": {}, "notes": "", "completed_at": None})
    stages[0]["status"] = "ready"
    rid = str(uuid.uuid4())
    values = (rid, project_name, episode_name, "local", "in_progress", source_text,
              json.dumps(stages, ensure_ascii=False), now(), now())
    sql = ("INSERT INTO episode_pipelines(id,project_name,episode_name,execution_mode,status,"
           "source_text,stages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)")
    if con is None:
        with connect() as own:
            own.execute(sql, values)
    else:
        con.execute(sql, values)
    return rid


@router.post("/batches")
def create_batch(req: BatchRequest) -> dict[str, Any]:
    from app import full_episode as fe

    cfg = get_config()
    if not fe.SIX_SHOT_TEMPLATES.get(req.template_id) and not any(
        p.episodes and any(e.shots for e in p.episodes) for p in req.projects
    ):
        raise HTTPException(400, "模板不存在，且未提供自定义镜头")
    if req.voice_mode not in fe.VOICE_MODES:
        raise HTTPException(400, "voice_mode 无效")
    if req.storyboard_ref and not _media_exists(req.storyboard_ref):
        raise HTTPException(400, "storyboard_ref 不是已登记的 media_id")
    if any(not _media_exists(x) for x in req.asset_refs):
        raise HTTPException(400, "asset_refs 含未登记的 media_id")

    episodes: list[tuple[BatchProject, BatchEpisode, int]] = []
    for project in req.projects:
        if project.episodes:
            selected = project.episodes
        else:
            selected = [BatchEpisode(episode_no=req.start_episode + i) for i in range(req.count)]
        for ep in selected:
            episodes.append((project, ep, len(episodes) + 1))
    if not episodes or len(episodes) > cfg["max_items_per_batch"]:
        raise HTTPException(400, f"任务项数量必须为 1–{cfg['max_items_per_batch']}")

    batch_id = ("batch-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                + "-" + uuid.uuid4().hex[:6])
    batch_cfg = {
        "max_concurrent": int(cfg["max_concurrent"]),
        "max_retries": int(req.max_retries if req.max_retries is not None else cfg["max_retries"]),
        "retry_delay_sec": int(cfg["retry_delay_sec"]),
        "poll_interval_sec": int(cfg["poll_interval_sec"]),
        "auto_quality": bool(req.auto_quality if req.auto_quality is not None else cfg["auto_quality"]),
        "auto_backup": bool(req.auto_backup if req.auto_backup is not None else cfg["auto_backup"]),
        "enabled": bool(cfg["enabled"]),
    }
    # 尺寸按项目逐个解析：批量可跨项目，各项目规格可能不同。没设过规格的落到全站默认。
    sizes = {
        (p.project_id or p.project_name): project_spec.resolve_size(
            p.project_id, req.width, req.height, req.fps)
        for p in req.projects
    }
    context = {
        "template_id": req.template_id, "source_text": req.source_text,
        "storyboard_ref": req.storyboard_ref, "asset_refs": req.asset_refs,
        "archive": req.archive, "with_voice": req.with_voice, "voice_mode": req.voice_mode,
        "voice_instruct": req.voice_instruct,
        "size": next(iter(sizes.values())) if len(sizes) == 1 else None,
        "sizes": sizes,
    }
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO batch_runs(id,name,status,template_id,project_count,episode_count,"
            "config,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (batch_id, req.name or f"批量生产 {batch_id}", "queued", req.template_id,
             len(req.projects), len(episodes), json.dumps(batch_cfg, ensure_ascii=False),
             json.dumps(context, ensure_ascii=False),
             json.dumps({"total": len(episodes), "queued": len(episodes)}, ensure_ascii=False), ts, ts),
        )
        items: list[dict[str, Any]] = []
        for project, ep, seq in episodes:
            template = fe.SIX_SHOT_TEMPLATES.get(req.template_id, {})
            shots = template.get("shots", [])
            voices = _split_voice(ep.voice_text, len(shots)) if ep.voice_text else [""] * len(shots)
            overrides = []
            for index, shot in enumerate(shots):
                merged = dict(shot)
                if ep.shots and index < len(ep.shots):
                    merged.update({k: v for k, v in ep.shots[index].items() if k in
                                   {"id", "title", "image_prompt", "motion_prompt", "motion", "duration_sec"}})
                # 未提供本集旁白时，只有第一集沿用模板旁白；避免多集批量时每集台词重复。
                if ep.voice_text or seq == 1:
                    if voices[index]:
                        merged["voice_text"] = voices[index]
                else:
                    merged["voice_text"] = ""
                overrides.append(merged)
            episode_no = ep.episode_no or (req.start_episode + seq - 1)
            episode_name = ep.episode_name or f"第{episode_no:02d}集"
            title = ep.title or f"{project.project_name}·{episode_name}"
            size = sizes.get(project.project_id or project.project_name) or project_spec.resolve_size(
                project.project_id, req.width, req.height, req.fps)
            job = fe.prepare_job(fe.FullEpisodeRequest(
                template_id=req.template_id, title=title, shots=overrides or None,
                width=size["width"], height=size["height"], fps=size["fps"],
                with_voice=req.with_voice, voice_mode=req.voice_mode,
                voice_instruct=req.voice_instruct, project_id=project.project_id,
                archive=req.archive,
            ))
            pipeline_id = _create_pipeline(project.project_name, episode_name, req.source_text, con=con)
            item_id = str(uuid.uuid4())
            con.execute(
                "INSERT INTO batch_items(id,batch_id,seq,project_id,project_name,episode_name,"
                "job_id,pipeline_id,status,attempts,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, batch_id, seq, project.project_id, project.project_name,
                 episode_name, job["job_id"], pipeline_id, "queued", 0, ts, ts),
            )
            items.append({"item_id": item_id, "seq": seq, "project_name": project.project_name,
                          "episode_name": episode_name, "job_id": job["job_id"], "status": "queued",
                          "size": {"width": size["width"], "height": size["height"],
                                   "fps": size["fps"], "source": size["source"]}})
    _ensure_scheduler()
    return {"batch_id": batch_id, "status": "queued", "created_count": len(items),
            "items": items, "poll_url": f"/api/v1/batch-production/batches/{batch_id}"}


# ---------------------------------------------------------------------------
# 调度器
# ---------------------------------------------------------------------------
def _ensure_scheduler() -> None:
    if not get_config().get("enabled", True):
        return
    with _SCHEDULER_LOCK:
        global _SCHEDULER_THREAD
        if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
            return
        _STOP.clear()
        _SCHEDULER_THREAD = threading.Thread(target=_scheduler_loop, name="80era-batch-scheduler",
                                             daemon=True)
        _SCHEDULER_THREAD.start()


def _scheduler_loop() -> None:
    while not _STOP.is_set():
        try:
            _tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[batch-production] tick error: {exc}", flush=True)
        _STOP.wait(max(1, int(get_config().get("poll_interval_sec", 3))))


def _tick() -> None:
    with connect() as con:
        rows = con.execute(
            "SELECT id FROM batch_runs WHERE status IN ('queued','running') ORDER BY created_at"
        ).fetchall()
    for row in rows:
        _process_batch(row["id"])


def _process_batch(batch_id: str) -> None:
    batch = _load_batch(batch_id)
    if batch["status"] == "queued":
        batch["status"] = "running"
        batch["started_at"] = now()
        _save_batch(batch)

    for item in batch["items"]:
        if item["status"] == "running":
            _watch_item(batch, item)

    batch = _load_batch(batch_id)
    if batch["status"] in ("paused", "cancelled"):
        _refresh_batch(batch_id)
        return

    running = sum(1 for x in batch["items"] if x["status"] == "running")
    capacity = max(0, int(batch["config"].get("max_concurrent", 1)) - running)
    for item in batch["items"]:
        if capacity <= 0:
            break
        if item["status"] != "queued":
            continue
        _start_item(batch, item)
        capacity -= 1

    finished = _refresh_batch(batch_id)
    if finished["status"] in TERMINAL_BATCH and finished["config"].get("auto_backup") \
            and not finished["summary"].get("backup_id"):
        _backup_batch(finished)


def _start_item(batch: dict[str, Any], item: dict[str, Any]) -> None:
    from app import full_episode as fe

    try:
        fe.start_job(item["job_id"])
        _update_item(item["item_id"], status="running", error=None)
    except Exception as exc:  # noqa: BLE001
        _update_item(item["item_id"], status="failed", error=str(exc)[:1200],
                     finished_at=now())


def _watch_item(batch: dict[str, Any], item: dict[str, Any]) -> None:
    from app import full_episode as fe

    try:
        job = fe._load_job(item["job_id"])
    except Exception as exc:  # noqa: BLE001
        _update_item(item["item_id"], status="failed", error=str(exc)[:1200], finished_at=now())
        return
    status = job.get("status")
    if status not in TERMINAL_JOB:
        return

    if status == "cancelled":
        _update_item(item["item_id"], status="cancelled", error="任务被取消", finished_at=now())
        return

    if status == "failed":
        attempts = int(item["attempts"] or 0)
        limit = int(batch["config"].get("max_retries", 1))
        if attempts < limit and batch["status"] not in ("cancelled", "paused"):
            last_error = str(job.get("error") or "整集任务失败")
            try:
                job["status"] = "queued"
                job["phase"] = "queued"
                job["progress"] = 0
                job["error"] = None
                job["steps"] = []
                job["shots"] = []
                fe._save(job)
                _update_item(item["item_id"], status="queued", attempts=attempts + 1,
                             error="上一步失败，已按策略重试：" + last_error[:400])
            except Exception as exc:  # noqa: BLE001
                _update_item(item["item_id"], status="failed", error=str(exc)[:1200], finished_at=now())
        else:
            _update_item(item["item_id"], status="failed",
                         error=str(job.get("error") or "整集任务失败")[:1500], finished_at=now())
        return

    archive = job.get("archive") or {}
    # full_episode 的归档契约是 status=ok + valid=true，不是 ok 字段。
    archive_ok = str(archive.get("status")) == "ok" and archive.get("valid") is True
    result: dict[str, Any] = {
        "job_id": item["job_id"], "video_media_id": job.get("video_media_id"),
        "video_url": job.get("video_url"), "duration_sec": job.get("duration_sec"),
        "size_bytes": job.get("size_bytes"), "elapsed_sec": job.get("elapsed_sec"),
        "archive_ok": archive_ok,
        "note": job.get("note", ""),
    }
    review_id = None
    if batch["config"].get("auto_quality"):
        try:
            review = _quality_check(batch, item, job)
            review_id = review.get("review_id")
            result["quality"] = {
                "review_id": review_id, "score": review.get("score"),
                "status": review.get("status"), "findings": len(review.get("findings", [])),
                "limitations": len(review.get("limitations", [])),
            }
        except Exception as exc:  # noqa: BLE001
            result["quality_error"] = str(exc)[:600]
    _update_pipeline(batch, item, job, review_id)
    _update_item(item["item_id"], status="succeeded", video_media_id=job.get("video_media_id"),
                 quality_review_id=review_id, archive_ok=1 if result["archive_ok"] else 0,
                 result=json.dumps(result, ensure_ascii=False), error=None, finished_at=now())


def _quality_check(batch: dict[str, Any], item: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    from app.main import create_quality_review

    media_items: list[dict[str, Any]] = []
    if job.get("video_media_id"):
        media_items.append({"mediaId": job["video_media_id"], "type": "video",
                            "name": f"{item['episode_name']}成片.mp4", "shotId": "final"})
    if job.get("voice_media_id"):
        media_items.append({"mediaId": job["voice_media_id"], "type": "audio",
                            "name": "整集旁白.wav", "shotId": "voice"})
    if not media_items:
        raise RuntimeError("成片未登记 media_assets，跳过质检")
    return create_quality_review({"project_name": item["project_name"],
                                  "checks": ["technical", "avsync"], "media_items": media_items})


def _update_pipeline(batch: dict[str, Any], item: dict[str, Any], job: dict[str, Any],
                     review_id: str | None) -> None:
    context = batch["context"]
    shots = job.get("shots") or []
    images = [x["image_media_id"] for x in shots if x.get("image_media_id")]
    clips = [x["video_media_id"] for x in shots if x.get("video_media_id")]
    archive = job.get("archive") or {}
    manifest = archive.get("manifest_path") or ""

    refs: dict[str, tuple[str, str]] = {
        "story": ("completed" if context.get("source_text") else "skipped",
                  f"batch:{batch['batch_id']}:source_text" if context.get("source_text") else "批次未提供原文，未生成剧本资产"),
        "storyboard": ("completed" if context.get("storyboard_ref") else "skipped",
                       context.get("storyboard_ref") or "批次未提供分镜资产"),
        "assets": ("completed" if context.get("asset_refs") else "skipped",
                   ",".join(context.get("asset_refs", [])) or "批次未提供角色/场景资产"),
        "images": ("completed" if images else "skipped", ",".join(images) or "无关键帧产物"),
        "videos": ("completed" if clips else "skipped", ",".join(clips) or "无镜头产物"),
        "voice": ("completed" if job.get("voice_media_id") else "skipped",
                  job.get("voice_media_id") or "未生成旁白"),
        "edit": ("completed" if job.get("video_media_id") else "skipped",
                 f"full-episode:{item['job_id']}" if job.get("video_media_id") else "无成片"),
        "quality": ("completed" if review_id else "skipped", review_id or "未执行自动质检"),
        "publish": ("completed" if manifest else "skipped", manifest or "未生成归档清单"),
    }
    stages = []
    for stage in EPISODE_PIPELINE_STAGES:
        status, ref = refs.get(stage["id"], ("skipped", "未映射"))
        stages.append({**stage, "status": status,
                       "artifacts": {stage["required"][0]: ref},
                       "notes": "由批量生产队列按真实产物自动回填；skipped 表示该阶段无真实资产/产物。",
                       "completed_at": now() if status == "completed" else None})
    if all(x["status"] == "completed" for x in stages):
        status = "completed"
    elif any(x["status"] == "skipped" for x in stages):
        # 有阶段无真实素材：不是"进行中"，而是部分阶段有真实产物。
        status = "partial"
    else:
        status = "in_progress"
    with connect() as con:
        con.execute("UPDATE episode_pipelines SET status=?,stages=?,updated_at=? WHERE id=?",
                    (status, json.dumps(stages, ensure_ascii=False), now(), item["pipeline_id"]))


def _backup_batch(batch: dict[str, Any]) -> dict[str, Any]:
    from app.backup_center import create_backup, verify_backup

    summary = dict(batch.get("summary") or {})
    try:
        backup = create_backup(note=f"批量生产批次 {batch['batch_id']} 完成", label="batch")
        verified = verify_backup(backup["id"])
        summary["backup_id"] = backup["id"]
        summary["backup_verify"] = bool(verified.get("ok"))
        if not verified.get("ok"):
            summary["backup_problems"] = str(verified.get("problems", []))[:600]
        result = {"backup_id": backup["id"], "verified": summary["backup_verify"]}
    except Exception as exc:  # noqa: BLE001
        summary["backup_error"] = str(exc)[:600]
        summary["backup_verify"] = False
        result = {"backup_id": None, "verified": False, "error": str(exc)[:600]}
    batch["summary"] = summary
    _save_batch(batch)
    return result


# ---------------------------------------------------------------------------
# 控制与查询 API
# ---------------------------------------------------------------------------
@router.get("/scheduler")
def scheduler_status() -> dict[str, Any]:
    cfg = get_config()
    with connect() as con:
        counts = {}
        for row in con.execute("SELECT status,COUNT(*) AS n FROM batch_items GROUP BY status"):
            counts[row["status"]] = row["n"]
        batches = con.execute("SELECT status,COUNT(*) AS n FROM batch_runs GROUP BY status").fetchall()
    with _SCHEDULER_LOCK:
        alive = bool(_SCHEDULER_THREAD and _SCHEDULER_THREAD.is_alive())
    return {"config": cfg, "item_counts": counts,
            "batch_counts": {x["status"]: x["n"] for x in batches},
            "thread_alive": alive,
            "note": "并发上限只控制整集 Job 的放行数量；每个 Job 内部仍复用同一 ComfyUI 实例。"}


@router.put("/scheduler")
def update_scheduler(body: dict[str, Any]) -> dict[str, Any]:
    cfg = get_config()
    limits = {"max_concurrent": (1, 4), "max_retries": (0, 3),
              "retry_delay_sec": (0, 300), "poll_interval_sec": (1, 30),
              "max_items_per_batch": (1, 100)}
    for key, (lo, hi) in limits.items():
        if key in body:
            value = int(body[key])
            if not lo <= value <= hi:
                raise HTTPException(400, f"{key} must be {lo}–{hi}")
            cfg[key] = value
    for key in ("enabled", "auto_quality", "auto_backup"):
        if key in body:
            cfg[key] = bool(body[key])
    save_config(cfg)
    if cfg["enabled"]:
        _ensure_scheduler()
    else:
        _STOP.set()
    return {"config": cfg}


@router.get("/batches")
def list_batches(limit: int = 30) -> dict[str, Any]:
    with connect() as con:
        rows = con.execute("SELECT * FROM batch_runs ORDER BY created_at DESC LIMIT ?",
                           (min(max(limit, 1), 100),)).fetchall()
    return {"count": len(rows), "items": [_batch_obj(x) for x in rows]}


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str) -> dict[str, Any]:
    return _load_batch(batch_id)


def _set_batch_status(batch_id: str, status: str, **extra: Any) -> dict[str, Any]:
    batch = _load_batch(batch_id)
    if batch["status"] in TERMINAL_BATCH:
        return batch
    batch["status"] = status
    batch["updated_at"] = now()
    if status in TERMINAL_BATCH:
        batch["finished_at"] = now()
    batch.update(extra)
    _save_batch(batch)
    return batch


@router.post("/batches/{batch_id}/pause")
def pause_batch(batch_id: str) -> dict[str, Any]:
    return _set_batch_status(batch_id, "paused")


@router.post("/batches/{batch_id}/resume")
def resume_batch(batch_id: str) -> dict[str, Any]:
    batch = _load_batch(batch_id)
    if batch["status"] == "paused":
        return _set_batch_status(batch_id, "running")
    return batch


@router.post("/batches/{batch_id}/cancel")
def cancel_batch(batch_id: str) -> dict[str, Any]:
    from app import full_episode as fe

    batch = _load_batch(batch_id)
    if batch["status"] in TERMINAL_BATCH:
        return batch
    with connect() as con:
        con.execute("UPDATE batch_items SET status='skipped',finished_at=?,updated_at=? "
                    "WHERE batch_id=? AND status='queued'", (now(), now(), batch_id))
    for item in batch["items"]:
        if item["status"] == "running":
            try:
                fe.cancel_job(item["job_id"])
            except Exception:  # noqa: BLE001
                pass
    batch = _set_batch_status(batch_id, "cancelled")
    return _refresh_batch(batch_id)


@router.post("/batches/{batch_id}/resync")
def resync_batch(batch_id: str) -> dict[str, Any]:
    """用真实 Job 文件重算成功项的派生状态（归档标志、产物引用、流水线）。

    不重复质检、不重跑生成；用于服务重启或版本升级后的状态校正。
    """
    from app import full_episode as fe

    batch = _load_batch(batch_id)
    for item in batch["items"]:
        if item["status"] != "succeeded":
            continue
        try:
            job = fe._load_job(item["job_id"])
        except Exception:  # noqa: BLE001
            continue
        if job.get("status") != "succeeded":
            continue
        archive = job.get("archive") or {}
        archive_ok = str(archive.get("status")) == "ok" and archive.get("valid") is True
        result = dict(item.get("result") or {})
        result.update({
            "job_id": item["job_id"], "video_media_id": job.get("video_media_id"),
            "video_url": job.get("video_url"), "duration_sec": job.get("duration_sec"),
            "size_bytes": job.get("size_bytes"), "elapsed_sec": job.get("elapsed_sec"),
            "archive_ok": archive_ok, "note": job.get("note", ""),
        })
        _update_item(item["item_id"], archive_ok=1 if archive_ok else 0,
                     video_media_id=job.get("video_media_id"),
                     result=json.dumps(result, ensure_ascii=False))
        _update_pipeline(batch, item, job, item.get("quality_review_id"))
    refreshed = _refresh_batch(batch_id)
    if refreshed["status"] in TERMINAL_BATCH and refreshed["config"].get("auto_backup"):
        _backup_batch(refreshed)
    return _load_batch(batch_id)


@router.post("/batches/{batch_id}/items/{item_id}/retry")
def retry_item(batch_id: str, item_id: str) -> dict[str, Any]:
    from app import full_episode as fe

    with connect() as con:
        row = con.execute("SELECT * FROM batch_items WHERE id=? AND batch_id=?",
                          (item_id, batch_id)).fetchone()
    if not row:
        raise HTTPException(404, "任务项不存在")
    if row["status"] not in {"failed", "cancelled", "skipped"}:
        raise HTTPException(400, "只有失败/取消/跳过的任务项可以重试")
    try:
        job = fe._load_job(row["job_id"])
        job["status"] = "queued"
        job["phase"] = "queued"
        job["progress"] = 0
        job["error"] = None
        job["steps"] = []
        job["shots"] = []
        fe._save(job)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "任务状态重置失败：" + str(exc)[:300])
    _update_item(item_id, status="queued", error="手动重试", attempts=int(row["attempts"] or 0) + 1,
                 finished_at=None)
    batch = _load_batch(batch_id)
    if batch["status"] in TERMINAL_BATCH:
        batch["status"] = "running"
        batch["finished_at"] = None
        _save_batch(batch)
    _ensure_scheduler()
    return _item_obj(row) | {"status": "queued", "note": "已重新排队"}
