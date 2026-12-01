"""图片档案：每一张图一条可关联、可复用、可版本管理的记录。

和 `visual_assets` 的区别：那里一行是「一个资产」（角色 / 场景 / 道具），这里一行是
「一张具体的图」。资产说的是温以宁是谁；图片档案说的是这一版定妆图是哪次生成、用的什么
模型和提示词、参考了哪些图、审核到哪一步、是不是正式图。

为什么单独建表而不是把字段塞进 attributes：一张资产会有很多张图（正面 / 45° / 侧面 /
重试），状态和锁定必须落到单张图上；否则「这一版审核通过、那一版还在候选」就表达不出来。

约束：
- 审核通过才能锁定为正式资产；锁定后拒绝内容性修改（只允许解锁）。
- 同一资产同一角度只有一个「当前」图，新图设为当前时旧图自动取消。
- 不自动判定审核通过：生成出来的图一律是 pending，人工点过才算。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.data_paths import DB_PATH
from app.main import now

router = APIRouter(prefix="/api/v1/asset-images", tags=["asset-images"])

# 图片可能属于哪些资产类型。前五类与 visual_assets 对齐；分镜 / 关键帧 / 连续性 /
# 宣传 / 特效暂时没有独立资产行，图片档案先认它们，按镜头或项目挂（asset_id 留空）。
IMAGE_TYPES = (
    "character", "scene", "prop", "wardrobe", "style",
    "storyboard", "keyframe", "continuity", "promo", "vfx",
)
TYPE_LABELS = {
    "character": "人物", "scene": "场景", "prop": "道具", "wardrobe": "服装造型",
    "style": "风格参考", "storyboard": "分镜", "keyframe": "关键帧",
    "continuity": "连续性", "promo": "宣传", "vfx": "特效",
}
REVIEW_STATUSES = ("pending", "approved", "rejected")
SOURCES = ("generate", "upload", "adopt", "import")


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def _new_id() -> str:
    return "img-" + uuid.uuid4().hex[:12]


def init_tables() -> None:
    with _connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS asset_images(
              id TEXT PRIMARY KEY,
              asset_id TEXT DEFAULT '',
              project_id TEXT DEFAULT '',
              asset_type TEXT NOT NULL,
              subject_name TEXT DEFAULT '',
              episode TEXT DEFAULT '',
              scene_name TEXT DEFAULT '',
              shot_id TEXT DEFAULT '',
              shot_code TEXT DEFAULT '',
              media_id TEXT DEFAULT '',
              url TEXT NOT NULL,
              filename TEXT DEFAULT '',
              role TEXT DEFAULT '',
              source TEXT NOT NULL DEFAULT 'upload',
              model_id TEXT DEFAULT '',
              model_label TEXT DEFAULT '',
              prompt TEXT DEFAULT '',
              negative TEXT DEFAULT '',
              ref_images TEXT NOT NULL DEFAULT '[]',
              version_no INTEGER NOT NULL DEFAULT 1,
              review_status TEXT NOT NULL DEFAULT 'pending',
              locked INTEGER NOT NULL DEFAULT 0,
              is_current INTEGER NOT NULL DEFAULT 0,
              note TEXT DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_asset_images_asset ON asset_images(asset_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_asset_images_project
              ON asset_images(project_id, asset_type, review_status);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_images_media
              ON asset_images(media_id) WHERE media_id<>'';
            """
        )
    backfill_portrait_jobs()
    backfill_asset_refs()


# ---------------------------------------------------------------- 序列化


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        item["ref_images"] = json.loads(item.get("ref_images") or "[]")
    except Exception:
        item["ref_images"] = []
    item["locked"] = bool(item.get("locked"))
    item["is_current"] = bool(item.get("is_current"))
    return item


