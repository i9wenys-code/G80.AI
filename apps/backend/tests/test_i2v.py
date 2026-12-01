"""第六十阶段回归测试：图生视频（i2v）链路。

覆盖：
- 静态检查能识别「有 LoadImage + 有视频输出」才算能接首帧。
- 没有工作流 / 没有首帧时如实列缺口，不假装 ready。
- 有 API 工作流 + object_info 时空跑会真实注入首帧并落盘。
- 真跑 i2v 时上传的是本镜关键帧，source 必须是 wan_i2v。
- video_policy=i2v 但缺工作流时直接失败，不静默退回 FFmpeg 运镜。
- auto 没有可用工作流时如实标 ken_burns，并在报告里分开记账。
"""
import json
import os
import tempfile
import unittest.mock
import uuid
from contextlib import ExitStack
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-stage60-test-")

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

VIDEO_API_WF = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
    "4": {"class_type": "KSampler", "inputs": {
        "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["1", 0], "seed": 1}},
    "5": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0]}},
}

VIDEO_UI_WF = {"nodes": [
    {"id": 1, "type": "LoadImage", "mode": 0,
     "inputs": [{"name": "image", "link": None}], "widgets_values": ["old.png", "image"]},
    {"id": 2, "type": "CLIPTextEncode", "mode": 0,
     "inputs": [{"name": "text", "link": None}], "widgets_values": ["old positive"]},
    {"id": 3, "type": "CLIPTextEncode", "mode": 0,
     "inputs": [{"name": "text", "link": None}], "widgets_values": ["old negative"]},
    {"id": 4, "type": "KSampler", "mode": 0,
     "inputs": [{"name": "positive", "link": 21}, {"name": "negative", "link": 22},
                {"name": "latent_image", "link": 20}],
     "widgets_values": [1, 20, 8, "euler", "normal", 1.0]},
    {"id": 5, "type": "SaveVideo", "mode": 0,
     "inputs": [{"name": "video", "link": 23}], "widgets_values": ["video/80era", "auto", "auto"]},
], "links": [[20, 1, 0, 4, 0, "LATENT"], [21, 2, 0, 4, 1, "CONDITIONING"],
             [22, 3, 0, 4, 2, "CONDITIONING"], [23, 4, 0, 5, 0, "VIDEO"]]}

VIDEO_OBJECT_INFO = {
    "LoadImage": {"input": {"required": {"image": [["a.png"], {"image_upload": True}]},
                            "optional": {}}},
    "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}, "optional": {}}},
    "SaveVideo": {"input": {"required": {
        "video": ["VIDEO"], "filename_prefix": ["STRING"], "format": ["STRING"],
        "codec": ["STRING"]}, "optional": {}}},
    "KSampler": {"input": {"required": {
        "positive": ["CONDITIONING"], "negative": ["CONDITIONING"],
        "latent_image": ["LATENT"], "seed": ["INT"], "steps": ["INT"], "cfg": ["FLOAT"],
        "sampler_name": ["STRING"], "scheduler": ["STRING"], "denoise": ["FLOAT"]},
        "optional": {}}},
}


def _png_file(folder: Path, name="frame.png") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(PNG)
    return path


def _wf_dir(workflow: dict | None = VIDEO_API_WF, name="Wan2.2图生视频.json") -> Path:
    folder = Path(tempfile.mkdtemp(prefix="wf-video-"))
    if workflow is not None:
        (folder / name).write_text(json.dumps(workflow, ensure_ascii=False), encoding="utf-8")
    return folder


# ---------------------------------------------------------------- 静态检查


def test_static_preview_detects_i2v_capability():
    folder = _wf_dir(VIDEO_API_WF)
    preview = tp._video_static_preview(folder / "Wan2.2图生视频.json")
    assert preview["i2v_capable"] is True
    assert preview["load_image_nodes"][0]["id"] == "1"
    assert preview["video_output_nodes"][0]["class_type"] == "SaveVideo"


def test_static_preview_without_load_image_is_not_i2v():
    workflow = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}},
                "2": {"class_type": "CreateVideo", "inputs": {"images": ["1", 0]}}}
    folder = _wf_dir(workflow)
    preview = tp._video_static_preview(folder / "Wan2.2图生视频.json")
    assert preview["i2v_capable"] is False
    assert preview["load_image_nodes"] == []


# ---------------------------------------------------------------- 空跑


def test_video_dry_run_without_workflow_reports_gap():
    folder = _wf_dir(None)
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._video_dry_run(_png_file(run_dir), "她在药鼎前回头", "bad", run_dir, "SHOT01")
    assert record["executed"] is False
    assert record["ready"] is False
    assert record["workflow_exists"] is False
    assert any("图生视频工作流不存在" in b for b in record["blockers"])
    assert (run_dir / "SHOT01-i2v-dry-run.json").is_file()


