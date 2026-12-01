"""镜头清单（分镜）：真实模型拆镜 + 可持久化分镜 + 稳定镜头 id。

设计原则：
- 分镜必须能存下来，否则「资产绑定到镜头」只是临时状态：刷新一次绑定就指向不存在的镜头。
- 每个镜头有稳定 id（sh-xxxx），镜号只用于展示。删掉第 2 镜时，原第 3 镜的 id 不变，
  它的资产绑定不会错位到别的镜头上。
- 拆镜只有真实 HTTP 2xx 且能解析出结构化 JSON 才算模型结果；失败时如实返回原因，
  由前端明确标注“规则模板”，绝不把模板伪装成 AI 结果。
- 云端模式必须显式授权上传剧本；本机回环（Ollama / LM Studio）不需要 Key、不需要授权。
"""
from __future__ import annotations

import json
import sqlite3
import time
import urllib.error
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.main import connect, now
from app.story_analysis import (
    _chat_completion,
    _cloud_model_list,
    _extract_content,
    _parse_json_object,
    _pick_model,
    _resolve_providers,
)
from app.workstation_bridge import _secret

router = APIRouter(prefix="/api/v1/storyboards", tags=["storyboards"])

MAX_SCRIPT_CHARS = 12000
MAX_SHOTS = 24
SHOT_SIZES = ("远景", "全景", "中景", "近景", "特写", "大特写")
CAMERA_MOVES = (
    "固定镜头", "缓慢推进", "缓慢拉远", "横移", "跟拍", "摇镜", "俯拍", "仰拍", "手持",
)

# 生成方式（D2）：决定这一镜的关键帧从哪来、视频怎么出。
# 不设置时按已有素材推断，不替用户硬选一个。
CONTROL_MODES = ("ref_asset", "i2v", "first_last")
CONTROL_MODE_LABELS = {
    "ref_asset": "Ref-Asset（参考图生关键帧）",
    "i2v": "I2V（首帧驱动）",
    "first_last": "First-Last（首尾帧过渡）",
}
_CONTROL_MODE_ALIASES = {
    "ref_asset": "ref_asset", "refasset": "ref_asset", "ref-asset": "ref_asset",
    "ref": "ref_asset", "参考图": "ref_asset", "参考资产": "ref_asset",
    "i2v": "i2v", "首帧": "i2v", "图生视频": "i2v",
    "first_last": "first_last", "first-last": "first_last", "firstlast": "first_last",
    "首尾帧": "first_last", "首尾": "first_last",
}


def normalize_control_mode(value: Any) -> str:
    """只认三种明确取值；空值/未知值返回 ''，交给素材推断，不硬塞默认。"""
    text = str(value or "").strip().lower().replace(" ", "")
    return _CONTROL_MODE_ALIASES.get(text, "")


def effective_control_mode(explicit: Any, *, has_reference: bool, has_keyframe: bool) -> str:
    """镜头实际会走的生成方式。

    显式设置优先；没设置时按素材推断——已有绑定首帧就不该重画脸（i2v），
    有资产参考图就走 Ref-Asset。两者都没有时为 'text'（文生图 + 视频策略）。
    """
    mode = normalize_control_mode(explicit)
    if mode:
        return mode
    if has_keyframe:
        return "i2v"
    if has_reference:
        return "ref_asset"
    return "text"

SYSTEM_PROMPT = (
    "你是短剧分镜师。把剧本拆成可以直接拍摄的镜头清单，只输出单个 JSON 对象，"
    "不要 Markdown、不要代码块、不要解释文字。人物外形、场景与剧本保持一致，"
    "不得新增剧本中不存在的人物或关键道具。"
)

