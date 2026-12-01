"""故事结构分析：真实调用已配置的 OpenAI 兼容接口。

设计原则（与全项目一致）：
- 只有真实 HTTP 2xx 且能解析出结构化 JSON 才算“模型结果”，否则如实返回失败原因，
  绝不把本地规则或占位文本伪装成 AI 分析。
- 云端模式下必须显式授权上传正文；本机回环地址（Ollama / LM Studio 等）视为本地，
  不需要云端授权，也不需要 API Key。
- 正文按字符上限截断，并在响应里同时给出原始长度与截断标记。
- 每次调用都落一条审计记录（provider / model / 耗时 / 状态），便于回查与成本归因。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from contextlib import nullcontext
from app.compute_serial import guard
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.main import connect, now
from app.workstation_bridge import CLOUD_PROVIDERS, PROVIDER_DEFAULTS, _provider_config, _secret

router = APIRouter(prefix="/api/v1", tags=["story-analysis"])

MAX_INPUT_CHARS = 40000
DEFAULT_INPUT_CHARS = 12000
PROVIDER_ORDER = ("openai", "minimax", "custom")
LOOPBACK_RE = re.compile(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)")

SYSTEM_PROMPT = (
    "你是短剧与网文的结构分析师。只根据用户给出的正文做归纳，不得编造正文中不存在的"
    "人物、事件或设定。信息不足时，把结论写成“待确认”，并在 evidence 里说明依据。"
    "输出必须是单个 JSON 对象，不要 Markdown、不要代码块、不要解释文字。"
)

USER_TEMPLATE = """请分析下面这段小说/剧本正文，按以下 JSON 结构输出：

{{
  "summary": "不超过 200 字的故事梗概",
  "characters": [
    {{"name": "人物名", "identity": "身份或角色定位", "traits": "性格与动机", "evidence": "正文依据（短句）"}}
  ],
  "relationships": [
    {{"from": "人物A", "to": "人物B", "relation": "关系及张力", "evidence": "正文依据"}}
  ],
  "conflicts": ["冲突线索，每条一句话，标注涉及人物"],
  "storylines": [
    {{"name": "线索名", "description": "这条线怎么推进、卡在哪"}}
  ]
}}

要求：
1. 人物最多 12 个，只保留对剧情有推动作用的；名字必须与正文一致。
2. relationships 只写正文能支撑的关系，最多 10 条。
3. conflicts 最多 8 条，按重要性排序。
4. storylines 最多 5 条，区分主线与支线。
5. 全部使用简体中文。

正文如下（共 {chars} 字{truncated_note}）：
---
{content}
---"""


def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS story_analyses(
                 id TEXT PRIMARY KEY, project_id TEXT, provider_id TEXT, model TEXT,
                 execution_mode TEXT, input_chars INTEGER, total_chars INTEGER,
                 truncated INTEGER, status TEXT, latency_ms INTEGER,
                 error TEXT, result_json TEXT, created_at TEXT)"""
        )


# ---------------------------------------------------------------------------
# Provider 解析
# ---------------------------------------------------------------------------
def _is_loopback(base_url: str) -> bool:
    return bool(LOOPBACK_RE.match((base_url or "").strip()))


def _configured_base(provider_id: str) -> dict[str, str]:
    try:
        cfg = _provider_config(provider_id)
    except HTTPException:
        cfg = dict(PROVIDER_DEFAULTS.get(provider_id, {"name": provider_id, "base_url": "", "default_model": ""}))
    return cfg