def test_video_dry_run_injects_first_frame():
    folder = _wf_dir(VIDEO_API_WF)
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._video_dry_run(_png_file(run_dir), "她在药鼎前回头", "bad", run_dir,
                                   "SHOT02", object_info={"anything": {}},
                                   width=768, height=1280)
    assert record["ready"] is True, record["blockers"]
    assert record["first_frame"]["format"] == "png"
    assert record["first_frame"]["width"] == 1
    # 上传名必须可追溯，不能是 node-12-images-0.png 这种通用名
    expected = "SHOT02-i2v-first-frame.png"
    assert record["planned_upload_name"] == expected
    assert record["injected"]["image"] == expected
    wf = json.loads(Path(record["api_saved"]).read_text(encoding="utf-8"))
    assert wf["1"]["inputs"]["image"] == expected        # 关键帧确实写进 LoadImage
    assert wf["2"]["inputs"]["text"] == "她在药鼎前回头"  # 提示词同时注入


def test_video_dry_run_reports_missing_first_frame():
    folder = _wf_dir(VIDEO_API_WF)
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._video_dry_run(run_dir / "nope.png", "p", "n", run_dir, "SHOT03",
                                   object_info={"anything": {}})
    assert record["first_frame"]["exists"] is False
    assert record["ready"] is False
    assert any("首帧关键帧不存在" in b for b in record["blockers"])


def test_video_dry_run_reports_prompt_not_injected():
    """视频工作流没有 KSampler 链时，提示词写不进去，空跑必须如实报出来。"""
    workflow = {"1": {"class_type": "LoadImage", "inputs": {"image": "x.png"}},
                "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}},
                "3": {"class_type": "SaveVideo", "inputs": {"video": ["2", 0]}}}
    folder = _wf_dir(workflow)
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._video_dry_run(_png_file(run_dir), "她在药鼎前回头", "bad", run_dir,
                                   "SHOT05", object_info={"anything": {}})
    assert record["ready"] is False
    assert any("提示词" in b for b in record["blockers"])


def test_video_dry_run_without_object_info_is_not_ready():
    folder = _wf_dir(VIDEO_API_WF)
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-dry-"))
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        record = tp._video_dry_run(_png_file(run_dir), "p", "n", run_dir, "SHOT04")
    assert record["workflow_exists"] is True
    assert record["object_info_available"] is False
    assert record["ready"] is False
    assert record["api_saved"] is None
    assert any("ComfyUI 未在线" in b for b in record["blockers"])


# ---------------------------------------------------------------- 真跑分支（mock ComfyUI）


def _shot(shot_id="SHOT02") -> dict:
    return {"id": shot_id, "image_prompt": "她在药鼎前回头", "motion_prompt": "",
            "voice_text": "", "motion": "zoom_in", "duration_sec": 5, "bindings": {}}


def _record() -> dict:
    return {"id": "trial-test", "width": 768, "height": 1280, "fps": 24,
            "spec": {"source_mode": "ai", "with_voice": False, "with_subtitles": False,
                     "reference_policy": "auto", "video_policy": "i2v",
                     "base_workflow": json.dumps(VIDEO_API_WF),
                     "total_duration_sec": 5},
            "shots": []}


def test_i2v_uploads_keyframe_and_marks_source():
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-run-"))
    video_wf = _wf_dir(VIDEO_UI_WF) / "Wan2.2图生视频.json"
    uploaded: list[str] = []

    def fake_run(wf, run_id, timeout_seconds=0, output_root=None):
        if run_id.endswith("-i2v"):
            return {"files": [{"kind": "videos", "path": str(run_dir / "clip.mp4")}]}
        return {"files": [{"kind": "images", "path": str(run_dir / "key.png")}]}

    record = _record()
    shot = _shot()
    record["shots"] = [shot]
    ctx = {"run_dir": run_dir, "object_info": VIDEO_OBJECT_INFO, "wan_path": video_wf,
           "video_path": video_wf, "video_policy": "i2v", "i2v_capable": True,
           "piper_ready": False, "piper_model": "", "i2i_path": None,
           "i2i_workflow_name": "x", "reference_policy": "auto"}
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(quick_test, "comfy_run", side_effect=fake_run))
        stack.enter_context(unittest.mock.patch.object(
            tp, "_comfy_upload_image",
            side_effect=lambda p, name=None: (uploaded.append(str(p)),
                                              name or "frame-uploaded.png")[1]))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:8]))
        tp._produce_shot(record, shot, 2, ctx)

    assert uploaded == [str(run_dir / "key.png")], "必须上传本镜关键帧，而不是别的图"
    assert shot["generated"]["video"]["source"] == "wan_i2v"
    # 上传名要能追溯是哪一镜的首帧，不能是 node-12-images-0.png 这种通用名
    assert shot["generated"]["video"]["first_frame"].endswith("-first-frame.png")
    assert "SHOT02" in shot["generated"]["video"]["first_frame"]
    assert shot["video_media_id"]


