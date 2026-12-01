"""管线工作流读取：manifest → API 工作流 + .bind.json 参数。纯数据，不联网。

这些用例只验证「读得对不对、缺东西时说得清不清楚」；真正提交给 ComfyUI 的
链路在 test_asset_portrait.py 里用假的 comfy_get / comfy_run 覆盖。
"""
import json
import os
import tempfile
from pathlib import Path

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-pipewf-test-")

from app import pipeline_workflows as pw  # noqa: E402

API_WF = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "a.safetensors"}},
    "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
    "3": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 25, "cfg": 1.0, "positive": ["4", 0]}},
    "4": {"class_type": "TextEncode", "inputs": {"prompt": "", "text": ""}},
    "5": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "x"}},
}
BIND = {
    "note": "测试用",
    "params": {
        "prompt": {"node": "4", "input": "prompt"},
        "negative": {"node": "4", "input": "negative_prompt"},
        "width": {"node": "2", "input": "width", "transform": "int"},
        "height": {"node": "2", "input": "height", "transform": "int"},
        "steps": {"node": "3", "input": "steps", "transform": "int"},
        "seed": {"node": "3", "input": "seed", "transform": "int"},
        "unet": {"node": "1", "input": "unet_name"},
    },
    "outputs": {"node": "5"},
}


def _folder(monkeypatch, manifest: dict, files: dict[str, dict | str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="80era-pipewf-"))
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    for name, payload in files.items():
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        (root / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(pw, "candidate_dirs", lambda: [root])
    return root


def _manifest(**caps) -> dict:
    return {"version": 1, "capabilities": caps}


class TestEnumerate:
    def test_variants_become_separate_entries(self, monkeypatch):
        _folder(monkeypatch, _manifest(
            **{"image.generate": {
                "workflow": "base",
                "sizes": {"9:16": [768, 1344]},
                "variants": {"fast": {"workflow": "fast", "steps": 4}},
            }},
        ), {"base.workflow.json": API_WF, "fast.workflow.json": API_WF})
        entries = pw.capability_entries("image.generate")
        ids = [x["id"] for x in entries]
        assert ids == ["local:pipeline:image.generate", "local:pipeline:image.generate:fast"]
        fast = entries[1]
        assert fast["spec"]["steps"] == 4               # variant 覆盖同名键
        assert fast["spec"]["sizes"] == {"9:16": [768, 1344]}  # 主声明里继承
        assert all(x["available"] for x in entries)

    def test_missing_workflow_file_is_reported(self, monkeypatch):
        _folder(monkeypatch, _manifest(**{"image.generate": {"workflow": "gone"}}), {})
        entry = pw.capability_entries("image.generate")[0]
        assert entry["available"] is False
        assert "gone.workflow.json" in entry["reason"]

    def test_other_capabilities_are_ignored(self, monkeypatch):
        _folder(monkeypatch, _manifest(**{
            "image.generate": {"workflow": "base"},
            "video.i2v": {"workflow": "i2v"},
        }), {"base.workflow.json": API_WF, "i2v.workflow.json": API_WF})
        assert [x["workflow"] for x in pw.capability_entries("image.generate")] == ["base.workflow.json"]

    def test_no_manifest_returns_empty(self, monkeypatch):
        empty = Path(tempfile.mkdtemp(prefix="80era-pipewf-none-"))
        monkeypatch.setattr(pw, "candidate_dirs", lambda: [empty])
        assert pw.capability_entries("image.generate") == []
        assert pw.find_manifest() == (None, {})

    def test_manifest_without_capabilities_is_skipped(self, monkeypatch):
        _folder(monkeypatch, {"files": []}, {})
        assert pw.find_manifest() == (None, {})


class TestApplyParams:
    def test_bind_is_written_and_links_are_not_overwritten(self, monkeypatch):
        _folder(monkeypatch, _manifest(**{"image.generate": {"workflow": "base"}}),
                {"base.workflow.json": API_WF, "base.bind.json": BIND})
        entry = pw.capability_entries("image.generate")[0]
        wf, bind, spec = pw.load(entry)
        out, skipped = pw.apply_params(wf, bind, spec, "正面", "低清", 768, 1344, 7, "run1")
        assert out["4"]["inputs"]["prompt"] == "正面"
        assert out["4"]["inputs"]["negative_prompt"] == "低清"
        assert (out["2"]["inputs"]["width"], out["2"]["inputs"]["height"]) == (768, 1344)
        assert out["3"]["inputs"]["seed"] == 7
        assert out["5"]["inputs"]["filename_prefix"] == "portrait_run1_"
        assert "steps" in skipped  # manifest 没声明 steps，不写就不算错
        assert wf["4"]["inputs"]["prompt"] == ""  # 原工作流没有被就地改动
        # positive 是连线，不能当成文本输入改写
        assert out["3"]["inputs"]["positive"] == ["4", 0]

    def test_flat_bind_is_also_accepted(self, monkeypatch):
        _folder(monkeypatch, _manifest(**{"image.generate": {"workflow": "base"}}),
                {"base.workflow.json": API_WF, "base.bind.json": BIND["params"]})
        entry = pw.capability_entries("image.generate")[0]
        wf, bind, spec = pw.load(entry)
        out, _ = pw.apply_params(wf, bind, spec, "正面", "低清", 512, 512, 1, "r")
        assert out["4"]["inputs"]["prompt"] == "正面"

    def test_malformed_bind_does_not_crash_load(self, monkeypatch):
        _folder(monkeypatch, _manifest(**{"image.generate": {"workflow": "base"}}),
                {"base.workflow.json": API_WF, "base.bind.json": "{ not json"})
        entry = pw.capability_entries("image.generate")[0]
        wf, bind, _spec = pw.load(entry)
        assert bind == {}
        out, skipped = pw.apply_params(wf, bind, {}, "正面", "", 512, 512, 1, "r")
        assert out["4"]["inputs"]["prompt"] == ""      # 没绑定写不进去
        assert "prompt" in skipped


class TestMissingNodes:
    def test_reports_only_classes_absent_from_object_info(self):
        assert pw.missing_nodes(API_WF, {"UNETLoader": {}, "EmptyLatentImage": {}, "KSampler": {},
                                         "TextEncode": {}, "SaveImage": {}}) == []
        left = pw.missing_nodes(API_WF, {"UNETLoader": {}, "KSampler": {}})
        assert left == ["EmptyLatentImage", "SaveImage", "TextEncode"]
        # object_info 拿不到时不下结论
        assert pw.missing_nodes(API_WF, {}) == []
