"""第五十八阶段回归测试：单镜重跑 + 成片进入项目归档。

覆盖：
- 没整批生产过的任务不能单镜重跑（避免拿着空产物直接合成）。
- 重跑只影响目标镜头，其他镜头产物与 id 不变。
- 改时长会同步更新总时长并重新合成。
- 重跑失败保留上一次成功成片，并标注 stale_final。
- 归档时 FINAL 与音轨真的被交给归档器（旧实现 final_media_id 为空，成片从未归档）。
"""
import os
import tempfile
import time
import unittest.mock
import uuid
from contextlib import ExitStack
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-stage58-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import full_episode, quick_test, trial_production as tp, workstation_bridge

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"mock-media")
    return path


def _probe_stub(duration_holder: dict):
    def probe(path):
        return {"available": True, "format": {"duration": str(duration_holder["value"])}}
    return probe


def _patched_media_run(duration=25.0, archive_side_effect=None, render_side_effect=None):
    holder = {"value": duration}

    def register(path, purpose, filename=None):
        return "mock-" + Path(path).stem[:12]

    return holder, [
        unittest.mock.patch.object(tp, "_binary", return_value="ffmpeg"),
        unittest.mock.patch.object(tp, "_synthetic_keyframe", side_effect=lambda t, i, w, h: _touch(t)),
        unittest.mock.patch.object(tp, "_probe", side_effect=_probe_stub(holder)),
        unittest.mock.patch.object(tp, "_silence", side_effect=lambda t, s: _touch(t)),
        unittest.mock.patch.object(tp, "_compose", side_effect=lambda v, a, s, t, n: _touch(t)),
        unittest.mock.patch.object(quick_test, "register_media", side_effect=register),
        unittest.mock.patch.object(
            full_episode, "_render_shot",
            side_effect=render_side_effect or (lambda i, t, w, h, f, d, m: _touch(t))),
        unittest.mock.patch.object(full_episode, "_concat_videos", side_effect=lambda p, t: _touch(t)),
        unittest.mock.patch.object(full_episode, "_concat_audio", side_effect=lambda p, t: _touch(t)),
        unittest.mock.patch.object(full_episode, "_archive_result",
                                   side_effect=archive_side_effect
                                   or (lambda job, spec: {"status": "skipped"})),
        unittest.mock.patch.object(workstation_bridge, "validate_render", side_effect=lambda name: {
            "valid": True, "has_audio": True, "duration_sec": duration,
            "sha256": "mock-hash", "filename": name}),
    ]


