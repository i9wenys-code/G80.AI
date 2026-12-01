"""图片资产总览：八类各有多少、哪一类缺图、下一步该补哪张。

这一块只做「盘点」，不生成、不改状态。数据全部来自真实表：
- 人物 / 场景 / 道具（以及服装造型 / 风格参考）来自 `visual_assets`；
- 图片覆盖来自 `asset_images`（只认真实登记过的图和审核结果）；
- 分镜 / 关键帧按最近一份分镜的镜头清单算，关键帧只认 `project_media_refs`
  里 kind=keyframe 且纳入交付的记录，以及图片档案里 shot_id 对得上的关键帧图；
- 04 步提取出来但还没建资产的候选只作提示，不算「缺图」（因为连资产都还没有）。

覆盖口径：
- 「有图」= 至少一张审核通过的图，或资产已锁定/已确认（锁定即人工确认）；
- 只有待审核 / 不通过的图，仍然算缺图，原因写「有图未审核」，不混成「有图」。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.main import connect

router = APIRouter(prefix="/api/v1/asset-overview", tags=["asset-overview"])

# 用户规范里的八类；服装造型 / 风格参考不在八类里，但资产库里确实有，单独附带不藏。
SPEC_TYPES = ("character", "scene", "prop", "storyboard", "keyframe", "continuity", "promo", "vfx")
EXTRA_TYPES = ("wardrobe", "style")
LABELS = {
    "character": "人物", "scene": "场景", "prop": "道具", "wardrobe": "服装造型",
    "style": "风格参考", "storyboard": "分镜", "keyframe": "关键帧",
    "continuity": "连续性", "promo": "宣传", "vfx": "特效",
}
# 这五类有独立资产行（visual_assets）；其余按镜头或项目挂图。
ASSET_TYPES = ("character", "scene", "prop", "wardrobe", "style")
# 资产算「有图」的状态：锁定 / 已确认都是人工确认过；草稿要先补图。
CONFIRMED_STATUSES = ("confirmed", "locked")


def _empty_bucket() -> dict[str, int]:
    return {"assets": 0, "with_image": 0, "images": 0, "pending": 0,
            "approved": 0, "rejected": 0, "locked": 0, "missing": 0}


def _project_row(con: Any, pid: str) -> dict[str, Any]:
    from app.project_access import ensure_active

    ensure_active(con, pid)
    row = con.execute("SELECT id,name FROM projects WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在。")
    return dict(row)


def _project_assets(con: Any, pid: str) -> list[Any]:
    """本项目的资产 + 被本项目引用的全局资产。没引用的全局资产不硬算进来。"""
    placeholders = ",".join("?" for _ in ASSET_TYPES)
    return con.execute(
        "SELECT id,asset_type,name,status,cover_url,scope,project_id FROM visual_assets"
        " WHERE asset_type IN (" + placeholders + ")"
        " AND (project_id=? OR (scope='global' AND id IN"
        "      (SELECT asset_id FROM visual_asset_refs WHERE project_id=?)))"
        " AND status<>'archived'"
        " ORDER BY asset_type, name",
        (*ASSET_TYPES, pid, pid),
    ).fetchall()


def is_shared(asset: Any, pid: str) -> bool:
    """全局资产、且不属于本项目：引用的图是共享的，补图要回原作品。"""
    return str(asset["scope"]) == "global" and str(asset["project_id"] or "") != pid


def _image_stats(con: Any, pid: str) -> dict[str, Any]:
    """按资产 / 镜头 / 类型聚合图片档案。

    除了本项目自己的图，也算上「被本项目引用的全局资产」名下的图——否则引用过来的
    全局资产在本作品里永远显示 0 张，总览会把它报成缺图，批量补图还会在本作品里重抽
    一份，等于把共享资产拆成两套。
    """
    rows = con.execute(
        "SELECT asset_id,asset_type,review_status,locked,is_current,shot_id"
        " FROM asset_images WHERE project_id=? OR asset_id IN"
        " (SELECT id FROM visual_assets WHERE project_id=?)"
        " OR asset_id IN (SELECT asset_id FROM visual_asset_refs WHERE project_id=?)",
        (pid, pid, pid),
    ).fetchall()
    by_asset: dict[str, dict[str, int]] = {}
    per_type = {t: _empty_bucket() for t in LABELS}
    shot_kinds: dict[str, set[str]] = {}
    for row in rows:
        aid = row["asset_id"] or ""
        if aid:
            slot = by_asset.setdefault(aid, {"total": 0, "pending": 0, "approved": 0, "locked": 0})
            slot["total"] += 1
            if row["review_status"] in ("pending", "approved", "rejected"):
                slot[row["review_status"]] += 1
            if row["locked"]:
                slot["locked"] += 1
        bucket = per_type.get(row["asset_type"])
        if bucket is None:
            bucket = per_type.setdefault(row["asset_type"], _empty_bucket())
        bucket["images"] += 1
        if row["review_status"] in ("pending", "approved", "rejected"):
            bucket[row["review_status"]] += 1
        if row["locked"]:
            bucket["locked"] += 1
        if row["shot_id"] and row["asset_type"] in ("storyboard", "keyframe"):
            shot_kinds.setdefault(row["shot_id"], set()).add(row["asset_type"])
    return {"by_asset": by_asset, "by_type": per_type, "shot_kinds": shot_kinds}


def _latest_board(con: Any, pid: str) -> dict[str, Any] | None:
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='storyboard_boards'"
    ).fetchone():
        return None
    row = con.execute(
        "SELECT id,title,payload,updated_at FROM storyboard_boards"
        " WHERE project_id=? ORDER BY updated_at DESC LIMIT 1", (pid,),
    ).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row["payload"] or "{}")
    except Exception:
        payload = {}
    shots: list[dict[str, Any]] = []
    for ep_index, episode in enumerate(payload.get("episodes") or []):
        for shot in episode.get("shots") or []:
            shots.append({
                "shot_id": str(shot.get("id") or ""),
                "shot_no": shot.get("shot_no"),
                "episode": str(episode.get("title") or f"第{ep_index + 1}集"),
                "scene": str(shot.get("scene") or ""),
                "description": str(shot.get("description") or "")[:40],
            })
    return {"id": row["id"], "title": row["title"], "updated_at": row["updated_at"], "shots": shots}


def _keyframe_shots(con: Any, pid: str) -> set[str]:
    """真正登记过关键帧的镜头：纳入交付的项目素材关联，或图片档案里的关键帧图。"""
    found: set[str] = set()
    if con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_media_refs'"
    ).fetchone():
        for row in con.execute(
            "SELECT DISTINCT shot_id FROM project_media_refs"
            " WHERE project_id=? AND kind='keyframe' AND included=1", (pid,),
        ):
            if row["shot_id"]:
                found.add(str(row["shot_id"]))
    return found


def _candidate_gaps(con: Any, pid: str) -> tuple[list[dict[str, Any]], str]:
    """04 步提取出来、但还没建资产的候选。只提示，不替用户建。"""
    try:
        from app.asset_extract import candidates

        data = candidates(con, pid)
    except HTTPException:
        raise
    except Exception as exc:  # 剧本解析失败不该让整个总览打不开
        return [], f"剧本候选读取失败：{exc}"
    items = []
    for item in data.get("items") or []:
        kind = str(item.get("kind") or "")
        if kind not in ("character", "scene", "prop") or item.get("existing"):
            continue
        items.append({
            "kind": "candidate",
            "asset_type": kind,
            "name": str(item.get("name") or ""),
            "detail": f"剧本提到 {item.get('mentions') or 0} 次"
                      + (f" · {item.get('source')}" if item.get("source") else ""),
            "episodes": item.get("episodes") or [],
        })
    return items[:80], ""


@router.get("")
def overview(project_id: str = Query(...)):
    with connect() as con:
        project = _project_row(con, project_id)
        assets = _project_assets(con, project_id)
        stats = _image_stats(con, project_id)
        board = _latest_board(con, project_id)
        keyframe_shots = _keyframe_shots(con, project_id)
        gaps, gap_note = _candidate_gaps(con, project_id)

    # 先铺图片统计（按类型），再叠资产行；两边分开算，缺一类别也不会把别人的数字带过来。
    by_type: dict[str, dict[str, int]] = {
        t: dict(stats["by_type"].get(t, _empty_bucket())) for t in LABELS
    }
    missing: list[dict[str, Any]] = []
    shared: list[dict[str, Any]] = []
    owner_ids = {str(a["project_id"]) for a in assets if is_shared(a, project_id)}
    owner_names: dict[str, str] = {}
    if owner_ids:
        with connect() as con:
            rows = con.execute(
                "SELECT id,name FROM projects WHERE id IN (" + ",".join("?" for _ in owner_ids) + ")",
                tuple(owner_ids),
            ).fetchall()
        owner_names = {str(r["id"]): str(r["name"]) for r in rows} if rows else {}
    for asset in assets:
        bucket = by_type.setdefault(asset["asset_type"], _empty_bucket())
        bucket["assets"] += 1
        slot = stats["by_asset"].get(asset["id"], {})
        images = slot.get("total", 0)
        approved = slot.get("approved", 0)
        confirmed = str(asset["status"]) in CONFIRMED_STATUSES
        borrowed = is_shared(asset, project_id)
        if borrowed:
            # 引用的全局资产单独列出来：图是共享的，补图得回原作品，不能在本项目重抽一份。
            owner_id = str(asset["project_id"] or "")
            shared.append({
                "asset_id": asset["id"], "asset_type": asset["asset_type"], "name": asset["name"],
                "status": str(asset["status"]), "images": images, "approved": approved,
                "pending": slot.get("pending", 0),
                "owner_project_id": owner_id,
                "owner_project_name": owner_names.get(owner_id, "未知作品" if owner_id else "全局资产库"),
            })
        if approved or confirmed:
            bucket["with_image"] += 1
        else:
            bucket["missing"] += 1
            entry = {
                "kind": "asset",
                "asset_type": asset["asset_type"],
                "asset_id": asset["id"],
                "name": asset["name"],
                "reason": "有图未审核" if images else "还没有图",
                "detail": (f"已登记 {images} 张，审核通过 0 张" if images else "资产已建，图片档案为空"),
            }
            if borrowed:
                owner_id = str(asset["project_id"] or "")
                owner = owner_names.get(owner_id, "未知作品" if owner_id else "全局资产库")
                entry["shared"] = True
                entry["detail"] = f"共享自{owner}：" + (
                    f"已登记 {images} 张但都未审核" if images else "那边还没有可用图")
            missing.append(entry)

    # 镜头维度：分镜图 / 关键帧各自算覆盖率，缺哪个说哪个。
    shots = (board or {}).get("shots") or []
    with_story = {sid for sid, kinds in stats["shot_kinds"].items() if "storyboard" in kinds}
    with_key = keyframe_shots | {sid for sid, kinds in stats["shot_kinds"].items() if "keyframe" in kinds}
    if shots:
        by_type["storyboard"]["assets"] = len(shots)
        by_type["storyboard"]["with_image"] = len(with_story & {s["shot_id"] for s in shots})
        by_type["storyboard"]["missing"] = len(shots) - by_type["storyboard"]["with_image"]
        by_type["keyframe"]["assets"] = len(shots)
        by_type["keyframe"]["with_image"] = len(with_key & {s["shot_id"] for s in shots})
        by_type["keyframe"]["missing"] = len(shots) - by_type["keyframe"]["with_image"]
        for shot in shots:
            if shot["shot_id"] and shot["shot_id"] not in with_key:
                missing.append({
                    "kind": "shot",
                    "asset_type": "keyframe",
                    "shot_id": shot["shot_id"],
                    "name": f"{shot['episode']} · 第 {shot['shot_no']} 镜",
                    "reason": "镜头缺关键帧",
                    "detail": (shot["scene"] + " · " if shot["scene"] else "") + shot["description"],
                })
    missing.extend(gaps)

    totals = _empty_bucket()
    for bucket in by_type.values():
        for key in totals:
            totals[key] += bucket.get(key, 0)

    notes: list[str] = []
    if gap_note:
        notes.append(gap_note)
    if not assets:
        notes.append("本项目还没有人物 / 场景 / 道具资产：先在「角色 / 场景 / 道具」里建，或在第 04 步提取候选后一键建立。")
    if not board:
        notes.append("还没有分镜：分镜图和关键帧的覆盖率要等分镜保存后才能计算。")
    if board and not shots:
        notes.append("最近一份分镜里没有镜头：保存镜头清单后这里才会统计。")
    if shared:
        notes.append("被本作品引用的全局资产按共享算：图只统计一次，缺图要去原作品补，"
                     "批量补图会跳过它们，避免同一个角色出现两套定妆图。")
    notes.append("「有图」只认审核通过的图，或已确认 / 已锁定的资产；待审核的图仍然会出现在缺图清单里。")
    notes.append("宣传 / 特效 / 连续性目前没有独立资产行，只统计已登记的图片；没有来源就不虚报缺图。")

    return {
        "project": project,
        "types": [{"type": t, "label": LABELS[t], **by_type.get(t, _empty_bucket())}
                  for t in SPEC_TYPES],
        "extra_types": [{"type": t, "label": LABELS[t], **by_type.get(t, _empty_bucket())}
                        for t in EXTRA_TYPES],
        "totals": totals,
        "shots": {
            "board": {k: (board or {}).get(k) for k in ("id", "title", "updated_at")} if board else None,
            "total": len(shots),
            "with_storyboard": len(with_story & {s["shot_id"] for s in shots}) if shots else 0,
            "with_keyframe": len(with_key & {s["shot_id"] for s in shots}) if shots else 0,
        },
        "missing": missing,
        "shared": shared,
        "notes": notes,
    }
