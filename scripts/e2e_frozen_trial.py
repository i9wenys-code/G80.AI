"""对已部署的冻结后端（80era-api.exe）跑一遍真实链路。

验证点：分镜 → 试生产草稿带 shot_uid → 绑定解析 → synthetic 真实成片 → 报告如实标注。
只用标准库，避免依赖环境里的 requests 版本。
"""
import json
import time
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def upload_png():
    boundary = "----e2e" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="c.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode() + PNG + (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="purpose"\r\n\r\nvisual_asset'
        f"\r\n--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(BASE + "/api/v1/media/upload", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)["url"]


def main() -> int:
    project = call("POST", "/api/v1/projects", {"name": "第57阶段冻结冒烟" + uuid.uuid4().hex[:4]})
    cover = upload_png()
    asset = call("POST", "/api/v1/visual-assets", {
        "name": "林知夏", "asset_type": "character", "scope": "project",
        "project_id": project["id"], "summary": "旧书店老板", "cover_url": cover,
    })["asset"]
    shots = [{
        "id": f"sh-e2e{i:04d}", "scene": f"场景{i}", "description": f"第 {i} 镜画面",
        "dialogue": f"台词{i}", "shot_size": "中景", "camera_move": "缓慢推进" if i == 1 else "固定镜头",
        "duration_sec": 3, "prompt": f"电影感，第 {i} 镜",
    } for i in range(1, 6)]
    board = call("POST", "/api/v1/storyboards", {
        "project_id": project["id"], "title": "第一集", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]},
    })["board"]
    uid = board["payload"]["episodes"][0]["shots"][0]["id"]
    call("POST", "/api/v1/visual-assets/bindings", {
        "asset_id": asset["id"], "project_id": project["id"], "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": uid, "role": "角色",
    })

    resolved = call("GET", f"/api/v1/visual-assets/bindings/resolve?project_id={project['id']}"
                           f"&shot_uids={uid}&shot_codes=E1-S001")
    assert resolved["items"][0]["cover_ready"] == 1, resolved

    trial = call("POST", "/api/v1/trial-productions/from-storyboard", {
        "board_id": board["id"], "project_id": project["id"], "source_mode": "synthetic",
        "reference_policy": "auto", "with_voice": False, "with_subtitles": True,
    })
    print("trial", trial["id"], "shots", len(trial["shots"]),
          "first_uid", trial["shots"][0]["shot_uid"], "refs", trial["shots"][0].get("reference_ready"))

    call("POST", f"/api/v1/trial-productions/{trial['id']}/run", {})
    deadline = time.time() + 180
    detail = None
    while time.time() < deadline:
        detail = call("GET", f"/api/v1/trial-productions/{trial['id']}")
        if detail["status"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(3)
    assert detail and detail["status"] == "succeeded", detail and detail.get("error")
    report = detail["report"]
    print(json.dumps({
        "status": detail["status"], "duration": report["duration_sec"],
        "keyframe_sources": report["keyframe_sources"],
        "reference_bound_shots": report["reference_bound_shots"],
        "reference_applied_shots": report["reference_applied_shots"],
        "reference_reason": [r["reason"] for r in report["reference_details"] if r["reason"]],
        "validation_valid": report["validation"]["valid"],
        "validation_size": report["validation"]["size_bytes"],
        "final_url": detail["final_url"],
    }, ensure_ascii=False, indent=2))
    assert report["reference_bound_shots"] == 1
    assert report["reference_applied_shots"] == 0
    assert report["validation"]["valid"] is True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
