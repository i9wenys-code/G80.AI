"""生成 80era 需要的五张 ComfyUI 工作流（UI 格式），并校验能被转换器回读。

用法：python scripts/make_workflows.py [--out DIR]

产出：
- Wan2.2图生视频.json：本地 Wan2.2 TI2V 5B 首帧图生视频（Wan22ImageToVideoLatent + start_image）
- Wan2.2文生视频.json：同一模型的纯文生视频（Wan22ImageToVideoLatent 不接 start_image）
- MiniMaxH3文生视频.json：MiniMax H3 纯文生视频（MiniMaxH3ImageToVideo 无首帧，自带音频）
- MiniMaxH3图生视频.json：同一模型的首帧图生视频（LoadImage → first_frame 真实连线）
- z-image图生图.json：z-image turbo 参考图图生图（VAEEncode + denoise 0.65）

工作流是给 ComfyUI 界面编辑用的，所以落成 UI 格式；转换器负责转成 API 提交。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

from app.workflow_convert import api_to_ui, convert_ui_to_api, validate_api_workflow  # noqa: E402

DEFAULT_OUT = Path(r"D:\ComfyUI\user\default\workflows")

NEGATIVE = ("泛黄，发绿，模糊，低分辨率，低质量，扭曲的肢体，多手多脚，诡异的外观，丑陋，AI感，"
            "噪点，网格感，JPEG压缩条纹，水印，乱码，字幕，文字")

WAN_I2V_API = {
    "1": {"class_type": "UNETLoader", "inputs": {
        "unet_name": "wan2.2_ti2v_5B_fp16.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
    "3": {"class_type": "CLIPLoader", "inputs": {
        "clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {
        "text": "古代药庐内，年轻女医师缓缓回头，动作自然克制，镜头缓慢推进，电影感侧光，写实", "clip": ["3", 0]}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["3", 0]}},
    "6": {"class_type": "VAELoader", "inputs": {"vae_name": "wan2.2_vae.safetensors"}},
    "7": {"class_type": "LoadImage", "inputs": {"image": "start.png"}},
    "8": {"class_type": "Wan22ImageToVideoLatent", "inputs": {
        "vae": ["6", 0], "width": 768, "height": 1280, "length": 81,
        "batch_size": 1, "start_image": ["7", 0]}},
    "9": {"class_type": "KSampler", "inputs": {
        "model": ["2", 0], "seed": 20261126, "steps": 30, "cfg": 5.0,
        "sampler_name": "uni_pc", "scheduler": "simple",
        "positive": ["4", 0], "negative": ["5", 0],
        "latent_image": ["8", 0], "denoise": 1.0}},
    "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["6", 0]}},
    "11": {"class_type": "CreateVideo", "inputs": {"images": ["10", 0], "fps": 16.0}},
    "12": {"class_type": "SaveVideo", "inputs": {
        "video": ["11", 0], "filename_prefix": "80era/i2v", "format": "auto", "codec": "auto"}},
}

# 与 I2V 同一模型，但不接 start_image：Wan22ImageToVideoLatent.start_image 是 optional，
# 模型没传首帧时从纯噪声生成，这才是真文生视频。不能拿带 LoadImage 的图生视频工作流冒充 t2v。
WAN_T2V_API = {
    "1": {"class_type": "UNETLoader", "inputs": {
        "unet_name": "wan2.2_ti2v_5B_fp16.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
    "3": {"class_type": "CLIPLoader", "inputs": {
        "clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {
        "text": "古代药庐内，年轻女医师缓缓回头，动作自然克制，镜头缓慢推进，电影感侧光，写实", "clip": ["3", 0]}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["3", 0]}},
    "6": {"class_type": "VAELoader", "inputs": {"vae_name": "wan2.2_vae.safetensors"}},
    "8": {"class_type": "Wan22ImageToVideoLatent", "inputs": {
        "vae": ["6", 0], "width": 768, "height": 1280, "length": 81, "batch_size": 1}},
    "9": {"class_type": "KSampler", "inputs": {
        "model": ["2", 0], "seed": 20261126, "steps": 30, "cfg": 5.0,
        "sampler_name": "uni_pc", "scheduler": "simple",
        "positive": ["4", 0], "negative": ["5", 0],
        "latent_image": ["8", 0], "denoise": 1.0}},
    "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["6", 0]}},
    "11": {"class_type": "CreateVideo", "inputs": {"images": ["10", 0], "fps": 16.0}},
    "12": {"class_type": "SaveVideo", "inputs": {
        "video": ["11", 0], "filename_prefix": "80era/t2v", "format": "auto", "codec": "auto"}},
}

# MiniMax H3 纯文生视频：去掉 i2v-h3 的 LoadImage 与 first_frame/last_frame，
# 让 MiniMaxH3ImageToVideo 从纯噪声生成。H3 走 BasicGuider 链，提示词直接写在
# MiniMaxH3ImageToVideo.prompt（不是 KSampler.positive）；帧数须 17k+5，尺寸 16 倍数，
# 24fps，视频自带 AAC 音频——这些约束与 Wan 完全不同，由后端独立执行路径处理。
H3_T2V_API = {
    "1": {"class_type": "UNETLoader", "inputs": {
        "unet_name": "minimax_h3_fl2va_pruned_int8_convrot.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "LoraLoaderModelOnly", "inputs": {
        "model": ["1", 0],
        "lora_name": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        "strength_model": 1.0}},
    "3": {"class_type": "CLIPLoader", "inputs": {
        "clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "type": "minimax"}},
    "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_fp16.safetensors"}},
    "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
    "6": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
        "clip": ["3", 0], "vae": ["4", 0],
        "prompt": "古代药庐内，年轻女医师缓缓回头，动作自然克制，镜头缓慢推进，电影感侧光，写实，自然环境音",
        "width": 512, "height": 896, "length": 124}},
    "7": {"class_type": "BasicGuider", "inputs": {"model": ["2", 0], "conditioning": ["6", 0]}},
    "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
    "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
    "10": {"class_type": "BasicScheduler", "inputs": {
        "model": ["2", 0], "scheduler": "simple", "steps": 6, "denoise": 1.0}},
    "11": {"class_type": "SamplerCustomAdvanced", "inputs": {
        "noise": ["8", 0], "guider": ["7", 0], "sampler": ["9", 0],
        "sigmas": ["10", 0], "latent_image": ["6", 1]}},
    "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["4", 0]}},
    "13": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["11", 0], "vae": ["5", 0]}},
    "14": {"class_type": "CreateVideo", "inputs": {
        "images": ["12", 0], "audio": ["13", 0], "fps": 24}},
    "15": {"class_type": "SaveVideo", "inputs": {
        "video": ["14", 0], "filename_prefix": "80era/h3_t2v", "format": "auto"}},
}

# MiniMax H3 首帧图生视频：在 t2v 基础上加 LoadImage，并把图像输出真接到
# MiniMaxH3ImageToVideo.first_frame（原 i2v-h3.workflow.json 这根线是断的）。
# 提示词仍直写 H3 节点、帧数 17k+5、尺寸 16 倍数、24fps、自带音频——与 t2v 完全一致，
# 唯一差别是首帧入口。用深拷贝派生，避免两份 H3 定义漂移。
H3_I2V_API = copy.deepcopy(H3_T2V_API)
H3_I2V_API["6"]["inputs"]["first_frame"] = ["16", 0]
H3_I2V_API["15"]["inputs"]["filename_prefix"] = "80era/h3_i2v"
H3_I2V_API["16"] = {"class_type": "LoadImage", "inputs": {"image": "start.png"}}

ZIMAGE_I2I_API = {
    "1": {"class_type": "UNETLoader", "inputs": {
        "unet_name": "z_image_turbo_bf16.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "CLIPLoader", "inputs": {
        "clip_name": "qwen_3_4b.safetensors", "type": "qwen_image"}},
    "3": {"class_type": "VAELoader", "inputs": {"vae_name": "Z-image-vae.safetensors"}},
    "4": {"class_type": "LoraLoaderModelOnly", "inputs": {
        "model": ["1", 0], "lora_name": "z-image\\Kook_Zimage_瑶光.safetensors",
        "strength_model": 1.0}},
    "5": {"class_type": "LoraLoaderModelOnly", "inputs": {
        "model": ["4", 0],
        "lora_name": "z-image\\Z-Image-Fun-Lora-Distill-2-Steps-2603-ComfyUI.safetensors",
        "strength_model": 0.45}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {
        "text": "古代药庐，年轻女医师站在药柜前回头，写实电影感", "clip": ["2", 0]}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["2", 0]}},
    "8": {"class_type": "LoadImage", "inputs": {"image": "reference.png"}},
    "9": {"class_type": "VAEEncode", "inputs": {"pixels": ["8", 0], "vae": ["3", 0]}},
    "10": {"class_type": "KSampler", "inputs": {
        "model": ["5", 0], "seed": 20261126, "steps": 8, "cfg": 1.0,
        "sampler_name": "res_2s", "scheduler": "bong_tangent",
        "positive": ["6", 0], "negative": ["7", 0],
        "latent_image": ["9", 0], "denoise": 0.65}},
    "11": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}},
    "12": {"class_type": "SaveImage", "inputs": {
        "images": ["11", 0], "filename_prefix": "80era/i2i"}},
}


def write_one(name: str, api: dict, object_info: dict, out_dir: Path) -> Path:
    problems = validate_api_workflow(api)
    if problems:
        raise SystemExit(f"{name} 的 API 定义有问题：" + "; ".join(problems))
    ui = api_to_ui(api, object_info)
    again = convert_ui_to_api(ui, object_info)
    # 往返一致性：转换器回读后，关键参数不能变，否则 ComfyUI 里看到的和实际提交的不是一张图。
    for nid, node in api.items():
        for key, val in (node.get("inputs") or {}).items():
            if isinstance(val, list):
                continue
            got = again.get(str(nid), {}).get("inputs", {}).get(key)
            if got != val:
                raise SystemExit(f"{name} 往返不一致：节点 {nid}.{key} {val!r} → {got!r}")
    target = out_dir / name
    target.write_text(json.dumps(ui, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--object-info", default="")
    args = ap.parse_args()
    if args.object_info:
        object_info = json.loads(Path(args.object_info).read_text(encoding="utf-8"))
    else:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:8188/object_info", timeout=30) as fh:
            object_info = json.load(fh)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, api in (("Wan2.2图生视频.json", WAN_I2V_API),
                      ("Wan2.2文生视频.json", WAN_T2V_API),
                      ("MiniMaxH3文生视频.json", H3_T2V_API),
                      ("MiniMaxH3图生视频.json", H3_I2V_API),
                      ("z-image图生图.json", ZIMAGE_I2I_API)):
        path = write_one(name, api, object_info, out_dir)
        print("written", path, path.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
