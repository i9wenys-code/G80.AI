"""缺图批量补图：候选筛选、建单校验、串行执行、取消、重启恢复。

重点不是「能跑」，而是几条不能退让的规则：
- 待审核 / 已锁定的资产不参与批量，原因要写明白；
- 生成出来的图一律 pending，批量不替人审核；
- 取消只掐还没开始的项，正在跑的那张结果照实收下；
- 工作台重启时跑了一半的项标「结果未知」，不假装成功。
"""
import os
import tempfile
import unittest
import unittest.mock
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-aib-test-")

from fastapi.testclient import TestClient

from app.main import MEDIA_ROOT, app, connect  # noqa: I001
from app import asset_image_batches as aib
from app import asset_portrait, pipeline_workflows

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "补图" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _asset(pid: str, name: str = "温以宁", asset_type: str = "character", **over) -> dict:
    body = {"name": name, "asset_type": asset_type, "scope": "project", "project_id": pid,
            "code": "", "summary": "", "attributes": {}}
    body.update(over)
    r = client.post("/api/v1/visual-assets", json=body)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _fake_models(local_ok: bool = True):
    return {
        "local": [{"id": "local:x.json", "label": "x", "available": local_ok,
                   "reason": "" if local_ok else "ComfyUI 未启动"}],
        "cloud": [{"id": "cloud:openai", "label": "OpenAI", "available": True}],
        "comfy_note": "" if local_ok else "连不上 ComfyUI",
    }