def test_i2v_policy_without_workflow_fails_instead_of_ken_burns():
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-run-"))
    record = _record()
    shot = _shot()
    record["shots"] = [shot]
    ctx = {"run_dir": run_dir, "object_info": {}, "wan_path": None,
           "video_path": None, "video_policy": "i2v", "i2v_capable": False,
           "piper_ready": False, "piper_model": "", "i2i_path": None,
           "i2i_workflow_name": "x", "reference_policy": "auto"}
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "comfy_run",
            side_effect=lambda *a, **k: {"files": [{"kind": "images", "path": str(run_dir / "key.png")}]}))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:8]))
        stack.enter_context(unittest.mock.patch.object(
            tp, "_synthetic_keyframe", side_effect=lambda t, i, w, h: _png_file(run_dir, t.name)))
        try:
            tp._produce_shot(record, shot, 2, ctx)
        except RuntimeError as exc:
            assert "video_policy=i2v" in str(exc)
        else:
            raise AssertionError("i2v 缺工作流时必须失败，不能静默退回运镜")
    assert "video" not in shot["generated"], "i2v 缺工作流时不能产出任何视频（包括运镜）"


# ---------------------------------------------------------------- 试生产整批


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "图生视频" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _board(project_id: str, count: int = 5) -> dict:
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


def test_auto_without_video_workflow_is_honest_ken_burns():
    project = _project()
    board = _board(project["id"])
    with unittest.mock.patch.object(tp, "VIDEO_WORKFLOW", "不存在的视频工作流.json"):
        trial = client.post("/api/v1/trial-productions/from-storyboard", json={
            "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
            "with_voice": False, "video_policy": "auto"}).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])

    result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    report = result["report"]
    assert report["video_sources"] == ["ken_burns"] * 5
    assert report["i2v_shots"] == 0
    assert report["video_policy"] == "auto"
    assert report["video_preflight"]["workflow_exists"] is False
    assert all(r["source"] == "ken_burns" for r in report["video_details"])
    assert "没有可用的图生视频" in result["shots"][0]["generated"]["video"]["reason"]


def test_video_dry_run_policy_records_evidence_and_keeps_film_real():
    project = _project()
    board = _board(project["id"])
    with unittest.mock.patch.object(tp, "VIDEO_WORKFLOW", "不存在的视频工作流.json"):
        trial = client.post("/api/v1/trial-productions/from-storyboard", json={
            "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
            "with_voice": False, "video_policy": "dry_run"}).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])

    result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    first = result["shots"][0]
    assert first["generated"]["video"]["source"] == "ken_burns"
    assert "dry_run" in first["generated"]["video"]["reason"]
    dry = first["generated"]["video"]["i2v_dry_run"]
    assert dry["executed"] is False and dry["ready"] is False
    assert dry["blockers"]
    report = result["report"]
    assert report["i2v_dry_run_shots"] == 5
    assert report["i2v_dry_run_ready"] == 0
    assert report["i2v_shots"] == 0


def test_i2v_dry_run_endpoint_uses_generated_keyframes():
    project = _project()
    board = _board(project["id"])
    with unittest.mock.patch.object(tp, "VIDEO_WORKFLOW", "不存在的视频工作流.json"):
        trial = client.post("/api/v1/trial-productions/from-storyboard", json={
            "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
            "with_voice": False}).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])

    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", Path(_empty_wf_dir())), \
            unittest.mock.patch.object(quick_test, "comfy_get",
                                       side_effect=RuntimeError("connect refused")):
        r = client.post("/api/v1/trial-productions/i2v/dry-run", json={"trial_id": trial["id"]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["executed"] is False
    assert data["object_info_available"] is False
    assert data["shot_count"] == 5
    assert data["ready_count"] == 0
    assert all(s["keyframe_source"] == "synthetic" for s in data["shots"])
    assert all(any("图生视频工作流不存在" in b for b in s["blockers"]) for s in data["shots"])
    assert Path(data["report_path"]).is_file()


def test_i2v_dry_run_endpoint_rejects_unknown_shot():
    project = _project()
    board = _board(project["id"])
    trial = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
        "with_voice": False}).json()
    r = client.post("/api/v1/trial-productions/i2v/dry-run",
                    json={"trial_id": trial["id"], "shot_ids": ["NOPE"]})
    assert r.status_code == 400


def test_video_frame_count_aligns_to_wan_length():
    """秒数→帧数必须落在 4n+1，否则 Wan latent 直接报错。"""
    assert tp._video_frame_count(5) == 81       # 5s * 16fps = 80 → 81
    assert tp._video_frame_count(3) == 49
    assert tp._video_frame_count(2) == 33
    for sec in (2, 3, 4, 5, 6, 7.5):
        frames = tp._video_frame_count(sec)
        assert (frames - 1) % 4 == 0


