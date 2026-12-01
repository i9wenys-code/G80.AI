"""项目参数表：画幅 / 宽高 / 帧率 / 目标时长 / 单镜均长 / 禁用元素。

为什么要有这张表：此前这些参数只以自由文本躺在导演阐述的「时长、画幅与制作约束」里，
模型读得到、代码读不到。于是试生产默认 768×1280、批量队列默认 768×1280、
剪辑导出默认 1080p，三处各写各的，没有一处是"这个项目的规格"。
结果就是分镜按一个尺寸出图、试拍按另一个尺寸出片、最后剪辑再放大一次，
中间两次重采样，人物的脸在最该保的地方被磨掉。

这里给出唯一权威值，`trial_production` / `batch_production` / 剪辑导出三处都从这里取。
没填过规格的项目自动得到 9:16 / 768×1280 / 24fps——即原来的默认值，
所以老项目的行为不会变，只是默认值从此只有一个来源。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import connect, now

router = APIRouter(prefix="/api/v1/projects", tags=["project-spec"])

ASPECT_RATIOS = ("9:16", "16:9", "1:1", "4:5")

# 没填过规格的项目取这一组：与试生产/批量此前的默认值一致，改这里等于改全局默认。
DEFAULT_SPEC: dict[str, Any] = {
    "aspect_ratio": "9:16",
    "width": 768,
    "height": 1280,
    "fps": 24,
    "target_duration_sec": 0,
    "avg_shot_duration_sec": 0.0,
    "banned_elements": [],
}

MIN_SIDE = 256
MAX_SIDE = 2048
MAX_TARGET_SEC = 600
MAX_SHOT_LEN = 30
MAX_BANNED_ITEMS = 40


def init_tables() -> None:
    with connect() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS project_specs(
                 project_id TEXT PRIMARY KEY,
                 aspect_ratio TEXT NOT NULL,
                 width INTEGER NOT NULL,
                 height INTEGER NOT NULL,
                 fps INTEGER NOT NULL,
                 target_duration_sec REAL NOT NULL DEFAULT 0,
                 avg_shot_duration_sec REAL NOT NULL DEFAULT 0,
                 banned_elements TEXT NOT NULL DEFAULT '[]',
                 updated_at TEXT NOT NULL
               )"""
        )


def _snap(value: int, step: int, minimum: int) -> int:
    """与出片侧 `_snap` 同一套对齐规则，用于提前告诉用户实际会用什么尺寸。"""
    return max(minimum, int(round(value / step)) * step)


def _orientation(ratio: str) -> int:
    if ratio == "16:9":
        return 1
    if ratio == "1:1":
        return 0
    return -1  # 9:16 / 4:5 都是竖屏


