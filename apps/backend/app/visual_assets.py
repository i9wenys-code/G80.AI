"""视觉资产库：全局/项目两级资产 + 不可覆盖版本 + 项目引用 + 镜头绑定记录。

设计原则（对齐《UI 优化与视觉资产库建设建议》第四~八章）：
- 一套统一资产底座，类型差异放在 attributes JSON 里，不为角色/场景/道具各建一套文件系统。
- scope=global 的资产可跨项目复用；scope=project 的资产只属于某个项目。
- 内容修改必须落一个新版本；已锁定（status=locked）的资产拒绝静默覆盖。
- 收藏图片不等于制作资产：删除采用归档（archived），被镜头绑定的资产不允许物理删除。
- 不做任何虚假统计：counts / usage 全部来自真实表。
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.data_paths import DATA_ROOT, DB_PATH

router = APIRouter(prefix="/api/v1/visual-assets", tags=["visual-assets"])

# audio（音色 / 配乐 / 音效）是流程第 04 步之后新增的一类：它和画面资产共用同一套底座
# （编号、版本、锁定、引用），但不产生参考图，也不参与镜头参考图注入。
ASSET_TYPES = ("character", "scene", "prop", "wardrobe", "style", "audio")
SCOPES = ("global", "project")
STATUSES = ("draft", "confirmed", "locked", "archived")
# 参考图优先级：角色最影响连续性，其次场景，再道具/服装；风格最后兜底。
# audio 故意不在这个元组里：解析参考图时它排到最后，且没有封面就自然不进工作流。
REFERENCE_PRIORITY = ("character", "scene", "prop", "wardrobe", "style", "audio")

# 同一资产的多张参考图按角度排序：正面最稳定，45° 带体积，侧面补轮廓；
# 背面/细节只在没有更好的图时才轮到，前面三张已经是能进工作流的全部。
ANGLE_ORDER = ("front", "three_quarter", "side", "back", "detail")
ANGLE_LABELS = {
    "front": "正面", "three_quarter": "45°", "side": "侧面",
    "back": "背面", "detail": "细节",
}
# 用户会用各种写法（中文、英文、带度数符号），统一归到上面五个键。
_ANGLE_ALIASES = {
    "正面": "front", "正脸": "front", "front": "front", "frontal": "front", "face": "front",
    "45": "three_quarter", "45°": "three_quarter", "45度": "three_quarter",
    "四分之三": "three_quarter", "3/4": "three_quarter", "three_quarter": "three_quarter",
    "threequarter": "three_quarter", "3quarter": "three_quarter", "quarter": "three_quarter",
    "侧面": "side", "侧脸": "side", "side": "side", "profile": "side",
    "背面": "back", "背身": "back", "back": "back", "rear": "back",
    "细节": "detail", "局部": "detail", "detail": "detail", "closeup": "detail",
}
# 绑定解析最多带 3 张：再多工作流也吃不下，反而挤掉正文提示词的位置。
MAX_REFERENCE_IMAGES = 3


def normalize_angle(value: Any) -> str:
    """把任意角度写法归成五个标准键；认不出就退回 front（不丢图，放在最前面兜底）。"""
    text = str(value or "").strip().lower().replace(" ", "")
    if not text:
        return "front"
    if text in _ANGLE_ALIASES:
        return _ANGLE_ALIASES[text]
    # “45°俯拍”“正面特写”这类带修饰的写法：包含关键词就算命中
    for alias, key in sorted(_ANGLE_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias and alias in text:
            return key
    return "front"


def normalize_ref_images(raw: Any) -> list[dict[str, Any]]:
    """把 attributes.ref_images 规整成 [{url, angle, angle_label, note}]。

    脏数据（不是列表、元素不是对象、没有 url）直接跳过，不猜也不报错——
    参考图是辅助素材，一条坏记录不该让整个资产读不出来。
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, str):
            entry = {"url": entry}
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip()
        if not url:
            continue
        angle = normalize_angle(entry.get("angle"))
        out.append({
            "url": url,
            "angle": angle,
            "angle_label": ANGLE_LABELS[angle],
            "note": str(entry.get("note") or ""),
        })
    # 稳定排序：同角度保持用户上传顺序，不因为排序把主图换掉。
    out.sort(key=lambda x: ANGLE_ORDER.index(x["angle"]))
    return out


def _archive_reference_images(asset_id: str) -> list[dict[str, Any]]:
    """从图片档案里取「能用的图」拼参考组：每个角度一张，按 正面 > 45° > 侧面 排序。

    只认审核通过或已锁定的图；每个角度取「当前图优先、版本最新」的那张。
    这是参考组的最后一道兜底（前两道是快照与 attributes），专门覆盖
    「图是直接从图片档案上传的、没写进 attributes」这种情况。
    """
    try:
        with connect() as con:
            rows = con.execute(
                "SELECT url, role, version_no, is_current FROM asset_images "
                "WHERE asset_id=? AND url<>'' AND (review_status='approved' OR locked=1) "
                "ORDER BY is_current DESC, version_no DESC",
                (asset_id,),
            ).fetchall()
    except sqlite3.OperationalError:
        return []  # 老库还没建档案表：当作没有档案
    picked: dict[str, dict[str, Any]] = {}
    for row in rows:
        angle = normalize_angle(row["role"])
        # 排序已经保证「当前图」和最新版本在前，每个角度只取第一张。
        if angle not in picked:
            picked[angle] = {
                "url": str(row["url"]), "angle": angle,
                "angle_label": ANGLE_LABELS[angle], "note": "图片档案",
            }
    return [picked[angle] for angle in ANGLE_ORDER if angle in picked]


