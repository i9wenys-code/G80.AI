"""云端适配器：一处出网，一处记账，出问题原样带回。

背景：工作台里原本有两套「云端」实现——文本和图像各写一遍 urllib，语音则干脆返回 501。
三套写法各自处理授权、超时、重定向和错误文本，很容易漏。这里收成一个入口：

- **授权**：非回环地址必须带 `authorized=True`，否则不发请求（抛 CloudError(400)）。
- **地址**：只允许 https:// 或本机回环；地址里不能夹带用户名、密码、查询参数。
- **重定向**：显式关闭。供应商如果 302 到别处，当作失败，不跟过去。
- **超时与体积**：都设上限，返回体超限直接中止，不把 500MB 读进内存。
- **错误**：HTTP 状态码和响应正文原样带回（密钥打码），不翻译成「网络错误」糊弄过去。
- **记账**：每次调用写一行 `cloud_spend`，成功失败都记，方便事后对账。价格不猜——
  只记请求量、返回量以及供应商自己报的 usage。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

def _db():
    """延迟导入：本模块被 main.py 在启动早期导入，不能反过来在模块级抓 connect。"""
    from app.main import connect
    return connect()


def _now() -> str:
    from app.main import now
    return now()


MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_AUDIO_BYTES = 32 * 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024
DEFAULT_TIMEOUT = 90
USER_AGENT = "80era-personal/0.57"


def init_tables() -> None:
    with _db() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS cloud_spend(
                 id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, purpose TEXT NOT NULL,
                 model TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                 request_bytes INTEGER NOT NULL DEFAULT 0, response_bytes INTEGER NOT NULL DEFAULT 0,
                 units TEXT NOT NULL DEFAULT '{}', detail TEXT NOT NULL DEFAULT '',
                 created_at TEXT NOT NULL)"""
        )


