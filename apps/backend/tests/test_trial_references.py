"""第五十七阶段回归测试：镜头资产绑定进入试生产。

覆盖：
- 绑定解析按版本快照取封面（资产升级不改历史镜头）。
- 旧记录（shot_uid 为空）按 shot_code 回退匹配。
- 从分镜创建试生产：镜头 id、运镜、时长、镜号与绑定一起带过来。
- 5–10 镜约束与沉默截断的拒绝。
- synthetic 运行如实记录「参考图未生效」，不冒充图生图。
- 图生图注入只改 LoadImage 与 denoise，不猜节点。
"""
import os
import tempfile
import unittest.mock
import uuid
from contextlib import ExitStack
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-stage57-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import full_episode, quick_test, trial_production as tp, workstation_bridge

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "试生产引用" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _cover() -> str:
    r = client.post(
        "/api/v1/media/upload",
        files={"file": ("cover.png", PNG, "image/png")},
        data={"purpose": "visual_asset"},
    )
    assert r.status_code == 200, r.text
    return r.json()["url"]


def _asset(project_id: str, name="温以宁", cover: str | None = None) -> dict:
    r = client.post("/api/v1/visual-assets", json={
        "name": name, "asset_type": "character", "scope": "project",
        "project_id": project_id, "summary": "女主，旧书店老板", "cover_url": cover or "",
    })
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _board(project_id: str, shot_count: int, ids: list[str] | None = None) -> dict:
    ids = ids or [f"sh-{uuid.uuid4().hex[:10]}" for _ in range(shot_count)]
    shots = [{
        "id": ids[i], "scene": f"场景 {i + 1}", "description": f"第 {i + 1} 镜画面",
        "dialogue": f"台词 {i + 1}", "shot_size": "中景",
        "camera_move": "缓慢推进" if i == 0 else "固定镜头",
        # B2 之后人工保存越界时长会被 400 拒绝（不再静默夹值），所以这里写范围内的值。
        "duration_sec": 10 if i == 0 else 4, "prompt": f"提示词 {i + 1}",
    } for i in range(shot_count)]
    r = client.post("/api/v1/storyboards", json={
        "project_id": project_id, "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]},
    })
    assert r.status_code == 200, r.text
    return r.json()["board"]


def _bind(asset: dict, project_id: str, shot_uid: str, shot_code="E1-S001", role="角色") -> dict:
    r = client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": project_id, "episode": "第一集",
        "shot_code": shot_code, "shot_uid": shot_uid, "role": role,
    })
    assert r.status_code == 200, r.text
    return r.json()["binding"]


def _patched_media_run():
    def touch(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mock-media")
        return path

    def register(path, purpose, filename=None):
        return "mock-" + Path(path).stem[:12]

    return [
        unittest.mock.patch.object(tp, "_binary", return_value="ffmpeg"),
        unittest.mock.patch.object(tp, "_synthetic_keyframe", side_effect=lambda t, i, w, h: touch(t)),
        unittest.mock.patch.object(tp, "_probe", side_effect=lambda p: {
            "available": True, "format": {"duration": "25.0"}}),
        unittest.mock.patch.object(tp, "_silence", side_effect=lambda t, s: touch(t)),
        unittest.mock.patch.object(tp, "_compose", side_effect=lambda v, a, s, t, n: touch(t)),
        unittest.mock.patch.object(quick_test, "register_media", side_effect=register),
        unittest.mock.patch.object(full_episode, "_render_shot",
                                   side_effect=lambda i, t, w, h, f, d, m: touch(t)),
        unittest.mock.patch.object(full_episode, "_concat_videos", side_effect=lambda p, t: touch(t)),
        unittest.mock.patch.object(full_episode, "_concat_audio", side_effect=lambda p, t: touch(t)),
        unittest.mock.patch.object(full_episode, "_archive_result",
                                   side_effect=lambda job, spec: {"status": "skipped"}),
        unittest.mock.patch.object(workstation_bridge, "validate_render", side_effect=lambda name: {
            "valid": True, "has_audio": True, "duration_sec": 25.0,
            "sha256": "mock-hash", "filename": name}),
    ]


# ---------------------------------------------------------------- 绑定解析


def test_resolve_uses_bound_version_snapshot():
    project = _project()
    first_cover = _cover()
    asset = _asset(project["id"], cover=first_cover)
    assert asset["version_no"] == 1
    _bind(asset, project["id"], "sh-resolve01")

    # 资产换封面 → v2；已绑定的镜头必须仍然解析到 v1 的封面
    second_cover = _cover()
    r = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"cover_url": second_cover})
    assert r.status_code == 200, r.text
    assert r.json()["version_no"] == 2

    r = client.get(
        "/api/v1/visual-assets/bindings/resolve",
        params={"project_id": project["id"], "shot_uids": "sh-resolve01", "shot_codes": "E1-S001"},
    )
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["count"] == 1
    binding = item["bindings"][0]
    assert binding["asset_version_no"] == 1
    assert binding["cover_url"] == first_cover
    assert binding["cover_path"] and Path(binding["cover_path"]).is_file()
    assert item["cover_ready"] == 1


def test_resolve_falls_back_to_shot_code_for_legacy_rows():
    project = _project()
    asset = _asset(project["id"])
    _bind(asset, project["id"], shot_uid="", shot_code="E1-S007")

    r = client.get("/api/v1/visual-assets/bindings/resolve", params={
        "project_id": project["id"], "shot_uids": "sh-legacy01,sh-legacy02",
        "shot_codes": "E1-S007,E1-S008",
    })
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items[0]["count"] == 1 and items[0]["bindings"][0]["asset_id"] == asset["id"]
    assert items[1]["count"] == 0


