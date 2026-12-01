"""交接确认单（D6）：把交付前该核对的证据排成一页，末尾留三级签字。

不新增任何状态：读的是项目/分集/资产/导演卡/分镜/质检清单/修改单/交付版本。
这里验证三件事：未完成项如实列出、三级签字栏存在且空白、导出内容与页面数据同源。
"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-handoff-test-")

from fastapi.testclient import TestClient

from app.main import app, connect, now

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "交接单" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _episode(pid: str, number: int = 1, script: str = "第一场 咖啡馆 日 内") -> None:
    r = client.put(f"/api/v1/projects/{pid}/files/episodes/{number}",
                   json={"episode_no": number, "title": f"第{number}集", "plot": "梗概", "script": script})
    assert r.status_code == 200, r.text


def _asset(pid: str, name: str, asset_type: str = "character",
           status: str = "draft", cover: str = "", images: list[str] | None = None) -> str:
    attributes = {"ref_images": [{"url": u, "angle": "front"} for u in (images or [])]} if images else {}
    r = client.post("/api/v1/visual-assets", json={
        "name": name, "asset_type": asset_type, "scope": "project", "project_id": pid,
        "status": status, "cover_url": cover, "attributes": attributes})
    assert r.status_code == 200, r.text
    return r.json()["asset"]["id"]


def _qc_fail(pid: str, code: str = "QCF-DETAIL-01", note: str = "右手六指") -> str:
    r = client.put("/api/v1/quality/checklist/results", json={
        "project_id": pid, "item_code": code, "verdict": "fail", "episode": "第一集",
        "shot_uid": "sh-1", "shot_code": "E1-S001", "note": note})
    assert r.status_code == 200, r.text
    return r.json()["result"]["id"]


def base(pid: str) -> str:
    return f"/api/v1/projects/{pid}/handoff"


class TestShape:
    def test_empty_project_still_produces_a_sheet_with_blockers(self):
        p = _project()
        data = client.get(base(p)).json()
        assert len(data["signatures"]) == 3
        assert [s["level"] for s in data["signatures"]] == ["一级", "二级", "三级"]
        assert all(not s["name"] and not s["signature"] for s in data["signatures"])
        keys = {c["key"] for c in data["checks"]}
        assert {"script", "assets", "figure", "director", "boards", "qc_trial", "qc_final",
                "rework", "release", "spec"} <= keys
        assert any(c["key"] == "release" and c["status"] == "missing" for c in data["blockers"])

    def test_missing_project_is_404(self):
        assert client.get("/api/v1/projects/nope/handoff").status_code == 404

    def test_episode_is_resolved_automatically_for_a_single_episode_project(self):
        p = _project()
        _episode(p, 1)
        data = client.get(base(p)).json()
        assert data["scope"]["episode_no"] == 1
        assert data["scope"]["label"] == "第 01 集"


class TestChecks:
    def test_script_asset_and_figure_state_is_reported_honestly(self):
        p = _project()
        _episode(p, 1, script="第一场 咖啡馆 日 内\n温以宁把信塞回去。")
        _asset(p, "温以宁", status="draft", images=["/media/a.png"])
        data = client.get(base(p)).json()
        by_key = {c["key"]: c for c in data["checks"]}
        assert by_key["script"]["status"] == "ok"
        assert by_key["assets"]["status"] == "warn" and "温以宁" in by_key["assets"]["detail"]
        assert by_key["figure"]["status"] == "ok"
        assert data["assets"]["with_figure"] == 1

    def test_locked_assets_without_cover_are_flagged(self):
        p = _project()
        _episode(p, 1)
        _asset(p, "傅景行", status="locked")
        by_key = {c["key"]: c for c in client.get(base(p)).json()["checks"]}
        assert by_key["assets"]["status"] == "ok"
        assert by_key["figure"]["status"] == "warn" and "傅景行" in by_key["figure"]["detail"]

    def test_qc_fail_is_a_warning_and_appears_in_the_appendix(self):
        p = _project()
        _episode(p, 1)
        _qc_fail(p)
        data = client.get(base(p)).json()
        by_key = {c["key"]: c for c in data["checks"]}
        assert by_key["qc_final"]["status"] == "warn"
        assert "不通过" in by_key["qc_final"]["detail"]
        assert data["qc"]["final"]["fails"][0]["code"] == "QCF-DETAIL-01"
        sheet = client.get(base(p) + "/sheet.md").text
        assert "QCF-DETAIL-01" in sheet and "右手六指" in sheet

    def test_unassigned_rework_orders_are_called_out(self):
        p = _project()
        _episode(p, 1)
        result = _qc_fail(p)
        client.post(f"/api/v1/quality/checklist/results/{result}/rework", json={})
        data = client.get(base(p)).json()
        by_key = {c["key"]: c for c in data["checks"]}
        assert by_key["rework"]["status"] == "warn"
        assert "未指派" in by_key["rework"]["detail"]
        assert data["rework"]["items"][0]["label"].startswith("RW-")

    def test_saved_release_shows_version_and_digest(self):
        p = _project()
        _episode(p, 1)
        r = client.post(f"/api/v1/projects/{p}/files/publish",
                        json={"version": "1.0.0", "export_layout": "standard"})
        assert r.status_code == 200, r.text
        data = client.get(base(p)).json()
        assert data["release"]["version"] == "v1.0.0"
        assert len(data["release"]["sha256"]) == 64
        by_key = {c["key"]: c for c in data["checks"]}
        assert by_key["release"]["status"] == "ok"
        assert not any(c["key"] == "release" for c in data["blockers"])

    def test_unknown_release_version_is_404(self):
        p = _project()
        _episode(p, 1)
        assert client.get(base(p) + "?version=9.9.9").status_code == 404


class TestSheet:
    def test_sheet_is_markdown_with_three_blank_signature_rows(self):
        p = _project()
        _episode(p, 1)
        r = client.get(base(p) + "/sheet.md")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/markdown")
        assert "filename*=UTF-8''" in r.headers["content-disposition"]
        sheet = r.text
        assert "# 交付交接确认单" in sheet
        assert "## 五、三级签字" in sheet
        for level in ("一级", "二级", "三级"):
            assert f"| {level} |" in sheet
        assert "系统不代签" in sheet

    def test_unchecked_items_are_rendered_as_empty_boxes(self):
        p = _project()
        _episode(p, 1)
        sheet = client.get(base(p) + "/sheet.md").text
        assert "- [x] 本集剧本文档已保存" in sheet
        assert "- [ ] 交付版本已生成" in sheet

    def test_header_counts_match_the_body(self):
        p = _project()
        _episode(p, 1)
        r = client.get(base(p) + "/sheet.md")
        data = client.get(base(p)).json()
        assert int(r.headers["x-handoff-blockers"]) == len(data["blockers"])

    def test_episode_filter_selects_one_episode(self):
        p = _project()
        _episode(p, 1)
        _episode(p, 2, script="第二场 走廊 夜 内")
        data = client.get(base(p) + "?episode_no=2").json()
        assert data["scope"]["episode_no"] == 2 and data["scope"]["label"] == "第 02 集"
        assert client.get(base(p) + "?episode_no=9").status_code == 404
        assert client.get(base(p) + "?episode_no=0").status_code == 400

    def test_pipe_characters_do_not_break_the_table(self):
        p = _project()
        _episode(p, 1, script="对白里有 a|b 这样的竖线")
        _qc_fail(p, note="声音|画面都错")
        sheet = client.get(base(p) + "/sheet.md").text
        assert "声音／画面都错" in sheet


class TestAssetCsv:
    """资产清单 CSV：交付时要能一眼核对「每个资产用哪张图」。"""

    def _row(self, csv_text: str, name: str) -> list[str]:
        import csv as _csv
        import io as _io
        rows = list(_csv.DictReader(_io.StringIO(csv_text.lstrip("﻿"))))
        return next(r for r in rows if r["资产名称"] == name)

    def test_csv_has_bom_crlf_and_chinese_header(self):
        p = _project()
        _episode(p, 1)
        _asset(p, "温以宁")
        r = client.get(base(p) + "/assets.csv")
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/csv")
        assert "filename*=UTF-8''" in r.headers["content-disposition"]
        body = r.content.decode("utf-8-sig")
        assert body.splitlines()[0].startswith("资产 ID,资产名称,类型")
        assert "\r\n" in body

    def test_current_image_and_review_counts_come_from_the_archive(self):
        p = _project()
        _episode(p, 1)
        aid = _asset(p, "温以宁")
        for name in ("front.png", "side.png"):
            r = client.post("/api/v1/asset-images", json={
                "url": "/media/" + name, "asset_type": "character", "asset_id": aid,
                "project_id": p, "role": "front" if "front" in name else "side"})
            assert r.status_code == 200, r.text
            image_id = r.json()["image"]["id"]
            if "front" in name:
                client.patch(f"/api/v1/asset-images/{image_id}",
                             json={"review_status": "approved", "is_current": True})
        row = self._row(client.get(base(p) + "/assets.csv").text, "温以宁")
        assert row["当前图"] == "/media/front.png"
        assert row["图片数"] == "2"
        assert row["已通过"] == "1"
        assert row["待审核"] == "1"

    def test_asset_without_archive_falls_back_to_cover(self):
        p = _project()
        _episode(p, 1)
        _asset(p, "傅景行", cover="/media/cover.png")
        row = self._row(client.get(base(p) + "/assets.csv").text, "傅景行")
        assert row["当前图"] == "/media/cover.png"
        assert row["图片数"] == "0"

    def test_shared_global_asset_is_marked(self):
        p = _project()
        _episode(p, 1)
        other = _project()
        global_id = _asset(other, "共用教室", asset_type="scene")
        with connect() as con:
            con.execute("UPDATE visual_assets SET scope='global', project_id=NULL WHERE id=?", (global_id,))
        # 引用全局资产走 /refs（前端也是这么做的），绑定镜头本身不建项目引用。
        r = client.post(f"/api/v1/visual-assets/{global_id}/refs", json={"project_id": p})
        assert r.status_code == 200, r.text
        row = self._row(client.get(base(p) + "/assets.csv").text, "共用教室")
        assert row["是否共享"] == "是"

    def test_unknown_version_is_404(self):
        p = _project()
        _episode(p, 1)
        assert client.get(base(p) + "/assets.csv?version=9.9.9").status_code == 404
