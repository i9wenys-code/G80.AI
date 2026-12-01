"""身份保真：镜头帧 vs 角色参考图组，逐视角打分。

原则只有一条：**有真嵌入模型才给嵌入相似度，没有就明说缺什么**。
所以这里用假 provider 稳定地测「有模型时」的全部判定分支，再用「没有模型」测降级路径，
两者都不允许出现「没算出分却给了数」的情况。
"""
import json
import os
import tempfile
import uuid
from pathlib import Path

import pytest

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-identity-test-")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app import identity_embeddings as identity  # noqa: E402
from app.main import MEDIA_ROOT, app, connect, now  # noqa: E402

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


class FakeProvider(identity._CachedProvider):
    """按文件名决定返回什么：向量、无人脸、还是报错。

    继承 `_CachedProvider` 是为了让缓存逻辑本身也被测到，而不是被一个假实现短路掉。
    """

    name = "fake_embedding"
    model = "fake-arcface"

    def __init__(self, vectors=None, no_face=(), errors=None):
        self.vectors = vectors or {}
        self.no_face = set(no_face)
        self.errors = errors or {}
        self.calls = []

    def availability(self):
        return {"name": self.name, "model": self.model, "available": True, "reason": ""}

    def embed(self, path):
        self.calls.append(str(path))
        name = Path(path).name
        if name in self.errors:
            return {"ok": False, "reason": self.errors[name]}
        if name in self.no_face:
            return {"ok": True, "face_found": False, "face_count": 0, "width": 100, "height": 100}
        return {"ok": True, "face_found": True, "face_count": 1, "width": 100, "height": 100,
                "vector": self.vectors[name]}


class BrokenProvider:
    name = "broken"
    model = "broken"

    def availability(self):
        raise RuntimeError("onnxruntime 加载失败")


@pytest.fixture
def media(monkeypatch, tmp_path):
    """独立的媒体目录 + 三个参考图一个镜头图。"""
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr("app.main.MEDIA_ROOT", root)
    ids = {}
    for name in ("shot.png", "front.png", "side.png", "detail.png"):
        path = root / name
        Image.new("RGB", (96, 96), (120, 80, 60)).save(path)
        mid = "m-" + uuid.uuid4().hex[:10]
        with connect() as con:
            con.execute("INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)",
                        (mid, name, name, "image/png", path.stat().st_size, "identity-test", now()))
        ids[name] = mid
    return root, ids


def _character(reference_media_id, views=None, name="温以宁"):
    cid = "c-" + uuid.uuid4().hex[:10]
    data = {"id": cid, "name": name, "reference_media_id": reference_media_id,
            "reference_views": views or []}
    with connect() as con:
        con.execute("INSERT INTO continuity_characters VALUES(?,?,?,?)",
                    (cid, json.dumps(data, ensure_ascii=False), now(), now()))
    return cid


def _check(character_id, shot_media_id):
    return client.post("/api/v1/continuity/visual-check",
                       json={"character_id": character_id, "shot_media_id": shot_media_id})


@pytest.fixture
def use_provider(monkeypatch):
    saved = identity.providers()
    monkeypatch.setattr(identity, "_CACHE", {})
    yield identity.register_provider
    identity.restore_providers(saved)
    monkeypatch.setattr(identity, "_CACHE", {})


# ---- 能力探测 -------------------------------------------------------------

def test_capability_endpoint_is_honest_about_what_is_missing():
    r = client.get("/api/v1/continuity/identity-capability")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] in {"face_embedding", "coarse_fallback", "unavailable"}
    assert isinstance(body["embedding"]["providers"], list) and body["embedding"]["providers"]
    if not body["embedding"]["available"]:
        assert body["embedding"]["reason"], "不可用时必须说明缺什么"
    assert body["thresholds"]["review"] < body["thresholds"]["match"]


def test_broken_provider_does_not_break_probing(monkeypatch):
    saved = identity.providers()
    identity.register_provider(BrokenProvider())
    try:
        report = identity.choose_provider()[1]
        assert report[0]["name"] == "broken" and report[0]["available"] is False
        assert "onnxruntime 加载失败" in report[0]["reason"]
    finally:
        identity.restore_providers(saved)


