"""第五十九阶段回归测试：图生图空跑（dry-run）。

覆盖：
- 没有工作流 / 没有 ComfyUI 时如实列缺口，不假装 ready。
- 有 API 工作流 + object_info 时，注入后的工作流真实落盘，LoadImage 与 denoise 被改写。
- reference_policy=dry_run 时关键帧不是参考图生成的，报告单独记账。
- 独立预演接口对「没绑参考图」的镜头也给结论，而不是静默跳过。
"""
import json
import os
import tempfile
import unittest.mock
import uuid
from contextlib import ExitStack
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-stage59-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import full_episode, quick_test, trial_production as tp, workstation_bridge

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _empty_wf_dir() -> str:
    """测试不能依赖本机是否装了工作流：一律指向空目录。"""
    return tempfile.mkdtemp(prefix="80era-nowf-")

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

API_WF = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
    "4": {"class_type": "VAEEncode", "inputs": {"pixels": ["1", 0]}},
    "5": {"class_type": "KSamplerAdvanced", "inputs": {
        "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
        "noise_seed": 1, "denoise": 1.0}},
}


def _png_file(folder: Path, name="ref.png") -> Path:
    path = folder / name
    path.write_bytes(PNG)
    return path


def _wf_dir(workflow: dict | None = API_WF, name="z-image图生图.json") -> Path:
    folder = Path(tempfile.mkdtemp(prefix="wf-"))
    if workflow is not None:
        (folder / name).write_text(json.dumps(workflow, ensure_ascii=False), encoding="utf-8")
    return folder


# ---------------------------------------------------------------- 单元层


def test_dry_run_without_workflow_reports_gap():
    folder = _wf_dir(None)
    run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._i2i_dry_run(_png_file(run_dir), "提示词", "bad", run_dir, "SHOT01")
    assert record["executed"] is False
    assert record["ready"] is False
    assert record["workflow_exists"] is False
    assert any("工作流不存在" in b for b in record["blockers"])
    # 落盘留证：装好 ComfyUI 后可以逐条对照
    assert (run_dir / "SHOT01-i2i-dry-run.json").is_file()


def test_dry_run_injects_and_saves_api_workflow():
    folder = _wf_dir()
    run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
    ref = _png_file(run_dir)
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._i2i_dry_run(ref, "药鼎前的温以宁", "bad", run_dir, "SHOT02",
                                 object_info={"anything": {}}, width=768, height=1280)
    assert record["ready"] is True, record["blockers"]
    assert record["static"]["format"] == "api"
    assert record["static"]["load_image_nodes"][0]["id"] == "1"
    assert record["reference"]["format"] == "png"
    assert record["reference"]["width"] == 1 and record["reference"]["height"] == 1
    # 上传名按「镜头-序号」规划，真跑时也照这个名字传，报告里才对得上号。
    assert record["injected"]["image"] == "SHOT02-reference-0.png"
    assert record["injected"]["denoise"] == 0.65
    saved = Path(record["api_saved"])
    assert saved.is_file()
    wf = json.loads(saved.read_text(encoding="utf-8"))
    assert wf["1"]["inputs"]["image"] == "SHOT02-reference-0.png"  # 参考图确实写进 LoadImage
    assert wf["5"]["inputs"]["denoise"] == 0.65


def test_dry_run_without_object_info_is_not_ready_even_if_workflow_ok():
    folder = _wf_dir()
    run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._i2i_dry_run(_png_file(run_dir), "p", "n", run_dir, "SHOT03")
    assert record["workflow_exists"] is True
    assert record["object_info_available"] is False
    assert record["ready"] is False
    assert record["api_saved"] is None                   # 没有 object_info 就不伪造工作流
    assert any("ComfyUI 未在线" in b for b in record["blockers"])


def test_dry_run_reports_missing_reference_file():
    folder = _wf_dir()
    run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._i2i_dry_run(run_dir / "nope.png", "p", "n", run_dir, "SHOT04",
                                 object_info={"anything": {}})
    assert record["reference"]["exists"] is False
    assert record["ready"] is False
    assert any("参考图不存在" in b for b in record["blockers"])