def test_video_dims_snap_to_32():
    """Wan 的 latent 宽高必须能被 32 整除，768/1280 不能被悄悄改成 767。"""
    assert tp._snap(768, 32, 256) == 768
    assert tp._snap(1280, 32, 256) == 1280
    assert tp._snap(767, 32, 256) == 768
    assert tp._snap(100, 32, 256) == 256


def test_inject_prompt_writes_wan_latent_size_and_length():
    """视频工作流的尺寸在 Wan22ImageToVideoLatent 上，不能被漏掉。"""
    from app import full_episode
    wf = {"8": {"class_type": "Wan22ImageToVideoLatent", "inputs": {
        "vae": ["6", 0], "width": 1280, "height": 704, "length": 49,
        "batch_size": 1, "start_image": ["7", 0]}},
        "9": {"class_type": "KSampler", "inputs": {
            "positive": ["4", 0], "negative": ["5", 0], "seed": 1, "denoise": 1.0}}}
    out = full_episode._inject_prompt(wf, "p", "n", 480, 832, 9, "run", length=81)
    inputs = out["8"]["inputs"]
    assert (inputs["width"], inputs["height"], inputs["length"]) == (480, 832, 81)
    assert out["9"]["inputs"]["seed"] == 9


def test_inject_prompt_walks_guider_chain():
    """SamplerCustomAdvanced 的正向挂在 guider 上，不在采样器自己身上。

    只认 KSampler 会让 FLUX 这类工作流在定妆图里报「找不到可写提示词的节点」。
    """
    wf = {
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old", "clip": ["5", 0]}},
        "7": {"class_type": "BasicGuider", "inputs": {"model": ["1", 0], "conditioning": ["6", 0]}},
        "8": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["11", 0], "guider": ["7", 0]}},
        "11": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
    }
    out = full_episode._inject_prompt(wf, "正向PROMPT", "负向NEG", 512, 512, 999, "run")
    assert out["6"]["inputs"]["text"] == "正向PROMPT"
    assert out["11"]["inputs"]["noise_seed"] == 999


def test_inject_prompt_writes_direct_prompt_node():
    """MiniMax H3 把整段提示词放在 MiniMaxH3ImageToVideo.prompt 上，没有 KSampler。"""
    wf = {"6": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
        "width": 512, "height": 896, "prompt": "旧提示词"}}}
    out = full_episode._inject_prompt(wf, "新提示词ABC", "", 512, 896, 1, "run")
    assert out["6"]["inputs"]["prompt"] == "新提示词ABC"


def test_inject_prompt_negative_never_overwrites_positive():
    """正负向接在同一个文本节点的退化工作流：保留正向，负面词不写进去。

    先写负向会把正向顶掉，出图等于「只按负面词画」，比直接报错更难查。
    """
    wf = {
        "4": {"class_type": "CLIPTextEncodeSDXL", "inputs": {"text_g": "g", "text_l": "l"}},
        "9": {"class_type": "KSampler", "inputs": {"positive": ["4", 0], "negative": ["4", 0], "seed": 1}},
    }
    out = full_episode._inject_prompt(wf, "正向PROMPT", "负向NEG", 512, 512, 1, "run")
    assert out["4"]["inputs"] == {"text_g": "正向PROMPT", "text_l": "正向PROMPT"}


def test_prompt_entry_points_lists_real_text_nodes():
    """报错要能指名：文本节点存在但没接采样器时，把它列出来。"""
    wf = {
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "孤立"}},
        "8": {"class_type": "ConditioningZeroOut", "inputs": {}},
        "9": {"class_type": "KSampler", "inputs": {"positive": ["8", 0], "negative": ["8", 0]}},
    }
    assert full_episode.prompt_entry_points(wf) == ["CLIPTextEncode#4.text"]
    out = full_episode._inject_prompt(wf, "正向PROMPT", "", 512, 512, 1, "run")
    assert out["4"]["inputs"]["text"] == "孤立"  # 没连上就不瞎写



def test_dry_run_endpoints_allow_slow_object_info():
    """本机 /object_info 约 9MB、5.8~9s；8s 超时会让「真机能跑但预演报缺口」。"""
    seen = []

    def fake_get(path, timeout=None):
        seen.append((path, timeout))
        return {"Dummy": {}}

    project = _project()
    board = _board(project["id"])
    trial = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
        "with_voice": False}).json()
    with unittest.mock.patch.object(quick_test, "comfy_get", side_effect=fake_get), \
            unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", Path(_empty_wf_dir())):
        client.post("/api/v1/trial-productions/i2v/dry-run", json={"trial_id": trial["id"]})
    assert seen and seen[0][0] == "/object_info"
    assert seen[0][1] >= 30, f"预演探测超时太短，会误报缺口：{seen[0][1]}"