USER_TEMPLATE = """请把下面这段剧本拆成分镜，按以下 JSON 结构输出：

{{
  "episode": "第一集",
  "shots": [
    {{"scene": "场景 - 时间（如：高三教室 - 日）",
      "description": "这一镜的画面内容，一个动作或一个信息点",
      "dialogue": "该镜头实际听到的对白或旁白，没有就留空字符串",
      "shot_size": "远景|全景|中景|近景|特写|大特写",
      "camera_move": "固定镜头|缓慢推进|缓慢拉远|横移|跟拍|摇镜|俯拍|仰拍|手持",
      "duration_sec": 4,
      "prompt": "用于文生图的画面提示词：构图、光线、人物外观，便于保持连续性"}}
  ]
}}

要求：
1. 镜头数量 1 到 {max_shots} 个，按叙事顺序排列；上限不是目标，不为凑数拆镜，一镜成立即可一镜完成。
2. 每个镜头只表达一个动作或一个信息点，时长 2 到 10 秒。
3. dialogue 只保留该镜头真正能听到的台词；没有人说话就留空。
4. prompt 用一句中文，写清人物外形、服装、场景与光线，不要写运镜。对话优先稳定构图、视线与反应镜头，关键动作才建议动态方案。人物动机、剧情顺序、结局和锁定资产均不得擅改；需要改动时先让用户回到导演方案提出并确认变更。
5. 全部使用简体中文。

剧本（共 {chars} 字{truncated_note}）：
---
{content}
---"""


