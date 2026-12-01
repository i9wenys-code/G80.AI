"""模型中心回归测试：隔离临时数据目录，绝不污染真实 %LOCALAPPDATA%/80era 数据。"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

TMP_DIR = tempfile.mkdtemp(prefix="80era-mc-test-")
os.environ["80ERA_DATA_DIR"] = TMP_DIR

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app, DATA_ROOT  # noqa: E402
from app import model_center  # noqa: E402

client = TestClient(app, base_url="http://127.0.0.1:8000")
PREFIX = "/api/v1/model-center"


def wf_payload(node="KSampler"):
    return {
        "1": {"class_type": node, "inputs": {"seed": 1}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "test"}},
    }


class ModelCenterTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        # Windows 下 SQLite 连接可能仍被占用，忽略清理错误即可（临时目录随系统回收）
        shutil.rmtree(TMP_DIR, ignore_errors=True)

    def test_00_migrate_is_idempotent(self):
        model_center.migrate()
        model_center.migrate()
        # DATA_ROOT 由第一个导入 app.main 的测试模块锁定，未必是本模块的 TMP_DIR
        self.assertTrue((DATA_ROOT / "database" / "80era.db").exists())

    def test_01_seeds_are_never_marked_ready(self):
        r = client.get(f"{PREFIX}/stats")
        self.assertEqual(r.status_code, 200)
        stats = r.json()
        self.assertGreater(stats["total"], 0)
        self.assertEqual(stats["ready"], 0, "种子模型不得虚构为已接入")
        self.assertGreaterEqual(stats["pending"] + stats["unverified"], stats["total"] - 1)

    def test_02_crud_and_filters(self):
        created = client.post(f"{PREFIX}/models", json={
            "id": "ut-model-a", "name": "单测模型A", "provider_id": "comfyui",
            "category": "image", "capabilities": ["text_to_image"],
            "execution_mode": "local", "adapter": "comfyui",
        })
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["status"], "PENDING")
        self.assertEqual(body["capabilities"], ["text_to_image"])
        self.assertIsNone(body["last_verified_at"])

        listed = client.get(f"{PREFIX}/models", params={"category": "image", "search": "ut-model"}).json()
        self.assertTrue(any(x["id"] == "ut-model-a" for x in listed["items"]))

        updated = client.put(f"{PREFIX}/models/ut-model-a", json={"version": "1.2", "enabled": False})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["version"], "1.2")
        self.assertFalse(updated.json()["enabled"])

        enabled = client.post(f"{PREFIX}/models/ut-model-a/enabled", json={"enabled": True}).json()
        self.assertTrue(enabled["enabled"])

        deleted = client.delete(f"{PREFIX}/models/ut-model-a")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(client.get(f"{PREFIX}/models/ut-model-a").status_code, 404)

    def test_03_ready_status_cannot_be_forged(self):
        r = client.post(f"{PREFIX}/models", json={
            "id": "ut-forge", "name": "伪造测试", "provider_id": "comfyui",
            "category": "image", "status": "READY_LOCAL",
        })
        self.assertEqual(r.status_code, 400, "create 必须拒绝直接写 READY_*")
        created = client.post(f"{PREFIX}/models", json={
            "id": "ut-forge2", "name": "伪造测试2", "provider_id": "comfyui", "category": "image",
        })
        self.assertEqual(created.status_code, 201)
        r2 = client.put(f"{PREFIX}/models/ut-forge2", json={"status": "READY_API"})
        self.assertEqual(r2.status_code, 400, "update 必须拒绝直接写 READY_*")

    def test_04_workflow_crud_and_binding(self):
        wf = client.post(f"{PREFIX}/workflows", json={
            "name": "单测工作流", "api_format": wf_payload(), "source": "manual",
        })
        self.assertEqual(wf.status_code, 201, wf.text)
        wid = wf.json()["id"]
        self.assertEqual(wf.json()["node_count"], 2)
        self.assertNotIn("api_format", wf.json(), "列表字段不得回传大体积原文")

        detail = client.get(f"{PREFIX}/workflows/{wid}").json()
        self.assertEqual(detail["api_format"]["1"]["class_type"], "KSampler")

        bound = client.post(f"{PREFIX}/models/comfyui-custom/workflows/{wid}", json={"default": True})
        self.assertEqual(bound.status_code, 200, bound.text)
        path = bound.json()["workflow_path"]
        self.assertTrue(path and Path(path).exists(), "默认工作流应落盘并写回 workflow_path")

        model = client.get(f"{PREFIX}/models/comfyui-custom").json()
        self.assertEqual(len(model["workflows"]), 1)
        self.assertTrue(model["workflows"][0]["is_default"])

        listed = client.get(f"{PREFIX}/models/comfyui-custom/workflows").json()
        self.assertEqual(len(listed["items"]), 1)

        default = client.post(f"{PREFIX}/models/comfyui-custom/workflows/{wid}/default")
        self.assertEqual(default.status_code, 200)

        unbound = client.delete(f"{PREFIX}/models/comfyui-custom/workflows/{wid}")
        self.assertEqual(unbound.status_code, 200)
        model2 = client.get(f"{PREFIX}/models/comfyui-custom").json()
        self.assertEqual(model2["workflow_count"], 0)

        client.delete(f"{PREFIX}/workflows/{wid}")

    def test_05_test_connection_does_not_fake_success(self):
        # 无 ComfyUI 服务时，即使 comfyui 模型也不得被标 READY
        os.environ["80ERA_COMFYUI_URL"] = "http://127.0.0.1:59999"
        r = client.post(f"{PREFIX}/models/comfyui-custom/test")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertNotIn(body["status"], ("READY_LOCAL", "READY_API", "READY_HYBRID"))
        self.assertIsNone(body["last_verified_at"])
        self.assertIn("不可达", body["last_test_message"])

        # 云端只查环境变量，凭据缺失时保持 PENDING
        r2 = client.post(f"{PREFIX}/models/gpt-image-cloud/test")
        self.assertEqual(r2.json()["status"], "PENDING")
        self.assertIsNone(r2.json()["last_verified_at"])

    def test_06_detect_nodes_without_comfyui(self):
        wf = client.post(f"{PREFIX}/workflows", json={
            "name": "节点检测", "api_format": wf_payload(),
        }).json()
        os.environ["80ERA_COMFYUI_URL"] = "http://127.0.0.1:59999"
        r = client.post(f"{PREFIX}/workflows/{wf['id']}/detect-nodes")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["detected"])
        self.assertIn("不可达", r.json()["reason"])
        client.delete(f"{PREFIX}/workflows/{wf['id']}")

    def test_07_existing_main_routes_still_work(self):
        self.assertEqual(client.get("/api/v1/models").status_code, 200)
        self.assertEqual(client.get("/api/v1/health").status_code, 200)

if __name__ == "__main__":
    unittest.main(verbosity=2)