def _t2v_wf_dir() -> Path:
    """无 LoadImage 的文生视频工作流，隔离到临时目录，不依赖本机装了什么。"""
    folder = Path(tempfile.mkdtemp(prefix="80era-t2v-"))
    wf = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
        "3": {"class_type": "KSampler", "inputs": {
            "positive": ["1", 0], "negative": ["2", 0], "latent_image": ["4", 0], "seed": 1}},
        "4": {"class_type": "Wan22ImageToVideoLatent", "inputs": {
            "vae": ["5", 0], "width": 768, "height": 1280, "length": 49, "batch_size": 1}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": "wan2.2_vae.safetensors"}},
        "6": {"class_type": "SaveVideo", "inputs": {"video": ["3", 0]}},
    }
    (folder / "t2v.json").write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    return folder


def _t2v_ctx(run_dir: Path, t2v_path: Path | None, policy: str, i2v_path=None) -> dict:
    return {"run_dir": run_dir, "object_info": VIDEO_OBJECT_INFO,
            "wan_path": i2v_path, "video_path": i2v_path, "video_policy": policy,
            "i2v_capable": bool(i2v_path), "t2v_path": t2v_path,
            "t2v_capable": bool(t2v_path), "piper_ready": False, "piper_model": "",
            "i2i_path": None, "i2i_workflow_name": "x", "reference_policy": "auto"}


def test_t2v_policy_uses_separate_workflow_without_first_frame():
    """t2v 必须走无 LoadImage 的独立工作流，且不能上传/注入关键帧。"""
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-t2v-"))
    t2v_wf = _t2v_wf_dir() / "t2v.json"
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    record["spec"]["video_policy"] = "t2v"
    calls = []

    def fake_run(path, oi, prompt, negative, run_id, root, width, height,
                 first_frame=None, duration_sec=5.0):
        calls.append({"path": str(path), "first_frame": first_frame, "run_id": run_id})
        p = root / (run_id + ".mp4")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"mock-video")
        return {"path": p, "mode": "t2v", "first_frame": None, "frames": 49}

    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(tp, "_run_video_workflow",
                                                       side_effect=fake_run))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:10]))
        tp._produce_shot(record, shot, 2, _t2v_ctx(run_dir, t2v_wf, "t2v"))

    assert len(calls) == 1
    assert calls[0]["path"] == str(t2v_wf)
    assert calls[0]["first_frame"] is None, "t2v 不能上传任何首帧"
    assert calls[0]["run_id"].endswith("-t2v")
    assert shot["generated"]["video"]["source"] == "wan_ltx"
    assert "不使用本镜关键帧" in shot["generated"]["video"]["reason"]


def test_auto_falls_back_to_t2v_not_ken_burns():
    """auto 在图生视频不可用时，若有文生视频工作流就必须真的退回 t2v。"""
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-auto-"))
    t2v_wf = _t2v_wf_dir() / "t2v.json"
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    record["spec"]["video_policy"] = "auto"
    calls = []

    def fake_run(path, oi, prompt, negative, run_id, root, width, height,
                 first_frame=None, duration_sec=5.0):
        calls.append({"path": str(path), "first_frame": first_frame})
        p = root / (run_id + ".mp4")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"mock-video")
        return {"path": p, "mode": "t2v", "first_frame": None, "frames": 49}

    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(tp, "_run_video_workflow",
                                                       side_effect=fake_run))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:10]))
        tp._produce_shot(record, shot, 2, _t2v_ctx(run_dir, t2v_wf, "auto"))

    assert len(calls) == 1
    assert calls[0]["path"] == str(t2v_wf)
    assert calls[0]["first_frame"] is None
    assert shot["generated"]["video"]["source"] == "wan_ltx"


def test_auto_without_any_video_workflow_falls_back_to_ken_burns():
    """auto 两张视频工作流都没有时，才退回 FFmpeg 运镜。"""
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-none-"))
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            full_episode, "_render_shot",
            side_effect=lambda i, t, w, h, f, d, m: (Path(t).parent.mkdir(parents=True, exist_ok=True),
                                                    Path(t).write_bytes(b"kb"), Path(t))[2]))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-kb"))
        tp._produce_shot(record, shot, 2, _t2v_ctx(run_dir, None, "auto"))
    assert shot["generated"]["video"]["source"] == "ken_burns"


def test_t2v_workflow_with_load_image_is_rejected():
    """带 LoadImage 的文生视频工作流不算 t2v——那是拿固定图冒充文生视频。"""
    folder = Path(tempfile.mkdtemp(prefix="80era-badt2v-"))
    (folder / "t2v.json").write_text(json.dumps(VIDEO_API_WF, ensure_ascii=False), encoding="utf-8")
    with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", folder):
        path = tp._video_workflow("t2v.json")
    static = tp._video_static_preview(path)
    capable = bool(static.get("video_output_nodes") and not static.get("load_image_nodes"))
    assert capable is False


