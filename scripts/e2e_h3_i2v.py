"""真机验证：MiniMax H3 图生视频（h3_i2v）走完整试生产链路。

验收点：
- 5 镜全部 h3_i2v，t2v_shots/wan_i2v=0，每镜都有可追溯的首帧名。
- H3 工作流预检 h3_i2v_capable / h3_i2v_executable 为真。
- 关键帧真上传并接进 first_frame：出片首帧与本镜关键帧像素相似度高（非默认图）。
- 成片 ffprobe 通过，视频带 AAC 音频（H3 自带）。
- 用 512x896（H3 实测尺寸），不用 Wan 的 768x1280。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src import perceptual  # noqa: E402

BASE = "http://127.0.0.1:8000/api/v1"
FFPROBE = r"D:\python_80era\ffmpeg\bin\ffprobe.exe"
FFMPEG = r"D:\python_80era\ffmpeg\bin\ffmpeg.exe"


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


def first_frame_of(video: str, dst: Path) -> bool:
    r = subprocess.run([FFMPEG, "-y", "-v", "error", "-i", video, "-frames:v", "1",
                        str(dst)], capture_output=True, text=True)
    return r.returncode == 0 and dst.is_file()


def main() -> int:
    stamp = int(time.time())
    project = requests.post(f"{BASE}/projects", json={
        "name": f"真机H3图生视频-{stamp}", "type": "drama"}, timeout=20).json()
    shots = [{"id": f"sh-h3i{stamp % 10000}{i}", "scene": f"药庐 {i + 1}",
              "description": f"第 {i + 1} 镜", "dialogue": f"台词 {i + 1}",
              "shot_size": "中景", "camera_move": "缓慢推进",
              "duration_sec": 3, "prompt": f"古代药庐内，年轻女医师缓缓回头看镜头，第 {i + 1} 镜，自然环境音"}
             for i in range(5)]  # 试生产要求 5–10 镜；H3 约 110s/镜
    board = requests.post(f"{BASE}/storyboards", json={
        "project_id": project["id"], "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}, timeout=20).json()["board"]
    trial = requests.post(f"{BASE}/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "ai",
        "video_policy": "h3_i2v", "with_voice": False, "with_subtitles": False,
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
    check(sources == ["h3_i2v"] * 5, "5 镜全部走 H3 图生视频")
    check(report["h3_i2v_shots"] == 5 and report["t2v_shots"] == 0 and report["i2v_shots"] == 0
          and report["h3_t2v_shots"] == 0, "报告计数正确（只有 h3_i2v）")
    pf = report["video_preflight"]
    check(pf.get("h3_i2v_workflow_exists") is True, "H3 i2v 工作流存在")
    check(pf.get("h3_i2v_capable") is True, "H3 i2v 工作流有首帧入口")
    check(pf.get("h3_i2v_executable") is True, "H3 i2v 可执行")
    check(all(s["generated"]["video"].get("first_frame") for s in result["shots"]),
          "每镜都有首帧上传记录")
    check(report["validation"]["valid"] is True, "成片验收通过")

    # 逐镜：音频流 + 首帧贴合度（关键帧 vs 出片首帧）
    art = ROOT / "artifacts" / "h3_i2v_e2e"
    art.mkdir(parents=True, exist_ok=True)
    audio_ok, sims = [], []
    for i, shot in enumerate(result["shots"]):
        vp = shot["generated"]["video"].get("path")
        audio_ok.append(bool(vp) and probe_audio(vp))
        keyframe = shot["generated"]["keyframe"].get("path")
        ff = art / f"shot{i + 1}_first.png"
        if vp and keyframe and first_frame_of(vp, ff):
            sims.append(round(float(perceptual.similarity(keyframe, str(ff))), 4))
        print(f"  shot {i + 1}: first_frame={shot['generated']['video'].get('first_frame')} "
              f"sim={sims[-1] if i < len(sims) else None}", flush=True)
    print("shot audio streams:", audio_ok, flush=True)
    print("first-frame similarities:", sims, flush=True)
    check(all(audio_ok), "每镜视频自带音频流")
    check(len(sims) == 5 and all(s >= 0.9 for s in sims),
          "每镜出片首帧与本镜关键帧高度贴合（首帧真生效）")

    out = {
        "project_id": project["id"], "trial_id": trial["id"], "status": result["status"],
        "video_sources": sources, "h3_i2v_shots": report["h3_i2v_shots"],
        "video_preflight": pf, "audio_streams": audio_ok, "first_frame_similarities": sims,
        "validation": {k: report["validation"].get(k)
                       for k in ("valid", "duration_sec", "size_bytes")},
    }
    Path("scripts/.last_e2e_h3_i2v.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
