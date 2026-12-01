"""6 镜整集模板回归测试：模板单一数据源、参数校验、Job 生命周期、诚实失败。

生成链路用轻量替身，避免单测依赖 ComfyUI 真机跑 5 分钟；真实验证另由端到端脚本完成。
"""
import os
import tempfile
import unittest
import unittest.mock
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-full-episode-test-")

from fastapi.testclient import TestClient
from app.main import app, DATA_ROOT
from app import full_episode as fe
from app import quick_test
from app import workflow_convert

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _fake_object_info(tts: bool = True):
    info = {
        "KSampler": {"input": {"required": {"seed": ["INT"], "steps": ["INT"]}, "optional": {}}},
        "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}, "optional": {}}},
        "EmptyLatentImage": {"input": {"required": {"width": ["INT"]}, "optional": {}}},
    }
    if tts:
        info["FB_Qwen3TTSVoiceDesign"] = {"input": {"required": {}, "optional": {}}}
    return info


def _fake_workflow():
    return {
        "1": {"class_type": "KSampler", "inputs": {
            "seed": 0, "steps": 8, "positive": ["2", 0], "negative": ["3", 0]}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 64}},
    }


def _make_job(template_id="six_shot_30s", **overrides):
    spec = fe._resolve_spec(fe.FullEpisodeRequest(template_id=template_id))
    job = {
        "job_id": "test-" + uuid.uuid4().hex[:10], "status": "queued",
        "progress": 0, "phase": "queued", "created_at": fe.now(),
        "updated_at": fe.now(), "title": "单测整集", "template_id": template_id,
        "spec": spec, "steps": [], "shots": [], "render_mode": "ken_burns", "note": "",
    }
    job.update(overrides)
    fe._save(job)
    return job


def _execute_patched(job_id: str, root: Path, tts_fail: bool = False):
    def fake_run(wf, run_id, timeout_seconds=300, output_root=None):
        base = Path(output_root) if output_root else root
        target_dir = base / "mock-runs" / run_id
        target_dir.mkdir(parents=True, exist_ok=True)
        if run_id.endswith("-tts"):
            if tts_fail:
                raise RuntimeError("mock TTS failure")
            path = target_dir / "audio.wav"
            path.write_bytes(b"mock-audio")
            return {"prompt_id": "tts", "files": [{"path": str(path), "kind": "audio", "name": path.name}]}
        path = target_dir / "image.png"
        path.write_bytes(b"mock-image")
        return {"prompt_id": "img", "files": [{"path": str(path), "kind": "images", "name": path.name}]}

    def fake_probe(path):
        return {"available": True,
                "format": {"duration": "30.0", "size": "1024"},
                "streams": [{"codec_type": "video", "codec_name": "h264", "width": 768, "height": 1280}]}

    def fake_write_at(selector):
        def write(*args, **_kwargs):
            path = Path(args[selector])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"mock-video")
            return path
        return write

    with unittest.mock.patch.object(quick_test, "comfy_get", return_value=_fake_object_info(tts=True)), \
         unittest.mock.patch.object(workflow_convert, "load_ui_workflow", return_value={}), \
         unittest.mock.patch.object(workflow_convert, "convert_ui_to_api",
                                    side_effect=lambda ui, oi: _fake_workflow()), \
         unittest.mock.patch.object(quick_test, "comfy_run", side_effect=fake_run), \
         unittest.mock.patch.object(quick_test, "register_media",
                                    side_effect=lambda path, purpose, filename=None: "mock-" + uuid.uuid4().hex[:8]), \
         unittest.mock.patch.object(fe, "_render_shot", side_effect=fake_write_at(1)), \
         unittest.mock.patch.object(fe, "_concat_videos", side_effect=fake_write_at(1)), \
         unittest.mock.patch.object(fe, "_mux", side_effect=fake_write_at(2)), \
         unittest.mock.patch.object(fe, "_probe", side_effect=fake_probe):
        fe._execute_job(job_id)
    return fe._load_job(job_id)


