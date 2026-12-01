"""真机验证：MiniMax H3 文生视频（h3_t2v）走完整试生产链路。

验收点：
- 5 镜全部 h3_t2v，t2v_shots/wan_ltx=0，没有任何首帧。
- H3 工作流预检 h3_t2v_capable / h3_t2v_executable 为真。
- 成片 ffprobe 通过，视频带 AAC 音频（H3 自带）。
- 用 512x896（H3 实测尺寸），不用 Wan 的 768x1280。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000/api/v1"
FFPROBE = r"D:\python_80era\ffmpeg\bin\ffprobe.exe"


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print("OK", msg, flush=True)


def wait_trial(trial_id: str, limit: int = 700) -> dict:
    for _ in range(limit):
        data = requests.get(f"{BASE}/trial-productions/{trial_id}", timeout=20).json()
        if data["status"] not in ("queued", "running", "draft"):
            return data
        time.sleep(3)
    raise TimeoutError(trial_id)


def probe_audio(path: str) -> bool:
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a:0",
                          "-show_entries", "stream=codec_name", "-of", "json", path],
                         capture_output=True, text=True).stdout
    try:
        return bool(json.loads(out or "{}").get("streams"))
    except ValueError:
        return False


def main() -> int:
    stamp = int(time.time())
    project = requests.post(f"{BASE}/projects", json={
        "name": f"真机H3文生视频-{stamp}", "type": "drama"}, timeout=20).json()
    shots = [{"id": f"sh-h3{stamp % 10000}{i}", "scene": f"药庐 {i + 1}",
              "description": f"第 {i + 1} 镜", "dialogue": f"台词 {i + 1}",
              "shot_size": "中景", "camera_move": "缓慢推进",
              "duration_sec": 3, "prompt": f"古代药庐内，年轻女医师缓缓回头看镜头，第 {i + 1} 镜，自然环境音"}
             for i in range(5)]  # 试生产要求 5–10 镜；H3 约 110s/镜
    board = requests.post(f"{BASE}/storyboards", json={
        "project_id": project["id"], "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}, timeout=20).json()["board"]
    trial = requests.post(f"{BASE}/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "ai",
        "video_policy": "h3_t2v", "with_voice": False, "with_subtitles": False,
        "width": 512, "height": 896}, timeout=30).json()
    print("trial", trial["id"], flush=True)
    requests.post(f"{BASE}/trial-productions/{trial['id']}/run", json={}, timeout=30)

    result = wait_trial(trial["id"])
    print("status", result["status"], "error", result.get("error"), flush=True)
    check(result["status"] == "succeeded", "试生产成功")
    report = result["report"]
    sources = report["video_sources"]
    print("video_sources", sources, flush=True)
    print("video_preflight", json.dumps(report.get("video_preflight"), ensure_ascii=False), flush=True)
    print("validation", json.dumps(report.get("validation"), ensure_ascii=False)[:500], flush=True)
    check(sources == ["h3_t2v"] * 5, "5 镜全部走 H3 文生视频")
    check(report["h3_t2v_shots"] == 5 and report["t2v_shots"] == 0 and report["i2v_shots"] == 0,
          "报告计数正确")
    pf = report["video_preflight"]
    check(pf.get("h3_t2v_workflow_exists") is True, "H3 t2v 工作流存在")
    check(pf.get("h3_t2v_capable") is True, "H3 t2v 工作流无首帧入口")
    check(pf.get("h3_t2v_executable") is True, "H3 t2v 可执行")
    check(all(not s["generated"]["video"].get("first_frame") for s in result["shots"]),
          "H3 t2v 没有任何首帧")
    check(report["validation"]["valid"] is True, "成片验收通过")

    # 逐镜视频应有音频流（H3 自带 AAC）
    audio_ok = []
    for shot in result["shots"]:
        vp = shot["generated"]["video"].get("path")
        audio_ok.append(bool(vp) and probe_audio(vp))
    print("shot audio streams:", audio_ok, flush=True)
    check(all(audio_ok), "每镜视频自带音频流")

    out = {
        "project_id": project["id"], "trial_id": trial["id"], "status": result["status"],
        "video_sources": sources, "h3_t2v_shots": report["h3_t2v_shots"],
        "video_preflight": pf, "audio_streams": audio_ok,
        "validation": {k: report["validation"].get(k)
                       for k in ("valid", "duration_sec", "size_bytes")},
    }
    Path("scripts/.last_e2e_h3_t2v.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