def _cloud_model_list(base_url: str, secret: str | None, timeout: float = 12.0) -> list[str]:
    headers = {"Accept": "application/json", "User-Agent": "80era-personal/0.55"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    request = urllib.request.Request(base_url.rstrip("/") + "/models", headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    data = payload.get("data", []) if isinstance(payload, dict) else []
    return [str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")]


def _pick_model(candidates: list[str]) -> str:
    for keyword in ("gpt-4o-mini", "gpt-4.1-mini", "gpt-4o", "qwen", "deepseek", "glm",
                    "moonshot", "chat", "instruct"):
        for name in candidates:
            if keyword in name.lower():
                return name
    return candidates[0] if candidates else ""


def _resolve_providers(mode: str) -> list[dict[str, Any]]:
    """按模式返回可用候选（已排序）。

    local  只允许回环地址；cloud 只允许真正的远端 Provider；hybrid 两者都允许且回环优先。
    这样“云端模式”不会悄悄用到本机模型，避免用户以为正文已经发到云端或反之。
    """
    with connect() as con:
        rows = {row["id"]: dict(row) for row in con.execute("SELECT id,enabled,health_status FROM providers")}
    items: list[dict[str, Any]] = []
    for provider_id in PROVIDER_ORDER:
        cfg = _configured_base(provider_id)
        base_url = (cfg.get("base_url") or "").strip()
        if not base_url:
            continue
        loopback = _is_loopback(base_url)
        if mode == "local" and not loopback:
            continue
        if mode == "cloud" and loopback:
            continue
        secret = _secret(provider_id)
        if not loopback and not secret:
            continue
        # 未在凭据页显式启用、但已存在密钥的 Provider 依然列出，仅排在已启用项之后
        items.append({
            "provider_id": provider_id,
            "name": cfg.get("name") or provider_id,
            "base_url": base_url,
            "model": (cfg.get("default_model") or "").strip(),
            "loopback": loopback,
            "credential_configured": bool(secret),
            "enabled": bool(rows.get(provider_id, {}).get("enabled")),
        })
    # 回环优先（数据不出本机），其次是已启用的云端
    items.sort(key=lambda x: (not x["loopback"], not x["enabled"]))
    return items


def _engine_snapshot() -> dict[str, Any]:
    candidates = _resolve_providers("hybrid")
    local = [c for c in candidates if c["loopback"]]
    cloud = [c for c in candidates if not c["loopback"]]
    if local:
        hint = f"检测到本机模型服务（{local[0]['base_url']}），可完全离线分析。"
    elif cloud:
        hint = f"可用云端 Provider：{cloud[0]['name']}。云端分析需要勾选授权。"
    else:
        hint = ("尚未配置任何模型服务。可在「运行时中心」页填写 OpenAI 兼容接口与 API Key，"
                "或在本机启动 Ollama（http://127.0.0.1:11434/v1）后填入。")
    return {
        "available": bool(candidates),
        "local_available": bool(local),
        "cloud_available": bool(cloud),
        "candidates": candidates,
        "input_limit_chars": DEFAULT_INPUT_CHARS,
        "hint": hint,
    }


# ---------------------------------------------------------------------------
# HTTP 调用
# ---------------------------------------------------------------------------
def _chat_completion(base_url: str, secret: str | None, model: str,
                     messages: list[dict[str, str]], timeout: float | None = None,
                     json_mode: bool = True, output_tokens: int = 2400) -> dict[str, Any]:
    """对 OpenAI 兼容 /chat/completions 发起真实请求。测试中会被替换。"""
    body: dict[str, Any] = {
        "model": model, "messages": messages, "temperature": 0.2, "max_tokens": output_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "80era-personal/0.55",
    }
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    # A 27B local model may spend several minutes processing a full chapter.
    # Timing out at 90 seconds abandons its result while inference keeps running.
    if timeout is None:
        timeout = 600.0 if _is_loopback(base_url) else 90.0
    with guard('text','本地文本模型') if _is_loopback(base_url) else nullcontext():
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(8 * 1024 * 1024).decode("utf-8", "replace")
    return json.loads(raw)


def _extract_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        raise ValueError("响应中没有 choices 字段")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):  # 部分兼容层返回分段内容
        content = "".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    if not content or not str(content).strip():
        raise ValueError("模型返回了空内容")
    return str(content)


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"```\s*$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("模型输出不是 JSON 对象")
        parsed = json.loads(cleaned[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("模型输出的 JSON 顶层不是对象")
    return parsed


def _as_str(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "；".join(str(x) for x in value if x)
    return str(value).strip()[:limit]


def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
    characters = []
    for item in (raw.get("characters") or [])[:12]:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not _as_str(item.get("name"), 40):
            continue
        characters.append({
            "name": _as_str(item.get("name"), 40),
            "identity": _as_str(item.get("identity"), 120) or "待确认",
            "traits": _as_str(item.get("traits"), 200),
            "evidence": _as_str(item.get("evidence"), 200),
        })
    relationships = []
    for item in (raw.get("relationships") or [])[:10]:
        if not isinstance(item, dict):
            continue
        src, dst = _as_str(item.get("from"), 40), _as_str(item.get("to"), 40)
        if not src or not dst:
            continue
        relationships.append({
            "from": src, "to": dst,
            "relation": _as_str(item.get("relation"), 160),
            "evidence": _as_str(item.get("evidence"), 200),
        })
    storylines = []
    for item in (raw.get("storylines") or [])[:5]:
        if isinstance(item, str):
            item = {"name": item, "description": ""}
        if not isinstance(item, dict):
            continue
        name = _as_str(item.get("name"), 60)
        if not name:
            continue
        storylines.append({"name": name, "description": _as_str(item.get("description"), 400)})
    conflicts = [_as_str(x, 240) for x in (raw.get("conflicts") or [])[:8] if _as_str(x, 240)]
    return {
        "summary": _as_str(raw.get("summary"), 800),
        "characters": characters,
        "relationships": relationships,
        "conflicts": conflicts,
        "storylines": storylines,
    }


def _record(entry: dict[str, Any]) -> str:
    rid = "sa-" + uuid.uuid4().hex[:12]
    with connect() as con:
        con.execute(
            "INSERT INTO story_analyses(id,project_id,provider_id,model,execution_mode,"
            "input_chars,total_chars,truncated,status,latency_ms,error,result_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, entry.get("project_id"), entry.get("provider_id"), entry.get("model"),
             entry.get("execution_mode"), entry.get("input_chars", 0), entry.get("total_chars", 0),
             1 if entry.get("truncated") else 0, entry.get("status", "unknown"),
             entry.get("latency_ms"), entry.get("error"),
             json.dumps(entry.get("result"), ensure_ascii=False) if entry.get("result") else None,
             now()),
        )
    return rid


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------
class StoryAnalyzeRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2_000_000)
    execution_mode: Literal["local", "cloud", "hybrid"] = "local"
    cloud_upload_authorized: bool = False
    analysis_types: list[str] = Field(default_factory=list)
    project_id: str | None = None
    provider_id: str | None = None
    max_chars: int = Field(default=DEFAULT_INPUT_CHARS, ge=1000, le=MAX_INPUT_CHARS)


@router.get("/story/engine")
def story_engine() -> dict[str, Any]:
    """分析引擎可用性：只报告真实配置，不伪造可用状态。"""
    snapshot = _engine_snapshot()
    snapshot["probe_ok"] = True
    return snapshot


@router.get("/story/analyses")
def story_analyses(limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
    with connect() as con:
        rows = con.execute(
            "SELECT id,project_id,provider_id,model,execution_mode,input_chars,total_chars,"
            "truncated,status,latency_ms,error,created_at FROM story_analyses "
            "ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["truncated"] = bool(item["truncated"])
        items.append(item)
    return {"items": items, "note": "仅记录真实调用；未调用模型时不会产生记录。"}


@router.post("/story/analyze")
def story_analyze(body: StoryAnalyzeRequest) -> dict[str, Any]:
    total_chars = len(body.content)
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "正文为空，无法分析")
    truncated = len(content) > body.max_chars
    if truncated:
        content = content[: body.max_chars]

    candidates = _resolve_providers(body.execution_mode)
    if body.provider_id:
        candidates = [c for c in candidates if c["provider_id"] == body.provider_id] or candidates

    base = {
        "engine": None, "provider_id": None, "model": None, "input_chars": len(content),
        "total_chars": total_chars, "truncated": truncated, "result": None,
        "latency_ms": None, "analysis_id": None,
    }

    if body.execution_mode in {"cloud", "hybrid"} and not body.cloud_upload_authorized:
        # 只有确实存在非回环候选时，授权才是硬门槛
        if any(not c["loopback"] for c in candidates):
            return {**base, "status": "unauthorized",
                    "message": "当前模式会把正文发送到云端模型，需要先勾选本次授权。"}

    if not candidates:
        if body.execution_mode == "local":
            message = ("本地模式只调用本机回环模型服务（如 Ollama）。当前未检测到可用服务，"
                       "因此不会发起任何模型调用。")
        elif body.execution_mode == "cloud":
            message = ("云端模式需要已配置 API Key 的远端 Provider，当前没有可用项。"
                       "可改用本地模式（本机 Ollama），或到「运行时中心」配置云端接口。")
        else:
            message = ("没有可用的模型 Provider：请在「运行时中心」页填写 OpenAI 兼容接口地址、"
                       "模型名与 API Key，或改为本机 Ollama 地址。")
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
            except Exception as exc:  # 拉不到模型列表就退回让用户填
                errors.append(f"{provider_id}: 无法自动获取模型列表（{str(exc)[:120]}），请显式填写模型名")
                continue
            if not model:
                errors.append(f"{provider_id}: /models 未返回任何模型")
                continue

        prompt = USER_TEMPLATE.format(
            chars=len(content),
            truncated_note=f"，已截断，原文共 {total_chars} 字" if truncated else "",
            content=content,
        )
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt}]
        started = time.monotonic()
        try:
            payload = _chat_completion(base_url, secret, model, messages)
            try:
                text = _extract_content(payload)
            except ValueError:
                payload = _chat_completion(base_url, secret, model, messages, json_mode=False)
                text = _extract_content(payload)
            result = _normalize(_parse_json_object(text))
        except urllib.error.HTTPError as exc:
            detail = exc.read(1200).decode("utf-8", "replace")
            if exc.code == 429 and candidate["loopback"]:
                message = "本机模型正在处理上一项任务，请等待完成后再试。较长正文可能需要数分钟；本次未启动新推理，也不会转发云端。"
                analysis_id = _record({
                    **base, "status": "busy", "provider_id": provider_id, "model": model,
                    "execution_mode": body.execution_mode, "project_id": body.project_id,
                    "error": message,
                })
                return {**base, "status": "busy", "provider_id": provider_id, "model": model,
                        "analysis_id": analysis_id, "message": message}
            if exc.code == 400 and "response_format" in detail.lower():
                try:
                    payload = _chat_completion(base_url, secret, model, messages, json_mode=False)
                    result = _normalize(_parse_json_object(_extract_content(payload)))
                except Exception as retry_exc:
                    errors.append(f"{provider_id}: HTTP 400 且退回纯文本模式仍失败（{str(retry_exc)[:120]}）")
                    continue
            else:
                errors.append(f"{provider_id}: HTTP {exc.code} {detail[:200]}")
                continue
        except Exception as exc:
            errors.append(f"{provider_id}: {type(exc).__name__} {str(exc)[:200]}")
            continue

        latency = int((time.monotonic() - started) * 1000)
        usage = payload.get("usage") if isinstance(payload, dict) else None
        engine = f"{provider_id}:{model}"
        mode_note = "（本机模型，正文未离开本机）" if candidate["loopback"] and body.execution_mode != "local" else ""
        analysis_id = _record({
            "project_id": body.project_id, "provider_id": provider_id, "model": model,
            "execution_mode": body.execution_mode, "input_chars": len(content),
            "total_chars": total_chars, "truncated": truncated, "status": "ok",
            "latency_ms": latency, "result": result,
        })
        return {
            **base, "status": "ok", "engine": engine, "provider_id": provider_id,
            "model": model, "result": result, "latency_ms": latency,
            "analysis_id": analysis_id, "usage": usage,
            "message": (f"已由 {engine} 完成分析{mode_note}" + ("（正文已截断）" if truncated else "")
                        + "；结论需人工复核。"),
        }

    failure = {
        **base, "status": "failed",
        "message": "模型调用失败，未生成任何分析结果：" + " | ".join(errors[:3]),
    }
    _record({**failure, "provider_id": candidates[0]["provider_id"],
             "model": candidates[0]["model"], "execution_mode": body.execution_mode,
             "total_chars": total_chars, "truncated": truncated,
             "error": " | ".join(errors[:5])})
    return failure


init_tables()