class FullEpisodeTest(unittest.TestCase):
    def test_01_templates_are_single_source_and_executable(self):
        response = client.get("/api/v1/full-episode/templates")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 2)
        for template in data["templates"]:
            self.assertEqual(len(template["shots"]), 6)
            self.assertEqual(sum(s["duration_sec"] for s in template["shots"]), 30)
            self.assertTrue(all(s["image_prompt"] for s in template["shots"]))
        self.assertIn("zoom_in", data["motions"])
        self.assertEqual(client.get("/api/v1/full-episode/templates/lingshan_ep01").status_code, 200)
        self.assertEqual(client.get("/api/v1/full-episode/templates/not-exist").status_code, 404)

    def test_02_request_validation(self):
        self.assertEqual(client.post("/api/v1/full-episode/jobs",
                                     json={"template_id": "nope"}).status_code, 400)
        self.assertEqual(client.post("/api/v1/full-episode/jobs", json={"shots": [
            {"image_prompt": "x", "motion": "fly"}]}).status_code, 400)
        self.assertEqual(client.post("/api/v1/full-episode/jobs", json={"shots": [
            {"image_prompt": ""}]}).status_code, 422)
        too_many = [{"image_prompt": "x"} for _ in range(13)]
        self.assertEqual(client.post("/api/v1/full-episode/jobs",
                                     json={"shots": too_many}).status_code, 422)

    def test_03_job_success_pipeline_with_stubs(self):
        with tempfile.TemporaryDirectory(prefix="full-episode-ok-") as tmp:
            job = _make_job()
            done = _execute_patched(job["job_id"], Path(tmp))
            self.assertEqual(done["status"], "succeeded", done.get("error"))
            self.assertEqual(done["progress"], 100)
            self.assertEqual(len(done["shots"]), 6)
            self.assertTrue(all(s.get("image_media_id") for s in done["shots"]))
            self.assertTrue(all(s.get("video_media_id") for s in done["shots"]))
            self.assertTrue(done.get("video_media_id"))
            self.assertTrue(str(done.get("video_url") or "").endswith("/file"))
            self.assertEqual(done["duration_sec"], 30.0)
            self.assertEqual(done["render_mode"], "ken_burns")
            self.assertFalse(done["wan_video"]["available"])  # stub object_info 无 Wan 节点
            self.assertIn("不是图生视频模型输出", done["note"])
            names = [step["name"] for step in done["steps"]]
            for expected in ("preflight", "shot_SHOT01_image", "shot_SHOT06_video",
                             "voice", "concat", "mux"):
                self.assertIn(expected, names)

    def test_04_tts_failure_degrades_to_silence_not_fake_success(self):
        with tempfile.TemporaryDirectory(prefix="full-episode-tts-") as tmp:
            job = _make_job()
            done = _execute_patched(job["job_id"], Path(tmp), tts_fail=True)
            self.assertEqual(done["status"], "succeeded")
            voice = [s for s in done["steps"] if s["name"] == "voice"][-1]
            self.assertEqual(voice["status"], "degraded")
            self.assertIn("TTS 失败", voice["detail"])
            self.assertNotIn("voice_media_id", done)

    def test_05_comfy_failure_reports_real_error(self):
        job = _make_job()
        with unittest.mock.patch.object(quick_test, "comfy_get", return_value={}):
            fe._execute_job(job["job_id"])
        failed = fe._load_job(job["job_id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("object_info", failed["error"])
        self.assertNotIn("video_media_id", failed)
        self.assertEqual(client.get("/api/v1/full-episode/jobs/" + job["job_id"]).status_code, 200)

    def test_06_interrupted_job_is_not_reported_as_running(self):
        job = _make_job(status="running", phase="shot_SHOT01_image")
        data = client.get("/api/v1/full-episode/jobs/" + job["job_id"]).json()
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["phase"], "interrupted")
        self.assertIn("中断", data["error"])

    def test_08_capabilities_do_not_false_claim_missing_wan(self):
        def fake_get(path, timeout=25):
            if path == "/system_stats":
                return {"system": {"comfyui_version": "test"}}
            if path == "/object_info":
                return {"WanImageToVideo": {"input": {"required": {}, "optional": {}}}}
            return {}
        with unittest.mock.patch.object(quick_test, "comfy_get", side_effect=fake_get):
            caps = fe.capabilities()
        self.assertTrue(caps["six_shot"]["wan_video_available"])
        self.assertIn("检测到 1 个", caps["six_shot"]["note"])
        self.assertNotIn("缺少", caps["six_shot"]["note"])

    def test_07_job_list_and_legacy_routes(self):
        self.assertIn("items", client.get("/api/v1/full-episode/jobs").json())
        self.assertEqual(client.get("/api/v1/health").json()["status"], "ok")
        self.assertIn("items", client.get("/api/v1/projects").json())
        self.assertIn("backup_count", client.get("/api/v1/backup/status").json())
        self.assertIn("rule_version", client.get("/api/v1/archive/rules").json())
        uploaded = client.post("/api/v1/media/upload",
                               files={"file": ("file-endpoint.txt", b"80era-file-bytes", "text/plain")},
                               data={"purpose": "test"}).json()
        media_id = uploaded["media_id"]
        self.assertEqual(client.get("/api/v1/media/" + media_id).json()["id"], media_id)
        file_response = client.get("/api/v1/media/" + media_id + "/file")
        self.assertEqual(file_response.status_code, 200)
        self.assertEqual(file_response.content, b"80era-file-bytes")


if __name__ == "__main__":
    unittest.main()
