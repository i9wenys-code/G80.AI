"""启动器进程管理 API（个人自用版主文档优先级第 3 项）。

边界说明：
- 本 API 运行在 FastAPI 进程内，**不能启动自己**（先有鸡才有蛋）。API 的启动交给
  scripts/start-80era.ps1 或 Windows 桌面壳；这里只管理独立 Worker 进程。
- 不执行任意命令：只允许启动预定义的 run_worker.py，停止对象只能是本模块记录的 PID。
- 不负责启动 ComfyUI：它的安装路径与启动参数因机器而异，由用户自行启动，
  环境探测会如实显示其可达性。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.main import DATA_ROOT, now

router = APIRouter(prefix="/api/v1/launcher", tags=["launcher"])

BACKEND_DIR = Path(__file__).resolve().parent.parent
RUN_WORKER = BACKEND_DIR / "run_worker.py"
LOG_DIR = DATA_ROOT / "logs"
STATE_FILE = DATA_ROOT / "launcher" / "processes.json"
STARTED_AT = time.time()
LOG_SERVICES = ("backend", "worker", "launcher")
_WORKER_HANDLE: subprocess.Popen | None = None  # 显式 wait，避免子进程对象 GC 时告警


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({**state, "updated_at": now()}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _alive(pid: int) -> bool:
    # 自己启动的子进程用系统进程句柄判定；tasklist 在受限环境可能不可用，
    # 且对输出做子串匹配会把 123 误认成 1234。
    if _WORKER_HANDLE is not None and _WORKER_HANDLE.pid == pid:
        return _WORKER_HANDLE.poll() is None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        # 不用 os.kill(pid, 0)：Windows 上该调用会真的终止进程
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=6, check=False,
        )
        import csv
        return result.returncode == 0 and any(
            len(row) > 1 and row[1] == str(pid)
            for row in csv.reader(result.stdout.splitlines()))
    except Exception:
        return False


def _log_tail(name: str, limit: int = 20) -> str:
    path = LOG_DIR / f"{name}.log"
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-limit:])
    except Exception:
        return ""


def worker_status() -> dict[str, Any]:
    record = _load_state().get("worker")
    if not isinstance(record, dict) or not record.get("pid"):
        return {"running": False, "pid": None, "note": "未记录 Worker 进程"}
    pid = int(record["pid"])
    alive = _alive(pid)
    return {
        "running": alive,
        "pid": pid if alive else None,
        "started_at": record.get("started_at"),
        "command": record.get("command"),
        "log_path": str(LOG_DIR / "worker.log"),
        "note": "Worker 正在运行" if alive else "记录的 Worker 进程已退出，状态已失效",
    }


def start_worker() -> dict[str, Any]:
    global _WORKER_HANDLE
    current = worker_status()
    if current["running"]:
        return {"status": "already_running", **current}
    if getattr(sys, "frozen", False):
        entry = Path(sys.executable).resolve().parent / "worker" / "80era-worker.exe"
        command = [str(entry)]
        working_dir = entry.parent
    else:
        entry = RUN_WORKER
        command = [sys.executable, "-u", str(entry)]
        working_dir = BACKEND_DIR
    if not entry.is_file():
        raise HTTPException(500, f"未找到 Worker 入口：{entry}")

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["80ERA_DATA_DIR"] = str(DATA_ROOT.resolve())
    env.setdefault("PYTHONUTF8", "1")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        handle = (LOG_DIR / "worker.log").open("ab", buffering=0)
        process = subprocess.Popen(
            command, cwd=str(working_dir), env=env, stdout=handle,
            stderr=subprocess.STDOUT, creationflags=creationflags,
        )
        handle.close()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Worker 启动失败：{exc}")

    _WORKER_HANDLE = process
    _save_state({"worker": {
        "pid": process.pid, "started_at": now(), "command": " ".join(command),
    }})
    time.sleep(1.2)
    if process.poll() is not None:
        _save_state({"worker": None})
        tail = _log_tail("worker")
        raise HTTPException(500, f"Worker 启动后立即退出（退出码 {process.returncode}）。日志尾部：{tail[-800:]}")
    return {"status": "started", **worker_status()}


def stop_worker(force: bool = False) -> dict[str, Any]:
    global _WORKER_HANDLE
    record = _load_state().get("worker")
    if not isinstance(record, dict) or not record.get("pid"):
        return {"status": "already_stopped", "note": "未记录 Worker 进程"}
    pid = int(record["pid"])
    if not _alive(pid):
        _save_state({"worker": None})
        return {"status": "already_stopped", "pid": pid, "note": "进程此前已退出"}

    if os.name == "nt":
        args = ["taskkill", "/PID", str(pid), "/T"]
        if force:
            args.append("/F")
        subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12, check=False)
    else:
        try:
            os.kill(pid, 15)  # SIGTERM，非 Windows 环境只做温和停止
        except OSError:
            pass

    for _ in range(12):
        if not _alive(pid):
            break
        time.sleep(0.25)
    forced = _alive(pid)
    if forced and os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=12, check=False)
        time.sleep(0.4)
        forced = _alive(pid)
    if _WORKER_HANDLE is not None and _WORKER_HANDLE.pid == pid:
        try:
            _WORKER_HANDLE.wait(timeout=3)
        except subprocess.TimeoutExpired:
            # taskkill 受限时仍能终止本模块持有句柄的 Worker。
            _WORKER_HANDLE.terminate()
            _WORKER_HANDLE.wait(timeout=3)
        except Exception:
            pass
        forced = _WORKER_HANDLE.poll() is None
        _WORKER_HANDLE = None
    _save_state({"worker": None})
    return {"status": "stopped", "pid": pid, "forced": forced,
            "note": "Worker 已停止" if not forced else "已发送强制终止，请检查 tasklist 确认"}


def api_status() -> dict[str, Any]:
    try:
        port = int(os.environ.get("80ERA_API_PORT", "8000"))
    except ValueError:
        port = 8000
    return {
        "running": True,
        "pid": os.getpid(),
        "port": port,
        "python": sys.executable,
        "uptime_sec": int(time.time() - STARTED_AT),
        "version": "0.47.0",
        "log_path": str(LOG_DIR / "backend.log"),
        "data_root": str(DATA_ROOT),
        "note": "API 进程由 Windows 启动脚本或桌面壳拉起，不能由 API 自身启动。",
    }


@router.get("/status")
def launcher_status():
    return {"api": api_status(), "worker": worker_status(),
            "checked_at": now()}


@router.get("/logs")
def launcher_logs(service: str = Query("backend"), lines: int = Query(200, ge=1, le=2000)):
    if service not in LOG_SERVICES:
        raise HTTPException(400, f"service 只能是 {', '.join(LOG_SERVICES)}")
    tail = _log_tail(service, lines)
    return {"service": service, "lines": tail.splitlines() if tail else [],
            "path": str(LOG_DIR / f"{service}.log")}


@router.post("/worker/start")
def launcher_worker_start():
    return start_worker()


@router.post("/worker/stop")
def launcher_worker_stop():
    return stop_worker()


@router.post("/worker/restart")
def launcher_worker_restart():
    stopped = stop_worker()
    started = start_worker()
    return {"status": "restarted", "stop": stopped, "start": started}