def _create_trial(project_id: str | None = None) -> dict:
    body = {"title": "单镜重跑" + uuid.uuid4().hex[:4], "template_id": "lingshan_ep01:5",
            "source_mode": "synthetic", "with_voice": False, "with_subtitles": True}
    if project_id:
        body["project_id"] = project_id
    r = client.post("/api/v1/trial-productions", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "重跑项目" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def test_regenerate_requires_initial_run():
    trial = _create_trial()
    r = client.post(f"/api/v1/trial-productions/{trial['id']}/shots/SHOT01/regenerate", json={})
    assert r.status_code == 400
    assert "整批生产" in r.json()["detail"]


def test_regenerate_rejects_bad_motion():
    trial = _create_trial()
    with ExitStack() as stack:
        for patcher in _patched_media_run()[1]:
            stack.enter_context(patcher)
        tp._execute(trial["id"])
    r = client.post(f"/api/v1/trial-productions/{trial['id']}/shots/SHOT01/regenerate",
                    json={"motion": "spin"})
    assert r.status_code == 400
    assert "运镜" in r.json()["detail"]


def test_regenerate_touches_only_target_shot():
    trial = _create_trial()
    with ExitStack() as stack:
        for patcher in _patched_media_run()[1]:
            stack.enter_context(patcher)
        tp._execute(trial["id"])

    before = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    others = {s["id"]: (s["image_media_id"], s["video_media_id"]) for s in before["shots"] if s["id"] != "SHOT02"}

    with ExitStack() as stack:
        for patcher in _patched_media_run()[1]:
            stack.enter_context(patcher)
        tp._regenerate(trial["id"], "SHOT02")

    after = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert after["status"] == "succeeded", after.get("error")
    assert after["stale_final"] in (False, 0)
    target = next(s for s in after["shots"] if s["id"] == "SHOT02")
    assert target["revision"] == 1
    assert target["status"] == "ok"
    for shot in after["shots"]:
        if shot["id"] == "SHOT02":
            continue
        assert (shot["image_media_id"], shot["video_media_id"]) == others[shot["id"]]
        assert int(shot.get("revision") or 0) == 0
    report = after["report"]
    assert report["last_regenerated_shot"] == "SHOT02"
    assert report["revisions"]["SHOT02"] == 1
    assert after["validation"]["valid"] is True


def test_regenerate_updates_prompt_and_duration():
    trial = _create_trial()
    with ExitStack() as stack:
        for patcher in _patched_media_run()[1]:
            stack.enter_context(patcher)
        tp._execute(trial["id"])

    before = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    durations = {s["id"]: int(s["duration_sec"]) for s in before["shots"]}
    prompts = {s["id"]: s["image_prompt"] for s in before["shots"]}
    durations["SHOT03"] = 9
    new_total = float(sum(durations.values()))

    # 走真实接口：时长覆盖由接口写入，再由后台线程重新合成。
    with ExitStack() as stack:
        for patcher in _patched_media_run(duration=new_total)[1]:
            stack.enter_context(patcher)
        r = client.post(f"/api/v1/trial-productions/{trial['id']}/shots/SHOT03/regenerate",
                        json={"duration_sec": 9})
        assert r.status_code == 200, r.text
        after = r.json()
        for _ in range(200):
            after = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
            if after["status"] not in ("running", "queued"):
                break
            time.sleep(0.05)

    after = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert after["status"] == "succeeded", after.get("error")
    target = next(s for s in after["shots"] if s["id"] == "SHOT03")
    assert target["duration_sec"] == 9
    # 没传提示词就不改原提示词
    assert target["image_prompt"] == prompts["SHOT03"]
    assert after["report"]["duration_sec"] == int(new_total)
    assert after["spec"]["total_duration_sec"] == int(new_total)


def test_regenerate_failure_keeps_previous_final():
    trial = _create_trial()
    with ExitStack() as stack:
        for patcher in _patched_media_run()[1]:
            stack.enter_context(patcher)
        tp._execute(trial["id"])
    before = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert before["final_media_id"]

    def boom(image, target, width, height, fps, duration, motion):
        raise RuntimeError("模拟渲染失败")

    with ExitStack() as stack:
        for patcher in _patched_media_run(render_side_effect=boom)[1]:
            stack.enter_context(patcher)
        tp._regenerate(trial["id"], "SHOT04")

    after = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert after["status"] == "failed"
    assert after["phase"] == "regenerate_failed"
    assert after["stale_final"] in (True, 1)
    assert after["final_media_id"] == before["final_media_id"]
    assert after["final_url"] == before["final_url"]
    assert "模拟渲染失败" in after["error"]
    assert next(s for s in after["shots"] if s["id"] == "SHOT04")["status"] == "failed"


def test_archive_receives_final_media_id():
    project = _project()
    trial = _create_trial(project["id"])
    captured: dict = {}

    def archive(job, spec):
        captured.update(job)
        return {"status": "ok", "batch": {"results": []}}

    with ExitStack() as stack:
        for patcher in _patched_media_run(archive_side_effect=archive)[1]:
            stack.enter_context(patcher)
        tp._execute(trial["id"])

    result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    assert captured["video_media_id"] == result["final_media_id"]
    assert captured["project_id"] == project["id"]
    assert result["archive"]["status"] == "ok"
