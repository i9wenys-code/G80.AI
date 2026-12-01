"""第五十八阶段真实链路冒烟：整批生产 → 单镜重拍 → 重新合成 → 归档含 FINAL。

对冻结后端（http://127.0.0.1:8000）跑真实 FFmpeg 链路，不使用任何替身。
"""
import json
import sys
import time
import uuid
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000"
DATA = Path(__file__).resolve().parents[2] / "build" / "runtime" / "backend" / "data"


def call(method: str, path: str, **kwargs):
    r = requests.request(method, BASE + path, timeout=600, **kwargs)
    if r.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
    return r.json()


def wait(trial_id: str, timeout: float = 300) -> dict:
    deadline = time.time() + timeout
    seen = set()
    while time.time() < deadline:
        data = call("GET", f"/api/v1/trial-productions/{trial_id}")
        key = (data["status"], data["phase"], data["progress"])
        if key not in seen:
            seen.add(key)
            print(f"  [{data['status']}/{data['phase']}] {data['progress']}%")
        if data["status"] not in ("running", "queued", "draft"):
            return data
        time.sleep(1.5)
    raise TimeoutError(trial_id)


def main() -> int:
    suffix = uuid.uuid4().hex[:6]
    project = call("POST", "/api/v1/projects", json={"name": f"第58阶段重跑冒烟-{suffix}", "type": "drama"})
    print("project:", project["id"], project["name"])

    trial = call("POST", "/api/v1/trial-productions", json={
        "title": f"单镜重拍冒烟-{suffix}", "template_id": "lingshan_ep01:5",
        "source_mode": "synthetic", "with_voice": False, "with_subtitles": True,
        "project_id": project["id"], "reference_policy": "auto",
    })
    print("trial:", trial["id"], "shots:", [s["id"] for s in trial["shots"]])

    call("POST", f"/api/v1/trial-productions/{trial['id']}/run", json={})
    first = wait(trial["id"])
    assert first["status"] == "succeeded", first.get("error")
    print("首次成片:", first["final_url"], first["report"]["duration_sec"], "s")
    before_ids = {s["id"]: (s["image_media_id"], s["video_media_id"], s["image_prompt"])
                  for s in first["shots"]}
    before_total = first["report"]["duration_sec"]

    new_prompt = "山谷晨雾里，年轻厨师把大铁勺横在药鼎上，逆光剪影，镜头缓慢左摇，电影写实"
    payload = {"image_prompt": new_prompt, "motion": "pan_left", "duration_sec": 7,
               "voice_text": "这一炉，火候差半口气。"}
    queued = call("POST", f"/api/v1/trial-productions/{trial['id']}/shots/SHOT02/regenerate", json=payload)
    print("重拍入队:", queued["shot_id"], "总时长", queued["total_duration_sec"], "s")
    second = wait(trial["id"])

    assert second["status"] == "succeeded", second.get("error")
    target = next(s for s in second["shots"] if s["id"] == "SHOT02")
    assert target["revision"] == 1, target.get("revision")
    assert target["image_prompt"] == new_prompt
    assert target["duration_sec"] == 7
    assert target["motion"] == "pan_left"
    assert target["last_regenerated_at"]
    for shot in second["shots"]:
        if shot["id"] == "SHOT02":
            continue
        assert (shot["image_media_id"], shot["video_media_id"], shot["image_prompt"]) == before_ids[shot["id"]], shot["id"]
        assert int(shot.get("revision") or 0) == 0

    report = second["report"]
    expected_total = before_total + (7 - 5)
    assert report["duration_sec"] == expected_total, (report["duration_sec"], expected_total)
    assert report["revisions"]["SHOT02"] == 1
    assert report["last_regenerated_shot"] == "SHOT02"
    assert second["validation"]["valid"] is True
    assert second["stale_final"] in (False, 0)
    print("报告:", {k: report[k] for k in ("shot_count", "duration_sec", "revisions", "last_regenerated_shot")})

    render = DATA / "media_uploads" / "renders" / f"trial-{trial['id']}.mp4"
    assert render.is_file() and render.stat().st_size > 10000, render
    print("渲染文件:", render.name, render.stat().st_size, "bytes")

    # 归档必须真的包含成片：旧实现 final_media_id 为空，09_output 一直是空的。
    outputs = sorted(DATA.glob("project_archive/*/09_output/*.mp4"), key=lambda p: p.stat().st_mtime)
    assert outputs, "09_output 没有成片，归档仍然缺 FINAL"
    latest = outputs[-1]
    assert latest.stat().st_size == render.stat().st_size, (latest, latest.stat().st_size)
    print("归档 FINAL:", latest.relative_to(DATA).as_posix(), latest.stat().st_size, "bytes")
    print("归档状态:", second["archive"].get("status"), "valid:", second["archive"].get("valid"))

    manifest = sorted(DATA.glob("project_archive/*/archive_manifest.json"))
    if manifest:
        data = json.loads(manifest[-1].read_text(encoding="utf-8"))
        finals = [f for f in data.get("files", []) if str(f.get("path", "")).startswith("09_output/")]
        print("manifest 09_output 条目:", len(finals))
        assert finals, "manifest 里 09_output 为空，成片没有进入归档清单"

    print("PROJECT_ID=" + project["id"])
    print("TRIAL_ID=" + trial["id"])
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
