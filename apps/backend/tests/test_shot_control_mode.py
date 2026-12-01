"""分镜的生成方式（control_mode）与代表作标记（hero）。

为什么要有这两个字段：
- 同一场戏里，「对视近景」靠定妆图重画脸就够了，「递照片的手」必须有参考图，
  「推门进门的动作」得用首帧驱动。原来只有一个全局 video_policy，等于让所有镜头
  走同一条路，选错也没人知道。
- hero 是「这一镜代表本集质量」的标记：试拍先拍它，验收先看它，而不是靠人记。
"""
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-control-mode-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import storyboards

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _board(payload: dict) -> dict:
    r = client.post("/api/v1/storyboards", json={
        "title": "生成方式" + uuid.uuid4().hex[:4], "source": "manual", "payload": payload})
    assert r.status_code == 200, r.text
    return r.json()["board"]


def _shot(**extra) -> dict:
    return {"scene": "会议室 - 日", "description": "林知夏推门走进会议室",
            "dialogue": "", "shot_size": "中景", "camera_move": "固定镜头",
            "duration_sec": 4, "prompt": "会议室，白天，冷白光", **extra}


class TestNormalizeControlMode:
    def test_known_values(self):
        for mode in ("ref_asset", "i2v", "first_last"):
            assert storyboards.normalize_control_mode(mode) == mode

    def test_chinese_and_aliases(self):
        assert storyboards.normalize_control_mode("参考图") == "ref_asset"
        assert storyboards.normalize_control_mode("首帧") == "i2v"
        assert storyboards.normalize_control_mode("首尾帧") == "first_last"
        assert storyboards.normalize_control_mode("Ref-Asset") == "ref_asset"
        assert storyboards.normalize_control_mode("FIRST_LAST") == "first_last"

    def test_unknown_and_empty_stay_empty(self):
        # 空表示「没设过」，界面要能区分「用户选了 Ref-Asset」和「按素材推断」。
        assert storyboards.normalize_control_mode("") == ""
        assert storyboards.normalize_control_mode(None) == ""
        assert storyboards.normalize_control_mode("随便") == ""


class TestEffectiveControlMode:
    def test_explicit_wins(self):
        assert storyboards.effective_control_mode("ref_asset", has_reference=False,
                                                  has_keyframe=False) == "ref_asset"
        assert storyboards.effective_control_mode("i2v", has_reference=True,
                                                  has_keyframe=False) == "i2v"

    def test_inferred_from_materials(self):
        assert storyboards.effective_control_mode("", has_reference=True,
                                                  has_keyframe=False) == "ref_asset"
        assert storyboards.effective_control_mode("", has_reference=False,
                                                  has_keyframe=True) == "i2v"

    def test_bound_keyframe_beats_reference(self):
        """已经有绑定首帧时不该再重画脸，先按 I2V 走。"""
        assert storyboards.effective_control_mode("", has_reference=True,
                                                  has_keyframe=True) == "i2v"

    def test_nothing_to_reference_falls_back_to_text(self):
        assert storyboards.effective_control_mode("", has_reference=False,
                                                  has_keyframe=False) == "text"


class TestBoardRoundTrip:
    def test_control_mode_and_hero_are_persisted(self):
        board = _board({"episodes": [{"title": "第一集", "shots": [
            _shot(control_mode="i2v", hero=True),
            _shot(control_mode="参考图"),
            _shot(),
        ]}]})
        shots = board["payload"]["episodes"][0]["shots"]
        assert shots[0]["control_mode"] == "i2v" and shots[0]["hero"] is True
        assert shots[1]["control_mode"] == "ref_asset" and shots[1]["hero"] is False
        assert shots[2]["control_mode"] == "" and shots[2]["hero"] is False

    def test_round_trip_through_update(self):
        board = _board({"episodes": [{"title": "第一集", "shots": [_shot()]}]})
        payload = dict(board["payload"])
        payload["episodes"][0]["shots"][0]["control_mode"] = "first_last"
        payload["episodes"][0]["shots"][0]["hero"] = True
        r = client.put(f"/api/v1/storyboards/{board['id']}", json={"payload": payload})
        assert r.status_code == 200, r.text
        shot = r.json()["board"]["payload"]["episodes"][0]["shots"][0]
        assert shot["control_mode"] == "first_last" and shot["hero"] is True

    def test_junk_control_mode_does_not_break_save(self):
        board = _board({"episodes": [{"title": "第一集", "shots": [_shot(control_mode="魔法")]}]})
        shot = board["payload"]["episodes"][0]["shots"][0]
        assert shot["control_mode"] == "", "认不出的取值按「没设置」处理，不报错也不瞎猜"


class TestGuidance:
    def test_guidance_reports_effective_mode_and_heroes(self):
        """试拍建议要把「实际会怎么生成」说清楚，否则用户设了 i2v 也不知道是否生效。"""
        project = client.post("/api/v1/projects", json={
            "name": "生成方式" + uuid.uuid4().hex[:6], "type": "drama"}).json()
        board = client.post("/api/v1/storyboards", json={
            "title": "建议", "source": "manual", "project_id": project["id"],
            "payload": {"episodes": [{"title": "第一集", "shots": [
                _shot(control_mode="i2v", hero=True),
                _shot(description="林知夏递出那张泛黄的照片", shot_size="特写"),
            ]}]}}).json()["board"]
        # 给第二镜绑一个带封面的角色资产，验证「没设置时按素材推断成 Ref-Asset」。
        asset = client.post("/api/v1/visual-assets", json={
            "name": "林知夏", "asset_type": "character", "scope": "project",
            "project_id": project["id"], "code": "CH001", "summary": "中长发",
            "cover_url": "/media/cover.png", "attributes": {}}).json()["asset"]
        second_uid = board["payload"]["episodes"][0]["shots"][1]["id"]
        client.post("/api/v1/visual-assets/bindings", json={
            "asset_id": asset["id"], "project_id": project["id"],
            "shot_uid": second_uid, "shot_code": "S01-02"})

        r = client.get(f"/api/v1/projects/{project['id']}/director/guidance/{board['id']}/0")
        assert r.status_code == 200, r.text
        data = r.json()
        first, second = data["shots"]
        assert first["control_mode"] == "i2v"
        assert first["control_mode_effective"] == "i2v"
        assert first["hero"] is True
        assert second["control_mode"] == ""
        assert second["control_mode_effective"] == "ref_asset", "有参考图就按 Ref-Asset 推断"
        assert second["reference_count"] == 1
        assert data["hero_shot_ids"] == [board["payload"]["episodes"][0]["shots"][0]["id"]]
        assert [m["id"] for m in data["control_modes"]] == ["ref_asset", "i2v", "first_last"]

    def test_control_mode_labels_are_offered(self):
        assert set(storyboards.CONTROL_MODE_LABELS) == {"ref_asset", "i2v", "first_last"}
        assert all(storyboards.CONTROL_MODE_LABELS.values())
