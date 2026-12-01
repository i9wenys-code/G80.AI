"""当前图一致性：档案里的「当前图」必须同时是资产封面和参考组里的那张。

之前的问题是三处各说各话：`asset_images.is_current` 换了、资产卡封面没换、
生成时注入的参考图也没换。这里把三条路径（PATCH 设为当前 / 回滚 / 生成后应用）
都钉到同一份结果上，并保证老数据（没有档案）仍按 attributes 解析。
"""
import os
import tempfile
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-current-image-test-")

from fastapi.testclient import TestClient

from app.main import MEDIA_ROOT, app, connect  # noqa: I001
from app import asset_images, asset_portrait, pipeline_workflows, visual_assets as va

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "当前图" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _asset(pid: str, **over) -> dict:
    body = {"name": "林知夏", "asset_type": "character", "scope": "project",
            "project_id": pid, "code": "CH001", "summary": "女主", "attributes": {}}
    body.update(over)
    r = client.post("/api/v1/visual-assets", json=body)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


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


def _image(aid: str, pid: str, name: str, role: str = "front", review: str = "approved") -> dict:
    """登记一张图并直接定审核状态（走真实接口，不绕过表）。"""
    stored = _write_media(name)
    with connect() as con:
        media_id = con.execute("SELECT id FROM media_assets WHERE stored_name=?", (stored,)).fetchone()["id"]
    r = client.post("/api/v1/asset-images", json={
        "url": "/media/" + stored, "asset_type": "character", "asset_id": aid,
        "project_id": pid, "media_id": media_id, "role": role})
    assert r.status_code == 200, r.text
    image = r.json()["image"]
    if review != "pending":
        r = client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": review})
        assert r.status_code == 200, r.text
        image = r.json()["image"]
    return image


def _generate(monkeypatch, aid: str, angle: str = "front", apply: str = "cover") -> dict:
    monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
    folder = Path(tempfile.mkdtemp(prefix="80era-pipe-empty-"))
    monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
    r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                    json={"mode": "local", "model_id": "local:x.json", "angle": angle, "apply": apply})
    assert r.status_code == 200, r.text
    return r.json()


def _asset_row(aid: str) -> dict:
    r = client.get(f"/api/v1/visual-assets/{aid}")
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _items(aid: str) -> list[dict]:
    r = client.get("/api/v1/asset-images", params={"asset_id": aid})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _current(aid: str) -> list[str]:
    return [x["url"] for x in _items(aid) if x["is_current"]]


def _refs(aid: str) -> list[dict]:
    with connect() as con:
        asset = con.execute("SELECT * FROM visual_assets WHERE id=?", (aid,)).fetchone()
        return va.reference_images(None, asset)


class TestRollbackMovesCover:
    def test_rollback_points_cover_at_the_chosen_version(self):
        pid = _project()
        asset = _asset(pid)
        first = _image(asset["id"], pid, "r1.png")
        second = _image(asset["id"], pid, "r2.png")
        # 先把封面指到第二张（模拟「生成后应用」之前的状态）
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"cover_url": second["url"]})
        before = _asset_row(asset["id"])
        r = client.post(f"/api/v1/asset-images/{first['id']}/rollback")
        assert r.status_code == 200, r.text
        assert r.json()["changed"] is True
        after = _asset_row(asset["id"])
        assert after["cover_url"] == first["url"]
        # 回滚要记版本：钉在旧版本上的镜头绑定不能悄悄换图
        assert after["version_no"] == before["version_no"] + 1
        assert _current(asset["id"]) == [first["url"]]

    def test_rollback_swaps_same_angle_reference_slot(self):
        pid = _project()
        asset = _asset(pid, attributes={"ref_images": [{"url": "/media/old-front.png", "angle": "正面"}]})
        fresh = _image(asset["id"], pid, "new-front.png", role="front")
        r = client.post(f"/api/v1/asset-images/{fresh['id']}/rollback")
        assert r.status_code == 200, r.text
        row = _asset_row(asset["id"])
        assert row["cover_url"] == fresh["url"]
        urls = [x["url"] for x in row["attributes"]["ref_images"]]
        assert fresh["url"] in urls
        # 同角度只留一张：旧正面被替换，不是两张都留在组里
        assert "/media/old-front.png" not in urls
        assert len(urls) == 1

    def test_rollback_twice_does_not_add_versions(self):
        pid = _project()
        asset = _asset(pid)
        first = _image(asset["id"], pid, "t1.png")
        second = _image(asset["id"], pid, "t2.png")
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"cover_url": second["url"]})
        assert client.post(f"/api/v1/asset-images/{first['id']}/rollback").json()["changed"] is True
        version = _asset_row(asset["id"])["version_no"]
        again = client.post(f"/api/v1/asset-images/{first['id']}/rollback").json()
        assert again["changed"] is False
        assert _asset_row(asset["id"])["version_no"] == version

    def test_rollback_on_locked_asset_moves_cover_without_unlocking(self):
        pid = _project()
        asset = _asset(pid)
        first = _image(asset["id"], pid, "l1.png")
        second = _image(asset["id"], pid, "l2.png")
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"cover_url": second["url"]})
        client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"status": "locked"})
        r = client.post(f"/api/v1/asset-images/{first['id']}/rollback")
        assert r.status_code == 200, r.text
        row = _asset_row(asset["id"])
        assert row["cover_url"] == first["url"]
        assert row["status"] == "locked"


