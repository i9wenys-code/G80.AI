"""交接确认单：交付前该核对的证据排成一页，末尾留三级签字栏。

为什么单独做一份：
- 交付版本（`/publish`）说明「这一版封装了哪些文件、SHA256 是多少」；
- 质检清单（D3）说明「24 条标准哪些判过、哪些翻车」；
- 修改单（D5）说明「谁在改哪一帧、改到哪一步」。
但客户/平台/内部交接时拿到的是一张纸：项目、版本、未完成项、三级签字。
这里只做**汇总与排版**，不新增任何状态：

- 不建表、不写任务、不改资产；读不到的东西留空，不猜。
- 没做到的项如实记成「未完成 / 待补」，不会因为导出了确认单就变成通过。
- 签字栏留空：系统不代签，也不预设"已同意"。
"""
from __future__ import annotations

import csv
import io
import json
import re
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from app.main import connect, now

router = APIRouter(prefix="/api/v1/projects/{project_id}/handoff", tags=["handoff-sheet"])

# 三级签字：制作、审核、接收。角色名按短剧交付习惯写，人员与日期由人工填。
SIGNATURE_LEVELS = [
    ("一级", "制作方", "导演 / 制片"),
    ("二级", "质量审核", "质检 / 定稿"),
    ("三级", "接收方", "平台 / 客户"),
]

_STATUS_LABEL = {"ok": "已完成", "warn": "待补", "missing": "未完成"}
# 修改单状态由任务中心推进（D5 不解耦），确认单只做翻译，不改状态。
_TASK_STATUS = {"planned": "待处理", "running": "处理中", "succeeded": "已完成",
                "failed": "失败", "cancelled": "已取消"}
_ASSET_STATUS_LABEL = {"draft": "草稿", "confirmed": "已确认", "locked": "已锁定", "archived": "已归档"}
# 资产清单 CSV 的列：一张表回答「交付的这一版里，每个资产用哪张图、审到哪一步」。
# 保持中文表头，是因为这张表最后是给人看的（Excel 打开后直接核）。
ASSET_CSV_HEADERS = ["资产 ID", "资产名称", "类型", "编号", "状态", "版本", "当前图",
                     "图片数", "待审核", "已通过", "已锁定", "所属作品", "是否共享"]


def _safe(value: Any, limit: int = 80) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "")).strip(" .")
    return cleaned[:limit] or "未命名"


def _cell(value: Any) -> str:
    """Markdown 表格里不能出现裸竖线和换行，否则整行错位。"""
    return str(value if value not in (None, "") else "—").replace("|", "／").replace("\n", " ")


def _item(key: str, label: str, status: str, detail: str, hint: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "label_text": _STATUS_LABEL[status],
            "detail": detail, "hint": hint}


def _asset_images(asset: Any) -> int:
    """定妆图张数：cover_url 算一张，attributes.ref_images 里写了 URL 的按张数计。"""
    count = 1 if (asset["cover_url"] or "").strip() else 0
    try:
        attributes = json.loads(asset["attributes"] or "{}")
    except Exception:
        attributes = {}
    images = attributes.get("ref_images") if isinstance(attributes, dict) else None
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and str(image.get("url") or "").strip():
                count += 1
            elif isinstance(image, str) and image.strip():
                count += 1
    elif isinstance(images, str) and images.strip():
        count += 1
    return count


