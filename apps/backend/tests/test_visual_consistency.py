"""资产一致性策略与禁用提示（D1）：写库归一、绑定带出、提示词拼接。

一张定妆图只管"脸像不像"，管不了"这一版别画成另一个人"。
- consistency：lock 会把资产外观描述压进正向提示词（最多两个资产），auto 不干预，off 连禁用词都不用。
- avoid：这张卡自己不能出现的东西，与图级全局负面词拼在一起，重复的不重复加。
"""
import json
import os
import re
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-consistency-test-")

from fastapi.testclient import TestClient
from app.main import app, connect
from app import visual_assets as va

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

BASE_NEG = "不要多人，不要变脸，不要文字、水印、logo、字幕"


def _project() -> dict:
    r = client.post("/api/v1/projects", json={"name": "一致性" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _asset(project_id: str, **extra) -> dict:
    r = client.post("/api/v1/visual-assets", json={
        "name": "温以宁", "asset_type": "character", "scope": "project",
        "project_id": project_id, "code": "CH001",
        "summary": "约 28 岁女性，中长发及肩，浅色职业装，左手腕一枚细银表", **extra})
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _bind(project_id: str, asset_id: str) -> None:
    r = client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset_id, "project_id": project_id,
        "shot_uid": "shot-1", "shot_code": "S01-01"})
    assert r.status_code == 200, r.text


def _resolved(project_id: str) -> dict:
    with connect() as con:
        return va.resolve_for_shots(con, project_id, [{"shot_uid": "shot-1", "shot_code": "S01-01"}])[0]


class TestNormalizeConsistency:
    def test_known_values(self):
        assert va.normalize_consistency("lock") == "lock"
        assert va.normalize_consistency("auto") == "auto"
        assert va.normalize_consistency("off") == "off"

    def test_chinese_and_aliases(self):
        assert va.normalize_consistency("锁定") == "lock"
        assert va.normalize_consistency("强制") == "lock"
        assert va.normalize_consistency("strict") == "lock"
        assert va.normalize_consistency("关闭") == "off"
        assert va.normalize_consistency("不干预") == "off"

    def test_unknown_falls_back_to_auto(self):
        assert va.normalize_consistency("随便") == "auto"
        assert va.normalize_consistency(None) == "auto"

    def test_bool_is_accepted(self):
        assert va.normalize_consistency(True) == "lock"
        assert va.normalize_consistency(False) == "off"


class TestAssetAvoid:
    def test_string_split_on_common_separators(self):
        assert va.asset_avoid("不戴眼镜、不要换发型，不要浓妆；不戴耳环") == [
            "不戴眼镜", "不要换发型", "不要浓妆", "不戴耳环"]

    def test_list_is_trimmed_and_deduped(self):
        assert va.asset_avoid([" 不戴眼镜 ", "不戴眼镜", "", None, "不要换发型"]) == ["不戴眼镜", "不要换发型"]

    def test_empty_inputs(self):
        assert va.asset_avoid(None) == []
        assert va.asset_avoid(123) == []


class TestComposePrompt:
    def test_lock_prepends_summary(self):
        text = va.compose_prompt("推门走进会议室", [
            {"name": "温以宁", "code": "CH001", "consistency": "lock",
             "summary": "中长发及肩，浅色职业装"}])
        assert text.startswith("【一致性锁定】")
        assert "温以宁（CH001）固定外观：中长发及肩，浅色职业装" in text
        assert text.endswith("推门走进会议室")

    def test_auto_and_off_do_not_touch_prompt(self):
        for mode in ("auto", "off"):
            assert va.compose_prompt("推门走进会议室", [
                {"name": "温以宁", "code": "CH001", "consistency": mode,
                 "summary": "中长发及肩"}]) == "推门走进会议室"

    def test_at_most_two_locks_and_character_first(self):
        refs = [
            {"name": "温以宁", "code": "CH001", "consistency": "lock", "summary": "女主外观"},
            {"name": "会议室", "code": "SC001", "consistency": "lock", "summary": "落地窗与深色长桌"},
            {"name": "旧照片", "code": "PR001", "consistency": "lock", "summary": "泛黄照片"},
        ]
        text = va.compose_prompt("镜头", refs)
        assert "温以宁" in text and "会议室" in text
        assert "旧照片" not in text, "最多锁两个资产，全塞进去会淹没镜头描述"

    def test_empty_summary_is_skipped(self):
        assert va.compose_prompt("镜头", [
            {"name": "温以宁", "consistency": "lock", "summary": "   "}]) == "镜头"


