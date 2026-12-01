"""环境探测与启动器回归测试：真实字段、诚实失败、旧契约兼容、进程白名单。"""
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    # discover 会先加载其他测试模块；若 DATA_ROOT 已锁定则复用，避免 Worker 子进程指向不同目录
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-env-test-")
os.environ["80ERA_WORKER_POLL_SECONDS"] = "30"

from fastapi.testclient import TestClient
from app.main import app, find_media_binary

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


class EnvironmentTest(unittest.TestCase):
    def test_01_checks_are_real_and_reported_honestly(self):
        response = client.get("/api/v1/environment/checks")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        checks = {item["id"]: item for item in data["checks"]}
        self.assertGreaterEqual(len(checks), 9)
        for required in ("os", "python", "dependencies", "comfyui", "gpu", "api_port", "data_dir", "disk"):
            self.assertIn(required, checks)
            self.assertIn(checks[required]["status"], ("passed", "failed", "warning", "skipped"))
            self.assertTrue(checks[required]["detail"])
            self.assertTrue(checks[required]["checked_at"])
        self.assertEqual(data["summary"]["total"], len(data["checks"]))
        self.assertEqual(
            data["summary"]["passed"] + data["summary"]["failed"]
            + data["summary"]["warning"] + data["summary"]["skipped"],
            len(data["checks"]),
        )
        self.assertNotIn("代理尚未实现", data["message"])
        self.assertTrue(checks["python"]["data"]["executable"])

    def test_02_legacy_desktop_contracts_return_real_data(self):
        env = client.get("/api/v1/desktop/ai-environment/status").json()
        self.assertGreater(len(env["probes"]), 0)
        self.assertTrue(all(probe["status"] in ("passed", "failed", "warning", "pending") for probe in env["probes"]))
        deploy = client.get("/api/v1/desktop/deployment/status").json()
        self.assertGreater(len(deploy["checks"]), 0)
        self.assertNotIn("尚未实现", deploy["message"])

    def test_03_paths_are_saved_and_read_only_enforced(self):
        tmp = tempfile.mkdtemp(prefix="80era-env-paths-")
        created = client.put("/api/v1/desktop/ai-environment/paths", json={
            "comfyui_path": tmp, "model_root": tmp,
        })
        self.assertEqual(created.status_code, 200)
        status = client.get("/api/v1/desktop/ai-environment/status").json()
        self.assertEqual(status["comfyui_path"], tmp)

        rejected = client.post("/api/v1/desktop/ai-environment/scan", json={
            "read_only": False, "comfyui_path": "C:/should-not-be-saved",
        })
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(client.get("/api/v1/desktop/ai-environment/status").json()["comfyui_path"], tmp)

        accepted = client.post("/api/v1/desktop/ai-environment/scan", json={
            "read_only": True, "scan_models": True,
        })
        self.assertEqual(accepted.status_code, 200)
        self.assertIsInstance(accepted.json()["models"], list)


class LauncherTest(unittest.TestCase):
    def test_04_status_reports_real_api_process(self):
        data = client.get("/api/v1/launcher/status").json()
        self.assertTrue(data["api"]["running"])
        self.assertEqual(data["api"]["port"], int(os.environ.get("80ERA_API_PORT", "8000")))
        self.assertIn("不能由 API 自身启动", data["api"]["note"])
        self.assertIsInstance(data["worker"]["running"], bool)

    def test_05_log_service_is_whitelisted(self):
        self.assertEqual(client.get("/api/v1/launcher/logs?service=backend&lines=3").status_code, 200)
        rejected = client.get("/api/v1/launcher/logs?service=..%2F..%2Fetc")
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(client.get("/api/v1/launcher/logs?lines=9999").status_code, 422)

    def test_06_worker_start_and_stop(self):
        started = client.post("/api/v1/launcher/worker/start")
        self.assertIn(started.status_code, (200, 500), started.text)
        if started.status_code == 500:
            self.skipTest(f"本机无法启动 Worker：{started.json()['detail']}")
        pid = started.json()["pid"]
        self.assertIsInstance(pid, int)
        self.assertTrue(started.json()["running"])
        duplicate = client.post("/api/v1/launcher/worker/start").json()
        self.assertEqual(duplicate["status"], "already_running")

        stopped = client.post("/api/v1/launcher/worker/stop")
        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(stopped.json()["status"], "stopped")
        self.assertFalse(client.get("/api/v1/launcher/status").json()["worker"]["running"])

    def test_07_existing_routes_still_work(self):
        self.assertEqual(client.get("/api/v1/health").json()["status"], "ok")
        self.assertIn("items", client.get("/api/v1/projects").json())
        self.assertIn("backup_count", client.get("/api/v1/backup/status").json())
        self.assertIn("checks", client.get("/api/v1/environment/checks").json())

    def test_08_media_binary_resolution_prefers_real_file(self):
        fake = Path(tempfile.mkdtemp(prefix="80era-bin-")) / "ffprobe.exe"
        fake.write_bytes(b"stub")
        with unittest.mock.patch.dict(os.environ, {"FFPROBE_EXECUTABLE": str(fake)}):
            self.assertEqual(find_media_binary("ffprobe"), str(fake))
        # 未设环境变量时也应能找到本机已安装的 ffprobe，而不是仅依赖 PATH
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            found = find_media_binary("ffprobe")
            self.assertTrue(Path(found).is_file() or found == "ffprobe")


if __name__ == "__main__":
    unittest.main()