def reference_images(snapshot: dict[str, Any] | None, asset: sqlite3.Row | None = None) -> list[dict[str, Any]]:
    """按版本快照取参考图组；快照里没有就退回资产当前内容，最后才看图片档案。

    优先级与「封面」一致：绑定承诺的是当时那一版，资产后来补的图不能偷偷混进来。
    档案排在最后：`attributes.ref_images` 是用户手填的组，档案是「这个资产通过审核的图」；
    只在两处都没有时用档案兜底（比如图是直接从图片档案上传的），免得凭空多出参考图。
    """
    source = (snapshot or {}).get("attributes")
    images = normalize_ref_images(source.get("ref_images") if isinstance(source, dict) else None)
    if not images and asset is not None:
        try:
            current = json.loads(asset["attributes"] or "{}")
        except (ValueError, KeyError, TypeError):
            current = {}
        images = normalize_ref_images(current.get("ref_images") if isinstance(current, dict) else None)
    if not images and asset is not None:
        try:
            asset_id = str(asset["id"] or "")
        except (KeyError, IndexError, TypeError):
            asset_id = ""
        if asset_id:
            images = _archive_reference_images(asset_id)
    # 封面单独上传过的资产：参考图组里没有正面图时，把封面当正面排在最前。
    # 组里已经标了正面就以用户标注为准，不拿封面去顶替。
    cover = str((snapshot or {}).get("cover_url") or (asset["cover_url"] if asset is not None else "") or "").strip()
    if cover and not any(x["angle"] == "front" or x["url"] == cover for x in images):
        images.insert(0, {"url": cover, "angle": "front", "angle_label": ANGLE_LABELS["front"], "note": "主参考图"})
    return images
# ---------------------------------------------------------------- 一致性策略 / 禁用提示
#
# 一张定妆图解决"脸像不像"，解决不了"这一版别画成另一个人"：
# - consistency 决定这一笔要不要把资产的外观描述压进正向提示词（lock=强制文字锁定）。
# - avoid 是这张卡自己不能出现的东西（"不戴眼镜""不要换发型"），和图级全局负面词拼在一起。
# 两者都只做"把用户写的话送进工作流"，不替用户判断画面对不对。
CONSISTENCY_MODES = ("lock", "auto", "off")
CONSISTENCY_LABELS = {"lock": "强制一致（文字锁定 + 参考图）", "auto": "跟随参考图", "off": "不干预"}
_CONSISTENCY_ALIASES = {
    "lock": "lock", "strict": "lock", "强一致": "lock", "强制": "lock", "锁定": "lock",
    "auto": "auto", "自动": "auto", "跟随": "auto", "balanced": "auto", "": "auto",
    "off": "off", "none": "off", "关闭": "off", "不干预": "off", "不锁定": "off",
}
_PROMPT_LOCK_LIMIT = 2      # 最多锁两个资产（角色 + 场景），全塞进去会淹没镜头描述
_PROMPT_LOCK_CHARS = 120    # 单个资产描述截断长度


def normalize_consistency(value: Any) -> str:
    """一致性策略归一。认不出的一律按 auto：宁可少锁，不要拿错策略改名。"""
    if isinstance(value, bool):
        return "lock" if value else "off"
    return _CONSISTENCY_ALIASES.get(str(value or "").strip().lower(), "auto")


def asset_avoid(value: Any) -> list[str]:
    """禁用提示归一成列表。用户可能写在 attributes.avoid（字符串或数组）。"""
    if isinstance(value, str):
        raw = [x for x in re.split(r"[、，,；;\n]+", value)]
    elif isinstance(value, (list, tuple)):
        raw = [str(x) for x in value if x is not None]
    else:
        raw = []
    out: list[str] = []
    for item in raw:
        text = item.strip()
        if text and text not in out:
            out.append(text)
    return out


def compose_negative(base: str, refs: list[dict[str, Any]] | None) -> str:
    """图级负面词 + 这一镜所有资产的禁用提示。重复的不重复加。"""
    text = (base or "").strip()
    known = {part.strip() for part in re.split(r"[、，,；;]+", text) if part.strip()}
    extra: list[str] = []
    for ref in refs or []:
        if normalize_consistency(ref.get("consistency")) == "off":
            continue  # 明确关掉的卡，连它的禁用词也不用
        for item in ref.get("avoid") or []:
            if item not in known and item not in extra:
                extra.append(item)
    if not extra:
        return text
    return (text + "，" if text else "") + "，".join(extra)


def compose_prompt(prompt: str, refs: list[dict[str, Any]] | None) -> str:
    """lock 策略的资产把外观描述压进正向提示词最前面。

    只取前两个有描述的资产：角色优先（resolve 已经按优先级排好序）。
    """
    text = (prompt or "").strip()
    locks: list[str] = []
    for ref in refs or []:
        if normalize_consistency(ref.get("consistency")) != "lock":
            continue
        summary = re.sub(r"\s+", " ", str(ref.get("summary") or "")).strip()
        if not summary:
            continue
        code = str(ref.get("code") or "").strip()
        name = str(ref.get("name") or "").strip() or "该资产"
        label = f"{name}（{code}）" if code else name
        locks.append(f"{label}固定外观：{summary[:_PROMPT_LOCK_CHARS]}")
        if len(locks) >= _PROMPT_LOCK_LIMIT:
            break
    if not locks:
        return text
    head = "【一致性锁定】" + "；".join(locks) + "。"
    return head + ("" if not text else " " + text)


