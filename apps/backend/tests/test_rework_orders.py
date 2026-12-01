"""修改单（D5）：责任人、检查项编号、帧级时间码。

为什么不做成第二套工单：返工单本来就在 `tasks` 里（审片报告、分段复核、连续性复核、
质检清单四个来源都建 `manual_rework`）。再加一张工单表就是两套状态互相打脸。
这里只补元数据：序号、责任人、编号、帧级起止——模板修改单的 9 列就齐了。
"""
import json
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-rework-orders-test-")

import pytest
from fastapi.testclient import TestClient

from app.main import app, connect, now
from app import rework_orders as ro

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "修改单" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _task(project_id: str | None, payload: dict, task_type: str = "manual_rework") -> str:
    tid = str(uuid.uuid4())
    body = {**payload}
    if project_id:
        body.setdefault("project_id", project_id)
    with connect() as con:
        ts = now()
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (tid, task_type, "planned", "local", json.dumps(body, ensure_ascii=False), ts, ts))
    return tid


def base(pid):
    return f"/api/v1/projects/{pid}/rework-orders"


class TestTimecode:
    def test_seconds_become_frames_and_back(self):
        assert ro.frame_of(1.5, 24) == 36
        assert ro.timecode(36, 24) == "00:00:01:12"
        assert ro.timecode(24 * 62 + 7, 24) == "00:01:02:07"

    def test_parses_every_notation(self):
        assert ro.parse_timecode("00:00:42:07", 24) == 42 * 24 + 7
        assert ro.parse_timecode("42:07", 24) == 42 * 24 + 7
        assert ro.parse_timecode("1:02:03:11", 25) == ((1 * 60 + 2) * 60 + 3) * 25 + 11
        assert ro.parse_timecode("100", 24) == 100  # 纯帧号

    def test_rejects_out_of_range_frames(self):
        assert ro.parse_timecode("00:00:01:24", 24) is None, "第 24 帧不存在（0–23）"
        assert ro.parse_timecode("abc", 24) is None
        assert ro.parse_timecode("00:00:01:00", 0) is None


class TestListing:
    def test_orders_get_sequential_labels(self):
        p = _project()
        a = _task(p, {"shot_id": "S1", "rework_instruction": "重跑第一镜"})
        b = _task(p, {"shot_id": "S2", "rework_instruction": "重跑第二镜"})
        data = client.get(base(p)).json()
        labels = {r["task_id"]: r["label"] for r in data["items"]}
        assert labels[a] and labels[b]
        assert labels[a] != labels[b]
        assert data["count"] == 2
        assert data["summary"]["unassigned"] == 2, "没人指派要一眼看得出来"

    def test_labels_are_stable_across_calls(self):
        p = _project()
        _task(p, {"rework_instruction": "x"})
        first = client.get(base(p)).json()["items"][0]["label"]
        second = client.get(base(p)).json()["items"][0]["label"]
        assert first == second

    def test_new_order_does_not_renumber_old_ones(self):
        p = _project()
        a = _task(p, {"rework_instruction": "先建的"})
        before = {r["task_id"]: r["label"] for r in client.get(base(p)).json()["items"]}
        _task(p, {"rework_instruction": "后建的"})
        after = {r["task_id"]: r["label"] for r in client.get(base(p)).json()["items"]}
        assert after[a] == before[a]

    def test_non_rework_tasks_are_not_orders(self):
        p = _project()
        _task(p, {"mode": "batch"}, task_type="batch_render")
        assert client.get(base(p)).json()["count"] == 0

    def test_other_projects_do_not_leak(self):
        a, b = _project(), _project()
        _task(a, {"rework_instruction": "A 的"})
        assert client.get(base(b)).json()["count"] == 0

    def test_empty_state_explains_where_orders_come_from(self):
        p = _project()
        data = client.get(base(p)).json()
        assert "质检清单" in data["empty_note"] or "返工任务" in data["empty_note"]


class TestSources:
    def test_qc_checklist_order_carries_code_and_criteria(self):
        p = _project()
        client.put("/api/v1/quality/checklist/results",
                   json={"project_id": p, "item_code": "QCF-DETAIL-01", "verdict": "fail",
                         "episode": "第一集", "shot_uid": "sh-1", "shot_code": "E1-S001",
                         "note": "右手六指"})
        result = client.get(f"/api/v1/quality/checklist/results?project_id={p}").json()["items"][0]
        client.post(f"/api/v1/quality/checklist/results/{result['id']}/rework", json={})
        order = client.get(base(p)).json()["items"][0]
        assert order["item_code"] == "QCF-DETAIL-01"
        assert order["criteria"]["pass_criteria"], "修改单要能直接带出这条标准"
        assert order["shot_code"] == "E1-S001"
        assert order["note"] == "右手六指"
        assert order["source"] == "qc_checklist"

    def test_review_hub_order_shows_episode_and_time_range(self):
        p = _project()
        _task(p, {"review_report_id": "rr-1", "episode": 3, "finding_key": "f1",
                  "finding": {"key": "f1", "start_sec": 42.5, "end_sec": 44.0,
                              "note": "口型对不上", "category": "lip_sync"}})
        order = client.get(base(p)).json()["items"][0]
        assert order["episode"] == 3
        assert order["start_sec"] == 42.5 and order["end_sec"] == 44.0
        assert order["timecode"].startswith("00:00:42:")
        assert order["note"] == "口型对不上"

    def test_semantic_review_order_uses_time_range(self):
        p = _project()
        _task(p, {"semantic_job_id": "j1", "segment_id": "s1", "time_range": [12, 15],
                  "finding": {"note": "眼神方向反了"}})
        order = client.get(base(p)).json()["items"][0]
        assert order["start_sec"] == 12 and order["end_sec"] == 15
        assert order["source"] == "分段复核"

    def test_project_is_resolved_from_the_report_when_payload_lacks_it(self):
        p = _project()
        rid = "qr-" + uuid.uuid4().hex[:8]
        with connect() as con:
            con.execute("INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at)"
                        " VALUES(?,?,?,?,?,?)",
                        (rid, p, "修改单", "completed", json.dumps({"findings": []}, ensure_ascii=False), now()))
        _task(None, {"review_id": rid, "finding": {"id": "f-9", "detail": "糊了"}})
        orders = client.get(base(p)).json()["items"]
        assert len(orders) == 1 and orders[0]["note"] == "糊了"