# ---------------------------------------------------------------- 试生产链路


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "空跑" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _cover() -> str:
    r = client.post("/api/v1/media/upload", files={"file": ("cover.png", PNG, "image/png")},
                    data={"purpose": "visual_asset"})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def _asset(project_id: str, cover: str) -> dict:
    r = client.post("/api/v1/visual-assets", json={
        "name": "温以宁", "asset_type": "character", "scope": "project",
        "project_id": project_id, "summary": "女主", "cover_url": cover})
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _board(project_id: str, count: int) -> dict:
    shots = [{"id": f"sh-{uuid.uuid4().hex[:10]}", "scene": f"场景{i}", "description": f"画面{i}",
              "dialogue": f"台词{i}", "shot_size": "中景", "camera_move": "固定镜头",
              "duration_sec": 4, "prompt": f"提示词{i}"} for i in range(count)]
    r = client.post("/api/v1/storyboards", json={
        "project_id": project_id, "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}})
    assert r.status_code == 200, r.text
    return r.json()["board"]


def _patched_media_run():
    def touch(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mock-media")
        return path

    return [
        unittest.mock.patch.object(tp, "_binary", return_value="ffmpeg"),
        unittest.mock.patch.object(tp, "_synthetic_keyframe", side_effect=lambda t, i, w, h: touch(t)),
        unittest.mock.patch.object(tp, "_probe", side_effect=lambda p: {
            "available": True, "format": {"duration": "20.0"}}),
        unittest.mock.patch.object(tp, "_silence", side_effect=lambda t, s: touch(t)),
        unittest.mock.patch.object(tp, "_compose", side_effect=lambda v, a, s, t, n: touch(t)),
        unittest.mock.patch.object(quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:10]),
        unittest.mock.patch.object(full_episode, "_render_shot",
                                   side_effect=lambda i, t, w, h, f, d, m: touch(t)),
        unittest.mock.patch.object(full_episode, "_concat_videos", side_effect=lambda p, t: touch(t)),
        unittest.mock.patch.object(full_episode, "_concat_audio", side_effect=lambda p, t: touch(t)),
        unittest.mock.patch.object(full_episode, "_archive_result",
                                   side_effect=lambda job, spec: {"status": "skipped"}),
        unittest.mock.patch.object(workstation_bridge, "validate_render", side_effect=lambda name: {
            "valid": True, "has_audio": True, "duration_sec": 20.0,
            "sha256": "mock-hash", "filename": name}),
    ]


def test_dry_run_policy_keeps_keyframe_honest():
    project = _project()
    board = _board(project["id"], 5)
    shot_uid = board["payload"]["episodes"][0]["shots"][0]["id"]
    asset = _asset(project["id"], _cover())
    client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": project["id"], "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": shot_uid, "role": "角色"})

    trial = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"],
        "source_mode": "synthetic", "reference_policy": "dry_run", "with_voice": False,
    }).json()

    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "COMFY_WF_DIR", Path(_empty_wf_dir())))
        for patcher in _patched_media_run():
            stack.enter_context(patcher)
        tp._execute(trial["id"])

    result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    first = result["shots"][0]
    keyframe = first["generated"]["keyframe"]
    assert keyframe["source"] == "synthetic"                 # 没真跑图生图
    assert keyframe["reference"]["applied"] is False
    assert "dry_run" in keyframe["reference"]["reason"]
    dry = keyframe["i2i_dry_run"]
    assert dry["executed"] is False and dry["ready"] is False   # 本机无 ComfyUI
    assert dry["blockers"]

    report = result["report"]
    assert report["img2img_dry_run_shots"] == 1
    assert report["img2img_dry_run_ready"] == 0
    assert report["img2img_shots"] == 0
    assert report["reference_applied_shots"] == 0
    assert report["i2i_preflight"]["workflow_exists"] is False


# ---------------------------------------------------------------- 独立接口


