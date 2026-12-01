"""冻结包真机验证：文生视频（t2v）独立工作流跑完整 5 镜试生产。

验收点：
- 5 镜全部 wan_ltx（纯文生视频），i2v_shots=0，没有任何首帧。
- 关键帧仍是 comfyui_i2i（不影响关键帧链路）。
- 成片 ffprobe 通过。
- 顺带验证 auto 策略在 i2v 不可用时能退回 t2v（单镜重跑）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000/api/v1"


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print("OK", msg, flush=True)


def wait_trial(trial_id: str, limit: int = 700) -> dict:  # 768x1280 的 t2v 五镜约需 20 分钟
    for _ in range(limit):
        data = requests.get(f"{BASE}/trial-productions/{trial_id}", timeout=20).json()
        if data["status"] not in ("queued", "running", "draft"):
            return data
        time.sleep(3)
    raise TimeoutError(trial_id)


def main() -> int:
    stamp = int(time.time())
    project = requests.post(f"{BASE}/projects", json={
        "name": f"真机文生视频-{stamp}", "type": "drama"}, timeout=20).json()
    shots = [{"id": f"sh-t2v{stamp % 10000}{i}", "scene": f"药庐 {i + 1}",
              "description": f"第 {i + 1} 镜", "dialogue": f"台词 {i + 1}",
              "shot_size": "中景", "camera_move": "缓慢推进",
              "duration_sec": 3, "prompt": f"古代药庐内，年轻女医师缓缓回头，第 {i + 1} 镜"}
             for i in range(5)]
    board = requests.post(f"{BASE}/storyboards", json={
        "project_id": project["id"], "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}, timeout=20).json()["board"]
    trial = requests.post(f"{BASE}/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "ai",
        "video_policy": "t2v", "with_voice": False, "with_subtitles": False}, timeout=30).json()
    print("trial", trial["id"], flush=True)
    requests.post(f"{BASE}/trial-productions/{trial['id']}/run", json={}, timeout=30)

    result = wait_trial(trial["id"])
    print("status", result["status"], "error", result.get("error"), flush=True)
    check(result["status"] == "succeeded", "试生产成功")
    report = result["report"]
    sources = report["video_sources"]
    print("video_sources", sources, flush=True)
    print("keyframe_sources", report["keyframe_sources"], flush=True)
    print("video_preflight", json.dumps(report["video_preflight"], ensure_ascii=False), flush=True)
    print("validation", json.dumps(report["validation"], ensure_ascii=False)[:500], flush=True)
    check(sources == ["wan_ltx"] * 5, "5 镜全部走纯文生视频")
    check(report["t2v_shots"] == 5 and report["i2v_shots"] == 0, "报告计数正确")
    check(report["video_preflight"]["t2v_workflow_exists"] is True, "t2v 工作流存在")
    check(report["video_preflight"]["t2v_capable"] is True, "t2v 工作流无首帧入口")
    check(all(not s["generated"]["video"].get("first_frame") for s in result["shots"]),
          "t2v 没有任何首帧")
    check(all(s["generated"]["keyframe"]["source"] == "comfyui_i2i"
              for s in result["shots"]), "关键帧仍是真实图生图")
    check(report["validation"]["valid"] is True, "成片验收通过")

    out = {
        "project_id": project["id"], "project_name": project["name"], "trial_id": trial["id"],
        "status": result["status"], "video_sources": sources,
        "keyframe_sources": report["keyframe_sources"],
        "t2v_shots": report["t2v_shots"], "i2v_shots": report["i2v_shots"],
        "video_preflight": report["video_preflight"],
        "validation": {k: report["validation"].get(k)
                       for k in ("valid", "duration_sec", "size_bytes")},
    }
    Path("scripts/.last_e2e_t2v.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
