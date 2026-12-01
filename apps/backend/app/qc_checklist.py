"""质检清单（D3）：把制作手册里的 24 个检查项落成可逐项打勾的表。

为什么要有这张表：
- 现在质检报告是自由结构，问题项是自由文本 + UUID。人和标准之间没有桥，
  审片全靠人肉记「这条改过没有」。
- 模板给每一行一个编号（QCF-CONT-01），修改单填编号就能反查「谁提的、对应哪条标准、
  修完没有」。这份模块就是那个编号体系。

设计取舍：
- 清单是**标准**，结果才是**证据**。判定结果存 `qc_checklist_results`，
  一项一条，同一镜头同一项只保留最新判定（按项目+分集+镜头+编号唯一）。
- 判「不通过」可以直接建返工工单，工单号回写到结果行，任务中心能对上。
- 清单项本身由代码维护：每次启动 upsert，改了通过标准立即生效，不需要迁移。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException

from app.main import connect, now

router = APIRouter(prefix="/api/v1/quality/checklist", tags=["qc-checklist"])

VERDICTS = ("pass", "fail", "na")
VERDICT_LABELS = {"pass": "通过", "fail": "不通过", "na": "不适用"}
STAGE_LABELS = {"trial": "06 代表镜头试拍", "final": "08 成片审看"}

# code, stage, dimension, title, pass criteria, common failure modes, default severity, applies_to
_L = Literal["pass", "fail", "na"]
ITEMS: list[tuple[str, str, str, str, str, list[str], str, str]] = [
    # ---- 06 代表镜头试拍：5 个维度 × 2 项 ----
    ("QCT-CHAR-01", "trial", "人物一致性", "角色脸与定妆图一致",
     "与已锁定定妆图（同版本）对比：脸型、五官比例、发型可辨识为同一人，不出现换脸感",
     ["换脸：同一角色相邻镜像两个人", "脸被参考图里没有的元素带偏（眼镜、伤疤）"], "critical", "shot"),
    ("QCT-CHAR-02", "trial", "人物一致性", "服装发型与资产版本一致",
     "服装款式、颜色、发型与绑定资产的版本快照一致；允许剧情明确写出的更换",
     ["服装颜色在相邻镜之间漂移", "配饰（手表、耳环）时有时无"], "high", "shot"),
    ("QCT-STYLE-01", "trial", "风格统一", "画风与整集风格参考一致",
     "写实度、镜头语言、色彩倾向与风格参考资产一致，不出现动画感或过度磨皮",
     ["一镜写实一镜像插画", "手机般的高饱和与过曝"], "high", "shot"),
    ("QCT-STYLE-02", "trial", "风格统一", "光线与色温符合场景设定",
     "主光方向、色温与场景设定（如「下午斜阳，暖黄，主光来自左侧窗户」）一致",
     ["夜戏却亮如白天", "主光方向在正反打之间跳变"], "medium", "shot"),
    ("QCT-TECH-01", "trial", "画面技术质量", "无字幕、水印与文字乱码",
     "画面内不应出现模型生成的字幕、水印、logo 或不可读乱码文字；剧情需要的文字需清晰可读",
     ["画面顶部出现平假名或符号串", "角落有模型水印"], "critical", "shot"),
    ("QCT-TECH-02", "trial", "画面技术质量", "分辨率与画幅符合交付规格",
     "分辨率、画幅比例、帧率与本项目「出片规格」一致（默认 9:16 / 768×1280 / 24fps）",
     ["输出 16:9 却要竖屏交付", "帧率不符导致后期卡顿"], "high", "shot"),
    ("QCT-MOTION-01", "trial", "动作与运镜", "主体动作可读、无肢体畸变",
     "画面主体动作完整可读，手指、手臂、腿部关节数量与形态正常；不出现多指、残指、断肢",
     ["递东西的手多出一根指头", "快速动作出现拖影粘连"], "critical", "shot"),
    ("QCT-MOTION-02", "trial", "动作与运镜", "运镜符合分镜且不穿帮",
     "运镜方向与幅度符合分镜的运镜设定，推拉摇移过程中不穿模、不穿墙、不出现摄影机穿过场景",
     ["推进时穿进人物身体", "横移露出布景背面"], "medium", "shot"),
    ("QCT-DIR-01", "trial", "导演确认", "表演与导演卡一致",
     "人物动机、情绪走向、关键转折与导演卡描述一致，表演可执行而非空镜等待",
     ["情绪走反（该克制演成崩溃）", "镜头没有承载导演卡要的信息点"], "high", "shot"),
    ("QCT-DIR-02", "trial", "导演确认", "导演签字确认可批量",
     "导演/主创看过代表镜头后明确同意按此参数批量生产，且签字记录在案",
     ["口头同意但无人落字", "参数改过却没有重新确认"], "critical", "shot"),
    # ---- 08 成片审看：4 个维度，共 14 项 ----
    ("QCF-CONT-01", "final", "跨镜头连贯性", "同一角色跨镜外观一致",
     "同一角色在不同镜头间脸、发型、服装保持一致；剧情时间点不同时才允许差异",
     ["上一镜短发下一镜长发", "同一场戏两件不同外套"], "critical", "shot"),
    ("QCF-CONT-02", "final", "跨镜头连贯性", "场景空间关系不跳",
     "门窗位置、家具布局、人物站位在正反打之间保持可推断的一致",
     ["反打后人坐到桌子另一侧", "窗外景色从街道变树林"], "high", "shot"),
    ("QCF-CONT-03", "final", "跨镜头连贯性", "道具状态与剧情时间线一致",
     "关键道具（信件、照片、手机）的开合、新旧、位置与剧情进度一致",
     ["已拆开的信封下一镜又是封好的", "十年前的照片还是崭新的"], "high", "shot"),
    ("QCF-CONT-04", "final", "跨镜头连贯性", "轴线与画面方向不越轴",
     "对话双方视线方向成立，不出现越轴造成的「两人都看向同侧」",
     ["正反打两人都朝左看", "行走方向在剪辑点反转"], "medium", "shot"),
    ("QCF-DETAIL-01", "final", "细节穿帮", "无多指、残指、断肢",
     "所有可见手部、肢体关节数量与形态正常；握持物体的接触关系合理",
     ["握杯子的手指穿过杯壁", "远景人物缺一条腿"], "critical", "shot"),
    ("QCF-DETAIL-02", "final", "细节穿帮", "无背景蠕动与人物重影",
     "背景元素稳定，不出现纹理蠕动、物体缓慢漂移、人物重影或多余的人",
     ["墙纸纹路像水波一样抖", "画面边缘出现半个人"], "high", "shot"),
    ("QCF-DETAIL-03", "final", "细节穿帮", "无文字水印与 logo 乱码",
     "成片画面内无模型水印、无乱码文字、无凭空出现的品牌 logo",
     ["衣角出现乱码英文", "右下角模型水印"], "critical", "shot"),
    ("QCF-EDIT-01", "final", "叙事节奏与剪辑", "镜头顺序与分镜一致",
     "成片镜头顺序与已确认分镜一致；有改动需有导演确认记录",
     ["关键转折镜被挪到后面", "漏掉一镜导致剧情断裂"], "high", "episode"),
    ("QCF-EDIT-02", "final", "叙事节奏与剪辑", "无黑帧、闪帧与重复帧",
     "整片无异常黑帧、单帧闪烁、重复帧造成的卡顿；剪辑点干净",
     ["转场处闪一帧黑屏", "同一帧重复三秒像卡住"], "critical", "episode"),
    ("QCF-EDIT-03", "final", "叙事节奏与剪辑", "时长与节奏符合导演卡",
     "总时长与节奏符合导演卡与项目规格；单镜不因时长不足显得仓促",
     ["一集不到约定时长", "关键情绪镜只给了两秒"], "medium", "episode"),
    ("QCF-AV-01", "final", "音画与字幕", "对白与口型对齐",
     "对白起止与口型开合同步；不出现声音先说人后动",
     ["台词说完嘴还在动", "整段口型对不上配音"], "critical", "shot"),
    ("QCF-AV-02", "final", "音画与字幕", "字幕与台词一致无错字",
     "字幕文本与听到的台词逐句一致，无错别字、无错行、无超出安全区",
     ["字幕把角色名写错", "字幕超出画面被裁切"], "high", "episode"),
    ("QCF-AV-03", "final", "音画与字幕", "响度稳定无爆音无静音段",
     "全片响度稳定，无爆音削波，也不应有非剧情需要的整段静音",
     ["高潮处爆音", "中间十秒完全无声"], "high", "episode"),
    ("QCF-AV-04", "final", "音画与字幕", "音效配乐不盖对白",
     "背景音乐与音效不淹没对白，对白清晰可辨",
     ["BGM 盖住关键台词", "音效把结尾悬念压掉"], "medium", "episode"),
]

assert len(ITEMS) == 24, "清单必须正好 24 项（06 十项 + 08 十四项）"

_COLS = ("code", "stage", "dimension", "title", "pass_criteria", "pitfalls", "severity", "applies_to")


def init_tables() -> None:
    with connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS qc_checklist_items(
              code TEXT PRIMARY KEY, stage TEXT NOT NULL, dimension TEXT NOT NULL,
              title TEXT NOT NULL, pass_criteria TEXT NOT NULL, pitfalls TEXT NOT NULL,
              severity TEXT NOT NULL, applies_to TEXT NOT NULL, sort INTEGER NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS qc_checklist_results(
              id TEXT PRIMARY KEY, project_id TEXT NOT NULL, review_id TEXT,
              episode TEXT NOT NULL DEFAULT '', shot_uid TEXT NOT NULL DEFAULT '',
              shot_code TEXT NOT NULL DEFAULT '', item_code TEXT NOT NULL,
              verdict TEXT NOT NULL, note TEXT DEFAULT '', task_id TEXT,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(project_id, episode, shot_uid, item_code)
            );
            CREATE INDEX IF NOT EXISTS idx_qc_results_item ON qc_checklist_results(project_id, item_code);
            """
        )
        ts = now()
        # 清单由代码维护：通过标准改了就立刻生效，不需要写迁移脚本。
        for sort, row in enumerate(ITEMS, 1):
            code, stage, dim, title, criteria, pitfalls, severity, applies = row
            con.execute(
                "INSERT INTO qc_checklist_items(code,stage,dimension,title,pass_criteria,pitfalls,"
                "severity,applies_to,sort,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(code) DO UPDATE SET stage=excluded.stage, dimension=excluded.dimension,"
                " title=excluded.title, pass_criteria=excluded.pass_criteria, pitfalls=excluded.pitfalls,"
                " severity=excluded.severity, applies_to=excluded.applies_to, sort=excluded.sort,"
                " updated_at=excluded.updated_at",
                (code, stage, dim, title, criteria,
                 json.dumps(pitfalls, ensure_ascii=False), severity, applies, sort, ts),
            )


