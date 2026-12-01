"""项目文件夹与素材归档回归测试：规则单一数据源、真实落盘、SHA256 判重、越界拒绝、清单校验。"""
import json
import os
import re
import tempfile
import unittest
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    # discover 会先加载其他测试模块；若 DATA_ROOT 已锁定则复用，避免多套测试指向不同目录。
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-archive-test-")

from fastapi.testclient import TestClient
from app.main import app, DATA_ROOT
from app import archive_center as ac
from app import backup_center as bc

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project(name: str | None = None) -> dict:
    name = name or f"归档测试-{uuid.uuid4().hex[:8]}"
    response = client.post("/api/v1/projects", json={"name": name, "description": "archive test"})
    assert response.status_code == 200, response.text
    return response.json()


def _fixture(prefix: str = "archive") -> Path:
    path = DATA_ROOT / "media_uploads" / f"{prefix}-{uuid.uuid4().hex[:10]}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"80era archive fixture {uuid.uuid4().hex}", encoding="utf-8")
    return path


def _ingest(project_id: str, source: Path, category: str = "05_generated", **extra):
    payload = {"source_path": source.relative_to(DATA_ROOT).as_posix(), "category": category, **extra}
    response = client.post(f"/api/v1/archive/projects/ingest?project_id={project_id}", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _folder_for(project_id: str) -> Path:
    response = client.post("/api/v1/archive/projects/ensure", json={"project_id": project_id})
    if response.status_code != 200:
        raise AssertionError(response.text)
    return Path(response.json()["path"])


class ArchiveCenterTest(unittest.TestCase):
    def test_01_rules_are_single_source_of_truth(self):
        response = client.get("/api/v1/archive/rules")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["rule_version"], ac.RULE_VERSION)
        self.assertEqual([c["id"] for c in data["categories"]], list(ac.REQUIRED_DIRS))
        self.assertEqual(data["source_scopes"], list(ac.SOURCE_SCOPES))
        self.assertIn("登记不等于已归档", data["note"])
        for c in data["categories"]:
            self.assertTrue(c["name"] and c["purpose"])

    def test_02_ensure_is_safe_and_idempotent(self):
        project = _project("../危险\\项目:名")
        first = client.post("/api/v1/archive/projects/ensure", json={"project_id": project["id"]})
        self.assertEqual(first.status_code, 200, first.text)
        folder = Path(first.json()["path"])
        self.assertEqual(folder.parent.resolve(), ac.ARCHIVE_ROOT.resolve())
        self.assertRegex(folder.name, r"^[A-Z0-9_-]{1,48}__[0-9a-f]{8}$")
        for category in ac.REQUIRED_DIRS:
            self.assertTrue((folder / category).is_dir(), category)
        meta = folder / "00_project" / "project.json"
        created = json.loads(meta.read_text(encoding="utf-8"))
        second = client.post("/api/v1/archive/projects/ensure", json={"project_id": project["id"]})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(json.loads(meta.read_text(encoding="utf-8"))["created_at"], created["created_at"])
        listed = [x for x in client.get("/api/v1/archive/projects").json()["items"]
                  if x["project_id"] == project["id"]]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["folder_status"], listed[0]["status"])
        self.assertEqual(listed[0]["folder"], folder.name)

    def test_03_ingest_copies_real_file_and_detects_duplicate(self):
        project = _project()
        source = _fixture()
        first = _ingest(project["id"], source, kind="frame")
        self.assertEqual(first["status"], "archived")
        self.assertTrue(first["sha256"])
        folder = _folder_for(project["id"])
        target = folder / first["path"]
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertTrue(source.exists(), "归档不得移动或删除源文件")
        index = json.loads((folder / "00_project" / "ingest_index.json").read_text(encoding="utf-8"))
        self.assertEqual(index[first["path"]]["source"], source.relative_to(DATA_ROOT).as_posix())

        before = len(list((folder / "05_generated").iterdir()))
        duplicate = _ingest(project["id"], source, kind="frame")
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(len(list((folder / "05_generated").iterdir())), before)
        forced = _ingest(project["id"], source, kind="frame", allow_duplicate=True)
        self.assertEqual(forced["status"], "archived")
        self.assertIn("_2", Path(forced["path"]).name)

    def test_04_ingest_rejects_escape_and_unknown_category(self):
        project = _project()
        outside = DATA_ROOT.parent / "should-not-be-archived.txt"
        outside.write_text("outside", encoding="utf-8")
        for source in ("../should-not-be-archived.txt", str(outside), "/etc/passwd", " C:/Windows/win.ini"):
            response = client.post(f"/api/v1/archive/projects/ingest?project_id={project['id']}", json={
                "source_path": source, "category": "05_generated"})
            self.assertEqual(response.status_code, 400, source)
        fixture = _fixture()
        bad_category = client.post(f"/api/v1/archive/projects/ingest?project_id={project['id']}", json={
            "source_path": fixture.relative_to(DATA_ROOT).as_posix(), "category": "00_project"})
        self.assertEqual(bad_category.status_code, 400)
        no_source = client.post(f"/api/v1/archive/projects/ingest?project_id={project['id']}", json={
            "category": "01_source"})
        self.assertEqual(no_source.status_code, 400)

    def test_05_finalize_and_validate_use_real_hashes(self):
        project = _project()
        source = _fixture()
        archived = _ingest(project["id"], source, category="09_output")
        finalized = client.post(f"/api/v1/archive/projects/finalize?project_id={project['id']}")
        self.assertEqual(finalized.status_code, 200, finalized.text)
        self.assertEqual(finalized.json()["file_count"], 1)
        folder = _folder_for(project["id"])
        manifest = json.loads((folder / "archive_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], ac.ARCHIVE_FORMAT)
        self.assertEqual(manifest["files"][0]["sha256"], archived["sha256"])
        self.assertTrue((folder / "README.txt").is_file())

        valid = client.post(f"/api/v1/archive/projects/validate?project_id={project['id']}")
        self.assertEqual(valid.status_code, 200)
        self.assertTrue(valid.json()["ok"], valid.json())
        self.assertEqual(valid.json()["checked_files"], 1)
        # finalize 自己生成的 README / 系统元数据不应被误报成漏登文件
        self.assertEqual(valid.json()["warnings"], [])

        (folder / archived["path"]).write_text("tampered", encoding="utf-8")
        invalid = client.post(f"/api/v1/archive/projects/validate?project_id={project['id']}").json()
        self.assertFalse(invalid["ok"])
        self.assertTrue(any("哈希不一致" in p for p in invalid["problems"]))

    def test_06_archive_is_inside_backup_scope(self):
        response = client.get("/api/v1/backup/status")
        self.assertEqual(response.status_code, 200)
        self.assertIn("project_archive", response.json()["scopes"])
        project = _project()
        archived = _ingest(project["id"], _fixture(), category="01_source")
        backup = client.post("/api/v1/backup", json={"note": "archive scope test"})
        self.assertEqual(backup.status_code, 201, backup.text)
        manifest = json.loads((bc.BACKUP_ROOT / backup.json()["id"] / "manifest.json").read_text(encoding="utf-8"))
        paths = {item["path"] for item in manifest["files"]}
        expected = f"project_archive/{_folder_for(project['id']).name}/{archived['path']}"
        self.assertIn(expected, paths)

    def test_07_batch_reports_partial_failure(self):
        project = _project()
        good = _fixture()
        response = client.post("/api/v1/archive/projects/ingest-batch", json={
            "project_id": project["id"], "items": [
                {"source_path": good.relative_to(DATA_ROOT).as_posix(), "category": "03_character"},
                {"source_path": "../escape.txt", "category": "03_character"},
            ]})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual((data["succeeded"], data["failed"]), (1, 1))
        self.assertEqual(data["results"][1]["status"], "failed")

    def test_08_tree_sources_and_download(self):
        project = _project()
        source = _fixture()
        _ingest(project["id"], source)
        tree = client.get("/api/v1/archive/projects/tree", params={"project_id": project["id"], "with_hash": True})
        self.assertEqual(tree.status_code, 200)
        data = tree.json()
        files = [f for c in data["categories"] for f in c["files"]]
        self.assertTrue(any("sha256" in f for f in files))
        sources = client.get("/api/v1/archive/sources", params={"scope": "media_uploads", "limit": 30})
        self.assertEqual(sources.status_code, 200)
        self.assertTrue(any(x["path"] == source.relative_to(DATA_ROOT).as_posix() for x in sources.json()["files"]))
        zip_response = client.get("/api/v1/archive/projects/download", params={"project_id": project["id"]})
        self.assertEqual(zip_response.status_code, 200)
        self.assertEqual(zip_response.content[:2], b"PK")

    def test_09_existing_routes_still_work(self):
        self.assertEqual(client.get("/api/v1/health").json()["status"], "ok")
        self.assertIsInstance(client.get("/api/v1/projects").json()["items"], list)
        self.assertGreater(len(client.get("/api/v1/backup").json()["backups"]), 0)


if __name__ == "__main__":
    unittest.main()