def canonical_attributes(attributes: Any) -> dict[str, Any]:
    """写库前把 attributes 里的参考图组规整成标准形状。

    只做规整，不设上限：图是用户拍的，删掉就是丢数据；「进工作流取前三张」
    留在解析阶段（reference_images + MAX_REFERENCE_IMAGES）处理。
    """
    if not isinstance(attributes, dict):
        return {}
    out = dict(attributes)
    if "consistency" in out:
        out["consistency"] = normalize_consistency(out.get("consistency"))
    if "avoid" in out:
        # 空列表也写回去：用户清空禁用词要能保存，而不是被当成"没填"。
        out["avoid"] = asset_avoid(out.get("avoid"))
    if "ref_images" in out:
        images = []
        seen: set[str] = set()
        for image in normalize_ref_images(out.get("ref_images")):
            if image["url"] in seen:
                continue
            seen.add(image["url"])
            images.append({"url": image["url"], "angle": image["angle"], "note": image["note"]})
        # 空列表也写回去：用户清空图组要能保存下来，而不是被当成"没传".
        out["ref_images"] = images
    return out


MEDIA_ROOT = DATA_ROOT / "media_uploads"


class _AutoCloseConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, factory=_AutoCloseConnection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def init_tables() -> None:
    with connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS visual_assets(
              id TEXT PRIMARY KEY,
              scope TEXT NOT NULL DEFAULT 'project',
              asset_type TEXT NOT NULL,
              project_id TEXT,
              code TEXT DEFAULT '',
              name TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'draft',
              summary TEXT DEFAULT '',
              attributes TEXT NOT NULL DEFAULT '{}',
              cover_url TEXT DEFAULT '',
              version_no INTEGER NOT NULL DEFAULT 1,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_visual_assets_scope ON visual_assets(scope, asset_type, project_id);
            CREATE TABLE IF NOT EXISTS visual_asset_versions(
              id TEXT PRIMARY KEY,
              asset_id TEXT NOT NULL,
              version_no INTEGER NOT NULL,
              snapshot TEXT NOT NULL,
              note TEXT DEFAULT '',
              created_at TEXT NOT NULL,
              UNIQUE(asset_id, version_no)
            );
            CREATE TABLE IF NOT EXISTS visual_asset_refs(
              project_id TEXT NOT NULL,
              asset_id TEXT NOT NULL,
              created_at TEXT NOT NULL,
              PRIMARY KEY(project_id, asset_id)
            );
            CREATE TABLE IF NOT EXISTS visual_asset_bindings(
              id TEXT PRIMARY KEY,
              asset_id TEXT NOT NULL,
              asset_version_no INTEGER NOT NULL,
              project_id TEXT,
              episode TEXT DEFAULT '',
              shot_code TEXT DEFAULT '',
              shot_uid TEXT DEFAULT '',
              role TEXT DEFAULT '',
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_visual_bindings_asset ON visual_asset_bindings(asset_id);
            """
        )
        # 老库补列：绑定从“按镜号字符串”迁移到“按镜头稳定 id”，
        # shot_uid 为空的旧记录仍按 shot_code 匹配，不丢历史绑定。
        columns = {row[1] for row in con.execute("PRAGMA table_info(visual_asset_bindings)")}
        if "shot_uid" not in columns:
            con.execute("ALTER TABLE visual_asset_bindings ADD COLUMN shot_uid TEXT DEFAULT ''")
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_visual_bindings_shot "
            "ON visual_asset_bindings(project_id, shot_uid)"
        )


# ---------------------------------------------------------------- 序列化


def _snapshot(row: sqlite3.Row) -> dict[str, Any]:
    """版本快照只包含“内容”，不含生命周期状态与时间戳。"""
    return {
        "name": row["name"],
        "asset_type": row["asset_type"],
        "code": row["code"] or "",
        "summary": row["summary"] or "",
        "attributes": json.loads(row["attributes"] or "{}"),
        "cover_url": row["cover_url"] or "",
    }


def _asset_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["attributes"] = json.loads(item.get("attributes") or "{}")
    item["is_global"] = item.get("scope") == "global"
    return item


def _fetch(con: sqlite3.Connection, asset_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
    if not row:
        raise HTTPException(404, "资产不存在：" + asset_id)
    from app.project_access import ensure_active
    ensure_active(con,row['project_id'])
    return row


def _check_project(con: sqlite3.Connection, project_id: str) -> None:
    from app.project_access import ensure_active
    ensure_active(con,project_id)
    if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise HTTPException(404, "项目不存在：" + project_id)


def _next_version(con: sqlite3.Connection, asset_id: str) -> int:
    row = con.execute(
        "SELECT MAX(version_no) AS v FROM visual_asset_versions WHERE asset_id=?", (asset_id,)
    ).fetchone()
    return int(row["v"] or 0) + 1


def _write_version(con: sqlite3.Connection, asset: sqlite3.Row, note: str) -> int:
    version_no = _next_version(con, asset["id"])
    con.execute(
        "INSERT INTO visual_asset_versions(id,asset_id,version_no,snapshot,note,created_at)"
        " VALUES(?,?,?,?,?,?)",
        (_new_id("vav"), asset["id"], version_no, json.dumps(_snapshot(asset), ensure_ascii=False), note, now()),
    )
    con.execute("UPDATE visual_assets SET version_no=? WHERE id=?", (version_no, asset["id"]))
    return version_no


def point_current_image(
    asset_id: str,
    url: str,
    angle: str = "front",
    note: str = "",
    con: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    """把资产封面和参考图组里「同一角度」的那张一起指向这张图，并记一个新版本。

    为什么单独开一个入口，而不复用 `update_asset`：资产锁定时 `update_asset` 一律 409，
    但「换回哪一张已通过的图当封面」不是改内容，是改代表图。没有这一步，档案里点了
    「回滚」只是换了一枚标签——资产卡封面不变，下一镜喂给工作流的参考图也不变。

    锁定资产允许走这里，但只接受已经审核通过的图（由调用方保证），并且照样写版本：
    镜头绑定钉的是当时那一版，不写新版本就等于让老绑定悄悄换了图。

    传 `con` 时用调用方的事务，档案表与资产表要么一起改、要么都不改；
    不传就自己开连接（给脚本和独立调用用）。
    """
    url = str(url or "").strip()
    if not url:
        return None
    angle = normalize_angle(angle)

    def _run(conn: sqlite3.Connection) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            return None
        try:
            current_attrs = json.loads(row["attributes"] or "{}")
        except ValueError:
            current_attrs = {}
        if not isinstance(current_attrs, dict):
            current_attrs = {}
        attrs = dict(current_attrs)
        # 同一角度的位置留给这张图：先把同 url 的旧条目去掉，再替换。
        # 组里没有这个角度时不硬塞：正面本来就由封面兜底（reference_images 会补），
        # 塞进去只会多出一条与封面重复的条目、多写一个空版本。
        group = normalize_ref_images(attrs.get("ref_images"))
        out: list[dict[str, Any]] = []
        replaced = False
        for image in group:
            if image["url"] == url:
                continue
            if image["angle"] == angle and not replaced:
                out.append({"url": url, "angle": angle, "note": note or image.get("note") or "当前图"})
                replaced = True
            else:
                out.append({"url": image["url"], "angle": image["angle"], "note": image["note"]})
        if group:
            attrs["ref_images"] = ([*out, {"url": url, "angle": angle, "note": note or "当前图"}]
                                   if not replaced else out)
        # 组本来就是空的就一个字也不动：正面由封面兜底（reference_images 会补），
        # 这里只改 cover_url，不凭空多一条重复条目、也不多写一个空版本。
        new_attrs = canonical_attributes(attrs)
        if str(row["cover_url"] or "") == url and canonical_attributes(current_attrs) == new_attrs:
            # 已经是当前图：不重复写版本，免得点两次回滚多出一条空历史。
            return {"asset": _asset_dict(row), "version_no": int(row["version_no"]), "changed": False}
        conn.execute(
            "UPDATE visual_assets SET attributes=?, cover_url=?, updated_at=? WHERE id=?",
            (json.dumps(new_attrs, ensure_ascii=False), url, now(), asset_id),
        )
        fresh = conn.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
        version_no = _write_version(conn, fresh, note or f"更换当前图（{ANGLE_LABELS[angle]}）")
        fresh = conn.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
        return {"asset": _asset_dict(fresh), "version_no": version_no, "changed": True}

    if con is not None:
        return _run(con)
    with connect() as own:
        return _run(own)


def _usage(con: sqlite3.Connection, asset_id: str) -> dict[str, Any]:
    refs = [
        {"project_id": r["project_id"], "project_name": r["project_name"], "created_at": r["created_at"]}
        for r in con.execute(
            "SELECT r.project_id, r.created_at, COALESCE(p.name, r.project_id) AS project_name"
            " FROM visual_asset_refs r LEFT JOIN projects p ON p.id=r.project_id"
            " WHERE r.asset_id=? ORDER BY r.created_at DESC",
            (asset_id,),
        )
    ]
    bindings = [
        dict(b) for b in con.execute(
            "SELECT * FROM visual_asset_bindings WHERE asset_id=? ORDER BY created_at DESC", (asset_id,)
        )
    ]
    return {"projects": refs, "bindings": bindings, "binding_count": len(bindings)}


def cover_local_path(cover_url: str) -> str | None:
    """把资产封面地址换成磁盘真实路径；解析不到就返回 None，不做猜测。

    合法来源只有两种：`/media/<stored_name>`（上传接口返回）与
    `/api/v1/media/<media_id>/file`（按 id 取字节）。
    """
    value = (cover_url or "").strip()
    if not value:
        return None
    candidate: Path | None = None
    if value.startswith("/media/"):
        stored = value[len("/media/"):]
        if stored and "/" not in stored and ".." not in stored:
            candidate = MEDIA_ROOT / stored
    elif value.startswith("/api/v1/media/"):
        media_id = value[len("/api/v1/media/"):].split("/")[0]
        if media_id:
            with connect() as con:
                row = con.execute(
                    "SELECT stored_name FROM media_assets WHERE id=?", (media_id,)
                ).fetchone()
            if row and row["stored_name"]:
                candidate = MEDIA_ROOT / str(row["stored_name"])
    if candidate is not None and candidate.is_file():
        return str(candidate)
    return None


def _attrs_of(snapshot: dict[str, Any] | None, asset: sqlite3.Row | None = None) -> dict[str, Any]:
    """版本快照优先，没有就退回资产当前属性。绑定承诺的是当时那一版。"""
    source = (snapshot or {}).get("attributes")
    if isinstance(source, dict):
        return source
    if asset is None:
        return {}
    try:
        current = json.loads(asset["attributes"] or "{}")
    except ValueError:
        return {}
    return current if isinstance(current, dict) else {}


def _binding_view(con: sqlite3.Connection, binding: sqlite3.Row) -> dict[str, Any]:
    """按绑定记录的版本号取快照，而不是当前资产内容。

    绑定是「这一镜用哪个版本的定妆图」的承诺：资产后来改到 v3，也不能让
    已经绑定的镜头悄悄换成 v3 的封面。
    """
    asset = con.execute("SELECT * FROM visual_assets WHERE id=?", (binding["asset_id"],)).fetchone()
    snapshot: dict[str, Any] = {}
    version_row = con.execute(
        "SELECT snapshot FROM visual_asset_versions WHERE asset_id=? AND version_no=?",
        (binding["asset_id"], binding["asset_version_no"]),
    ).fetchone()
    if version_row:
        try:
            snapshot = json.loads(version_row["snapshot"] or "{}")
        except Exception:
            snapshot = {}
    cover_url = str(snapshot.get("cover_url") or (asset["cover_url"] if asset else "") or "")
    # 音频资产（音色 / 配乐）没有图：绑定它只是「这一镜用这个声音」的备注，
    # 这里明确返回空图组，别让它以任何形式混进参考图注入。
    is_audio = str(snapshot.get("asset_type") or (asset["asset_type"] if asset else "")) == "audio"
    # 参考图组：按「正面 > 45° > 侧面」取前三张，每张都带本机路径；
    # 解析不到文件的图照样列出来（带上 path=None），好在界面上说清“这张图丢了”。
    images = [] if is_audio else reference_images(snapshot, asset)[:MAX_REFERENCE_IMAGES]
    refs = [
        {**img, "index": i, "path": cover_local_path(img["url"])}
        for i, img in enumerate(images)
    ]
    usable = [r for r in refs if r["path"]]
    # cover_url/cover_path 保持“主参考图”的语义：优先取正面且文件存在的，
    # 否则退回第一张能用的，全部缺失时保留第一张的地址便于排查。
    primary = usable[0] if usable else (refs[0] if refs else None)
    return {
        "binding_id": binding["id"],
        "asset_id": binding["asset_id"],
        "asset_version_no": binding["asset_version_no"],
        "role": binding["role"] or "",
        "asset_type": str(snapshot.get("asset_type") or (asset["asset_type"] if asset else "")),
        "name": str(snapshot.get("name") or (asset["name"] if asset else "")),
        "code": str(snapshot.get("code") or (asset["code"] if asset else "") or ""),
        "summary": str(snapshot.get("summary") or (asset["summary"] if asset else "") or ""),
        "status": str(asset["status"] if asset else "missing"),
        "scope": str(asset["scope"] if asset else ""),
        "cover_url": primary["url"] if primary else cover_url,
        "cover_path": primary["path"] if primary else None,
        "references": refs,
        "reference_paths": [r["path"] for r in usable],
        # 一致性策略与禁用提示：随绑定一起带到试生产，注入工作流时才不用回头再查库。
        "consistency": normalize_consistency(_attrs_of(snapshot, asset).get("consistency")),
        "avoid": asset_avoid(_attrs_of(snapshot, asset).get("avoid")),
    }


def resolve_for_shots(
    con: sqlite3.Connection,
    project_id: str,
    shots: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按镜头解析资产绑定，供「镜头清单 → 试生产」共用一套语义。

    `shot_uid` 命中优先；`shot_uid` 为空的旧记录退回 `shot_code` 匹配，
    与前端绑定面板的匹配规则完全一致，避免同一镜头在两个页面看到不同结果。
    """
    results: list[dict[str, Any]] = []
    for shot in shots:
        uid = str(shot.get("shot_uid") or "")
        code = str(shot.get("shot_code") or "")
        rows: list[sqlite3.Row] = []
        if project_id and (uid or code):
            sql = (
                "SELECT * FROM visual_asset_bindings WHERE project_id=?"
                " AND ((shot_uid<>'' AND shot_uid=?) OR (shot_uid='' AND shot_code<>'' AND shot_code=?))"
                " ORDER BY created_at ASC"
            )
            rows = list(con.execute(sql, (project_id, uid, code)))
        bindings = [_binding_view(con, row) for row in rows]
        # 去重：同一资产同一版本被重复绑定只保留一条，参考图只取一次
        seen: set[tuple[str, int]] = set()
        unique: list[dict[str, Any]] = []
        for item in bindings:
            key = (item["asset_id"], int(item["asset_version_no"]))
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        unique.sort(key=lambda x: REFERENCE_PRIORITY.index(x["asset_type"])
                    if x["asset_type"] in REFERENCE_PRIORITY else len(REFERENCE_PRIORITY))
        results.append({
            "shot_uid": uid,
            "shot_code": code,
            "bindings": unique,
            "count": len(unique),
            "cover_ready": sum(1 for x in unique if x["cover_path"]),
            # 这一镜实际能交给工作流的参考图张数（跨资产累加，按资产顺序）。
            "reference_ready": sum(len(x.get("reference_paths") or []) for x in unique),
        })
    return results


# ---------------------------------------------------------------- 请求模型


class AssetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    asset_type: str = Field(default="character")
    scope: str = Field(default="project")
    project_id: str | None = None
    code: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=4000)
    attributes: dict[str, Any] = Field(default_factory=dict)
    cover_url: str = Field(default="", max_length=2000)
    status: str = Field(default="draft")


class AssetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    code: str | None = Field(default=None, max_length=80)
    summary: str | None = Field(default=None, max_length=4000)
    attributes: dict[str, Any] | None = None
    cover_url: str | None = Field(default=None, max_length=2000)
    status: str | None = None
    version_note: str = Field(default="更新资产内容", max_length=200)


class RefRequest(BaseModel):
    project_id: str = Field(min_length=1)


class PromoteRequest(BaseModel):
    code: str = Field(default="", max_length=80)
    note: str = Field(default="保存到全局资产库", max_length=200)


class BindingCreate(BaseModel):
    asset_id: str = Field(min_length=1)
    project_id: str | None = None
    episode: str = Field(default="", max_length=80)
    shot_code: str = Field(default="", max_length=120)
    shot_uid: str = Field(default="", max_length=40)
    role: str = Field(default="", max_length=40)


# ---------------------------------------------------------------- 查询


@router.get("")
def list_assets(
    scope: str | None = Query(default=None),
    asset_type: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=300, ge=1, le=1000),
):
    """列表 + 真实计数。project 范围按 project_id 过滤，global 范围忽略 project_id。"""
    where: list[str] = []
    params: list[Any] = []
    if scope:
        if scope not in SCOPES:
            raise HTTPException(400, "scope 只能是 global 或 project")
        where.append("scope=?")
        params.append(scope)
    if asset_type:
        if asset_type not in ASSET_TYPES:
            raise HTTPException(400, "asset_type 不合法：" + asset_type)
        where.append("asset_type=?")
        params.append(asset_type)
    if project_id and scope != "global":
        where.append("project_id=?")
        params.append(project_id)
    if status:
        where.append("status=?")
        params.append(status)
    elif not include_archived:
        where.append("status<>'archived'")
    keyword = q.strip()
    if keyword:
        where.append("(name LIKE ? OR code LIKE ? OR summary LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)

    sql = "SELECT * FROM visual_assets"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)

    # 分类计数只看当前范围（全局/某项目），否则「项目范围内 1 个角色」会显示成全局总数。
    scope_where: list[str] = []
    scope_params: list[Any] = []
    if scope:
        scope_where.append("scope=?")
        scope_params.append(scope)
    if project_id and scope != "global":
        scope_where.append("project_id=?")
        scope_params.append(project_id)
    scope_sql = (" AND " + " AND ".join(scope_where)) if scope_where else ""

    with connect() as con:
        items = [_asset_dict(r) for r in con.execute(sql, params)]
        counts = {
            "total": con.execute(
                "SELECT COUNT(*) FROM visual_assets WHERE status<>'archived'"
            ).fetchone()[0],
            "global": con.execute(
                "SELECT COUNT(*) FROM visual_assets WHERE scope='global' AND status<>'archived'"
            ).fetchone()[0],
            "project": con.execute(
                "SELECT COUNT(*) FROM visual_assets WHERE scope='project' AND status<>'archived'"
            ).fetchone()[0],
            "archived": con.execute(
                "SELECT COUNT(*) FROM visual_assets WHERE status='archived'"
            ).fetchone()[0],
        }
        for t in ASSET_TYPES:
            counts[t] = con.execute(
                "SELECT COUNT(*) FROM visual_assets WHERE asset_type=? AND status<>'archived'"
                + scope_sql,
                [t, *scope_params],
            ).fetchone()[0]
        counts["in_scope"] = con.execute(
            "SELECT COUNT(*) FROM visual_assets WHERE status<>'archived'" + scope_sql,
            scope_params,
        ).fetchone()[0]
    return {"items": items, "count": len(items), "counts": counts}