init_tables()


def _item_rows(con, stage: str | None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM qc_checklist_items"
    params: list[Any] = []
    if stage:
        sql += " WHERE stage=?"
        params.append(stage)
    sql += " ORDER BY sort"
    return [
        {"code": r["code"], "stage": r["stage"], "dimension": r["dimension"], "title": r["title"],
         "pass_criteria": r["pass_criteria"], "pitfalls": json.loads(r["pitfalls"] or "[]"),
         "severity": r["severity"], "applies_to": r["applies_to"], "sort": r["sort"]}
        for r in con.execute(sql, params)
    ]


def _require_project(con, project_id: str) -> None:
    from app.project_access import ensure_active
    ensure_active(con, project_id)
    if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise HTTPException(404, "项目不存在：" + project_id)


def summarize(results: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    """按维度汇总：哪个维度最容易翻车、还剩几项没判，一眼看到。"""
    by_code = {i["code"]: i for i in items}
    dims: dict[str, dict[str, Any]] = {}
    for item in items:
        dims.setdefault(f"{item['stage']}·{item['dimension']}", {
            "stage": item["stage"], "dimension": item["dimension"], "total": 0,
            "pass": 0, "fail": 0, "na": 0, "undecided": 0})
        dims[f"{item['stage']}·{item['dimension']}"]["total"] += 1
    decided: dict[str, str] = {}
    for row in results:
        item = by_code.get(row["item_code"])
        if not item:
            continue
        key = f"{item['stage']}·{item['dimension']}"
        dims[key][row["verdict"]] = dims[key].get(row["verdict"], 0) + 1
        decided[row["item_code"]] = row["verdict"]
    for key, dim in dims.items():
        dim["undecided"] = dim["total"] - dim["pass"] - dim["fail"] - dim["na"]
    totals = {v: sum(1 for r in results if r["verdict"] == v) for v in VERDICTS}
    totals["undecided"] = len(items) - len(decided)
    totals["total"] = len(items)
    return {"dimensions": list(dims.values()), "totals": totals,
            "empty_note": "还没开始判定" if not results else ""}


def _result_view(row: Any, item: dict[str, Any] | None) -> dict[str, Any]:
    data = {
        "id": row["id"], "project_id": row["project_id"], "review_id": row["review_id"],
        "episode": row["episode"], "shot_uid": row["shot_uid"], "shot_code": row["shot_code"],
        "item_code": row["item_code"], "verdict": row["verdict"], "note": row["note"],
        "task_id": row["task_id"], "updated_at": row["updated_at"],
        "verdict_label": VERDICT_LABELS.get(row["verdict"], row["verdict"]),
    }
    if item:
        data.update({"title": item["title"], "dimension": item["dimension"],
                     "stage": item["stage"], "severity": item["severity"],
                     "pass_criteria": item["pass_criteria"], "pitfalls": item["pitfalls"]})
    return data


@router.get("")
def list_checklist(stage: str | None = None):
    """清单本体。stage=trial 只要试拍十项，final 只要成片十四项。"""
    if stage and stage not in STAGE_LABELS:
        raise HTTPException(400, "stage 只能是 " + " / ".join(STAGE_LABELS))
    with connect() as con:
        items = _item_rows(con, stage)
    stages = [{"id": k, "label": v} for k, v in STAGE_LABELS.items()]
    return {"items": items, "count": len(items), "stages": stages,
            "verdicts": [{"id": k, "label": v} for k, v in VERDICT_LABELS.items()]}


@router.get("/results")
def list_results(project_id: str, episode: str = "", shot_uid: str = "",
                 item_code: str = "", review_id: str = "", stage: str = ""):
    """某项目（某集/某镜）的判定结果。item_code 可反查：这一项在哪些镜头翻过车。"""
    with connect() as con:
        _require_project(con, project_id)
        sql = "SELECT * FROM qc_checklist_results WHERE project_id=?"
        params: list[Any] = [project_id]
        for column, value in (("episode", episode), ("shot_uid", shot_uid),
                              ("item_code", item_code), ("review_id", review_id)):
            if value:
                sql += f" AND {column}=?"
                params.append(value)
        sql += " ORDER BY updated_at DESC"
        rows = list(con.execute(sql, params))
        items = {i["code"]: i for i in _item_rows(con, stage or None)}
    results = [_result_view(r, items.get(r["item_code"])) for r in rows]
    if stage:
        results = [r for r in results if r["item_code"] in items]
    return {"items": results, "count": len(results), "summary": summarize(results, list(items.values()))}


@router.put("/results")
def upsert_result(body: dict[str, Any]):
    """记一条判定。判定不是「打分」，是「这一项按这张标准过没过」。"""
    project_id = str(body.get("project_id") or "").strip()
    item_code = str(body.get("item_code") or "").strip()
    verdict = str(body.get("verdict") or "").strip()
    if not project_id:
        raise HTTPException(400, "project_id 不能为空")
    if verdict not in VERDICTS:
        raise HTTPException(400, "verdict 只能是 " + " / ".join(VERDICTS))
    episode = str(body.get("episode") or "").strip()[:120]
    shot_uid = str(body.get("shot_uid") or "").strip()[:60]
    shot_code = str(body.get("shot_code") or "").strip()[:60]
    note = str(body.get("note") or "").strip()[:2000]
    review_id = str(body.get("review_id") or "").strip() or None
    with connect() as con:
        _require_project(con, project_id)
        item = con.execute("SELECT * FROM qc_checklist_items WHERE code=?", (item_code,)).fetchone()
        if not item:
            raise HTTPException(404, "没有这个检查项：" + item_code)
        if item["applies_to"] == "shot" and not (shot_uid or shot_code):
            raise HTTPException(
                400, f"{item_code} 是按镜头判定的，请说明是哪一镜（shot_uid 或 shot_code）。")
        if verdict == "fail" and not note:
            # 判不通过必须写清哪儿不对，否则返工时没人知道要改什么。
            raise HTTPException(400, "判「不通过」需要写一句问题描述，返工单会用它当指令。")
        ts = now()
        existing = con.execute(
            "SELECT * FROM qc_checklist_results WHERE project_id=? AND episode=? AND shot_uid=?"
            " AND item_code=?", (project_id, episode, shot_uid, item_code)).fetchone()
        if existing:
            con.execute(
                "UPDATE qc_checklist_results SET verdict=?, note=?, shot_code=?, review_id=COALESCE(?,review_id),"
                " updated_at=? WHERE id=?",
                (verdict, note, shot_code, review_id, ts, existing["id"]))
            rid = existing["id"]
        else:
            rid = str(uuid.uuid4())
            con.execute(
                "INSERT INTO qc_checklist_results(id,project_id,review_id,episode,shot_uid,shot_code,"
                "item_code,verdict,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (rid, project_id, review_id, episode, shot_uid, shot_code, item_code, verdict,
                 note, ts, ts))
        row = con.execute("SELECT * FROM qc_checklist_results WHERE id=?", (rid,)).fetchone()
        items = _item_rows(con, None)
        results = [_result_view(r, {i["code"]: i for i in items}.get(r["item_code"]))
                   for r in con.execute("SELECT * FROM qc_checklist_results WHERE project_id=?",
                                        (project_id,))]
    return {"status": "ok", "result": _result_view(row, {i["code"]: i for i in items}.get(item_code)),
            "summary": summarize(results, items)}


@router.post("/results/{result_id}/rework")
def create_rework(result_id: str, body: dict[str, Any] | None = None):
    """不通过 → 建人工返工工单，指令带上检查项编号与通过标准，修的人知道对什么标准。"""
    body = body or {}
    with connect() as con:
        row = con.execute("SELECT * FROM qc_checklist_results WHERE id=?", (result_id,)).fetchone()
        if not row:
            raise HTTPException(404, "没有这条判定记录。")
        if row["verdict"] != "fail":
            raise HTTPException(400, "只有判「不通过」的检查项才能建返工工单。")
        item = con.execute("SELECT * FROM qc_checklist_items WHERE code=?", (row["item_code"],)).fetchone()
        tid = str(uuid.uuid4())
        ts = now()
        instruction = str(body.get("suggestion") or row["note"] or item["title"]).strip()
        payload = {
            "source": "qc_checklist", "project_id": row["project_id"],
            "item_code": item["code"], "item_title": item["title"],
            "dimension": item["dimension"], "stage": item["stage"], "severity": item["severity"],
            "pass_criteria": item["pass_criteria"],
            "shot_uid": row["shot_uid"], "shot_code": row["shot_code"], "episode": row["episode"],
            "problem": row["note"], "rework_instruction": instruction,
            "requires_human_action": True,
        }
        con.execute(
            "INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (tid, "manual_rework", "planned", "local", json.dumps(payload, ensure_ascii=False), ts, ts))
        con.execute("UPDATE qc_checklist_results SET task_id=?, updated_at=? WHERE id=?",
                    (tid, ts, result_id))
        updated = con.execute("SELECT * FROM qc_checklist_results WHERE id=?", (result_id,)).fetchone()
        view = _result_view(updated, {"title": item["title"], "dimension": item["dimension"],
                                      "stage": item["stage"], "severity": item["severity"],
                                      "pass_criteria": item["pass_criteria"],
                                      "pitfalls": json.loads(item["pitfalls"] or "[]")})
    return {"task_id": tid, "status": "planned", "item_code": view["item_code"],
            "result": view, "message": "已建立人工返工工单；当前不会自动重新生成镜头。"}


@router.get("/progress")
def progress(project_id: str, episode: str = "", stage: str = "final"):
    """这一集还差几项没判、哪几项翻车最多——给「下一个待办」用。"""
    if stage not in STAGE_LABELS:
        raise HTTPException(400, "stage 只能是 " + " / ".join(STAGE_LABELS))
    with connect() as con:
        _require_project(con, project_id)
        items = _item_rows(con, stage)
        sql = "SELECT * FROM qc_checklist_results WHERE project_id=?"
        params: list[Any] = [project_id]
        if episode:
            sql += " AND episode=?"
            params.append(episode)
        rows = list(con.execute(sql, params))
    codes = {i["code"] for i in items}
    results = [_result_view(r, None) for r in rows if r["item_code"] in codes]
    summary = summarize(results, items)
    fails = [r for r in results if r["verdict"] == "fail"]
    return {"stage": stage, "episode": episode, "summary": summary,
            "pending_items": [i["code"] for i in items
                              if i["code"] not in {r["item_code"] for r in results}],
            "open_tasks": [{"item_code": r["item_code"], "shot_code": r["shot_code"],
                            "task_id": r["task_id"]} for r in fails if r["task_id"]],
            "fail_without_task": [{"item_code": r["item_code"], "shot_code": r["shot_code"]}
                                  for r in fails if not r["task_id"]]}