def test_resolve_requires_shot_uid():
    r = client.get("/api/v1/visual-assets/bindings/resolve", params={"project_id": "x"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 从分镜创建


def test_from_storyboard_carries_shot_uid_and_binding():
    project = _project()
    board = _board(project["id"], 5)
    shot_uid = board["payload"]["episodes"][0]["shots"][0]["id"]
    asset = _asset(project["id"], cover=_cover())
    _bind(asset, project["id"], shot_uid)

    r = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"],
        "source_mode": "synthetic", "reference_policy": "auto", "with_voice": False,
    })
    assert r.status_code == 201, r.text
    trial = r.json()
    assert trial["project_id"] == project["id"]
    assert trial["template_id"] is None
    assert len(trial["shots"]) == 5
    first = trial["shots"][0]
    assert first["shot_uid"] == shot_uid
    assert first["shot_code"] == "E1-S001"
    assert first["episode"] == "第一集"
    assert first["motion"] == "zoom_in"          # 缓慢推进 → zoom_in
    assert first["duration_sec"] == 10           # 首镜 10 秒原样带入试生产
    assert first["voice_text"] == "台词 1"
    assert first["references"] and first["references"][0]["asset_id"] == asset["id"]
    assert first["reference_ready"] == 1
    assert trial["spec"]["reference_policy"] == "auto"

    # 详情接口同样带回绑定解析，刷新页面也不会丢参考图
    detail = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert detail["shots"][0]["references"][0]["asset_version_no"] == 1


def test_from_storyboard_rejects_silent_truncation():
    project = _project()
    board = _board(project["id"], 12)
    r = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
    })
    assert r.status_code == 400
    assert "10" in r.json()["detail"]

    # 显式挑选 5 镜则可以
    ids = [s["id"] for s in board["payload"]["episodes"][0]["shots"][:5]]
    r = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
        "shot_ids": ids,
    })
    assert r.status_code == 201, r.text
    assert [s["shot_uid"] for s in r.json()["shots"]] == ids


def test_from_storyboard_rejects_under_five():
    project = _project()
    board = _board(project["id"], 4)
    r = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
    })
    assert r.status_code == 400
    assert "5" in r.json()["detail"]


def test_create_rejects_duplicate_shot_uid():
    shots = [{"id": f"S{i}", "image_prompt": "p", "duration_sec": 2, "shot_uid": "sh-same"}
             for i in range(5)]
    r = client.post("/api/v1/trial-productions", json={"shots": shots, "source_mode": "synthetic"})
    assert r.status_code == 400
    assert "镜头 id" in r.json()["detail"]


# ---------------------------------------------------------------- 执行链路


def test_synthetic_run_records_reference_honestly():
    project = _project()
    board = _board(project["id"], 5)
    shot_uid = board["payload"]["episodes"][0]["shots"][0]["id"]
    asset = _asset(project["id"], cover=_cover())
    _bind(asset, project["id"], shot_uid)

    trial = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"],
        "source_mode": "synthetic", "reference_policy": "auto",
        "with_voice": False, "with_subtitles": True,
    }).json()

    with ExitStack() as stack:
        for patcher in _patched_media_run():
            stack.enter_context(patcher)
        tp._execute(trial["id"])

    result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    report = result["report"]
    assert report["reference_bound_shots"] == 1
    assert report["reference_applied_shots"] == 0
    detail = next(r for r in report["reference_details"] if r["shot_uid"] == shot_uid)
    assert detail["applied"] is False
    assert "synthetic" in detail["reason"]
    assert report["img2img_shots"] == 0

    first = result["shots"][0]
    assert first["generated"]["keyframe"]["source"] == "synthetic"
    assert first["generated"]["keyframe"]["reference"]["applied"] is False
    assert first["generated"]["keyframe"]["reference"]["asset_id"] == asset["id"]


# ---------------------------------------------------------------- 图生图注入


def test_i2i_workflow_absent_is_reported_as_none():
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", Path(tempfile.mkdtemp())):
        assert tp._i2i_workflow() is None


def test_inject_reference_sets_load_image_and_denoise():
    workflow = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
        "4": {"class_type": "VAEEncode", "inputs": {"pixels": ["1", 0]}},
        "5": {"class_type": "KSamplerAdvanced", "inputs": {
            "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "noise_seed": 1, "denoise": 1.0}},
    }
    out, stats = tp._inject_reference(workflow, "uploaded/ref.png", "new prompt", "bad",
                                      512, 768, 7, "run")
    assert stats == {"load_image_nodes": 1, "images_provided": 1, "injected": 1}
    assert out["1"]["inputs"]["image"] == "uploaded/ref.png"
    assert out["2"]["inputs"]["text"] == "new prompt"
    assert out["3"]["inputs"]["text"] == "bad"
    assert out["5"]["inputs"]["denoise"] == 0.65
    assert out["5"]["inputs"]["noise_seed"] == 7
    # 原始工作流不被就地修改
    assert workflow["1"]["inputs"]["image"] == "placeholder.png"
    # 统计不能写进工作流：顶层每个键都是 ComfyUI 的节点 id
    assert "_reference_injection" not in out


def test_inject_reference_requires_load_image():
    workflow = {"1": {"class_type": "KSampler", "inputs": {"denoise": 0.8}}}
    with unittest.mock.patch.object(full_episode, "_inject_prompt", side_effect=lambda wf, *a: wf):
        try:
            tp._inject_reference(workflow, "x.png", "p", "n", 512, 512, 1, "r")
        except RuntimeError as exc:
            assert "LoadImage" in str(exc)
        else:
            raise AssertionError("缺少 LoadImage 时应报错，而不是静默生成")
