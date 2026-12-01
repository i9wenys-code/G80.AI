"""ComfyUI 本地服务管理：找不到启动器要给出可操作报错，不伪造「已连接」。"""
import os
import tempfile

# DATA_ROOT 在 import app.main 时定死，必须抢在前面。
if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-comfy-test-")

import pytest
from fastapi.testclient import TestClient

# 先导 app.main：comfy_service 在导入时要 from app.main import ...，反过来先导会循环。
from app.main import app
from app import comfy_service

client = TestClient(app, base_url="http://127.0.0.1:8000")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """不碰真实端口、不真的 spawn 进程：把探测和解析都换掉。"""
    monkeypatch.setattr(comfy_service, "STATE_FILE", tmp_path / "comfyui.json")
    monkeypatch.setattr(comfy_service, "_reachable", lambda base, timeout=1.5: (False, "Connection refused"))
    monkeypatch.setattr(comfy_service, "_resolve_launcher", lambda cfg: ("none", [], ""))
    monkeypatch.setattr(comfy_service, "LAUNCHER_CANDIDATES", ())
    monkeypatch.setattr(comfy_service, "PYTHON_CANDIDATES", ())
    yield


def _set(**body):
    return client.put("/api/v1/comfy/config", json=body)


def test_service_status_is_honest_when_nothing_is_running():
    detail = client.get("/api/v1/comfy/service").json()
    assert detail["reachable"] is False
    assert detail["starting"] is False
    assert detail["launcher_found"] is False
    assert "启动器" in detail["message"]


def test_start_without_launcher_explains_what_to_do():
    response = client.post("/api/v1/comfy/start")
    assert response.status_code == 409
    assert "启动脚本" in response.json()["detail"]


def test_configured_launcher_that_does_not_exist_is_named_in_the_error():
    _set(launcher=r"D:\nowhere\启动ComfyUI.bat")
    assert client.get("/api/v1/comfy/service").json()["configured_missing"] is True
    response = client.post("/api/v1/comfy/start")
    assert response.status_code == 409
    assert "启动ComfyUI.bat" in response.json()["detail"]


def test_extra_args_reject_shell_control_characters():
    response = _set(extra_args="--lowvram && del x")
    assert response.status_code == 400
    assert "--lowvram --normalvram" not in response.text


def test_stop_never_kills_something_it_did_not_start():
    result = client.post("/api/v1/comfy/stop").json()
    assert result["stopped"] is False
    assert "不会去结束其他进程" in result["message"]


def test_autostart_switch_round_trips():
    detail = _set(autostart=False).json()
    assert detail["autostart"] is False
    detail = _set(autostart=True).json()
    assert detail["autostart"] is True


def test_start_reports_pid_when_a_launcher_is_available(monkeypatch, tmp_path):
    launcher = tmp_path / "启动ComfyUI.bat"
    launcher.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(comfy_service, "_resolve_launcher", lambda cfg: ("launcher", [], str(launcher)))

    class FakeProc:
        pid = 4321

    spawned = {}

    def fake_spawn(kind, argv, target):
        spawned.update({"kind": kind, "target": target})
        return FakeProc()

    monkeypatch.setattr(comfy_service, "_spawn", fake_spawn)
    monkeypatch.setattr(comfy_service, "_alive", lambda pid: pid == 4321)

    result = client.post("/api/v1/comfy/start").json()
    assert result["started"] is True
    assert result["pid"] == 4321
    assert spawned["kind"] == "launcher"
    assert spawned["target"] == str(launcher)

    again = client.post("/api/v1/comfy/start").json()
    assert again["started"] is False
    assert "已经在启动中" in again["message"]