def test_cosine_is_plain_python_and_rejects_bad_input():
    assert identity.cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert identity.cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert identity.cosine([1, 0], [1, 0, 0]) is None
    assert identity.cosine([0, 0], [1, 0]) is None


def test_thresholds_from_env_are_sane(monkeypatch):
    monkeypatch.setenv("80ERA_FACE_MATCH_THRESHOLD", "0.5")
    monkeypatch.setenv("80ERA_FACE_REVIEW_THRESHOLD", "0.6")
    limits = identity.thresholds()
    assert limits["match"] == 0.5 and limits["review"] < limits["match"]
    monkeypatch.setenv("80ERA_FACE_MATCH_THRESHOLD", "not-a-number")
    assert identity.thresholds()["match"] == identity.DEFAULT_MATCH_THRESHOLD


# ---- 参数与 404 ------------------------------------------------------------

def test_validation_and_missing_rows(media):
    root, ids = media
    assert client.post("/api/v1/continuity/visual-check", json={}).status_code == 400
    assert _check("no-such-character", ids["shot.png"]).status_code == 404
    cid = _character(ids["front.png"])
    assert _check(cid, "no-such-media").status_code == 404
    bare = _character("")
    assert _check(bare, ids["shot.png"]).status_code == 400
    with connect() as con:
        con.execute("UPDATE media_assets SET stored_name='gone.png' WHERE id=?", (ids["detail.png"],))
    only_missing = _character(ids["detail.png"])
    assert _check(only_missing, ids["shot.png"]).status_code == 404


# ---- 有嵌入模型 ------------------------------------------------------------