def _fetch(con: sqlite3.Connection, image_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM asset_images WHERE id=?", (image_id,)).fetchone()
    if not row:
        raise HTTPException(404, "图片档案不存在：" + image_id)
    return row


def _next_version(con: sqlite3.Connection, asset_id: str, role: str) -> int:
    if not asset_id:
        return 1
    row = con.execute(
        "SELECT MAX(version_no) AS v FROM asset_images WHERE asset_id=? AND role=?",
        (asset_id, role),
    ).fetchone()
    return int(row["v"] or 0) + 1


def _clear_current(con: sqlite3.Connection, asset_id: str, keep_id: str) -> None:
    """一个资产只留一张当前图。

    当前图就是「资产现在用的那一张」——封面。参考图组由 assets.attributes.ref_images
    自己维护，不参与当前图判定，否则换个角度当封面会出现两张都叫当前。
    """
    if not asset_id:
        return
    con.execute(
        "UPDATE asset_images SET is_current=0, updated_at=? "
        "WHERE asset_id=? AND id<>? AND is_current=1",
        (now(), asset_id, keep_id),
    )


def _point_asset_at(con: sqlite3.Connection, row: sqlite3.Row, note: str) -> dict[str, Any] | None:
    """当前图换了：把资产封面和同角度参考图一起指过去，并且只在这一笔成功时才提交。

    资产卡封面从的是 `visual_assets.cover_url`，生成注入从的是 `attributes.ref_images`；
    只改档案里的 is_current 等于让界面和出片各说各话。没有挂资产的图（分镜 / 关键帧）
    跳过——它们本来就不代表任何资产。
    """
    asset_id = str(row["asset_id"] or "")
    if not asset_id:
        return None
    from app import visual_assets  # 懒导入：两边都在 main 里挂载，顶层互相 import 会绕回来
    return visual_assets.point_current_image(
        asset_id, str(row["url"]), str(row["role"] or "front"), note, con=con,
    )


# ---------------------------------------------------------------- 写入


def record_image(
    *,
    url: str,
    asset_type: str,
    asset_id: str = "",
    project_id: str = "",
    subject_name: str = "",
    episode: str = "",
    scene_name: str = "",
    shot_id: str = "",
    shot_code: str = "",
    media_id: str = "",
    filename: str = "",
    role: str = "",
    source: str = "upload",
    model_id: str = "",
    model_label: str = "",
    prompt: str = "",
    negative: str = "",
    ref_images: list[dict[str, Any]] | None = None,
    review_status: str = "pending",
    locked: bool = False,
    is_current: bool = False,
    note: str = "",
    image_id: str = "",
) -> dict[str, Any]:
    """登记一张图。调用方负责保证媒体文件已真实存在。"""
    if not url:
        raise HTTPException(400, "图片地址为空，不能登记档案")
    if asset_type not in IMAGE_TYPES:
        raise HTTPException(400, "资产类型不合法：" + asset_type)
    if review_status not in REVIEW_STATUSES:
        raise HTTPException(400, "审核状态不合法：" + review_status)
    if source not in SOURCES:
        raise HTTPException(400, "图片来源不合法：" + source)
    ts = now()
    with _connect() as con:
        image_id = image_id or _new_id()
        version_no = _next_version(con, asset_id, role)
        con.execute(
            "INSERT INTO asset_images(id,asset_id,project_id,asset_type,subject_name,episode,"
            "scene_name,shot_id,shot_code,media_id,url,filename,role,source,model_id,model_label,"
            "prompt,negative,ref_images,version_no,review_status,locked,is_current,note,"
            "created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (image_id, asset_id, project_id, asset_type, subject_name, episode, scene_name,
             shot_id, shot_code, media_id, url, filename, role, source, model_id, model_label,
             prompt, negative, json.dumps(ref_images or [], ensure_ascii=False), version_no,
             review_status, int(locked), int(is_current), note, ts, ts),
        )
        if is_current:
            _clear_current(con, asset_id, image_id)
        row = con.execute("SELECT * FROM asset_images WHERE id=?", (image_id,)).fetchone()
    return _row_dict(row)


def mark_current(media_id: str, role: str | None = None) -> dict[str, Any] | None:
    """生成后「应用到资产」时调用：把对应记录标成当前图。

    以 media_id 定位，找不到就返回 None —— 历史数据里可能有没登记的图，
    这种情况下宁可静默跳过，也不该在采用图片的主流程上抛错。
    """
    if not media_id:
        return None
    with _connect() as con:
        row = con.execute("SELECT * FROM asset_images WHERE media_id=?", (media_id,)).fetchone()
        if not row:
            return None
        role = role or row["role"]
        con.execute(
            "UPDATE asset_images SET is_current=1, updated_at=?, role=? WHERE id=?",
            (now(), role, row["id"]),
        )
        _clear_current(con, row["asset_id"], row["id"])
        row = con.execute("SELECT * FROM asset_images WHERE id=?", (row["id"],)).fetchone()
        # 生成后应用为封面：资产封面和参考图组在同一笔里指过去。
        # 如果 update_asset 已经改到位，point_current_image 会认出「没变化」而不写多余版本。
        _point_asset_at(con, row, "生成后应用为当前图")
    return _row_dict(row)


