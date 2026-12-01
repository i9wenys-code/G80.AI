"""剪辑时间轴 / 质检报告的项目归属：加列、双写、读时 ID 优先、老行按名字兜底。

这两张表原来只存项目名：项目一改名，历史记录立刻变成孤儿。这里的用例把
"改名后仍能读出""老行仍能读出""同名不串数据"三种情况钉死。
"""
import json
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-project-links-test-")

from fastapi.testclient import TestClient
from app.main import app, connect, now
from app import project_links

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _create_project(name: str | None = None) -> dict:
    r = client.post("/api/v1/projects", json={"name": name or "归属测试-" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _raw_project(pid: str, name: str) -> None:
    """绕过接口直接插一行项目：用来造"同名项目"这种接口不允许的脏数据。"""
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO projects(id,name,type,description,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (pid, name, "drama", "", "active", ts, ts),
        )


def _save_timeline(project_id, project_name: str) -> dict:
    r = client.post("/api/v1/editor/timelines", json={
        "project_id": project_id,
        "project_name": project_name,
        "aspect_ratio": "9:16", "resolution": "1080p", "fps": 24,
        "clips": [{"clip_id": "c1", "track": "video", "start": 0, "duration": 5}],
    })
    assert r.status_code == 200, r.text
    return r.json()


def _insert_legacy_timeline(project_name: str) -> str:
    """模拟补列之前写入的老行：只有名字，project_id 为空。"""
    tid = "tl-legacy-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO editor_timelines(id,project_id,project_name,data,created_at,updated_at) "
            "VALUES(?,NULL,?,?,?,?)",
            (tid, project_name, json.dumps({"clips": []}), ts, ts),
        )
    return tid


def _insert_legacy_review(project_name: str) -> str:
    rid = "qr-legacy-" + uuid.uuid4().hex[:10]
    ts = now()
    with connect() as con:
        con.execute(
            "INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at) "
            "VALUES(?,NULL,?,?,?,?)",
            (rid, project_name, "completed", json.dumps({"review_id": rid, "findings": []}), ts),
        )
    return rid


def _timeline_row(tid: str):
    with connect() as con:
        row = con.execute("SELECT * FROM editor_timelines WHERE id=?", (tid,)).fetchone()
        return dict(row) if row else None


class TestSchemaUpgrade:
    def test_both_tables_have_project_id(self):
        with connect() as con:
            for table in project_links.LINKED_TABLES:
                columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                assert "project_id" in columns, table

    def test_init_tables_is_idempotent(self):
        with connect() as con:
            project_links.init_tables(con)
            project_links.init_tables(con)
            columns = {r[1] for r in con.execute("PRAGMA table_info(editor_timelines)")}
        assert "project_id" in columns


class TestResolveProjectId:
    def test_id_wins_when_project_exists(self):
        p = _create_project()
        with connect() as con:
            assert project_links.resolve_project_id(con, p["id"], "随便一个名字") == p["id"]

    def test_name_resolves_when_id_missing(self):
        p = _create_project()
        with connect() as con:
            assert project_links.resolve_project_id(con, None, p["name"]) == p["id"]

    def test_unknown_id_falls_back_to_name(self):
        p = _create_project()
        with connect() as con:
            assert project_links.resolve_project_id(con, "not-a-project", p["name"]) == p["id"]

    def test_ambiguous_name_returns_none(self):
        name = "同名项目-" + uuid.uuid4().hex[:6]
        _create_project(name)
        _raw_project("dup-" + uuid.uuid4().hex[:8], name)
        with connect() as con:
            assert project_links.resolve_project_id(con, None, name) is None


class TestDualWrite:
    def test_timeline_saves_project_id(self):
        p = _create_project()
        saved = _save_timeline(p["id"], p["name"])
        assert saved["project_id"] == p["id"]
        row = _timeline_row(saved["timeline_id"])
        assert row["project_id"] == p["id"]
        # 双写：名字仍然落库，老界面照旧能显示
        assert row["project_name"] == p["name"]

    def test_timeline_resolves_id_from_name(self):
        p = _create_project()
        saved = _save_timeline(None, p["name"])
        assert saved["project_id"] == p["id"]

    def test_timeline_keeps_unresolvable_name(self):
        """认不出项目时照旧存名字：宁可留一条按名字的老行，也不要直接拒收用户的时间轴。"""
        saved = _save_timeline(None, "还没有建过的项目")
        assert saved["project_id"] is None
        assert _timeline_row(saved["timeline_id"])["project_name"] == "还没有建过的项目"

    def test_list_returns_project_id(self):
        p = _create_project()
        saved = _save_timeline(p["id"], p["name"])
        items = client.get("/api/v1/editor/timelines?limit=100").json()["items"]
        item = next(x for x in items if x["id"] == saved["timeline_id"])
        assert item["project_id"] == p["id"]


class TestRenameSurvival:
    def test_timeline_readable_after_rename(self):
        p = _create_project()
        saved = _save_timeline(p["id"], p["name"])
        new_name = "改名后-" + uuid.uuid4().hex[:6]
        r = client.patch(f"/api/v1/projects/{p['id']}", json={"name": new_name})
        assert r.status_code == 200, r.text

        with connect() as con:
            owned = project_links.count_owned(con, "editor_timelines", p["id"], p["name"])
            assert owned == 1, "改名后时间轴必须仍挂在原项目上"
        # 名字列也跟着改，避免界面上新旧名字打架
        assert _timeline_row(saved["timeline_id"])["project_name"] == new_name

    def test_stats_survive_rename(self):
        p = _create_project()
        _save_timeline(p["id"], p["name"])
        _insert_legacy_review(p["name"])
        before = client.get(f"/api/v1/projects/{p['id']}").json()["stats"]
        assert before["editor_timelines"] == 1
        assert before["quality_reviews"] == 1

        client.patch(f"/api/v1/projects/{p['id']}", json={"name": "统计改名-" + uuid.uuid4().hex[:6]})
        after = client.get(f"/api/v1/projects/{p['id']}").json()["stats"]
        assert after["editor_timelines"] == 1
        assert after["quality_reviews"] == 1

    def test_legacy_row_follows_rename(self):
        """老行没有 ID，名字是唯一线索：改名时必须跟着改，否则当场变孤儿。"""
        p = _create_project()
        tid = _insert_legacy_timeline(p["name"])
        new_name = "老行改名-" + uuid.uuid4().hex[:6]
        r = client.patch(f"/api/v1/projects/{p['id']}", json={"name": new_name})
        assert r.status_code == 200, r.text
        assert _timeline_row(tid)["project_name"] == new_name
        assert _timeline_row(tid)["project_id"] is None, "老行不该被偷补 ID"

    def test_workflow_evidence_sees_legacy_rows(self):
        p = _create_project()
        _insert_legacy_timeline(p["name"])
        data = client.get(f"/api/v1/projects/{p['id']}/workflow").json()
        edit = next(s for s in data["stages"] if s["key"] == "edit")
        assert "1 条剪辑时间轴" in edit["evidence"]


class TestOwnershipScoping:
    def test_legacy_row_hidden_when_name_ambiguous(self):
        name = "同名老行-" + uuid.uuid4().hex[:6]
        p = _create_project(name)
        _raw_project("dup-" + uuid.uuid4().hex[:8], name)
        tid = _insert_legacy_timeline(name)
        with connect() as con:
            assert project_links.owned_by(con, "editor_timelines", p["id"], name) == [], \
                "同名项目不止一个时按名字认领就是串数据，宁可不认"
            # 直接按 ID 读时不受影响
            ids = {r["id"] for r in project_links.owned_by(con, "editor_timelines", p["id"], None)}
        assert tid not in ids

    def test_name_fallback_never_steals_id_rows(self):
        """同名项目 B 建了带 ID 的时间轴；A 按名字兜底时不能把它读走。"""
        name = "抢行-" + uuid.uuid4().hex[:6]
        a = _create_project(name)
        b_id = "dup-" + uuid.uuid4().hex[:8]
        _raw_project(b_id, name)
        saved = _save_timeline(b_id, name)  # 明确带 b 的 id
        with connect() as con:
            rows = project_links.owned_by(con, "editor_timelines", a["id"], name)
        assert saved["timeline_id"] not in {r["id"] for r in rows}

    def test_count_is_id_first(self):
        p = _create_project()
        other = _create_project()
        _save_timeline(p["id"], p["name"])
        with connect() as con:
            assert project_links.count_owned(con, "editor_timelines", p["id"], p["name"]) == 1
            assert project_links.count_owned(con, "editor_timelines", other["id"], other["name"]) == 0


class TestListFilter:
    def test_timeline_list_filters_by_project(self):
        a = _create_project()
        b = _create_project()
        ta = _save_timeline(a["id"], a["name"])
        _save_timeline(b["id"], b["name"])
        _insert_legacy_timeline(a["name"])

        items = client.get(f"/api/v1/editor/timelines?project_id={a['id']}&limit=100").json()["items"]
        ids = {x["id"] for x in items}
        assert ta["timeline_id"] in ids
        assert len(ids) == 2, "带 ID 的行 + 按唯一名字兜底的老行，正好两条"

    def test_review_list_filters_by_project(self):
        p = _create_project()
        other = _create_project()
        rid = _insert_legacy_review(p["name"])
        _insert_legacy_review(other["name"])
        items = client.get(f"/api/v1/quality/reviews?project_id={p['id']}&limit=100").json()["items"]
        assert [x["review_id"] for x in items] == [rid]

    def test_unfiltered_list_is_unchanged(self):
        p = _create_project()
        _save_timeline(p["id"], p["name"])
        items = client.get("/api/v1/editor/timelines?limit=100").json()["items"]
        assert any(x["project_id"] == p["id"] for x in items)


class TestMergeAdoptsLegacy:
    def test_merge_reattaches_legacy_rows(self):
        """来源项目的老行只有名字：合并后要把它们挂到目标项目，而不是留在已删除的名字下。"""
        target = _create_project()
        source = _create_project()
        tid = _insert_legacy_timeline(source["name"])
        rid = _insert_legacy_review(source["name"])

        r = client.post("/api/v1/projects/merge", json={
            "source_ids": [source["id"]], "target_id": target["id"],
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert any(x["table"] == "editor_timelines" for x in body["adopted"])

        row = _timeline_row(tid)
        assert row["project_id"] == target["id"]
        assert row["project_name"] == target["name"]
        with connect() as con:
            review = con.execute("SELECT project_id, project_name FROM quality_reviews WHERE id=?",
                                 (rid,)).fetchone()
        assert review["project_id"] == target["id"]
        assert review["project_name"] == target["name"]

    def test_merge_keeps_id_rows_on_target(self):
        target = _create_project()
        source = _create_project()
        saved = _save_timeline(source["id"], source["name"])
        r = client.post("/api/v1/projects/merge", json={
            "source_ids": [source["id"]], "target_id": target["id"],
        })
        assert r.status_code == 200, r.text
        row = _timeline_row(saved["timeline_id"])
        assert row["project_id"] == target["id"]
        assert row["project_name"] == target["name"]


class TestDeleteAndPurge:
    def test_force_delete_keeps_history_named(self):
        p = _create_project()
        saved = _save_timeline(p["id"], p["name"])
        r = client.delete(f"/api/v1/projects/{p['id']}?force=true")
        assert r.status_code == 200, r.text
        row = _timeline_row(saved["timeline_id"])
        assert row["project_id"] is None, "force 只解除引用"
        assert row["project_name"] == p["name"], "历史名字要保留"

    def test_recycle_preview_lists_timeline(self):
        p = _create_project()
        _save_timeline(p["id"], p["name"])
        body = client.get(f"/api/v1/project-recycle/{p['id']}/preview").json()
        labels = {c["label"]: c["count"] for c in body["counts"]}
        assert labels.get("剪辑时间轴") == 1

    def test_purge_no_longer_blocked_by_timelines(self):
        from app import project_purge as purge
        p = _create_project()
        _save_timeline(p["id"], p["name"])
        _insert_legacy_timeline(p["name"])
        with connect() as con:
            con.execute("INSERT INTO project_recycle_bin VALUES(?,?,?,?)",
                        (p["id"], now(), "backup.db", "x" * 64))
            planned = purge.plan(con, [p["id"]])
        assert not [b for b in planned["blocking"] if "editor_timelines" in b]
        counts = {c["table"]: c["count"] for c in planned["counts"]}
        assert counts.get("editor_timelines") == 2, "带 ID 的行与老行都要进清理清单"
