"""场次时间分配（D4）：每场占多少秒可读可算，既不拆卡也不扰动剧本指纹。

为什么不做逐场结构：导演卡现在是「整卡一个 payload + 一个指纹」，拆成逐场会把
「改一场重封全卡」变成「逐场重封」，复杂度上去了只为省几十个字。折中是卡里加一段
格式固定的场次表，人和程序都能读。
"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-scene-timing-test-")

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app import director as dr
from app import project_files as pf
from app import scene_timing as st

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


# ---------------------------------------------------------------- 纯解析


class TestParse:
    def test_reads_seconds_and_colon_forms(self):
        assert st.parse_time("45") == 45
        assert st.parse_time("45s") == 45
        assert st.parse_time("45秒") == 45
        assert st.parse_time("0:45") == 45
        assert st.parse_time("1:02") == 62
        assert st.parse_time("1:02:03") == 3723
        assert st.parse_time("12.5") == 12.5

    def test_rejects_nonsense(self):
        for bad in ("", "一会儿", "-3", "0:75", "3:99"):
            assert st.parse_time(bad) is None, bad

    def test_formats_back(self):
        assert st.format_time(0) == "0:00"
        assert st.format_time(45) == "0:45"
        assert st.format_time(62) == "1:02"
        assert st.format_time(3723) == "1:02:03"

    def test_rows_parse_with_separators(self):
        text = "第1场 咖啡馆相遇 | 0:00 | 0:45\n第2场 走廊｜45 | 90\n# 注释行跳过\n"
        rows, errors = st.parse(text)
        assert errors == []
        assert [r["scene"] for r in rows] == ["第1场 咖啡馆相遇", "第2场 走廊"]
        assert rows[0]["duration_sec"] == 45 and rows[1]["duration_sec"] == 45

    def test_two_column_line_continues_from_previous_end(self):
        rows, errors = st.parse("第1场 | 0:00 | 0:30\n第2场 | 20")
        assert errors == []
        assert rows[1]["start_sec"] == 30 and rows[1]["end_sec"] == 50

    def test_bad_lines_are_reported_not_dropped(self):
        rows, errors = st.parse("第1场\n第2场 走廊 | 0:10 | 0:05")
        assert len(errors) == 2
        assert "格式不对" in errors[0]
        assert "不晚于起点" in errors[1]

    def test_round_trip(self):
        rows, _ = st.parse("第1场 | 0:00 | 0:45\n第2场 | 0:45 | 1:30")
        assert st.parse(st.format_rows(rows))[0] == rows


class TestAnalyze:
    def test_flags_overlap_and_gap(self):
        rows, _ = st.parse("A | 0:00 | 0:40\nB | 0:30 | 0:50\nC | 1:00 | 1:20")
        warnings = st.analyze(rows)
        assert any("重叠" in w for w in warnings)
        assert any("空档" in w for w in warnings)

    def test_flags_late_start_and_target_mismatch(self):
        rows, _ = st.parse("A | 0:10 | 0:40")
        warnings = st.analyze(rows, target_sec=60)
        assert any("没有安排内容" in w for w in warnings)
        assert any("少" in w for w in warnings)

    def test_clean_timeline_has_no_warnings(self):
        rows, _ = st.parse("A | 0:00 | 0:30\nB | 0:30 | 1:00")
        assert st.analyze(rows, target_sec=60) == []

    def test_empty_text_explains_how_to_start(self):
        view = st.analyze_text("")
        assert view["rows"] == [] and view["empty_note"]


# ---------------------------------------------------------------- 接口


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(pf, "RELEASE_ROOT", tmp_path / "releases")
    pid = client.post("/api/v1/projects", json={"name": "场次时间-" + uuid.uuid4().hex}).json()["id"]
    script = "甲：信封是你的。乙停下动作，避开视线。"
    assert client.put(f"/api/v1/projects/{pid}/files/episodes/1",
                      json={"episode_no": 1, "title": "第一集", "plot": "发现信封",
                            "script": script}).status_code == 200
    return pid, script


def base(pid):
    return f"/api/v1/projects/{pid}/director"


def save_card(pid, n, revision=0, confirmed=True, **changes):
    payload = {**{k: "测试要求：" + label for k, label in (dr.CARD if n else dr.BRIEF).items()}, **changes}
    body = {"revision": revision, "confirmed": confirmed, "payload": payload}
    preview = client.post(base(pid) + f"/{n}/preview", json=body)
    if preview.status_code != 200:
        return preview
    return client.put(base(pid) + f"/{n}", json={**body, "reviewed_basis": preview.json()["reviewed_basis"]})


def test_card_has_a_scene_timing_field():
    assert "scene_timing" in dr.CARD
    assert "场次" in dr.CARD["scene_timing"]


def test_preview_computes_without_saving(project):
    pid, _ = project
    r = client.post(base(pid) + "/1/scene-timing/preview",
                    json={"text": "第1场 咖啡馆 | 0:00 | 0:45\n第2场 走廊 | 0:45 | 1:20"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total_sec"] == 80 and data["total"] == "1:20"
    assert [row["duration_sec"] for row in data["rows"]] == [45, 35]
    assert data["hint"]


def test_preview_uses_project_target_duration(project):
    pid, _ = project
    client.put(f"/api/v1/projects/{pid}/spec", json={"target_duration_sec": 120})
    data = client.post(base(pid) + "/1/scene-timing/preview",
                       json={"text": "第1场 | 0:00 | 1:00"}).json()
    assert data["target_duration_sec"] == 120
    assert any("少" in w and "1:00" in w for w in data["warnings"])


def test_preview_is_episode_only(project):
    pid, _ = project
    assert client.post(base(pid) + "/0/scene-timing/preview", json={"text": "x"}).status_code == 400


def test_saved_card_comes_back_with_parsed_timing(project):
    pid, _ = project
    assert save_card(pid, 0).status_code == 200
    timing = "第1场 咖啡馆 | 0:00 | 0:45\n第2场 走廊 | 0:45 | 1:20\n乱写一行"
    r = save_card(pid, 1, scene_timing=timing)
    assert r.status_code == 200, r.text
    plans = client.get(base(pid)).json()
    card = next(p for p in plans["plans"] if p["episode_no"] == 1)
    assert card["payload"]["scene_timing"] == timing, "原样保存，不替用户改写"
    assert card["scene_timing"]["total_sec"] == 80
    assert len(card["scene_timing"]["errors"]) == 1, "坏行要报出来而不是静默丢"
    assert plans["scene_timing_hint"]


def test_timing_does_not_touch_the_script_fingerprint(project):
    """补场次时间不能让已确认的卡变「过期」。"""
    pid, _ = project
    assert save_card(pid, 0).status_code == 200
    assert save_card(pid, 1).status_code == 200
    assert save_card(pid, 1, revision=1, scene_timing="第1场 | 0:00 | 0:45").status_code == 200
    card = next(p for p in client.get(base(pid)).json()["plans"] if p["episode_no"] == 1)
    assert card["stale"] is False and card["effective_confirmed"] is True


def test_changing_other_card_fields_still_needs_the_preview(project):
    """场次时间是拍摄计划的改动，改了仍要走变更预览，不被静默吞掉。"""
    pid, _ = project
    assert save_card(pid, 0).status_code == 200
    assert save_card(pid, 1).status_code == 200
    preview = client.post(base(pid) + "/1/preview", json={
        "revision": 1, "confirmed": True,
        "payload": {**{k: "测试要求：" + v for k, v in dr.CARD.items()},
                    "scene_timing": "第1场 | 0:00 | 0:30"}}).json()
    assert preview["requires_review"] is True
    assert any(c["field"] == "scene_timing" for c in preview["changes"])
    # 不带 reviewed_basis 直接保存应被拒
    assert client.put(base(pid) + "/1", json={
        "revision": 1, "confirmed": True,
        "payload": {**{k: "测试要求：" + v for k, v in dr.CARD.items()},
                    "scene_timing": "第1场 | 0:00 | 0:30"}}).status_code == 409


def test_brief_plan_has_no_scene_timing(project):
    pid, _ = project
    assert save_card(pid, 0).status_code == 200
    brief = next(p for p in client.get(base(pid)).json()["plans"] if p["episode_no"] == 0)
    assert "scene_timing" not in brief
