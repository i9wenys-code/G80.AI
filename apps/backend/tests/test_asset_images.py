"""图片档案（A7）：每张图一条可审核、可锁定、可回溯的记录。

要点：
- 生成出来的图一律 pending，不能自动算「已审核」；
- 只有审核通过的图能锁定为正式资产，锁定后内容字段拒绝修改；
- 同一资产同一角度只有一张当前图，换当前图会取消旧的；
- 老库里的生成记录和封面 / 参考图能补成档案，且重复执行不产生重复行。
"""
import os
import tempfile
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-images-test-")

from fastapi.testclient import TestClient

from app.main import MEDIA_ROOT, app, connect  # noqa: I001
from app import asset_images, asset_portrait, pipeline_workflows, quick_test

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "图片档案" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _asset(pid: str, **over) -> dict:
    body = {
        "name": "温以宁", "asset_type": "character", "scope": "project", "project_id": pid,
        "code": "CH001", "summary": "女主，图书编辑",
        "attributes": {"identity": "女主，图书编辑"},
    }
    body.update(over)
    r = client.post("/api/v1/visual-assets", json=body)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _no_pipeline(monkeypatch) -> Path:
    folder = Path(tempfile.mkdtemp(prefix="80era-pipe-empty-"))
    monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
    return folder


def _generate(monkeypatch, aid: str, angle: str = "front", apply: str = "none") -> dict:
    monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
    _no_pipeline(monkeypatch)
    r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                    json={"mode": "local", "model_id": "local:x.json", "angle": angle, "apply": apply})
    assert r.status_code == 200, r.text
    return r.json()