class TestComposeNegative:
    def test_avoid_is_appended(self):
        text = va.compose_negative(BASE_NEG, [{"avoid": ["不戴眼镜", "不要换发型"], "consistency": "auto"}])
        assert text.startswith(BASE_NEG)
        assert "不戴眼镜" in text and "不要换发型" in text

    def test_duplicates_with_base_are_not_repeated(self):
        text = va.compose_negative(BASE_NEG, [{"avoid": ["不要变脸"], "consistency": "auto"}])
        assert re.split(r"[、，,；;]", text).count("不要变脸") == 1, "全局负面词里已有的不再加一遍"

    def test_off_asset_contributes_nothing(self):
        assert va.compose_negative(BASE_NEG, [{"avoid": ["不戴眼镜"], "consistency": "off"}]) == BASE_NEG

    def test_no_refs_returns_base_unchanged(self):
        assert va.compose_negative(BASE_NEG, []) == BASE_NEG
        assert va.compose_negative("", []) == ""


class TestAssetApiRoundTrip:
    def test_create_normalizes_and_persists(self):
        p = _project()
        asset = _asset(p["id"], attributes={"consistency": "锁定", "avoid": "不戴眼镜、不要换发型"})
        assert asset["attributes"]["consistency"] == "lock"
        assert asset["attributes"]["avoid"] == ["不戴眼镜", "不要换发型"]

    def test_patch_can_clear_avoid(self):
        p = _project()
        asset = _asset(p["id"], attributes={"avoid": "不戴眼镜"})
        r = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"attributes": {"avoid": []}})
        assert r.status_code == 200, r.text
        assert r.json()["asset"]["attributes"]["avoid"] == []

    def test_missing_fields_are_not_invented(self):
        p = _project()
        asset = _asset(p["id"], attributes={"ref_images": []})
        assert "consistency" not in asset["attributes"], "没填就不写，别替用户编一个策略"
        assert "avoid" not in asset["attributes"]


class TestBindingCarriesPolicy:
    def test_binding_exposes_consistency_and_avoid(self):
        p = _project()
        asset = _asset(p["id"], attributes={"consistency": "lock", "avoid": ["不戴眼镜"]})
        _bind(p["id"], asset["id"])
        item = _resolved(p["id"])["bindings"][0]
        assert item["consistency"] == "lock"
        assert item["avoid"] == ["不戴眼镜"]

    def test_binding_defaults_to_auto(self):
        p = _project()
        asset = _asset(p["id"])
        _bind(p["id"], asset["id"])
        item = _resolved(p["id"])["bindings"][0]
        assert item["consistency"] == "auto", "没设置策略的资产按 auto 处理"
        assert item["avoid"] == []

    def test_binding_reads_version_snapshot(self):
        """绑定承诺的是当时那一版：资产后来改了策略，已绑定镜头不应跟着变。"""
        p = _project()
        asset = _asset(p["id"], attributes={"consistency": "off", "avoid": ["旧禁用词"]})
        _bind(p["id"], asset["id"])
        r = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={
            "attributes": {"consistency": "lock", "avoid": ["新禁用词"]}, "version_note": "换服装"})
        assert r.status_code == 200, r.text
        assert r.json()["version_no"] == 2, "内容改动必须落一个新版本"
        item = _resolved(p["id"])["bindings"][0]
        assert item["asset_version_no"] == 1
        assert item["consistency"] == "off"
        assert item["avoid"] == ["旧禁用词"]


class TestDryRunUsesPolicy:
    def test_dry_run_rows_report_locked_assets_and_avoid(self):
        p = _project()
        asset = _asset(p["id"], attributes={"consistency": "lock", "avoid": ["不戴眼镜"]})
        _bind(p["id"], asset["id"])
        r = client.post("/api/v1/trial-productions/i2i/dry-run", json={
            "project_id": p["id"],
            "shots": [{"shot_uid": "shot-1", "shot_code": "S01-01", "image_prompt": "走进会议室"}]})
        assert r.status_code == 200, r.text
        row = r.json()["shots"][0]
        assert row["locked_assets"] == ["温以宁"]
        assert row["avoid"] == ["不戴眼镜"]
        # 锁定描述已经进了提示词，所以字符数比原镜头提示词多
        assert row["prompt_chars"] > len("走进会议室")
