"""一键备份与恢复回归测试：清单完整性、拒绝损坏备份、隔离恢复、既有路由不破。"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

# 必须在 import app.main 之前设置；本模块故意不删除该目录，
# 因为 discover 会先加载全部测试模块，其他模块共享同一个 DATA_ROOT。
TMP = tempfile.mkdtemp(prefix="80era-backup-test-")
if not os.environ.get("80ERA_DATA_DIR"):os.environ["80ERA_DATA_DIR"] = TMP

from fastapi.testclient import TestClient
from app.main import app, DATA_ROOT
from app import backup_center as bc

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project_names() -> set[str]:
    return {item["name"] for item in client.get("/api/v1/projects").json()["items"]}


def _add_project(name: str):
    response = client.post("/api/v1/projects", json={"name": name, "description": "backup test"})
    assert response.status_code == 200, response.text
    return response.json()


def _create(note: str = "") -> dict:
    response = client.post("/api/v1/backup", json={"note": note})
    assert response.status_code == 201, response.text
    return response.json()


class BackupCenterTest(unittest.TestCase):
    def setUp(self):
        # Prior synthetic task tests intentionally leave queued cases. Backup now correctly
        # rejects those states; stop only this isolated test DB's fixtures before round trips.
        from app.main import connect
        with connect() as con:
            for table in ('tasks','production_runs','trial_productions','batch_items'):
                con.execute(f"UPDATE {table} SET status='cancelled' WHERE status IN ('queued','running','processing','pending','building')")

    def test_01_status_and_empty_seed(self):
        response = client.get("/api/v1/backup/status")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["data_root"], str(DATA_ROOT))
        self.assertIn("media_uploads", data["scopes"])
        self.assertIn("仅备份应用数据", data["note"])
        listed = client.get("/api/v1/backup").json()
        self.assertIsInstance(listed["backups"], list)

    def test_02_create_manifest_is_hash_complete(self):
        _add_project("备份前项目")
        media = DATA_ROOT / "media_uploads" / "backup-fixture.txt"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_text("80era backup fixture", encoding="utf-8")
        workflow = DATA_ROOT / "workflows" / "test-workflow.json"
        workflow.parent.mkdir(parents=True, exist_ok=True)
        workflow.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")

        result = _create("完整性测试")
        root = bc.BACKUP_ROOT / result["id"]
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], "80era-backup")
        self.assertEqual(manifest["note"], "完整性测试")
        self.assertEqual(manifest["snapshot_mode"], "sqlite")
        self.assertEqual(manifest["database"]["integrity_check"], "ok")
        self.assertGreaterEqual(manifest["database"]["table_counts"]["projects"], 1)
        paths = {item["path"] for item in manifest["files"]}
        self.assertIn("database/80era.db", paths)
        self.assertIn("media_uploads/backup-fixture.txt", paths)
        self.assertIn("workflows/test-workflow.json", paths)
        self.assertNotIn("manifest.json", paths)
        self.assertTrue(all(item["sha256"] for item in manifest["files"]))
        self.assertEqual(bc._verify_files(root, manifest), [])

    def test_03_list_get_verify_download_delete(self):
        created = _create("可下载备份")
        backup_id = created["id"]
        listed = client.get("/api/v1/backup").json()
        self.assertTrue(any(item["id"] == backup_id and item["status"] == "ok" for item in listed["backups"]))
        detail = client.get(f"/api/v1/backup/{backup_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], backup_id)
        verified = client.post(f"/api/v1/backup/{backup_id}/verify").json()
        self.assertTrue(verified["ok"], verified)
        self.assertGreater(verified["checked_files"], 0)
        downloaded = client.get(f"/api/v1/backup/{backup_id}/download")
        self.assertEqual(downloaded.status_code, 200)
        self.assertEqual(downloaded.content[:2], b"PK")
        self.assertEqual(client.delete(f"/api/v1/backup/{backup_id}").status_code, 200)
        self.assertEqual(client.get(f"/api/v1/backup/{backup_id}").status_code, 404)

    def test_04_restore_requires_explicit_confirm(self):
        before = _project_names()
        created = _create("未确认恢复")
        response = client.post(f"/api/v1/backup/{created['id']}/restore", json={"confirm": False})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(_project_names(), before)

    def test_05_restore_roundtrip_and_quarantine_extras(self):
        _add_project("回滚基准项目")
        created = _create("往返恢复")
        backup_id = created["id"]

        _add_project("备份后新增项目")
        extra = DATA_ROOT / "media_uploads" / "extra-after-backup.txt"
        extra.write_text("不该被恢复保留的新增文件", encoding="utf-8")
        self.assertIn("备份后新增项目", _project_names())

        response = client.post(f"/api/v1/backup/{backup_id}/restore", json={"confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["db_integrity"], "ok")
        self.assertGreater(result["restored_files"], 0)
        self.assertIn("media_uploads/extra-after-backup.txt", result["quarantined_extra_files"])
        self.assertFalse(extra.exists(), "新增文件应被隔离，而不是留在当前工作区")
        self.assertIn("回滚基准项目", _project_names())
        self.assertNotIn("备份后新增项目", _project_names())

        quarantine = Path(result["quarantine_path"])
        self.assertTrue((quarantine / "media_uploads" / "extra-after-backup.txt").is_file())
        safety = client.get(f"/api/v1/backup/{result['pre_restore_backup_id']}").json()
        self.assertEqual(safety["label"], "pre-restore")

    def test_06_corrupt_backup_is_rejected_without_touching_data(self):
        created = _create("损坏备份")
        backup_id = created["id"]
        _add_project("损坏恢复前现状")
        before = _project_names()

        target = bc.BACKUP_ROOT / backup_id / "database" / "80era.db"
        with target.open("r+b") as handle:
            handle.seek(0)
            handle.write(b"CORRUPTED")
        verified = client.post(f"/api/v1/backup/{backup_id}/verify").json()
        self.assertFalse(verified["ok"])
        self.assertTrue(any("校验值不一致" in p for p in verified["problems"]))

        response = client.post(f"/api/v1/backup/{backup_id}/restore", json={"confirm": True})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(_project_names(), before, "拒绝恢复时不得修改当前数据")

    def test_07_id_traversal_is_rejected(self):
        for raw in ("..", "a/b", ".hidden", "_quarantine"):
            with self.subTest(raw=raw):
                response = client.get(f"/api/v1/backup/{raw}")
                self.assertIn(response.status_code, (400, 404, 422))

    def test_08_existing_routes_still_work(self):
        self.assertEqual(client.get("/api/v1/health").json()["status"], "ok")
        self.assertIn("items", client.get("/api/v1/projects").json())
        self.assertIn("items", client.get("/api/v1/model-center/models").json())
        caps = client.get("/api/v1/quick-test/capabilities")
        self.assertIn(caps.status_code, (200, 500))  # ComfyUI 不在线也如实返回，不是路由丢失


if __name__ == "__main__":
    unittest.main()
