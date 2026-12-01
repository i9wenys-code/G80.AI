"""真机端到端：角色定妆图 → 5 镜图生图关键帧 → 首帧图生视频 → 成片。

前提：ComfyUI 在线且已执行 scripts/make_workflows.py（两张工作流就位）。
流程与真人操作一致：
1. 用 z-image 文生图做一张「角色定妆图」，上传为资产封面；
2. 资产绑定到 5 个镜头；
3. 从分镜建试生产：source_mode=ai、reference_policy=strict、video_policy=i2v；
4. 校验报告里的来源必须全是 comfyui_i2i / wan_i2v，且成片可被 ffprobe 读取。
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000"
COMFY = "http://127.0.0.1:8188"
REPO = Path(__file__).resolve().parents[1]
DATA = Path(r"D:/coder/dJ/build/runtime/backend/data")
OUT = REPO / ".tmpbuild" / "real_chain"
sys.path.insert(0, str(REPO / "apps" / "backend"))

from app.workflow_convert import convert_ui_to_api, load_ui_workflow  # noqa: E402

W, H = 480, 832


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def comfy_object_info() -> dict:
    return requests.get(f"{COMFY}/object_info", timeout=60).json()


def t2i_portrait(prompt: str) -> Path:
    """用本机 z-image 文生图出一张定妆图，落成本地 png。"""
    object_info = comfy_object_info()
    wf_path = Path(r"D:/ComfyUI/user/default/workflows/z-image文生图.json")
    wf = convert_ui_to_api(load_ui_workflow(wf_path), object_info)
    # 正向提示词挂在 KSampler.positive 上；工作流里还有 CR Text 连过来的节点，不能靠猜。
    sampler = next(n for n in wf.values() if n["class_type"] in ("KSampler", "KSamplerAdvanced"))
    pos_ref = sampler["inputs"].get("positive")
    pos_id = str(pos_ref[0]) if isinstance(pos_ref, list) else None
    for nid, node in wf.items():
        ctype = node["class_type"]
        if ctype == "EmptyLatentImage":
            node["inputs"]["width"] = W
            node["inputs"]["height"] = H
        elif ctype == "CLIPTextEncode" and nid == pos_id:
            node["inputs"]["text"] = prompt
        elif ctype == "SaveImage":
            node["inputs"]["filename_prefix"] = "80era/character_sheet"
        elif ctype == "KSampler":
            node["inputs"]["seed"] = 20261126
    r = requests.post(f"{COMFY}/prompt", json={"prompt": wf, "client_id": uuid.uuid4().hex}, timeout=60)
    r.raise_for_status()
    pid = r.json()["prompt_id"]
    for _ in range(200):
        time.sleep(2)
        hist = requests.get(f"{COMFY}/history/{pid}", timeout=30).json().get(pid)
        if not hist:
            continue
        for node in (hist.get("outputs") or {}).values():
            for info in node.get("images", []) or []:
                OUT.mkdir(parents=True, exist_ok=True)
                target = OUT / "character_sheet.png"
                blob = requests.get(f"{COMFY}/view", params={
                    "filename": info["filename"],
                    "subfolder": info.get("subfolder", ""), "type": "output"}, timeout=60)
                blob.raise_for_status()
                target.write_bytes(blob.content)
                return target
        raise AssertionError("文生图没有产出图片")
    raise AssertionError("文生图超时")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print("ComfyUI:", requests.get(f"{COMFY}/system_stats", timeout=20).json()["system"]["comfyui_version"])
    sheet = t2i_portrait("中国古装女医师，白色交领长袍，正面半身，药庐背景，柔和电影侧光，写实，高清")
    print("定妆图", sheet, sheet.stat().st_size, "bytes")

    stamp = int(time.time())
    pid = requests.post(f"{BASE}/api/v1/projects",
                        json={"name": f"真机图生视频-{stamp}", "type": "drama"}).json()["id"]

    cover = requests.post(f"{BASE}/api/v1/media/upload",
                          files={"file": ("character_sheet.png", sheet.read_bytes(), "image/png")},
                          data={"purpose": "visual_asset"}).json()["url"]
    asset = requests.post(f"{BASE}/api/v1/visual-assets", json={
        "name": "温以宁", "asset_type": "character", "scope": "project",
        "project_id": pid, "summary": "女主定妆", "cover_url": cover}).json()["asset"]

    shots = [{"id": f"sh-real{stamp % 100000}{i}", "scene": "药庐",
              "description": f"第 {i + 1} 镜：她在药柜前取药",
              "dialogue": "", "shot_size": "中近景", "camera_move": "缓慢推进",
              "duration_sec": 3,
              "prompt": f"古代药庐内，女医师穿白色长袍在药柜前取药，第 {i + 1} 镜，写实电影质感"}
             for i in range(5)]
    board = requests.post(f"{BASE}/api/v1/storyboards", json={
        "project_id": pid, "title": "第一集 · 真机", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}).json()["board"]
    for s in shots:
        requests.post(f"{BASE}/api/v1/visual-assets/bindings", json={
            "asset_id": asset["id"], "project_id": pid, "episode": "第一集",
            "shot_uid": s["id"], "role": "角色"})

    trial = requests.post(f"{BASE}/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": pid, "source_mode": "ai",
        "reference_policy": "strict", "video_policy": "i2v",
        "with_voice": False, "with_subtitles": True,
        "width": W, "height": H}).json()
    print("trial", trial["id"], "status", trial["status"])
    requests.post(f"{BASE}/api/v1/trial-productions/{trial['id']}/run", json={})

    deadline = time.time() + 3600
    detail = trial
    last = None
    while time.time() < deadline:
        detail = requests.get(f"{BASE}/api/v1/trial-productions/{trial['id']}").json()
        if detail["status"] not in ("queued", "running", "draft"):
            break
        phase = (detail.get("phase"), detail.get("progress"))
        if phase != last:
            print("  phase", phase, flush=True)
            last = phase
        time.sleep(5)
    check(detail["status"] == "succeeded", f"试生产失败：{detail.get('error')}")

    report = detail["report"]
    shots_out = detail["shots"]
    sources = [s["generated"]["keyframe"]["source"] for s in shots_out]
    video_sources = [s["generated"]["video"]["source"] for s in shots_out]
    print(json.dumps({
        "status": detail["status"], "duration_sec": report["duration_sec"],
        "final_bytes": report["validation"]["size_bytes"],
        "keyframe_sources": sources, "video_sources": video_sources,
        "img2img_shots": report["img2img_shots"], "i2v_shots": report["i2v_shots"],
        "reference_applied": report["reference_applied_shots"],
        "validation": {k: report["validation"].get(k) for k in ("valid", "duration_sec", "size_bytes")},
        "video": report["validation"].get("video"),
        "audio": report["validation"].get("audio"),
    }, ensure_ascii=False, indent=2))

    check(all(x == "comfyui_i2i" for x in sources), "关键帧应全部来自图生图")
    check(all(x == "wan_i2v" for x in video_sources), "镜头视频应全部来自首帧图生视频")
    check(report["img2img_shots"] == 5, "报告应记录 5 镜图生图")
    check(report["i2v_shots"] == 5, "报告应记录 5 镜图生视频")
    check(report["reference_applied_shots"] == 5, "参考图应全部生效")
    check(report["validation"]["valid"] is True, "成片应通过 ffprobe 校验")

    frames = [s["generated"]["video"].get("first_frame") for s in shots_out]
    print("首帧上传名", frames)
    print("CLEANUP", json.dumps({"project_id": pid, "trial_id": trial["id"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
