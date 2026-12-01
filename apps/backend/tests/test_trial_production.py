"""第五十四阶段回归测试：模板范围、镜头绑定校验、合成模式诚实标注、AI 模式诚实失败。

执行层使用轻量替身避免单测依赖 ComfyUI 真机；真实 FFmpeg 链路由独立验收报告记录。
"""
import os
import tempfile
import unittest
import unittest.mock
from contextlib import ExitStack
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-stage54-test-")

from fastapi.testclient import TestClient
from app.main import app, connect
from app import full_episode, quick_test, trial_production as tp, workstation_bridge

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"mock-media")
    return path


def _patched_media_run():
    def register(path, purpose, filename=None):
        return "mock-" + Path(path).stem[:12]

    def probe(path):
        return {"available": True, "format": {"duration": "25.0"}}

    def concat_videos(paths, target):
        return _touch(target)

    def concat_audio(paths, target):
        return _touch(target)

    def compose(video, audio, srt, target, total):
        return _touch(target)

    def keyframe(target, index, width, height):
        return _touch(target)

    def render(image, target, width, height, fps, duration, motion):
        return _touch(target)

    def silence(target, seconds):
        return _touch(target)

    def validate(filename):
        return {"valid": True, "has_audio": True, "duration_sec": 25.0,
                "sha256": "mock-hash", "filename": filename}

    return [
        unittest.mock.patch.object(tp, "_binary", return_value="ffmpeg"),
        unittest.mock.patch.object(tp, "_synthetic_keyframe", side_effect=keyframe),
        unittest.mock.patch.object(tp, "_probe", side_effect=probe),
        unittest.mock.patch.object(tp, "_silence", side_effect=silence),
        unittest.mock.patch.object(tp, "_compose", side_effect=compose),
        unittest.mock.patch.object(quick_test, "register_media", side_effect=register),
        unittest.mock.patch.object(full_episode, "_render_shot", side_effect=render),
        unittest.mock.patch.object(full_episode, "_concat_videos", side_effect=concat_videos),
        unittest.mock.patch.object(full_episode, "_concat_audio", side_effect=concat_audio),
        unittest.mock.patch.object(workstation_bridge, "validate_render", side_effect=validate),
    ]


