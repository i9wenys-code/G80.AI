"""质检问题项处置状态（B1）：默认待修、返工自动回链、状态流转、闭环统计。

报告本身是"当时的证据"，不能因为后来修好了就改写它；处置状态单独存
quality_finding_states，按 (review_id, finding_id) 唯一。
"""
import json
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-findings-test-")

from fastapi.testclient import TestClient
from app.main import app, connect, now

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _review(findings=None) -> str:
    """直接写一条报告：不跑媒体探测，只验证问题项的处置链路。"""
    rid = "qr-" + uuid.uuid4().hex[:10]
    report = {
        "review_id": rid,
        "project_name": "问题项测试",
        "status": "completed_with_limitations",
        "score": None,
        "score_scope": "not_scored",
        "findings": findings if findings is not None else [
            {"id": "f-1", "category": "identity", "severity": "critical",
             "shotId": "EP01-SH01", "title": "女主脸型漂移", "detail": "与定妆图不符",
             "suggestion": "回到定妆图重跑"},
            {"id": "f-2", "category": "continuity", "severity": "high",
             "shotId": "EP01-SH02", "title": "道具位置跳变", "detail": "杯子换了手"},
        ],
        "technical_data": [], "limitations": [], "checks": [],
    }
    with connect() as con:
        con.execute("INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (rid, None, report["project_name"], report["status"],
                     json.dumps(report, ensure_ascii=False), now()))
    return rid


def _findings(rid: str) -> dict:
    r = client.get(f"/api/v1/quality/reviews/{rid}/findings")
    assert r.status_code == 200, r.text
    return r.json()


class TestDefaults:
    def test_all_findings_start_open(self):
        body = _findings(_review())
        assert [x["status"] for x in body["items"]] == ["open", "open"]
        assert body["summary"] == {"open": 2, "fixed": 0, "confirmed": 0, "waived": 0, "total": 2}

    def test_items_keep_report_content(self):
        item = _findings(_review())["items"][0]
        assert item["title"] == "女主脸型漂移"
        assert item["severity"] == "critical"
        assert item["shotId"] == "EP01-SH01", "合并状态不能把报告字段弄丢"

    def test_unknown_review_is_404(self):
        r = client.get("/api/v1/quality/reviews/qr-nope/findings")
        assert r.status_code == 404


class TestReworkLink:
    def test_rework_marks_open_and_links_task(self):
        rid = _review()
        r = client.post("/api/v1/tasks/rework", json={
            "review_id": rid, "finding_id": "f-1", "shot_id": "EP01-SH01",
            "category": "identity", "title": "女主脸型漂移", "suggestion": "重跑",
        })
        assert r.status_code == 200, r.text
        task_id = r.json()["task_id"]
        assert r.json()["finding_status"] == "open"

        items = {x["id"]: x for x in _findings(rid)["items"]}
        assert items["f-1"]["task_id"] == task_id, "建工单后问题项必须回链工单号"
        assert items["f-1"]["status"] == "open"
        assert items["f-2"]["task_id"] is None, "只回链被返工的那一条"

    def test_task_exists_in_task_center(self):
        rid = _review()
        task_id = client.post("/api/v1/tasks/rework", json={
            "review_id": rid, "finding_id": "f-2", "title": "道具位置跳变",
        }).json()["task_id"]
        tasks = client.get("/api/v1/tasks?limit=100").json()
        items = tasks.get("items") or tasks.get("tasks") or []
        assert any(x.get("id") == task_id for x in items)

    def test_rework_keeps_existing_status(self):
        """已经标「已修」再点返工：重开会话可以，但工单号不能被清空。"""
        rid = _review()
        task_id = client.post("/api/v1/tasks/rework", json={
            "review_id": rid, "finding_id": "f-1", "title": "女主脸型漂移"}).json()["task_id"]
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "fixed"})
        client.post("/api/v1/tasks/rework", json={
            "review_id": rid, "finding_id": "f-1", "title": "女主脸型漂移"})
        item = next(x for x in _findings(rid)["items"] if x["id"] == "f-1")
        assert item["status"] == "open", "再次返工说明问题没修好，状态回到待修"
        assert item["task_id"], "原工单号不能被覆盖成空"


class TestStatusTransitions:
    def test_patch_updates_summary(self):
        rid = _review()
        r = client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "fixed"})
        assert r.status_code == 200, r.text
        assert r.json()["state"]["status"] == "fixed"
        assert r.json()["summary"] == {"open": 1, "fixed": 1, "confirmed": 0, "waived": 0, "total": 2}

        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "confirmed"})
        body = _findings(rid)
        assert body["summary"] == {"open": 1, "fixed": 0, "confirmed": 1, "waived": 0, "total": 2}

    def test_patch_is_persisted_not_rewriting_report(self):
        rid = _review()
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "waived"})
        with connect() as con:
            raw = json.loads(con.execute("SELECT report FROM quality_reviews WHERE id=?",
                                         (rid,)).fetchone()["report"])
        assert "status" not in raw["findings"][0], "报告是当时的证据，处置状态不能写回报告"
        # 走公开接口重新读报告，报告内容应原样不变
        report = client.get(f"/api/v1/quality/reviews/{rid}").json()
        assert report["findings"][0]["title"] == "女主脸型漂移"

    def test_patch_invalid_status_is_400(self):
        rid = _review()
        r = client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "done"})
        assert r.status_code == 400
        assert "open" in r.json()["detail"] and "waived" in r.json()["detail"]

    def test_patch_unknown_finding_is_404(self):
        rid = _review()
        r = client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-404", json={"status": "fixed"})
        assert r.status_code == 404

    def test_patch_unknown_review_is_404(self):
        r = client.patch("/api/v1/quality/reviews/qr-nope/findings/f-1", json={"status": "fixed"})
        assert r.status_code == 404

    def test_note_is_kept(self):
        rid = _review()
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-2",
                     json={"status": "waived", "note": "镜头已废弃"})
        item = next(x for x in _findings(rid)["items"] if x["id"] == "f-2")
        assert item["state_note"] == "镜头已废弃"
        assert item["status"] == "waived"


class TestSummaryAddsUp:
    def test_no_findings_summary_is_all_zero(self):
        body = _findings(_review(findings=[]))
        assert body["items"] == []
        assert body["summary"] == {"open": 0, "fixed": 0, "confirmed": 0, "waived": 0, "total": 0}

    def test_summary_total_matches_items(self):
        rid = _review()
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1", json={"status": "confirmed"})
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-2", json={"status": "fixed"})
        body = _findings(rid)
        assert body["summary"]["total"] == len(body["items"]) == 2
        assert sum(v for k, v in body["summary"].items() if k != "total") == 2
