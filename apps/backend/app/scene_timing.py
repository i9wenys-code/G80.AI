"""场次时间分配（D4）：让「这一集每场占多少秒」成为可读可算的一段文字。

为什么不做成逐场结构：
导演卡现在是「整卡一个 payload + 一个指纹」，改一场要重封整卡，但换来的是一条
人能一眼读完的本集节奏说明。把卡拆成逐场结构，指纹会变成「逐场重封」，复杂度上去了，
收益只是省几十个字。折中做法：在卡里加一段格式固定的场次表——
    第1场 咖啡馆相遇 | 0:00 | 0:45
解析得回来，程序能算每场预算，人也照样能读、能改。

这段文字不参与剧本指纹（`script_hash` 只看剧本与资产引用），所以补填场次时间
不会让已确认的导演卡变「过期」；但如果卡已确认，改动仍会走一次变更预览，
因为它改变了拍摄计划。
"""
from __future__ import annotations

import re
from typing import Any

# 场次 | 起点 | 终点。分隔符接受半角/全角竖线与制表符，逗号也认。
_SPLIT = re.compile(r"\s*[|｜\t]\s*")
_TIME = re.compile(
    r"^(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,2}):(?P<s>\d{1,2}(?:\.\d+)?)$"
    r"|^(?P<sec>\d{1,4}(?:\.\d+)?)\s*(?:s|秒)?$"
)
MAX_SCENES = 60
MAX_SCENE_NAME = 60


def parse_time(text: Any) -> float | None:
    """`45` / `45s` / `45秒` / `0:45` / `1:02:03` 都读成秒；读不出返回 None。"""
    value = str(text or "").strip()
    if not value:
        return None
    match = _TIME.match(value)
    if not match:
        return None
    if match.group("sec") is not None:
        return round(float(match.group("sec")), 3)
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m"))
    seconds = float(match.group("s"))
    if minutes > 59 or seconds >= 60:
        return None
    return round(hours * 3600 + minutes * 60 + seconds, 3)


def format_time(seconds: float) -> str:
    total = max(0.0, float(seconds or 0))
    minutes, sec = divmod(int(round(total)), 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def parse(text: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """把卡里的场次表解析成行；行的毛病逐条报出来，不静默丢行。"""
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for line_no, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        parts = [p for p in _SPLIT.split(line) if p != ""]
        if len(parts) < 3:
            # 允许「场次名 | 时长」，起点接着上一场
            if len(parts) == 2 and parse_time(parts[1]) is not None:
                start = rows[-1]["end_sec"] if rows else 0.0
                end = round(start + float(parse_time(parts[1]) or 0), 3)
                parts = [parts[0], format_time(start), format_time(end)]
            else:
                errors.append(f"第 {line_no} 行「{line}」格式不对，应为「场次 | 起点 | 终点」。")
                continue
        name = parts[0].strip()[:MAX_SCENE_NAME] or f"第{len(rows) + 1}场"
        start, end = parse_time(parts[1]), parse_time(parts[2])
        if start is None or end is None:
            errors.append(f"第 {line_no} 行「{line}」的时间读不出，请写 0:45 或 45 这样的形式。")
            continue
        if end <= start:
            errors.append(f"第 {line_no} 行「{name}」终点 {format_time(end)} 不晚于起点 {format_time(start)}。")
            continue
        rows.append({"scene": name, "start_sec": start, "end_sec": end,
                     "duration_sec": round(end - start, 3)})
        if len(rows) > MAX_SCENES:
            errors.append(f"场次超过 {MAX_SCENES} 条，请合并或精简。")
            break
    return rows, errors


def format_rows(rows: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"{str(r.get('scene') or '').strip()} | {format_time(r.get('start_sec') or 0)}"
        f" | {format_time(r.get('end_sec') or 0)}" for r in rows
    )


def analyze(rows: list[dict[str, Any]], target_sec: float = 0) -> list[str]:
    """能提前发现的问题：空档、重叠、起点不在零、总长对不上目标时长。"""
    warnings: list[str] = []
    ordered = sorted(rows, key=lambda r: r["start_sec"])
    if ordered and ordered[0]["start_sec"] > 0:
        warnings.append(f"第一场从 {format_time(ordered[0]['start_sec'])} 开始，前面 "
                        f"{format_time(ordered[0]['start_sec'])} 没有安排内容。")
    for prev, cur in zip(ordered, ordered[1:]):
        if cur["start_sec"] < prev["end_sec"]:
            warnings.append(f"「{prev['scene']}」在 {format_time(prev['end_sec'])} 结束，"
                            f"「{cur['scene']}」却从 {format_time(cur['start_sec'])} 开始，两场重叠了。")
        elif cur["start_sec"] > prev["end_sec"]:
            warnings.append(f"「{prev['scene']}」到「{cur['scene']}」之间有 "
                            f"{format_time(cur['start_sec'] - prev['end_sec'])} 空档。")
    total = round(sum(r["duration_sec"] for r in rows), 3)
    if target_sec and rows and abs(total - target_sec) > 0.5:
        diff = total - target_sec
        warnings.append(f"各场合计 {format_time(total)}，与项目目标时长 {format_time(target_sec)} "
                        f"{'多' if diff > 0 else '少'} {format_time(abs(diff))}。")
    return warnings


def analyze_text(text: Any, target_sec: float = 0) -> dict[str, Any]:
    rows, errors = parse(text)
    total = round(sum(r["duration_sec"] for r in rows), 3)
    return {
        "rows": rows, "errors": errors, "warnings": analyze(rows, target_sec),
        "total_sec": total, "total": format_time(total),
        "target_duration_sec": float(target_sec or 0),
        "empty_note": "" if rows else "还没填场次时间；可以先写「第1场 | 0:00 | 0:45」这样一行。",
    }