class TestPatchCurrentMovesCover:
    def test_set_current_updates_asset_cover(self):
        pid = _project()
        asset = _asset(pid)
        first = _image(asset["id"], pid, "p1.png")
        second = _image(asset["id"], pid, "p2.png")
        r = client.patch(f"/api/v1/asset-images/{second['id']}", json={"is_current": True})
        assert r.status_code == 200, r.text
        assert _asset_row(asset["id"])["cover_url"] == second["url"]
        assert _current(asset["id"]) == [second["url"]]
        # 再换回第一张：封面要跟着回来，不是只改档案标签
        r = client.patch(f"/api/v1/asset-images/{first['id']}", json={"is_current": True})
        assert r.status_code == 200, r.text
        assert _asset_row(asset["id"])["cover_url"] == first["url"]
        assert _current(asset["id"]) == [first["url"]]


class TestGenerateApplyMovesCover:
    def test_apply_cover_updates_cover_and_no_extra_version(self, monkeypatch):
        pid = _project()
        asset = _asset(pid)
        body = _generate(monkeypatch, asset["id"], apply="cover")
        row = _asset_row(asset["id"])
        assert row["cover_url"] == body["job"]["url"]
        # 生成应用本身已经写了一版；档案那边不能因为「指向同一张图」再写一版
        assert row["version_no"] == 2


class TestReferenceFallback:
    def test_archive_supplies_reference_group_when_attributes_empty(self):
        pid = _project()
        asset = _asset(pid)
        front = _image(asset["id"], pid, "a-front.png", role="front")
        side = _image(asset["id"], pid, "a-side.png", role="side")
        quarter = _image(asset["id"], pid, "a-q.png", role="three_quarter")
        refs = _refs(asset["id"])
        assert [x["angle"] for x in refs] == ["front", "three_quarter", "side"]
        assert [x["url"] for x in refs] == [front["url"], quarter["url"], side["url"]]

    def test_pending_archive_images_are_not_injected(self):
        pid = _project()
        asset = _asset(pid)
        _image(asset["id"], pid, "p-front.png", role="front", review="pending")
        assert _refs(asset["id"]) == []

    def test_attributes_win_over_archive(self):
        pid = _project()
        asset = _asset(pid, attributes={"ref_images": [{"url": "/media/manual.png", "angle": "正面"}]})
        _image(asset["id"], pid, "z-front.png", role="front")
        refs = _refs(asset["id"])
        assert [x["url"] for x in refs] == ["/media/manual.png"]

    def test_old_asset_without_archive_still_resolves(self):
        pid = _project()
        asset = _asset(pid, attributes={"ref_images": [{"url": "/media/legacy.png", "angle": "侧面"}]})
        refs = _refs(asset["id"])
        assert [x["url"] for x in refs] == ["/media/legacy.png"]


class TestArchivePickRules:
    def test_locked_image_counts_as_usable(self):
        pid = _project()
        asset = _asset(pid)
        image = _image(asset["id"], pid, "lock-front.png", role="front")
        client.patch(f"/api/v1/asset-images/{image['id']}", json={"locked": True})
        assert [x["url"] for x in _refs(asset["id"])] == [image["url"]]

    def test_current_image_wins_inside_same_angle(self):
        pid = _project()
        asset = _asset(pid)
        old = _image(asset["id"], pid, "v-front-1.png", role="front")
        new = _image(asset["id"], pid, "v-front-2.png", role="front")
        # 两张都通过；把旧的那张设为当前
        client.patch(f"/api/v1/asset-images/{old['id']}", json={"is_current": True})
        assert [x["url"] for x in _refs(asset["id"])] == [old["url"]]
        client.patch(f"/api/v1/asset-images/{new['id']}", json={"is_current": True})
        assert [x["url"] for x in _refs(asset["id"])] == [new["url"]]
        assert asset_images.sync_from_asset(asset["id"]) == 0
