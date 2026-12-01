"""5 秒测试片闭环单测：转换器 + 能力探测 + 诚实失败（不依赖真实 ComfyUI）。"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="80era-qt-test-")
os.environ["80ERA_DATA_DIR"] = TMP

from fastapi.testclient import TestClient
from app.main import app
from app.workflow_convert import (
    convert_ui_to_api, validate_api_workflow, patch_latent_size, _link_map, api_to_ui,
)
from app import quick_test

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class WorkflowConvertTest(unittest.TestCase):
    def test_link_map_and_convert(self):
        ui = {
            "nodes": [
                {"id": 1, "type": "LoadImage", "mode": 0,
                 "inputs": [{"name": "image", "link": None}],
                 "widgets_values": ["cat.png", "image"]},
                {"id": 2, "type": "SaveImage", "mode": 0,
                 "inputs": [{"name": "images", "link": 10}, {"name": "filename_prefix", "link": None}],
                 "widgets_values": ["out_"]},
                {"id": 3, "type": "Note", "mode": 0, "inputs": [], "widgets_values": ["just a note"]},
            ],
            "links": [[10, 1, 0, 2, 0, "IMAGE"]],
        }
        oi = {
            "LoadImage": {"input": {"required": {"image": [["cat.png"], "IMAGE"]}, "optional": {}}},
            "SaveImage": {"input": {"required": {"images": ["IMAGE"], "filename_prefix": ["STRING"]}, "optional": {}}},
            # Note 故意不在 object_info 里，应被忽略
        }
        self.assertEqual(_link_map(ui)[10], (1, 0))
        api = convert_ui_to_api(ui, oi)
        self.assertNotIn("3", api, "注释节点必须被忽略")
        self.assertEqual(api["1"]["inputs"]["image"], "cat.png")
        self.assertEqual(api["2"]["inputs"]["images"], ["1", 0])
        self.assertEqual(api["2"]["inputs"]["filename_prefix"], "out_")
        self.assertEqual(validate_api_workflow(api), [])

    def test_seed_control_value_is_skipped(self):
        ui = {"nodes": [
            {"id": 7, "type": "KSampler", "mode": 0,
             "inputs": [{"name": "seed", "link": None}, {"name": "steps", "link": None}],
             "widgets_values": [12345, "randomize", 8]},
        ], "links": []}
        oi = {"KSampler": {"input": {"required": {"seed": ["INT"], "steps": ["INT"]}, "optional": {}}}}
        api = convert_ui_to_api(ui, oi)
        self.assertEqual(api["7"]["inputs"]["seed"], 12345)
        self.assertEqual(api["7"]["inputs"]["steps"], 8, "control_after_generate 必须被跳过")

    def test_bypassed_node_skipped_and_patch_size(self):
        ui = {"nodes": [
            {"id": 1, "type": "EmptyLatentImage", "mode": 4, "inputs": [], "widgets_values": [512, 512, 1]},
            {"id": 2, "type": "EmptyLatentImage", "mode": 0, "inputs": [], "widgets_values": [512, 512, 1]},
        ], "links": []}
        oi = {"EmptyLatentImage": {"input": {"required": {
            "width": ["INT"], "height": ["INT"], "batch_size": ["INT"]}, "optional": {}}}}
        api = convert_ui_to_api(ui, oi)
        self.assertNotIn("1", api)
        patched = patch_latent_size(api, 256, 384)
        self.assertEqual(patched["2"]["inputs"]["width"], 256)
        self.assertEqual(patched["2"]["inputs"]["height"], 384)
        self.assertEqual(api["2"]["inputs"]["width"], 512, "patch 不应修改原对象")

    def test_invalid_references_detected(self):
        api = {"1": {"class_type": "SaveImage", "inputs": {"images": ["99", 0]}}}
        problems = validate_api_workflow(api)
        self.assertTrue(any("99" in p for p in problems))


class CapabilitiesTest(unittest.TestCase):
    def test_capabilities_endpoint_reports_reality(self):
        r = client.get("/api/v1/quick-test/capabilities")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn("comfyui", data)
        self.assertIn("tts", data)
        self.assertIn("ffmpeg", data)
        self.assertIn("未配置即报不可用", data["note"])
        # 每项能力都必须带布尔 available/reachable，不能是模糊字符串
        self.assertIsInstance(data["comfyui"]["reachable"], bool)
        self.assertIsInstance(data["tts"]["available"], bool)
        self.assertIsInstance(data["ffmpeg"]["available"], bool)

    def test_ffmpeg_autodetect(self):
        exe = quick_test._find_ffmpeg("ffmpeg")
        self.assertTrue(exe)
        self.assertTrue(Path(exe).is_file(), f"本机应能探测到 ffmpeg：{exe}")


class HonestFailureTest(unittest.TestCase):
    def test_run_fails_cleanly_when_comfyui_unreachable(self):
        original = quick_test.COMFY_URL
        try:
            quick_test.COMFY_URL = "http://127.0.0.1:59999"
            r = client.post("/api/v1/quick-test/run", json={"prompt": "a cat"})
            self.assertEqual(r.status_code, 200)
            data = r.json()
            # 失败必须如实返回，绝不能伪造 succeeded
            self.assertEqual(data["status"], "failed")
            self.assertIn("不可达", data["error"])
            self.assertEqual(data["steps"], [])
        finally:
            quick_test.COMFY_URL = original

    def test_i2v_reports_not_implemented_not_fake_success(self):
        r = client.post("/api/v1/quick-test/image-to-video", json={"prompt": "a cat"})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        # 未实现就明说，不返回 succeeded
        self.assertIn(data["status"], ("not_implemented", "failed"))
        self.assertNotEqual(data["status"], "succeeded")


class ApiToUiTest(unittest.TestCase):
    """API → UI 生成的工作流要能在 ComfyUI 打开，且转换回 API 后参数不变。"""

    OBJECT_INFO = {
        "LoadImage": {"input": {"required": {"image": [["a.png"], {}]}}},
        "CLIPLoader": {"input": {"required": {
            "clip_name": [["umt5.safetensors"], {}],
            "type": [["wan"], {}],
            # 新版节点多出来的必填下拉：缺省必须写合法值，不能写 null
            "device": [["default", "cpu"], {}]}}},
        "CLIPTextEncode": {"input": {"required": {
            "text": ["STRING", {}], "clip": ["CLIP", {}]}}},
        "KSampler": {"input": {"required": {
            "model": ["MODEL", {}], "seed": ["INT", {"default": 0}],
            "steps": ["INT", {"default": 20}], "cfg": ["FLOAT", {"default": 8.0}],
            "sampler_name": [["euler"], {}], "scheduler": [["normal"], {}],
            "positive": ["CONDITIONING", {}], "negative": ["CONDITIONING", {}],
            "latent_image": ["LATENT", {}], "denoise": ["FLOAT", {"default": 1.0}]}}},
        "CreateVideo": {"input": {"required": {
            "images": ["IMAGE", {}], "fps": ["FLOAT", {"default": 16.0}]}}},
        "SaveVideo": {"input": {"required": {
            "video": ["VIDEO", {}], "filename_prefix": ["STRING", {"default": "video/x"}],
            # 动态下拉类型：不能当成连线
            "format": ["COMFY_DYNAMICCOMBO_V3", {"default": "auto"}]}}},
    }

    def _api(self):
        return {
            "1": {"class_type": "LoadImage", "inputs": {"image": "start.png"}},
            "2": {"class_type": "CLIPLoader", "inputs": {
                "clip_name": "umt5.safetensors", "type": "wan"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "p", "clip": ["2", 0]}},
            "4": {"class_type": "KSampler", "inputs": {
                "model": ["2", 0], "seed": 7, "steps": 30, "cfg": 5.0,
                "sampler_name": "euler", "scheduler": "normal",
                "positive": ["3", 0], "negative": ["3", 0],
                "latent_image": ["1", 0], "denoise": 1.0}},
            "5": {"class_type": "CreateVideo", "inputs": {"images": ["4", 0], "fps": 16.0}},
            "6": {"class_type": "SaveVideo", "inputs": {
                "video": ["5", 0], "filename_prefix": "80era/i2v", "format": "auto"}},
        }

    def test_roundtrip_keeps_values_and_links(self):
        api = self._api()
        ui = api_to_ui(api, self.OBJECT_INFO)
        back = convert_ui_to_api(ui, self.OBJECT_INFO)
        self.assertEqual(validate_api_workflow(back), [])
        for nid, node in api.items():
            for key, val in node["inputs"].items():
                self.assertEqual(back[nid]["inputs"][key], val, f"{nid}.{key}")

    def test_missing_enum_widget_falls_back_to_first_choice(self):
        ui = api_to_ui(self._api(), self.OBJECT_INFO)
        loader = next(n for n in ui["nodes"] if n["type"] == "CLIPLoader")
        # widgets_values 顺序：clip_name, type, device
        self.assertEqual(loader["widgets_values"][2], "default")
        self.assertNotIn(None, loader["widgets_values"])

    def test_save_video_format_is_not_treated_as_link(self):
        ui = api_to_ui(self._api(), self.OBJECT_INFO)
        save = next(n for n in ui["nodes"] if n["type"] == "SaveVideo")
        names = [i["name"] for i in save["inputs"]]
        # format 是动态下拉控件：值必须在 widgets_values 里，不能出现在连线输入里
        self.assertIn("auto", save["widgets_values"])
        self.assertNotIn("format", names)

    def test_unknown_node_type_fails_loudly(self):
        api = {"1": {"class_type": "NotInstalledNode", "inputs": {}}}
        with self.assertRaises(ValueError):
            api_to_ui(api, self.OBJECT_INFO)


class OutputKindTest(unittest.TestCase):
    """SaveVideo 的产物在 /history 里挂在 images 键下，必须按扩展名纠正类型。"""

    def test_video_extension_overrides_bucket(self):
        self.assertEqual(quick_test._guess_kind(".mp4", "images"), "videos")
        self.assertEqual(quick_test._guess_kind(".webm", "images"), "videos")
        self.assertEqual(quick_test._guess_kind(".gif", "images"), "gifs")
        self.assertEqual(quick_test._guess_kind(".wav", "images"), "audio")
        self.assertEqual(quick_test._guess_kind(".png", "images"), "images")


if __name__ == "__main__":
    unittest.main()
