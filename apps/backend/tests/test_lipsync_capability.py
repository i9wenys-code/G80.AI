"""口型能力总表：路线状态来自真实探测，缺口要写清楚，不能拿常量冒充。

这些测试把数据目录指到临时目录，所以本机真权重通常不在——正好用来验证
「缺什么就说缺什么」，再用 monkeypatch 伪造「齐全」验证就绪分支。
"""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app, connect
from app import agent_platform as agent, lipsync_capability as cap

client = TestClient(app, base_url="http://127.0.0.1:8000")


@pytest.fixture(autouse=True)
def clear_cache():
    cap._CACHE.clear()
    yield
    cap._CACHE.clear()


def _fake_manifest(tmp_path):
    models = tmp_path / "musetalk"
    models.mkdir()
    files = []
    for name, size in (("musetalkV15/unet.pth", 8), ("sd-vae/model.safetensors", 4)):
        path = models / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        files.append({"file": name, "bytes": size})
    (models / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    return models


def test_routes_are_always_reported_even_when_nothing_is_present():
    body = cap.capability()
    ids = [r["id"] for r in body["routes"]]
    assert ids == ["musetalk_candidate", "syncnet_measure", "avatar_h3"]
    for route in body["routes"]:
        assert route["status"] in {"ready", "blocked", "unverified"}
        assert route["limits"], route["id"]
        # 能跑 ≠ 质量通过：每条路线都要带上限制说明，不能只给个绿点。
    assert "不代表口型质量合格" in body["notice"]


def test_missing_weights_are_reported_not_hidden():
    body = cap.capability()
    musetalk = body["routes"][0]
    if musetalk["status"] == "blocked":
        assert musetalk["blocking"] and musetalk["ready"] is False
    summary = cap.summary()
    assert set(summary["routes"]) == {"musetalk_candidate", "syncnet_measure", "avatar_h3"}
    assert "能跑不等于口型质量已通过" in summary["notice"]


def test_musetalk_ready_only_when_signature_passes(tmp_path, monkeypatch):
    from app import lip_repair

    models = _fake_manifest(tmp_path)
    monkeypatch.setattr(lip_repair, "signature", lambda: {
        "python": "synthetic-python", "models": str(models), "face_model": str(tmp_path / "face.task"),
        "manifest_sha256": lip_repair.MANIFEST_SHA, "helper_sha256": "synthetic-helper"})
    route = cap._musetalk()
    assert route["status"] == "ready" and route["ready"] is True
    assert route["evidence"]["weights"] == 2 and route["evidence"]["bytes"] == 12
    assert set(route["present"]) == {"musetalkV15/unet.pth", "sd-vae/model.safetensors"}


def test_musetalk_blocked_message_is_verbatim(tmp_path, monkeypatch):
    from app import lip_repair

    def broken():
        raise ValueError("缺少本地修复脚本、Python或模型文件；不会自动下载或使用云端。")

    monkeypatch.setattr(lip_repair, "signature", broken)
    route = cap._musetalk()
    assert route["status"] == "blocked"
    assert route["blocking"] == ["缺少本地修复脚本、Python或模型文件；不会自动下载或使用云端。"]


def test_avatar_is_unverified_until_comfy_is_probed(monkeypatch):
    monkeypatch.setattr(cap, "_media_tools", lambda: [])
    route = cap._avatar(probe_comfy=False)
    assert route["status"] == "unverified" and route["ready"] is None
    assert "19 个 ComfyUI 节点" in route["pending_checks"]


def test_avatar_missing_media_tools_blocks_before_probing(monkeypatch):
    from app import local_avatar

    monkeypatch.setattr(cap, "_media_tools", lambda: ["ffmpeg"])
    monkeypatch.setattr(local_avatar, "capabilities",
                        lambda: pytest.fail("缺 ffmpeg 时不该去连 ComfyUI"))
    route = cap._avatar(probe_comfy=True)
    assert route["status"] == "blocked" and "ffmpeg" in route["blocking"][0]


def test_avatar_probe_reports_node_gaps(monkeypatch):
    from app import local_avatar

    monkeypatch.setattr(cap, "_media_tools", lambda: [])
    monkeypatch.setattr(local_avatar, "capabilities", lambda: {
        "available": False, "blocking": ["缺少节点：SelfLiftAvatarH3Sampler"], "limits": ["实验性"],
        "clip_options": [], "route": "参考图＋音频→联合采样",
        "lip_sync_quality_verified": False, "postproduction_video_retiming_supported": False})
    route = cap._avatar(probe_comfy=True)
    assert route["status"] == "blocked" and "SelfLiftAvatarH3Sampler" in route["blocking"][0]
    assert route["evidence"]["lip_sync_quality_verified"] is False


def test_capability_endpoint_is_cached_and_shape_stable():
    a = client.get("/api/v1/lipsync/capability")
    assert a.status_code == 200
    first = a.json()
    assert first["cached"] is False
    assert {"checked_at", "routes", "dialogue", "chain", "notice"} <= set(first)
    second = client.get("/api/v1/lipsync/capability").json()
    assert second["cached"] is True and second["checked_at"] == first["checked_at"]
    # probe_comfy 单独一份缓存，不会把「没探测」的结果冒充成「探测过」。
    probed = client.get("/api/v1/lipsync/capability", params={"probe_comfy": True}).json()
    assert probed["checked_at"] != first["checked_at"] or probed["routes"] != first["routes"]


def test_dialogue_reports_where_per_shot_voice_comes_from(monkeypatch):
    from app import trial_production

    monkeypatch.setattr(trial_production, "_piper_binary", lambda: None)
    body = cap.capability()
    sources = {s["id"]: s for s in body["dialogue"]["per_shot"]["sources"]}
    assert sources["piper"]["ready"] is False
    assert sources["qwen3_tts"]["ready"] is None  # 不探测 ComfyUI 就不敢说装了
    assert body["dialogue"]["per_shot"]["registered_as"].startswith("media_assets")
    assert any("不会自动读它" in gap for gap in body["chain"]["gaps"])


LOCAL = {"provider_id": "custom", "base_url": "http://127.0.0.1:1234/v1",
         "model": "synthetic-test", "loopback": True}


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    """照 test_agent_platform 的同一套准备：合成网关 + 临时媒体目录 + 清空旧任务。

    不直接 import 那个模块的 fixture 是因为跨模块 fixture 不会被 pytest 收集。
    """
    from app import agent_gateway as gateway
    from test_agent_platform import prepare_production, project

    monkeypatch.setattr(gateway, "choose", lambda *a: dict(LOCAL))
    monkeypatch.setattr(agent, "MEDIA_ROOT", tmp_path / "media")
    agent.MEDIA_ROOT.mkdir()
    with connect() as con:
        con.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('queued','running')")
    p = project()
    return p, prepare_production(p, monkeypatch)


def test_shot_chain_marks_missing_video_and_voice(prepared):
    p, run = prepared
    r = client.get("/api/v1/lipsync/capability",
                   params={"project_id": p["id"], "run_id": run["id"]})
    assert r.status_code == 200, r.text
    shots = r.json()["shots"]
    assert shots["shot_count"] == 1
    shot = shots["shots"][0]
    assert shot["has_video"] is False and shot["has_voice"] is False
    assert shot["routes"]["musetalk_candidate"]["eligible"] is False
    assert "还没有可修的视频" in shot["routes"]["musetalk_candidate"]["reason"]
    assert "关键帧" in shot["routes"]["avatar_h3"]["reason"]
    assert shots["trial"]["linked"] is False


def test_shot_chain_needs_both_ids():
    r = client.get("/api/v1/lipsync/capability", params={"project_id": "x"})
    assert r.status_code == 400
    assert "同时" in r.text


def test_shot_chain_without_storyboard_is_refused(monkeypatch):
    from test_agent_platform import project

    p = project()
    run = client.post(f"/api/v1/projects/{p['id']}/agents", json={"episode_no": 1}).json()
    r = client.get("/api/v1/lipsync/capability",
                   params={"project_id": p["id"], "run_id": run["id"]})
    assert r.status_code == 409 and "分镜板" in r.text


def test_handoff_reports_real_availability_instead_of_a_constant(prepared):
    """回归：handoff 以前永远写 avatar_lipsync_available=False。"""
    p, run = prepared
    body = client.get(f"/api/v1/projects/{p['id']}/agents/{run['id']}/handoff").json()
    assert isinstance(body["avatar_lipsync_available"], bool)
    assert set(body["lipsync"]["routes"]) == {"musetalk_candidate", "syncnet_measure", "avatar_h3"}
    assert "能跑不等于口型质量已通过" in body["notice"]


def test_catalog_marks_musetalk_as_an_adapter(monkeypatch):
    from app import model_catalog

    entry = next(m for m in model_catalog.MODELS if m["id"] == "musetalk-1.5")
    assert entry["integration"] == "adapter" and entry["adapter"]
    r = model_catalog.compare([])
    built = {i["id"]: i for i in r["built_in"]}
    assert built["musetalk-1.5"]["status"] == "ADAPTER"
    missing = {i["id"] for i in r["missing"]}
    assert "infinitetalk" in missing  # 仍然只是候选，不假装接入
    assert model_catalog.CATALOG_VERSION == "2026-12-01"