def test_t2v_without_workflow_fails_loudly():
    """t2v 缺工作流时必须失败，不能静默退回运镜或图生视频。"""
    run_dir = Path(tempfile.mkdtemp(prefix="i2v-nowf-"))
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    with unittest.mock.patch.object(tp, "_produce_shot", wraps=tp._produce_shot):
        try:
            tp._produce_shot(record, shot, 2, _t2v_ctx(run_dir, None, "t2v"))
        except RuntimeError as exc:
            assert "文生视频" in str(exc)
            assert "t2v" in str(exc)
        else:
            raise AssertionError("t2v 缺工作流必须抛错，不能静默降级")


# ---------------------------------------------------------------- MiniMax H3 文生视频

H3_T2V_API = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "h3.safetensors"}},
    "6": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
        "prompt": "old prompt", "width": 512, "height": 896, "length": 124}},
    "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
    "14": {"class_type": "CreateVideo", "inputs": {"fps": 24}},
    "15": {"class_type": "SaveVideo", "inputs": {"video": ["14", 0]}},
}


def test_h3_frame_count_aligns_to_17k_plus_5():
    """H3 帧数必须是 17k+5，不是 Wan 的 4n+1。"""
    assert tp._h3_frame_count(5.0) == 124       # 17*7+5
    for seconds in (2.5, 3.0, 8.0):
        frames = tp._h3_frame_count(seconds)
        assert (frames - 5) % 17 == 0
        assert frames >= 22


def test_h3_injects_prompt_to_minimax_node_without_first_frame():
    """H3 提示词直写 MiniMaxH3ImageToVideo.prompt；工作流含 LoadImage 必须拒绝。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3-inject-"))
    calls = {}

    def fake_comfy_run(wf, run_id, **kwargs):
        calls["wf"] = wf
        calls["run_id"] = run_id
        out = run_dir / (run_id + ".mp4")
        out.write_bytes(b"h3-video")
        return {"files": [{"kind": "videos", "path": out}]}

    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=lambda p: {}))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["convert_ui_to_api"]),
            "convert_ui_to_api", side_effect=lambda ui, oi: json.loads(json.dumps(H3_T2V_API))))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["validate_api_workflow"]),
            "validate_api_workflow", side_effect=lambda wf: []))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "comfy_run", side_effect=fake_comfy_run))
        result = tp._run_h3_t2v_workflow(
            Path("x.json"), {}, "古装女医师缓缓回头，电影感", "trial-x-SHOT01-h3_t2v",
            run_dir, 768, 1280, duration_sec=5.0)

    wf = calls["wf"]
    assert wf["6"]["inputs"]["prompt"] == "古装女医师缓缓回头，电影感"
    assert wf["6"]["inputs"]["length"] == 124
    assert wf["6"]["inputs"]["width"] % 16 == 0 and wf["6"]["inputs"]["height"] % 16 == 0
    assert not any(n.get("class_type") == "LoadImage" for n in wf.values())
    assert result["engine"] == "h3" and result["mode"] == "t2v"
    assert result["first_frame"] is None


def test_h3_rejects_workflow_with_load_image():
    """H3 文生视频工作流若含 LoadImage，必须拒绝提交，防止拿固定图冒充。"""
    bad = json.loads(json.dumps(H3_T2V_API))
    bad["99"] = {"class_type": "LoadImage", "inputs": {"image": "start.png"}}
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=lambda p: {}))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["convert_ui_to_api"]),
            "convert_ui_to_api", side_effect=lambda ui, oi: bad))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["validate_api_workflow"]),
            "validate_api_workflow", side_effect=lambda wf: []))
        try:
            tp._run_h3_t2v_workflow(Path("x.json"), {}, "提示词足够长", "rid",
                                    Path("."), 512, 896)
        except RuntimeError as exc:
            assert "LoadImage" in str(exc)
        else:
            raise AssertionError("含 LoadImage 的 H3 工作流必须被拒绝")


def test_h3_t2v_branch_uses_independent_function_and_marks_source():
    """video_policy=h3_t2v 必须走独立执行函数，不上传首帧，source=h3_t2v。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3-branch-"))
    h3_wf = _wf_dir(H3_T2V_API, "MiniMaxH3文生视频.json") / "MiniMaxH3文生视频.json"
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    calls = []

    def fake_h3(path, oi, prompt, run_id, root, width, height, duration_sec=5.0):
        calls.append({"path": str(path), "run_id": run_id, "duration": duration_sec})
        out = root / (run_id + ".mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"h3")
        return {"path": out, "mode": "t2v", "first_frame": None, "frames": 124,
                "engine": "h3", "width": 512, "height": 896, "fps": 24}

    ctx = _t2v_ctx(run_dir, None, "h3_t2v")
    ctx["h3_t2v_path"] = h3_wf
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(tp, "_run_h3_t2v_workflow",
                                                       side_effect=fake_h3))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:10]))
        tp._produce_shot(record, shot, 2, ctx)

    assert len(calls) == 1 and calls[0]["path"] == str(h3_wf)
    assert calls[0]["run_id"].endswith("-h3_t2v")
    assert shot["generated"]["video"]["source"] == "h3_t2v"
    assert shot["generated"]["video"]["first_frame"] is None
    assert "H3" in shot["generated"]["video"]["reason"]


