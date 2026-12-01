"""缺图批量补图：把总览里「资产缺图」的一组资产排成队列，串行生成。

设计边界（先说清楚，免得后面越界）：
- 只对已经有资产行的五类（人物 / 场景 / 道具 / 服装造型 / 风格参考）补图；
  分镜 / 关键帧要按镜头出图，属于分镜页的事，不在这里假装能批量。
- 执行时逐张调用 `asset_portrait.generate()`，和界面里单张生成走**同一条**链路：
  同样的提示词、同样落图片档案、同样一律 pending。批量不额外给任何捷径，
  更不会替人审核。
- 默认只补「完全没有可用图」的资产。已有待审核图的跳过（该去审核，不是重抽），
  已锁定的跳过（正式资产不该被顺手换掉）。这两条都要在结果里写明原因。
- GPU 同一时刻只跑一张：生成链路内部有跨进程准入（compute_serial），
  这里再串行排一遍，避免自己跟自己抢锁。

中断处理：工作台重启时，正在跑的那一张结果未知——标成 failed 并写明「需人工核对」，
不假装成功也不自动重跑。
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.main import connect, init_db, now
from app import asset_portrait
from app.asset_overview import _image_stats, _project_assets, is_shared

router = APIRouter(prefix="/api/v1/asset-image-batches", tags=["asset-image-batches"])

TERMINAL_ITEM = {"succeeded", "failed", "skipped", "cancelled"}
MAX_LIMIT = 60
MAX_ATTEMPTS = 5

_STOP = threading.Event()
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
# 正在执行的那一张（行号）：取消时这一张已经发出去了，结果必须如实收下。
_ACTIVE: set[str] = set()


def init_tables() -> None:
    init_db()
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS asset_image_batches(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL,
          mode TEXT NOT NULL, model_id TEXT NOT NULL, model_label TEXT NOT NULL,
          angles TEXT NOT NULL, apply TEXT NOT NULL, include_pending INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL, total INTEGER NOT NULL DEFAULT 0,
          note TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS asset_image_batch_items(
          id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, seq INTEGER NOT NULL,
          asset_id TEXT NOT NULL, asset_name TEXT NOT NULL, asset_type TEXT NOT NULL,
          angle TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          image_id TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_aib_items_batch ON asset_image_batch_items(batch_id, seq);
        CREATE INDEX IF NOT EXISTS idx_aib_batches_status ON asset_image_batches(status);
        """)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def _batch_dict(row: Any) -> dict[str, Any]:
    item = dict(row)
    try:
        item["angles"] = json.loads(item.get("angles") or "[]")
    except (ValueError, TypeError):
        item["angles"] = []
    item["include_pending"] = bool(item.get("include_pending"))
    return item


def _summary(items: list[dict[str, Any]]) -> dict[str, int]:
    out = {"total": len(items), "queued": 0, "running": 0, "succeeded": 0,
           "failed": 0, "skipped": 0, "cancelled": 0}
    for item in items:
        if item["status"] in out:
            out[item["status"]] += 1
    # 跳过和失败都算「没有拿到新图」，单独给一个数，界面不用自己加。
    out["done"] = out["succeeded"] + out["failed"] + out["skipped"] + out["cancelled"]
    return out


