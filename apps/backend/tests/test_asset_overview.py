"""图片资产总览：八类盘点与缺图清单。

口径重点：
- 只有待审核的图不算「有图」——否则总览会报「齐了」，实际一张都不能用；
- 锁定 / 已确认的资产就算有图，不必每张都过审核；
- 关键帧只认纳入交付的素材关联和档案里的关键帧图，不看「以为生成过」；
- 04 步候选没建资产只提示，不能算缺图，也不能替用户虚构资产行。
"""
import os
import tempfile
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-overview-test-")

from fastapi.testclient import TestClient

from app.main import MEDIA_ROOT, app, connect  # noqa: I001
from app import asset_portrait, pipeline_workflows

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "总览" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _asset(pid: str, name: str = "温以宁", **over) -> dict:
    body = {"name": name, "asset_type": "character", "scope": "project", "project_id": pid,
            "code": "CH001", "summary": "", "attributes": {}}
    body.update(over)
    r = client.post("/api/v1/visual-assets", json=body)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _overview(pid: str) -> dict:
    r = client.get("/api/v1/asset-overview", params={"project_id": pid})
    assert r.status_code == 200, r.text
    return r.json()


def _bucket(data: dict, kind: str) -> dict:
    return next(t for t in data["types"] + data["extra_types"] if t["type"] == kind)


def _media(name: str) -> str:
    target = Path(MEDIA_ROOT) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG)
    mid = "m-" + uuid.uuid4().hex[:8]
    with connect() as con:
        con.execute(
            "INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (mid, name, name, "image/png", len(PNG), "upload", "2026-01-01T00:00:00"),
        )
    return mid


def _image(pid: str, asset_id: str, *, review: str = "pending", url: str | None = None,
           asset_type: str = "character", shot_id: str = "") -> dict:
    mid = _media((url or ("ov-" + uuid.uuid4().hex[:8] + ".png")).lstrip("/").split("/")[-1])
    body = {"url": "/media/" + ("ov-" if not url else url.rsplit('/', 1)[-1]), "asset_type": asset_type,
            "asset_id": asset_id, "project_id": pid, "media_id": mid, "shot_id": shot_id}
    r = client.post("/api/v1/asset-images", json=body)
    assert r.status_code == 200, r.text
    image = r.json()["image"]
    if review != "pending":
        client.patch(f"/api/v1/asset-images/{image['id']}", json={"review_status": review})
    return image


def _board(pid: str, shots: int = 2) -> dict:
    payload = {"episodes": [{"title": "第 1 集", "shots": [
        {"id": f"sh-{i}", "scene": "旧书店 - 日", "description": f"第 {i} 个镜头", "prompt": "暖光"}
        for i in range(1, shots + 1)
    ]}]}
    r = client.post("/api/v1/storyboards", json={"project_id": pid, "title": "测试分镜", "payload": payload})
    assert r.status_code == 200, r.text
    return r.json()["board"]


def _generate(monkeypatch, aid: str, apply: str = "none") -> dict:
    folder = Path(tempfile.mkdtemp(prefix="80era-ov-pipe-"))
    monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
    monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
    r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                    json={"mode": "local", "model_id": "local:x.json", "angle": "front", "apply": apply})
    assert r.status_code == 200, r.text
    return r.json()


class TestEmpty:
    def test_empty_project_is_all_zero(self):
        data = _overview(_project())
        assert len(data["types"]) == 8
        assert [t["type"] for t in data["types"]] == [
            "character", "scene", "prop", "storyboard", "keyframe", "continuity", "promo", "vfx"]
        assert data["totals"]["assets"] == 0
        assert data["totals"]["missing"] == 0
        assert data["missing"] == []
        assert data["shots"]["board"] is None
        assert any("还没有分镜" in n for n in data["notes"])

    def test_unknown_project_is_404(self):
        assert client.get("/api/v1/asset-overview", params={"project_id": "nope"}).status_code == 404


class TestAssetCoverage:
    def test_asset_without_image_is_missing(self):
        pid = _project()
        _asset(pid)
        data = _overview(pid)
        character = _bucket(data, "character")
        assert character["assets"] == 1
        assert character["with_image"] == 0 and character["missing"] == 1
        gap = next(x for x in data["missing"] if x["kind"] == "asset")
        assert gap["reason"] == "还没有图"

    def test_pending_image_alone_still_counts_missing(self, monkeypatch):
        pid = _project()
        aid = _asset(pid)["id"]
        _generate(monkeypatch, aid)
        character = _bucket(_overview(pid), "character")
        assert character["images"] == 1 and character["pending"] == 1
        assert character["with_image"] == 0 and character["missing"] == 1
        gap = next(x for x in _overview(pid)["missing"] if x["kind"] == "asset")
        assert gap["reason"] == "有图未审核"

    def test_approved_image_counts_as_covered(self):
        pid = _project()
        aid = _asset(pid)["id"]
        _image(pid, aid, review="approved")
        character = _bucket(_overview(pid), "character")
        assert character["with_image"] == 1 and character["missing"] == 0
        assert not [x for x in _overview(pid)["missing"] if x["kind"] == "asset"]

    def test_locked_asset_counts_as_covered_without_review(self):
        pid = _project()
        aid = _asset(pid)["id"]
        _image(pid, aid)
        r = client.patch(f"/api/v1/visual-assets/{aid}", json={"status": "locked"})
        assert r.status_code == 200, r.text
        character = _bucket(_overview(pid), "character")
        assert character["with_image"] == 1 and character["missing"] == 0


