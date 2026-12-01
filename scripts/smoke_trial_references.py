"""真实链路冒烟：分镜 → 试生产（synthetic）→ 参考图解析 → 真实 FFmpeg 成片。

不是单元测试的替身：这里不 mock 任何媒体函数，跑完检查成片文件与报告。
"""
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".e2e-refs"
if DATA.exists():
    shutil.rmtree(DATA)
os.environ["80ERA_DATA_DIR"] = str(DATA)
os.environ.setdefault("80ERA_COMFY_WORKFLOW_DIR", str(ROOT / ".tmpbuild" / "no-workflows"))

sys.path.insert(0, str(ROOT / "apps" / "backend"))
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app import trial_production as tp  # noqa: E402

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def main() -> int:
    project = client.post("/api/v1/projects", json={"name": "参考图冒烟" + uuid.uuid4().hex[:4]}).json()
    upload = client.post("/api/v1/media/upload", files={"file": ("c.png", PNG, "image/png")},
                         data={"purpose": "visual_asset"})
    assert upload.status_code == 200, upload.text
    cover = upload.json()["url"]
    asset = client.post("/api/v1/visual-assets", json={
        "name": "林知夏", "asset_type": "character", "scope": "project",
        "project_id": project["id"], "summary": "旧书店老板", "cover_url": cover,
    }).json()["asset"]

    shots = [{
        "id": f"sh-e2e{i:04d}", "scene": f"场景{i}", "description": f"第 {i} 镜画面",
        "dialogue": f"台词{i}", "shot_size": "中景", "camera_move": "缓慢推进" if i == 1 else "固定镜头",
        "duration_sec": 3, "prompt": f"电影感，第 {i} 镜",
    } for i in range(1, 6)]
    board = client.post("/api/v1/storyboards", json={
        "project_id": project["id"], "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]},
    }).json()["board"]
    first_uid = board["payload"]["episodes"][0]["shots"][0]["id"]
    binding = client.post("/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": project["id"], "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": first_uid, "role": "角色",
    })
    assert binding.status_code == 200, binding.text

    created = client.post("/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
        "reference_policy": "auto", "with_voice": False, "with_subtitles": True,
    })
    assert created.status_code == 201, created.text
    trial = created.json()
    print("created", trial["id"], "shots", len(trial["shots"]),
          "refs", trial["shots"][0].get("reference_ready"))

    tp._execute(trial["id"])
    detail = client.get(f"/api/v1/trial-productions/{trial['id']}").json()
    print(json.dumps({
        "status": detail["status"], "error": detail["error"], "phase": detail["phase"],
        "report": {k: detail["report"].get(k) for k in (
            "shot_count", "duration_sec", "keyframe_sources", "synthetic_shots",
            "reference_policy", "reference_bound_shots", "reference_applied_shots",
            "img2img_shots")},
        "reference_details": detail["report"].get("reference_details"),
        "validation": detail.get("validation"),
        "final_url": detail.get("final_url"),
    }, ensure_ascii=False, indent=2))
    if detail["status"] != "succeeded":
        return 1
    render = DATA / "media_uploads" / "renders" / str(detail["renders_name"])
    print("render", render, render.stat().st_size if render.is_file() else "MISSING")
    assert render.is_file() and render.stat().st_size > 10000
    assert detail["report"]["reference_bound_shots"] == 1
    assert detail["report"]["reference_applied_shots"] == 0
    assert detail["validation"]["valid"] is True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
