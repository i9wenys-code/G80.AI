"""资产多参考图（A3）：角度归一、排序取前三、版本快照优先、封面兜底、绑定输出形状。

一张 cover_url 同时撑身份/服装/光线三个锚点，是出片脸漂的直接原因。
这里把「图组怎么存、按什么顺序喂给工作流、喂了几张怎么记账」钉死。
"""
import json
import os
import tempfile
import unittest.mock
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-ref-images-test-")

from fastapi.testclient import TestClient
from app.main import app, connect
from app import quick_test, trial_production as tp, visual_assets as va

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _project() -> dict:
    r = client.post("/api/v1/projects", json={
        "name": "多参考图" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()


def _upload(name: str = "ref.png") -> str:
    r = client.post("/api/v1/media/upload", files={"file": (name, PNG, "image/png")},
                    data={"purpose": "visual_asset"})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def _asset(project_id: str, **extra) -> dict:
    r = client.post("/api/v1/visual-assets", json={
        "name": "林知夏", "asset_type": "character", "scope": "project",
        "project_id": project_id, "summary": "女主", **extra})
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


# ---------------------------------------------------------------- 角度归一


class TestNormalizeAngle:
    def test_chinese_and_degree_aliases(self):
        assert va.normalize_angle("正面") == "front"
        assert va.normalize_angle("45°") == "three_quarter"
        assert va.normalize_angle("45度") == "three_quarter"
        assert va.normalize_angle("侧面") == "side"
        assert va.normalize_angle("背面") == "back"
        assert va.normalize_angle("局部") == "detail"

    def test_english_aliases(self):
        assert va.normalize_angle("3/4") == "three_quarter"
        assert va.normalize_angle("Profile") == "side"
        assert va.normalize_angle("closeup") == "detail"

    def test_decorated_wording_still_matches(self):
        assert va.normalize_angle("45°俯拍") == "three_quarter"
        assert va.normalize_angle("正面特写") == "front"

    def test_unknown_falls_back_to_front(self):
        # 认不出不丢图：放最前面当正面兜底，总比悄悄少一张强
        assert va.normalize_angle("") == "front"
        assert va.normalize_angle("从左后方斜拍") == "front"


class TestNormalizeRefImages:
    def test_orders_front_then_three_quarter_then_side(self):
        images = va.normalize_ref_images([
            {"url": "/media/side.png", "angle": "侧面"},
            {"url": "/media/front.png", "angle": "正面"},
            {"url": "/media/q.png", "angle": "45°"},
        ])
        assert [x["angle"] for x in images] == ["front", "three_quarter", "side"]
        assert images[0]["angle_label"] == "正面"

    def test_dirty_entries_are_skipped(self):
        images = va.normalize_ref_images([None, "not-a-url?", {"url": ""}, {"angle": "正面"},
                                          {"url": "/media/ok.png"}])
        assert [x["url"] for x in images] == ["not-a-url?", "/media/ok.png"]

    def test_json_string_and_non_list_are_tolerated(self):
        assert va.normalize_ref_images(json.dumps([{"url": "/media/a.png"}]))[0]["url"] == "/media/a.png"
        assert va.normalize_ref_images(None) == []
        assert va.normalize_ref_images("not json") == []


class TestCanonicalAttributes:
    def test_normalizes_and_dedupes(self):
        out = va.canonical_attributes({"identity": "女主", "ref_images": [
            {"url": "/media/a.png", "angle": "45°", "note": "近景"},
            {"url": "/media/b.png", "angle": "正面"},
            {"url": "/media/a.png", "angle": "侧面"},
        ]})
        assert out["identity"] == "女主"
        assert [x["url"] for x in out["ref_images"]] == ["/media/b.png", "/media/a.png"]
        assert out["ref_images"][1] == {"url": "/media/a.png", "angle": "three_quarter", "note": "近景"}

    def test_empty_list_survives_so_user_can_clear(self):
        assert va.canonical_attributes({"ref_images": []}) == {"ref_images": []}

    def test_no_ref_images_is_untouched(self):
        assert va.canonical_attributes({"identity": "x"}) == {"identity": "x"}


# ---------------------------------------------------------------- 取图顺序


class TestReferenceImages:
    def test_snapshot_wins_over_current_asset(self):
        # 绑定承诺的是当时那一版：资产后来补的图不能偷偷混进来
        snapshot = {"attributes": {"ref_images": [{"url": "/media/old.png", "angle": "正面"}]},
                    "cover_url": ""}
        with connect() as con:
            asset = con.execute("SELECT * FROM visual_assets LIMIT 0").fetchone()
        images = va.reference_images(snapshot, asset)
        assert [x["url"] for x in images] == ["/media/old.png"]

    def test_falls_back_to_current_when_snapshot_has_none(self):
        snapshot = {"attributes": {}, "cover_url": ""}
        row = {"attributes": json.dumps({"ref_images": [{"url": "/media/new.png"}]}), "cover_url": ""}
        images = va.reference_images(snapshot, row)
        assert [x["url"] for x in images] == ["/media/new.png"]

    def test_cover_becomes_front_when_no_front_labelled(self):
        snapshot = {"attributes": {"ref_images": [{"url": "/media/q.png", "angle": "45°"}]},
                    "cover_url": "/media/cover.png"}
        images = va.reference_images(snapshot, None)
        assert [x["angle"] for x in images] == ["front", "three_quarter"]
        assert images[0]["url"] == "/media/cover.png"
        assert images[0]["note"] == "主参考图"

    def test_cover_not_duplicated_when_already_in_group(self):
        snapshot = {"attributes": {"ref_images": [{"url": "/media/cover.png", "angle": "45°"}]},
                    "cover_url": "/media/cover.png"}
        images = va.reference_images(snapshot, None)
        assert [x["url"] for x in images] == ["/media/cover.png"]


# ---------------------------------------------------------------- 接口与绑定


class TestAssetApi:
    def test_create_normalizes_ref_images(self):
        project = _project()
        front, quarter = _upload("front.png"), _upload("q.png")
        asset = _asset(project["id"], attributes={"ref_images": [
            {"url": quarter, "angle": "45°"}, {"url": front, "angle": "正面"}]})
        stored = asset["attributes"]["ref_images"]
        assert [x["angle"] for x in stored] == ["front", "three_quarter"]
        assert stored[0]["url"] == front

    def test_patch_can_clear_ref_images(self):
        project = _project()
        asset = _asset(project["id"], attributes={"ref_images": [{"url": _upload(), "angle": "正面"}]})
        r = client.patch(f"/api/v1/visual-assets/{asset['id']}", json={"attributes": {"ref_images": []}})
        assert r.status_code == 200, r.text
        assert r.json()["asset"]["attributes"]["ref_images"] == []


class TestBindingView:
    def test_audio_binding_carries_no_reference_images(self):
        """音色 / 配乐绑定到镜头只是备注：就算有人给它传了图，也不能进参考图注入。"""
        project = _project()
        cover = _upload("voice.png")
        asset = _asset(project["id"], asset_type="audio", name="林知夏·音色",
                       cover_url=cover, attributes={"ref_images": [{"url": cover, "angle": "正面"}]})
        _bind(project["id"], asset["id"])
        item = _resolved(project["id"])["bindings"][0]
        assert item["asset_type"] == "audio"
        assert item["references"] == [] and item["reference_paths"] == []

    def test_references_and_paths_are_ordered_and_only_existing(self):
        project = _project()
        front, quarter, missing = _upload("front.png"), _upload("q.png"), "/media/does-not-exist.png"
        asset = _asset(project["id"], cover_url=front, attributes={"ref_images": [
            {"url": quarter, "angle": "45°"},
            {"url": missing, "angle": "侧面"},
            {"url": front, "angle": "正面"},
        ]})
        _bind(project["id"], asset["id"])
        item = _resolved(project["id"])

        refs = item["bindings"][0]["references"]
        assert [x["angle"] for x in refs] == ["front", "three_quarter", "side"]
        assert len(item["bindings"][0]["reference_paths"]) == 2, "丢了的图不能算进可注入张数"
        assert refs[2]["path"] is None
        # 主参考图 = 第一张真实存在的图
        assert item["bindings"][0]["cover_url"] == front

    def test_caps_at_three_images(self):
        project = _project()
        urls = [_upload(f"a{i}.png") for i in range(5)]
        asset = _asset(project["id"], attributes={"ref_images": [
            {"url": u, "angle": a} for u, a in zip(
                urls, ["detail", "back", "side", "45°", "正面"])]})
        _bind(project["id"], asset["id"])
        refs = _resolved(project["id"])["bindings"][0]["references"]
        assert [x["angle"] for x in refs] == ["front", "three_quarter", "side"]

    def test_reference_ready_counts_all_angles(self):
        project = _project()
        asset = _asset(project["id"], cover_url=_upload(), attributes={"ref_images": [
            {"url": _upload("a.png"), "angle": "正面"}, {"url": _upload("b.png"), "angle": "45°"}]})
        _bind(project["id"], asset["id"])
        item = _resolved(project["id"])
        assert item["reference_ready"] == 2
        assert item["cover_ready"] == 1


# ---------------------------------------------------------------- 注入


class TestInjectMultiple:
    def test_zip_fills_load_image_nodes(self):
        workflow = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
            "2": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
        }
        with unittest.mock.patch.object(va, "reference_images", return_value=[]):
            out, stats = tp._inject_reference(
                workflow, ["x.png", "y.png", "z.png"], "p", "n", 512, 512, 1, "r")
        assert out["1"]["inputs"]["image"] == "x.png"
        assert out["2"]["inputs"]["image"] == "y.png"
        assert stats == {"load_image_nodes": 2, "images_provided": 3, "injected": 2}
        assert "_reference_injection" not in out, "统计不能写进节点表，ComfyUI 会把键当节点 id"


class TestI2IDryRunMultiple:
    def _wf_dir(self) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="wf-"))
        (folder / "z-image图生图.json").write_text(json.dumps({
            "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "bad"}},
            "4": {"class_type": "VAEEncode", "inputs": {"pixels": ["1", 0]}},
            "5": {"class_type": "KSamplerAdvanced", "inputs": {
                "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
                "noise_seed": 1, "denoise": 1.0}},
        }, ensure_ascii=False), encoding="utf-8")
        return folder

    def _png(self, folder: Path, name: str) -> Path:
        path = folder / name
        path.write_bytes(PNG)
        return path

    def test_multiple_refs_are_recorded_and_overflow_counted(self):
        run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
        refs = [self._png(run_dir, f"r{i}.png") for i in range(3)]
        with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", self._wf_dir()):
            record = tp._i2i_dry_run(refs, "药鼎前的林知夏", "bad", run_dir, "SHOT01",
                                     object_info={"anything": {}})
        assert record["ready"] is True, record["blockers"]
        assert len(record["reference_files"]) == 3
        # 工作流只有 1 个 LoadImage：多出来的两张要如实记账，而不是假装都喂了
        assert record["injected"]["images"] == ["SHOT01-reference-0.png"]
        assert record["injected"]["uncarried_images"] == 2
        assert record["injected"]["load_image_nodes"] == 1

    def test_missing_second_reference_is_named(self):
        run_dir = Path(tempfile.mkdtemp(prefix="dry-"))
        good = self._png(run_dir, "ok.png")
        with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", self._wf_dir()):
            record = tp._i2i_dry_run([good, run_dir / "gone.png"], "p", "n", run_dir, "SHOT02",
                                     object_info={"anything": {}})
        assert record["ready"] is False
        assert any("gone.png" in b for b in record["blockers"])


class TestDryRunEndpoint:
    def test_reference_count_reflects_angle_group(self):
        project = _project()
        asset = _asset(project["id"], cover_url=_upload(), attributes={"ref_images": [
            {"url": _upload("q.png"), "angle": "45°"}]})
        _bind(project["id"], asset["id"])
        with unittest.mock.patch.object(quick_test, "COMFY_WF_DIR", Path(tempfile.mkdtemp())):
            r = client.post("/api/v1/trial-productions/i2i/dry-run", json={
                "project_id": project["id"],
                "shots": [{"shot_uid": "shot-1", "shot_code": "S01-01", "image_prompt": "近景"}],
            })
        assert r.status_code == 200, r.text
        row = r.json()["shots"][0]
        assert row["reference_count"] == 2, "封面兜底正面 + 45° 一共两张"
        assert [x["angle"] for x in row["reference_images"]] == ["front", "three_quarter"]
        assert [x["angle_label"] for x in row["reference_images"]] == ["正面", "45°"]
