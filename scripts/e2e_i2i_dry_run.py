"""第五十九阶段：图生图空跑（dry-run）真实链路验证。

对冻结后端做两件事，全程不调用 ComfyUI 生成：
1. 独立预演接口：按项目资产绑定解析参考图，逐镜给「就绪 / 缺口」结论并落盘留证。
2. 试生产 reference_policy=dry_run：截帧仍是 synthetic，但报告单独记录预演结果，
   不得把空跑说成「参考图已生效」。
"""
import io
import json
import sys
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw

BASE = "http://127.0.0.1:8000"
DATA = Path(r"D:/coder/dJ/build/runtime/backend/data")
OUT = Path(__file__).resolve().parents[1] / ".tmpbuild"


def png_bytes(text: str, size=(1024, 1024)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, (238, 232, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle([36, 36, size[0] - 36, size[1] - 36], outline=(120, 104, 180), width=6)
    draw.text((60, 60), text, fill=(60, 50, 90))
    img.save(buf, format="PNG")
    return buf.getvalue()


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    project = requests.post(f"{BASE}/api/v1/projects",
                            json={"name": f"第59阶段图生图空跑-{stamp}", "type": "drama"}).json()
    pid = project["id"]

    ref_bytes = png_bytes("LIN ZHIXIA · character sheet")
    (OUT / "ref59.png").write_bytes(ref_bytes)
    url = requests.post(f"{BASE}/api/v1/media/upload",
                        files={"file": ("ref59.png", ref_bytes, "image/png")},
                        data={"purpose": "visual_asset"}).json()["url"]
    asset = requests.post(f"{BASE}/api/v1/visual-assets", json={
        "name": "温以宁", "asset_type": "character", "scope": "project",
        "project_id": pid, "summary": "女主", "cover_url": url}).json()["asset"]

    shots = [{"id": f"sh-dry{stamp % 10000}{i}", "scene": f"旧书店 {i + 1}", "description": f"第 {i + 1} 镜画面",
              "dialogue": f"台词 {i + 1}", "shot_size": "中景", "camera_move": "固定镜头",
              "duration_sec": 4, "prompt": f"雨夜旧书店，温以宁翻药典，第 {i + 1} 镜"} for i in range(5)]
    board = requests.post(f"{BASE}/api/v1/storyboards", json={
        "project_id": pid, "title": "第一集 · 空跑", "source": "template",
        "payload": {"episodes": [{"title": "第一集", "shots": shots}]}}).json()["board"]

    requests.post(f"{BASE}/api/v1/visual-assets/bindings", json={
        "asset_id": asset["id"], "project_id": pid, "episode": "第一集",
        "shot_code": "E1-S001", "shot_uid": shots[0]["id"], "role": "角色"})

    # ---------- 1) 独立预演接口 ----------
    dry = requests.post(f"{BASE}/api/v1/trial-productions/i2i/dry-run", json={
        "project_id": pid,
        "shots": [{"shot_uid": s["id"], "shot_code": f"E1-S{i + 1:03d}", "image_prompt": s["prompt"]}
                  for i, s in enumerate(shots)]}).json()
    check(dry["executed"] is False, "空跑不应标记为已执行")
    check(dry["shot_count"] == 5, "预演应覆盖 5 镜")
    first = dry["shots"][0]
    check(first["bound_count"] == 1, "第 1 镜应解析到 1 个绑定资产")
    check(first["reference"]["exists"] is True, "参考图文件应真实存在")
    check(first["reference"]["width"] == 1024, "应读出参考图真实宽度")
    check(first["ready"] is False, "本机无 ComfyUI，不应报就绪")
    check(any("工作流不存在" in b or "ComfyUI 未在线" in b for b in first["blockers"]),
          "应如实列出缺口")
    check(Path(dry["report_path"]).is_file(), "预演结果应落盘")
    unbound = dry["shots"][1]
    check(unbound["bound_count"] == 0 and unbound["blockers"], "未绑定镜头应给出明确结论")

    print("预演接口：", json.dumps({
        "ready": f"{dry['ready_count']}/{dry['shot_count']}",
        "object_info": dry["object_info_available"],
        "first_ref": first["reference"],
        "first_blockers": first["blockers"][:3],
        "report": dry["report_path"],
    }, ensure_ascii=False, indent=2))

    # ---------- 2) 试生产 dry_run 策略 ----------
    trial = requests.post(f"{BASE}/api/v1/trial-productions/from-storyboard", json={
        "board_id": board["id"], "project_id": pid, "source_mode": "synthetic",
        "reference_policy": "dry_run", "with_voice": False, "with_subtitles": True}).json()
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
    keyframe = detail["shots"][0]["generated"]["keyframe"]
    check(keyframe["source"] == "synthetic", "dry_run 不应把关键帧换成图生图")
    check(keyframe["reference"]["applied"] is False, "空跑不能声称参考图已生效")
    check("dry_run" in keyframe["reference"]["reason"], "原因应写明 dry_run")
    check(keyframe["i2i_dry_run"]["executed"] is False, "镜头级空跑记录不应标记已执行")
    check(report["img2img_dry_run_shots"] == 1, "报告应记录 1 镜空跑")
    check(report["img2img_shots"] == 0, "报告不应出现图生图生成")
    check(report["reference_applied_shots"] == 0, "参考图生效数应为 0")
    check(report["validation"]["valid"] is True, "成片应通过 ffprobe")

    run_files = sorted((DATA / "trial_productions/runs" / trial["id"]).glob("*i2i*"))
    check(bool(run_files), "试生产应留下 i2i 预演文件")

    print("试生产：", json.dumps({
        "trial_id": trial["id"], "status": detail["status"],
        "duration_sec": report["duration_sec"], "final_bytes": report["validation"]["size_bytes"],
        "img2img_dry_run_shots": report["img2img_dry_run_shots"],
        "img2img_dry_run_ready": report["img2img_dry_run_ready"],
        "i2i_preflight": report["i2i_preflight"],
        "errors": report["i2i_dry_run_details"][0]["blockers"][:3],
        "artifacts": [str(p.relative_to(DATA)) for p in run_files][:4],
    }, ensure_ascii=False, indent=2))
    print("CLEANUP", json.dumps({"project_id": pid, "trial_id": trial["id"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
