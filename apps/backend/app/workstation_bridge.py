"""第五十一至五十三阶段能力桥接层。

设计原则：
- 不改动 v49 基线演化而来的 app/main.py 主体，避免把已经验证过的备份、归档、
  6 镜整集、批量队列逻辑重新写一遍。
- 只把第五十三版独有的真实能力（工作站诊断、Provider 凭据、生产预检、MP4 验收）
  以独立 APIRouter 挂入；与旧接口同名的 /providers/status 采用更完整的实现覆盖。
- 所有状态来自真实探测；未配置、未安装、未连接一律如实返回，不伪造 READY。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, find_media_binary, now

router = APIRouter(prefix="/api/v1", tags=["workstation-bridge"])

CREDENTIAL_SERVICE = "80era-ai-studio"
CLOUD_PROVIDERS = {"openai", "minimax", "custom"}
PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "openai": {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "default_model": ""},
    "minimax": {"name": "MiniMax", "base_url": "https://api.minimax.io/v1", "default_model": ""},
    "custom": {"name": "自定义 OpenAI 兼容接口", "base_url": "", "default_model": ""},
}
ENV_SECRET = {"openai": "OPENAI_API_KEY", "minimax": "MINIMAX_API_KEY"}


def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS provider_configs(
                 provider_id TEXT PRIMARY KEY, base_url TEXT NOT NULL DEFAULT '',
                 default_model TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)"""
        )
        # custom 不对应 main.py 的内置 seed；补一行，凭据页与 /providers/status 才能一致展示
        con.execute(
            "INSERT OR IGNORE INTO providers(id,name,execution_mode,enabled,health_status) "
            "VALUES('custom',?,'cloud',0,'unconfigured')",
            (PROVIDER_DEFAULTS["custom"]["name"],),
        )


def _keyring_module():
    try:
        import keyring  # type: ignore
        return keyring
    except Exception:
        return None


def _secret(provider_id: str) -> str | None:
    backend = _keyring_module()
    if backend is not None:
        try:
            value = backend.get_password(CREDENTIAL_SERVICE, provider_id)
            if value:
                return value
        except Exception:
            pass
    env_name = ENV_SECRET.get(provider_id)
    return (os.environ.get(env_name) or None) if env_name else None


def _set_secret(provider_id: str, secret: str | None) -> None:
    backend = _keyring_module()
    if backend is None:
        raise HTTPException(503, "未安装 keyring；无法安全写入系统凭据库")
    try:
        if secret:
            backend.set_password(CREDENTIAL_SERVICE, provider_id, secret)
        else:
            backend.delete_password(CREDENTIAL_SERVICE, provider_id)
    except Exception as exc:
        # 删除一条本就不存在的凭据应视为成功（幂等），否则“清理未配置项”会误报 503
        if secret:
            raise HTTPException(503, f"系统凭据库写入失败：{str(exc)[:160]}") from exc


def _provider_config(provider_id: str) -> dict[str, str]:
    if provider_id not in CLOUD_PROVIDERS:
        raise HTTPException(404, "unsupported cloud provider")
    item = dict(PROVIDER_DEFAULTS[provider_id])
    with connect() as con:
        row = con.execute(
            "SELECT base_url,default_model FROM provider_configs WHERE provider_id=?", (provider_id,)
        ).fetchone()
    if row:
        item.update({"base_url": row["base_url"], "default_model": row["default_model"]})
    return item


def _command_info(command: str, args: list[str] | None = None) -> dict[str, Any]:
    path = shutil.which(command)
    if not path:
        return {"available": False, "path": None, "version": None}
    version = None
    try:
        proc = subprocess.run(
            [path, *(args or ["--version"])], capture_output=True, text=True, timeout=5, check=False
        )
        lines = (proc.stdout or proc.stderr).strip().splitlines()
        version = lines[0][:240] if lines else None
    except Exception as exc:
        version = f"检测失败：{str(exc)[:120]}"
    return {"available": True, "path": path, "version": version}