# ---------------------------------------------------------------- 历史回填


def backfill_portrait_jobs() -> int:
    """把已有的生成记录补成图片档案。

    只补成功且有产物的记录；id 由 job id 推导（ai-<job>），重复执行不会产生重复行。
    审核状态沿用资产状态：资产已确认/锁定的，视为这些图已经被人工确认过；
    其余一律 pending —— 不替用户把没点过的图说成已审核。
    """
    inserted = 0
    with _connect() as con:
        # 导入顺序可能先到这边：生成记录表还不存在时什么都不做，等下次启动再回填。
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_portrait_jobs'"
        ).fetchone():
            return 0
        jobs = con.execute(
            "SELECT * FROM asset_portrait_jobs WHERE status='succeeded' AND url<>'' "
            "AND media_id IS NOT NULL AND media_id<>''"
        ).fetchall()
        if not jobs:
            return 0
        assets = {
            row["id"]: row for row in con.execute("SELECT * FROM visual_assets")
        } if con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visual_assets'"
        ).fetchone() else {}
        for job in jobs:
            image_id = "ai-" + job["id"]
            if con.execute("SELECT 1 FROM asset_images WHERE id=?", (image_id,)).fetchone():
                continue
            asset = assets.get(job["asset_id"])
            if asset is None:
                continue
            status = str(asset["status"])
            review = "approved" if status in ("confirmed", "locked") else "pending"
            is_current = 1 if job["applied"] != "none" else 0
            role = job["angle"] or ""
            con.execute(
                "INSERT INTO asset_images(id,asset_id,project_id,asset_type,subject_name,episode,"
                "scene_name,shot_id,shot_code,media_id,url,filename,role,source,model_id,model_label,"
                "prompt,negative,ref_images,version_no,review_status,locked,is_current,note,"
                "created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (image_id, job["asset_id"], job["project_id"] or "", asset["asset_type"],
                 asset["name"], "", "", "", "", job["media_id"], job["url"], "", role,
                 "generate", job["model_id"], job["model_label"], job["prompt"], job["negative"],
                 "[]", 1, review, 0, is_current, "由历史生成记录回填", job["created_at"], job["created_at"]),
            )
            if is_current:
                _clear_current(con, job["asset_id"], image_id)
            inserted += 1
    return inserted


def _record_missing_for_asset(con: sqlite3.Connection, asset: sqlite3.Row) -> int:
    """把这一条资产上出现、但还没建档的图补录进来。返回新增条数。

    手动上传的图没有生成参数，model / prompt 留空并在备注里写明来源；审核状态按资产
    当前状态推导——资产已确认/锁定的图视为人工确认过，其余一律 pending。
    """
    try:
        attrs = json.loads(asset["attributes"] or "{}")
    except Exception:
        attrs = {}
    status = str(asset["status"])
    review = "approved" if status in ("confirmed", "locked") else "pending"
    locked = 1 if status == "locked" else 0
    entries: list[tuple[str, str, str]] = []
    cover = str(asset["cover_url"] or "")
    refs = attrs.get("ref_images")
    if isinstance(refs, list):
        for item in refs:
            if isinstance(item, dict) and item.get("url"):
                entries.append((str(item["url"]), str(item.get("angle") or ""),
                                str(item.get("note") or "")))
    if cover and not any(u == cover for u, _, _ in entries):
        entries.append((cover, "front", "资产封面"))
    if not entries:
        return 0
    # 当前图：封面优先；没有封面时参考图组里的正面。
    current_url = cover or next((u for u, a, _ in entries if a == "front"), "")
    inserted = 0
    for url, angle, note in entries:
        filename = url.rsplit("/", 1)[-1]
        if con.execute(
            "SELECT 1 FROM asset_images WHERE asset_id=? AND url=?", (asset["id"], url)
        ).fetchone():
            continue
        media = con.execute("SELECT id FROM media_assets WHERE stored_name=?", (filename,)).fetchone()
        media_id = media["id"] if media else ""
        if media_id and con.execute(
            "SELECT 1 FROM asset_images WHERE media_id=?", (media_id,)
        ).fetchone():
            continue
        ts = now()
        image_id = _new_id()
        con.execute(
            "INSERT INTO asset_images(id,asset_id,project_id,asset_type,subject_name,episode,"
            "scene_name,shot_id,shot_code,media_id,url,filename,role,source,model_id,"
            "model_label,prompt,negative,ref_images,version_no,review_status,locked,"
            "is_current,note,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (image_id, asset["id"], asset["project_id"] or "", asset["asset_type"],
             asset["name"], "", "", "", "", media_id, url, filename, angle or "front",
             "upload", "", "", "", "", "[]", 1, review, locked,
             1 if url == current_url else 0,
             ("来源：" + note).strip("："), ts, ts),
        )
        inserted += 1
    return inserted