def _images(**params) -> list[dict]:
    r = client.get("/api/v1/asset-images", params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"]


class TestGenerateRecords:
    def test_generated_image_is_recorded_as_pending(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        body = _generate(monkeypatch, asset["id"])
        image = body["image"]
        assert image["asset_id"] == asset["id"]
        assert image["source"] == "generate"
        assert image["review_status"] == "pending"
        assert image["locked"] is False
        assert image["is_current"] is False
        assert image["model_id"].startswith("local:")
        assert "温以宁" in image["prompt"]
        assert image["media_id"] == body["job"]["media_id"]
        assert [x["id"] for x in _images(asset_id=asset["id"])] == [image["id"]]

    def test_apply_cover_marks_image_current(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        body = _generate(monkeypatch, asset["id"], apply="cover")
        images = _images(asset_id=asset["id"])
        assert len(images) == 1
        assert images[0]["is_current"] is True
        assert body["job"]["applied"] == "cover"

    def test_ref_apply_does_not_change_cover(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        _generate(monkeypatch, asset["id"], apply="cover")
        _generate(monkeypatch, asset["id"], angle="side", apply="ref")
        images = {x["role"]: x for x in _images(asset_id=asset["id"])}
        assert images["front"]["is_current"] is True
        # 参考图不改封面：一个资产只有一张当前图
        assert images["side"]["is_current"] is False
        assert len(_images(asset_id=asset["id"])) == 2

    def test_new_cover_replaces_previous_current(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        _generate(monkeypatch, asset["id"], apply="cover")
        _generate(monkeypatch, asset["id"], angle="side", apply="cover")
        images = _images(asset_id=asset["id"])
        assert len(images) == 2
        current = [x for x in images if x["is_current"]]
        assert len(current) == 1
        assert current[0]["role"] == "side"


class TestReviewAndLock:
    def test_pending_cannot_be_locked(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"locked": True})
        assert r.status_code == 409
        assert "审核通过" in r.json()["detail"]

    def test_approved_then_locked(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": "approved"})
        assert r.status_code == 200
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"locked": True})
        assert r.status_code == 200
        assert r.json()["image"]["locked"] is True

    def test_approve_and_lock_in_one_call(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        r = client.patch(f"/api/v1/asset-images/{image['id']}",
                         json={"review_status": "approved", "locked": True})
        assert r.status_code == 200, r.text
        assert r.json()["image"]["locked"] is True

    def test_locked_image_refuses_edits(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": "approved", "locked": True})
        for body in ({"note": "改一下"}, {"review_status": "rejected"}, {"episode": "第3集"}):
            r = client.patch(f"/api/v1/asset-images/{image['id']}", json=body)
            assert r.status_code == 409, body
        # 解锁是唯一允许的动作
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"locked": False})
        assert r.status_code == 200
        assert r.json()["image"]["locked"] is False

    def test_unapproved_cannot_be_current(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"is_current": True})
        assert r.status_code == 409
        assert "审核通过" in r.json()["detail"]

    def test_locked_image_cannot_be_deleted(self, monkeypatch):
        pid = _project()
        image = _generate(monkeypatch, _asset(pid)["id"])["image"]
        client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": "approved", "locked": True})
        r = client.delete(f"/api/v1/asset-images/{image['id']}")
        assert r.status_code == 409
        client.patch(f"/api/v1/asset-images/{image['id']}", json={"locked": False})
        assert client.delete(f"/api/v1/asset-images/{image['id']}").status_code == 200


class TestAssetLockSync:
    def test_locking_asset_locks_current_image_only(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        _generate(monkeypatch, asset["id"], apply="cover")
        candidate = _generate(monkeypatch, asset["id"], angle="side")["image"]
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"status": "locked"})
        images = {x["id"]: x for x in _images(asset_id=asset["id"])}
        current = [x for x in images.values() if x["is_current"]][0]
        assert current["locked"] is True and current["review_status"] == "approved"
        assert images[candidate["id"]]["locked"] is False


class TestManualRecords:
    def test_record_existing_media_and_reject_duplicate(self):
        pid = _project()
        asset = _asset(pid)
        media_id = "m-" + uuid.uuid4().hex[:8]
        with connect() as con:
            con.execute(
                "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (media_id, "a.png", "x-" + media_id + ".png", "image/png", 3, "upload", "2026-01-01T00:00:00"),
            )
        body = {"url": "/media/x-" + media_id + ".png", "asset_type": "character",
                "asset_id": asset["id"], "project_id": pid, "media_id": media_id, "role": "front"}
        r = client.post("/api/v1/asset-images", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["image"]["review_status"] == "pending"
        r = client.post("/api/v1/asset-images", json=body)
        assert r.status_code == 409

    def test_unknown_asset_is_rejected(self):
        r = client.post("/api/v1/asset-images", json={
            "url": "/media/none.png", "asset_type": "character", "asset_id": "va-missing"})
        assert r.status_code == 404

    def test_bad_asset_type_is_rejected(self):
        r = client.post("/api/v1/asset-images", json={"url": "/media/none.png", "asset_type": "banana"})
        assert r.status_code == 400

    def test_summary_counts_only_real_rows(self):
        pid = _project()
        _asset(pid)
        media_id = "m-" + uuid.uuid4().hex[:8]
        with connect() as con:
            con.execute(
                "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (media_id, "b.png", "y-" + media_id + ".png", "image/png", 3, "upload", "2026-01-01T00:00:00"),
            )
        rec = client.post("/api/v1/asset-images", json={
            "url": "/media/y-" + media_id + ".png", "asset_type": "scene",
            "project_id": pid, "media_id": media_id, "subject_name": "教室"}).json()["image"]
        client.patch(f"/api/v1/asset-images/{rec['id']}", json={"review_status": "approved"})
        data = client.get("/api/v1/asset-images/summary", params={"project_id": pid}).json()
        assert data["by_type"]["scene"]["total"] == 1
        assert data["by_type"]["scene"]["approved"] == 1
        assert data["by_type"]["character"]["total"] == 0


class TestBackfill:
    def test_asset_refs_are_backfilled_once(self, monkeypatch):
        pid = _project()
        aid = _asset(pid)["id"]
        url = "/media/" + _write_media("ref-front.png")
        client.patch(f"/api/v1/visual-assets/{aid}", json={"cover_url": url})
        with client.stream("GET", "/api/v1/asset-images") as _:  # 确保表已建
            pass
        first = asset_images.backfill_asset_refs()
        second = asset_images.backfill_asset_refs()
        assert first >= 1
        assert second == 0
        rows = _images(asset_id=aid)
        assert any(x["url"] == url for x in rows)
        assert all(x["source"] == "upload" for x in rows if x["url"] == url)


class TestRollback:
    """回滚到上一版：审核过的旧图能重新当封面，正式图锁着也不拦。"""

    def _two_versions(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        first = _generate(monkeypatch, asset["id"], apply="cover")["image"]
        second = _generate(monkeypatch, asset["id"], angle="side", apply="cover")["image"]
        for image in (first, second):
            client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": "approved"})
        return asset, first, second

    def test_rollback_switches_current_image(self, monkeypatch):
        asset, first, second = self._two_versions(monkeypatch)
        r = client.post(f"/api/v1/asset-images/{first['id']}/rollback")
        assert r.status_code == 200, r.text
        assert r.json()["changed"] is True
        images = {x["id"]: x for x in _images(asset_id=asset["id"])}
        assert images[first["id"]]["is_current"] is True
        assert images[second["id"]]["is_current"] is False

    def test_rollback_can_restore_a_locked_image(self, monkeypatch):
        """锁定后回滚走：正式图可以再次当封面，普通 PATCH 这条路是拒绝的。"""
        asset, first, second = self._two_versions(monkeypatch)
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"status": "locked"})
        locked_current = [x for x in _images(asset_id=asset["id"]) if x["is_current"]][0]
        assert locked_current["id"] == second["id"] and locked_current["locked"] is True
        # 先回滚到上一版：旧封面失去「当前」，但保持锁定、不删
        assert client.post(f"/api/v1/asset-images/{first['id']}/rollback").status_code == 200
        images = {x["id"]: x for x in _images(asset_id=asset["id"])}
        assert images[first["id"]]["is_current"] is True
        assert images[second["id"]]["is_current"] is False
        assert images[second["id"]]["locked"] is True
        # 再回到锁定那一版：PATCH 拒绝，回滚接口允许
        assert client.patch(f"/api/v1/asset-images/{second['id']}",
                            json={"is_current": True}).status_code == 409
        r = client.post(f"/api/v1/asset-images/{second['id']}/rollback")
        assert r.status_code == 200, r.text
        assert r.json()["image"]["is_current"] is True
        assert r.json()["image"]["locked"] is True

    def test_rollback_to_pending_is_rejected(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        _generate(monkeypatch, asset["id"], apply="cover")
        draft = _generate(monkeypatch, asset["id"], angle="side")["image"]
        r = client.post(f"/api/v1/asset-images/{draft['id']}/rollback")
        assert r.status_code == 409
        assert "审核通过" in r.json()["detail"]

    def test_rollback_to_current_is_noop(self, monkeypatch):
        asset, first, second = self._two_versions(monkeypatch)
        assert client.post(f"/api/v1/asset-images/{first['id']}/rollback").json()["changed"] is True
        r = client.post(f"/api/v1/asset-images/{first['id']}/rollback")
        assert r.json()["changed"] is False
        assert len([x for x in _images(asset_id=asset["id"]) if x["is_current"]]) == 1
        assert second["id"]

    def test_rollback_without_asset_is_rejected(self):
        pid = _project()
        mid = _write_media("loose-" + uuid.uuid4().hex[:6] + ".png")
        rec = client.post("/api/v1/asset-images", json={
            "url": "/media/" + mid, "asset_type": "scene", "project_id": pid, "media_id": mid}).json()["image"]
        client.patch(f"/api/v1/asset-images/{rec['id']}", json={"review_status": "approved"})
        r = client.post(f"/api/v1/asset-images/{rec['id']}/rollback")
        assert r.status_code == 409
        assert "没有挂在资产上" in r.json()["detail"]


def _write_media(name: str) -> str:
    target = Path(MEDIA_ROOT) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG)
    with connect() as con:
        if not con.execute("SELECT 1 FROM media_assets WHERE stored_name=?", (name,)).fetchone():
            con.execute(
                "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                ("m-" + uuid.uuid4().hex[:8], name, name, "image/png", len(PNG), "upload", "2026-01-01T00:00:00"),
            )
    return name