def _http_probe(url: str, timeout: float = 2.5) -> dict[str, Any]:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return {
                "available": 200 <= response.status < 300,
                "status_code": response.status,
                "url": url,
            }
    except Exception as exc:
        return {"available": False, "status_code": None, "url": url, "error": str(exc)[:220]}


def _nvidia_snapshot() -> dict[str, Any]:
    executable = os.environ.get("NVIDIA_SMI_EXECUTABLE", "nvidia-smi")
    try:
        proc = subprocess.run(
            [executable, "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "nvidia-smi 返回非零状态").strip()[:300])
        gpus = []
        for line in proc.stdout.splitlines():
            cols = [x.strip() for x in line.split(",")]
            if len(cols) < 7:
                continue
            gpus.append({
                "index": int(cols[0]), "name": cols[1],
                "memory_total_mb": int(cols[2]), "memory_used_mb": int(cols[3]),
                "memory_free_mb": int(cols[4]), "utilization_percent": int(cols[5]),
                "temperature_c": int(cols[6]),
            })
        return {"available": bool(gpus), "gpus": gpus,
                "error": None if gpus else "未检测到 NVIDIA GPU"}
    except Exception as exc:
        return {"available": False, "gpus": [], "error": str(exc)[:300]}


def _workstation_config() -> dict[str, Any]:
    defaults = {
        "comfyui_url": os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188"),
        "comfyui_python": "", "comfyui_main": "", "data_directory": str(DATA_ROOT),
    }
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key='workstation_config'").fetchone()
    if row:
        try:
            defaults.update(json.loads(row["value"]))
        except Exception:
            pass
    return defaults


# ---------------------------------------------------------------------------
# 第五十一阶段：Windows 工作站诊断
# ---------------------------------------------------------------------------
@router.get("/workstation/diagnostics")
def workstation_diagnostics() -> dict[str, Any]:
    cfg = _workstation_config()
    gpu = _nvidia_snapshot()
    try:
        disk = shutil.disk_usage(DATA_ROOT)
        disk_info = {"total_bytes": disk.total, "free_bytes": disk.free, "used_bytes": disk.used}
    except Exception as exc:
        disk_info = {"error": str(exc)[:160]}
    worker_script = Path(__file__).resolve().parents[2] / "scripts" / "run-worker.ps1"
    return {
        "platform": os.name,
        "python": _command_info("python", ["--version"]),
        "python_launcher": _command_info("py", ["--version"]),
        "node": _command_info("node", ["--version"]),
        "npm": _command_info("npm", ["--version"]),
        "ffmpeg": _command_info(find_media_binary("ffmpeg"), ["-version"]),
        "dotnet": _command_info("dotnet", ["--version"]),
        "gpu": gpu,
        "comfyui": _http_probe(cfg["comfyui_url"].rstrip("/") + "/system_stats"),
        "backend": {"available": True, "url": "http://127.0.0.1:8000", "note": "当前请求已到达 API"},
        "worker_script": {"available": worker_script.is_file(), "path": str(worker_script)},
        "data_directory": str(DATA_ROOT), "disk": disk_info, "config": cfg, "timestamp": now(),
    }


@router.put("/workstation/config")
def update_workstation_config(body: dict[str, Any]) -> dict[str, Any]:
    cfg = _workstation_config()
    if "comfyui_url" in body:
        value = str(body["comfyui_url"]).strip().rstrip("/")
        if not re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", value):
            raise HTTPException(400, "ComfyUI 地址仅允许本机回环地址")
        cfg["comfyui_url"] = value
    for key in ("comfyui_python", "comfyui_main"):
        if key in body:
            cfg[key] = str(body[key]).strip()
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('workstation_config',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (json.dumps(cfg, ensure_ascii=False), now()),
        )
    return {"config": cfg, "message": "工作站配置已保存。"}


# ---------------------------------------------------------------------------
# 第五十二阶段：Provider 凭据与真实连接测试
# ---------------------------------------------------------------------------
@router.get("/providers/status")
def providers_status() -> dict[str, Any]:
    with connect() as con:
        rows = con.execute(
            "SELECT id,name,execution_mode,enabled,health_status FROM providers ORDER BY id"
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["enabled"] = bool(item["enabled"])
        if row["id"] in CLOUD_PROVIDERS:
            cfg = _provider_config(row["id"])
            loopback = bool(re.match(
                r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)",
                cfg["base_url"].strip(),
            ))
            if loopback:
                item["execution_mode"] = "local"
            item.update({"base_url": cfg["base_url"], "default_model": cfg["default_model"],
                         "credential_configured": bool(_secret(row["id"])) or loopback,
                         "is_loopback": loopback})
        elif row["id"] == "comfyui":
            item.update({"base_url": os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188"),
                         "credential_configured": True})
        items.append(item)
    return {"items": items,
            "note": "API Key 优先保存在系统凭据库；接口不返回密钥明文。未安装 keyring 时仅识别环境变量。"}


class ProviderCredentialUpdate(BaseModel):
    base_url: str
    api_key: str | None = None
    default_model: str = ""
    replace_key: bool = False


@router.put("/providers/{provider_id}/credentials")
def save_provider_credentials(provider_id: str, body: ProviderCredentialUpdate) -> dict[str, Any]:
    if provider_id not in CLOUD_PROVIDERS:
        raise HTTPException(404, "unsupported cloud provider")
    base = body.base_url.strip().rstrip("/")
    if not base.startswith("https://") and not re.match(
        r"^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", base
    ):
        raise HTTPException(400, "远端 Provider 必须使用 HTTPS；HTTP 仅允许本机回环地址")
    secret = body.api_key.strip() if body.api_key else ""
    if secret:
        _set_secret(provider_id, secret)
    elif body.replace_key:
        _set_secret(provider_id, None)
    model_id = body.default_model.strip()
    with connect() as con:
        con.execute(
            "INSERT INTO provider_configs(provider_id,base_url,default_model,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(provider_id) DO UPDATE SET base_url=excluded.base_url,"
            "default_model=excluded.default_model,updated_at=excluded.updated_at",
            (provider_id, base, model_id, now()),
        )
        con.execute(
            "UPDATE providers SET enabled=1,health_status='configured' WHERE id=?", (provider_id,)
        )
    return {"provider_id": provider_id, "base_url": base, "default_model": model_id,
            "credential_configured": bool(_secret(provider_id)),
            "message": "Provider 配置已保存。密钥不写入 SQLite 或前端。"}


@router.delete("/providers/{provider_id}/credentials")
def delete_provider_credentials(provider_id: str) -> dict[str, Any]:
    if provider_id not in CLOUD_PROVIDERS:
        raise HTTPException(404, "unsupported cloud provider")
    _set_secret(provider_id, None)
    with connect() as con:
        con.execute(
            "UPDATE providers SET enabled=0,health_status='unconfigured' WHERE id=?", (provider_id,)
        )
    return {"provider_id": provider_id, "credential_configured": False,
            "message": "云端密钥已从系统凭据库删除。"}


@router.post("/providers/{provider_id}/test")
def test_provider_connection(provider_id: str) -> dict[str, Any]:
    cfg = _provider_config(provider_id)
    secret = _secret(provider_id)
    loopback = bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)",
                             cfg["base_url"].strip()))
    # 本机模型服务（Ollama / LM Studio 等）通常不校验密钥，允许无 Key 探测
    if not secret and not loopback:
        raise HTTPException(400, "请先安全保存 API Key")
    endpoint = cfg["base_url"].rstrip("/") + "/models"
    headers = {"Accept": "application/json", "User-Agent": "80era-personal/0.55"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    request = urllib.request.Request(endpoint, headers=headers)
    started = datetime.now(timezone.utc)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=12) as response:
            payload = response.read(2 * 1024 * 1024)
            if not 200 <= response.status < 300:
                raise RuntimeError(f"HTTP {response.status}")
            parsed = json.loads(payload.decode("utf-8"))
            data = parsed.get("data", []) if isinstance(parsed, dict) else []
            names = [str(x["id"]) for x in data[:80]
                     if isinstance(x, dict) and x.get("id")]
            result = {
                "provider_id": provider_id, "reachable": True, "status": "connected",
                "http_status": response.status, "models": names, "models_count": len(data),
                "endpoint": endpoint,
                "latency_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
                "message": "已通过真实请求验证 /models 接口；未发起任何生成请求。",
            }
    except urllib.error.HTTPError as exc:
        detail = exc.read(1200).decode("utf-8", "replace")
        result = {"provider_id": provider_id, "reachable": False, "status": "http_error",
                  "http_status": exc.code, "endpoint": endpoint,
                  "message": f"服务端返回 HTTP {exc.code}", "detail": detail[:500]}
    except Exception as exc:
        result = {"provider_id": provider_id, "reachable": False, "status": "unreachable",
                  "endpoint": endpoint, "message": f"连接测试失败：{str(exc)[:300]}"}
    with connect() as con:
        con.execute("UPDATE providers SET health_status=? WHERE id=?",
                    ("connected" if result["reachable"] else result["status"], provider_id))
    return result