def sync_from_asset(asset_id: str) -> int:
    """资产封面 / 参考图变动后调用：把新出现的图补成档案。

    走懒导入在 visual_assets 里触发，所以这里独立成函数，不依赖导入顺序。
    """
    if not asset_id:
        return 0
    with _connect() as con:
        asset = con.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
        if not asset or str(asset["asset_type"]) == "audio":
            return 0
        return _record_missing_for_asset(con, asset)


def sync_asset_lock(asset_id: str, locked: bool) -> int:
    """资产锁定 / 解锁时，把它的「当前图」一起锁 / 解。

    锁定资产是人工确认动作，等于确认过当前这几张图；只动当前图，历史候选保持原状，
    免得把一轮被淘汰的草稿也标成正式资产。
    """
    if not asset_id:
        return 0
    with _connect() as con:
        if locked:
            cur = con.execute(
                "UPDATE asset_images SET locked=1, review_status='approved', updated_at=? "
                "WHERE asset_id=? AND is_current=1", (now(), asset_id))
        else:
            cur = con.execute(
                "UPDATE asset_images SET locked=0, updated_at=? WHERE asset_id=? AND locked=1",
                (now(), asset_id))
        return cur.rowcount or 0


def backfill_asset_refs() -> int:
    """启动时全量补一次：老库里的封面 / 参考图在图片档案表建好前就存在。"""
    inserted = 0
    with _connect() as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visual_assets'"
        ).fetchone():
            return 0
        assets = con.execute(
            "SELECT * FROM visual_assets WHERE asset_type<>'audio' AND status<>'archived'"
        ).fetchall()
        for asset in assets:
            inserted += _record_missing_for_asset(con, asset)
    return inserted


# ---------------------------------------------------------------- 查询


@router.get("")
def list_images(
    project_id: str | None = Query(default=None),
    asset_id: str | None = Query(default=None),
    asset_type: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    locked: bool | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=200, ge=1, le=1000),
):
    where: list[str] = []
    params: list[Any] = []
    if project_id:
        where.append("project_id=?")
        params.append(project_id)
    if asset_id:
        where.append("asset_id=?")
        params.append(asset_id)
    if asset_type:
        if asset_type not in IMAGE_TYPES:
            raise HTTPException(400, "资产类型不合法：" + asset_type)
        where.append("asset_type=?")
        params.append(asset_type)
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise HTTPException(400, "审核状态不合法：" + review_status)
        where.append("review_status=?")
        params.append(review_status)
    if locked is not None:
        where.append("locked=?")
        params.append(int(locked))
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(subject_name LIKE ? OR prompt LIKE ? OR scene_name LIKE ? OR note LIKE ?)")
        params.extend([like, like, like, like])
    sql = "SELECT * FROM asset_images"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY is_current DESC, created_at DESC LIMIT ?"
    params.append(limit)
    with _connect() as con:
        rows = con.execute(sql, params).fetchall()
    return {"items": [_row_dict(r) for r in rows]}