@router.get("/bindings/resolve")
def resolve_bindings(
    project_id: str = Query(default=""),
    shot_uids: str = Query(default="", max_length=2000),
    shot_codes: str = Query(default="", max_length=2000),
):
    """批量解析多个镜头的资产绑定（试生产/预览共用）。

    `shot_uids` 与 `shot_codes` 用逗号分隔、按下标一一对应；只传 uid 也可以。
    返回的每条绑定都带绑定时的版本快照封面，并如实标注磁盘文件是否真实存在。
    """
    uids = [x.strip() for x in shot_uids.split(",")] if shot_uids else []
    codes = [x.strip() for x in shot_codes.split(",")] if shot_codes else []
    shots = [
        {"shot_uid": uid, "shot_code": codes[i] if i < len(codes) else ""}
        for i, uid in enumerate(uids) if uid
    ]
    if not shots:
        raise HTTPException(400, "至少需要一个 shot_uid")
    with connect() as con:
        if project_id:
            _check_project(con, project_id)
        items = resolve_for_shots(con, project_id, shots)
    return {
        "project_id": project_id or None,
        "items": items,
        "count": len(items),
        "note": "绑定的封面取 asset_version_no 对应快照；cover_path 为空说明封面文件不在本机媒体库。",
    }


@router.get("/{asset_id}")
def get_asset(asset_id: str):
    with connect() as con:
        row = _fetch(con, asset_id)
        asset = _asset_dict(row)
        versions = [
            {
                **dict(v),
                "snapshot": json.loads(v["snapshot"] or "{}"),
            }
            for v in con.execute(
                "SELECT * FROM visual_asset_versions WHERE asset_id=? ORDER BY version_no DESC",
                (asset_id,),
            )
        ]
        usage = _usage(con, asset_id)
    return {"asset": asset, "versions": versions, "usage": usage}


