"""修改单（D5）：把散在各处的返工工单读成一张带责任人、编号、帧级时间码的表。

模板的修改单有 9 列，80era 原本有 4 有 3 半缺 2：
- 序号：任务 ID 是 UUID，人与人之间没法口头引用；
- 时间码：只有浮点秒，帧级修改（「第 187 帧多一根手指」）写不出来；
- 检查项编号、责任人：完全没有。

这里不加第二套工单——返工单本来就是 `tasks` 里 `manual_rework` 的那些。
只是给它们补一层元数据（`rework_orders`），并提供一个能读会写的视图：
- `seq`：按项目内建单顺序发 `RW-001`，定了就不再变，可以口头引用；
- `owner`：责任人，空白就是未指派；
- `item_code`：挂到质检清单编号，能直接带出这条的通过标准；
- 帧级时间码：用项目规格的 fps 把秒换算成 `HH:MM:SS:FF`，也可以直接按帧填。

四个来源（review_hub / 分段复核 / 连续性复核 / 质检报告与清单）的 payload 形状不同，
`_extract` 负责把它们归一成同一行，读不出来就留空，不猜。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException

from app.main import connect, now

router = APIRouter(prefix="/api/v1/projects/{project_id}/rework-orders", tags=["rework-orders"])

MAX_OWNER = 40


def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS rework_orders(
                 task_id TEXT PRIMARY KEY,
                 project_id TEXT NOT NULL,
                 seq INTEGER NOT NULL,
                 owner TEXT NOT NULL DEFAULT '',
                 item_code TEXT NOT NULL DEFAULT '',
                 start_frame INTEGER,
                 end_frame INTEGER,
                 fps REAL NOT NULL DEFAULT 0,
                 updated_at TEXT NOT NULL,
                 UNIQUE(project_id, seq)
               )"""
        )


def frame_of(seconds: Any, fps: float) -> int | None:
    """秒 → 帧。四舍五入到最近一帧；没有秒或没有 fps 就不编。"""
    if seconds is None or not fps:
        return None
    try:
        return int(round(float(seconds) * float(fps)))
    except (TypeError, ValueError):
        return None