class Stage54Tests(unittest.TestCase):
    def test_templates_cover_five_to_ten_shots(self):
        response = client.get("/api/v1/trial-productions/templates")
        self.assertEqual(response.status_code, 200)
        counts = {item["shot_count"] for item in response.json()["items"]}
        self.assertEqual(counts, {5, 6, 8, 10})

    def test_create_rejects_out_of_range(self):
        shots = [{"id": f"S{i}", "image_prompt": "p", "duration_sec": 2} for i in range(4)]
        response = client.post("/api/v1/trial-productions", json={"shots": shots})
        self.assertEqual(response.status_code, 400)

    def test_bind_rejects_unknown_media(self):
        trial = client.post("/api/v1/trial-productions", json={
            "title": "bind-test", "template_id": "lingshan_ep01:5", "source_mode": "synthetic",
        }).json()
        response = client.post(
            f"/api/v1/trial-productions/{trial['id']}/shots/SHOT01/bind",
            json={"keyframe_media_id": "does-not-exist"},
        )
        self.assertEqual(response.status_code, 404)

    def test_synthetic_run_marks_sources_honestly(self):
        trial = client.post("/api/v1/trial-productions", json={
            "title": "synthetic-test", "template_id": "lingshan_ep01:5",
            "source_mode": "synthetic", "with_voice": False, "with_subtitles": True,
        }).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])
        result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
        self.assertEqual(result["status"], "succeeded")
        report = result["report"]
        self.assertEqual(report["shot_count"], 5)
        self.assertEqual(report["synthetic_shots"], 5)
        self.assertEqual(report["ai_generated_shots"], 0)
        self.assertTrue(report["validation"]["valid"])
        self.assertTrue(report["subtitle_burned"])
        self.assertTrue(result["final_url"])

    def test_ai_mode_fails_without_comfyui(self):
        trial = client.post("/api/v1/trial-productions", json={
            "title": "ai-offline-test", "template_id": "lingshan_ep01:5", "source_mode": "ai",
        }).json()
        with unittest.mock.patch.object(quick_test, "comfy_get", side_effect=RuntimeError("offline")):
            tp._execute(trial["id"])
        result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
        self.assertEqual(result["status"], "failed")
        self.assertIn("ComfyUI", result["error"])
        self.assertIsNone(result["final_url"])

    def _five_shots(self, **extra):
        return [{"id": f"S{i}", "image_prompt": f"提示词 {i}",
                 "motion": "static", "duration_sec": 4, **extra} for i in range(1, 6)]

    def test_first_last_refuses_to_silently_become_something_else(self):
        """分镜选了首尾帧过渡，本机没有对应工作流时必须报错——静默换方案等于交付了别的东西。"""
        trial = client.post("/api/v1/trial-productions", json={
            "title": "first-last", "shots": self._five_shots(control_mode="first_last"),
            "source_mode": "synthetic", "with_voice": False,
        }).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])
        result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
        self.assertEqual(result["status"], "failed")
        self.assertIn("First-Last", result["error"])

    def test_i2v_without_workflow_fails_instead_of_falling_back_to_ken_burns(self):
        trial = client.post("/api/v1/trial-productions", json={
            "title": "i2v-missing", "shots": self._five_shots(control_mode="i2v"),
            "source_mode": "synthetic", "with_voice": False,
        }).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])
        result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
        self.assertEqual(result["status"], "failed")
        self.assertIn("图生视频", result["error"])

    def test_report_records_control_mode_and_hero_shots(self):
        # 合成链路用替身媒体，探针固定回 25 秒：5 镜 × 5 秒正好对上，避免撞时长校验。
        trial = client.post("/api/v1/trial-productions", json={
            "title": "hero-report", "shots": [
                {"id": f"S{i}", "image_prompt": f"镜头 {i}", "motion": "static", "duration_sec": 5,
                 "hero": i == 1} for i in range(1, 6)],
            "source_mode": "synthetic", "with_voice": False,
        }).json()
        with ExitStack() as stack:
            for patcher in _patched_media_run():
                stack.enter_context(patcher)
            tp._execute(trial["id"])
        result = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(result["report"]["hero_shots"], ["S1"])
        # 合成模式没有参考图也没有绑定首帧：实际生效方式应是「文生图」。
        self.assertEqual(result["report"]["control_modes"],
                         {f"S{i}": "text" for i in range(1, 6)})
        self.assertEqual(result["report"]["video_details"][0]["hero"], True)


    def test_bridge_readiness_and_traversal(self):
        response = client.get("/api/v1/production/readiness")
        self.assertEqual(response.status_code, 200)
        self.assertIn("checks", response.json())
        self.assertIn("tts", response.json())
        bad = client.post("/api/v1/production/artifacts/validate", json={"filename": "../x.mp4"})
        self.assertEqual(bad.status_code, 400)

    def test_readiness_accepts_comfy_qwen3_tts_instead_of_requiring_piper(self):
        with unittest.mock.patch.object(
            workstation_bridge, "_http_probe", return_value={"available": True}
        ), unittest.mock.patch.object(
            workstation_bridge, "_comfy_node_available", return_value=(True, "Qwen3-TTS 节点可用")
        ), unittest.mock.patch.object(
            workstation_bridge, "find_media_binary", return_value=None
        ), unittest.mock.patch.dict(os.environ, {"PIPER_VOICE_MODEL": ""}, clear=False):
            response = client.get("/api/v1/production/readiness")
        self.assertEqual(response.status_code, 200)
        result = response.json()
        voice = next(item for item in result["checks"] if item["id"] == "piper")
        self.assertTrue(voice["ready"])
        self.assertIn("Qwen3-TTS", voice["detail"])
        self.assertTrue(result["tts"]["comfyui_qwen3_ready"])
        self.assertFalse(result["tts"]["piper_ready"])

    def test_loopback_custom_probe_requires_no_cloud_key(self):
        with connect() as con:
            original = con.execute(
                "SELECT base_url,default_model,updated_at FROM provider_configs "
                "WHERE provider_id='custom'"
            ).fetchone()
            con.execute(
                "INSERT INTO provider_configs(provider_id,base_url,default_model,updated_at) "
                "VALUES('custom','http://127.0.0.1:1234/v1','qwen-test',datetime('now')) "
                "ON CONFLICT(provider_id) DO UPDATE SET base_url=excluded.base_url,"
                "default_model=excluded.default_model,updated_at=excluded.updated_at"
            )
            con.execute("UPDATE providers SET enabled=1 WHERE id='custom'")

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=-1):
                return b'{"data":[{"id":"qwen-test"}]}'

        class FakeOpener:
            def open(self, request, timeout=0):
                self.assert_url = request.full_url
                if request.full_url != "http://127.0.0.1:1234/v1/models":
                    raise AssertionError(request.full_url)
                return FakeResponse()

        try:
            with unittest.mock.patch("urllib.request.build_opener", return_value=FakeOpener()):
                result = client.post("/api/v1/providers/custom/probe").json()
            self.assertTrue(result["reachable"])
            self.assertEqual(result["status"], "connected")
            self.assertTrue(result["loopback"])
            self.assertFalse(result["credential_required"])
            status = client.get("/api/v1/providers/status").json()
            custom = next(item for item in status["items"] if item["id"] == "custom")
            self.assertEqual(custom["execution_mode"], "local")
            self.assertTrue(custom["credential_configured"])
            self.assertTrue(custom["is_loopback"])
        finally:
            with connect() as con:
                if original:
                    con.execute(
                        "UPDATE provider_configs SET base_url=?,default_model=?,updated_at=? "
                        "WHERE provider_id='custom'",
                        tuple(original),
                    )
                else:
                    con.execute("DELETE FROM provider_configs WHERE provider_id='custom'")
                con.execute(
                    "UPDATE providers SET enabled=0,health_status='unconfigured' WHERE id='custom'"
                )


if __name__ == "__main__":
    unittest.main()