# ---------------------------------------------------------------- 写入


@router.post("")
def create_asset(body: AssetCreate):
    if body.asset_type not in ASSET_TYPES:
        raise HTTPException(400, "asset_type 不合法：" + body.asset_type)
    if body.scope not in SCOPES:
        raise HTTPException(400, "scope 只能是 global 或 project")
    if body.status not in STATUSES:
        raise HTTPException(400, "status 不合法：" + body.status)

    project_id = body.project_id or None
    if body.scope == "project" and not project_id:
        raise HTTPException(400, "项目资产必须指定 project_id")
    if body.scope == "global":
        project_id = None

    ts = now()
    asset_id = _new_id("va")
    with connect() as con:
        if project_id:
            _check_project(con, project_id)
        con.execute(
            "INSERT INTO visual_assets(id,scope,asset_type,project_id,code,name,status,summary,"
            "attributes,cover_url,version_no,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                asset_id, body.scope, body.asset_type, project_id, body.code, body.name.strip(),
                body.status, body.summary,
                json.dumps(canonical_attributes(body.attributes), ensure_ascii=False),
                body.cover_url, 1, ts, ts,
            ),
        )
        if body.scope == "project" and project_id:
            con.execute(
                "INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at) VALUES(?,?,?)",
                (project_id, asset_id, ts),
            )
        row = _fetch(con, asset_id)
        _write_version(con, row, "初始版本")
        row = _fetch(con, asset_id)
    return {"status": "ok", "asset": _asset_dict(row)}