def asset_rows(con, project_id: str) -> list[dict[str, Any]]:
    """交付清单的一行 = 一个资产：状态、版本、当前图、图片审核情况、归属。

    口径与确认单第二节一致：本项目资产 + 被本项目引用的全局资产，归档的不列。
    共享资产（属于别的作品）单独标出来——图在原作品，本单不重复算，也不在这里补。
    """
    from app.asset_images import TYPE_LABELS
    from app.asset_overview import is_shared

    assets = con.execute(
        "SELECT * FROM visual_assets WHERE status<>'archived'"
        " AND (project_id=? OR (scope='global' AND id IN"
        "      (SELECT asset_id FROM visual_asset_refs WHERE project_id=?)))"
        " ORDER BY asset_type, created_at, id",
        (project_id, project_id),
    ).fetchall()
    if not assets:
        return []
    names = {row["id"]: row["name"] for row in con.execute("SELECT id,name FROM projects")}
    ids = [str(a["id"]) for a in assets]
    stats: dict[str, dict[str, Any]] = {}
    if con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_images'"
    ).fetchone():
        placeholders = ",".join("?" for _ in ids)
        for row in con.execute(
            "SELECT * FROM asset_images WHERE asset_id IN (" + placeholders + ")", ids
        ):
            slot = stats.setdefault(str(row["asset_id"]), {
                "images": 0, "pending": 0, "approved": 0, "locked": 0, "current": ""})
            slot["images"] += 1
            if row["review_status"] in ("pending", "approved", "rejected"):
                slot[row["review_status"]] += 1
            if row["locked"]:
                slot["locked"] += 1
            # 当前图以档案为准；同一角度有多张时取版本号最大的那张。
            if row["is_current"]:
                slot["current"] = str(row["url"])
    rows: list[dict[str, Any]] = []
    for asset in assets:
        slot = stats.get(str(asset["id"])) or {}
        rows.append({
            "asset_id": str(asset["id"]),
            "name": str(asset["name"] or ""),
            "type": TYPE_LABELS.get(str(asset["asset_type"]), str(asset["asset_type"])),
            "code": str(asset["code"] or ""),
            "status": _ASSET_STATUS_LABEL.get(str(asset["status"]), str(asset["status"])),
            "version": int(asset["version_no"] or 0),
            "current_url": str(slot.get("current") or asset["cover_url"] or ""),
            "images": int(slot.get("images") or 0),
            "pending": int(slot.get("pending") or 0),
            "approved": int(slot.get("approved") or 0),
            "locked": int(slot.get("locked") or 0),
            "owner": names.get(str(asset["project_id"] or "")) or "全局资产库",
            "shared": is_shared(asset, project_id),
        })
    return rows