def test_i2i_dry_run_endpoint_classifies_each_shot():
    project = _project()
    board = _board(project["id"], 5)
    shots = board["payload"]["episodes"][0]["shots"]
    asset = _asset(project["id"], _cover())
    client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": project["id"], "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": shots[0]["id"], "role": "角色"})

    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", Path(_empty_wf_dir())), \
            unittest.mock.patch.object(quick_test, "comfy_get",
                                       side_effect=RuntimeError("connect refused")):
        r = client.post("/api/v1/trial-productions/i2i/dry-run", json={
            "project_id": project["id"],
            "shots": [{"shot_uid": shots[0]["id"], "shot_code": "E1-S001",
                       "image_prompt": shots[0]["prompt"]},
                      {"shot_uid": shots[1]["id"], "shot_code": "E1-S002",
                       "image_prompt": shots[1]["prompt"]}],
        })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["executed"] is False
    assert data["object_info_available"] is False
    assert data["object_info_error"]
    assert data["shot_count"] == 2
    assert data["ready_count"] == 0
    bound, unbound = data["shots"]
    assert bound["bound_count"] == 1
    assert bound["reference"]["exists"] is True
    assert any("工作流不存在" in b for b in bound["blockers"])
    assert unbound["bound_count"] == 0
    assert any("没有可用的资产参考图" in b for b in unbound["blockers"])
    assert Path(data["report_path"]).is_file()


def test_i2i_dry_run_endpoint_rejects_empty_payload():
    r = client.post("/api/v1/trial-productions/i2i/dry-run", json={"project_id": "p"})
    assert r.status_code == 400


def test_dry_run_converts_real_ui_workflow_with_object_info():
    """装了 ComfyUI 后走的就是这条路：UI 工作流 + object_info → API 工作流 → 注入。"""
    ui = {"nodes": [
        {"id": 1, "type": "LoadImage", "mode": 0,
         "inputs": [{"name": "image", "link": None}], "widgets_values": ["old.png", "image"]},
        {"id": 2, "type": "CLIPTextEncode", "mode": 0,
         "inputs": [{"name": "text", "link": None}], "widgets_values": ["old positive"]},
        {"id": 3, "type": "CLIPTextEncode", "mode": 0,
         "inputs": [{"name": "text", "link": None}], "widgets_values": ["old negative"]},
        {"id": 4, "type": "VAEEncode", "mode": 0,
         "inputs": [{"name": "pixels", "link": 20}], "widgets_values": []},
        {"id": 5, "type": "KSamplerAdvanced", "mode": 0,
         "inputs": [{"name": "positive", "link": 21}, {"name": "negative", "link": 22},
                    {"name": "latent_image", "link": 23}],
         "widgets_values": [1, 20, 8, "euler", "normal", 1.0]},
    ], "links": [[20, 1, 0, 4, 0, "IMAGE"], [21, 2, 0, 5, 0, "CONDITIONING"],
                 [22, 3, 0, 5, 1, "CONDITIONING"], [23, 4, 0, 5, 2, "LATENT"]]}
    object_info = {
        "LoadImage": {"input": {"required": {"image": ["STRING"]}, "optional": {}}},
        "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}, "optional": {}}},
        "VAEEncode": {"input": {"required": {"pixels": ["IMAGE"]}, "optional": {}}},
        "KSamplerAdvanced": {"input": {"required": {
            "positive": ["CONDITIONING"], "negative": ["CONDITIONING"],
            "latent_image": ["LATENT"], "seed": ["INT"], "steps": ["INT"],
            "cfg": ["FLOAT"], "sampler_name": ["STRING"],
            "scheduler": ["STRING"], "denoise": ["FLOAT"]}, "optional": {}}},
    }
    folder = _wf_dir(ui)
    run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._i2i_dry_run(_png_file(run_dir), "药鼎前的温以宁", "bad", run_dir,
                                 "SHOT05", object_info=object_info)
    assert record["ready"] is True, record["blockers"]
    assert record["static"]["format"] == "ui"
    wf = json.loads(Path(record["api_saved"]).read_text(encoding="utf-8"))
    assert wf["1"]["inputs"]["image"] == "SHOT05-reference-0.png"
    assert wf["5"]["inputs"]["denoise"] == 0.65
    assert wf["2"]["inputs"]["text"] == "药鼎前的温以宁"    # 提示词也真实注入
    assert wf["3"]["inputs"]["text"] == "bad"