@router.patch("/{asset_id}")
def update_asset(asset_id: str, body: AssetUpdate):
    """更新资产内容。内容变化必然产生新版本；已锁定资产拒绝静默覆盖。"""
    with connect() as con:
        row = _fetch(con, asset_id)
        current = _asset_dict(row)

        patch: dict[str, Any] = {}
        if body.name is not None:
            patch["name"] = body.name.strip()
        if body.code is not None:
            patch["code"] = body.code
        if body.summary is not None:
            patch["summary"] = body.summary
        if body.attributes is not None:
            patch["attributes"] = canonical_attributes(body.attributes)
        if body.cover_url is not None:
            patch["cover_url"] = body.cover_url

        changed = {
            k: v for k, v in patch.items()
            if v != current.get(k)
        }
        if changed and current["status"] == "locked":
            raise HTTPException(
                409,
                "资产已锁定，不能直接修改内容。请先解锁（status=confirmed），或另建新资产版本。",
            )

        new_status = body.status if body.status is not None else current["status"]
        if new_status not in STATUSES:
            raise HTTPException(400, "status 不合法：" + new_status)

        version_no = current["version_no"]
        if changed:
            assignments = ", ".join(f"{k}=?" for k in changed)
            values = [
                json.dumps(v, ensure_ascii=False) if k == "attributes" else v
                for k, v in changed.items()
            ]
            con.execute(
                f"UPDATE visual_assets SET {assignments}, status=?, updated_at=? WHERE id=?",
                [*values, new_status, now(), asset_id],
            )
            row = _fetch(con, asset_id)
            version_no = _write_version(con, row, body.version_note)
        elif new_status != current["status"]:
            con.execute(
                "UPDATE visual_assets SET status=?, updated_at=? WHERE id=?",
                (new_status, now(), asset_id),
            )

        row = _fetch(con, asset_id)
    # 资产锁定 / 解锁要落到当前那张图上：视频参考图按图片档案取，档案不跟着锁，
    # 界面就会出现「资产已锁定，但图还是候选」。懒导入避免模块循环。
    if new_status != current["status"] and new_status in ("locked", "confirmed"):
        try:
            from app import asset_images as _asset_images
            _asset_images.sync_asset_lock(asset_id, new_status == "locked")
        except Exception:  # pragma: no cover - 档案同步失败不该回滚资产本身的保存
            pass
    return {
        "status": "ok",
        "asset": _asset_dict(row),
        "version_no": version_no,
        "content_changed": bool(changed),
        "fields": sorted(changed),
    }