class TestEditing:
    def _one(self):
        p = _project()
        tid = _task(p, {"rework_instruction": "重跑", "shot_id": "E1-S001"})
        client.get(base(p))
        return p, tid

    def test_owner_and_item_code_can_be_set(self):
        p, tid = self._one()
        r = client.patch(f"{base(p)}/{tid}",
                         json={"owner": "小王", "item_code": "QCF-DETAIL-02"})
        assert r.status_code == 200, r.text
        assert r.json()["order"]["owner"] == "小王"
        assert r.json()["order"]["criteria"]["code"] == "QCF-DETAIL-02"

    def test_unknown_item_code_is_rejected(self):
        p, tid = self._one()
        r = client.patch(f"{base(p)}/{tid}", json={"item_code": "QCF-NOPE-01"})
        assert r.status_code == 400 and "没有这个编号" in r.json()["detail"]

    def test_frame_accurate_timecode_can_be_typed(self):
        p, tid = self._one()
        r = client.patch(f"{base(p)}/{tid}", json={"start": "00:00:42:07", "end": "00:00:44:11"})
        assert r.status_code == 200, r.text
        order = r.json()["order"]
        assert order["start_frame"] == 42 * 24 + 7
        assert order["timecode"] == "00:00:42:07"
        assert order["timecode_end"] == "00:00:44:11"

    def test_end_before_start_is_rejected(self):
        p, tid = self._one()
        r = client.patch(f"{base(p)}/{tid}", json={"start": "00:00:10:00", "end": "00:00:05:00"})
        assert r.status_code == 400 and "晚于起点" in r.json()["detail"]

    def test_bad_timecode_is_rejected_with_an_example(self):
        p, tid = self._one()
        r = client.patch(f"{base(p)}/{tid}", json={"start": "四十二秒"})
        assert r.status_code == 400 and "HH:MM:SS:FF" in r.json()["detail"]

    def test_clearing_a_field_is_allowed(self):
        p, tid = self._one()
        client.patch(f"{base(p)}/{tid}", json={"owner": "小王", "start": "00:00:01:00"})
        r = client.patch(f"{base(p)}/{tid}", json={"owner": "", "start": ""})
        assert r.status_code == 200, r.text
        assert r.json()["order"]["owner"] == "" and r.json()["order"]["start_frame"] is None

    def test_editing_does_not_change_task_status(self):
        p, tid = self._one()
        client.patch(f"{base(p)}/{tid}", json={"owner": "小王"})
        assert client.get(f"/api/v1/tasks/{tid}").json()["status"] == "planned"

    def test_unknown_task_is_404(self):
        p = _project()
        assert client.patch(f"{base(p)}/nope", json={"owner": "x"}).status_code == 404

    def test_filter_by_owner_and_status(self):
        p = _project()
        a = _task(p, {"rework_instruction": "A"})
        _task(p, {"rework_instruction": "B"})
        client.get(base(p))
        client.patch(f"{base(p)}/{a}", json={"owner": "小王"})
        assert client.get(base(p) + "?owner=小王").json()["count"] == 1
        assert client.get(base(p) + "?status=planned").json()["count"] == 2
        assert client.get(base(p)).json()["summary"]["by_owner"][0]["name"] in ("未指派", "小王")


class TestChecklistLinkage:
    def test_attaching_a_code_after_creating_the_order_syncs_it(self):
        """先建工单再补编号，修改单也要立刻能带上标准。"""
        p = _project()
        rid = "qr-" + uuid.uuid4().hex[:8]
        with connect() as con:
            con.execute("INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at)"
                        " VALUES(?,?,?,?,?,?)",
                        (rid, p, "修改单", "completed",
                         json.dumps({"findings": [{"id": "f-1", "title": "六指", "detail": "右手"}]},
                                    ensure_ascii=False), now()))
        task_id = client.post("/api/v1/tasks/rework",
                              json={"review_id": rid, "finding_id": "f-1",
                                    "suggestion": "重跑该镜"}).json()["task_id"]
        assert client.get(base(p)).json()["items"][0]["item_code"] == ""
        client.patch(f"/api/v1/quality/reviews/{rid}/findings/f-1",
                     json={"status": "open", "item_code": "QCF-DETAIL-01"})
        order = client.get(base(p)).json()["items"][0]
        assert order["task_id"] == task_id
        assert order["item_code"] == "QCF-DETAIL-01"


@pytest.mark.parametrize("bad", ["", "  ", "a" * 80])
def test_owner_is_trimmed_or_cut(bad):
    p = _project()
    tid = _task(p, {"rework_instruction": "x"})
    client.get(base(p))
    r = client.patch(f"{base(p)}/{tid}", json={"owner": bad})
    assert r.status_code == 200
    assert len(r.json()["order"]["owner"]) <= ro.MAX_OWNER
