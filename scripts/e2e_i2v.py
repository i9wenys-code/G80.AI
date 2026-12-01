"""第六十阶段：图生视频（i2v）链路真机验证。

对冻结后端验证三件事，全程不调用 ComfyUI 生成：
1. video_policy=auto 且本机没有视频工作流时，成片如实标 ken_burns，并在报告里写清原因。
2. 报告里的 video_preflight 必须能说清「工作流缺哪个文件」。
3. 独立 /i2v/dry-run 用本镜关键帧当首帧做空跑，逐镜给出就绪/缺口并落盘留证。

用法（先启动 build/runtime/backend/80era-api.exe）：
    python scripts/e2e_i2v.py
"""
import json
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000"
DATA = Path(r"D:/coder/dJ/build/runtime/backend/data")


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def main() -> int:
    stamp = int(time.time())
    project = requests.post(f"{BASE}/api/v1/projects",
                            json={"name": f"第60阶段图生视频-{stamp}", "type": "drama"}).json()
    pid = project["id"]

    shots = [{"id": f"sh-i2v{stamp % 10000}{i}", "scene": f"药庐 {i + 1}", "description": f"第 {i + 1} 镜画面",
              "dialogue": f"台词 {i + 1}", "shot_size": "中景", "camera_move": "固定镜头",
              "duration_sec": 4, "prompt": f"药庐内温以宁回头，第 {i + 1} 镜"} for i in range(5)]
    board = requests.post(f"{BASE}/api/v1/storyboards", json={
        "project_id": pid, "title": "第一集 · 图生视频", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}).json()["board"]

    # ---------- 1) auto 策略：没有视频工作流时如实运镜 ----------
    trial = requests.post(f"{BASE}/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": pid, "source_mode": "synthetic",
        "video_policy": "auto", "with_voice": False, "with_subtitles": True}).json()
    check(trial["spec"]["video_policy"] == "auto", "创建时应保存 video_policy")
    requests.post(f"{BASE}/api/v1/trial-productions/{trial['id']}/run", json={})

    deadline = time.time() + 600
    detail = trial
    while time.time() < deadline:
        detail = requests.get(f"{BASE}/api/v1/trial-productions/{trial['id']}").json()
        if detail["status"] not in ("queued", "running", "draft"):
            break
        time.sleep(3)
    check(detail["status"] == "succeeded", f"试生产失败：{detail.get('error')}")

    report = detail["report"]
    check(report["video_policy"] == "auto", "报告应记录视频策略")
    check(report["i2v_shots"] == 0, "没有工作流时不应出现图生视频")
    check(report["ken_burns_shots"] == 5, "5 镜都应如实标 FFmpeg 运镜")
    check(report["video_preflight"]["workflow_exists"] is False, "应如实报告工作流缺失")
    check(report["video_preflight"]["i2v_capable"] is False, "缺工作流时不能声称可接首帧")
    reason = detail["shots"][0]["generated"]["video"]["reason"]
    check("没有可用的图生视频" in reason, f"原因应写明没有图生视频工作流：{reason}")
    check(report["validation"]["valid"] is True, "成片仍应通过 ffprobe")

    # ---------- 2) 独立空跑：用真实生成的关键帧当首帧 ----------
    dry = requests.post(f"{BASE}/api/v1/trial-productions/i2v/dry-run",
                        json={"trial_id": trial["id"]}).json()
    check(dry["executed"] is False, "空跑不应标记为已执行")
    check(dry["shot_count"] == 5, "空跑应覆盖 5 镜")
    check(dry["ready_count"] == 0, "本机无 ComfyUI，不应报就绪")
    first = dry["shots"][0]
    check(first["keyframe_source"] == "synthetic", "首帧应来自本镜关键帧")
    check(first["first_frame"]["exists"] is True, "首帧文件应真实存在")
    check(first["first_frame"]["width"] > 0, "应读出首帧真实宽度")
    check(any("图生视频工作流不存在" in b for b in first["blockers"]), "应如实列出缺口")
    check(Path(dry["report_path"]).is_file(), "空跑结果应落盘")

    run_dir = DATA / "trial_productions/i2v_dry_runs" / dry["job_id"]
    saved = sorted(run_dir.glob("*i2v*"))
    check(bool(saved), "空跑目录应留下 i2v 首帧注入留证文件")

    print(json.dumps({
        "trial_id": trial["id"],
        "status": detail["status"],
        "duration_sec": report["duration_sec"],
        "final_bytes": report["validation"]["size_bytes"],
        "video_sources": report["video_sources"],
        "video_preflight": report["video_preflight"],
        "ken_burns_reason": reason,
        "dry_run": {
            "ready": f"{dry['ready_count']}/{dry['shot_count']}",
            "object_info": dry["object_info_available"],
            "first_frame": first["first_frame"],
            "first_blockers": first["blockers"][:3],
            "report": dry["report_path"],
        },
        "artifacts": [str(p) for p in saved][:4],
    }, ensure_ascii=False, indent=2))
    print("CLEANUP", json.dumps({"project_id": pid, "trial_id": trial["id"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