@router.post("/{asset_id}/versions")
def create_version(asset_id: str, note: str = Query(default="手动存档", max_length=200)):
    """手动打一个版本（用于“锁定当前外观”这类操作）。"""
    with connect() as con:
        row = _fetch(con, asset_id)
        if row["status"] == "locked":
            raise HTTPException(409, "资产已锁定，当前版本即为锁定版本。")
        version_no = _write_version(con, row, note)
        row = _fetch(con, asset_id)
    return {"status": "ok", "version_no": version_no, "asset": _asset_dict(row)}


@router.post("/{asset_id}/refs")
def add_ref(asset_id: str, body: RefRequest):
    """把全局资产引用到某个项目（项目自有资产在创建时已自动引用）。"""
    with connect() as con:
        row = _fetch(con, asset_id)
        if row["scope"] != "global":
            raise HTTPException(400, "只有全局资产需要显式引用；项目资产已归属该项目。")
        _check_project(con, body.project_id)
        con.execute(
            "INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at) VALUES(?,?,?)",
            (body.project_id, asset_id, now()),
        )
    return {"status": "ok", "asset_id": asset_id, "project_id": body.project_id, "usage": None}


@router.delete("/{asset_id}/refs/{project_id}")
def remove_ref(asset_id: str, project_id: str):
    with connect() as con:
        _fetch(con, asset_id)
        cur = con.execute(
            "DELETE FROM visual_asset_refs WHERE asset_id=? AND project_id=?", (asset_id, project_id)
        )
    if not cur.rowcount:
        raise HTTPException(404, "该资产未被此项目引用")
    return {"status": "ok", "asset_id": asset_id, "project_id": project_id}