def _load(batch_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with connect() as con:
        row = con.execute("SELECT * FROM asset_image_batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise HTTPException(404, "补图批次不存在：" + batch_id)
        items = [dict(r) for r in con.execute(
            "SELECT * FROM asset_image_batch_items WHERE batch_id=? ORDER BY seq", (batch_id,))]
    return _batch_dict(row), items


def _save_batch(batch: dict[str, Any]) -> None:
    with connect() as con:
        con.execute(
            "UPDATE asset_image_batches SET status=?, total=?, note=?, error=?, updated_at=?, finished_at=?"
            " WHERE id=?",
            (batch["status"], batch["total"], batch.get("note", ""), batch.get("error", ""),
             now(), batch.get("finished_at"), batch["id"]),
        )


def _save_item(item: dict[str, Any]) -> None:
    with connect() as con:
        con.execute(
            "UPDATE asset_image_batch_items SET status=?, attempts=?, image_id=?, url=?, error=?,"
            " reason=?, updated_at=? WHERE id=?",
            (item["status"], item["attempts"], item.get("image_id", ""), item.get("url", ""),
             item.get("error", ""), item.get("reason", ""), now(), item["id"]),
        )


# ---------------------------------------------------------------------------
# 选资产：哪些能补、哪些跳过、为什么
# ---------------------------------------------------------------------------
def _require_project(con: Any, project_id: str) -> None:
    from app.project_access import ensure_active

    ensure_active(con, project_id)
    if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise HTTPException(404, "项目不存在：" + project_id)


def _eligible(con: Any, project_id: str, asset_ids: list[str] | None,
              include_pending: bool) -> list[dict[str, Any]]:
    """返回候选资产及是否可补。

    自动模式（asset_ids 为空）只挑「完全没有可用图」的；显式勾选时允许重抽，
    但待审核与锁定仍然按规则跳过——那是人该做的决定，不是批量能绕开的。
    """
    stats = _image_stats(con, project_id)["by_asset"]
    explicit = bool(asset_ids)
    wanted = set(asset_ids or [])
    out: list[dict[str, Any]] = []
    for asset in _project_assets(con, project_id):
        aid = asset["id"]
        if explicit and aid not in wanted:
            continue
        slot = stats.get(aid, {})
        images = slot.get("total", 0)
        pending = slot.get("pending", 0)
        approved = slot.get("approved", 0)
        status = str(asset["status"])
        eligible, reason = True, ""
        if str(asset["asset_type"]) == "audio":
            eligible, reason = False, "音频资产没有定妆图"
        elif is_shared(asset, project_id):
            # 引用的全局资产属于原作品：在本作品重抽只会多出一套定妆图，
            # 还会和原作品分叉。要补图回原作品补。
            eligible, reason = False, "全局共享资产；请到原作品补图"
        elif status == "locked":
            eligible, reason = False, "资产已锁定；正式资产不批量重抽"
        elif pending and not include_pending:
            eligible, reason = False, f"已有 {pending} 张待审核图；先去审核，不要重抽"
        elif approved and not explicit:
            eligible, reason = False, "已有可用图"
        out.append({
            "asset_id": aid, "name": asset["name"], "asset_type": asset["asset_type"],
            "status": status, "images": images, "pending": pending, "approved": approved,
            "eligible": eligible, "reason": reason,
        })
    if explicit:
        known = {x["asset_id"] for x in out}
        for aid in wanted - known:
            out.append({"asset_id": aid, "name": aid, "asset_type": "", "status": "",
                        "images": 0, "pending": 0, "approved": 0,
                        "eligible": False, "reason": "资产不在这个作品里，或已归档"})
    return out


@router.get("/eligible")
def eligible(project_id: str = Query(...), include_pending: bool = False) -> dict[str, Any]:
    """给界面勾选用的候选清单：能不能补、为什么不能，先摊开再建单。"""
    with connect() as con:
        _require_project(con, project_id)
        items = _eligible(con, project_id, None, include_pending)
    return {"items": items, "eligible": sum(1 for x in items if x["eligible"])}


# ---------------------------------------------------------------------------
# 建单
# ---------------------------------------------------------------------------
class BatchCreate(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    asset_ids: list[str] = Field(default_factory=list, max_length=MAX_LIMIT * 3)
    angles: list[str] = Field(default_factory=lambda: ["front"], max_length=3)
    mode: str = Field(default="local", max_length=10)
    model_id: str = Field(default="", max_length=200)
    apply: str = Field(default="none", max_length=10)
    include_pending: bool = False
    confirm_cloud: bool = False
    name: str = Field(default="", max_length=120)


@router.post("")
def create_batch(body: BatchCreate) -> dict[str, Any]:
    if body.mode not in ("local", "cloud"):
        raise HTTPException(400, "生成模式只支持 local / cloud")
    if body.apply not in ("none", "cover", "ref"):
        raise HTTPException(400, "写入方式只支持 none / cover / ref")
    angles = []
    for angle in body.angles or ["front"]:
        if angle not in asset_portrait.GENERATABLE_ANGLES:
            raise HTTPException(400, "批量只支持正面 / 45° / 侧面三个角度：" + str(angle))
        if angle not in angles:
            angles.append(angle)
    if not angles:
        raise HTTPException(400, "至少选一个角度")
    if body.mode == "cloud" and not body.confirm_cloud:
        raise HTTPException(400, "云端批量生成会逐张计费，请先勾选确认。")

    model_id, model_label, model_ok = _resolve_model(body.mode, body.model_id)
    if not model_ok:
        raise HTTPException(400, model_label)

    with connect() as con:
        _require_project(con, body.project_id)
        candidates = _eligible(con, body.project_id, body.asset_ids, body.include_pending)
    chosen = [x for x in candidates if x["eligible"]][:MAX_LIMIT]
    if not chosen:
        reasons = "；".join(sorted({x["reason"] for x in candidates if x["reason"]})) or "没有可补图的资产"
        raise HTTPException(400, "这批没有可补的资产：" + reasons)

    batch_id = "aib-" + uuid.uuid4().hex[:12]
    ts = now()
    note = f"共 {len(chosen)} 个资产 × {len(angles)} 个角度"
    skipped = [x for x in candidates if not x["eligible"]]
    with connect() as con:
        con.execute(
            "INSERT INTO asset_image_batches(id,project_id,name,mode,model_id,model_label,angles,"
            "apply,include_pending,status,total,note,error,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (batch_id, body.project_id, body.name or "批量补图", body.mode, model_id, model_label,
             json.dumps(angles), body.apply, int(body.include_pending), "queued",
             len(chosen) * len(angles), note, "", ts, ts),
        )
        seq = 0
        for asset in chosen:
            for angle in angles:
                seq += 1
                con.execute(
                    "INSERT INTO asset_image_batch_items(id,batch_id,seq,asset_id,asset_name,asset_type,"
                    "angle,status,attempts,image_id,url,error,reason,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("aibi-" + uuid.uuid4().hex[:12], batch_id, seq, asset["asset_id"], asset["name"],
                     asset["asset_type"], angle, "queued", 0, "", "", "", "", ts, ts),
                )
    _ensure_scheduler()
    batch, items = _load(batch_id)
    return {"batch": batch, "items": items, "summary": _summary(items),
            "skipped": skipped}


def _resolve_model(mode: str, model_id: str) -> tuple[str, str, bool]:
    """确定这次用哪个模型。不传就取模型清单里的默认值；没有可用项就直接拒绝建单。"""
    if model_id:
        return model_id, model_id, True
    try:
        data = asset_portrait.list_models()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取生图模型失败：{exc}", False
    pool = data.get("local" if mode == "local" else "cloud") or []
    pick = next((x for x in pool if x.get("available")), None)
    if pick:
        return pick["id"], pick.get("label") or pick["id"], True
    if mode == "local":
        return "", ("没有可用的本地生图模型：" + str(data.get("comfy_note") or "")
                    + "。先在「模型中心」确认 05 文生图工作流可用，或启动 ComfyUI 再试。"), False
    return "", "没有可用的云端生图 Provider，请先在「模型与连接」里配置。", False


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------
def _ensure_scheduler() -> None:
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        _THREAD = threading.Thread(target=_loop, name="80era-image-batches", daemon=True)
        _THREAD.start()


def _loop() -> None:
    while not _STOP.is_set():
        try:
            _tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[asset-image-batches] tick error: {exc}", flush=True)
        _STOP.wait(3)


def _tick() -> None:
    with connect() as con:
        row = con.execute(
            "SELECT id FROM asset_image_batches WHERE status IN ('queued','running')"
            " ORDER BY created_at LIMIT 1"
        ).fetchone()
    if row:
        _process_batch(row["id"])


def _process_batch(batch_id: str) -> None:
    batch, items = _load(batch_id)
    if batch["status"] == "queued":
        batch["status"] = "running"
        _save_batch(batch)

    for item in items:
        fresh, _ = _load(batch_id)
        if fresh["status"] == "cancelled":
            _cancel_remaining(batch_id)
            return
        if item["status"] != "queued":
            continue
        item["status"] = "running"
        item["attempts"] += 1
        _save_item(item)
        _ACTIVE.add(item["id"])
        try:
            result = asset_portrait.generate(item["asset_id"], asset_portrait.GenerateRequest(
                mode=batch["mode"], model_id=batch["model_id"], angle=item["angle"],
                apply=batch["apply"], confirm_cloud=True,
            ))
            image = result.get("image") or {}
            item["status"] = "succeeded"
            item["image_id"] = str(image.get("id") or "")
            item["url"] = str(image.get("url") or "")
            item["error"] = ""
            _save_item(item)
        except HTTPException as exc:
            detail = str(exc.detail)
            if (exc.status_code == 409 and "正由其他工作台任务使用" in detail
                    and item["attempts"] < MAX_ATTEMPTS):
                # 本机 GPU 正被别的任务占用：这一张退回队列，整批稍后再试，不算失败。
                item["status"] = "queued"
                item["reason"] = detail
                _save_item(item)
                batch["status"] = "queued"
                batch["note"] = "等待本机 GPU：" + detail
                _save_batch(batch)
                return
            item["status"] = "failed"
            item["error"] = detail
            _save_item(item)
        except Exception as exc:  # noqa: BLE001
            item["status"] = "failed"
            item["error"] = f"{type(exc).__name__}: {exc}"
            _save_item(item)
        finally:
            _ACTIVE.discard(item["id"])

    _finish(batch_id)


def _cancel_remaining(batch_id: str) -> None:
    """取消只掐还没开始的项；正在生成的那一张等它跑完，结果照实记录。"""
    ts = now()
    with connect() as con:
        con.execute(
            "UPDATE asset_image_batch_items SET status='cancelled', updated_at=?"
            " WHERE batch_id=? AND status='queued'", (ts, batch_id),
        )
        con.execute(
            "UPDATE asset_image_batches SET status='cancelled', updated_at=?, finished_at=?"
            " WHERE id=?", (ts, ts, batch_id),
        )


def _finish(batch_id: str) -> None:
    batch, items = _load(batch_id)
    if batch["status"] == "cancelled":
        return  # 收尾时已经被取消：保留取消状态，别被「完成」覆盖
    summary = _summary(items)
    ts = now()
    if summary["failed"] and not summary["succeeded"]:
        status, error = "failed", "全部失败，逐条原因见明细。"
    else:
        status, error = "completed", ""
    with connect() as con:
        con.execute(
            "UPDATE asset_image_batches SET status=?, total=?, error=?, updated_at=?, finished_at=?"
            " WHERE id=?", (status, len(items), error, ts, ts, batch_id),
        )
    # 生成出来的一律是 pending：这里只改批次状态，绝不替人审核。


def recover_interrupted() -> int:
    """启动时收尾上次没跑完的批次：跑了一半的那张结果未知，如实标出来。"""
    init_tables()
    ts = now()
    with connect() as con:
        rows = con.execute(
            "SELECT id FROM asset_image_batches WHERE status IN ('queued','running')").fetchall()
        for row in rows:
            con.execute(
                "UPDATE asset_image_batch_items SET status='failed', updated_at=?,"
                " error='工作台重启时这张还没返回结果，无法确认是否已生成；先到图片档案核对，再决定要不要重跑'"
                " WHERE batch_id=? AND status='running'", (ts, row["id"]),
            )
            con.execute(
                "UPDATE asset_image_batches SET status='queued', note='上次中断，继续处理剩余项',"
                " updated_at=? WHERE id=?", (ts, row["id"]),
            )
    return len(rows)


# ---------------------------------------------------------------------------
# 查询与操作
# ---------------------------------------------------------------------------
@router.get("")
def list_batches(project_id: str = "", limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
    sql = "SELECT * FROM asset_image_batches"
    args: list[Any] = []
    if project_id:
        sql += " WHERE project_id=?"
        args.append(project_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with connect() as con:
        rows = [dict(r) for r in con.execute(sql, args)]
        out = []
        for row in rows:
            _b, items = _load(row["id"])
            out.append({**_batch_dict(row), "summary": _summary(items)})
    return {"items": out}


@router.get("/{batch_id}")
def get_batch(batch_id: str) -> dict[str, Any]:
    batch, items = _load(batch_id)
    return {"batch": batch, "items": items, "summary": _summary(items)}


@router.post("/{batch_id}/cancel")
def cancel_batch(batch_id: str) -> dict[str, Any]:
    batch, _items = _load(batch_id)
    if batch["status"] in ("completed", "failed", "cancelled"):
        raise HTTPException(400, "这批已经结束，不用取消。")
    # 先把状态改成 cancelled：正在跑的那一张跑完就停，不会继续下一张。
    with connect() as con:
        con.execute("UPDATE asset_image_batches SET status='cancelled', updated_at=? WHERE id=?",
                    (now(), batch_id))
    _cancel_remaining(batch_id)
    batch, items = _load(batch_id)
    return {"batch": batch, "items": items, "summary": _summary(items)}


@router.post("/{batch_id}/retry-failed")
def retry_failed(batch_id: str) -> dict[str, Any]:
    """只重排失败项；跳过项不动——跳过是规则判定，重跑还是会被跳过。"""
    batch, items = _load(batch_id)
    failed = [x for x in items if x["status"] == "failed"]
    if not failed:
        raise HTTPException(400, "没有失败的项，不用重跑。")
    ts = now()
    with connect() as con:
        con.execute(
            "UPDATE asset_image_batch_items SET status='queued', attempts=0, error='', updated_at=?"
            " WHERE batch_id=? AND status='failed'", (ts, batch_id),
        )
        con.execute(
            "UPDATE asset_image_batches SET status='queued', error='', finished_at=NULL,"
            " note=?, updated_at=? WHERE id=?", (f"重跑 {len(failed)} 张失败项", ts, batch_id),
        )
    _ensure_scheduler()
    batch, items = _load(batch_id)
    return {"batch": batch, "items": items, "summary": _summary(items)}
