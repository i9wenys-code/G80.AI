"""ComfyUI 本地服务管理：随工作台自动拉起、手动启停、状态探测。

边界（和 process_launcher.py 同一套规矩）：
- 只启动「配置里那一份」启动脚本，或「配置里那一对 python + main.py」；不接受前端传入的命令行。
- 只探测本机回环地址，不做跨机转发。
- 停止只认本模块记录的 PID，不扫描、不结束用户自己开的 ComfyUI。
- 探测结果如实返回：连不上就说连不上，不缓存成「已连接」。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, now

router = APIRouter(prefix="/api/v1/comfy", tags=["comfy"])

SETTINGS_KEY = "comfy_service"
STATE_FILE = DATA_ROOT / "launcher" / "comfyui.json"
PROBE_TIMEOUT = 1.5
START_GRACE_SECONDS = 180  # 超过这个时间还没起来，状态里就不再说「正在启动」

# 本机常见安装位置：便携包 / 官方包 / 用户自建。按顺序取第一个存在的启动脚本。
LAUNCHER_CANDIDATES = (
    Path(r"D:/ComfyUI/启动ComfyUI.bat"),
    Path(r"D:/ComfyUI/run_nvidia_gpu.bat"),
    Path(r"D:/ComfyUI/run_cpu.bat"),
    Path(r"D:/ComfyUI_windows_portable/ComfyUI/run_nvidia_gpu.bat"),
    Path(r"D:/ComfyUI_windows_portable/run_nvidia_gpu.bat"),
    Path.home() / "ComfyUI" / "run_nvidia_gpu.bat",
)
PYTHON_CANDIDATES = (
    (Path(r"D:/ComfyUI/python_embeded/python.exe"), Path(r"D:/ComfyUI/ComfyUI/main.py")),
    (Path(r"D:/ComfyUI/python_embeded/python.exe"), Path(r"D:/ComfyUI/main.py")),
)

DEFAULT_CONFIG: dict[str, Any] = {
    "autostart": True,      # 随工作台启动时拉起来；找不到启动器就什么都不做
    "launcher": "",         # 留空 = 按 LAUNCHER_CANDIDATES 自动找
    "python": "",
    "main": "",
    "base_url": "http://127.0.0.1:8188",
    "extra_args": "",       # 只追加到 python main.py 后面，例如 --lowvram
}


def _config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    cfg["base_url"] = os.environ.get("80ERA_COMFYUI_URL", DEFAULT_CONFIG["base_url"]).rstrip("/")
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,)).fetchone()
    if row:
        try:
            saved = json.loads(row["value"])
            if isinstance(saved, dict):
                for key in DEFAULT_CONFIG:
                    if key in saved and isinstance(saved[key], type(DEFAULT_CONFIG[key])):
                        cfg[key] = saved[key]
        except Exception:
            pass
    return cfg


def _save_config(cfg: dict[str, Any]) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (SETTINGS_KEY, json.dumps(cfg, ensure_ascii=False), now()),
        )


def _reachable(base_url: str, timeout: float = PROBE_TIMEOUT) -> tuple[bool, str]:
    """绕开系统代理探 /system_stats；连不上时把原因带回去，不吞异常。"""
    url = (base_url or DEFAULT_CONFIG["base_url"]).rstrip("/") + "/system_stats"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as response:
            return 200 <= response.status < 300, "" if 200 <= response.status < 300 else f"HTTP {response.status}"
    except Exception as exc:
        return False, str(exc)[:240]


def _resolve_launcher(cfg: dict[str, Any]) -> tuple[str, list[str], str]:
    """返回 (方式, 实际命令, 路径)。方式 ∈ launcher / python / none。

    显式配置的路径优先；配错了（文件不存在）就继续往下找，别让一次手误把自动启动废掉。
    """
    launcher = str(cfg.get("launcher") or "").strip()
    if launcher and Path(launcher).is_file():
        return "launcher", [], launcher
    for candidate in LAUNCHER_CANDIDATES:
        if candidate.is_file():
            return "launcher", [], str(candidate)
    python = str(cfg.get("python") or "").strip()
    main = str(cfg.get("main") or "").strip()
    if python and main and Path(python).is_file() and Path(main).is_file():
        argv = [python, main] + [a for a in str(cfg.get("extra_args") or "").split() if a]
        return "python", argv, main
    for python_path, main_path in PYTHON_CANDIDATES:
        if python_path.is_file() and main_path.is_file():
            argv = [str(python_path), str(main_path)]
            return "python", argv, str(main_path)
    return "none", [], ""


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=4, check=False,
            ).stdout
            return str(pid) in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _spawn(kind: str, argv: list[str], target: str) -> subprocess.Popen:
    """后台拉起，不挂到 API 进程的控制台上。"""
    flags = 0
    if os.name == "nt":
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP：不弹黑窗，且 Ctrl+C 不会串到工作台。
        flags = 0x08000000 | 0x00000200
        if kind == "launcher":
            # CreateProcess 不能直接执行 .bat，必须经 cmd /c。
            argv = ["cmd.exe", "/c", target]
    else:
        argv = [target]
    return subprocess.Popen(
        argv,
        cwd=str(Path(target).parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def status_block() -> dict[str, Any]:
    cfg = _config()
    ok, reason = _reachable(cfg["base_url"])
    kind, argv, target = _resolve_launcher(cfg)
    state = _load_state()
    pid = int(state.get("pid") or 0)
    started_at = state.get("started_at") or ""
    alive = bool(pid) and _alive(pid)
    starting, state_note = False, ""
    if pid and not ok:
        if alive:
            try:
                age = time.time() - time.mktime(time.strptime(started_at, "%Y-%m-%dT%H:%M:%S"))
            except Exception:
                age = 0.0
            starting = age < START_GRACE_SECONDS
        else:
            # 本工作台拉起的进程已经没了、端口也没通：如实说「启动后退出」，别让人一直等。
            state_note = "启动后退出"
    return {
        "reachable": ok,
        "starting": starting,
        "base_url": cfg["base_url"],
        "reason": reason,
        "autostart": bool(cfg["autostart"]),
        "launcher_kind": kind,
        "launcher_path": target,
        "launcher_found": kind != "none",
        "configured_launcher": cfg.get("launcher") or "",
        "configured_missing": bool(str(cfg.get("launcher") or "").strip())
        and not Path(str(cfg["launcher"]).strip()).is_file(),
        "configured_python": cfg.get("python") or "",
        "configured_main": cfg.get("main") or "",
        "checked": [str(p) for p in LAUNCHER_CANDIDATES],
        "pid": pid if alive else 0,
        "started_at": started_at,
        "state_note": state_note,
        "message": (
            "ComfyUI 在线。" if ok
            else "ComfyUI 正在启动，通常 20–60 秒后可用。" if starting
            else "ComfyUI 启动后很快退出了，可能缺依赖或端口被占用；请手动开一次看报错。" if state_note
            else "ComfyUI 未启动，可以点「启动 ComfyUI」。" if kind != "none"
            else "配置里填的启动脚本不存在，也没找到默认启动器。" if str(cfg.get("launcher") or "").strip()
            else "没找到 ComfyUI 启动器：请在下面填启动脚本路径，或手动启动 ComfyUI。"
        ),
    }


def start_comfy(force: bool = False) -> dict[str, Any]:
    cfg = _config()
    ok, _ = _reachable(cfg["base_url"])
    if ok:
        return {"started": False, "reachable": True, "message": "ComfyUI 已经在线，未重复启动。"}
    state = _load_state()
    pid = int(state.get("pid") or 0)
    if pid and _alive(pid) and not force:
        return {"started": False, "reachable": False, "pid": pid,
                "message": "ComfyUI 已经在启动中（PID %d），等它就绪即可。" % pid}
    kind, argv, target = _resolve_launcher(cfg)
    if kind == "none":
        configured = str(cfg.get("launcher") or "").strip()
        if configured:
            raise HTTPException(409, f"配置里的启动脚本不存在：{configured}。请改成真实路径，或手动启动 ComfyUI。")
        raise HTTPException(
            409,
            "没找到 ComfyUI 启动器。请填写启动脚本路径（例如 D:\\ComfyUI\\启动ComfyUI.bat），"
            "或直接手动启动 ComfyUI 后再生成。",
        )
    try:
        proc = _spawn(kind, argv, target)
    except Exception as exc:
        raise HTTPException(500, f"启动 ComfyUI 失败：{str(exc)[:200]}")
    _save_state({"pid": proc.pid, "kind": kind, "target": target,
                 "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": "80era"})
    return {"started": True, "reachable": False, "pid": proc.pid, "launcher": target,
            "message": "已启动 ComfyUI（PID %d），通常 20–60 秒后可用。" % proc.pid}


def stop_comfy() -> dict[str, Any]:
    state = _load_state()
    pid = int(state.get("pid") or 0)
    if not pid or not _alive(pid):
        _save_state({})
        return {"stopped": False, "message": "没有本工作台启动的 ComfyUI 在运行；不会去结束其他进程。"}
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=10, check=False)
        else:
            os.kill(pid, 15)
    except Exception as exc:
        raise HTTPException(500, f"停止失败：{str(exc)[:200]}")
    _save_state({})
    return {"stopped": True, "pid": pid, "message": "已停止本工作台启动的 ComfyUI。"}


def autostart_in_background(delay: float = 2.0) -> None:
    """工作台启动时在后台看一眼：配置允许、能连上就什么都不做。"""

    def run() -> None:
        try:
            time.sleep(delay)
            cfg = _config()
            if not cfg["autostart"]:
                return
            if _reachable(cfg["base_url"])[0]:
                return
            if _resolve_launcher(cfg)[0] == "none":
                return
            start_comfy()
        except Exception:
            pass  # 自动启动失败不影响 API 本身

    threading.Thread(target=run, name="comfy-autostart", daemon=True).start()


class ConfigInput(BaseModel):
    autostart: bool | None = None
    launcher: str | None = Field(default=None, max_length=400)
    python: str | None = Field(default=None, max_length=400)
    main: str | None = Field(default=None, max_length=400)
    extra_args: str | None = Field(default=None, max_length=200)


@router.get("/service")
def get_service() -> dict[str, Any]:
    return status_block()


@router.put("/config")
def update_config(body: ConfigInput) -> dict[str, Any]:
    cfg = _config()
    if body.autostart is not None:
        cfg["autostart"] = bool(body.autostart)
    if body.launcher is not None:
        cfg["launcher"] = body.launcher.strip()
    if body.python is not None:
        cfg["python"] = body.python.strip()
    if body.main is not None:
        cfg["main"] = body.main.strip()
    if body.extra_args is not None:
        if re.search(r"[&|<>`$]", body.extra_args):
            raise HTTPException(400, "附加参数里不能带 shell 控制符。")
        cfg["extra_args"] = body.extra_args.strip()
    _save_config(cfg)
    return status_block()


@router.post("/start")
def start(force: bool = False) -> dict[str, Any]:
    result = start_comfy(force=force)
    result["status"] = status_block()
    return result


@router.post("/stop")
def stop() -> dict[str, Any]:
    result = stop_comfy()
    result["status"] = status_block()
    return result