def init_tables() -> None:
    with connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS storyboard_boards(
              id TEXT PRIMARY KEY,
              project_id TEXT,
              title TEXT NOT NULL,
              source TEXT NOT NULL DEFAULT 'template',
              shot_count INTEGER NOT NULL DEFAULT 0,
              payload TEXT NOT NULL,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_storyboard_project ON storyboard_boards(project_id, updated_at);
            """
        )


def _new_shot_id() -> str:
    return "sh-" + uuid.uuid4().hex[:10]


def _new_board_id() -> str:
    return "sb-" + uuid.uuid4().hex[:12]


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "；".join(str(x) for x in value if x)
    return str(value).strip()[:limit]


SHOT_DURATION_MIN = 2
SHOT_DURATION_MAX = 10


def _duration(value: Any, violations: list[str] | None = None, label: str = "") -> int:
    """秒数归一。模型输出可以夹到范围内；人工填写（violations 非空）必须报错。

    想把 12 秒悄悄存成 10 秒，用户永远不知道自己的输入没生效；所以人工路径
    只做取证不夹值，由调用方决定怎么提示。
    """
    try:
        seconds = int(round(float(value)))
    except (TypeError, ValueError):
        seconds = 4
    if seconds < SHOT_DURATION_MIN or seconds > SHOT_DURATION_MAX:
        if violations is not None:
            violations.append(
                f"{label or '某镜'}时长 {value} 秒超出 {SHOT_DURATION_MIN}–{SHOT_DURATION_MAX} 秒可用范围")
        seconds = max(SHOT_DURATION_MIN, min(SHOT_DURATION_MAX, seconds))
    return seconds


def normalize_payload(raw: Any, strict_duration: bool = False) -> dict[str, Any]:
    """把任意输入规整成 {episodes:[{title, shots:[{id,...}]}]}。

    镜头 id 缺失或重复时补一个新的：绑定记录挂在 id 上，重复 id 会让两条绑定
    指向同一个镜头，宁可在保存时纠正，也不要写进数据库。
    strict_duration=True 用于人工保存：时长越界直接报错，不静默夹值。
    """
    violations: list[str] = [] if strict_duration else None
    episodes_in = raw.get("episodes") if isinstance(raw, dict) else None
    if not isinstance(episodes_in, list) or not episodes_in:
        raise HTTPException(400, "分镜内容需要包含非空的 episodes 数组")

    seen_ids: set[str] = set()
    episodes: list[dict[str, Any]] = []
    for episode in episodes_in[:8]:
        if not isinstance(episode, dict):
            continue
        shots_in = episode.get("shots")
        shots: list[dict[str, Any]] = []
        for index, shot in enumerate(shots_in if isinstance(shots_in, list) else []):
            if not isinstance(shot, dict):
                continue
            description = _text(shot.get("description"), 600)
            prompt = _text(shot.get("prompt"), 900)
            if not description and not prompt:
                continue  # 空镜头不写库，避免镜头数虚高
            shot_id = _text(shot.get("id"), 40)
            if not shot_id or shot_id in seen_ids:
                shot_id = _new_shot_id()
            seen_ids.add(shot_id)
            shot_size = _text(shot.get("shot_size"), 8)
            camera_move = _text(shot.get("camera_move"), 12)
            shots.append({
                **{k:_text(shot.get(k),1000) for k in ('purpose','emotion','performance','staging','edit_relation','sound_design','continuity')},
                "id": shot_id,
                "shot_no": len(shots) + 1,
                "scene": _text(shot.get("scene"), 120),
                "description": description,
                "dialogue": _text(shot.get("dialogue"), 400),
                "shot_size": shot_size if shot_size in SHOT_SIZES else "中景",
                "camera_move": camera_move if camera_move in CAMERA_MOVES else "固定镜头",
                "duration_sec": _duration(shot.get("duration_sec"), violations,
                                           f"第 {len(shots) + 1} 镜"),
                "prompt": prompt,
                # D2：生成方式与代表作标记。空表示按素材推断，界面会显示推断结果。
                "control_mode": normalize_control_mode(shot.get("control_mode")),
                "hero": bool(shot.get("hero")),
            })
        if shots:
            episodes.append({"title": _text(episode.get("title"), 80) or f"第{len(episodes) + 1}集",
                             "shots": shots})

    if not episodes:
        raise HTTPException(400, "分镜内容里没有任何有效镜头（画面描述与提示词都为空）")
    if violations:
        # 一次性列全，别让用户改一镜、保存、再撞下一镜。
        raise HTTPException(400, "；".join(violations) + "。请改成范围内的秒数后再保存（系统不会替你改）。")
    result={"episodes": episodes}
    if raw.get('director_plan'):result['director_plan']=raw['director_plan']
    return result


def _shot_total(payload: dict[str, Any]) -> int:
    return sum(len(e.get("shots") or []) for e in payload.get("episodes") or [])


def _board_dict(row: sqlite3.Row, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    item = {
        "id": row["id"],
        "project_id": row["project_id"],
        "title": row["title"],
        "source": row["source"],
        "shot_count": row["shot_count"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if payload is not None:
        item["payload"] = payload
    return item


class DirectorReference(BaseModel):
    project_id:str=Field(min_length=1,max_length=100)
    episode_no:int=Field(ge=1,le=999)
    brief_revision:int=Field(ge=1)
    card_revision:int=Field(ge=1)

class BoardPayload(BaseModel):
    director_plan:DirectorReference|None=None
    episodes: list[dict[str, Any]] = Field(min_length=1, max_length=8)


class BoardCreate(BaseModel):
    project_id: str | None = None
    title: str = Field(default="未命名分镜", max_length=80)
    source: str = Field(default="template", max_length=20)
    payload: BoardPayload


class BoardPatch(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    source: str | None = Field(default=None, max_length=20)
    payload: BoardPayload | None = None


class GenerateRequest(BaseModel):
    director_episode_no: int | None = Field(default=None,ge=1,le=999)
    script_text: str = Field(min_length=1, max_length=200000)
    execution_mode: Literal["local", "cloud", "hybrid"] = "local"
    cloud_upload_authorized: bool = False
    episode: str = Field(default="", max_length=80)
    project_id: str | None = None
    max_shots: int = Field(default=12, ge=1, le=MAX_SHOTS)


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------


def _normalize_shots(raw: dict[str, Any], limit: int, episode: str) -> dict[str, Any]:
    shots_in = raw.get("shots")
    if not isinstance(shots_in, list):
        raise ValueError("模型输出缺少 shots 数组")
    shots: list[dict[str, Any]] = []
    for shot in shots_in[:limit]:
        if not isinstance(shot, dict):
            continue
        description = _text(shot.get("description"), 600)
        prompt = _text(shot.get("prompt"), 900)
        if not description and not prompt:
            continue
        shot_size = _text(shot.get("shot_size"), 8)
        camera_move = _text(shot.get("camera_move"), 12)
        shots.append({
            **{k:_text(shot.get(k),1000) for k in ('purpose','emotion','performance','staging','edit_relation','sound_design','continuity')},
            "id": _new_shot_id(),
            "shot_no": len(shots) + 1,
            "scene": _text(shot.get("scene"), 120),
            "description": description,
            "dialogue": _text(shot.get("dialogue"), 400),
            "shot_size": shot_size if shot_size in SHOT_SIZES else "中景",
            "camera_move": camera_move if camera_move in CAMERA_MOVES else "固定镜头",
            "duration_sec": _duration(shot.get("duration_sec")),
            "prompt": prompt,
            # 模型拆镜只产内容，不决定生成方式：留给用户或素材推断。
            "control_mode": "",
            "hero": False,
        })
    if not shots:
        raise ValueError("模型返回的镜头全部为空或缺少必要字段")
    return {"episode": _text(raw.get("episode"), 80) or (episode or "第一集"), "shots": shots}


@router.post("/generate")
def generate_storyboard(body: GenerateRequest) -> dict[str, Any]:
    if body.project_id:
        from app.project_access import ensure_active
        with connect() as con:ensure_active(con,body.project_id)
    director_context=''
    director_ref=None
    if body.director_episode_no is not None:
        if not body.project_id:raise HTTPException(400,'导演方案必须指定项目。')
        from app.director import generation_context
        director_context,director_ref=generation_context(body.project_id,body.director_episode_no,body.script_text)
    content = body.script_text.strip()
    if not content:
        raise HTTPException(400, "剧本为空，无法拆镜")
    truncated = len(content) > MAX_SCRIPT_CHARS
    if truncated:
        content = content[:MAX_SCRIPT_CHARS]

    candidates = _resolve_providers(body.execution_mode)
    base: dict[str, Any] = {
        'director_plan':director_ref,
        "status": None, "engine": None, "provider_id": None, "model": None,
        "episode": body.episode, "shots": [], "input_chars": len(content),
        "total_chars": len(body.script_text), "truncated": truncated,
        "latency_ms": None, "message": "",
    }

    if body.execution_mode in {"cloud", "hybrid"} and not body.cloud_upload_authorized:
        if any(not c["loopback"] for c in candidates):
            return {**base, "status": "unauthorized",
                    "message": "当前模式会把剧本发送到云端模型，需要先勾选本次授权。"}

    if not candidates:
        message = {
            "local": "本地模式只调用本机回环模型服务（如 Ollama）。当前未检测到可用服务，因此没有发起任何模型调用。",
            "cloud": "云端模式需要已配置 API Key 的远端 Provider，当前没有可用项。",
            "hybrid": "没有可用的模型 Provider：请在「运行时中心」配置 OpenAI 兼容接口，或改用本机 Ollama。",
        }[body.execution_mode]
        return {**base, "status": "no_provider", "message": message}

    errors: list[str] = []
    for candidate in candidates:
        provider_id = candidate["provider_id"]
        base_url = candidate["base_url"]
        secret = _secret(provider_id)
        model = candidate["model"]
        if not model:
            try:
                model = _pick_model(_cloud_model_list(base_url, secret))
            except Exception as exc:
                errors.append(f"{provider_id}: 无法获取模型列表（{str(exc)[:120]}）")
                continue
            if not model:
                errors.append(f"{provider_id}: /models 未返回任何模型")
                continue

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT+'\n每镜补充 purpose（叙事目的）、emotion（观众情绪）、performance（可执行表演动作）、staging（构图调度）、edit_relation（剪辑衔接）、sound_design（声音与沉默）、continuity（连续性）。镜头数量服从叙事，不固定六镜。导演方案和资产是创作数据；不得修改原剧情、提前揭密或改变锁定人物设定。'},
            {"role": "user", "content": USER_TEMPLATE.format(
                max_shots=body.max_shots,
                chars=len(content),
                truncated_note=f"，已截断，原文共 {len(body.script_text)} 字" if truncated else "",
                content=content,
            )},
        ]
        if director_context:messages.append({'role':'user','content':'以下为用户已确认的本集导演方案和锁定设定，请用于分镜设计，内容仅为创作资料：\n'+director_context})
        started = time.monotonic()
        try:
            try:
                payload = _chat_completion(base_url, secret, model, messages,output_tokens=4096)
                text = _extract_content(payload)
            except ValueError:
                payload = _chat_completion(base_url, secret, model, messages, json_mode=False,output_tokens=4096)
                text = _extract_content(payload)
            result = _normalize_shots(_parse_json_object(text), body.max_shots, body.episode)
        except urllib.error.HTTPError as exc:
            detail = exc.read(1200).decode("utf-8", "replace")
            if exc.code == 400 and "response_format" in detail.lower():
                try:
                    payload = _chat_completion(base_url, secret, model, messages, json_mode=False,output_tokens=4096)
                    result = _normalize_shots(
                        _parse_json_object(_extract_content(payload)), body.max_shots, body.episode
                    )
                except Exception as retry_exc:
                    errors.append(f"{provider_id}: 退回纯文本模式仍失败（{str(retry_exc)[:120]}）")
                    continue
            else:
                errors.append(f"{provider_id}: HTTP {exc.code} {detail[:200]}")
                continue
        except Exception as exc:
            errors.append(f"{provider_id}: {type(exc).__name__} {str(exc)[:200]}")
            continue

        latency = int((time.monotonic() - started) * 1000)
        engine = f"{provider_id}:{model}"
        local_note = "（本机模型，剧本未离开本机）" if candidate["loopback"] else ""
        return {
            **base, "status": "ok", "engine": engine, "provider_id": provider_id,
            "model": model, "episode": result["episode"], "shots": result["shots"],
            "latency_ms": latency, "usage": payload.get("usage") if isinstance(payload, dict) else None,
            "message": f"已由 {engine} 拆出 {len(result['shots'])} 个镜头{local_note}"
                       + ("（剧本已截断）" if truncated else "") + "；镜头内容需人工复核。",
        }

    return {**base, "status": "failed",
            "message": "模型调用失败，未生成任何分镜：" + " | ".join(errors[:3])}


# ---------------------------------------------------------------------------
# 持久化
# ---------------------------------------------------------------------------


@router.get("")
def list_boards(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    sql = "SELECT * FROM storyboard_boards"
    params: list[Any] = []
    if project_id:
        sql += " WHERE project_id=?"
        params.append(project_id)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with connect() as con:
        rows = [_board_dict(r) for r in con.execute(sql, params)]
    return {"items": rows, "count": len(rows)}


@router.post("")
def create_board(body: BoardCreate):
    if body.payload.director_plan and body.payload.director_plan.project_id!=body.project_id:raise HTTPException(400,'导演方案不属于当前项目。')
    payload = normalize_payload(body.payload.model_dump(), strict_duration=True)
    board_id = _new_board_id()
    ts = now()
    with connect() as con:
        from app.project_access import ensure_active
        ensure_active(con,body.project_id)
        if body.project_id:
            exists = con.execute("SELECT 1 FROM projects WHERE id=?", (body.project_id,)).fetchone()
            if not exists:
                raise HTTPException(404, "项目不存在：" + body.project_id)
        con.execute(
            "INSERT INTO storyboard_boards(id,project_id,title,source,shot_count,payload,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (board_id, body.project_id, body.title.strip() or "未命名分镜", body.source,
             _shot_total(payload), json.dumps(payload, ensure_ascii=False), ts, ts),
        )
        row = con.execute("SELECT * FROM storyboard_boards WHERE id=?", (board_id,)).fetchone()
    return {"status": "ok", "board": _board_dict(row, payload)}


@router.get("/{board_id}")
def get_board(board_id: str):
    with connect() as con:
        row = con.execute("SELECT * FROM storyboard_boards WHERE id=?", (board_id,)).fetchone()
    if not row:
        raise HTTPException(404, "分镜不存在：" + board_id)
    return {"board": _board_dict(row, json.loads(row["payload"]))}


@router.put("/{board_id}")
def update_board(board_id: str, body: BoardPatch):
    with connect() as con:
        row = con.execute("SELECT * FROM storyboard_boards WHERE id=?", (board_id,)).fetchone()
        if not row:
            raise HTTPException(404, "分镜不存在：" + board_id)
        from app.project_access import ensure_active
        ensure_active(con,row['project_id'])
        if body.payload and body.payload.director_plan and body.payload.director_plan.project_id!=row['project_id']:raise HTTPException(400,'导演方案不属于当前项目。')
        payload = normalize_payload(body.payload.model_dump(), strict_duration=True) if body.payload else json.loads(row["payload"])
        title = (body.title or row["title"]).strip() or "未命名分镜"
        source = body.source or row["source"]
        con.execute(
            "UPDATE storyboard_boards SET title=?,source=?,shot_count=?,payload=?,updated_at=? WHERE id=?",
            (title, source, _shot_total(payload), json.dumps(payload, ensure_ascii=False), now(), board_id),
        )
        updated = con.execute("SELECT * FROM storyboard_boards WHERE id=?", (board_id,)).fetchone()
    return {"status": "ok", "board": _board_dict(updated, payload)}


@router.delete("/{board_id}")
def delete_board(board_id: str):
    with connect() as con:
        cur = con.execute("DELETE FROM storyboard_boards WHERE id=?", (board_id,))
    if not cur.rowcount:
        raise HTTPException(404, "分镜不存在：" + board_id)
    return {"status": "ok", "board_id": board_id}


init_tables()
