"""资产定妆图生成（A5）：本地工作流 / 云端兼容接口两条路，都不能靠"假装成功"过关。

这里验证的几件事：没有工作流就如实报路径；云端没确认费用不发起；已锁定资产不能被
一次生成覆盖；生成结果落 media、落生成记录，能回填到封面或参考图组。
"""
import json
import os
import tempfile
import uuid
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-portrait-test-")

from fastapi.testclient import TestClient

from app.main import MEDIA_ROOT, app, connect  # noqa: I001 —— 先导入 main 再导入依赖它的模块
from app import asset_portrait, pipeline_workflows, quick_test, workstation_bridge

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96


def _project() -> str:
    r = client.post("/api/v1/projects", json={"name": "定妆图" + uuid.uuid4().hex[:6], "type": "drama"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _asset(pid: str, **over) -> str:
    body = {
        "name": "林知夏", "asset_type": "character", "scope": "project", "project_id": pid,
        "code": "CH001",
        "summary": "女主，图书编辑",
        "attributes": {
            "identity": "女主，图书编辑，第 3 集登场",
            "age": "28 岁",
            "appearance": "鹅蛋脸，锁骨发，左眼下一颗小痣",
            "avoid": ["不戴眼镜", "不要换发型"],
            "consistency": "lock",
        },
    }
    body.update(over)
    r = client.post("/api/v1/visual-assets", json=body)
    assert r.status_code == 200, r.text
    return r.json()["asset"]["id"]


def _no_pipeline(monkeypatch) -> Path:
    """把管线目录指到空文件夹：本机仓库里的 workflows/ 不该影响这些用例的结果。"""
    folder = Path(tempfile.mkdtemp(prefix="80era-pipe-empty-"))
    monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
    return folder


def _empty_wf_dir(monkeypatch) -> Path:
    folder = Path(tempfile.mkdtemp(prefix="80era-wf-empty-"))
    monkeypatch.setattr(quick_test, "COMFY_WF_DIR", folder)
    _no_pipeline(monkeypatch)
    return folder


def _wf_dir_with(monkeypatch, *names: str) -> Path:
    folder = Path(tempfile.mkdtemp(prefix="80era-wf-"))
    for name in names:
        (folder / name).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(quick_test, "COMFY_WF_DIR", folder)
    _no_pipeline(monkeypatch)
    return folder


class TestModels:
    def test_models_are_honest_when_nothing_is_configured(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        monkeypatch.setattr(workstation_bridge, "_secret", lambda provider: None)
        data = client.get("/api/v1/asset-portraits/models").json()
        assert data["local"][0]["available"] is False
        assert quick_test.T2I_WORKFLOW in data["local"][0]["reason"]
        by_id = {x["id"]: x for x in data["cloud"]}
        assert by_id["cloud:openai"]["available"] is False
        assert "API Key" in by_id["cloud:openai"]["reason"]
        assert by_id["cloud:minimax"]["available"] is False
        assert "OpenAI 兼容" in by_id["cloud:minimax"]["reason"]
        assert data["default"] == ""

    def test_local_workflows_exclude_img2img(self, monkeypatch):
        _wf_dir_with(monkeypatch, "z-image文生图.json", "z-image图生图.json", "flux文生图.json")
        data = client.get("/api/v1/asset-portraits/models").json()
        names = [x["workflow"] for x in data["local"]]
        assert "z-image文生图.json" in names
        assert "flux文生图.json" in names
        assert "z-image图生图.json" not in names
        assert data["default"] == "local:" + quick_test.T2I_WORKFLOW

    def test_ui_workflow_without_prompt_entry_is_flagged_before_generate(self, monkeypatch):
        """列表阶段就标出「提示词没写入点」的工作流，别等点生成才 400。

        object_info 只放最小节点定义：CLIPTextEncode（文本控件）+ KSampler（连线控件）。
        """
        folder = Path(tempfile.mkdtemp(prefix="80era-wf-"))
        good = {"nodes": [
            {"id": 1, "type": "CLIPTextEncode", "inputs": [], "widgets_values": ["旧提示词"]},
            {"id": 2, "type": "KSampler", "inputs": [
                {"name": "positive", "link": 1}, {"name": "negative", "link": 1}], "widgets_values": [1]},
        ], "links": [[1, 1, 0, 2, 0, "CONDITIONING"]]}
        orphan = {"nodes": [
            {"id": 1, "type": "CLIPTextEncode", "inputs": [], "widgets_values": ["孤岛文本"]},
            {"id": 2, "type": "KSampler", "inputs": [{"name": "positive", "link": None}], "widgets_values": [1]},
        ], "links": []}
        (folder / "ok文生图.json").write_text(json.dumps(good), encoding="utf-8")
        (folder / "坏文生图.json").write_text(json.dumps(orphan), encoding="utf-8")
        monkeypatch.setattr(quick_test, "COMFY_WF_DIR", folder)
        _no_pipeline(monkeypatch)
        object_info = {
            "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}}},
            "KSampler": {"input": {"required": {
                "positive": ["CONDITIONING"], "negative": ["CONDITIONING"],
                "seed": ["INT"]}}},
        }
        monkeypatch.setattr(quick_test, "comfy_get", lambda *a, **k: object_info)
        data = client.get("/api/v1/asset-portraits/models").json()
        by_name = {x["workflow"]: x for x in data["local"] if x.get("workflow")}
        assert by_name["ok文生图.json"]["prompt_ready"] is True
        assert by_name["坏文生图.json"]["prompt_ready"] is False
        assert "没连到采样器" in by_name["坏文生图.json"]["detail"]
        # 只标注不封杀：仍可选中，生成时报具体原因
        assert by_name["坏文生图.json"]["available"] is True

    def test_cloud_available_when_key_saved(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        monkeypatch.setattr(workstation_bridge, "_secret", lambda provider: "sk-test")
        data = client.get("/api/v1/asset-portraits/models").json()
        openai = next(x for x in data["cloud"] if x["id"] == "cloud:openai")
        assert openai["available"] is True
        assert openai["model"] == "gpt-image-1"
        assert data["default"] == "cloud:openai"


class TestPrompt:
    def test_prompt_uses_card_fields_in_order(self):
        aid = _asset(_project())
        data = client.get(f"/api/v1/asset-portraits/{aid}/prompt?angle=three_quarter").json()
        text = data["prompt"]
        assert text.startswith("角色定妆照")
        assert "主体：林知夏（CH001）" in text
        assert "不可变视觉特征：鹅蛋脸，锁骨发，左眼下一颗小痣" in text
        assert "45° 侧半身定妆照" in text
        # 字段顺序固定：身份在外观之前，换模型也按同一份描述比。
        assert text.index("身份 / 剧情定位") < text.index("不可变视觉特征")

    def test_negative_merges_avoid_words(self):
        aid = _asset(_project())
        data = client.get(f"/api/v1/asset-portraits/{aid}/prompt").json()
        assert "不戴眼镜" in data["negative"]
        assert "水印" in data["negative"]

    def test_negative_ignores_avoid_when_consistency_off(self):
        aid = _asset(_project(), attributes={"appearance": "短发", "avoid": ["不戴眼镜"], "consistency": "off"})
        data = client.get(f"/api/v1/asset-portraits/{aid}/prompt").json()
        assert "不戴眼镜" not in data["negative"]

    def test_unknown_angle_is_rejected(self):
        aid = _asset(_project())
        r = client.get(f"/api/v1/asset-portraits/{aid}/prompt?angle=back")
        assert r.status_code == 400


class TestLocalGenerate:
    def test_generate_stores_media_and_history(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:z-image文生图.json", "angle": "front",
                              "apply": "none"})
        assert r.status_code == 200, r.text
        job = r.json()["job"]
        assert job["status"] == "succeeded"
        assert job["url"].startswith("/media/")
        assert job["angle_label"] == "正面"
        target = Path(MEDIA_ROOT) / job["url"][len("/media/"):]
        assert target.read_bytes() == PNG

        media = client.get(f"/api/v1/media/{job['media_id']}/file")
        assert media.status_code == 200
        assert media.content == PNG

        history = client.get(f"/api/v1/asset-portraits/{aid}/history").json()["items"]
        assert len(history) == 1
        assert history[0]["id"] == job["id"]
        assert "林知夏" in history[0]["prompt"]

    def test_missing_workflow_reports_the_path(self, monkeypatch):
        folder = _empty_wf_dir(monkeypatch)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:z-image文生图.json", "angle": "front"})
        assert r.status_code == 400
        assert "工作流不存在" in r.json()["detail"]
        assert str(folder / "z-image文生图.json") in r.json()["detail"]

    def test_local_uses_project_spec_size(self, monkeypatch):
        seen: dict = {}

        def fake(workflow, prompt, negative, width, height, run_id):
            seen.update({"workflow": workflow, "width": width, "height": height})
            return PNG

        monkeypatch.setattr(asset_portrait, "_local_generate", fake)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:z-image文生图.json", "angle": "front"})
        assert r.status_code == 200, r.text
        # 9:16 默认规格 768×1280，按 16 对齐后仍是原值；尺寸不该由前端写死。
        assert (seen["width"], seen["height"]) == (768, 1280)
        assert seen["workflow"] == "z-image文生图.json"

    def test_comfyui_unreachable_is_reported_not_faked(self, monkeypatch):
        _wf_dir_with(monkeypatch, "z-image文生图.json")

        def boom(path, timeout=25):
            raise ConnectionRefusedError("connection refused")

        monkeypatch.setattr(quick_test, "comfy_get", boom)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:z-image文生图.json", "angle": "front"})
        assert r.status_code == 503
        assert "ComfyUI 不可达" in r.json()["detail"]
        # 失败不该在生成记录里留下一条"成功"。
        assert client.get(f"/api/v1/asset-portraits/{aid}/history").json()["items"] == []

    def test_back_angle_is_not_generatable(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:x.json", "angle": "back"})
        assert r.status_code == 400


class TestApply:
    def test_apply_cover_writes_asset_and_new_version(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:x.json", "angle": "front", "apply": "cover"})
        assert r.status_code == 200, r.text
        url = r.json()["job"]["url"]
        detail = client.get(f"/api/v1/visual-assets/{aid}").json()
        assert detail["asset"]["cover_url"] == url
        assert detail["asset"]["version_no"] == 2
        # 生成记录里记下"已写入封面"，以后能查这张图是哪来的。
        assert r.json()["job"]["applied"] == "cover"

    def test_apply_ref_keeps_angle(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:x.json",
                              "angle": "three_quarter", "apply": "ref"})
        assert r.status_code == 200, r.text
        url = r.json()["job"]["url"]
        attrs = client.get(f"/api/v1/visual-assets/{aid}").json()["asset"]["attributes"]
        images = [x for x in attrs["ref_images"] if x["url"] == url]
        assert images and images[0]["angle"] == "three_quarter"

    def test_apply_cover_replaces_existing_front_image(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project(), attributes={
            "appearance": "鹅蛋脸",
            "ref_images": [{"url": "/media/old-front.png", "angle": "front"},
                           {"url": "/media/old-side.png", "angle": "side"}],
        })
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:x.json", "angle": "front", "apply": "cover"})
        url = r.json()["job"]["url"]
        attrs = client.get(f"/api/v1/visual-assets/{aid}").json()["asset"]["attributes"]
        front = [x for x in attrs["ref_images"] if x["angle"] == "front"]
        assert [x["url"] for x in front] == [url]
        assert any(x["url"] == "/media/old-side.png" for x in attrs["ref_images"])

    def test_locked_asset_refuses_write_but_allows_generate_only(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        assert client.patch(f"/api/v1/visual-assets/{aid}", json={"status": "locked"}).status_code == 200
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:x.json", "angle": "front", "apply": "cover"})
        assert r.status_code == 409
        assert "已锁定" in r.json()["detail"]

        ok = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                         json={"mode": "local", "model_id": "local:x.json", "angle": "front", "apply": "none"})
        assert ok.status_code == 200

    def test_apply_from_history(self, monkeypatch):
        monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
        aid = _asset(_project())
        job = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                          json={"mode": "local", "model_id": "local:x.json", "angle": "side",
                                "apply": "none"}).json()["job"]
        r = client.post(f"/api/v1/asset-portraits/jobs/{job['id']}/apply",
                        json={"apply": "ref", "angle": "side"})
        assert r.status_code == 200, r.text
        attrs = client.get(f"/api/v1/visual-assets/{aid}").json()["asset"]["attributes"]
        assert any(x["url"] == job["url"] and x["angle"] == "side" for x in attrs["ref_images"])


class TestCloud:
    def test_cloud_requires_cost_confirmation(self):
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "cloud", "model_id": "cloud:openai", "angle": "front"})
        assert r.status_code == 400
        assert "费用" in r.json()["detail"]

    def test_cloud_without_key_reports_missing_key(self, monkeypatch):
        monkeypatch.setattr(workstation_bridge, "_secret", lambda provider: None)
        monkeypatch.setattr(workstation_bridge, "_provider_config",
                            lambda provider: {"base_url": "https://example.invalid/v1",
                                              "default_model": "gpt-image-1"})
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "cloud", "model_id": "cloud:openai", "angle": "front",
                              "confirm_cloud": True})
        assert r.status_code == 400
        assert "API Key" in r.json()["detail"]

    def test_cloud_generate_success_records_provider(self, monkeypatch):
        seen: dict = {}

        def fake(provider, model, prompt, size, run_id):
            seen.update({"provider": provider, "size": size, "prompt": prompt})
            return PNG

        monkeypatch.setattr(asset_portrait, "_cloud_generate", fake)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "cloud", "model_id": "cloud:openai", "angle": "front",
                              "cloud_model": "gpt-image-1", "confirm_cloud": True, "apply": "cover"})
        assert r.status_code == 200, r.text
        job = r.json()["job"]
        assert job["mode"] == "cloud"
        assert job["model_id"] == "cloud:openai"
        assert job["model_label"] == "gpt-image-1"
        # 9:16 项目默认用 1024x1536，云端尺寸跟着项目画幅走，不写死方形。
        assert seen["size"] == "1024x1536"
        assert "林知夏" in seen["prompt"]

    def test_minimax_is_refused_with_reason(self, monkeypatch):
        monkeypatch.setattr(workstation_bridge, "_secret", lambda provider: "sk-test")
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "cloud", "model_id": "cloud:minimax", "angle": "front",
                              "confirm_cloud": True})
        assert r.status_code == 400
        assert "OpenAI 兼容" in r.json()["detail"]


