"""项目删除与合并接口测试：引用保护、force 解除、事务内重映射、试运行。"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-project-admin-test-")

from fastapi.testclient import TestClient
from app.main import app, connect, now

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _create_project(name: str) -> dict:
    r = client.post("/api/v1/projects", json={"name": name, "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _insert_production_run(project: dict) -> str:
    rid = "run-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO production_runs(id,project_id,project_name,episode_name,execution_mode,"
            "status,workflow_version,steps,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (rid, project["id"], project["name"], "E01", "local", "succeeded", "test", "[]", ts, ts),
        )
    return rid


def _insert_batch_item(project: dict) -> str:
    iid = "item-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO batch_items(id,batch_id,seq,project_id,project_name,episode_name,job_id,"
            "pipeline_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (iid, "batch-test", 1, project["id"], project["name"], "E01", "job-test", "pipe-test", "queued", ts, ts),
        )
    return iid


def _insert_trial(project: dict) -> str:
    tid = "trial-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO trial_productions(id,title,project_id,template_id,source_mode,status,phase,"
            "progress,width,height,fps,spec,shots,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, "合并测试", project["id"], "lingshan_ep01:5", "synthetic", "draft", "draft", 0,
             768, 1280, 24, "{}", "[]", ts, ts),
        )
    return tid


def _insert_pipeline(project_name: str) -> str:
    pid = "pipe-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO episode_pipelines(id,project_name,episode_name,execution_mode,status,"
            "stages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (pid, project_name, "E01", "local", "in_progress", "{}", ts, ts),
        )
    return pid


def _project_row(pid: str):
    with connect() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None


def _cell(table: str, column: str, rid: str):
    with connect() as con:
        return con.execute(f"SELECT {column} FROM {table} WHERE id=?", (rid,)).fetchone()[0]


class TestProjectDelete:
    def test_reference_guard_and_force(self):
        p = _create_project("删除保护-" + uuid.uuid4().hex[:6])
        run_id = _insert_production_run(p)

        refs = client.get(f"/api/v1/projects/{p['id']}/references")
        assert refs.status_code == 200
        body = refs.json()
        assert body["deletable_without_force"] is False
        assert any(x["table"] == "production_runs" for x in body["id_references"])

        blocked = client.delete(f"/api/v1/projects/{p['id']}")
        assert blocked.status_code == 409
        assert "production_runs" in blocked.json()["detail"]

        dry = client.delete(f"/api/v1/projects/{p['id']}?force=true&dry_run=true")
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
        assert _project_row(p["id"]) is not None

        done = client.delete(f"/api/v1/projects/{p['id']}?force=true")
        assert done.status_code == 200, done.text
        assert _project_row(p["id"]) is None
        assert _cell("production_runs", "project_id", run_id) is None
        assert _cell("production_runs", "project_name", run_id) == p["name"]

    def test_delete_unreferenced_project(self):
        p = _create_project("可直接删除-" + uuid.uuid4().hex[:6])
        assert client.delete(f"/api/v1/projects/{p['id']}").status_code == 200
        assert _project_row(p["id"]) is None

    def test_delete_missing_project(self):
        assert client.delete("/api/v1/projects/not-exists").status_code == 404


class TestProjectMerge:
    def test_merge_rewrites_all_references(self):
        suffix = uuid.uuid4().hex[:6]
        target = _create_project("合并目标-" + suffix)
        s1 = _create_project("合并来源A-" + suffix)
        s2 = _create_project("合并来源B-" + suffix)
        item_id = _insert_batch_item(s1)
        trial_id = _insert_trial(s2)
        pipeline_id = _insert_pipeline(s1["name"])

        dry = client.post("/api/v1/projects/merge", json={
            "source_ids": [s1["id"], s2["id"]], "target_id": target["id"], "dry_run": True,
        })
        assert dry.status_code == 200, dry.text
        assert dry.json()["dry_run"] is True
        assert _project_row(s1["id"]) is not None
        assert _cell("batch_items", "project_id", item_id) == s1["id"]

        merged = client.post("/api/v1/projects/merge", json={
            "source_ids": [s1["id"], s2["id"]], "target_id": target["id"],
        })
        assert merged.status_code == 200, merged.text
        body = merged.json()
        assert body["status"] == "ok"
        assert len(body["sources"]) == 2
        assert any(x["table"] == "batch_items" for x in body["reassigned"])
        assert any(x["table"] == "episode_pipelines" for x in body["renamed"])
        assert _project_row(s1["id"]) is None
        assert _project_row(s2["id"]) is None
        assert _cell("batch_items", "project_id", item_id) == target["id"]
        assert _cell("batch_items", "project_name", item_id) == target["name"]
        assert _cell("trial_productions", "project_id", trial_id) == target["id"]
        assert _cell("episode_pipelines", "project_name", pipeline_id) == target["name"]

    def test_merge_validation(self):
        p = _create_project("合并校验-" + uuid.uuid4().hex[:6])
        other = _create_project("合并校验目标-" + uuid.uuid4().hex[:6])
        assert client.post("/api/v1/projects/merge", json={
            "source_ids": [p["id"]], "target_id": p["id"],
        }).status_code == 400
        assert client.post("/api/v1/projects/merge", json={
            "source_ids": [p["id"], p["id"]], "target_id": other["id"],
        }).status_code == 400
        assert client.post("/api/v1/projects/merge", json={
            "source_ids": ["missing-project"], "target_id": other["id"],
        }).status_code == 404
        assert client.post("/api/v1/projects/merge", json={
            "source_ids": [p["id"]], "target_id": "missing-target",
        }).status_code == 404


class TestProjectWorkspace:
    """项目工作区接口：详情统计 + 改名同步。"""

    def test_detail_returns_stats_and_references(self):
        p = _create_project("工作区详情-" + uuid.uuid4().hex[:6])
        _insert_pipeline(p["name"])
        _insert_production_run(p)

        r = client.get(f"/api/v1/projects/{p['id']}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["project"]["name"] == p["name"]
        for key in ("episodes", "trial_productions", "production_runs", "batch_items",
                    "acceptance_runs", "quality_reviews", "editor_timelines"):
            assert key in body["stats"], key
        assert body["stats"]["episodes"] >= 1
        assert body["stats"]["production_runs"] >= 1
        assert any(x["table"] == "production_runs" for x in body["id_references"])

    def test_detail_missing_project_returns_404(self):
        assert client.get("/api/v1/projects/not-exist-project").status_code == 404

    def test_rename_syncs_name_based_and_id_based_records(self):
        p = _create_project("改名前-" + uuid.uuid4().hex[:6])
        pipeline_id = _insert_pipeline(p["name"])
        run_id = _insert_production_run(p)
        new_name = "改名后-" + uuid.uuid4().hex[:6]

        r = client.patch(f"/api/v1/projects/{p['id']}", json={"name": new_name, "description": "工作区改名测试"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["project"]["name"] == new_name
        assert body["previous_name"] == p["name"]
        # 只存 project_name 的老表：按旧名重写
        assert _cell("episode_pipelines", "project_name", pipeline_id) == new_name
        # 存 project_id 的新表：按 id 重写名称列，project_id 不变
        assert _cell("production_runs", "project_id", run_id) == p["id"]
        assert _cell("production_runs", "project_name", run_id) == new_name

    def test_rename_rejects_duplicate_name(self):
        a = _create_project("重名A-" + uuid.uuid4().hex[:6])
        b = _create_project("重名B-" + uuid.uuid4().hex[:6])
        r = client.patch(f"/api/v1/projects/{b['id']}", json={"name": a["name"]})
        assert r.status_code == 409
        assert _project_row(b["id"])["name"] == b["name"]

    def test_patch_without_name_keeps_records(self):
        p = _create_project("只改简介-" + uuid.uuid4().hex[:6])
        pipeline_id = _insert_pipeline(p["name"])
        r = client.patch(f"/api/v1/projects/{p['id']}", json={"description": "只改简介", "status": "paused"})
        assert r.status_code == 200, r.text
        row = _project_row(p["id"])
        assert row["name"] == p["name"]
        assert row["description"] == "只改简介"
        assert row["status"] == "paused"
        assert _cell("episode_pipelines", "project_name", pipeline_id) == p["name"]


def _create_visual_asset(project: dict | None, name: str, scope: str = "project") -> dict:
    payload = {"name": name, "asset_type": "character", "scope": scope}
    if scope == "project" and project:
        payload["project_id"] = project["id"]
    r = client.post("/api/v1/visual-assets", json=payload)
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _bind_shot(asset: dict, project: dict, shot_code: str) -> dict:
    r = client.post(
        "/api/v1/visual-assets/bindings",
        json={
            "asset_id": asset["id"], "project_id": project["id"],
            "episode": "第一集", "shot_code": shot_code, "role": "角色",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["binding"]


def _visual_state(asset_id: str) -> str:
    with connect() as con:
        row = con.execute("SELECT status, project_id FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
        return row["status"] if row else "missing"


class TestProjectVisualIntegrity:
    """项目级视觉资产不能因为删项目变成孤儿：要么阻止删除，要么归档留痕。"""

    def test_project_assets_block_plain_delete(self):
        p = _create_project("有资产-" + uuid.uuid4().hex[:6])
        _create_visual_asset(p, "温以宁")
        refs = client.get(f"/api/v1/projects/{p['id']}/references").json()
        assert any(x["table"] == "visual_assets" for x in refs["id_references"])
        assert refs["deletable_without_force"] is False
        blocked = client.delete(f"/api/v1/projects/{p['id']}")
        assert blocked.status_code == 409
        assert "visual_assets" in blocked.json()["detail"]

    def test_force_delete_archives_assets_and_drops_bindings(self):
        p = _create_project("强制删-" + uuid.uuid4().hex[:6])
        asset = _create_visual_asset(p, "旧铁盒")
        binding = _bind_shot(asset, p, "E1-S001")

        dry = client.delete(f"/api/v1/projects/{p['id']}?force=true&dry_run=true").json()
        assert any(x["table"] == "visual_assets" for x in dry["would_archive_visuals"])
        assert _visual_state(asset["id"]) == "draft", "试运行不能改数据"

        done = client.delete(f"/api/v1/projects/{p['id']}?force=true")
        assert done.status_code == 200, done.text
        # 资产保留但归档：project_id 不清空（清空会变成既不属于项目也不算全局的黑洞）
        assert _visual_state(asset["id"]) == "archived"
        with connect() as con:
            left = con.execute(
                "SELECT COUNT(*) FROM visual_asset_bindings WHERE id=?", (binding["id"],)
            ).fetchone()[0]
        assert left == 0

    def test_merge_moves_assets_and_bindings(self):
        target = _create_project("合并目标-" + uuid.uuid4().hex[:6])
        source = _create_project("合并来源-" + uuid.uuid4().hex[:6])
        kept = _create_visual_asset(source, "傅景行")
        shared = _create_visual_asset(target, "旧教室")
        # 来源项目也引用同一资产，用于验证 refs 主键冲突被正确合并
        client.post(f"/api/v1/visual-assets/{shared['id']}/references", json={"project_id": source["id"]})
        binding = _bind_shot(kept, source, "E1-S001")

        r = client.post("/api/v1/projects/merge", json={"source_ids": [source["id"]], "target_id": target["id"]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert any(x["table"] == "visual_assets" for x in body["visuals_moved"])

        with connect() as con:
            assert con.execute("SELECT project_id FROM visual_assets WHERE id=?", (kept["id"],)).fetchone()[0] == target["id"]
            assert con.execute("SELECT project_id FROM visual_asset_bindings WHERE id=?", (binding["id"],)).fetchone()[0] == target["id"]
            ref_rows = con.execute(
                "SELECT COUNT(*) FROM visual_asset_refs WHERE project_id=? AND asset_id=?",
                (target["id"], shared["id"]),
            ).fetchone()[0]
            stale = con.execute(
                "SELECT COUNT(*) FROM visual_asset_refs WHERE project_id=?", (source["id"],)
            ).fetchone()[0]
        assert ref_rows == 1
        assert stale == 0