def _create(payload: dict) -> dict:
    r = client.post("/api/v1/asset-image-batches", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _run_tick() -> None:
    aib._tick()


def _detail(bid: str) -> dict:
    r = client.get(f"/api/v1/asset-image-batches/{bid}")
    assert r.status_code == 200, r.text
    return r.json()


class BatchTestBase(unittest.TestCase):
    def setUp(self):
        aib.init_tables()
        aib._STOP.set()
        with aib.connect() as con:
            con.execute("DELETE FROM asset_image_batch_items")
            con.execute("DELETE FROM asset_image_batches")
        patcher = unittest.mock.patch.object(aib, "_ensure_scheduler")
        patcher.start()
        self.addCleanup(patcher.stop)
        models = unittest.mock.patch.object(aib, "_resolve_model", lambda m, i: (i or "local:x.json", "x", True))
        models.start()
        self.addCleanup(models.stop)
        gen = unittest.mock.patch.object(asset_portrait, "generate", self._generate)
        gen.start()
        self.addCleanup(gen.stop)
        self.generated: list[tuple[str, str]] = []

    def _generate(self, asset_id: str, body) -> dict:
        self.generated.append((asset_id, body.angle))
        if getattr(self, "fail_assets", None) and asset_id in self.fail_assets:
            from fastapi import HTTPException
            raise HTTPException(500, "ComfyUI 返回空结果")
        return {"image": {"id": "img-" + uuid.uuid4().hex[:6], "url": "/media/x.png", "review_status": "pending"}}


class TestEligible(BatchTestBase):
    def test_asset_without_image_is_eligible(self):
        pid = _project()
        _asset(pid)
        data = client.get("/api/v1/asset-image-batches/eligible", params={"project_id": pid}).json()
        assert data["eligible"] == 1
        assert data["items"][0]["eligible"] is True

    def test_pending_and_locked_are_skipped_with_reason(self):
        pid = _project()
        pending = _asset(pid, "有待审核")
        locked = _asset(pid, "已锁定")
        free = _asset(pid, "可补")
        from app import asset_images
        asset_images.record_image(url="/media/a.png", asset_type="character", asset_id=pending["id"],
                                  project_id=pid, media_id="m-" + uuid.uuid4().hex[:6])
        client.patch(f"/api/v1/visual-assets/{locked['id']}", json={"status": "locked"})
        data = client.get("/api/v1/asset-image-batches/eligible", params={"project_id": pid}).json()
        by_name = {x["name"]: x for x in data["items"]}
        assert by_name["有待审核"]["eligible"] is False
        assert "待审核" in by_name["有待审核"]["reason"]
        assert by_name["已锁定"]["eligible"] is False
        assert "锁定" in by_name["已锁定"]["reason"]
        assert by_name["可补"]["eligible"] is True
        assert data["eligible"] == 1

    def test_include_pending_allows_reroll_but_locked_still_skipped(self):
        pid = _project()
        pending = _asset(pid, "有待审核")
        locked = _asset(pid, "已锁定")
        from app import asset_images
        asset_images.record_image(url="/media/b.png", asset_type="character", asset_id=pending["id"],
                                  project_id=pid, media_id="m-" + uuid.uuid4().hex[:6])
        client.patch(f"/api/v1/visual-assets/{locked['id']}", json={"status": "locked"})
        data = client.get("/api/v1/asset-image-batches/eligible",
                          params={"project_id": pid, "include_pending": True}).json()
        by_name = {x["name"]: x for x in data["items"]}
        assert by_name["有待审核"]["eligible"] is True
        assert by_name["已锁定"]["eligible"] is False


class TestCreate(BatchTestBase):
    def test_create_expands_assets_times_angles(self):
        pid = _project()
        _asset(pid, "甲")
        _asset(pid, "乙")
        data = _create({"project_id": pid, "angles": ["front", "side"], "model_id": "local:x.json"})
        assert data["summary"]["total"] == 4
        assert data["summary"]["queued"] == 4
        assert data["batch"]["status"] == "queued"
        assert data["batch"]["total"] == 4

    def test_create_rejects_bad_angle(self):
        pid = _project()
        _asset(pid)
        r = client.post("/api/v1/asset-image-batches",
                        json={"project_id": pid, "angles": ["back"], "model_id": "local:x.json"})
        assert r.status_code == 400
        assert "正面" in r.json()["detail"]

    def test_create_rejects_cloud_without_confirm(self):
        pid = _project()
        _asset(pid)
        r = client.post("/api/v1/asset-image-batches",
                        json={"project_id": pid, "mode": "cloud", "model_id": "cloud:openai"})
        assert r.status_code == 400
        assert "计费" in r.json()["detail"]

    def test_create_400_when_nothing_eligible(self):
        pid = _project()
        locked = _asset(pid, "已锁定")
        client.patch(f"/api/v1/visual-assets/{locked['id']}", json={"status": "locked"})
        r = client.post("/api/v1/asset-image-batches",
                        json={"project_id": pid, "model_id": "local:x.json"})
        assert r.status_code == 400
        assert "锁定" in r.json()["detail"]

    def test_create_unknown_project_404(self):
        r = client.post("/api/v1/asset-image-batches",
                        json={"project_id": "nope", "model_id": "local:x.json"})
        assert r.status_code == 404

    def test_no_model_available_is_refused(self):
        with unittest.mock.patch.object(aib, "_resolve_model",
                                        lambda m, i: ("", "没有可用的本地生图模型：连不上 ComfyUI", False)):
            pid = _project()
            _asset(pid)
            r = client.post("/api/v1/asset-image-batches", json={"project_id": pid})
            assert r.status_code == 400
            assert "ComfyUI" in r.json()["detail"]


class TestExecution(BatchTestBase):
    def test_serial_execution_marks_succeeded(self):
        pid = _project()
        a = _asset(pid, "甲")
        b = _asset(pid, "乙")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        detail = _detail(data["batch"]["id"])
        assert detail["batch"]["status"] == "completed"
        assert detail["summary"]["succeeded"] == 2
        # 顺序按资产类型 + 名称排，不保证与建单顺序一致；这里只核对「两个都真跑过」
        assert sorted(x[0] for x in self.generated) == sorted([a["id"], b["id"]])

    def test_failure_is_recorded_and_batch_still_completes(self):
        pid = _project()
        bad = _asset(pid, "会失败")
        _asset(pid, "没问题")
        self.fail_assets = {bad["id"]}
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        detail = _detail(data["batch"]["id"])
        assert detail["summary"]["succeeded"] == 1
        assert detail["summary"]["failed"] == 1
        failed = next(x for x in detail["items"] if x["status"] == "failed")
        assert "ComfyUI 返回空结果" in failed["error"]
        assert detail["batch"]["status"] == "completed"

    def test_all_failed_batch_is_failed(self):
        pid = _project()
        a = _asset(pid, "甲")
        self.fail_assets = {a["id"]}
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        detail = _detail(data["batch"]["id"])
        assert detail["batch"]["status"] == "failed"
        assert detail["summary"]["failed"] == 1

    def test_gpu_busy_requeues_item_and_pauses_batch(self):
        pid = _project()
        a = _asset(pid, "甲")
        calls = {"n": 0}

        def busy_once(asset_id, body):
            calls["n"] += 1
            if calls["n"] == 1:
                from fastapi import HTTPException
                raise HTTPException(409, "本机GPU正由其他工作台任务使用：整集生产；请等待，不会自动改用云端。")
            return {"image": {"id": "img", "url": "/media/x.png"}}

        with unittest.mock.patch.object(asset_portrait, "generate", busy_once):
            data = _create({"project_id": pid, "model_id": "local:x.json"})
            _run_tick()
            detail = _detail(data["batch"]["id"])
            assert detail["batch"]["status"] == "queued"
            assert "等待本机 GPU" in detail["batch"]["note"]
            assert detail["items"][0]["status"] == "queued"
            assert detail["items"][0]["attempts"] == 1
            _run_tick()  # 第二次不再被占用，应当跑完
            detail = _detail(data["batch"]["id"])
            assert detail["batch"]["status"] == "completed"
            assert detail["summary"]["succeeded"] == 1
        assert a["id"]

    def test_cancel_marks_queued_items(self):
        pid = _project()
        _asset(pid, "甲")
        _asset(pid, "乙")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        r = client.post(f"/api/v1/asset-image-batches/{data['batch']['id']}/cancel")
        assert r.status_code == 200, r.text
        detail = r.json()
        assert detail["batch"]["status"] == "cancelled"
        assert detail["summary"]["cancelled"] == 2
        _run_tick()  # 取消后调度器不应再推进
        assert _detail(data["batch"]["id"])["summary"]["succeeded"] == 0

    def test_cancel_after_finish_is_400(self):
        pid = _project()
        _asset(pid, "甲")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        r = client.post(f"/api/v1/asset-image-batches/{data['batch']['id']}/cancel")
        assert r.status_code == 400

    def test_retry_failed_requeues_only_failed(self):
        pid = _project()
        bad = _asset(pid, "会失败")
        _asset(pid, "没问题")
        self.fail_assets = {bad["id"]}
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        self.fail_assets = set()
        r = client.post(f"/api/v1/asset-image-batches/{data['batch']['id']}/retry-failed")
        assert r.status_code == 200, r.text
        assert r.json()["batch"]["status"] == "queued"
        assert r.json()["summary"]["queued"] == 1
        _run_tick()
        detail = _detail(data["batch"]["id"])
        assert detail["summary"]["succeeded"] == 2
        assert detail["summary"]["failed"] == 0

    def test_retry_without_failure_is_400(self):
        pid = _project()
        _asset(pid, "甲")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        assert client.post(f"/api/v1/asset-image-batches/{data['batch']['id']}/retry-failed").status_code == 400


class TestRecovery(BatchTestBase):
    def test_interrupted_running_item_is_marked_unknown(self):
        pid = _project()
        _asset(pid, "甲")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        bid = data["batch"]["id"]
        # 模拟进程在执行中被杀：批次 running，一项 running，没有 finished_at
        with aib.connect() as con:
            con.execute("UPDATE asset_image_batches SET status='running' WHERE id=?", (bid,))
            con.execute("UPDATE asset_image_batch_items SET status='running' WHERE batch_id=?", (bid,))
        assert aib.recover_interrupted() >= 1
        detail = _detail(bid)
        item = detail["items"][0]
        assert item["status"] == "failed"
        assert "无法确认" in item["error"]
        assert detail["batch"]["status"] == "queued"
        assert "中断" in detail["batch"]["note"]

    def test_recover_leaves_finished_batches_alone(self):
        pid = _project()
        _asset(pid, "甲")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        _run_tick()
        aib.recover_interrupted()
        assert _detail(data["batch"]["id"])["batch"]["status"] == "completed"


class TestRealGeneratePath(unittest.TestCase):
    """不用替身跑一次真链路：批量调到的就是单张生成，产物必须落档案且 pending。"""

    def setUp(self):
        aib.init_tables()
        aib._STOP.set()
        with aib.connect() as con:
            con.execute("DELETE FROM asset_image_batch_items")
            con.execute("DELETE FROM asset_image_batches")
        for target, value in ((aib, "_ensure_scheduler"),):
            p = unittest.mock.patch.object(target, value)
            p.start()
            self.addCleanup(p.stop)
        p = unittest.mock.patch.object(aib, "_resolve_model", lambda m, i: ("local:x.json", "x", True))
        p.start()
        self.addCleanup(p.stop)
        folder = Path(tempfile.mkdtemp(prefix="80era-aib-pipe-"))
        for target, name, value in (
                (pipeline_workflows, "candidate_dirs", lambda: [folder]),
                (asset_portrait, "_local_generate", lambda *a, **k: PNG)):
            p = unittest.mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_generated_image_is_pending_in_archive(self):
        pid = _project()
        asset = _asset(pid, "真链路")
        data = _create({"project_id": pid, "model_id": "local:x.json"})
        aib._tick()
        detail = _detail(data["batch"]["id"])
        assert detail["summary"]["succeeded"] == 1, detail
        with connect() as con:
            row = con.execute("SELECT * FROM asset_images WHERE asset_id=? AND source='generate'",
                              (asset["id"],)).fetchone()
        assert row, "批量生成没有写进图片档案"
        assert row["review_status"] == "pending", "批量生成不允许替人审核"
        assert row["project_id"] == pid


class TestSharedAssets(BatchTestBase):
    def test_referenced_global_asset_is_skipped(self):
        """引用的全局资产在原作品里已经有图，在本作品重抽只会多一套。"""
        owner = _project()
        pid = _project()
        shared = _asset(owner, "全局主角", asset_type="character", scope="global", project_id=None)
        with connect() as con:
            con.execute("INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at)"
                        " VALUES(?,?,?)", (pid, shared["id"], "2026-01-01T00:00:00"))
        data = client.get("/api/v1/asset-image-batches/eligible", params={"project_id": pid}).json()
        item = next(x for x in data["items"] if x["asset_id"] == shared["id"])
        assert item["eligible"] is False
        assert "全局共享资产" in item["reason"]
        # 显式勾选也不能补：跳过是规则，不是默认值
        r = client.post("/api/v1/asset-image-batches",
                        json={"project_id": pid, "asset_ids": [shared["id"]], "model_id": "local:x.json"})
        assert r.status_code == 400
        assert "全局共享资产" in r.json()["detail"]


class TestIsolation(unittest.TestCase):
    def test_other_projects_assets_are_not_picked(self):
        """跨作品不能串：候选只来自本项目。"""
        aib.init_tables()
        p = unittest.mock.patch.object(aib, "_ensure_scheduler")
        p.start()
        self.addCleanup(p.stop)
        pid1, pid2 = _project(), _project()
        _asset(pid1, "甲项目角色")
        _asset(pid2, "乙项目角色")
        items = client.get("/api/v1/asset-image-batches/eligible", params={"project_id": pid1}).json()["items"]
        assert [x["name"] for x in items] == ["甲项目角色"]
