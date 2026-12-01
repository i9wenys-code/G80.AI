"""第 04 步：剧本资产信息提取。

从已经写进「分集文档」的正文里抽出 角色 / 场景 / 道具 / 视听风格 / 音色与配乐 候选，
并且和项目里已有的资产按名字对回去。只做说得清的事，不调用模型、不写库：

1. 说话人 —— 行首「名字：台词」。剧本里最稳的角色信号就是它；
2. 场次头 —— `1-1 日 内 公司会议室`（也认「场景：公司走廊」），地点、日夜、内外一起带出来；
3. 道具 —— 按内置词表匹配。正文里道具没有统一写法，词表宁可少不可滥；
4. 风格 —— 只认明写的「风格：/影调：/色调：」行，以及少量成词（冷色调、手持、长镜头…），
   不从行文里猜「这部戏是什么风格」；
5. 音频 —— 明写的「配乐：/主题曲：/音色：」行，加上按开口角色推导的「某某·音色」；
   `（声音设计）` 这类现场提示不进资产，单独列成「声音设计提示」供写配乐时参考。

每条候选都带一句正文依据，并打五类标签：重要级、复杂度、一致性、隐私、批量。
标签用于按流程图 Q1→Q2→Q3 算「建议走本地还是云端」，理由一并给出——只是建议，
最终在哪出图仍由人在生成面板里选；模型没配好时这里会照实说，不假装云端可用。

已经生成的「AI 故事分析」（story_analyses）只用来给角色补身份与性格，
不会因此凭空多出剧本里没有的角色。建立资产要人点一下，编号沿用
project_files.code_for（角色 CH / 场景 SC / 道具 PR / 风格 ST / 音频 AU），与手工建的资产同一套规则。
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.main import connect, now

router = APIRouter(prefix="/api/v1/projects/{project_id}/asset-candidates", tags=["asset-extract"])

# 「名字：」前面这些不是人物，是剧本正文里的普通标签。
NOT_NAMES = {
    "本集目标", "主要场景", "结尾钩子", "核心冲突", "人物", "角色", "场景", "道具", "时间",
    "地点", "旁白", "画外音", "字幕", "音效", "音乐", "注", "备注", "说明", "目标", "注意",
    "提示", "镜头", "特写", "内景", "外景", "日", "夜",
    "风格", "影调", "色调", "画风", "视听", "配乐", "主题曲", "插曲", "音色", "配音", "声音设计",
}
SPEAKER = re.compile(r"^\s*([^\s：:（）()\[\]【】{}\"'，。、；;？！“”]{1,8})\s*[：:]\s*(\S.*)$")
SCENE_CODE = re.compile(r"^\s*(\d+(?:\s*[-—–_]\s*\d+)+)\s*(.*)$")
SCENE_NAMED = re.compile(r"^\s*(?:场景|地点)\s*[：:]\s*(\S.*)$")
TIME_WORDS = ("凌晨", "清晨", "早晨", "早上", "上午", "中午", "午后", "下午", "傍晚", "黄昏", "夜", "晚", "日", "晨", "昏")
# 道具词表：两字以上、具体、短剧里真会反复出现的东西。单字（信/伞/笔/药/花/箱）一律不收，
# 会跟「一封信」「一把伞」这类量词和别的词撞上，宁可漏也不塞噪声。
PROP_WORDS = (
    "旧照片", "照片墙", "照片", "手机", "钥匙", "雨伞", "书信", "信封", "戒指", "合同", "文件夹",
    "文件", "笔记本", "电脑", "翻页笔", "耳机", "酒杯", "水杯", "茶杯", "咖啡", "花束", "车票",
    "机票", "身份证", "工牌", "镜子", "口红", "香水", "药瓶", "病历", "蛋糕", "礼物", "行李箱",
    "门牌", "手表", "项链", "围巾", "外套", "校服", "西装", "门卡", "录音笔", "相机", "话筒",
    "账本", "存折", "银行卡", "红包", "请柬", "婚戒", "雨衣", "日记本", "毕业照", "录取通知书",
)
# 正文里出现这些词不代表违规，只代表「这段素材要不要上云得先想一下」。
PRIVACY_WORDS = ("身份证", "手机号", "家庭住址", "真实姓名", "护照号", "银行卡号", "病历", "真人")

# 视听风格：只认色温、影调、光线这类「整部戏共用」的词，单字与泛词（美、好、高级）不收。
# 运镜（慢推 / 手持 / 空镜）故意不收——那是分镜逐镜的事，不是可复用资产，收了会把每个镜头都当风格。
STYLE_WORDS = (
    "冷色调", "暖色调", "低饱和", "高对比", "胶片感", "复古", "霓虹", "黑白", "浅景深",
    "硬光", "柔光", "自然光", "逆光", "侧逆光", "顶光", "环境光", "月光", "夕阳", "雨夜", "雪夜",
)
STYLE_NAMED = re.compile(r"^\s*(?:风格|影调|色调|画风|视听风格|影像风格)\s*[：:]\s*(\S.*)$")
AUDIO_NAMED = re.compile(r"^\s*(?:配乐|主题曲|插曲|片尾曲|BGM|音色|配音)\s*[：:]\s*(\S.*)$")
AUDIO_CUE = re.compile(r"[（(]\s*(声音设计|音效|配乐|音乐|旁白|画外音)\s*[)）]\s*([^。，；\n]+)")

KIND_LABEL = {"character": "角色", "scene": "场景", "prop": "道具", "wardrobe": "服装",
              "style": "风格", "audio": "音频"}
KIND_ORDER = {"character": 0, "scene": 1, "prop": 2, "style": 3, "audio": 4}


def _project(con: Any, pid: str) -> dict[str, Any]:
    from app.project_access import ensure_active

    ensure_active(con, pid)
    row = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在。")
    return dict(row)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[。！？\n]+", text) if part.strip()]


def _evidence(sentences: list[str], needle: str, limit: int = 48) -> str:
    for line in sentences:
        if needle in line:
            line = line.strip()
            return line[:limit] + ("…" if len(line) > limit else "")
    return ""


def _episodes(con: Any, pid: str) -> list[dict[str, Any]]:
    return [dict(r) for r in con.execute(
        "SELECT episode_no,title,plot,script FROM project_file_episodes WHERE project_id=? ORDER BY episode_no", (pid,)
    )]


def _scene_from_head(rest: str) -> tuple[str, str]:
    """把场次头后半截拆成「地点」和「日夜内外」。拆不出来就整句当地点，不猜。"""
    tokens = [t for t in re.split(r"[\s　]+", rest.strip()) if t]
    time_of_day = next((t for t in tokens if t in TIME_WORDS), "")
    indoor = next((t for t in tokens if t in ("内", "外", "内外")), "")
    place = " ".join(t for t in tokens if t not in (time_of_day, indoor)) or rest.strip()
    return place, " ".join(x for x in (time_of_day, indoor) if x)


def _count_terms(text: str, words: tuple[str, ...]) -> dict[str, int]:
    """长词优先匹配，匹配过的片段挖掉，避免「旧照片」和「照片」被数两遍。"""
    counts: dict[str, int] = {}
    rest = text
    for word in sorted(words, key=len, reverse=True):
        hits = rest.count(word)
        if hits:
            counts[word] = counts.get(word, 0) + hits
            rest = rest.replace(word, "\u0000" * len(word))
    return counts


def _latest_analysis(con: Any, pid: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT model,status,result_json,created_at FROM story_analyses WHERE project_id=? AND status='ok' "
        "ORDER BY created_at DESC LIMIT 1", (pid,)
    ).fetchone()
    if not row or not row["result_json"]:
        return None
    try:
        result = json.loads(row["result_json"])
    except (TypeError, ValueError):
        return None
    characters = [c for c in (result.get("characters") or []) if isinstance(c, dict) and c.get("name")]
    return {"model": row["model"], "created_at": row["created_at"], "characters": characters,
            "summary": result.get("summary") or ""}


def _existing(con: Any, pid: str) -> dict[str, dict[str, Any]]:
    rows = con.execute(
        "SELECT a.id,a.name,a.asset_type,a.status,COALESCE(c.code,'') AS code FROM visual_assets a "
        "LEFT JOIN project_file_asset_codes c ON c.asset_id=a.id AND c.project_id=? "
        "WHERE a.project_id=? AND a.status<>'archived' ORDER BY a.created_at", (pid, pid)
    )
    return {r["name"].strip(): {"id": r["id"], "code": r["code"], "status": r["status"],
                               "asset_type": r["asset_type"]} for r in rows}


def _registry(con: Any) -> dict[str, Any]:
    """生成池实况：只读 model_registry 的现状，不在这里改任何状态。
    模型中心的状态是「上次真实测试的结果」，所以这里说的是「上次测过什么」，不是「现在一定能跑」。"""
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT id,name,modality,execution_mode,status,enabled FROM model_registry")]
    except Exception:
        return {"local_ready": [], "cloud_ready": [], "cloud_enabled": [], "notes": []}
    local_ready = [r["id"] for r in rows if r["execution_mode"] == "local" and str(r["status"]).startswith("READY")]
    cloud_ready = [r["id"] for r in rows if r["execution_mode"] == "cloud" and str(r["status"]).startswith("READY")]
    cloud_enabled = [r["id"] for r in rows if r["execution_mode"] == "cloud" and r["enabled"]]
    notes = []
    if local_ready:
        notes.append("本地已就绪（上次测试通过）：" + "、".join(local_ready) + "。")
    else:
        notes.append("本地还没有测试通过的模型：先在工作台启动 ComfyUI，在模型中心跑一次测试。")
    if cloud_ready:
        notes.append("云端已就绪：" + "、".join(cloud_ready) + "。")
    elif cloud_enabled:
        notes.append("云端模型都还没测试通过（" + "、".join(cloud_enabled) +
                     "）：先填 API Key 并在模型中心测试，通过前建议先走本地或手工出图。")
    else:
        notes.append("云端池还是空的：需要先在模型中心登记云端模型并填 API Key。")
    return {"local_ready": local_ready, "cloud_ready": cloud_ready, "cloud_enabled": cloud_enabled, "notes": notes}


def _tags(slot: dict[str, Any], private: bool) -> dict[str, Any]:
    """五类标签 + 分流建议。规则照流程图 Q1→Q2→Q3，命中即停，理由写进 route_reason。"""
    kind, m = slot["kind"], slot["mentions"]
    hint = str(slot.get("importance_hint") or "")
    if hint:
        importance = hint
    elif kind == "character":
        importance = "主角" if (m >= 5 or len(slot["episodes"]) >= 3) else ("配角" if m >= 2 else "待确认")
    elif kind == "scene":
        importance = "主场景" if m >= 2 else "场景"
    elif kind == "prop":
        importance = "关键道具" if m >= 2 else "道具"
    elif kind == "style":
        importance = "关键风格"
    else:
        importance = "音频"

    if kind == "character":
        consistency = "高"
        complexity = "高" if m >= 10 else ("中" if m >= 3 else "简")
    elif kind == "scene":
        consistency = "高"
        complexity = "高" if m >= 3 else "中"
    elif kind == "prop":
        consistency = "中"
        complexity = "中" if m >= 2 else "简"
    elif kind == "style":
        consistency, complexity = "中", "中"
    else:
        consistency, complexity = ("高" if importance.startswith("主角") else "中"), "中"

    batch = "批量" if (consistency == "低" or (kind in ("scene", "prop") and m < 2)) else "单张"

    if private:
        route, reason = "local", "Q1 隐私合规：含真人/敏感信息，强制本地"
    elif importance in ("主角", "主场景", "关键风格") or m >= 5:
        route, reason = "cloud", "Q2 重要级与一致性：主角 / 主场景 / 关键风格，云端优先"
    elif complexity == "高":
        route, reason = "cloud", "Q3 复杂度与画质：高复杂度，云端优先"
    else:
        route, reason = "local", "Q3 未命中：背景 / 草案 / 占位类，默认本地"

    # 音色 / 配乐不经过图像模型：换一套说法，别让人以为「云端」指的是出图。
    if kind == "audio" and not private:
        voice = "音色" in slot["name"]
        if route == "cloud":
            reason = ("Q2 主角音色：云端音色库更全，同一把声音反复出现时更稳" if voice
                      else "Q2 关键配乐：主题旋律反复出现，先定一版存下来")
        else:
            reason = ("Q3 未命中：配角 / 环境音，本地配音够用" if voice
                      else "Q3 未命中：一次性配乐，本地素材或现成曲库即可")

    return {"importance": importance, "consistency": consistency, "complexity": complexity,
            "privacy": private, "batch": batch, "route": route, "route_reason": reason}


def candidates(con: Any, pid: str) -> dict[str, Any]:
    """第 04 步的全部结果。workspace() 也读它当证据行，所以保持只读、可重复调用。"""
    episodes = _episodes(con, pid)
    analysis = _latest_analysis(con, pid)
    existing = _existing(con, pid)

    characters: dict[str, dict[str, Any]] = {}
    scenes: dict[str, dict[str, Any]] = {}
    props: dict[str, dict[str, Any]] = {}
    styles: dict[str, dict[str, Any]] = {}
    audios: dict[str, dict[str, Any]] = {}
    cues: dict[str, dict[str, Any]] = {}

    for ep in episodes:
        number = ep["episode_no"]
        script = ep["script"] or ""
        sentences = _sentences(script)
        for line in script.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            named = SCENE_NAMED.match(stripped)
            if named:
                place = named.group(1).strip()
                slot = scenes.setdefault(place, {"kind": "scene", "name": place, "mentions": 0,
                                                 "episodes": [], "evidence": _evidence(sentences, place), "detail": ""})
                slot["mentions"] += 1
                if number not in slot["episodes"]:
                    slot["episodes"].append(number)
                continue
            code = SCENE_CODE.match(stripped)
            if code and (any(t in code.group(2) for t in ("内", "外")) or any(t in code.group(2) for t in TIME_WORDS)):
                place, when = _scene_from_head(code.group(2))
                if place:
                    slot = scenes.setdefault(place, {"kind": "scene", "name": place, "mentions": 0,
                                                     "episodes": [], "evidence": stripped[:48], "detail": ""})
                    slot["mentions"] += 1
                    if when:
                        # 同一场景出现多次时只记不同的「日/夜 内/外」，否则详情会出现「日 内 · 日 内」
                        parts = [p for p in slot["detail"].split(" · ") if p]
                        if when not in parts:
                            parts.append(when)
                            slot["detail"] = " · ".join(parts)
                    if number not in slot["episodes"]:
                        slot["episodes"].append(number)
                continue
            style = STYLE_NAMED.match(stripped)
            if style:
                value = re.split(r"[。；]", style.group(1).strip())[0][:30]
                if value:
                    slot = styles.setdefault(value, {"kind": "style", "name": value, "mentions": 0,
                                                     "episodes": [], "evidence": stripped[:48], "detail": "剧本明写"})
                    slot["mentions"] += 1
                    if number not in slot["episodes"]:
                        slot["episodes"].append(number)
                continue
            audio = AUDIO_NAMED.match(stripped)
            if audio:
                value = re.split(r"[。；，]", audio.group(1).strip())[0][:30]
                label = stripped.split("：")[0].split(":")[0].strip()
                if value:
                    slot = audios.setdefault(value, {"kind": "audio", "name": value, "mentions": 0,
                                                     "episodes": [], "evidence": stripped[:48], "detail": label})
                    slot["mentions"] += 1
                    if number not in slot["episodes"]:
                        slot["episodes"].append(number)
                continue
            speaker = SPEAKER.match(stripped)
            if speaker:
                name = speaker.group(1).strip()
                if name and name not in NOT_NAMES and not name.endswith(("集", "场", "镜", "幕")):
                    slot = characters.setdefault(name, {"kind": "character", "name": name, "mentions": 0,
                                                        "episodes": [], "evidence": stripped[:48], "detail": ""})
                    slot["mentions"] += 1
                    if number not in slot["episodes"]:
                        slot["episodes"].append(number)

        for word, hits in _count_terms(script, PROP_WORDS).items():
            slot = props.setdefault(word, {"kind": "prop", "name": word, "mentions": 0, "episodes": [],
                                           "evidence": _evidence(sentences, word), "detail": ""})
            slot["mentions"] += hits
            if number not in slot["episodes"]:
                slot["episodes"].append(number)

        for word, hits in _count_terms(script, STYLE_WORDS).items():
            slot = styles.setdefault(word, {"kind": "style", "name": word, "mentions": 0, "episodes": [],
                                            "evidence": _evidence(sentences, word), "detail": "正文反复出现的视觉语言"})
            slot["mentions"] += hits
            if number not in slot["episodes"]:
                slot["episodes"].append(number)

        # 现场声音提示（「（声音设计）环境声短暂抽离」）不是资产，但写配乐时要用，单独收一列。
        for label, text in AUDIO_CUE.findall(script):
            text = text.strip()
            if not text:
                continue
            slot = cues.setdefault(text, {"label": label, "text": text, "episodes": [],
                                          "evidence": _evidence(sentences, text[:12]) or f"（{label}）{text}"})
            if number not in slot["episodes"]:
                slot["episodes"].append(number)

    # 说话人只算「开口的那几次」；正文里被提到的次数补上讲没讲过话的角色（只出现名字也算候选）。
    for name in characters:
        total = sum(len(re.findall(re.escape(name), ep["script"] or "")) for ep in episodes)
        characters[name]["mentions"] = max(total, characters[name]["mentions"])

    # 只在动作行里被写到、从不开口的角色（比如「许念坐在斜对面」）光看说话人找不到。
    # 这里只拿「项目里已经有的资产名」和「AI 分析给过的人名」去正文里对，不从正文瞎猜名字：
    # 认得出来的是自己已经确认过的名字，认得出来的次数也都能指回原句。
    buckets = {"character": characters, "scene": scenes, "prop": props, "audio": audios}
    known = {name: hit["asset_type"] for name, hit in existing.items()}
    if analysis:
        for item in analysis["characters"]:
            known.setdefault(str(item.get("name") or "").strip(), "character")
    for name, kind in known.items():
        bucket = buckets.get(kind)
        if not bucket or not name or name in bucket:
            continue
        hits = [(ep["episode_no"], ep["script"] or "") for ep in episodes if name in (ep["script"] or "")]
        if not hits:
            continue
        total = sum(len(re.findall(re.escape(name), script)) for _, script in hits)
        first = hits[0][1]
        bucket[name] = {"kind": kind, "name": name, "mentions": total,
                        "episodes": sorted({no for no, _ in hits}),
                        "evidence": _evidence(_sentences(first), name), "detail": "",
                        "source": "项目已有资产名称"}

    # AI 故事分析：只给已有角色补身份/性格，不新增剧本里没有的人。
    enriched = set()
    if analysis:
        for item in analysis["characters"]:
            name = str(item.get("name") or "").strip()
            if name in characters:
                characters[name]["detail"] = " · ".join(
                    str(item.get(k) or "").strip() for k in ("identity", "traits") if str(item.get(k) or "").strip()
                )
                enriched.add(name)

    # 音色：主要角色各配一条。剧本一般不会写「音色：」，但配音阶段每个主角都要定音色，
    # 所以这里明说是「推导」而不是「正文里写的」，建不建由人定。
    for name, slot in characters.items():
        if slot["mentions"] >= 5:
            key = f"{name}·音色"
            audios.setdefault(key, {
                "kind": "audio", "name": key, "mentions": slot["mentions"], "episodes": list(slot["episodes"]),
                "evidence": slot["evidence"], "detail": "按角色音色分配，待试听确认",
                "source": "由主要角色推导（剧本未明写音色）", "importance_hint": "主角音色",
            })

    privacy_terms = [w for w in PRIVACY_WORDS if any(w in (ep["script"] or "") for ep in episodes)]
    privacy = []
    for word in privacy_terms:
        hits = sum((ep["script"] or "").count(word) for ep in episodes)
        evidence = next((_evidence(_sentences(ep["script"] or ""), word) for ep in episodes if word in (ep["script"] or "")), "")
        privacy.append({"term": word, "count": hits, "evidence": evidence})

    items: list[dict[str, Any]] = []
    slots = list(characters.values()) + list(scenes.values()) + list(props.values()) \
        + list(styles.values()) + list(audios.values())
    for slot in slots:
        hit = existing.get(slot["name"])
        # 隐私：项目正文里出现敏感词时，角色（真人形象）一律按敏感处理；
        # 其他条目只有自己名字/依据里直接带敏感词才算，避免整页全部标红。
        private = bool(privacy_terms) and (slot["kind"] == "character"
                                           or any(w in (slot["name"] + slot.get("evidence", "")) for w in privacy_terms))
        if slot["kind"] == "audio" and slot.get("source"):
            private = private or any(w in slot["name"] for w in PRIVACY_WORDS)
        items.append({
            **slot,
            "source": slot.get("source") or (
                "剧本正文（说话人）" if slot["kind"] == "character" else
                "剧本正文（场次头）" if slot["kind"] == "scene" else
                "剧本正文（风格/影调）" if slot["kind"] == "style" and slot.get("detail") == "剧本明写" else
                "剧本正文（配乐/音色）" if slot["kind"] == "audio" else
                "内置道具词表" if slot["kind"] == "prop" else "剧本正文（视觉语言）"),
            **_tags(slot, private),
            "existing": hit,
        })
    items.sort(key=lambda x: (KIND_ORDER[x["kind"]], -x["mentions"], x["name"]))

    counts = {k: sum(1 for i in items if i["kind"] == k) for k in KIND_ORDER}
    counts["matched"] = sum(1 for i in items if i["existing"])
    counts["total"] = len(items)
    routes = {
        "local": sum(1 for i in items if i["route"] == "local"),
        "cloud": sum(1 for i in items if i["route"] == "cloud"),
    }
    registry = _registry(con)

    notes = []
    if not episodes:
        notes.append("还没有分集正文：先在「导入与整理」里把剧本写进分集文档，再来提取。")
    elif not any((ep["script"] or "").strip() for ep in episodes):
        notes.append("分集文档里还没有正文：写进正文后提取才有结果。")
    if analysis and enriched:
        notes.append(f"已用最近一次 AI 故事分析（{analysis['model']}）给 {len(enriched)} 个角色补了身份与性格。")
    elif analysis:
        notes.append("最近一次 AI 故事分析里没有能和正文说话人对上的角色，未采用。")
    if counts["matched"]:
        notes.append(f"其中 {counts['matched']} 条在项目里已经有同名资产，不会重复建。")
    if not counts["style"]:
        notes.append("正文里没有写视听风格：可以在项目简介或导演卡里补一句「影调 / 色调 / 镜头语言」，再来提取。")
    if not counts["audio"]:
        notes.append("没有可用的音色或配乐线索：主角开口到 5 次以上才会推导音色；配乐请在正文里写成「配乐：…」。")
    if counts["audio"]:
        notes.append("音色 / 配乐走配音与音乐来源，不占图像模型池；上面的「生成池现状」只看图像模型。")
    notes.append("分流建议只按流程图规则给方向，不代表云端真的可用——模型告警见下。")
    notes.append("提取结果只是候选：角色设定、重要级、隐私判断仍要人核一遍，再建立资产。")

    return {
        "project_id": pid,
        "episodes": [{"episode_no": ep["episode_no"], "title": ep["title"],
                      "chars": len((ep["script"] or "").strip())} for ep in episodes],
        "counts": counts,
        "routes": routes,
        "registry": registry,
        "items": items,
        "audio_notes": list(cues.values()),
        "analysis": ({"model": analysis["model"], "created_at": analysis["created_at"],
                      "characters": len(analysis["characters"])} if analysis else None),
        "privacy": privacy,
        "notes": notes,
    }


@router.get("")
def get_candidates(project_id: str):
    with connect() as con:
        _project(con, project_id)
        return candidates(con, project_id)


class Pick(BaseModel):
    kind: str = Field(pattern="^(character|scene|prop|style|audio)$")
    name: str = Field(min_length=1, max_length=60)
    # 第 04 步算出的分流建议，随卡一起存进 attributes，05 的配图面板据此提示「建议走哪边」。
    # 只是备注：不改变生成时真正选择本地还是云端。
    route: Literal["local", "cloud"] | None = None
    reason: str = Field(default="", max_length=200)


class CreatePicks(BaseModel):
    items: list[Pick] = Field(min_length=1, max_length=40)


@router.post("/create")
def create_from_candidates(project_id: str, body: CreatePicks):
    """把选中的候选建成项目资产。只建空壳卡（名称/类型/一句来源说明），设定和图仍要在资产页补。"""
    from app.visual_assets import _new_id, _write_version, canonical_attributes
    from app.project_files import code_for

    created, skipped = [], []
    with connect() as con:
        _project(con, project_id)
        con.execute("BEGIN IMMEDIATE")
        taken = {r["name"].strip() for r in con.execute(
            "SELECT name FROM visual_assets WHERE project_id=? AND status<>'archived'", (project_id,))}
        ts = now()
        for pick in body.items:
            name = pick.name.strip()
            if not name:
                continue
            if name in taken:
                skipped.append({"name": name, "reason": "项目里已有同名资产"})
                continue
            asset_id = _new_id("va")
            summary = f"由第 04 步从剧本提取的{KIND_LABEL[pick.kind]}候选，设定待补。"
            # 把分流建议留在卡上：05 配图时能看见当初为什么判成走本地 / 走云端；
            # 这不是配置，生成时用哪边仍由人在面板里选。
            attributes = canonical_attributes({"route_hint": {"route": pick.route, "reason": pick.reason}} if pick.route else {})
            con.execute(
                "INSERT INTO visual_assets(id,scope,asset_type,project_id,code,name,status,summary,"
                "attributes,cover_url,version_no,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (asset_id, "project", pick.kind, project_id, "", name, "draft", summary,
                 json.dumps(attributes, ensure_ascii=False), "", 1, ts, ts),
            )
            con.execute("INSERT OR IGNORE INTO visual_asset_refs(project_id,asset_id,created_at) VALUES(?,?,?)",
                        (project_id, asset_id, ts))
            row = con.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
            _write_version(con, row, "第 04 步从剧本提取")
            code = code_for(con, project_id, row)
            created.append({"id": asset_id, "name": name, "kind": pick.kind, "code": code})
            taken.add(name)
    return {"status": "ok", "created": created, "skipped": skipped,
            "message": f"已建立 {len(created)} 个资产；设定与定妆图还要在资产页补。"}