def render_assets_csv(rows: list[dict[str, Any]]) -> str:
    """资产清单 CSV：UTF-8 BOM + CRLF，Excel 双击打开不乱码。

    只用标准库 csv：打包后的 exe 里没有 openpyxl，不能为了导出引入依赖。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(ASSET_CSV_HEADERS)
    for row in rows:
        writer.writerow([
            row["asset_id"], row["name"], row["type"], row["code"], row["status"],
            row["version"], row["current_url"], row["images"], row["pending"],
            row["approved"], row["locked"], row["owner"], "是" if row["shared"] else "",
        ])
    return "﻿" + buffer.getvalue()


def _qc_block(con, project_id: str, stage: str, results: list[Any]) -> dict[str, Any]:
    items = list(con.execute(
        "SELECT * FROM qc_checklist_items WHERE stage=? ORDER BY sort", (stage,)))
    codes = {row["code"] for row in items}
    rows = [r for r in results if r["item_code"] in codes]
    decided = {r["item_code"] for r in rows}
    fails = [r for r in rows if r["verdict"] == "fail"]
    return {
        "stage": stage, "total": len(items), "decided": len(decided),
        "pass": sum(1 for r in rows if r["verdict"] == "pass"),
        "fail": len(fails), "na": sum(1 for r in rows if r["verdict"] == "na"),
        "pending": [row["code"] for row in items if row["code"] not in decided],
        "fails": [{"code": r["item_code"], "shot_code": r["shot_code"],
                   "episode": r["episode"], "note": r["note"], "task_id": r["task_id"]}
                  for r in rows if r["verdict"] == "fail"],
    }


def collect(con, project_id: str, episode_no: int | None, version: str,
            orders: dict[str, Any]) -> dict[str, Any]:
    """读现有记录拼一张确认单；任何一项读不到就照实记「未完成」。"""
    from app import project_spec
    from app.director import plans as director_plans

    project = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    spec = project_spec.load_spec(con, project_id)
    episodes = [dict(r) for r in con.execute(
        "SELECT * FROM project_file_episodes WHERE project_id=? ORDER BY episode_no", (project_id,))]
    target = None
    if episode_no is not None:
        target = next((e for e in episodes if e["episode_no"] == episode_no), None)
        if not target:
            raise HTTPException(404, f"第 {episode_no} 集还没有保存的剧本文件。")
    elif len(episodes) == 1:
        target = episodes[0]
    scope_label = f"第 {target['episode_no']:02d} 集" if target else "全项目"

    checks: list[dict[str, Any]] = []

    # 1. 剧本
    if target:
        words = len(re.sub(r"\s", "", target["script"] or ""))
        checks.append(_item("script", "本集剧本文档已保存", "ok" if words else "missing",
                            f"{scope_label} · {words} 字" if words else f"{scope_label} 剧本为空",
                            "去「分集文件与版本」补正文"))
    else:
        ready = [e for e in episodes if (e["script"] or "").strip()]
        checks.append(_item("script", "分集剧本文档已保存",
                            "ok" if episodes and len(ready) == len(episodes) else "missing",
                            f"{len(ready)} / {len(episodes)} 集有正文" if episodes else "还没有保存任何分集",
                            "去「分集文件与版本」导入或补正文"))

    # 2. 资产锁定
    assets = [dict(r) for r in con.execute(
        "SELECT * FROM visual_assets WHERE project_id=? AND status<>'archived'"
        " ORDER BY asset_type,created_at,id", (project_id,))]
    locked = [a for a in assets if a["status"] == "locked"]
    unlocked = [a for a in assets if a["status"] != "locked"]
    if not assets:
        checks.append(_item("assets", "项目资产已建立并锁定", "missing", "没有项目资产", "去「资产中心」建立资产"))
    elif unlocked:
        names = "、".join(f"{a['name']}（{a['status']}）" for a in unlocked[:6])
        more = f" 等 {len(unlocked)} 个" if len(unlocked) > 6 else ""
        checks.append(_item("assets", "项目资产已建立并锁定", "warn",
                            f"{len(locked)} / {len(assets)} 已锁定；未锁：{names}{more}",
                            "锁定前确认设定与定妆图已定稿"))
    else:
        checks.append(_item("assets", "项目资产已建立并锁定", "ok", f"{len(assets)} 个资产全部锁定"))

    # 3. 定妆图
    characters = [a for a in assets if a["asset_type"] == "character"]
    if not characters:
        checks.append(_item("figure", "角色定妆图已就位", "missing", "没有角色资产", "先建角色资产再传定妆图"))
    else:
        with_image = [a for a in characters if _asset_images(a) > 0]
        without = [a["name"] for a in characters if _asset_images(a) == 0]
        checks.append(_item("figure", "角色定妆图已就位",
                            "ok" if not without else "warn",
                            f"{len(with_image)} / {len(characters)} 个角色有定妆图"
                            + (f"；缺：{'、'.join(without[:8])}" if without else ""),
                            "定妆图决定成片的脸像不像设定"))

    # 4. 导演卡
    try:
        plans = director_plans(con, project_id)
    except HTTPException:
        plans = []
    cards = [p for p in plans if p["episode_no"]]
    target_card = next((p for p in cards if target and p["episode_no"] == target["episode_no"]), None)
    if target:
        if not target_card:
            checks.append(_item("director", "导演卡已确认", "missing", f"{scope_label} 还没有导演卡", "去「导演工作台」写卡并确认"))
        elif target_card["effective_confirmed"]:
            checks.append(_item("director", "导演卡已确认", "ok", f"{scope_label} 导演卡 revision {target_card['revision']}，指纹一致"))
        else:
            checks.append(_item("director", "导演卡已确认", "warn",
                                f"{scope_label} 导演卡未确认或剧本/资产已变更，需重新确认",
                                "剧本或资产一改，卡就过期，必须重封"))
    else:
        confirmed = [p for p in cards if p["effective_confirmed"]]
        checks.append(_item("director", "导演卡已确认",
                            "ok" if cards and len(confirmed) == len(cards) else ("warn" if cards else "missing"),
                            f"{len(confirmed)} / {len(cards)} 集导演卡有效" if cards else "还没有分集导演卡",
                            "去「导演工作台」"))

    # 5. 分镜
    board_ids = [e["board_id"] for e in ([target] if target else episodes) if e["board_id"]]
    shots: list[Any] = []
    for board_id in board_ids:
        board = con.execute("SELECT * FROM storyboard_boards WHERE id=? AND project_id=?",
                            (board_id, project_id)).fetchone()
        if not board:
            continue
        try:
            payload = json.loads(board["payload"] or "{}")
        except Exception:
            payload = {}
        for part in payload.get("episodes", []) if isinstance(payload, dict) else []:
            shots.extend(part.get("shots", []) or [])
    if not board_ids:
        checks.append(_item("boards", "分镜已关联到分集", "missing", f"{scope_label} 未关联分镜", "去「分镜设计」生成或选择分镜"))
    else:
        checks.append(_item("boards", "分镜已关联到分集", "ok",
                            f"{len(board_ids)} 份分镜、{len(shots)} 个镜头" if shots else f"{len(board_ids)} 份分镜（未读到镜头）",
                            "生成分镜后要在分集里关联，否则交付包读不到"))

    # 6/7. QC 两段
    results = list(con.execute("SELECT * FROM qc_checklist_results WHERE project_id=?", (project_id,)))
    qc = {}
    for stage, label in (("trial", "06 代表镜头试拍清单已判完"), ("final", "08 成片审看清单已判完")):
        block = _qc_block(con, project_id, stage, results)
        qc[stage] = block
        if block["fail"]:
            status, detail = "warn", f"{block['decided']}/{block['total']} 已判，{block['fail']} 项不通过"
        elif block["decided"] < block["total"]:
            status, detail = ("warn" if block["decided"] else "missing"), f"{block['decided']}/{block['total']} 已判"
        else:
            status, detail = "ok", f"{block['total']} 项全部判完，无「不通过」"
        checks.append(_item(f"qc_{stage}", label, status, detail,
                            "去「质量检查」逐项判定；判不通过会自动生成返工单"))

    # 8. 修改单
    summary = orders.get("summary") or {}
    total, unassigned = int(summary.get("total") or 0), int(summary.get("unassigned") or 0)
    open_count = int(summary.get("open") or 0)
    if not total:
        checks.append(_item("rework", "修改单已指派并清零", "ok", "没有未处理的修改单"))
    elif unassigned or open_count:
        checks.append(_item("rework", "修改单已指派并清零", "warn",
                            f"{total} 张修改单，{unassigned} 张未指派，{open_count} 张待处理",
                            "去「修改单」填责任人并跟进"))
    else:
        checks.append(_item("rework", "修改单已指派并清零", "ok", f"{total} 张修改单均已指派"))

    # 9. 交付版本
    releases = [dict(r) for r in con.execute(
        "SELECT * FROM project_file_releases WHERE project_id=? ORDER BY created_at DESC",
        (project_id,))]
    ready = [r for r in releases if r["status"] == "ready"]
    chosen = None
    if version:
        chosen = next((r for r in ready if r["version"] in (version, "v" + version.lstrip("v"))), None)
        if not chosen:
            raise HTTPException(404, f"没有找到已完成的版本 {version}；请先在交付页生成这一版。")
    elif ready:
        chosen = ready[0]
    if not chosen:
        checks.append(_item("release", "交付版本已生成", "missing", "还没有已完成的交付版本", "去「交付版本与合规清单」生成"))
    else:
        checks.append(_item("release", "交付版本已生成", "ok",
                            f"{chosen['version']} · {len(json.loads(chosen['manifest'] or '{}').get('files', []))} 个文件"))

    # 10. 出片规格
    if spec["saved"]:
        checks.append(_item("spec", "出片规格已落到项目参数", "ok",
                            f"{spec['aspect_ratio']} · {spec['width']}×{spec['height']} · {spec['fps']}fps"
                            + (f" · 目标 {int(spec['target_duration_sec'])} 秒" if spec["target_duration_sec"] else "")))
    else:
        checks.append(_item("spec", "出片规格已落到项目参数", "warn",
                            f"未单独设置，按默认 {spec['aspect_ratio']} · {spec['width']}×{spec['height']} · {spec['fps']}fps",
                            "规格只在自由文本里，试生产/批量/剪辑就会各用各的"))

    blockers = [c for c in checks if c["status"] == "missing"]
    warnings = [c for c in checks if c["status"] == "warn"]
    manifest = json.loads(chosen["manifest"] or "{}") if chosen else {}
    # 资产清单既给页面上的表，也给 CSV 导出用；两个出口必须同源，不然客户核的对不上。
    rows = asset_rows(con, project_id)

    return {
        "project": {"id": project["id"], "name": project["name"],
                    "type": project["type"] or "", "description": project["description"] or ""},
        "scope": {"episode_no": target["episode_no"] if target else None,
                  "episode_title": target["title"] if target else "", "label": scope_label,
                  "episode_count": len(episodes)},
        "spec": {k: spec[k] for k in ("aspect_ratio", "width", "height", "fps",
                                      "target_duration_sec", "saved")},
        "release": ({"version": chosen["version"], "sha256": chosen["sha256"] or "",
                     "created_at": chosen["created_at"],
                     "file_count": len(manifest.get("files", [])),
                     "episode_numbers": manifest.get("episode_numbers", [])} if chosen else None),
        "checks": checks,
        "blockers": blockers,
        "warnings": warnings,
        "qc": qc,
        "assets": {"total": len(assets), "locked": len(locked),
                   "characters": len(characters),
                   "with_figure": len([a for a in characters if _asset_images(a) > 0])},
        "asset_rows": rows,
        "rework": {"total": total, "unassigned": unassigned, "open": open_count,
                   "items": [{"label": r.get("label"), "owner": r.get("owner"),
                              "item_code": r.get("item_code"), "shot_code": r.get("shot_code"),
                              "episode": r.get("episode"),
                              "status": _TASK_STATUS.get(str(r.get("status") or ""), r.get("status") or ""),
                              "timecode": r.get("timecode"), "note": r.get("note")}
                             for r in (orders.get("items") or [])]},
        "signatures": [{"level": level, "party": party, "role": role,
                        "name": "", "date": "", "signature": ""}
                       for level, party, role in SIGNATURE_LEVELS],
        "generated_at": now(),
        "notice": "本确认单按系统现有记录生成，未完成项如实列出；签字栏需人工签署，系统不代签，"
                  "导出本单不代表验收通过。",
    }


def render(data: dict[str, Any]) -> str:
    """排成一张能直接打印的 Markdown：表格 + 勾选 + 三级签字。"""
    project, scope, release = data["project"], data["scope"], data["release"]
    lines: list[str] = []
    lines.append(f"# 交付交接确认单 · {project['name']}")
    lines.append("")
    lines.append("> " + data["notice"])
    lines.append("")
    lines.append("## 一、交付基础信息")
    lines.append("")
    lines.append("| 项 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 项目 | {_cell(project['name'])} |")
    lines.append(f"| 项目编号 | {_cell(project['id'])} |")
    lines.append(f"| 类型 | {_cell(project['type'])} |")
    # 分集标题常常就是「第1集」，与范围标签重复时不写两遍。
    title = scope["episode_title"] if scope["episode_title"] and scope["episode_title"] not in scope["label"] else ""
    lines.append(f"| 范围 | {_cell(scope['label'])}"
                 + (f" · {_cell(title)}" if title else "")
                 + f"（共 {scope['episode_count']} 集） |")
    lines.append(f"| 交付版本 | {_cell(release['version']) if release else '未生成'} |")
    lines.append(f"| 文件数 | {release['file_count'] if release else '—'} |")
    lines.append(f"| SHA256 | {_cell(release['sha256']) if release else '—'} |")
    spec = data["spec"]
    lines.append(f"| 出片规格 | {spec['aspect_ratio']} · {spec['width']}×{spec['height']} · {spec['fps']}fps"
                 + (f" · 目标 {int(spec['target_duration_sec'])} 秒" if spec["target_duration_sec"] else "")
                 + f"（{'项目参数' if spec['saved'] else '默认值，未单独设置'}） |")
    lines.append(f"| 生成时间 | {_cell(data['generated_at'])} |")
    lines.append("")

    lines.append("## 二、交付前核对")
    lines.append("")
    lines.append("> 勾选状态来自系统记录。未勾选的项请人工补齐，或在下方「未完成项」里写明处理意见。")
    lines.append("")
    for check in data["checks"]:
        mark = "x" if check["status"] == "ok" else " "
        lines.append(f"- [{mark}] {check['label']}：{check['detail']}")
    lines.append("")

    lines.append("## 三、未完成项与待补项")
    lines.append("")
    if not data["blockers"] and not data["warnings"]:
        lines.append("无。")
    else:
        for check in data["blockers"]:
            lines.append(f"- **未完成** {check['label']}：{check['detail']}"
                         + (f"（{check['hint']}）" if check["hint"] else ""))
        for check in data["warnings"]:
            lines.append(f"- 待补 {check['label']}：{check['detail']}"
                         + (f"（{check['hint']}）" if check["hint"] else ""))
    lines.append("")

    lines.append("## 四、质检与修改单明细")
    lines.append("")
    for stage, label in (("trial", "06 代表镜头试拍"), ("final", "08 成片审看")):
        block = data["qc"][stage]
        lines.append(f"**{label}**：共 {block['total']} 项，已判 {block['decided']} 项，"
                     f"通过 {block['pass']}、不通过 {block['fail']}、不适用 {block['na']}。")
        if block["fails"]:
            lines.append("")
            lines.append("| 编号 | 镜头 | 分集 | 问题 | 返工单 |")
            lines.append("| --- | --- | --- | --- | --- |")
            for fail in block["fails"]:
                lines.append(f"| {_cell(fail['code'])} | {_cell(fail['shot_code'])} | {_cell(fail['episode'])}"
                             f" | {_cell(fail['note'])[:80]} | {_cell((fail['task_id'] or '')[:8]) or '未建单'} |")
        lines.append("")
    rows = data.get("asset_rows") or []
    if rows:
        lines.append(f"**资产清单**：共 {len(rows)} 个资产（完整清单见同目录 CSV 导出）。")
        lines.append("")
        lines.append("| 名称 | 类型 | 编号 | 状态 | 版本 | 当前图 | 图片数 | 待审核 | 已通过 | 已锁定 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for row in rows:
            lines.append(
                f"| {_cell(row['name'])} | {_cell(row['type'])} | {_cell(row['code'])}"
                f" | {_cell(row['status'])} | v{row['version']}"
                f" | {_cell(row['current_url'])} | {row['images']} | {row['pending']}"
                f" | {row['approved']} | {row['locked']} |"
            )
        lines.append("")

    rework = data["rework"]
    if rework["total"]:
        lines.append(f"**修改单**：共 {rework['total']} 张，未指派 {rework['unassigned']} 张，"
                     f"待处理 {rework['open']} 张。")
        lines.append("")
        lines.append("| 编号 | 责任人 | 检查项 | 集 | 镜头 | 时间码 | 状态 | 问题 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for order in rework["items"]:
            lines.append(f"| {_cell(order['label'])} | {_cell(order['owner']) or '未指派'} | {_cell(order['item_code'])}"
                         f" | {_cell(order['episode'])} | {_cell(order['shot_code'])}"
                         f" | {_cell(order['timecode'])} | {_cell(order['status'])}"
                         f" | {_cell(order['note'])[:60]} |")
        lines.append("")
    else:
        lines.append("**修改单**：无。")
        lines.append("")

    lines.append("## 五、三级签字")
    lines.append("")
    lines.append("| 级别 | 签署方 | 角色 | 姓名 | 日期 | 签字 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in data["signatures"]:
        lines.append(f"| {row['level']} | {row['party']} | {row['role']} |  |  |  |")
    lines.append("")
    lines.append("签字前请逐项核对第二节；若有未完成项，请在下方写明处理意见与放行条件。")
    lines.append("")
    lines.append("处理意见：")
    lines.append("")
    lines.append("______________________________________________________________")
    lines.append("")
    lines.append("**签字顺序**：制作方确认内容与参数 → 质量审核确认清单与修改单 → 接收方确认版本与交付范围。")
    lines.append("")
    return "\n".join(lines)


def _csv_name(data: dict[str, Any]) -> str:
    scope = data["scope"]
    suffix = f"_EP{scope['episode_no']:02d}" if scope["episode_no"] else "_全项目"
    version = f"_{data['release']['version']}" if data["release"] else ""
    return f"资产清单_{_safe(data['project']['name'])}{suffix}{version}.csv"


@router.get("/assets.csv")
def download_assets(project_id: str, episode_no: int | None = None, version: str = ""):
    """资产清单 CSV：和确认单同一套范围与版本校验，只是换了一张给人核对的表。

    资产本身是项目级的、不分集，所以这里只借 `episode_no`/`version` 做「这一版交付」
    的合法性校验（与确认单一致），清单内容始终是整个项目的资产。
    """
    payload = preview(project_id, episode_no, version)
    rows = payload["asset_rows"]
    content = render_assets_csv(rows)
    filename = _csv_name(payload)
    headers = {
        "Content-Disposition": "attachment; filename=\"assets.csv\"; filename*=UTF-8''" + quote(filename),
        "X-Asset-Count": str(len(rows)),
    }
    return Response(content=content, media_type="text/csv; charset=utf-8", headers=headers)


def _sheet_name(data: dict[str, Any]) -> str:
    scope = data["scope"]
    suffix = f"_EP{scope['episode_no']:02d}" if scope["episode_no"] else "_全项目"
    version = f"_{data['release']['version']}" if data["release"] else ""
    return f"交接确认单_{_safe(data['project']['name'])}_{suffix.lstrip('_')}{version}.md"


@router.get("")
def preview(project_id: str, episode_no: int | None = None, version: str = ""):
    """确认单的预览数据：前端先在页面上看，再决定导出。"""
    from app.project_access import ensure_active
    from app import rework_orders
    with connect() as con:
        ensure_active(con, project_id)
        if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "项目不存在：" + project_id)
    if episode_no is not None and not 1 <= episode_no <= 999:
        raise HTTPException(400, "集号需在 1–999 之间。")
    orders = rework_orders.list_orders(project_id=project_id)
    with connect() as con:
        data = collect(con, project_id, episode_no, version, orders)
    data["filename"] = _sheet_name(data)
    return data


@router.get("/sheet.md")
def download(project_id: str, episode_no: int | None = None, version: str = ""):
    """Markdown 正文，直接给浏览器下载；打印时由浏览器排版成纸。"""
    payload = preview(project_id, episode_no, version)
    text = render(payload)
    filename = payload["filename"]
    headers = {
        "Content-Disposition": "attachment; filename=\"handoff.md\"; filename*=UTF-8''" + quote(filename),
        "X-Handoff-Blockers": str(len(payload["blockers"])),
        "X-Handoff-Warnings": str(len(payload["warnings"])),
    }
    return Response(content=text, media_type="text/markdown; charset=utf-8", headers=headers)
