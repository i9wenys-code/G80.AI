"""Windows 本机环境检测（个人自用版主文档优先级第 3 项）。

为什么不需要单独的「Windows Agent」：本 API 就运行在用户本机，直接读取系统信息即可。
所有探测严格只读——不安装依赖、不下载模型、不改注册表；任何失败都按原样返回，
不把"未检测到"伪装成"通过"，也不把"配置存在"伪装成"连通成功"。

兼容旧前端契约：`/api/v1/desktop/ai-environment/*` 与 `/api/v1/desktop/deployment/*`
现在返回真实探测结果，不再返回"代理尚未实现"的占位文本。
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.main import DATA_ROOT, now, connect

router = APIRouter(tags=["environment"])

ENV_PREFIX = "/api/v1/environment"
DESKTOP_PREFIX = "/api/v1/desktop"
WEBVIEW2_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def _check(check_id: str, name: str, status: str, detail: str,
           fix_hint: str = "", data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": check_id, "name": name, "status": status, "detail": detail,
        "fix_hint": fix_hint, "data": data or {}, "checked_at": now(),
    }


def _opener():
    # 本机探测不能被系统/用户代理劫持
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _api_port() -> int:
    try:
        return int(os.environ.get("80ERA_API_PORT", "8000"))
    except ValueError:
        return 8000


def _find_executable(tool: str) -> str | None:
    override = os.environ.get(
        "FFMPEG_EXECUTABLE" if tool == "ffmpeg" else "FFPROBE_EXECUTABLE"
    )
    if override and Path(override).is_file():
        return override
    for base in (
        r"D:/python_80era/ffmpeg/bin",
        r"D:/_python_backup/ffmpeg_extract/ffmpeg-9.1-essentials_build/bin",
    ):
        candidate = Path(base) / (tool + ".exe")
        if candidate.is_file():
            return str(candidate)
    return shutil.which(tool)


# ---------------------------------------------------------------------------
# 单项探测（全部只读）
# ---------------------------------------------------------------------------
def probe_os() -> dict[str, Any]:
    system = platform.system()
    if system != "Windows":
        return _check("os", "操作系统", "warning",
                      f"当前运行于 {system} {platform.release()}，本启动器面向 Windows 10/11。",
                      "在 Windows 10/11 x64 上启动 80era 以获得完整桌面能力。")
    version = platform.win32_ver()
    detail = f"Windows {version[0]} · 内核 {version[1] or '未知'}"
    status = "passed" if version[1].startswith("10.") else "warning"
    return _check("os", "操作系统", status, detail,
                  "建议使用 Windows 10 1809 或更高版本。" if status != "passed" else "",
                  {"system": system, "release": version[1], "edition": version[3]})


def probe_python() -> dict[str, Any]:
    return _check("python", "Python 运行时", "passed",
                  f"Python {platform.python_version()} · {sys.executable}",
                  data={"version": platform.python_version(), "executable": sys.executable})


def probe_dependencies() -> dict[str, Any]:
    required = ("fastapi", "uvicorn", "pydantic", "multipart")
    missing = [name for name in required if importlib.util.find_spec(name) is None]
    if missing:
        return _check("dependencies", "后端依赖包", "failed",
                      f"缺少依赖：{', '.join(missing)}",
                      "在后端环境执行 pip install -r apps/backend/requirements.txt。",
                      {"required": list(required), "missing": missing})
    return _check("dependencies", "后端依赖包", "passed",
                  f"已就绪：{', '.join(required)}",
                  data={"required": list(required), "missing": []})


def probe_ffmpeg() -> dict[str, Any]:
    ffmpeg = _find_executable("ffmpeg")
    ffprobe = _find_executable("ffprobe")
    version = ""
    if ffmpeg:
        try:
            result = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=5)
            version = result.stdout.splitlines()[0] if result.stdout else ""
        except Exception as exc:  # noqa: BLE001
            version = f"版本读取失败：{exc}"
    if not ffmpeg or not ffprobe:
        missing = [n for n, v in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not v]
        return _check("ffmpeg", "FFmpeg 音视频工具", "warning",
                      f"未找到：{', '.join(missing)}；配音与视频合成不可用。",
                      "安装 FFmpeg 并设置 FFMPEG_EXECUTABLE / FFPROBE_EXECUTABLE，或加入 PATH。",
                      {"ffmpeg": ffmpeg, "ffprobe": ffprobe})
    return _check("ffmpeg", "FFmpeg 音视频工具", "passed", version or ffmpeg,
                  data={"ffmpeg": ffmpeg, "ffprobe": ffprobe, "version": version})


def probe_comfyui() -> dict[str, Any]:
    base = os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
    try:
        with _opener().open(base + "/system_stats", timeout=6) as response:
            payload = json.loads(response.read().decode("utf-8"))
        systems = payload.get("systems", [])
        devices = systems[0].get("devices", []) if systems else []
        names = [d.get("name", "") for d in devices if d.get("name")]
        return _check("comfyui", "ComfyUI 本地服务", "passed",
                      f"已连接 {base}" + (f" · {', '.join(names[:2])}" if names else ""),
                      data={"url": base, "devices": names[:4]})
    except Exception as exc:  # noqa: BLE001
        return _check("comfyui", "ComfyUI 本地服务", "failed",
                      f"{base} 不可达：{type(exc).__name__}: {str(exc)[:160]}",
                      "启动本机 ComfyUI，或设置 80ERA_COMFYUI_URL 指向正确地址。",
                      {"url": base, "error": str(exc)[:300]})


def probe_gpu() -> dict[str, Any]:
    # 延迟导入：main.py 在挂载 router 时还未定义该函数
    from app.main import _nvidia_smi_snapshot

    snapshot = _nvidia_smi_snapshot()
    if snapshot["available"]:
        gpu = snapshot["gpus"][0]
        return _check("gpu", "NVIDIA GPU 与显存", "passed",
                      f"{gpu['name']} · 显存 {gpu['memory_total_mb']} MB · 已用 {gpu['memory_used_mb']} MB",
                      data=snapshot)
    return _check("gpu", "NVIDIA GPU 与显存", "warning",
                  snapshot.get("error") or "nvidia-smi 未报告 GPU；本地图像/视频生成可能不可用。",
                  "安装 NVIDIA 驱动并确保 nvidia-smi 在 PATH 中；云端执行不受此影响。",
                  data=snapshot)


def probe_port() -> dict[str, Any]:
    port = _api_port()
    try:
        with _opener().open(f"http://127.0.0.1:{port}/api/v1/health", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if "80era" in str(payload.get("service", "")):
            return _check("api_port", f"本地 API 端口 {port}", "passed",
                          f"端口 {port} 上已有 80era API 在运行（PID {os.getpid()} 即当前服务）。",
                          data={"port": port, "occupied_by_80era": True})
        return _check("api_port", f"本地 API 端口 {port}", "warning",
                      f"端口 {port} 被其他服务响应：{payload}",
                      "停止占用端口的程序，或设置 80ERA_API_PORT 使用其他端口。",
                      data={"port": port, "occupied_by_80era": False})
    except Exception:
        pass
    sock = socket.socket()
    sock.settimeout(0.4)
    try:
        result = sock.connect_ex(("127.0.0.1", port))
    finally:
        sock.close()
    if result == 0:
        return _check("api_port", f"本地 API 端口 {port}", "warning",
                      f"端口 {port} 已被占用，但未提供 80era 健康检查响应。",
                      "查明占用进程：netstat -ano | findstr :8000，或使用 80ERA_API_PORT。",
                      data={"port": port, "occupied_by_80era": False})
    return _check("api_port", f"本地 API 端口 {port}", "passed",
                  f"端口 {port} 空闲，可直接启动本地 API。",
                  data={"port": port, "occupied_by_80era": False})


def probe_data_dir() -> dict[str, Any]:
    try:
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        probe = DATA_ROOT / f".write-test-{uuid.uuid4().hex[:8]}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return _check("data_dir", "数据目录读写", "passed", str(DATA_ROOT))
    except Exception as exc:  # noqa: BLE001
        return _check("data_dir", "数据目录读写", "failed",
                      f"{DATA_ROOT} 不可写：{exc}",
                      "修改 80ERA_DATA_DIR 指向有写权限的目录；检查磁盘权限与只读属性。",
                      {"path": str(DATA_ROOT)})


def probe_disk() -> dict[str, Any]:
    try:
        usage = shutil.disk_usage(DATA_ROOT)
        free_gb = round(usage.free / 1024 ** 3, 1)
        status = "passed" if free_gb >= 20 else "warning" if free_gb >= 5 else "failed"
        return _check("disk", "本地磁盘空间", status,
                      f"剩余 {free_gb} GB / 共 {round(usage.total / 1024 ** 3, 1)} GB",
                      "模型权重和生成视频占用较大，建议保留 20 GB 以上。" if status != "passed" else "",
                      {"free_gb": free_gb, "total_gb": round(usage.total / 1024 ** 3, 1)})
    except Exception as exc:  # noqa: BLE001
        return _check("disk", "本地磁盘空间", "warning", f"无法读取磁盘信息：{exc}")


def probe_dotnet() -> dict[str, Any]:
    if platform.system() != "Windows":
        return _check("dotnet", ".NET 桌面运行时", "skipped", "非 Windows 环境，未检测。")
    try:
        result = subprocess.run(["dotnet", "--list-runtimes"], capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=6, check=False)
        output = (result.stdout or "") + (result.stderr or "")
        if result.returncode == 0 and "Microsoft.NETCore.App" in output:
            versions = [line.strip() for line in output.splitlines() if "Microsoft.NETCore.App" in line]
            return _check("dotnet", ".NET 桌面运行时", "passed", " · ".join(versions[:2]),
                          data={"runtimes": versions[:4]})
        return _check("dotnet", ".NET 桌面运行时", "warning",
                      "未获取到 .NET 运行时列表：" + output.strip()[:140],
                      "安装 .NET 8 Desktop Runtime 后再使用 Windows 桌面壳。")
    except Exception as exc:  # noqa: BLE001
        return _check("dotnet", ".NET 桌面运行时", "warning", f"检测失败：{exc}",
                      "安装 .NET 8 Desktop Runtime 后再使用 Windows 桌面壳。")


def probe_webview2() -> dict[str, Any]:
    if platform.system() != "Windows":
        return _check("webview2", "WebView2 Runtime", "skipped", "非 Windows 环境，未检测。")
    try:
        import winreg  # type: ignore[import-not-found]

        found: list[str] = []
        path = rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_GUID}"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            # 同时查 64 位与 32 位注册表视图，避免 Evergreen 安装在 WOW64 下被漏检
            for access in (winreg.KEY_READ, winreg.KEY_READ | winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(root, path, 0, access) as key:
                        value, _ = winreg.QueryValueEx(key, "pv")
                        found.append(str(value))
                except OSError:
                    continue
        found = list(dict.fromkeys(found))
        if found:
            return _check("webview2", "WebView2 Runtime", "passed",
                          f"已安装 WebView2 Runtime {', '.join(found)}", data={"versions": found})
        return _check("webview2", "WebView2 Runtime", "warning",
                      "注册表未发现 WebView2 Runtime。",
                      "安装 Microsoft Edge WebView2 Runtime（Evergreen）后重启桌面壳。")
    except Exception as exc:  # noqa: BLE001
        return _check("webview2", "WebView2 Runtime", "warning", f"检测失败：{exc}",
                      "安装 Microsoft Edge WebView2 Runtime（Evergreen）后重启桌面壳。")


def _saved_paths() -> dict[str, str]:
    try:
        with connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key='local_model_paths'").fetchone()
        value = json.loads(row["value"]) if row else {}
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def probe_models() -> list[dict[str, Any]]:
    paths = _saved_paths()
    comfy_root = paths.get("comfyui_path", "")
    model_root = paths.get("model_root", "")
    if not comfy_root and not model_root:
        return []
    candidates: list[Path] = []
    for base in (comfy_root, model_root):
        if not base:
            continue
        root = Path(base)
        for folder in ("models/checkpoints", "models/unet", "models/diffusion_models", ""):
            target = root / folder if folder else root
            if target.is_dir():
                candidates.extend(p for p in target.iterdir()
                                  if p.is_file() and p.suffix.lower() in (".safetensors", ".ckpt", ".gguf"))
    models = []
    for path in candidates[:30]:
        size_gb = round(path.stat().st_size / 1024 ** 3, 2)
        models.append({
            "id": path.stem,
            "name": path.name,
            "mode": "local",
            "requirement": f"{size_gb} GB · 需 ComfyUI 工作流匹配",
            "status": "ready",
            "recommendation": "文件已找到；仍需在 ComfyUI /object_info 中确认节点与依赖。",
            "path": str(path),
        })
    return models


# ---------------------------------------------------------------------------
# 聚合与旧契约适配
# ---------------------------------------------------------------------------
def run_diagnostics(include_optional: bool = True) -> dict[str, Any]:
    checks = [
        probe_os(), probe_python(), probe_dependencies(), probe_ffmpeg(),
        probe_comfyui(), probe_gpu(), probe_port(), probe_data_dir(), probe_disk(),
    ]
    if include_optional:
        checks.extend([probe_dotnet(), probe_webview2()])
    summary = {
        "total": len(checks),
        "passed": sum(c["status"] == "passed" for c in checks),
        "failed": sum(c["status"] == "failed" for c in checks),
        "warning": sum(c["status"] == "warning" for c in checks),
        "skipped": sum(c["status"] == "skipped" for c in checks),
    }
    gpu = next((c["data"] for c in checks if c["id"] == "gpu"), None)
    return {
        "checked_at": now(),
        "platform": platform.platform(),
        "python_executable": sys.executable,
        "summary": summary,
        "checks": checks,
        "gpu": gpu,
        "models": probe_models(),
        "message": "全部数据由本机后端实时只读探测；检测不会安装依赖、下载模型或修改系统配置。",
    }


def legacy_ai_environment(include_optional: bool = True) -> dict[str, Any]:
    data = run_diagnostics(include_optional)
    status_map = {"passed": "passed", "failed": "failed", "warning": "warning", "skipped": "pending"}
    legacy_ids = {"os": "gpu", "gpu": "gpu", "comfyui": "comfyui", "python": "python", "disk": "disk"}
    probes = [
        {"id": target, "name": check["name"], "status": status_map[check["status"]],
         "detail": check["detail"]}
        for check in data["checks"] if (target := legacy_ids.get(check["id"]))
    ]
    gpu_data = data["gpu"] or {}
    gpu_row = None
    if gpu_data.get("available") and gpu_data.get("gpus"):
        first = gpu_data["gpus"][0]
        gpu_row = {
            "name": first.get("name"),
            "vram_total_mb": first.get("memory_total_mb"),
            "vram_used_mb": first.get("memory_used_mb"),
            "utilization_percent": first.get("utilization_percent"),
        }
    paths = _saved_paths()
    return {
        "probes": probes, "gpu": gpu_row, "models": data["models"],
        "comfyui_path": paths.get("comfyui_path", ""), "model_root": paths.get("model_root", ""),
        "message": data["message"], "checked_at": data["checked_at"],
    }


def legacy_deployment_status(include_optional: bool = True) -> dict[str, Any]:
    data = run_diagnostics(include_optional)
    mapping = {"os": "os", "dotnet": "dotnet", "webview2": "webview",
               "python": "python", "disk": "storage", "comfyui": "comfyui"}
    legacy_status = {"passed": "passed", "failed": "failed", "warning": "warning", "skipped": "pending"}
    checks = [
        {"id": target, "name": check["name"], "status": legacy_status[check["status"]],
         "detail": check["detail"]}
        for check in data["checks"] if (target := mapping.get(check["id"]))
    ]
    return {"version": "0.47.0", "checks": checks, "checked_at": data["checked_at"],
            "message": data["message"]}


class ScanRequest(BaseModel):
    scan_gpu: bool = True
    scan_python: bool = True
    scan_comfyui: bool = True
    scan_models: bool = True
    comfyui_path: str | None = None
    model_root: str | None = None
    read_only: bool = True


class PathRequest(BaseModel):
    comfyui_path: str = ""
    model_root: str = ""


@router.get(ENV_PREFIX + "/checks")
def environment_checks():
    return run_diagnostics()


@router.get(ENV_PREFIX + "/summary")
def environment_summary():
    data = run_diagnostics()
    return {"checked_at": data["checked_at"], "summary": data["summary"],
            "ready": data["summary"]["failed"] == 0}


@router.get(DESKTOP_PREFIX + "/ai-environment/status")
def desktop_ai_environment_status():
    return legacy_ai_environment()


@router.post(DESKTOP_PREFIX + "/ai-environment/scan")
def desktop_ai_environment_scan(body: ScanRequest):
    if not body.read_only:
        raise HTTPException(400, "本环境扫描只支持只读模式；不会安装依赖或下载模型")
    if body.comfyui_path is not None or body.model_root is not None:
        paths = _saved_paths()
        if body.comfyui_path is not None:
            paths["comfyui_path"] = body.comfyui_path
        if body.model_root is not None:
            paths["model_root"] = body.model_root
        with connect() as con:
            con.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES('local_model_paths',?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (json.dumps(paths, ensure_ascii=False), now()),
            )
    return legacy_ai_environment()


@router.put(DESKTOP_PREFIX + "/ai-environment/paths")
def desktop_ai_environment_paths(body: PathRequest):
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('local_model_paths',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (json.dumps({"comfyui_path": body.comfyui_path, "model_root": body.model_root},
                        ensure_ascii=False), now()),
        )
    return {"saved": True, "comfyui_path": body.comfyui_path, "model_root": body.model_root}


@router.get(DESKTOP_PREFIX + "/deployment/status")
def desktop_deployment_status():
    return legacy_deployment_status()


@router.post(DESKTOP_PREFIX + "/deployment/check")
def desktop_deployment_check(body: dict[str, Any] | None = None):
    if body and body.get("no_install") is False:
        raise HTTPException(400, "环境检查不支持自动安装；请以 no_install=true 调用")
    return legacy_deployment_status()