@router.get("/summary")
def summary(project_id: str | None = Query(default=None)):
    """按类型统计档案覆盖情况。数字全部来自真实表，没有数据就是 0。"""
    where = " WHERE project_id=?" if project_id else ""
    params = [project_id] if project_id else []
    with _connect() as con:
        rows = con.execute(
            "SELECT asset_type, review_status, locked, COUNT(*) AS n FROM asset_images"
            + where + " GROUP BY asset_type, review_status, locked",
            params,
        ).fetchall()
        total = con.execute("SELECT COUNT(*) AS n FROM asset_images" + where, params).fetchone()["n"]
    by_type: dict[str, dict[str, int]] = {
        t: {"total": 0, "pending": 0, "approved": 0, "rejected": 0, "locked": 0}
        for t in IMAGE_TYPES
    }
    for row in rows:
        bucket = by_type.setdefault(
            row["asset_type"], {"total": 0, "pending": 0, "approved": 0, "rejected": 0, "locked": 0})
        bucket["total"] += row["n"]
        status = row["review_status"]
        if status in ("pending", "approved", "rejected"):
            bucket[status] += row["n"]
        if row["locked"]:
            bucket["locked"] += row["n"]
    return {"total": total, "by_type": by_type}


@router.get("/{image_id}")
def get_image(image_id: str):
    with _connect() as con:
        return {"image": _row_dict(_fetch(con, image_id))}


# ---------------------------------------------------------------- 修改


class ImageCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    asset_type: str
    asset_id: str = Field(default="", max_length=80)
    project_id: str = Field(default="", max_length=80)
    subject_name: str = Field(default="", max_length=160)
    episode: str = Field(default="", max_length=40)
    scene_name: str = Field(default="", max_length=160)
    shot_id: str = Field(default="", max_length=80)
    shot_code: str = Field(default="", max_length=80)
    media_id: str = Field(default="", max_length=80)
    filename: str = Field(default="", max_length=300)
    role: str = Field(default="", max_length=40)
    source: str = "adopt"
    model_id: str = Field(default="", max_length=200)
    model_label: str = Field(default="", max_length=200)
    prompt: str = Field(default="", max_length=8000)
    negative: str = Field(default="", max_length=8000)
    ref_images: list[dict[str, Any]] = Field(default_factory=list)
    note: str = Field(default="", max_length=2000)


@router.post("")
def create_image(body: ImageCreate):
    """登记一张已有图片（从项目素材采用、从分镜借图、手动补图）。"""
    with _connect() as con:
        if body.asset_id:
            asset = con.execute(
                "SELECT * FROM visual_assets WHERE id=?", (body.asset_id,)
            ).fetchone() if con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visual_assets'"
            ).fetchone() else None
            if not asset:
                raise HTTPException(404, "资产不存在：" + body.asset_id)
        if body.media_id and con.execute(
            "SELECT 1 FROM asset_images WHERE media_id=?", (body.media_id,)
        ).fetchone():
            raise HTTPException(409, "这张素材已经登记过档案，请不要重复建。")
    image = record_image(
        url=body.url, asset_type=body.asset_type, asset_id=body.asset_id,
        project_id=body.project_id or (asset["project_id"] or "" if body.asset_id else ""),
        subject_name=body.subject_name, episode=body.episode, scene_name=body.scene_name,
        shot_id=body.shot_id, shot_code=body.shot_code, media_id=body.media_id,
        filename=body.filename, role=body.role, source=body.source,
        model_id=body.model_id, model_label=body.model_label, prompt=body.prompt,
        negative=body.negative, ref_images=body.ref_images, note=body.note,
    )
    return {"image": image}


class ImageUpdate(BaseModel):
    review_status: str | None = None
    locked: bool | None = None
    note: str | None = Field(default=None, max_length=2000)
    episode: str | None = Field(default=None, max_length=40)
    scene_name: str | None = Field(default=None, max_length=160)
    shot_id: str | None = Field(default=None, max_length=80)
    shot_code: str | None = Field(default=None, max_length=80)
    is_current: bool | None = None