def timecode(frame: int | None, fps: float) -> str:
    """`HH:MM:SS:FF`。没有帧号时给空串，界面会退回显示秒。"""
    if frame is None or not fps:
        return ""
    fps_int = max(1, int(round(float(fps))))
    frame = max(0, int(frame))
    seconds, ff = divmod(frame, fps_int)
    minutes, ss = divmod(seconds, 60)
    hh, mm = divmod(minutes, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def parse_timecode(text: Any, fps: float) -> int | None:
    """认 `HH:MM:SS:FF`、`MM:SS:FF`、`SS:FF`，也认纯帧号。"""
    value = str(text or "").strip()
    if not value or not fps:
        return None
    parts = value.replace(";", ":").split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    fps_int = max(1, int(round(float(fps))))
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        sec, ff = nums
        if ff >= fps_int:
            return None
        return sec * fps_int + ff
    if len(nums) == 3:
        mm, ss, ff = nums
        if ff >= fps_int or ss >= 60:
            return None
        return (mm * 60 + ss) * fps_int + ff
    if len(nums) == 4:
        hh, mm, ss, ff = nums
        if ff >= fps_int or ss >= 60 or mm >= 60:
            return None
        return ((hh * 60 + mm) * 60 + ss) * fps_int + ff
    return None


def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def _project_of(con, payload: dict[str, Any]) -> str:
    """任务 payload 里不一定写了项目：按报告 ID 反查，A2 之后这两张表都有 project_id。"""
    if payload.get("project_id"):
        return str(payload["project_id"])
    for table, key, column in (("quality_reviews", "review_id", "id"),
                               ("review_hub_reports", "review_report_id", "id")):
        ref = payload.get(key)
        if ref:
            row = con.execute(f"SELECT project_id FROM {table} WHERE {column}=?", (ref,)).fetchone()
            if row and row["project_id"]:
                return str(row["project_id"])
    return ""


def _extract(con, row: Any) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload"] or "{}")
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    finding = payload.get("finding") if isinstance(payload.get("finding"), dict) else {}
    time_range = payload.get("time_range") if isinstance(payload.get("time_range"), list) else []
    start = _first(finding.get("start_sec"), payload.get("start_sec"),
                   time_range[0] if len(time_range) > 0 else None)
    end = _first(finding.get("end_sec"), payload.get("end_sec"),
                 time_range[1] if len(time_range) > 1 else None)
    shot_ids = payload.get("shot_ids") if isinstance(payload.get("shot_ids"), list) else []
    shot = _first(payload.get("shot_code"), payload.get("shot_id"), finding.get("shotId"),
                  shot_ids[0] if shot_ids else None, payload.get("shot_uid"))
    note = _first(payload.get("problem"), finding.get("note"), finding.get("detail"),
                  finding.get("title"), payload.get("rework_instruction"), "")
    suggestion = _first(payload.get("rework_instruction"), finding.get("suggestion"), "")
    item_code = str(_first(payload.get("item_code"), finding.get("item_code"), "") or "")
    if not item_code and payload.get("review_id") and finding.get("id"):
        # 质检报告的问题项可能把编号存在状态表里，而不是写进报告本身。
        state = con.execute(
            "SELECT item_code FROM quality_finding_states WHERE review_id=? AND finding_id=?",
            (payload["review_id"], finding["id"])).fetchone()
        item_code = (state["item_code"] if state else "") or ""
    return {
        "project_id": _project_of(con, payload),
        "source": str(payload.get("source") or _source_of(payload)),
        "shot_code": str(shot or ""),
        "item_code": item_code,
        "severity": str(_first(payload.get("severity"), finding.get("severity"), "") or ""),
        "note": str(note or ""),
        "suggestion": str(suggestion or ""),
        "start_sec": float(start) if isinstance(start, (int, float)) else None,
        "end_sec": float(end) if isinstance(end, (int, float)) else None,
        # 分集在两个来源里一个是集号一个是集名，原样带出，别硬转成字符串把 3 变成 "3"。
        "episode": payload.get("episode") if payload.get("episode") not in (None, "") else "",
    }


def _source_of(payload: dict[str, Any]) -> str:
    if payload.get("review_report_id"):
        return "审片报告"
    if payload.get("continuity_job_id"):
        return "连续性复核"
    if payload.get("semantic_job_id") or payload.get("segment_id"):
        return "分段复核"
    if payload.get("review_id"):
        return "质检报告"
    return "任务"


def _fps_of(con, project_id: str) -> float:
    from app import project_spec
    spec = project_spec.load_spec(con, project_id)
    return float(spec['fps'] or 0)


def _ensure_rows(con, project_id: str, fps: float) -> None:
    """给项目里所有返工单补齐元数据；新单按建单顺序拿下一个 RW 号。"""
    tasks = list(con.execute(
        "SELECT * FROM tasks WHERE task_type='manual_rework' ORDER BY created_at, id"))
    seq_row = con.execute("SELECT MAX(seq) AS s FROM rework_orders WHERE project_id=?",
                          (project_id,)).fetchone()
    next_seq = int(seq_row["s"] or 0) + 1
    for row in tasks:
        data = _extract(con, row)
        if data["project_id"] != project_id:
            continue
        existing = con.execute("SELECT 1 FROM rework_orders WHERE task_id=?", (row["id"],)).fetchone()
        if existing:
            continue
        con.execute(
            "INSERT INTO rework_orders(task_id,project_id,seq,owner,item_code,start_frame,end_frame,fps,"
            "updated_at) VALUES(?,?,?,'',?,?,?,?,?)",
            (row["id"], project_id, next_seq, data["item_code"],
             frame_of(data["start_sec"], fps), frame_of(data["end_sec"], fps), fps, now()))
        next_seq += 1


def _criteria_of(con, item_code: str) -> dict[str, Any] | None:
    if not item_code:
        return None
    row = con.execute("SELECT * FROM qc_checklist_items WHERE code=?", (item_code,)).fetchone()
    if not row:
        return None
    return {"code": row["code"], "title": row["title"], "pass_criteria": row["pass_criteria"],
            "dimension": row["dimension"], "stage": row["stage"]}


def _view(row: Any, task_time: dict[str, Any], meta: Any, fps: float) -> dict[str, Any]:
    start_frame = meta["start_frame"] if meta and meta["start_frame"] is not None else frame_of(
        task_time.get("start_sec"), fps)
    end_frame = meta["end_frame"] if meta and meta["end_frame"] is not None else frame_of(
        task_time.get("end_sec"), fps)
    return {
        "task_id": row["id"],
        "seq": int(meta["seq"]) if meta else None,
        "label": f"RW-{int(meta['seq']):03d}" if meta else "",
        "status": row["status"],
        "owner": (meta["owner"] if meta else "") or "",
        "item_code": (meta["item_code"] if meta else "") or task_time.get("item_code", ""),
        "source": task_time.get("source", ""),
        "episode": task_time.get("episode", ""),
        "shot_code": task_time.get("shot_code", ""),
        "severity": task_time.get("severity", ""),
        "note": task_time.get("note", ""),
        "suggestion": task_time.get("suggestion", ""),
        "start_sec": task_time.get("start_sec"),
        "end_sec": task_time.get("end_sec"),
        "start_frame": start_frame,
        "end_frame": end_frame,
        "timecode": timecode(start_frame, fps),
        "timecode_end": timecode(end_frame, fps),
        "fps": fps,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _require_project(con, project_id: str) -> None:
    from app.project_access import ensure_active
    ensure_active(con, project_id)
    if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise HTTPException(404, "项目不存在：" + project_id)


@router.get("")
def list_orders(project_id: str, status: str = "", owner: str = "", item_code: str = ""):
    """本项目的所有返工单，按建单顺序。空责任人就是还没指派，界面要能一眼看出。"""
    with connect() as con:
        _require_project(con, project_id)
        fps = _fps_of(con, project_id)
        _ensure_rows(con, project_id, fps)
        metas = {r["task_id"]: r for r in con.execute(
            "SELECT * FROM rework_orders WHERE project_id=?", (project_id,))}
        rows = []
        for row in con.execute("SELECT * FROM tasks WHERE task_type='manual_rework' ORDER BY created_at, id"):
            meta = metas.get(row["id"])
            if not meta:
                continue
            data = _extract(con, row)
            rows.append(_view(row, data, meta, fps))
        if status:
            rows = [r for r in rows if r["status"] == status]
        if owner:
            rows = [r for r in rows if r["owner"] == owner]
        if item_code:
            rows = [r for r in rows if r["item_code"] == item_code]
        for r in rows:
            r["criteria"] = _criteria_of(con, r["item_code"])
    return {
        "items": rows, "count": len(rows),
        "summary": {
            "total": len(rows),
            "unassigned": sum(1 for r in rows if not r["owner"]),
            "open": sum(1 for r in rows if r["status"] == "planned"),
            "by_owner": _group(rows, "owner"),
        },
        "owners": _group(rows, "owner"),
        "empty_note": "" if rows else "这个项目还没有返工单。质检清单判「不通过」或审片报告里点「创建返工任务」时会自动建单。",
        "fps": fps,
    }


def _group(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        name = row.get(key) or "未指派"
        counts[name] = counts.get(name, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]


@router.patch("/{task_id}")
def update_order(project_id: str, task_id: str, body: dict[str, Any]):
    """改责任人 / 挂检查项编号 / 手填帧级时间码。只认这三件事，不碰任务状态。"""
    with connect() as con:
        _require_project(con, project_id)
        fps = _fps_of(con, project_id)
        _ensure_rows(con, project_id, fps)
        meta = con.execute("SELECT * FROM rework_orders WHERE task_id=? AND project_id=?",
                           (task_id, project_id)).fetchone()
        if not meta:
            raise HTTPException(404, "没有这张修改单。")
        owner = meta["owner"]
        item_code = meta["item_code"]
        start_frame, end_frame = meta["start_frame"], meta["end_frame"]
        if "owner" in body:
            owner = str(body.get("owner") or "").strip()[:MAX_OWNER]
        if "item_code" in body:
            code = str(body.get("item_code") or "").strip().upper()
            if code:
                from app.qc_checklist import init_tables as _qc_init
                _qc_init()
                if not con.execute("SELECT 1 FROM qc_checklist_items WHERE code=?", (code,)).fetchone():
                    raise HTTPException(400, "质检清单里没有这个编号：" + code)
            item_code = code
        if "start" in body:
            text = body.get("start")
            if text in (None, ""):
                start_frame = None
            else:
                start_frame = parse_timecode(text, fps)
                if start_frame is None:
                    raise HTTPException(400, "起点时间码读不出，请写 HH:MM:SS:FF（例如 00:00:42:07）或纯帧号。")
        if "end" in body:
            text = body.get("end")
            if text in (None, ""):
                end_frame = None
            else:
                end_frame = parse_timecode(text, fps)
                if end_frame is None:
                    raise HTTPException(400, "终点时间码读不出，请写 HH:MM:SS:FF 或纯帧号。")
        if start_frame is not None and end_frame is not None and end_frame <= start_frame:
            raise HTTPException(400, "终点必须晚于起点。")
        con.execute(
            "UPDATE rework_orders SET owner=?, item_code=?, start_frame=?, end_frame=?, fps=?, updated_at=?"
            " WHERE task_id=?", (owner, item_code, start_frame, end_frame, fps, now(), task_id))
        meta = con.execute("SELECT * FROM rework_orders WHERE task_id=?", (task_id,)).fetchone()
        row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        view = _view(row, _extract(con, row), meta, fps)
        view["criteria"] = _criteria_of(con, view["item_code"])
    return {"status": "ok", "order": view,
            "message": "已更新修改单；任务状态仍由任务中心与审片流程决定，这里只改指派与标注。"}


init_tables()