class CloudError(RuntimeError):
    """给接口层直接转成 HTTPException 的错误。

    `uncertain=True` 表示「请求可能已经到了对方，但结果未知」（超时、连接中断、
    5xx）。调用方不能当作「没花钱」处理。
    """

    def __init__(self, status: int, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.status = status
        self.uncertain = uncertain


def is_loopback(base_url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", (base_url or "").strip()))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - 直接拒绝
        return None


def _opener() -> urllib.request.OpenerDirector:
    # 关掉环境代理：工作台是本机应用，不该被 HTTP_PROXY 悄悄改道。
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def _redact(text: str, secret: str | None) -> str:
    return text.replace(secret, "[redacted]") if secret else text


def _check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise CloudError(400, "云端地址必须以 https:// 开头（本机回环可用 http://）")
    if parts.username or parts.password:
        raise CloudError(400, "云端地址不能包含用户名或密码，请用独立密钥配置")
    if parts.query or parts.fragment:
        raise CloudError(400, "云端地址不能带查询参数或片段")
    if parts.scheme == "http" and not is_loopback(url):
        raise CloudError(400, "非本机地址必须使用 HTTPS")


# ---------------------------------------------------------------- 记账


def record(provider_id: str, purpose: str, *, model: str = "", status: str,
           request_bytes: int = 0, response_bytes: int = 0,
           units: dict[str, Any] | None = None, detail: str = "") -> str:
    rid = "cs-" + uuid.uuid4().hex[:12]
    with _db() as con:
        con.execute(
            "INSERT INTO cloud_spend(id,provider_id,purpose,model,status,request_bytes,"
            "response_bytes,units,detail,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (rid, provider_id, purpose, model, status, int(request_bytes), int(response_bytes),
             json.dumps(units or {}, ensure_ascii=False), detail[:800], _now()),
        )
    return rid


def spend_summary(limit: int = 200) -> dict[str, Any]:
    with _db() as con:
        rows = [dict(x) for x in con.execute(
            "SELECT * FROM cloud_spend ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 1000)),))]
        agg = [dict(x) for x in con.execute(
            "SELECT provider_id,purpose,status,COUNT(*) AS calls,"
            "SUM(request_bytes) AS request_bytes,SUM(response_bytes) AS response_bytes "
            "FROM cloud_spend GROUP BY provider_id,purpose,status ORDER BY provider_id,purpose,status")]
    for row in rows:
        row["units"] = json.loads(row["units"]) if row["units"] else {}
    return {
        "items": rows,
        "by_kind": agg,
        # 前端按本地日期切「今天」会和 created_at 的 UTC 口径打架，这里直接给服务端口径。
        "today": usage_today(),
        "limits": {"daily_calls": _setting_int("cloud_daily_calls", DEFAULT_DAILY_CALLS),
                   "daily_chars": _setting_int("cloud_daily_chars", DEFAULT_DAILY_CHARS)},
        "notice": "这里只记「发了什么、回来了多少字节、供应商报了什么 usage」；价格不猜，请以供应商账单为准。",
    }


# ---------------------------------------------------------------- 出网


def post_raw(url: str, body: dict[str, Any] | bytes, *, provider_id: str, purpose: str,
             model: str = "", authorized: bool = False, secret: str | None = None,
             timeout: int = DEFAULT_TIMEOUT, max_bytes: int = MAX_JSON_BYTES,
             accept: str = "application/json",
             units: dict[str, Any] | None = None) -> tuple[bytes, dict[str, Any]]:
    """POST 一次，返回 (原始字节, 元信息)。所有失败都抛 CloudError 并先记账。"""
    _check_url(url)
    if not is_loopback(url) and not authorized:
        raise CloudError(400, "使用云端前需要确认本次会发送数据并计费；未发送任何内容。")
    if isinstance(body, dict):
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    else:
        payload = body
    headers = {"Content-Type": "application/json", "Accept": accept, "User-Agent": USER_AGENT}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    req = urllib.request.Request(url, data=payload, method="POST", headers=headers)
    try:
        with _opener().open(req, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            raw = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        detail = exc.read(4000).decode("utf-8", "replace")
        detail = _redact(detail, secret)[:800] or str(exc.reason)
        record(provider_id, purpose, model=model, status=f"http_{exc.code}",
               request_bytes=len(payload), units=units, detail=detail)
        raise CloudError(502, f"云端请求失败（HTTP {exc.code}）：{detail}", uncertain=exc.code >= 500) from exc
    except urllib.error.URLError as exc:
        reason = str(exc.reason)[:300]
        record(provider_id, purpose, model=model, status="network_error",
               request_bytes=len(payload), units=units, detail=reason)
        raise CloudError(502, f"云端连接失败：{reason}", uncertain=True) from exc
    except TimeoutError as exc:
        record(provider_id, purpose, model=model, status="timeout",
               request_bytes=len(payload), units=units, detail="timeout")
        raise CloudError(504, f"云端请求超过 {timeout} 秒未返回；结果未知，请先到供应商后台核对再重试。",
                         uncertain=True) from exc
    if len(raw) > max_bytes:
        record(provider_id, purpose, model=model, status="oversized",
               request_bytes=len(payload), response_bytes=len(raw), units=units)
        raise CloudError(502, f"云端返回超过 {max_bytes // (1024 * 1024)} MB，已中止")
    return raw, {"request_bytes": len(payload), "response_bytes": len(raw),
                 "content_type": content_type}


def post_json(url: str, body: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    raw, meta = post_raw(url, body, **kwargs)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        text = raw[:400].decode("utf-8", "replace")
        record(kwargs.get("provider_id", "?"), kwargs.get("purpose", "?"),
               model=kwargs.get("model", ""), status="bad_json",
               request_bytes=meta["request_bytes"], response_bytes=len(raw), detail=text)
        raise CloudError(502, f"云端返回的不是 JSON：{text}") from exc
    if not isinstance(data, dict):
        raise CloudError(502, "云端返回的 JSON 不是对象")
    return data, meta


def finish(provider_id: str, purpose: str, *, model: str, meta: dict[str, Any],
           usage: dict[str, Any] | None = None, units: dict[str, Any] | None = None) -> None:
    record(provider_id, purpose, model=model, status="ok",
           request_bytes=meta.get("request_bytes", 0),
           response_bytes=meta.get("response_bytes", 0),
           units={**(units or {}), **({"usage": usage} if usage else {})})


# ---------------------------------------------------------------- 计费守卫


DEFAULT_DAILY_CALLS = 200
DEFAULT_DAILY_CHARS = 200_000
TTS_MAX_CHARS = 4096


def _setting_int(key: str, default: int) -> int:
    """设置表里的整数覆盖项；填错就当没填，不吃掉用户的一次请求。"""
    try:
        with _db() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except Exception:
        return default
    try:
        value = int(json.loads(row[0])) if row else default
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def usage_today(provider_id: str = "") -> dict[str, Any]:
    """今天（UTC，和 created_at 同口径）已经发出去多少次、多少字。"""
    today = _now()[:10]
    with _db() as con:
        rows = [dict(x) for x in con.execute(
            "SELECT provider_id,status,request_bytes,units FROM cloud_spend WHERE created_at>=?",
            (today,))]
    calls = 0
    chars = 0
    failed = 0
    for row in rows:
        if provider_id and row["provider_id"] != provider_id:
            continue
        calls += 1
        if row["status"] != "ok":
            failed += 1
        try:
            units = json.loads(row["units"] or "{}")
        except ValueError:
            units = {}
        chars += int(units.get("chars") or 0)
    return {"date": today, "calls": calls, "chars": chars, "failed": failed}


def guard(provider_id: str, purpose: str, *, chars: int = 0, authorized: bool = False,
          loopback: bool = False) -> dict[str, Any]:
    """发请求前的最后一道闸。

    拦住的是三类「点一下才发现」的事：没确认、超日限、明显超量。宁可先报错，
    也不要替用户把一个可能对不上的账单先挂上去。
    """
    if not loopback and not authorized:
        raise CloudError(400, "使用云端前需要确认本次会发送数据并计费；未发送任何内容。")
    max_calls = _setting_int("cloud_daily_calls", DEFAULT_DAILY_CALLS)
    max_chars = _setting_int("cloud_daily_chars", DEFAULT_DAILY_CHARS)
    today = usage_today(provider_id)
    if today["calls"] >= max_calls:
        raise CloudError(429, f"{provider_id} 今天的云端请求已达上限 {max_calls} 次（{today['date']}），"
                              f"未发送本次请求。要放宽请到设置里改 cloud_daily_calls。")
    if chars and today["chars"] + chars > max_chars:
        raise CloudError(429, f"{provider_id} 今天的云端文本量会超过上限 {max_chars} 字"
                              f"（已用 {today['chars']}，本次 {chars}），未发送本次请求。"
                              f"要放宽请到设置里改 cloud_daily_chars。")
    return {**today, "purpose": purpose, "remaining_calls": max_calls - today["calls"],
            "remaining_chars": max(0, max_chars - today["chars"])}


# ---------------------------------------------------------------- 语音合成


AUDIO_SIGNATURES = (
    (b"RIFF", ".wav", "audio/wav"),
    (b"ID3", ".mp3", "audio/mpeg"),
    (b"OggS", ".ogg", "audio/ogg"),
    (b"fLaC", ".flac", "audio/flac"),
)


def _sniff_audio(data: bytes, content_type: str = "") -> tuple[str, str]:
    """先看魔数，再看 Content-Type，都不认识就按 mp3 存但把类型标成八位字节。

    不轻信 Content-Type：有的网关所有响应都写 application/json。
    """
    for magic, ext, mime in AUDIO_SIGNATURES:
        if data.startswith(magic):
            return ext, mime
    if data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3", "audio/mpeg"
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype.startswith("audio/"):
        ext = {"audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav",
               "audio/x-wav": ".wav", "audio/ogg": ".ogg", "audio/flac": ".flac"}.get(ctype, ".mp3")
        return ext, ctype
    return ".mp3", "application/octet-stream"


def _store_audio(data: bytes, *, ext: str, mime: str, purpose: str, name: str) -> tuple[str, str]:
    from app.main import MEDIA_ROOT

    media_id = "vo-" + uuid.uuid4().hex[:12]
    stored = f"{media_id}{ext}"
    target = Path(MEDIA_ROOT) / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    with _db() as con:
        con.execute(
            "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (media_id, f"{name}{ext}", stored, mime, len(data), purpose, _now()),
        )
    return media_id, f"/media/{stored}"


def synthesize_speech(provider_id: str, text: str, *, voice: str = "alloy", model: str = "",
                      speed: float = 1.0, authorized: bool = False,
                      purpose: str = "voice_generate", name: str = "配音",
                      timeout: int = 180) -> dict[str, Any]:
    """OpenAI 兼容的 /audio/speech，返回磁盘上的一段音频。

    只做协议本身该做的事：校验、授权、限额、发一次 POST、把音频存成媒体资产。
    不替用户猜音色，也不在没配模型名时拿一个默认值去撞运气。
    """
    from app import workstation_bridge as bridge

    text = (text or "").strip()
    if not text:
        raise CloudError(400, "对白文本不能为空")
    if len(text) > TTS_MAX_CHARS:
        raise CloudError(400, f"单条对白 {len(text)} 字，超过 {TTS_MAX_CHARS} 字上限；请拆分后再合成")
    if provider_id == "minimax":
        raise CloudError(400, "MiniMax 官方语音接口与 OpenAI 不兼容，暂未适配；"
                              "请改用「自定义 OpenAI 兼容接口」填它的兼容端点。")
    if provider_id not in TTS_COMPATIBLE:
        raise CloudError(400, f"未知的云端 Provider：{provider_id}")

    cfg = bridge._provider_config(provider_id)
    base = (cfg.get("base_url") or "").strip().rstrip("/")
    secret = bridge._secret(provider_id)
    if not base:
        raise CloudError(400, f"{provider_id} 尚未配置接口地址；到「本地 / 云端引擎」里填写。")
    loop = is_loopback(base)
    if not secret and not loop:
        raise CloudError(400, f"{provider_id} 尚未保存 API Key；到「本地 / 云端引擎」里保存。")
    model = (model or cfg.get("default_model") or "").strip()
    if not model:
        raise CloudError(400, "请填写语音模型名（例如 gpt-4o-mini-tts / tts-1 / 供应商的 TTS 模型 ID）")

    usage = guard(provider_id, purpose, chars=len(text), authorized=authorized, loopback=loop)
    body = {"model": model, "input": text, "voice": voice or "alloy",
            "response_format": "mp3", "speed": max(0.25, min(float(speed or 1.0), 4.0))}
    raw, meta = post_raw(
        base + "/audio/speech", body, provider_id=provider_id, purpose=purpose, model=model,
        authorized=authorized or loop, secret=secret, timeout=timeout,
        max_bytes=MAX_AUDIO_BYTES, accept="audio/*", units={"chars": len(text), "voice": voice},
    )
    if not raw:
        raise CloudError(502, "云端返回了空音频")
    ext, mime = _sniff_audio(raw, meta.get("content_type", ""))
    media_id, url = _store_audio(raw, ext=ext, mime=mime, purpose=purpose, name=name)
    finish(provider_id, purpose, model=model, meta=meta,
           units={"chars": len(text), "voice": voice, "media_id": media_id})
    return {
        "provider_id": provider_id,
        "model": model,
        "voice": voice,
        "media_id": media_id,
        "url": url,
        "mime_type": mime,
        "bytes": len(raw),
        "text": text,
        "today": {k: usage[k] for k in ("calls", "chars", "remaining_calls", "remaining_chars")},
    }


# ---------------------------------------------------------------- 能力


IMAGE_COMPATIBLE = ("openai", "custom")
TEXT_COMPATIBLE = ("openai", "custom")
TTS_COMPATIBLE = ("openai", "custom")


def provider_state(provider_id: str) -> dict[str, Any]:
    """一个 Provider 现在到底能做什么。全部来自真实配置，不猜。"""
    from app import workstation_bridge as bridge

    try:
        cfg = bridge._provider_config(provider_id)
    except Exception as exc:  # 配置表异常不该让整个能力页崩掉
        return {"provider_id": provider_id, "configured": False, "reason": f"配置读取失败：{str(exc)[:120]}"}
    base = (cfg.get("base_url") or "").strip()
    secret = bridge._secret(provider_id)
    loop = is_loopback(base) if base else False
    reasons = []
    if not base:
        reasons.append("未填写接口地址")
    if not secret and base and not loop:
        reasons.append("未保存 API Key")
    ready = base and (secret or loop)
    state = {
        "provider_id": provider_id,
        "name": cfg.get("name", provider_id),
        "base_url": base,
        "default_model": (cfg.get("default_model") or "").strip(),
        "loopback": loop,
        "credential_configured": bool(secret),
        "configured": bool(ready),
        "reason": "；".join(reasons),
    }
    # MiniMax 官方接口不是 OpenAI 协议：图像和语音的字段名都不同，硬套会静默出错。
    incompatible = ("MiniMax 官方接口协议与 OpenAI 不兼容（图像 / 语音字段不同），当前未适配；"
                    "要接它的兼容端点，请改用「自定义 OpenAI 兼容接口」。") if provider_id == "minimax" else ""

    for key, kinds, path in (("image", IMAGE_COMPATIBLE, "/images/generations"),
                             ("tts", TTS_COMPATIBLE, "/audio/speech"),
                             ("text", TEXT_COMPATIBLE, "/chat/completions")):
        supported = provider_id in kinds
        state[key] = {
            "supported": supported,
            "path": path,
            "ready": bool(ready and supported),
            "reason": incompatible or ("" if ready else "；".join(reasons)),
        }
    return state


def capabilities() -> dict[str, Any]:
    items = [provider_state(pid) for pid in ("openai", "custom", "minimax")]
    usable = {k: [x["provider_id"] for x in items if x[k]["ready"]] for k in ("image", "tts", "text")}
    return {
        "providers": items,
        "usable": usable,
        "notice": "「可用」= 地址与密钥都配好了；不代表已经付过费，也不代表模型名填对了。"
                  "请求失败时这里会显示供应商的原文错误。",
    }
