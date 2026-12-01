"""视觉资产库接口测试：两级资产、不可覆盖版本、锁定保护、引用、提升与绑定。"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-visual-assets-test-")

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "资产库测试" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _create(name="温以宁", **kwargs) -> dict:
    payload = {"name": name, "asset_type": "character", **kwargs}
    r = client.post("/api/v1/visual-assets", json=payload)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def test_project_asset_requires_project():
    r = client.post("/api/v1/visual-assets", json={"name": "无项目角色", "scope": "project"})
    assert r.status_code == 400
    assert "project_id" in r.json()["detail"]


def test_create_project_asset_has_v1_and_ref():
    project = _project()
    asset = _create(scope="project", project_id=project["id"], summary="女主，图书编辑")
    assert asset["version_no"] == 1
    assert asset["is_global"] is False

    detail = client.get(f"/api/v1/visual-assets/{asset['id']}").json()
    assert [v["version_no"] for v in detail["versions"]] == [1]
    assert detail["versions"][0]["snapshot"]["name"] == "温以宁"
    # 项目自有资产自动归属当前项目
    assert [p["project_id"] for p in detail["usage"]["projects"]] == [project["id"]]


def test_global_asset_ignores_project_and_can_be_refed():
    project = _project()
    asset = _create(scope="global", project_id=project["id"], asset_type="scene")
    assert asset["project_id"] is None
    assert asset["is_global"] is True

    r = client.post(f"/api/v1/visual-assets/{asset['id']}/refs", json={"project_id": project["id"]})
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/v1/visual-assets/{asset['id']}").json()
    assert len(detail["usage"]["projects"]) == 1

    r = client.delete(f"/api/v1/visual-assets/{asset['id']}/refs/{project['id']}")
    assert r.status_code == 200
    assert client.get(f"/api/v1/visual-assets/{asset['id']}").json()["usage"]["projects"] == []


def test_content_change_creates_new_version():
    project = _project()
    asset = _create(scope="project", project_id=project["id"])
    r = client.patch(
        f"/api/v1/visual-assets/{asset['id']}",
        json={"summary": "成年版", "attributes": {"age_version": "adult"}, "version_note": "补充成年版设定"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version_no"] == 2
    assert body["content_changed"] is True
    assert body["fields"] == ["attributes", "summary"]

    versions = client.get(f"/api/v1/visual-assets/{asset['id']}").json()["versions"]
    assert [v["version_no"] for v in versions] == [2, 1]
    assert versions[0]["snapshot"]["attributes"]["age_version"] == "adult"
    # 旧版本快照不被覆盖
    assert versions[1]["snapshot"]["attributes"] == {}


def test_locked_asset_rejects_silent_overwrite():
    project = _project()
    asset = _create(scope="project", project_id=project["id"])
    r = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"status": "locked"})
    assert r.status_code == 200 and r.json()["asset"]["status"] == "locked"

    blocked = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"name": "改名"})
    assert blocked.status_code == 409
    assert "锁定" in blocked.json()["detail"]
    # 改名被拒绝后，名称保持不变
    assert client.get(f"/api/v1/visual-assets/{asset['id']}").json()["asset"]["name"] == "温以宁"

    unlocked = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"status": "confirmed"})
    assert unlocked.status_code == 200
    assert client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"name": "改名"}).status_code == 200


def test_promote_project_asset_to_global():
    project = _project()
    asset = _create(scope="project", project_id=project["id"], asset_type="prop")
    r = client.post(f"/api/v1/visual-assets/{asset['id']}/promote", json={"code": "PROP_001"})
    assert r.status_code == 200, r.text
    promoted = r.json()["asset"]
    assert promoted["scope"] == "global" and promoted["id"] != asset["id"]
    assert promoted["code"] == "PROP_001"
    # 原项目资产仍在
    assert client.get(f"/api/v1/visual-assets/{asset['id']}").status_code == 200
    # 全局资产已回引到原项目，可直接复用
    usage = client.get(f"/api/v1/visual-assets/{promoted['id']}").json()["usage"]
    assert [p["project_id"] for p in usage["projects"]] == [project["id"]]


def test_binding_snapshots_version_and_blocks_purge():
    project = _project()
    asset = _create(scope="project", project_id=project["id"])
    client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"summary": "第二版"})

    r = client.post(
        "/api/v1/visual-assets/bindings",
        json={
            "asset_id": asset["id"],
            "project_id": project["id"],
            "episode": "EP001",
            "shot_code": "EP001_SC001_SH001",
            "role": "character",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["binding"]["asset_version_no"] == 2

    detail = client.get(f"/api/v1/visual-assets/{asset['id']}").json()
    assert detail["usage"]["binding_count"] == 1
    assert detail["usage"]["bindings"][0]["shot_code"] == "EP001_SC001_SH001"

    # 资产后续升级不影响已记录绑定版本
    client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"summary": "第三版"})
    listed = client.get("/api/v1/visual-assets/bindings/list", params={"shot_code": "EP001_SC001_SH001"}).json()
    assert listed["items"][0]["asset_version_no"] == 2

    blocked = client.delete(f"/api/v1/visual-assets/{asset['id']}", params={"purge": True})
    assert blocked.status_code == 409
    archived = client.delete(f"/api/v1/visual-assets/{asset['id']}")
    assert archived.status_code == 200 and archived.json()["asset"]["status"] == "archived"

    # 归档后不能继续绑定新镜头
    again = client.post("/api/v1/visual-assets/bindings", json={"asset_id": asset["id"], "shot_code": "X"})
    assert again.status_code == 400


def test_binding_by_stable_shot_uid():
    """镜头 id 是绑定的真正锚点：镜号改名后绑定仍然跟着同一个镜头。"""
    project = _project()
    asset = _create(scope="project", project_id=project["id"])

    first = client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": project["id"], "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": "sh-abc123", "role": "角色",
    })
    assert first.status_code == 200, first.text
    assert first.json()["binding"]["shot_uid"] == "sh-abc123"

    listed = client.get("/api/v1/visual-assets/bindings/list",
                        params={"project_id": project["id"], "shot_uid": "sh-abc123"}).json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == first.json()["binding"]["id"]

    other = client.get("/api/v1/visual-assets/bindings/list",
                       params={"project_id": project["id"], "shot_uid": "sh-other"}).json()
    assert other["count"] == 0


def test_list_filters_and_counts():
    project = _project()
    _create(name="角色甲", scope="project", project_id=project["id"], asset_type="character")
    _create(name="场景乙", scope="project", project_id=project["id"], asset_type="scene")
    _create(name="全局道具丙", scope="global", asset_type="prop")

    all_items = client.get("/api/v1/visual-assets").json()
    assert all_items["counts"]["total"] >= 3

    characters = client.get("/api/v1/visual-assets", params={"asset_type": "character"}).json()["items"]
    assert all(i["asset_type"] == "character" for i in characters)

    globals_only = client.get("/api/v1/visual-assets", params={"scope": "global"}).json()["items"]
    assert all(i["scope"] == "global" for i in globals_only)

    by_project = client.get("/api/v1/visual-assets", params={"scope": "project", "project_id": project["id"]}).json()["items"]
    assert {i["name"] for i in by_project} == {"角色甲", "场景乙"}

    searched = client.get("/api/v1/visual-assets", params={"q": "场景乙"}).json()["items"]
    assert [i["name"] for i in searched] == ["场景乙"]

    # 分类计数必须跟随范围：本项目只有 1 个角色，全局还有 1 个角色，不能显示成 2
    scoped = client.get(
        "/api/v1/visual-assets",
        params={"scope": "project", "project_id": project["id"], "asset_type": "character"},
    ).json()["counts"]
    assert scoped["character"] == 1
    assert scoped["in_scope"] == 2
    assert scoped["total"] >= 3


def test_invalid_type_rejected():
    r = client.post("/api/v1/visual-assets", json={"name": "X", "asset_type": "unknown"})
    assert r.status_code == 400
    r2 = client.get("/api/v1/visual-assets", params={"asset_type": "unknown"})
    assert r2.status_code == 400
