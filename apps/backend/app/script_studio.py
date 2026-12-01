"""Real script generation and explicit local draft persistence; never fabricate a fallback."""
from __future__ import annotations
import json
import time
import urllib.error
import uuid
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError
from app.main import connect, now
from app.story_analysis import _resolve_providers, _chat_completion, _extract_content, _parse_json_object
from app.workstation_bridge import _secret

router = APIRouter(prefix="/api/v1/story/script", tags=["script-studio"])


class Character(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    bio: str = Field(min_length=1, max_length=1000)


class Episode(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    logline: str = Field(min_length=1, max_length=2000)
    scenes: list[str] = Field(min_length=1, max_length=24)


class ScriptContent(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    genre: str = Field(min_length=1, max_length=100)
    logline: str = Field(min_length=1, max_length=2000)
    characters: list[Character] = Field(max_length=20)
    episodes: list[Episode] = Field(min_length=1, max_length=6)


class ScriptDraft(ScriptContent):
    source: Literal["model", "template"]
    generation_id: str | None = None


class GenerateRequest(BaseModel):
    source_text: str = Field(min_length=1, max_length=2_000_000)
    source_file_name: str = Field(default="", max_length=300)
    title: str = Field(default="短剧改编草稿", max_length=200)
    instruction: str = Field(default="仅生成第一集，保留人物关系及关键事件。", max_length=6000)
    execution_mode: Literal["local", "cloud", "hybrid"] = "local"
    cloud_upload_authorized: bool = False
    provider_id: str | None = None


class ReviewChecks(BaseModel):
    characters: bool = False
    plot: bool = False
    dialogue: bool = False


class SaveRequest(BaseModel):
    draft: ScriptDraft
    project_id: str | None = None
    review_checks: ReviewChecks = Field(default_factory=ReviewChecks)


def init_tables():
    with connect() as con:
        # API and Worker may initialize the same existing database simultaneously.
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS script_drafts(
            id TEXT PRIMARY KEY, project_id TEXT, title TEXT NOT NULL,
            payload TEXT NOT NULL, review_checks TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS script_generations(
            id TEXT PRIMARY KEY, provider_id TEXT, model TEXT, status TEXT,
            input_chars INTEGER, truncated INTEGER, latency_ms INTEGER,
            error TEXT, created_at TEXT NOT NULL)""")
        if "deleted_at" not in {row[1] for row in con.execute("PRAGMA table_info(script_drafts)")}:
            con.execute("ALTER TABLE script_drafts ADD COLUMN deleted_at TEXT")


init_tables()


@router.post("/generate")
def generate(body: GenerateRequest):
    text = body.source_text.strip()
    if not text:
        raise HTTPException(400, "请先导入正文。")
    candidates = _resolve_providers(body.execution_mode)
    if body.provider_id:
        candidates = [c for c in candidates if c["provider_id"] == body.provider_id]
    if not candidates:
        raise HTTPException(503, "当前模式没有可用文本模型，请先配置并启动模型服务。")
    candidate = candidates[0]
    if not candidate["loopback"] and not body.cloud_upload_authorized:
        raise HTTPException(403, "本次剧本生成需要授权将正文发送至云端模型。")
    if not candidate["model"]:
        raise HTTPException(400, "请先在模型配置中填写模型名称。")
    content = text[:12000]
    truncated = len(text) > len(content)
    schema = {"title": "剧本名", "genre": "类型", "logline": "故事梗概",
              "characters": [{"name": "人物名", "bio": "身份与动机"}],
              "episodes": [{"title": "第1集", "logline": "本集剧情概要",
                            "scenes": ["场次1：地点、时间、出场人物。动作描写。人物名：对白。"]}]}
    prompt = (f"请根据原文创作可拍摄的竖屏短剧草稿。剧本名：{body.title}。\n"
              f"改编要求：{body.instruction}\n默认仅写第1集，约2—3分钟；如要求明确指定其他集数，最多写3集。"
              "保留原文人物与核心事件，制作附录、说明文档不作为单独剧集。"
              "每场必须有具体动作、对白及场景，不得只写‘建立人物关系’之类模板。"
              "结尾保留悬念，不提前泄露后续真相。只输出以下结构的 JSON：\n"
              f"{json.dumps(schema, ensure_ascii=False)}\n原文：\n{content}")
    started = time.monotonic()
    generation_id = "sg-" + uuid.uuid4().hex
    status, error = "failed", None
    try:
        payload = _chat_completion(candidate["base_url"], _secret(candidate["provider_id"]),
                                   candidate["model"], [
            {"role": "system", "content": "你是短剧编剧。遵守用户改编要求，只输出有效 JSON，不输出推理过程或 Markdown。"},
            {"role": "user", "content": prompt},
        ])
        raw = _parse_json_object(_extract_content(payload))
        draft = ScriptContent.model_validate(raw).model_dump()
        if any(not scene.strip() for episode in draft["episodes"] for scene in episode["scenes"]):
            raise ValueError("返回剧本存在空场景")
        status = "ok"
        return {**draft, "source": "model", "generation_id": generation_id,
                "provider_id": candidate["provider_id"], "model": candidate["model"],
                "input_chars": len(content), "truncated": truncated,
                "latency_ms": int((time.monotonic() - started) * 1000)}
    except urllib.error.HTTPError as exc:
        error = f"模型服务 HTTP {exc.code}"
        if exc.code == 429:
            status = "busy"
            raise HTTPException(429, "模型正在处理其他任务，请等待完成后再生成；未创建模板。") from exc
        raise HTTPException(502, error + "，未生成剧本，请检查模型服务。") from exc
    except (ValueError, ValidationError) as exc:
        error = "模型返回内容不符合剧本结构"
        raise HTTPException(502, error + "；未生成有效草稿，请重试。") from exc
    except Exception as exc:
        error = type(exc).__name__
        raise HTTPException(502, "剧本模型调用失败，请检查本机模型服务后重试；当前草稿已保留。") from exc
    finally:
        with connect() as con:
            con.execute("INSERT INTO script_generations VALUES(?,?,?,?,?,?,?,?,?)", (
                generation_id, candidate["provider_id"], candidate["model"], status,
                len(content), int(truncated), int((time.monotonic() - started) * 1000), error, now()))


def store(body: SaveRequest, draft_id: str | None = None):
    stamp = now()
    with connect() as con:
        from app.project_access import ensure_active
        ensure_active(con,body.project_id)
        if body.project_id and not con.execute("SELECT 1 FROM projects WHERE id=?", (body.project_id,)).fetchone():
            raise HTTPException(404, "当前项目不存在，请重新选择项目后保存。")
        if draft_id:
            previous=con.execute('SELECT project_id FROM script_drafts WHERE id=?',(draft_id,)).fetchone()
            if previous:ensure_active(con,previous['project_id'])
            if not con.execute("SELECT 1 FROM script_drafts WHERE id=? AND deleted_at IS NULL", (draft_id,)).fetchone():
                raise HTTPException(404, "草稿不存在。")
            con.execute("UPDATE script_drafts SET project_id=?,title=?,payload=?,review_checks=?,updated_at=? WHERE id=?",
                (body.project_id, body.draft.title, body.draft.model_dump_json(), body.review_checks.model_dump_json(), stamp, draft_id))
        else:
            draft_id = "sd-" + uuid.uuid4().hex
            con.execute("INSERT INTO script_drafts(id,project_id,title,payload,review_checks,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (draft_id, body.project_id,
                body.draft.title, body.draft.model_dump_json(), body.review_checks.model_dump_json(), stamp, stamp))
    return {"id": draft_id, "updated_at": stamp, "reviewed": all(body.review_checks.model_dump().values())}


@router.post("/drafts")
def create_draft(body: SaveRequest):
    return store(body)


@router.put("/drafts/{draft_id}")
def update_draft(draft_id: str, body: SaveRequest):
    return store(body, draft_id)


@router.get("/drafts")
def list_drafts(project_id: str | None = None, trashed: bool = False, limit: int = Query(default=30, ge=1, le=100)):
    with connect() as con:
        from app.project_access import ensure_active
        ensure_active(con,project_id)
        condition = "IS NOT NULL" if trashed else "IS NULL"
        rows = con.execute(f"SELECT id,title,project_id,updated_at,review_checks,deleted_at FROM script_drafts WHERE project_id IS ? AND deleted_at {condition} ORDER BY updated_at DESC LIMIT ?",
                           (project_id, limit)).fetchall()
    return {"items": [{**dict(row), "review_checks": json.loads(row["review_checks"])} for row in rows]}


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: str):
    with connect() as con:
        row = con.execute("SELECT * FROM script_drafts WHERE id=? AND deleted_at IS NULL", (draft_id,)).fetchone()
        if row:
            from app.project_access import ensure_active
            ensure_active(con,row['project_id'])
    if not row:
        raise HTTPException(404, "草稿不存在。")
    return {"id": row["id"], "draft": json.loads(row["payload"]), "project_id": row["project_id"],
            "review_checks": json.loads(row["review_checks"]), "updated_at": row["updated_at"]}


@router.delete("/drafts/{draft_id}")
def trash_draft(draft_id: str, project_id: str | None = None):
    with connect() as con:
        row = con.execute("SELECT id FROM script_drafts WHERE id=? AND project_id IS ? AND deleted_at IS NULL", (draft_id, project_id)).fetchone()
        if not row:
            raise HTTPException(404, "当前项目中未找到这份已保存草稿。")
        con.execute("UPDATE script_drafts SET deleted_at=? WHERE id=?", (now(), draft_id))
    return {"id": draft_id, "trashed": True, "message": "草稿已移入回收站，可恢复；已有分镜不受影响。"}


@router.post("/drafts/{draft_id}/restore")
def restore_draft(draft_id: str, project_id: str | None = None):
    with connect() as con:
        row = con.execute("SELECT id FROM script_drafts WHERE id=? AND project_id IS ? AND deleted_at IS NOT NULL", (draft_id, project_id)).fetchone()
        if not row:
            raise HTTPException(404, "当前项目回收站中未找到这份草稿。")
        con.execute("UPDATE script_drafts SET deleted_at=NULL,updated_at=? WHERE id=?", (now(), draft_id))
    return {"id": draft_id, "restored": True}