@router.post("/{asset_id}/promote")
def promote_to_global(asset_id: str, body: PromoteRequest):
    """把项目资产另存为全局资产（新 ID + 新版本链，原项目资产不受影响）。"""
    with connect() as con:
        row = _fetch(con, asset_id)
        if row["scope"] == "global":
            raise HTTPException(400, "该资产已在全局资产库中。")
        ts = now()
        new_id = _new_id("va")
        con.execute(
            "INSERT INTO visual_assets(id,scope,asset_type,project_id,code,name,status,summary,"
            "attributes,cover_url,version_no,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id, "global", row["asset_type"], None, body.code or row["code"], row["name"],
                "draft", row["summary"], row["attributes"], row["cover_url"], 1, ts, ts,
            ),
        )
        global_row = _fetch(con, new_id)
        _write_version(con, global_row, body.note + f"（来源：{row['project_id']}）")
        if row["project_id"]:
            con.execute(
                "INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at) VALUES(?,?,?)",
                (row["project_id"], new_id, ts),
            )
        global_row = _fetch(con, new_id)
    return {"status": "ok", "asset": _asset_dict(global_row), "source_id": asset_id}


@router.delete("/{asset_id}")
def archive_asset(asset_id: str, purge: bool = False):
    """默认归档（软删除）。被镜头绑定的资产不允许物理删除。"""
    with connect() as con:
        row = _fetch(con, asset_id)
        bound = con.execute(
            "SELECT COUNT(*) FROM visual_asset_bindings WHERE asset_id=?", (asset_id,)
        ).fetchone()[0]
        if bound and purge:
            raise HTTPException(409, f"资产已被 {bound} 个镜头绑定，不能物理删除；请先解除绑定或改为归档。")
        if purge and con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_file_asset_refs'").fetchone():
            used=con.execute("SELECT COUNT(*) FROM project_file_asset_refs WHERE asset_id=?",(asset_id,)).fetchone()[0]
            if used:raise HTTPException(409,f"资产被 {used} 集分集文档引用，不能物理删除；请先检查分集资产清单。")
        if purge:
            con.execute("DELETE FROM visual_asset_versions WHERE asset_id=?", (asset_id,))
            con.execute("DELETE FROM visual_asset_refs WHERE asset_id=?", (asset_id,))
            con.execute("DELETE FROM visual_assets WHERE id=?", (asset_id,))
            return {"status": "ok", "purged": True, "asset": _asset_dict(row)}
        con.execute("UPDATE visual_assets SET status='archived', updated_at=? WHERE id=?", (now(), asset_id))
        updated = _fetch(con, asset_id)
    return {"status": "ok", "purged": False, "asset": _asset_dict(updated), "binding_count": bound}


# ---------------------------------------------------------------- 镜头绑定


@router.post("/bindings")
def create_binding(body: BindingCreate):
    with connect() as con:
        asset = _fetch(con, body.asset_id)
        if asset["status"] == "archived":
            raise HTTPException(400, "已归档资产不能绑定镜头。")
        if body.project_id:
            _check_project(con, body.project_id)
        bid = _new_id("vab")
        con.execute(
            "INSERT INTO visual_asset_bindings(id,asset_id,asset_version_no,project_id,episode,"
            "shot_code,shot_uid,role,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                bid, body.asset_id, asset["version_no"], body.project_id, body.episode,
                body.shot_code, body.shot_uid, body.role, now(),
            ),
        )
        row = con.execute("SELECT * FROM visual_asset_bindings WHERE id=?", (bid,)).fetchone()
    return {
        "status": "ok",
        "binding": dict(row),
        "note": "绑定已记录资产版本快照；后续资产更新不会改变这条镜头记录。",
    }


@router.get("/bindings/list")
def list_bindings(
    project_id: str | None = Query(default=None),
    shot_code: str | None = Query(default=None),
    shot_uid: str | None = Query(default=None),
    asset_id: str | None = Query(default=None),
):
    where: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("project_id", project_id), ("shot_code", shot_code),
        ("shot_uid", shot_uid), ("asset_id", asset_id),
    ):
        if value:
            where.append(f"{column}=?")
            params.append(value)
    sql = "SELECT * FROM visual_asset_bindings"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC"
    with connect() as con:
        rows = [dict(r) for r in con.execute(sql, params)]
    return {"items": rows, "count": len(rows)}


@router.delete("/bindings/{binding_id}")
def delete_binding(binding_id: str):
    with connect() as con:
        cur = con.execute("DELETE FROM visual_asset_bindings WHERE id=?", (binding_id,))
    if not cur.rowcount:
        raise HTTPException(404, "绑定记录不存在")
    return {"status": "ok", "binding_id": binding_id}