def test_history_is_scoped_to_the_asset(monkeypatch):
    monkeypatch.setattr(asset_portrait, "_local_generate", lambda *a, **k: PNG)
    pid = _project()
    first, second = _asset(pid), _asset(pid, name="顾言川", code="CH002")
    client.post(f"/api/v1/asset-portraits/{first}/generate",
                json={"mode": "local", "model_id": "local:x.json", "angle": "front"})
    assert client.get(f"/api/v1/asset-portraits/{second}/history").json()["items"] == []
    with connect() as con:
        rows = con.execute("SELECT COUNT(*) FROM asset_portrait_jobs").fetchone()[0]
    assert rows >= 1


# ---------------------------------------------------------------- 管线 05 工作流

# 一份与 workflows\t2i-qwen.workflow.json 同构的最小 API 工作流：参数入口靠 bind 指定，
# 节点名用真实类名，方便验证「缺节点」那条分支。
PIPE_WORKFLOW = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "old.safetensors", "weight_dtype": "default"}},
    "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "old-clip.safetensors", "type": "qwen_image"}},
    "4": {"class_type": "VAELoader", "inputs": {"vae_name": "old-vae.safetensors"}},
    "5": {"class_type": "TextEncodeQwenImage21",
          "inputs": {"clip": ["3", 0], "prompt": "", "negative_prompt": "", "resolution": 1024, "vae": ["4", 0]}},
    "6": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
    "7": {"class_type": "KSampler",
          "inputs": {"model": ["1", 0], "seed": 1, "steps": 25, "cfg": 1.0, "sampler_name": "euler",
                     "scheduler": "simple", "positive": ["5", 0], "negative": ["5", 1],
                     "latent_image": ["6", 0], "denoise": 1.0}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["4", 0]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
}
PIPE_BIND = {
    "params": {
        "prompt": {"node": "5", "input": "prompt", "required": True},
        "negative": {"node": "5", "input": "negative_prompt"},
        "width": {"node": "6", "input": "width", "transform": "int"},
        "height": {"node": "6", "input": "height", "transform": "int"},
        "steps": {"node": "7", "input": "steps", "transform": "int"},
        "cfg": {"node": "7", "input": "cfg", "transform": "float"},
        "seed": {"node": "7", "input": "seed", "transform": "int"},
        "unet": {"node": "1", "input": "unet_name"},
    },
    "outputs": {"node": "9"},
}
PIPE_MANIFEST = {
    "capabilities": {
        "image.generate": {
            "workflow": "t2i-qwen",
            "models": {"unet": "qwen_image_2.1_int8_convrot.safetensors",
                       "clip": "qwen3vl_8b_int8_convrot.safetensors"},
            "sizes": {"9:16": [768, 1344], "16:9": [1344, 768], "1:1": [1024, 1024]},
            "snap": 32, "steps": 25, "cfg": 1.0,
        },
        "voice.tts": {"workflow": "tts-qwen3-preset"},
    }
}