def test_h3_t2v_without_workflow_fails_loudly():
    """video_policy=h3_t2v 缺工作流时必须失败，不能静默退回运镜。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3-nowf-"))
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    ctx = _t2v_ctx(run_dir, None, "h3_t2v")
    ctx["h3_t2v_path"] = None
    try:
        tp._produce_shot(record, shot, 2, ctx)
    except RuntimeError as exc:
        assert "h3_t2v" in str(exc) and "工作流" in str(exc)
    else:
        raise AssertionError("h3_t2v 缺工作流必须抛错，不能静默降级")


# ---------------------------------------------------------------- MiniMax H3 图生视频

H3_I2V_API = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "h3.safetensors"}},
    "6": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
        "prompt": "old prompt", "width": 512, "height": 896, "length": 124}},
    "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
    "14": {"class_type": "CreateVideo", "inputs": {"fps": 24}},
    "15": {"class_type": "SaveVideo", "inputs": {"video": ["14", 0]}},
    "16": {"class_type": "LoadImage", "inputs": {"image": "start.png"}},
}


def test_h3_i2v_uploads_first_frame_and_connects_to_minimax_node():
    """H3 图生视频必须真上传首帧、接进 first_frame、提示词直写 H3 节点。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3i2v-inject-"))
    first = run_dir / "keyframe.png"
    first.write_bytes(b"png")
    calls = {}

    def fake_upload(path, name=None):
        calls["upload"] = (str(path), name)
        return "trial-x-SHOT01-h3_i2v-first-frame.png"

    def fake_run(wf, run_id, **kwargs):
        calls["wf"] = wf
        out = run_dir / (run_id + ".mp4")
        out.write_bytes(b"h3-video")
        return {"files": [{"kind": "videos", "path": out}]}

    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=lambda p: {}))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["convert_ui_to_api"]),
            "convert_ui_to_api", side_effect=lambda ui, oi: json.loads(json.dumps(H3_I2V_API))))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["validate_api_workflow"]),
            "validate_api_workflow", side_effect=lambda wf: []))
        stack.enter_context(unittest.mock.patch.object(tp, "_comfy_upload_image",
                                                       side_effect=fake_upload))
        stack.enter_context(unittest.mock.patch.object(quick_test, "comfy_run",
                                                       side_effect=fake_run))
        result = tp._run_h3_i2v_workflow(
            Path("x.json"), {}, "古装女医师缓缓回头看镜头", "trial-x-SHOT01-h3_i2v",
            run_dir, 768, 1280, first, duration_sec=5.0)

    wf = calls["wf"]
    assert calls["upload"][1].endswith("-first-frame.png")
    assert wf["16"]["inputs"]["image"] == "trial-x-SHOT01-h3_i2v-first-frame.png"
    assert wf["6"]["inputs"]["first_frame"] == ["16", 0]
    assert wf["6"]["inputs"]["prompt"] == "古装女医师缓缓回头看镜头"
    assert wf["6"]["inputs"]["length"] == 124
    assert wf["6"]["inputs"]["width"] % 16 == 0 and wf["6"]["inputs"]["height"] % 16 == 0
    assert result["mode"] == "i2v" and result["engine"] == "h3"
    assert result["first_frame"] == "trial-x-SHOT01-h3_i2v-first-frame.png"


def test_h3_i2v_rejects_workflow_without_load_image():
    """H3 图生视频缺 LoadImage 首帧入口必须拒绝，防止退化成无首帧。"""
    bad = json.loads(json.dumps(H3_I2V_API))
    del bad["16"]
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=lambda p: {}))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["convert_ui_to_api"]),
            "convert_ui_to_api", side_effect=lambda ui, oi: bad))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["validate_api_workflow"]),
            "validate_api_workflow", side_effect=lambda wf: []))
        try:
            tp._run_h3_i2v_workflow(Path("x.json"), {}, "提示词足够长", "rid",
                                    Path("."), 512, 896, Path("k.png"))
        except RuntimeError as exc:
            assert "LoadImage" in str(exc)
        else:
            raise AssertionError("缺 LoadImage 的 H3 图生视频工作流必须被拒绝")