def _clean_banned(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [part for part in values.replace("，", "\n").replace(",", "\n").splitlines()]
    if not isinstance(values, (list, tuple)):
        raise HTTPException(400, "禁用元素需要是一个字符串数组。")
    out: list[str] = []
    for raw in values:
        text = str(raw or "").strip()
        if not text:
            continue
        if len(text) > 60:
            raise HTTPException(400, f"禁用元素「{text[:12]}…」超过 60 字，请拆成几条。")
        if text not in out:
            out.append(text)
    if len(out) > MAX_BANNED_ITEMS:
        raise HTTPException(400, f"禁用元素最多 {MAX_BANNED_ITEMS} 条。")
    return out


def normalize(payload: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验并补全一份规格；未提供的字段沿用 base（默认值或已存值）。"""
    spec = dict(base or DEFAULT_SPEC)

    ratio = str(payload.get("aspect_ratio", spec["aspect_ratio"]) or "").strip()
    if ratio not in ASPECT_RATIOS:
        raise HTTPException(
            400, f"画幅必须是 {' / '.join(ASPECT_RATIOS)} 之一。"
        )
    spec["aspect_ratio"] = ratio

    for key in ("width", "height"):
        raw = payload.get(key, spec[key])
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise HTTPException(400, f"{'宽' if key == 'width' else '高'}必须是整数。")
        if not MIN_SIDE <= value <= MAX_SIDE:
            raise HTTPException(400, f"{'宽' if key == 'width' else '高'}需在 {MIN_SIDE}–{MAX_SIDE} 像素之间。")
        # 视频编码要求 8 的倍数；直接对齐并如实回传，而不是拒绝一个人人都可能随手填的数。
        spec[key] = _snap(value, 8, MIN_SIDE)

    want = _orientation(ratio)
    got = 0 if spec["width"] == spec["height"] else (1 if spec["width"] > spec["height"] else -1)
    if want != got:
        raise HTTPException(
            400,
            f"画幅 {ratio} 与 {spec['width']}×{spec['height']} 的方向不一致："
            + ("竖屏请让高大于宽" if want == -1 else "横屏请让宽大于高" if want == 1 else "方画幅请让宽高相等"),
        )

    try:
        fps = int(payload.get("fps", spec["fps"]))
    except (TypeError, ValueError):
        raise HTTPException(400, "帧率必须是整数。")
    if not 8 <= fps <= 60:
        raise HTTPException(400, "帧率需在 8–60 之间。")
    spec["fps"] = fps

    try:
        target = float(payload.get("target_duration_sec", spec["target_duration_sec"]) or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "目标时长必须是数字（秒）。")
    if not 0 <= target <= MAX_TARGET_SEC:
        raise HTTPException(400, f"目标时长需在 0–{MAX_TARGET_SEC} 秒之间，0 表示暂不设定。")
    spec["target_duration_sec"] = round(target, 2)

    try:
        avg = float(payload.get("avg_shot_duration_sec", spec["avg_shot_duration_sec"]) or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "单镜平均时长必须是数字（秒）。")
    if not 0 <= avg <= MAX_SHOT_LEN:
        raise HTTPException(400, f"单镜平均时长需在 0–{MAX_SHOT_LEN} 秒之间，0 表示暂不设定。")
    spec["avg_shot_duration_sec"] = round(avg, 2)

    if "banned_elements" in payload or base is None:
        spec["banned_elements"] = _clean_banned(payload.get("banned_elements", spec["banned_elements"]))

    return spec


def _decorate(project_id: str, spec: dict[str, Any], saved: bool, updated_at: str | None) -> dict[str, Any]:
    """补出前端直接可用、但不入库的派生值（实际出片尺寸、预计镜数）。"""
    width, height = int(spec["width"]), int(spec["height"])
    gen_w, gen_h = _snap(width, 32, MIN_SIDE), _snap(height, 32, MIN_SIDE)
    target = float(spec["target_duration_sec"] or 0)
    avg = float(spec["avg_shot_duration_sec"] or 0)
    out = {
        "project_id": project_id,
        **spec,
        "resolution": f"{width}x{height}",
        "generation_size": f"{gen_w}x{gen_h}",
        "snapped": (gen_w != width or gen_h != height),
        "estimated_shot_count": int(round(target / avg)) if target > 0 and avg > 0 else None,
        "saved": saved,
        "updated_at": updated_at,
    }
    return out


def load_spec(con, project_id: str | None) -> dict[str, Any]:
    """读规格；没有记录或没有项目时返回默认值（saved=False），不会造行。"""
    if not project_id:
        return _decorate("", dict(DEFAULT_SPEC), False, None)
    row = con.execute(
        "SELECT * FROM project_specs WHERE project_id=?", (project_id,)
    ).fetchone()
    if not row:
        return _decorate(project_id, dict(DEFAULT_SPEC), False, None)
    try:
        banned = _clean_banned(json.loads(row["banned_elements"] or "[]"))
    except Exception:
        banned = []
    spec = {
        "aspect_ratio": row["aspect_ratio"],
        "width": int(row["width"]),
        "height": int(row["height"]),
        "fps": int(row["fps"]),
        "target_duration_sec": float(row["target_duration_sec"] or 0),
        "avg_shot_duration_sec": float(row["avg_shot_duration_sec"] or 0),
        "banned_elements": banned,
    }
    return _decorate(project_id, spec, True, row["updated_at"])


def resolve_size(project_id: str | None, width: Any = None, height: Any = None,
                 fps: Any = None) -> dict[str, Any]:
    """三处默认值的统一入口：显式传入的值优先，其次项目规格，最后是全站默认值。

    返回 dict 里带 `source`，调用方可以如实告诉用户这组尺寸是哪里来的。
    """
    with connect() as con:
        spec = load_spec(con, project_id)
    size = {"width": int(spec["width"]), "height": int(spec["height"]), "fps": int(spec["fps"])}
    explicit = False
    if width is not None:
        size["width"] = int(width)
        explicit = True
    if height is not None:
        size["height"] = int(height)
        explicit = True
    if fps is not None:
        size["fps"] = int(fps)
        explicit = True
    size["source"] = "request" if explicit else ("project" if spec["saved"] else "default")
    size["project_id"] = project_id
    # 定妆图按画幅挑尺寸（管线声明的 9:16 / 16:9 / 1:1）时要用到；不另开一次查询。
    size["aspect_ratio"] = str(spec.get("aspect_ratio") or DEFAULT_SPEC["aspect_ratio"])
    return size


def save_spec(con, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    base_row = con.execute("SELECT * FROM project_specs WHERE project_id=?", (project_id,)).fetchone()
    if base_row:
        base = {
            "aspect_ratio": base_row["aspect_ratio"],
            "width": int(base_row["width"]),
            "height": int(base_row["height"]),
            "fps": int(base_row["fps"]),
            "target_duration_sec": float(base_row["target_duration_sec"] or 0),
            "avg_shot_duration_sec": float(base_row["avg_shot_duration_sec"] or 0),
            "banned_elements": [],
        }
    else:
        base = dict(DEFAULT_SPEC)
    spec = normalize(payload, base)
    ts = now()
    con.execute(
        "INSERT INTO project_specs(project_id,aspect_ratio,width,height,fps,target_duration_sec,"
        "avg_shot_duration_sec,banned_elements,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(project_id) DO UPDATE SET aspect_ratio=excluded.aspect_ratio,"
        "width=excluded.width,height=excluded.height,fps=excluded.fps,"
        "target_duration_sec=excluded.target_duration_sec,"
        "avg_shot_duration_sec=excluded.avg_shot_duration_sec,"
        "banned_elements=excluded.banned_elements,updated_at=excluded.updated_at",
        (
            project_id, spec["aspect_ratio"], spec["width"], spec["height"], spec["fps"],
            spec["target_duration_sec"], spec["avg_shot_duration_sec"],
            json.dumps(spec["banned_elements"], ensure_ascii=False), ts,
        ),
    )
    con.execute("UPDATE projects SET updated_at=? WHERE id=?", (ts, project_id))
    return _decorate(project_id, spec, True, ts)


class SpecPayload(BaseModel):
    aspect_ratio: str | None = None
    width: int | None = Field(default=None, ge=MIN_SIDE, le=MAX_SIDE)
    height: int | None = Field(default=None, ge=MIN_SIDE, le=MAX_SIDE)
    fps: int | None = Field(default=None, ge=8, le=60)
    target_duration_sec: float | None = Field(default=None, ge=0, le=MAX_TARGET_SEC)
    avg_shot_duration_sec: float | None = Field(default=None, ge=0, le=MAX_SHOT_LEN)
    # 允许直接传多行文本（页面里的 textarea 就是这个形状），统一在 _clean_banned 里拆。
    banned_elements: str | list[str] | None = None


@router.get("/{project_id}/spec")
def get_project_spec(project_id: str) -> dict[str, Any]:
    with connect() as con:
        if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "项目不存在：" + project_id)
        return load_spec(con, project_id)


@router.put("/{project_id}/spec")
def put_project_spec(project_id: str, body: SpecPayload) -> dict[str, Any]:
    payload = {k: v for k, v in body.model_dump().items() if v is not None}
    with connect() as con:
        if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "项目不存在：" + project_id)
        return save_spec(con, project_id, payload)