# ---------------------------------------------------------------------------
# 第五十三阶段：生产环境预检与真实 MP4 验收
# ---------------------------------------------------------------------------
def _comfy_node_available(comfy_url: str, node_name: str) -> tuple[bool, str]:
    """Probe a required ComfyUI node without starting generation or loading weights."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(comfy_url.rstrip("/") + "/object_info", timeout=10) as response:
            object_info = json.loads(response.read().decode("utf-8"))
        ready = node_name in object_info
        return ready, (
            f"{node_name} 节点可用"
            if ready
            else f"ComfyUI 在线，但缺少 {node_name} 节点"
        )
    except Exception as exc:  # noqa: BLE001
        return False, "无法读取 ComfyUI 节点能力：" + str(exc)[:240]


@router.get("/production/readiness")
def production_readiness() -> dict[str, Any]:
    comfy_url = os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
    ffmpeg = find_media_binary("ffmpeg")
    ffprobe = find_media_binary("ffprobe")
    piper = find_media_binary("piper")
    voice_model = os.environ.get("PIPER_VOICE_MODEL", "")
    piper_ready = bool(voice_model and Path(voice_model).expanduser().is_file() and piper)
    gpu = _nvidia_snapshot()
    comfy = _http_probe(comfy_url + "/system_stats")
    qwen3_tts_ready = False
    qwen3_tts_detail = "ComfyUI 未连接，无法检查 Qwen3-TTS"
    if comfy["available"]:
        qwen3_tts_ready, qwen3_tts_detail = _comfy_node_available(
            comfy_url, "FB_Qwen3TTSVoiceDesign"
        )
    voice_ready = piper_ready or qwen3_tts_ready
    if piper_ready and qwen3_tts_ready:
        voice_detail = "Piper 与 ComfyUI Qwen3-TTS 均可用"
    elif qwen3_tts_ready:
        voice_detail = qwen3_tts_detail
    elif piper_ready:
        voice_detail = "Piper 与音色模型已配置"
    else:
        voice_detail = qwen3_tts_detail + "；Piper 音色模型未配置"
    checks = [
        {"id": "ffmpeg", "label": "FFmpeg 渲染器", "ready": bool(ffmpeg), "detail": ffmpeg},
        {"id": "ffprobe", "label": "ffprobe 媒体验收", "ready": bool(ffprobe), "detail": ffprobe},
        {"id": "comfyui", "label": "ComfyUI 本地生成", "ready": comfy["available"], "detail": comfy_url},
        {"id": "gpu", "label": "NVIDIA GPU", "ready": bool(gpu.get("available") and gpu.get("gpus")),
         "detail": (gpu.get("gpus") or [{}])[0].get("name") or gpu.get("error", "未检测到 GPU")},
        {"id": "piper", "label": "本地配音",
         "ready": voice_ready,
         "detail": voice_detail},
    ]
    render_dir = DATA_ROOT / "media_uploads" / "renders"
    render_dir.mkdir(parents=True, exist_ok=True)
    recent = []
    for path in sorted(render_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)[:10]:
        recent.append({"name": path.name, "path": str(path), "size_bytes": path.stat().st_size,
                       "modified_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()})
    return {"checks": checks, "ready": all(x["ready"] for x in checks),
            "ready_count": sum(1 for x in checks if x["ready"]), "total_checks": len(checks),
            "gpu": gpu, "comfyui": comfy, "recent_renders": recent,
            "tts": {"ready": voice_ready, "piper_ready": piper_ready,
                    "comfyui_qwen3_ready": qwen3_tts_ready, "detail": voice_detail},
            "note": "预检只读，不自动启动模型、不提交生成任务、不产生云端费用。"}


class ArtifactValidationRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=240)


def validate_render(filename: str) -> dict[str, Any]:
    name = Path(filename).name
    if not name.lower().endswith(".mp4") or name != filename or any(x in name for x in ("/", "\\")):
        raise HTTPException(400, "仅接受 renders 目录内的简单 MP4 文件名")
    render_dir = (DATA_ROOT / "media_uploads" / "renders").resolve()
    target = (render_dir / name).resolve()
    if target.parent != render_dir or not target.is_file():
        raise HTTPException(404, "MP4 文件不存在于 80era renders 输出目录")
    if target.stat().st_size <= 0:
        raise HTTPException(422, "MP4 文件为空")
    ffprobe = find_media_binary("ffprobe")
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "format=duration,size,format_name:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
           "-of", "json", str(target)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "ffprobe 验收超时") from exc
    if proc.returncode != 0:
        raise HTTPException(422, "ffprobe 无法解析 MP4：" + (proc.stderr or "")[-1200:])
    try:
        parsed = json.loads(proc.stdout)
    except Exception as exc:
        raise HTTPException(422, "ffprobe 返回内容不是有效 JSON") from exc
    streams = parsed.get("streams", [])
    video = next((x for x in streams if x.get("codec_type") == "video"), None)
    audio = next((x for x in streams if x.get("codec_type") == "audio"), None)
    duration = float((parsed.get("format") or {}).get("duration") or 0)
    issues = []
    if not video:
        issues.append("缺少视频流")
    if duration <= 0:
        issues.append("媒体时长无效")
    if not audio:
        issues.append("缺少音频流")
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"valid": bool(video and duration > 0), "has_video": bool(video),
            "has_audio": bool(audio), "duration_sec": round(duration, 3),
            "size_bytes": target.stat().st_size,
            "format_name": (parsed.get("format") or {}).get("format_name"),
            "video": video, "audio": audio, "issues": issues, "filename": name,
            "path": str(target), "sha256": digest.hexdigest(),
            "message": "MP4 已通过 ffprobe 容器与视频流检查；音频流见 has_audio。"}


@router.post("/production/artifacts/validate")
def validate_production_artifact(body: ArtifactValidationRequest) -> dict[str, Any]:
    return validate_render(body.filename)


@router.get("/production/artifacts/{name}/file")
def download_render(name: str):
    return download_render_file(name)


def download_render_file(name: str):
    safe = Path(name).name
    if safe != name or not safe.lower().endswith(".mp4"):
        raise HTTPException(400, "非法文件名")
    render_dir = (DATA_ROOT / "media_uploads" / "renders").resolve()
    target = (render_dir / safe).resolve()
    if target.parent != render_dir or not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(target, media_type="video/mp4", filename=safe)