def test_h3_i2v_branch_uses_independent_function_and_marks_source():
    """video_policy=h3_i2v 必须走独立函数，上传关键帧首帧，source=h3_i2v。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3i2v-branch-"))
    h3_wf = _wf_dir(H3_I2V_API, "MiniMaxH3图生视频.json") / "MiniMaxH3图生视频.json"
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    calls = []

    def fake_h3(path, oi, prompt, run_id, root, width, height, first_frame, duration_sec=5.0):
        calls.append({"path": str(path), "run_id": run_id, "first": str(first_frame),
                      "duration": duration_sec})
        out = root / (run_id + ".mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"h3")
        return {"path": out, "mode": "i2v", "first_frame": "uploaded-first.png",
                "frames": 124, "engine": "h3", "width": 512, "height": 896, "fps": 24}

    ctx = _t2v_ctx(run_dir, None, "h3_i2v")
    ctx["h3_i2v_path"] = h3_wf
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(tp, "_run_h3_i2v_workflow",
                                                       side_effect=fake_h3))
        stack.enter_context(unittest.mock.patch.object(
            quick_test, "register_media", side_effect=lambda p, u, f=None: "mock-" + Path(p).stem[:10]))
        tp._produce_shot(record, shot, 2, ctx)

    assert len(calls) == 1 and calls[0]["path"] == str(h3_wf)
    assert calls[0]["run_id"].endswith("-h3_i2v")
    assert calls[0]["first"] == str(Path(shot["generated"]["keyframe"]["path"]))
    assert shot["generated"]["video"]["source"] == "h3_i2v"
    assert shot["generated"]["video"]["first_frame"] == "uploaded-first.png"
    assert "H3" in shot["generated"]["video"]["reason"]


def test_h3_i2v_without_workflow_fails_loudly():
    """video_policy=h3_i2v 缺工作流时必须失败，不能静默退回运镜。"""
    run_dir = Path(tempfile.mkdtemp(prefix="h3i2v-nowf-"))
    record = _record()
    record["spec"]["source_mode"] = "synthetic"
    shot = _shot()
    record["shots"] = [shot]
    ctx = _t2v_ctx(run_dir, None, "h3_i2v")
    ctx["h3_i2v_path"] = None
    try:
        tp._produce_shot(record, shot, 2, ctx)
    except RuntimeError as exc:
        assert "h3_i2v" in str(exc) and "工作流" in str(exc)
    else:
        raise AssertionError("h3_i2v 缺工作流必须抛错，不能静默降级")


# --- 工作流格式：模型中心绑定落盘的是 API 格式，执行路径必须两种都吃 -----------------

def test_load_video_workflow_accepts_api_format_without_ui_conversion():
    """跑过 [m] 配模型工作流之后，workflow_path 指向 API 格式文件，不能再要求 UI 格式。"""
    folder = Path(tempfile.mkdtemp(prefix="apiwf-"))
    path = folder / "wan22-local.json"
    path.write_text(json.dumps(VIDEO_API_WF, ensure_ascii=False), encoding="utf-8")
    with unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=ValueError("不是 UI 格式工作流：x")):
        wf = tp._load_video_workflow(path, {})
    assert wf["1"]["class_type"] == "LoadImage"
    assert json.dumps(wf, ensure_ascii=False) == json.dumps(VIDEO_API_WF, ensure_ascii=False)


def test_load_video_workflow_still_uses_ui_conversion():
    """ComfyUI 用户工作流（UI 格式）仍走原来的转换，行为不变。"""
    path = Path(tempfile.mkdtemp(prefix="uiwf-")) / "用户工作流.json"
    path.write_text('{"nodes": []}', encoding="utf-8")
    with ExitStack() as stack:
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=lambda p: {"nodes": []}))
        stack.enter_context(unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["convert_ui_to_api"]),
            "convert_ui_to_api", side_effect=lambda ui, oi: {"9": {"class_type": "X", "inputs": {}}}))
        wf = tp._load_video_workflow(path, {})
    assert wf == {"9": {"class_type": "X", "inputs": {}}}


def test_load_video_workflow_rejects_unknown_format_with_path():
    """两种格式都不是 / 文件读不了：报错要说清是哪个文件，不能抛裸异常。"""
    folder = Path(tempfile.mkdtemp(prefix="badwf-"))
    path = folder / "坏工作流.json"
    path.write_text('{"files": [1, 2, 3]}', encoding="utf-8")
    with unittest.mock.patch.object(
            __import__("app.workflow_convert", fromlist=["load_ui_workflow"]),
            "load_ui_workflow", side_effect=ValueError("不是 UI 格式工作流")):
        try:
            tp._load_video_workflow(path, {})
        except RuntimeError as exc:
            assert "坏工作流.json" in str(exc) and "API" in str(exc)
        else:
            raise AssertionError("未知格式必须报错")
