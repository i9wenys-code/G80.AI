"""质检清单（D3）：24 项标准可逐项打勾，不通过能建返工单并反查。

没这张表时，审片结果是自由文本 + UUID：修没修靠人记，改单里写「镜头 3 有点糊」
无法对应到任何一条通过标准。有了编号，人和标准之间才有桥。
"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-qc-checklist-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import qc_checklist as qc

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "质检" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _result(project_id: str, **extra):
    body = {"project_id": project_id, "item_code": "QCF-DETAIL-01", "verdict": "pass",
            "episode": "第一集", "shot_uid": "sh-1", "shot_code": "E1-S001", **extra}
    return client.put("/api/v1/quality/checklist/results", json=body)


class TestChecklistContents:
    def test_twenty_four_items_in_two_stages(self):
        r = client.get("/api/v1/quality/checklist")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["count"] == 24
        stages = {i["stage"] for i in data["items"]}
        assert stages == {"trial", "final"}
        assert sum(1 for i in data["items"] if i["stage"] == "trial") == 10
        assert sum(1 for i in data["items"] if i["stage"] == "final") == 14

    def test_every_item_has_criteria_and_pitfalls(self):
        items = client.get("/api/v1/quality/checklist").json()["items"]
        for item in items:
            assert item["pass_criteria"].strip(), item["code"]
            assert item["pitfalls"], f"{item['code']} 没写常见翻车点"
            assert item["severity"] in ("critical", "high", "medium", "low")
            assert item["applies_to"] in ("shot", "episode")

    def test_codes_are_unique_and_stable(self):
        codes = [i["code"] for i in client.get("/api/v1/quality/checklist").json()["items"]]
        assert len(codes) == len(set(codes))
        assert "QCF-CONT-01" in codes and "QCT-CHAR-01" in codes

    def test_stage_filter(self):
        trial = client.get("/api/v1/quality/checklist?stage=trial").json()
        assert trial["count"] == 10 and all(i["stage"] == "trial" for i in trial["items"])

    def test_bad_stage_is_rejected(self):
        assert client.get("/api/v1/quality/checklist?stage=xxx").status_code == 400

    def test_items_are_upserted_not_duplicated(self):
        """清单由代码维护，重复初始化不能变成 48 项。"""
        qc.init_tables()
        qc.init_tables()
        assert client.get("/api/v1/quality/checklist").json()["count"] == 24


class TestRecordingVerdicts:
    def test_pass_is_recorded(self):
        p = _project()
        r = _result(p["id"])
        assert r.status_code == 200, r.text
        assert r.json()["result"]["verdict"] == "pass"
        assert r.json()["result"]["title"]

    def test_same_shot_same_item_keeps_latest(self):
        p = _project()
        _result(p["id"], verdict="fail", note="手指穿过杯壁")
        r = _result(p["id"], verdict="pass")
        assert r.status_code == 200, r.text
        rows = client.get(f"/api/v1/quality/checklist/results?project_id={p['id']}").json()["items"]
        assert len(rows) == 1 and rows[0]["verdict"] == "pass", "同一镜同一项应覆盖而不是堆两条"

    def test_fail_requires_a_note(self):
        p = _project()
        r = _result(p["id"], verdict="fail")
        assert r.status_code == 400
        assert "问题描述" in r.json()["detail"]

    def test_unknown_item_is_rejected(self):
        p = _project()
        r = _result(p["id"], item_code="QCF-NOPE-99")
        assert r.status_code == 404

    def test_bad_verdict_is_rejected(self):
        p = _project()
        r = _result(p["id"], verdict="maybe")
        assert r.status_code == 400

    def test_shot_level_item_needs_a_shot(self):
        p = _project()
        r = client.put("/api/v1/quality/checklist/results", json={
            "project_id": p["id"], "item_code": "QCF-DETAIL-01", "verdict": "pass", "episode": "第一集"})
        assert r.status_code == 400
        assert "按镜头" in r.json()["detail"]

    def test_episode_level_item_does_not_need_a_shot(self):
        p = _project()
        r = client.put("/api/v1/quality/checklist/results", json={
            "project_id": p["id"], "item_code": "QCF-EDIT-02", "verdict": "na",
            "episode": "第一集", "note": "本集无剪辑转场"})
        assert r.status_code == 200, r.text

    def test_unknown_project_is_rejected(self):
        r = _result("no-such-project")
        assert r.status_code == 404


class TestSummaryAndProgress:
    def test_summary_counts_by_dimension(self):
        p = _project()
        _result(p["id"], item_code="QCF-CONT-01", verdict="fail", note="上一镜短发下一镜长发")
        _result(p["id"], item_code="QCF-CONT-02", verdict="pass")
        summary = client.get(
            f"/api/v1/quality/checklist/progress?project_id={p['id']}&stage=final").json()["summary"]
        cont = next(d for d in summary["dimensions"]
                    if d["stage"] == "final" and d["dimension"] == "跨镜头连贯性")
        assert cont["total"] == 4 and cont["fail"] == 1 and cont["pass"] == 1
        assert cont["undecided"] == 2

    def test_progress_lists_pending_items(self):
        p = _project()
        data = client.get(f"/api/v1/quality/checklist/progress?project_id={p['id']}&stage=final").json()
        assert len(data["pending_items"]) == 14
        _result(p["id"], item_code="QCF-CONT-01")
        data = client.get(f"/api/v1/quality/checklist/progress?project_id={p['id']}&stage=final").json()
        assert len(data["pending_items"]) == 13
        assert "QCF-CONT-01" not in data["pending_items"]

    def test_failed_without_task_is_flagged(self):
        p = _project()
        _result(p["id"], verdict="fail", note="多出第六根手指")
        data = client.get(f"/api/v1/quality/checklist/progress?project_id={p['id']}&stage=final").json()
        assert data["fail_without_task"] == [{"item_code": "QCF-DETAIL-01", "shot_code": "E1-S001"}]


class TestRework:
    def test_fail_can_become_a_rework_task(self):
        p = _project()
        result = _result(p["id"], verdict="fail", note="多出第六根手指").json()["result"]
        r = client.post(f"/api/v1/quality/checklist/results/{result['id']}/rework", json={})
        assert r.status_code == 200, r.text
        task_id = r.json()["task_id"]
        assert r.json()["result"]["task_id"] == task_id
        # 任务中心能看到，并且带着检查项编号与通过标准，修的人知道对什么标准改。
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        assert task["task_type"] == "manual_rework"
        assert task["payload"]["item_code"] == "QCF-DETAIL-01"
        assert task["payload"]["pass_criteria"]
        assert task["payload"]["problem"] == "多出第六根手指"

    def test_cannot_rework_a_passed_item(self):
        p = _project()
        result = _result(p["id"], verdict="pass").json()["result"]
        r = client.post(f"/api/v1/quality/checklist/results/{result['id']}/rework", json={})
        assert r.status_code == 400

    def test_rework_marks_the_task_on_progress(self):
        p = _project()
        result = _result(p["id"], verdict="fail", note="多出第六根手指").json()["result"]
        client.post(f"/api/v1/quality/checklist/results/{result['id']}/rework", json={})
        data = client.get(f"/api/v1/quality/checklist/progress?project_id={p['id']}&stage=final").json()
        assert data["fail_without_task"] == []
        assert len(data["open_tasks"]) == 1


class TestFindingLinksToChecklist:
    """质检报告的问题项要能挂清单编号，否则修改单还是查不到标准。"""

    def _review(self) -> tuple[str, str]:
        """直接写一条报告：不跑媒体探测，只验证问题项挂编号的链路。"""
        rid = "qr-" + uuid.uuid4().hex[:10]
        report = {
            "review_id": rid, "project_name": "清单挂接", "status": "completed_with_limitations",
            "score": None, "score_scope": "not_scored",
            "findings": [{"id": "f-1", "category": "identity", "severity": "critical",
                          "shotId": "EP01-SH01", "title": "手指多出一根",
                          "detail": "右手六指", "suggestion": "重跑该镜"}],
            "technical_data": [], "limitations": [], "checks": [],
        }
        from app.main import connect, now
        import json as _json
        with connect() as con:
            con.execute("INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at)"
                        " VALUES(?,?,?,?,?,?)",
                        (rid, None, report["project_name"], report["status"],
                         _json.dumps(report, ensure_ascii=False), now()))
        return rid, "f-1"

    def test_finding_can_carry_an_item_code(self):
        review_id, finding_id = self._review()
        r = client.patch(f"/api/v1/quality/reviews/{review_id}/findings/{finding_id}",
                         json={"status": "open", "item_code": "QCF-DETAIL-01"})
        assert r.status_code == 200, r.text
        rows = client.get(f"/api/v1/quality/reviews/{review_id}/findings").json()["items"]
        assert rows[0]["item_code"] == "QCF-DETAIL-01", "修改单要能按编号反查标准"

    def test_item_code_survives_a_status_change(self):
        review_id, finding_id = self._review()
        client.patch(f"/api/v1/quality/reviews/{review_id}/findings/{finding_id}",
                     json={"status": "open", "item_code": "QCF-DETAIL-01"})
        client.patch(f"/api/v1/quality/reviews/{review_id}/findings/{finding_id}",
                     json={"status": "fixed"})
        rows = client.get(f"/api/v1/quality/reviews/{review_id}/findings").json()["items"]
        assert rows[0]["status"] == "fixed" and rows[0]["item_code"] == "QCF-DETAIL-01"

    def test_unknown_item_code_is_rejected(self):
        review_id, finding_id = self._review()
        r = client.patch(f"/api/v1/quality/reviews/{review_id}/findings/{finding_id}",
                         json={"status": "open", "item_code": "QCF-NOPE-99"})
        assert r.status_code == 400
        assert "没有这个编号" in r.json()["detail"]


class TestCrossLookup:
    def test_item_code_finds_every_shot_that_failed(self):
        p = _project()
        for shot, code in (("sh-1", "E1-S001"), ("sh-2", "E1-S002")):
            _result(p["id"], shot_uid=shot, shot_code=code, verdict="fail", note="手指数量不对")
        rows = client.get(
            f"/api/v1/quality/checklist/results?project_id={p['id']}&item_code=QCF-DETAIL-01").json()
        assert rows["count"] == 2
        assert {r["shot_code"] for r in rows["items"]} == {"E1-S001", "E1-S002"}

    def test_results_of_another_project_are_not_returned(self):
        a, b = _project(), _project()
        _result(a["id"])
        assert client.get(f"/api/v1/quality/checklist/results?project_id={b['id']}").json()["count"] == 0