class TestShotCoverage:
    def test_shot_counts_and_missing_keyframes(self):
        pid = _project()
        _board(pid, shots=3)
        data = _overview(pid)
        assert data["shots"]["total"] == 3
        assert _bucket(data, "keyframe")["assets"] == 3
        assert _bucket(data, "keyframe")["missing"] == 3
        assert _bucket(data, "storyboard")["missing"] == 3
        assert len([x for x in data["missing"] if x["kind"] == "shot"]) == 3

    def test_registered_keyframe_media_covers_shot(self):
        pid = _project()
        _board(pid, shots=1)
        with connect() as con:
            con.execute("INSERT INTO project_file_episodes(id,project_id,episode_no,title,plot,script,updated_at)"
                        " VALUES(?,?,?,?,?,?,?)",
                        ("ep-" + uuid.uuid4().hex[:6], pid, 1, "第 1 集", "", "", "2026-01-01T00:00:00"))
        mid = _media("kf-" + uuid.uuid4().hex[:6] + ".png")
        r = client.post(f"/api/v1/projects/{pid}/media",
                        json={"episode_no": 1, "shot_id": "sh-1", "media_id": mid, "kind": "keyframe"})
        assert r.status_code == 200, r.text
        data = _overview(pid)
        assert data["shots"]["with_keyframe"] == 1
        assert _bucket(data, "keyframe")["missing"] == 0

    def test_keyframe_image_record_covers_shot(self):
        pid = _project()
        _board(pid, shots=1)
        _image(pid, "", asset_type="keyframe", shot_id="sh-1", review="approved")
        data = _overview(pid)
        assert data["shots"]["with_keyframe"] == 1
        assert _bucket(data, "keyframe")["images"] == 1


class TestCandidates:
    def test_extract_candidates_are_hints_not_missing(self):
        pid = _project()
        with connect() as con:
            con.execute("INSERT INTO project_file_episodes(id,project_id,episode_no,title,plot,script,updated_at)"
                        " VALUES(?,?,?,?,?,?,?)",
                        ("ep-" + uuid.uuid4().hex[:6], pid, 1, "第 1 集", "",
                         "温以宁：我回来了。\n1 内 旧书店 日\n她推门进来。", "2026-01-01T00:00:00"))
        data = _overview(pid)
        candidates = [x for x in data["missing"] if x["kind"] == "candidate"]
        assert any(x["name"] == "温以宁" for x in candidates)
        # 候选只进提示列表，不计入缺图数
        assert data["totals"]["missing"] == 0
        assert not [x for x in data["missing"] if x["kind"] == "asset"]


class TestGlobalAndArchived:
    def test_global_asset_counts_only_when_referenced(self):
        pid = _project()
        _asset(pid, name="全局路人", scope="global", project_id=None)
        assert _bucket(_overview(pid), "character")["assets"] == 0
        global_asset = _asset(pid, name="全局主角", scope="global", project_id=None)
        r = client.post(f"/api/v1/visual-assets/{global_asset['id']}/reference",
                        json={"project_id": pid})
        if r.status_code == 404:
            # 接口名可能不同，直接写引用表，等价于界面里的「引用到本项目」
            with connect() as con:
                con.execute("INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at)"
                            " VALUES(?,?,?)", (pid, global_asset["id"], "2026-01-01T00:00:00"))
        assert _bucket(_overview(pid), "character")["assets"] == 1

    def test_referenced_global_asset_counts_its_images_as_covered(self):
        """引用的全局资产：图在原作品，本作品不该把它报成缺图。"""
        owner = _project()
        pid = _project()
        global_asset = _asset(owner, name="全局主角", scope="global", project_id=None)
        _image(owner, global_asset["id"], review="approved")
        with connect() as con:
            con.execute("INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at)"
                        " VALUES(?,?,?)", (pid, global_asset["id"], "2026-01-01T00:00:00"))
        data = _overview(pid)
        character = _bucket(data, "character")
        assert character["assets"] == 1
        assert character["with_image"] == 1 and character["missing"] == 0
        assert character["images"] == 1
        assert [x["asset_id"] for x in data["shared"]] == [global_asset["id"]]
        assert not [x for x in data["missing"] if x.get("shared")]
        assert any("共享" in n for n in data["notes"])

    def test_shared_asset_without_image_is_marked_shared_in_gaps(self):
        owner = _project()
        pid = _project()
        global_asset = _asset(owner, name="全局配角", scope="global", project_id=None)
        with connect() as con:
            con.execute("INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at)"
                        " VALUES(?,?,?)", (pid, global_asset["id"], "2026-01-01T00:00:00"))
        base = _overview(pid)
        gap = next(x for x in base["missing"]
                   if x["kind"] == "asset" and x["asset_id"] == global_asset["id"])
        assert gap["shared"] is True
        # 全局资产不归属某个作品：说清楚是「全局资产库」，别含糊成「共享」
        assert "共享自全局资产库" in gap["detail"]
        assert base["shared"][0]["owner_project_name"] == "全局资产库"

    def test_project_own_asset_is_not_marked_shared(self):
        pid = _project()
        aid = _asset(pid)["id"]
        data = _overview(pid)
        gap = next(x for x in data["missing"] if x["asset_id"] == aid)
        assert not gap.get("shared")
        assert data["shared"] == []

    def test_archived_asset_is_not_counted(self):
        pid = _project()
        aid = _asset(pid)["id"]
        client.patch(f"/api/v1/visual-assets/{aid}", json={"status": "archived"})
        assert _bucket(_overview(pid), "character")["assets"] == 0
