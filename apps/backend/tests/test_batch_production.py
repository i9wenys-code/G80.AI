"""批量生产队列回归测试：展开、并发、重试、取消、skipped 语义与路由兼容。

使用轻量替身，不触发真实 ComfyUI/TTS/FFmpeg；真实验证由端到端脚本完成。
"""
import json
import os
import tempfile
import unittest
import unittest.mock
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-batch-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import batch_production as bp
from app import full_episode as fe

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _batch_payload(count=2, projects=2, **extra):
    return {
        "name": "单测批次", "template_id": "six_shot_30s",
        "start_episode": 3, "count": count,
        "projects": [{"project_name": f"项目{chr(65 + i)}"} for i in range(projects)],
        "source_text": "真实原文", "archive": False,
        "auto_quality": False, "auto_backup": False,
        **extra,
    }


def _create_batch(**extra):
    response = client.post("/api/v1/batch-production/batches", json=_batch_payload(**extra))
    assert response.status_code == 200, response.text
    return response.json()


class BatchProductionTests(unittest.TestCase):
    def setUp(self):
        bp.init_tables()
        bp._STOP.set()
        with bp.connect() as con:
            con.execute("DELETE FROM batch_items")
            con.execute("DELETE FROM batch_runs")
        patcher = unittest.mock.patch.object(bp, "_ensure_scheduler")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(bp.save_config, dict(bp.DEFAULT_CONFIG))
        client.put("/api/v1/batch-production/scheduler", json={
            "enabled": False, "max_concurrent": 1, "max_retries": 1,
            "auto_quality": False, "auto_backup": False,
        })

    def test_01_config_bounds(self):
        r = client.put("/api/v1/batch-production/scheduler", json={"max_concurrent": 9})
        self.assertEqual(r.status_code, 400)
        r = client.put("/api/v1/batch-production/scheduler", json={"max_retries": -1})
        self.assertEqual(r.status_code, 400)
        r = client.put("/api/v1/batch-production/scheduler", json={"max_concurrent": 2, "auto_backup": False})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["config"]["max_concurrent"], 2)

    def test_02_batch_expands_projects_and_episodes(self):
        batch = _create_batch()
        self.assertEqual(batch["created_count"], 4)
        self.assertEqual([x["episode_name"] for x in batch["items"]],
                         ["第03集", "第04集", "第03集", "第04集"])
        detail = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        self.assertEqual(detail["summary"]["queued"], 4)
        for item in detail["items"]:
            job = fe._load_job(item["job_id"])
            self.assertEqual(job["status"], "queued")
            self.assertFalse(fe._ACTIVE.__contains__(item["job_id"]))
        with bp.connect() as con:
            rows = con.execute("SELECT COUNT(*) FROM episode_pipelines WHERE episode_name IN ('第03集','第04集')").fetchone()
        self.assertGreaterEqual(rows[0], 4)

    def test_03_voice_split_keeps_single_narration(self):
        self.assertEqual(bp._split_voice("一整段旁白", 6)[0], "一整段旁白")
        self.assertEqual(bp._split_voice("一整段旁白", 6)[1:], [""] * 5)
        parts = bp._split_voice("甲|乙|丙", 6)
        self.assertEqual(parts[:3], ["甲", "乙", "丙"])
        self.assertEqual(len(parts), 6)
        self.assertEqual(bp._split_voice("", 6), [""] * 6)

    def test_04_second_episode_does_not_reuse_template_voice(self):
        batch = _create_batch(count=2, projects=1, source_text="原文")
        detail = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        first = fe._load_job(detail["items"][0]["job_id"])
        second = fe._load_job(detail["items"][1]["job_id"])
        self.assertTrue(any(s["voice_text"] for s in first["spec"]["shots"]))
        self.assertFalse(any(s["voice_text"] for s in second["spec"]["shots"]))

    def test_05_concurrency_limits_running_jobs(self):
        client.put("/api/v1/batch-production/scheduler", json={"max_concurrent": 2})
        batch = _create_batch()
        started = []
        with unittest.mock.patch.object(fe, "start_job", side_effect=lambda jid: started.append(jid)), \
             unittest.mock.patch.object(bp, "_watch_item",
                                        side_effect=lambda b, i: bp._update_item(i["item_id"], status="succeeded")), \
             unittest.mock.patch.object(bp, "_backup_batch"):
            bp._tick()  # queued -> running，放行前两项
            self.assertEqual(len(started), 2)
            bp._tick()  # 前两项已完成，再放行两项
            self.assertEqual(len(started), 4)
            bp._tick()  # 后两项被判定完成
            detail = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
            self.assertEqual(detail["status"], "completed")
            self.assertEqual(detail["summary"]["succeeded"], 4)

    def test_06_failure_retries_then_fails_honestly(self):
        batch = _create_batch(projects=1, count=1)
        batch = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        item = batch["items"][0]
        def failed_job(_job_id):
            return {"status": "failed", "error": "真实生成失败", "shots": [],
                    "steps": [{"name": "mux", "status": "failed"}]}
        with unittest.mock.patch.object(fe, "_load_job", side_effect=failed_job), \
             unittest.mock.patch.object(fe, "_save"):
            bp._watch_item(batch, item)
            first = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()["items"][0]
            self.assertEqual(first["status"], "queued")
            self.assertEqual(first["attempts"], 1)
            self.assertIn("真实生成失败", first["error"])
            bp._watch_item(batch, first)
            second = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()["items"][0]
            self.assertEqual(second["status"], "failed")
            self.assertIn("真实生成失败", second["error"])

    def test_07_pause_cancel_and_retry_item(self):
        batch = _create_batch(projects=1, count=2)
        bid = batch["batch_id"]
        client.post(f"/api/v1/batch-production/batches/{bid}/pause")
        with unittest.mock.patch.object(fe, "start_job") as start:
            bp._tick()
            start.assert_not_called()
        client.post(f"/api/v1/batch-production/batches/{bid}/resume")
        client.post(f"/api/v1/batch-production/batches/{bid}/cancel")
        detail = client.get(f"/api/v1/batch-production/batches/{bid}").json()
        self.assertEqual(detail["status"], "cancelled")
        self.assertEqual(detail["summary"].get("skipped"), 2)
        item = detail["items"][0]
        with unittest.mock.patch.object(fe, "_load_job", return_value={"status": "queued", "shots": []}), \
             unittest.mock.patch.object(fe, "_save"):
            r = client.post(f"/api/v1/batch-production/batches/{bid}/items/{item['item_id']}/retry")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "queued")
        self.assertEqual(client.get(f"/api/v1/batch-production/batches/{bid}").json()["status"], "running")

    def test_08_pipeline_skipped_when_no_real_assets(self):
        batch = _create_batch(projects=1, count=1, source_text="真实原文")
        batch = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        item = batch["items"][0]
        job = {"status": "succeeded", "shots": [], "video_media_id": None,
               "voice_media_id": None, "archive": {}, "note": ""}
        with unittest.mock.patch.object(fe, "_load_job", return_value=job), \
             unittest.mock.patch.object(bp, "_quality_check",
                                        side_effect=RuntimeError("未执行质检")):
            bp._watch_item(batch, item)
        with bp.connect() as con:
            row = con.execute("SELECT stages,status FROM episode_pipelines WHERE id=?",
                              (item["pipeline_id"],)).fetchone()
        stages = {s["id"]: s["status"] for s in __import__("json").loads(row["stages"])}
        self.assertEqual(stages["story"], "completed")
        for sid in ("storyboard", "assets", "images", "videos", "voice", "quality", "publish"):
            self.assertEqual(stages[sid], "skipped", sid)
        self.assertEqual(row["status"], "partial")

    def test_09_partial_success_finishes_batch(self):
        batch = _create_batch(projects=1, count=2)
        bid = batch["batch_id"]
        items = client.get(f"/api/v1/batch-production/batches/{bid}").json()["items"]
        bp._update_item(items[0]["item_id"], status="succeeded")
        bp._update_item(items[1]["item_id"], status="failed", error="如失败")
        result = bp._refresh_batch(bid)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"]["failed"], 1)

    def test_10_prepare_job_is_not_started_until_released(self):
        rid = uuid.uuid4().hex[:8]
        job = fe.prepare_job(fe.FullEpisodeRequest(title="仅排队-" + rid))
        self.assertEqual(job["status"], "queued")
        self.assertNotIn(job["job_id"], fe._ACTIVE)
        with unittest.mock.patch.object(fe, "_execute_job") as execute:
            fe.start_job(job["job_id"])
            fe.start_job(job["job_id"])  # 幂等
        self.assertEqual(execute.call_count, 1)

    def test_12_archive_flag_uses_real_contract(self):
        batch = _create_batch(projects=1, count=1)
        batch = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        item = batch["items"][0]
        job = {"status": "succeeded", "shots": [], "video_media_id": "m",
               "voice_media_id": None, "note": "",
               "archive": {"status": "ok", "valid": True, "manifest_path": "x"}}
        with unittest.mock.patch.object(fe, "_load_job", return_value=job), \
             unittest.mock.patch.object(bp, "_quality_check", side_effect=RuntimeError("skip")):
            bp._watch_item(batch, item)
        current = client.get(f"/api/v1/batch-production/batches/{batch['batch_id']}").json()["items"][0]
        self.assertTrue(current["archive_ok"])
        self.assertTrue(current["result"]["archive_ok"])

    def test_13_backup_is_verified(self):
        batch = _create_batch(projects=1, count=1)
        batch = client.get("/api/v1/batch-production/batches/" + batch["batch_id"]).json()
        with unittest.mock.patch("app.backup_center.create_backup",
                                 return_value={"id": "bk-1"}), \
             unittest.mock.patch("app.backup_center.verify_backup",
                                 return_value={"ok": True, "problems": [], "checked_files": 3}):
            result = bp._backup_batch(batch)
        self.assertEqual(result, {"backup_id": "bk-1", "verified": True})
        current = client.get(f"/api/v1/batch-production/batches/{batch['batch_id']}").json()
        self.assertEqual(current["summary"]["backup_id"], "bk-1")
        self.assertTrue(current["summary"]["backup_verify"])

    def test_14_resync_repairs_derived_state_without_new_generation(self):
        batch = _create_batch(projects=1, count=1, auto_backup=False)
        bid = batch["batch_id"]
        item = client.get(f"/api/v1/batch-production/batches/{bid}").json()["items"][0]
        bp._update_item(item["item_id"], status="succeeded", archive_ok=0,
                        result=json.dumps({"archive_ok": False, "quality": {"review_id": "q-1"}}))
        job = {"status": "succeeded", "shots": [], "video_media_id": "m",
               "video_url": "/api/v1/media/m/file", "duration_sec": 30,
               "voice_media_id": None, "note": "",
               "archive": {"status": "ok", "valid": True, "manifest_path": "x"}}
        with unittest.mock.patch.object(fe, "_load_job", return_value=job), \
             unittest.mock.patch.object(fe, "start_job") as start:
            r = client.post(f"/api/v1/batch-production/batches/{bid}/resync")
        self.assertEqual(r.status_code, 200)
        current = r.json()["items"][0]
        self.assertTrue(current["archive_ok"])
        self.assertEqual(current["result"]["quality"]["review_id"], "q-1")
        start.assert_not_called()

    def test_11_legacy_routes_still_work(self):
        self.assertEqual(client.get("/api/v1/health").json()["status"], "ok")
        self.assertIn("items", client.get("/api/v1/episode-pipelines").json())
        self.assertIn("backup_count", client.get("/api/v1/backup/status").json())
        self.assertEqual(client.get("/api/v1/full-episode/templates").json()["count"], 2)


if __name__ == "__main__":
    unittest.main()