@router.patch("/{image_id}")
def update_image(image_id: str, body: ImageUpdate):
    """改审核状态、锁定、关联位置或备注。锁定后只允许解锁，其它字段一律拒绝。"""
    with _connect() as con:
        row = _fetch(con, image_id)
        locked = bool(row["locked"])
        changes: dict[str, Any] = {}
        for key in ("review_status", "note", "episode", "scene_name", "shot_id", "shot_code"):
            value = getattr(body, key)
            if value is not None:
                changes[key] = value
        if body.review_status is not None and body.review_status not in REVIEW_STATUSES:
            raise HTTPException(400, "审核状态不合法：" + body.review_status)
        if locked:
            # 锁定 = 正式资产。只允许解锁，别的改动一律说明原因。
            if body.locked is False and not changes:
                con.execute(
                    "UPDATE asset_images SET locked=0, updated_at=? WHERE id=?", (now(), image_id)
                )
                row = _fetch(con, image_id)
                return {"image": _row_dict(row)}
            if changes or body.is_current is not None:
                raise HTTPException(409, "图片已锁定为正式资产，不能直接修改。请先解锁。")
        if body.locked is True:
            # 先审核、再锁定：没经过人工确认的图不应该变成正式资产。
            target_status = changes.get("review_status", row["review_status"])
            if target_status != "approved":
                raise HTTPException(409, "只有审核通过的图片才能锁定为正式资产。请先审核通过。")
            changes["locked"] = 1
        elif body.locked is False:
            changes["locked"] = 0
        if body.is_current is True:
            if changes.get("review_status", row["review_status"]) != "approved" and not locked:
                raise HTTPException(409, "只有审核通过的图片才能设为当前正式图。")
            changes["is_current"] = 1
        elif body.is_current is False:
            changes["is_current"] = 0
        if not changes:
            return {"image": _row_dict(row)}
        sets = ", ".join(f"{k}=?" for k in changes)
        con.execute(
            f"UPDATE asset_images SET {sets}, updated_at=? WHERE id=?",
            [*changes.values(), now(), image_id],
        )
        if changes.get("is_current") == 1:
            _clear_current(con, row["asset_id"], image_id)
            # 档案里的当前图就是资产封面：封面和同角度参考图必须跟着走，
            # 否则界面显示这张、出片还在喂上一张。
            _point_asset_at(con, _fetch(con, image_id), "图片档案：设为当前图")
        row = _fetch(con, image_id)
    return {"image": _row_dict(row)}


@router.post("/{image_id}/rollback")
def rollback_to_image(image_id: str):
    """把这张已通过的图回滚为资产的当前图（封面）。

    和 PATCH is_current 的区别只有一个：允许从「当前图已锁定」的状态回滚。
    正式图锁着的时候，普通修改一律 409；但「回到上一版」是审核过的正当动作，
    不该逼人先解锁再锁回去。回滚只动「谁是当前图」，旧图保持锁定、保持可追溯，
    不删不改内容。
    """
    with _connect() as con:
        row = _fetch(con, image_id)
        if not row["asset_id"]:
            raise HTTPException(409, "这张图没有挂在资产上，谈不上回滚。请直接在项目素材里查看。")
        if row["review_status"] != "approved":
            raise HTTPException(409, "只有审核通过的图才能设为当前图。")
        if row["is_current"]:
            return {"image": _row_dict(row), "changed": False}
        con.execute(
            "UPDATE asset_images SET is_current=1, updated_at=? WHERE id=?", (now(), image_id))
        _clear_current(con, row["asset_id"], image_id)
        row = _fetch(con, image_id)
        # 回滚只改「谁是当前图」，但要改到位：资产封面 + 同角度参考图一起指过去，
        # 并记一个版本，免得钉在旧版本上的镜头绑定悄悄换了图。
        _point_asset_at(con, row, f"回滚当前图：v{int(row['version_no'])}")
    return {"image": _row_dict(row), "changed": True}


@router.delete("/{image_id}")
def delete_image(image_id: str):
    """锁定为正式资产的图片不允许删除；其余只删档案，不动媒体文件。"""
    with _connect() as con:
        row = _fetch(con, image_id)
        if row["locked"]:
            raise HTTPException(409, "正式资产图片已锁定，不能删除。请先解锁。")
        con.execute("DELETE FROM asset_images WHERE id=?", (image_id,))
    return {"status": "ok", "deleted": image_id}


init_tables()