def _pipeline_dir(monkeypatch, *, workflow=PIPE_WORKFLOW, bind=PIPE_BIND,
                  manifest=PIPE_MANIFEST) -> Path:
    import json as _json
    folder = Path(tempfile.mkdtemp(prefix="80era-pipe-"))
    (folder / "manifest.json").write_text(_json.dumps(manifest), encoding="utf-8")
    if workflow is not None:
        (folder / "t2i-qwen.workflow.json").write_text(_json.dumps(workflow), encoding="utf-8")
    if bind is not None:
        (folder / "t2i-qwen.bind.json").write_text(_json.dumps(bind), encoding="utf-8")
    monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
    return folder


def _no_comfy(monkeypatch):
    def boom(path, timeout=25):
        raise ConnectionRefusedError("connection refused")
    monkeypatch.setattr(quick_test, "comfy_get", boom)


class TestPipelineModels:
    def test_pipeline_workflow_is_listed_first(self, monkeypatch):
        _wf_dir_with(monkeypatch, "z-image文生图.json")
        _pipeline_dir(monkeypatch)
        _no_comfy(monkeypatch)
        data = client.get("/api/v1/asset-portraits/models").json()
        assert data["pipeline"]["found"] is True
        first = data["local"][0]
        assert first["id"] == "local:pipeline:image.generate"
        assert first["kind"] == "pipeline"
        assert first["available"] is True
        assert "Qwen-Image 2.1" in first["label"]
        assert "25 步" in first["detail"]
        # 用户自己另存的 ComfyUI 工作流仍在列表里，可随时切回去。
        assert any(x["id"] == "local:z-image文生图.json" for x in data["local"])
        assert data["default"] == "local:pipeline:image.generate"

    def test_missing_workflow_file_is_not_available(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        _pipeline_dir(monkeypatch, workflow=None)
        _no_comfy(monkeypatch)
        data = client.get("/api/v1/asset-portraits/models").json()
        entry = next(x for x in data["local"] if x["id"] == "local:pipeline:image.generate")
        assert entry["available"] is False
        assert "t2i-qwen.workflow.json" in entry["reason"]
        assert data["default"] == ""

    def test_no_manifest_reports_where_it_looked(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        folder = Path(tempfile.mkdtemp(prefix="80era-pipe-none-"))
        monkeypatch.setattr(pipeline_workflows, "candidate_dirs", lambda: [folder])
        data = client.get("/api/v1/asset-portraits/models").json()
        assert data["pipeline"]["found"] is False
        assert "80ERA_WORKFLOW_DIR" in data["pipeline"]["note"]

    def test_missing_nodes_mark_entry_unavailable(self, monkeypatch):
        _pipeline_dir(monkeypatch)
        # 本机 ComfyUI 在跑，但没有 Qwen-Image 的自定义节点。
        monkeypatch.setattr(quick_test, "comfy_get",
                            lambda path, timeout=25: {"UNETLoader": {}, "KSampler": {}})
        data = client.get("/api/v1/asset-portraits/models").json()
        entry = next(x for x in data["local"] if x["id"] == "local:pipeline:image.generate")
        assert entry["available"] is False
        assert "TextEncodeQwenImage21" in entry["reason"]

    def test_planned_cloud_vendors_are_listed_but_never_callable(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        monkeypatch.delenv("SEEDREAM_CLOUD_API_KEY", raising=False)
        data = client.get("/api/v1/asset-portraits/models").json()
        by_id = {x["id"]: x for x in data["cloud"]}
        for slug in ("cloud:nano-banana", "cloud:midjourney", "cloud:seedream",
                     "cloud:qwen-image", "cloud:ernie-vilg", "cloud:cogview"):
            assert by_id[slug]["available"] is False
            assert by_id[slug]["kind"] == "planned"
        assert "自定义兼容接口" in by_id["cloud:seedream"]["reason"]

    def test_routing_rule_matches_the_flowchart(self, monkeypatch):
        _empty_wf_dir(monkeypatch)
        data = client.get("/api/v1/asset-portraits/models").json()
        assert "Q1" in data["routing"]["rule"] and "Q3" in data["routing"]["rule"]


class TestPipelineGenerate:
    def test_api_workflow_is_run_with_bound_params(self, monkeypatch):
        _pipeline_dir(monkeypatch)
        seen: dict = {}

        def fake_get(path, timeout=25):
            assert path == "/object_info"
            return {"UNETLoader": {}, "CLIPLoader": {}, "VAELoader": {}, "TextEncodeQwenImage21": {},
                    "EmptyLatentImage": {}, "KSampler": {}, "VAEDecode": {}, "SaveImage": {}}

        def fake_run(wf, run_id, timeout_seconds=300, output_root=None):
            seen["wf"] = wf
            out = Path(tempfile.mkdtemp(prefix="80era-pipe-out-")) / "one.png"
            out.write_bytes(PNG)
            return {"prompt_id": "p1", "files": [{"path": str(out), "kind": "images", "name": "one.png"}]}

        monkeypatch.setattr(quick_test, "comfy_get", fake_get)
        monkeypatch.setattr(quick_test, "comfy_run", fake_run)
        aid = _asset(_project())  # 默认项目规格 9:16，管线条目声明 768×1344，按 32 对齐仍是原值

        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:pipeline:image.generate",
                              "angle": "front", "apply": "none"})
        assert r.status_code == 200, r.text
        wf = seen["wf"]
        assert wf["5"]["inputs"]["prompt"].startswith("角色定妆照")
        assert "水印" in wf["5"]["inputs"]["negative_prompt"]
        assert (wf["6"]["inputs"]["width"], wf["6"]["inputs"]["height"]) == (768, 1344)
        assert wf["7"]["inputs"]["steps"] == 25 and wf["7"]["inputs"]["cfg"] == 1.0
        assert wf["1"]["inputs"]["unet_name"] == "qwen_image_2.1_int8_convrot.safetensors"
        assert wf["9"]["inputs"]["filename_prefix"].startswith("portrait_")
        job = r.json()["job"]
        assert job["model_id"] == "local:pipeline:image.generate"
        assert "Qwen-Image 2.1" in job["model_label"]
        assert job["size"] == "768x1344"

    def test_missing_bind_says_so(self, monkeypatch):
        _pipeline_dir(monkeypatch, bind=None)
        monkeypatch.setattr(quick_test, "comfy_get", lambda path, timeout=25: {"UNETLoader": {}})
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:pipeline:image.generate", "angle": "front"})
        assert r.status_code == 400
        assert ".bind.json" in r.json()["detail"]

    def test_planned_cloud_vendor_is_refused_with_next_step(self, monkeypatch):
        _pipeline_dir(monkeypatch)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "cloud", "model_id": "cloud:seedream", "angle": "front",
                              "confirm_cloud": True})
        assert r.status_code == 400
        assert "还没接入" in r.json()["detail"]
        assert "自定义兼容接口" in r.json()["detail"]

    def test_unknown_pipeline_id_is_rejected(self, monkeypatch):
        _pipeline_dir(monkeypatch)
        aid = _asset(_project())
        r = client.post(f"/api/v1/asset-portraits/{aid}/generate",
                        json={"mode": "local", "model_id": "local:pipeline:image.edit", "angle": "front"})
        assert r.status_code == 400
        assert "未知的管线工作流" in r.json()["detail"]