def test_three_views_are_scored_independently(media, use_provider):
    root, ids = media
    use_provider(FakeProvider(vectors={
        "shot.png": [1.0, 0.0, 0.0],
        "front.png": [1.0, 0.0, 0.0],       # 完全相同 -> 1.00
        "side.png": [0.9, 0.4358898943540674, 0.0],  # cos ~0.9*? 见下
        "detail.png": [0.0, 1.0, 0.0],      # 正交 -> 0
    }))
    cid = _character(ids["front.png"], views=[
        {"view": "front", "media_id": ids["front.png"]},
        {"view": "side", "media_id": ids["side.png"]},
        {"view": "detail", "media_id": ids["detail.png"]},
    ])
    r = _check(cid, ids["shot.png"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["method"] == "face_embedding"
    assert body["embedding"]["available"] is True
    assert body["identity_verified"] is False
    # 主参考图和 front 指向同一个 media_id：按 media_id 去重，只算一次，记在主图名下。
    assert body["reference_views"] == 3
    by_view = {v["view"]: v for v in body["views"]}
    assert set(by_view) == {"primary", "side", "detail"}
    assert by_view["primary"]["score"] == 100
    assert by_view["primary"]["status"] == "likely_same_person"
    assert by_view["detail"]["score"] == 0
    assert by_view["detail"]["status"] == "likely_different_person"
    # 余弦 0.9 落在灰区（0.30 <= 0.9 < 0.45? 不是），这里只断言分档与阈值一致。
    limits = body["embedding"]["thresholds"]
    for view in body["views"]:
        if view["similarity"] >= limits["match"]:
            assert view["status"] == "likely_same_person"
        elif view["similarity"] >= limits["review"]:
            assert view["status"] == "review_required"
        else:
            assert view["status"] == "likely_different_person"
    assert body["best_view"] == "primary"
    assert body["similarity_score"] == 100
    assert "不是身份核验" in body["limitations"]


def test_gray_zone_and_low_score_are_distinguished(media, use_provider):
    root, ids = media
    # 余弦 0.35：高于复核线、低于判定线 -> review_required。
    use_provider(FakeProvider(vectors={
        "shot.png": [1.0, 0.0],
        "front.png": [0.35, 0.9367496997597598],
    }))
    cid = _character(ids["front.png"])
    body = _check(cid, ids["shot.png"]).json()
    view = body["views"][0]
    assert view["status"] == "review_required"
    assert view["similarity"] == pytest.approx(0.35, abs=1e-6)
    assert 0 < view["score"] < 100
    assert body["status"] == "review_required"


def test_missing_face_in_one_view_does_not_hide_the_others(media, use_provider):
    root, ids = media
    provider = FakeProvider(
        vectors={"shot.png": [1.0, 0.0], "front.png": [1.0, 0.0]},
        no_face={"side.png"},
        errors={"detail.png": "inference_failed: onnx 崩溃"},
    )
    use_provider(provider)
    cid = _character(ids["front.png"], views=[
        {"view": "front", "media_id": ids["front.png"]},
        {"view": "side", "media_id": ids["side.png"]},
        {"view": "detail", "media_id": ids["detail.png"]},
    ])
    body = _check(cid, ids["shot.png"]).json()
    views = {v["view"]: v for v in body["views"]}
    assert views["primary"]["status"] == "likely_same_person"  # 主图 = front.png
    assert views["side"]["status"] == "review_required" and views["side"]["score"] is None
    assert views["detail"]["status"] == "unavailable"
    assert "onnx 崩溃" in views["detail"]["message"]
    assert body["scored_views"] == 1
    assert body["status"] == "likely_same_person"


def test_no_face_in_shot_marks_every_view_for_review(media, use_provider):
    root, ids = media
    use_provider(FakeProvider(vectors={"front.png": [1.0, 0.0]}, no_face={"shot.png"}))
    cid = _character(ids["front.png"])
    body = _check(cid, ids["shot.png"]).json()
    assert body["status"] == "review_required"
    assert body["similarity_score"] is None
    assert all(v["score"] is None for v in body["views"])
    assert "镜头图未检测到清晰人脸" in body["views"][0]["message"]


def test_embedding_is_cached_per_file(media, use_provider):
    root, ids = media
    provider = FakeProvider(vectors={"shot.png": [1.0, 0.0], "front.png": [1.0, 0.0]})
    use_provider(provider)
    cid = _character(ids["front.png"])
    first = _check(cid, ids["shot.png"]).json()
    calls_after_first = len(provider.calls)
    second = _check(cid, ids["shot.png"]).json()
    assert second["similarity_score"] == first["similarity_score"]
    assert len(provider.calls) == calls_after_first  # 同一文件不重复推理


# ---- 没有嵌入模型：降级 -----------------------------------------------------

def test_without_embedding_it_says_what_is_missing(media, monkeypatch):
    root, ids = media

    def no_provider():
        return None, [{"name": "insightface", "available": False, "reason": "缺少 insightface（未安装）"}]

    monkeypatch.setattr(identity, "choose_provider", no_provider)
    monkeypatch.setattr(identity, "coarse_available",
                        lambda: {"available": False, "reason": "缺少 haarcascade_frontalface_default.xml"})
    cid = _character(ids["front.png"])
    body = _check(cid, ids["shot.png"]).json()
    assert body["method"] == "opencv_haar_face_detection_plus_face_crop_dhash"
    assert body["embedding"]["available"] is False
    assert "insightface" in body["embedding"]["reason"]
    assert body["coarse_fallback"]["available"] is False
    assert body["status"] == "unavailable"
    assert body["similarity_score"] is None
    assert body["identity_verified"] is False


def test_coarse_fallback_scores_when_haar_is_present(media, monkeypatch):
    root, ids = media
    monkeypatch.setattr(identity, "choose_provider",
                        lambda: (None, [{"name": "insightface", "available": False, "reason": "未安装"}]))
    monkeypatch.setattr(identity, "coarse_available", lambda: {"available": True})

    def fake_hash(path):
        name = Path(path).name
        if name == "shot.png":
            return {"available": True, "face_found": True, "face_count": 1, "width": 96, "height": 96,
                    "dhash": "0000000000000000"}
        if name == "front.png":
            return {"available": True, "face_found": True, "face_count": 1, "width": 96, "height": 96,
                    "dhash": "0000000000000000"}
        return {"available": True, "face_found": False, "face_count": 0, "width": 96, "height": 96}

    monkeypatch.setattr("app.main._face_crop_and_hash", fake_hash)
    cid = _character(ids["front.png"], views=[{"view": "side", "media_id": ids["side.png"]}])
    body = _check(cid, ids["shot.png"]).json()
    views = {v["view"]: v for v in body["views"]}
    assert views["primary"]["method"] == "coarse_dhash"
    assert views["primary"]["score"] == 100 and views["primary"]["status"] == "coarse_match"
    assert views["side"]["status"] == "review_required" and views["side"]["score"] is None
    assert body["method"] == "opencv_haar_face_detection_plus_face_crop_dhash"
    assert body["identity_verified"] is False
