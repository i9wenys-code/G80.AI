"""离线模型清单回归测试：清单结构、三档分类、接口只读。

数据目录的取法和其它测试模块一致：已经有 80ERA_DATA_DIR 就复用（DATA_ROOT 在
import 时就被锁死，再 mkdtemp 也没用），没有才建临时目录。**不删临时目录**——
删掉会让后面跑的模块对着一个已被移除的路径继续建库。
"""
import os
import tempfile
import unittest

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-catalog-test-")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app, init_db  # noqa: E402
from app import model_catalog, model_center  # noqa: E402

client = TestClient(app, base_url="http://127.0.0.1:8000")
PREFIX = "/api/v1/model-center"


class CatalogTests(unittest.TestCase):
    def setUp(self):
        # 别的模块可能在 tearDown 里删掉临时数据目录（DATA_ROOT 在 import 时就锁死了），
        # 这里按 main.py 的同一套初始化补回来：先建库目录（sqlite 不会自己建），
        # 再 init_db() 建 model_registry，最后 migrate() 补模型中心的列。
        model_center.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        init_db()
        model_center.migrate()

    def test_01_entries_are_well_formed(self):
        ids = [m["id"] for m in model_catalog.MODELS]
        self.assertEqual(len(ids), len(set(ids)), "清单 id 不能重复")
        for m in model_catalog.MODELS:
            self.assertIn(m["integration"], {"registry", "pipeline", "adapter", "planned"}, m["id"])
            self.assertIn(m["category"], {"image", "video", "audio", "enhance"}, m["id"])
            if m["integration"] == "pipeline":
                self.assertTrue(m.get("workflow"), f"{m['id']} 由工作流驱动，但没有写 workflow")
            if m["integration"] == "adapter":
                self.assertTrue(m.get("adapter"), f"{m['id']} 是本地适配器，但没有写 adapter 指向")

    def test_02_compare_splits_three_ways(self):
        rows = [{"id": "wan22-local", "status": "PENDING", "enabled": 1,
                 "version": "2.2", "workflow_path": "data/workflows/wan22-local.json"}]
        r = model_catalog.compare(rows)
        self.assertEqual(r["counts"]["matched"], 1)
        self.assertEqual(r["matched"][0]["id"], "wan22-local")
        self.assertEqual(r["matched"][0]["status"], "PENDING")
        built_in = {i["id"] for i in r["built_in"]}
        self.assertIn("qwen-image-2.1", built_in)
        missing = {i["id"] for i in r["missing"]}
        self.assertIn("h3-i2v-local", missing)          # registry 档：没登记就是缺
        self.assertNotIn("qwen-image-2.1", missing)     # pipeline 档不算缺
        self.assertEqual(r["counts"]["total"], len(model_catalog.MODELS))

    def test_03_compare_never_invents_ready_state(self):
        """清单里没有 READY 这个概念：比对结果只能原样带出库里的 status。"""
        r = model_catalog.compare([])
        for group in (r["matched"], r["built_in"], r["missing"]):
            for item in group:
                self.assertNotIn("READY_", str(item.get("status") or ""))

    def test_04_endpoint_is_read_only_and_shaped(self):
        before = client.get(f"{PREFIX}/models").json()["items"]
        r = client.get(f"{PREFIX}/catalog")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        for key in ("version", "note", "matched", "built_in", "missing", "counts"):
            self.assertIn(key, body)
        self.assertEqual(sum(body["counts"][k] for k in ("matched", "built_in", "missing")),
                         body["counts"]["total"])
        after = client.get(f"{PREFIX}/models").json()["items"]
        self.assertEqual(before, after, "清单对比不能改动模型注册表")


if __name__ == "__main__":
    unittest.main()
