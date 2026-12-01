"""Project episode documents and immutable, uniformly versioned release bundles."""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid
import zipfile
from typing import Any, Literal
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from app.main import connect, now
from app.data_paths import DATA_ROOT
from app.visual_assets import cover_local_path, MEDIA_ROOT

router=APIRouter(prefix="/api/v1/projects/{project_id}/files",tags=["project-files"])
RELEASE_ROOT=DATA_ROOT / "project_file_releases"
TYPES={"character":("CH","角色"),"scene":("SC","场景"),"prop":("PR","道具"),"wardrobe":("WD","服装"),"style":("ST","风格"),"audio":("AU","音频")}


def init_tables():
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS project_file_episodes(
            id TEXT PRIMARY KEY,project_id TEXT NOT NULL,episode_no INTEGER NOT NULL,
            title TEXT NOT NULL,plot TEXT NOT NULL DEFAULT '',script TEXT NOT NULL DEFAULT '',
            board_id TEXT,source_draft_id TEXT,updated_at TEXT NOT NULL,UNIQUE(project_id,episode_no))""")
        con.execute("""CREATE TABLE IF NOT EXISTS project_file_asset_codes(
            project_id TEXT NOT NULL,asset_id TEXT NOT NULL,code TEXT NOT NULL,
            PRIMARY KEY(project_id,asset_id),UNIQUE(project_id,code))""")
        con.execute("""CREATE TABLE IF NOT EXISTS project_file_asset_refs(
            episode_id TEXT NOT NULL,asset_id TEXT NOT NULL,version_no INTEGER NOT NULL,
            snapshot TEXT NOT NULL,PRIMARY KEY(episode_id,asset_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS project_file_releases(
            id TEXT PRIMARY KEY,project_id TEXT NOT NULL,version TEXT NOT NULL,status TEXT NOT NULL,
            created_at TEXT NOT NULL,sha256 TEXT,manifest TEXT,snapshot TEXT,UNIQUE(project_id,version))""")


init_tables()


def project(con,project_id):
    from app.project_access import ensure_active
    ensure_active(con,project_id)
    row=con.execute("SELECT * FROM projects WHERE id=?",(project_id,)).fetchone()
    if not row:raise HTTPException(404,"项目不存在。")
    return dict(row)


def asset(con,project_id,asset_id):
    row=con.execute("SELECT * FROM visual_assets WHERE id=?",(asset_id,)).fetchone()
    if not row or row["status"]=="archived" or (row["scope"]!="global" and row["project_id"]!=project_id):
        raise HTTPException(400,"资产不存在、已归档或属于其他项目。")
    return row


def code_for(con,project_id,row):
    existing=con.execute("SELECT code FROM project_file_asset_codes WHERE project_id=? AND asset_id=?",(project_id,row["id"])).fetchone()
    if existing:return existing["code"]
    prefix=TYPES.get(row["asset_type"],("AS","其他"))[0]
    used={r["code"] for r in con.execute("SELECT code FROM project_file_asset_codes WHERE project_id=?",(project_id,))}
    number=1
    while f"{prefix}{number:03d}" in used:number+=1
    code=f"{prefix}{number:03d}"
    con.execute("INSERT INTO project_file_asset_codes VALUES(?,?,?)",(project_id,row["id"],code))
    return code


def asset_snapshot(con,row,version):
    previous=con.execute("SELECT snapshot FROM visual_asset_versions WHERE asset_id=? AND version_no=?",(row["id"],version)).fetchone()
    if previous:return json.loads(previous["snapshot"])
    if row["version_no"]!=version:raise HTTPException(409,"所选资产修订不存在，请重新选择。")
    return {k:(json.loads(row[k]) if k=="attributes" else row[k]) for k in ("name","asset_type","code","summary","attributes","cover_url")}


def episode_dict(con,row):
    item=dict(row)
    item["asset_refs"]=[{"asset_id":r["asset_id"],"version_no":r["version_no"]} for r in con.execute("SELECT * FROM project_file_asset_refs WHERE episode_id=?",(row["id"],))]
    return item


class AssetRef(BaseModel):
    asset_id:str
    version_no:int=Field(ge=1)


class EpisodeInput(BaseModel):
    episode_no:int=Field(ge=1,le=999)
    title:str=Field(min_length=1,max_length=200)
    plot:str=Field(default="",max_length=200000)
    script:str=Field(default="",max_length=200000)
    board_id:str|None=None
    asset_refs:list[AssetRef]=Field(default_factory=list,max_length=200)


def store_episode(con,project_id,body,source_draft_id=None):
    if body.board_id and not con.execute("SELECT 1 FROM storyboard_boards WHERE id=? AND project_id=?",(body.board_id,project_id)).fetchone():
        raise HTTPException(400,"分镜不属于当前项目。")
    if len({r.asset_id for r in body.asset_refs})!=len(body.asset_refs):raise HTTPException(400,"同一资产不能在本集重复选择。")
    prepared=[]
    for ref in body.asset_refs:
        row=asset(con,project_id,ref.asset_id)
        prepared.append((ref,asset_snapshot(con,row,ref.version_no)))
        code_for(con,project_id,row)
    old=con.execute("SELECT id,source_draft_id FROM project_file_episodes WHERE project_id=? AND episode_no=?",(project_id,body.episode_no)).fetchone()
    episode_id=old["id"] if old else "pe-"+uuid.uuid4().hex
    origin=source_draft_id or (old["source_draft_id"] if old else None)
    con.execute("""INSERT INTO project_file_episodes VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(project_id,episode_no) DO UPDATE SET title=excluded.title,plot=excluded.plot,
        script=excluded.script,board_id=excluded.board_id,source_draft_id=excluded.source_draft_id,updated_at=excluded.updated_at""",
        (episode_id,project_id,body.episode_no,body.title,body.plot,body.script,body.board_id,origin,now()))
    con.execute("DELETE FROM project_file_asset_refs WHERE episode_id=?",(episode_id,))
    for ref,snapshot in prepared:
        con.execute("INSERT INTO project_file_asset_refs VALUES(?,?,?,?)",(episode_id,ref.asset_id,ref.version_no,json.dumps(snapshot,ensure_ascii=False)))
    return episode_id


@router.get("")
def workspace(project_id:str):
    with connect() as con:
        p=project(con,project_id)
        episodes=[episode_dict(con,r) for r in con.execute("SELECT * FROM project_file_episodes WHERE project_id=? ORDER BY episode_no",(project_id,))]
        assets=[dict(r) for r in con.execute("""SELECT a.id,a.name,a.asset_type,a.version_no,a.scope,a.status,a.cover_url,a.summary,c.code AS fixed_code
            FROM visual_assets a LEFT JOIN project_file_asset_codes c ON c.asset_id=a.id AND c.project_id=?
            WHERE a.status<>'archived' AND (a.project_id=? OR a.scope='global') ORDER BY a.asset_type,a.created_at,a.id""",(project_id,project_id))]
        releases=[{**dict(r),"manifest":json.loads(r["manifest"]) if r["manifest"] else None} for r in con.execute("SELECT id,version,status,created_at,sha256,manifest FROM project_file_releases WHERE project_id=? ORDER BY created_at DESC",(project_id,))]
    return {"project":p,"episodes":episodes,"assets":assets,"releases":releases}


@router.put("/episodes/{episode_no}")
def save_episode(project_id:str,episode_no:int,body:EpisodeInput):
    if episode_no!=body.episode_no:raise HTTPException(400,"集号不一致。")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE");project(con,project_id)
        episode_id=store_episode(con,project_id,body)
        return episode_dict(con,con.execute("SELECT * FROM project_file_episodes WHERE id=?",(episode_id,)).fetchone())


class RegisterAssets(BaseModel):
    asset_ids:list[str]=Field(min_length=1,max_length=200)


@router.post("/assets/register")
def register_assets(project_id:str,body:RegisterAssets):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE");project(con,project_id)
        return {"items":[{"asset_id":aid,"code":code_for(con,project_id,asset(con,project_id,aid))} for aid in dict.fromkeys(body.asset_ids)]}


def ordinal(value):
    if value.isdigit():return int(value)
    digits={c:i for i,c in enumerate("零一二三四五六七八九")};digits.update({"〇":0,"两":2})
    total=0;current=0
    for c in value:
        if c in digits:current=digits[c]
        elif c in "十百":total+=(current or 1)*(10 if c=="十" else 100);current=0
        else:raise ValueError("无法识别集号")
    return total+current


HEADING=re.compile(r"^\s*(?:#{1,6}\s*)?(?:第([零〇一二三四五六七八九十百两\d]+)集|EP\s*0*(\d{1,3})\b|Episode\s+(\d{1,3})\b)[^\n]*$",re.M|re.I)


class SplitRequest(BaseModel):
    text:str=Field(min_length=1,max_length=2_000_000)


@router.post("/preview-split")
def preview_split(project_id:str,body:SplitRequest):
    with connect() as con:project(con,project_id)
    appendix=re.search(r"^\s*(?:#{1,6}\s*)?(?:第[零〇一二三四五六七八九十百两\d]+部分\s*[:：]?\s*)?(?:制作资料附录|制作附录|附录)[^\n]*$",body.text,re.M)
    text=body.text[:appendix.start()] if appendix else body.text
    headings=list(HEADING.finditer(text))
    if not headings:raise HTTPException(400,"未识别到明确的‘第1集’或‘EP01’标题。请先补齐集标题；章节和制作附录不会自动当作剧集。")
    items=[];seen=set()
    for i,heading in enumerate(headings):
        number=ordinal(next(v for v in heading.groups() if v))
        if number<1 or number>999 or number in seen:raise HTTPException(400,"集号重复或超出1—999，请先检查原文。")
        seen.add(number)
        content=text[heading.end():headings[i+1].start() if i+1<len(headings) else len(text)].strip()
        items.append({"episode_no":number,"title":re.sub(r"^\s*#+\s*","",heading.group()).strip(),"content":content})
    return {"items":items,"appendix_excluded":bool(appendix),"preamble_excluded":bool(text[:headings[0].start()].strip()),"requires_confirmation":True}


class ImportItem(BaseModel):
    episode_no:int=Field(ge=1,le=999)
    title:str=Field(min_length=1,max_length=200)
    content:str=Field(max_length=200000)


class ImportRequest(BaseModel):
    confirmed:bool=False
    replace_existing:bool=False
    destination:Literal["plot","script"]="script"
    items:list[ImportItem]=Field(min_length=1,max_length=100)


def check_import(con,project_id,numbers,replace):
    if len(numbers)!=len(set(numbers)):raise HTTPException(400,"待导入集号重复。")
    existing={r[0] for r in con.execute("SELECT episode_no FROM project_file_episodes WHERE project_id=?",(project_id,))}
    if existing.intersection(numbers) and not replace:raise HTTPException(409,"部分集号已存在。请先检查现有内容；如需替换，明确勾选覆盖相同集号。")


@router.post("/import-split")
def import_split(project_id:str,body:ImportRequest):
    if not body.confirmed:raise HTTPException(400,"请先人工确认分集预览。")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE");project(con,project_id)
        check_import(con,project_id,[r.episode_no for r in body.items],body.replace_existing)
        for item in body.items:
            old=con.execute("SELECT * FROM project_file_episodes WHERE project_id=? AND episode_no=?",(project_id,item.episode_no)).fetchone()
            fields=episode_dict(con,old) if old else {"episode_no":item.episode_no,"title":item.title}
            fields.update(title=item.title,**{body.destination:item.content})
            store_episode(con,project_id,EpisodeInput.model_validate(fields))
    return {"imported":len(body.items)}


class DraftImport(BaseModel):
    draft_id:str
    confirmed:bool=False
    replace_existing:bool=False


@router.post("/import-draft")
def import_draft(project_id:str,body:DraftImport):
    if not body.confirmed:raise HTTPException(400,"请先确认导入。")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE");project(con,project_id)
        row=con.execute("SELECT payload FROM script_drafts WHERE id=? AND project_id=? AND deleted_at IS NULL",(body.draft_id,project_id)).fetchone()
        if not row:raise HTTPException(404,"当前项目中未找到这份有效草稿。")
        draft=json.loads(row["payload"]);prepared=[]
        for i,episode in enumerate(draft["episodes"]):
            heading=HEADING.match(episode["title"])
            number=ordinal(next(v for v in heading.groups() if v)) if heading else i+1
            prepared.append((number,episode))
        check_import(con,project_id,[n for n,_ in prepared],body.replace_existing)
        for number,episode in prepared:
            old=con.execute("SELECT * FROM project_file_episodes WHERE project_id=? AND episode_no=?",(project_id,number)).fetchone()
            fields=episode_dict(con,old) if old else {"episode_no":number,"title":episode["title"]}
            fields.update(title=episode["title"],plot=episode["logline"],script="\n\n".join(episode["scenes"]))
            store_episode(con,project_id,EpisodeInput.model_validate(fields),body.draft_id)
    return {"imported":len(prepared)}


VERSION=re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
class PublishRequest(BaseModel):
    export_layout:Literal['standard','legacy']='standard'
    include_review:bool=False
    include_media:bool=False
    version:str=Field(max_length=40)
    episode_no:int|None=Field(default=None,ge=1,le=999)


def safe_name(value):
    cleaned=re.sub(r'[<>:"/\\|?*\x00-\x1f]',"_",str(value)).strip(" .")[:80]
    if re.match(r"^(CON|PRN|AUX|NUL|COM\d|LPT\d)(\.|$)",cleaned,re.I):cleaned="_"+cleaned
    return cleaned or "未命名"


def document(title,version,identity,body):
    return f"---\nproject_version: {version}\nidentifier: {identity}\n---\n\n# {title}\n\n{body.strip()}\n"


def collect_snapshot(con,project_id,episode_no):
    p=project(con,project_id)
    rows=list(con.execute("SELECT * FROM project_file_episodes WHERE project_id=? ORDER BY episode_no",(project_id,)))
    if episode_no is not None:rows=[r for r in rows if r["episode_no"]==episode_no]
    if not rows:raise HTTPException(400,"没有可发布的分集，请先确认导入或保存分集内容。")
    episodes=[];assets={};warnings=[]
    for row in rows:
        item=dict(row);item["assets"]=[];item["board"]=None
        if not row["plot"].strip():warnings.append(f"第{row['episode_no']:02d}集剧情尚未编写")
        if not row["script"].strip():warnings.append(f"第{row['episode_no']:02d}集剧本尚未编写")
        for ref in con.execute("SELECT * FROM project_file_asset_refs WHERE episode_id=?",(row["id"],)):
            a=asset(con,project_id,ref["asset_id"]);code=code_for(con,project_id,a)
            previous=assets.get(a["id"])
            if previous and previous["version_no"]!=ref["version_no"]:raise HTTPException(409,f"资产 {code} 在不同集引用了不同修订，请统一资产修订后发布。")
            entry={"id":a["id"],"code":code,"version_no":ref["version_no"],"snapshot":json.loads(ref["snapshot"])}
            assets[a["id"]]=entry;item["assets"].append({"id":a["id"],"code":code,"version_no":ref["version_no"]})
        if row["board_id"]:
            board=con.execute("SELECT * FROM storyboard_boards WHERE id=? AND project_id=?",(row["board_id"],project_id)).fetchone()
            if not board:raise HTTPException(409,f"第{row['episode_no']}集关联分镜不存在，请重新选择。")
            item["board"]={"id":board["id"],"source":board["source"],"payload":json.loads(board["payload"])}
        else:warnings.append(f"第{row['episode_no']:02d}集尚未关联已保存分镜")
        episodes.append(item)
    # Include all project-owned assets; shared assets are exported only when explicitly referenced.
    for a in con.execute("SELECT * FROM visual_assets WHERE project_id=? AND status<>'archived' ORDER BY asset_type,created_at,id",(project_id,)):
        if a["id"] not in assets:assets[a["id"]]={"id":a["id"],"code":code_for(con,project_id,a),"version_no":a["version_no"],"snapshot":asset_snapshot(con,a,a["version_no"])}
    from app.director import plans
    director=[r for r in plans(con,project_id) if not r['episode_no'] or episode_no is None or r['episode_no']==episode_no]
    for e in episodes:
        ref=(e.get('board') or {}).get('payload',{}).get('director_plan')
        if ref:
            brief=next((p for p in director if p['episode_no']==0),None);card=next((p for p in director if p['episode_no']==ref['episode_no']),None)
            if ref['episode_no']!=e['episode_no'] or not brief or not card or not card['effective_confirmed'] or ref['brief_revision']!=brief['revision'] or ref['card_revision']!=card['revision']:warnings.append(f"第{e['episode_no']}集分镜引用旧导演方案或对应集号不一致，需人工复核后重新生成/确认分镜。")
    from app.project_workflow import workspace as workflow
    changes=[dict(r) for r in con.execute('SELECT * FROM director_plan_changes WHERE project_id=? ORDER BY created_at,id',(project_id,))]
    agents=[]
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_runs'").fetchone():
        for run in con.execute('SELECT id,episode_no,profile,status,created_at FROM agent_runs WHERE project_id=? ORDER BY created_at',(project_id,)):
            if episode_no is not None and run['episode_no']!=episode_no:continue
            steps=[{**dict(r),'proposal':json.loads(r['proposal']),'audit':json.loads(r['audit']) if r['audit'] else None} for r in con.execute("SELECT role,attempt,proposal,audit,updated_at FROM agent_steps WHERE run_id=? AND status='approved' ORDER BY created_at",(run['id'],))]
            media=[dict(r) for r in con.execute('SELECT shot_id,media_id,kind FROM agent_media_links WHERE run_id=? ORDER BY created_at',(run['id'],))]
            reviews=[{**dict(r),'report':json.loads(r['report']),'frames':json.loads(r['frames'])} for r in con.execute('SELECT media_id,source_sha256,report,frames,created_at FROM agent_video_reviews WHERE run_id=? ORDER BY created_at',(run['id'],))] if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_video_reviews'").fetchone() else []
            avatar_jobs=[{**dict(r),'spec':json.loads(r['spec']),'result':json.loads(r['result']) if r['result'] else None} for r in con.execute('SELECT id,shot_id,status,spec,result,error,created_at,updated_at FROM agent_avatar_jobs WHERE run_id=? ORDER BY rowid',(run['id'],))] if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_avatar_jobs'").fetchone() else []
            semantic_reviews=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_review_jobs'").fetchone():
                from app.semantic_review import snapshot as semantic_snapshot
                semantic_reviews=[semantic_snapshot(con,dict(r)) for r in con.execute('SELECT * FROM semantic_review_jobs WHERE run_id=? ORDER BY rowid',(run['id'],))]
                for review in semantic_reviews:
                    review['spec'].pop('engine_signature',None)
            audio_reviews=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audio_review_jobs'").fetchone():
                from app.audio_review import snapshot as audio_snapshot
                audio_reviews=[audio_snapshot(dict(r)) for r in con.execute('SELECT * FROM audio_review_jobs WHERE run_id=? ORDER BY rowid',(run['id'],))]
            lip_repairs=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lip_repair_jobs'").fetchone():
                from app.lip_repair import snapshot as repair_snapshot
                lip_repairs=[repair_snapshot(dict(r)) for r in con.execute('SELECT * FROM lip_repair_jobs WHERE run_id=? ORDER BY rowid',(run['id'],))]
            lip_reviews=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lip_review_jobs'").fetchone():
                from app.lip_review import snapshot as lip_snapshot
                lip_reviews=[lip_snapshot(dict(r)) for r in con.execute('SELECT * FROM lip_review_jobs WHERE run_id=? ORDER BY rowid',(run['id'],))]
            review_reports=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_hub_reports'").fetchone():
                from app.review_hub import snapshot as review_snapshot
                review_reports=[review_snapshot(con,dict(r)) for r in con.execute('SELECT * FROM review_hub_reports WHERE run_id=? ORDER BY rowid',(run['id'],))]
            agents.append({**dict(run),'approved':steps,'media_index':media,'video_reviews':reviews,'avatar_jobs':avatar_jobs,'semantic_reviews':semantic_reviews,'audio_reviews':audio_reviews,'review_reports':review_reports,'lip_reviews':lip_reviews,'lip_repairs':lip_repairs})
    from app.continuity_review import snapshot as continuity_snapshot
    continuity=[continuity_snapshot(con,dict(r)) for r in con.execute("SELECT * FROM continuity_review_jobs WHERE project_id=? ORDER BY rowid",(project_id,))]
    if episode_no is not None:continuity=[r for r in continuity if any(side['episode_no']==episode_no for side in r['sources'])]
    return {"continuity_reviews":continuity,"project":p,"episodes":episodes,"assets":sorted(assets.values(),key=lambda a:a["code"]),"warnings":warnings,"director":director,'workflow':workflow(con,project_id),'director_changes':changes,'agents':agents}


def render_legacy_files(snapshot,version):
    files={};warnings=snapshot["warnings"]
    def md(path,title,identity,body):files[path]=document(title,version,identity,body).encode("utf-8")
    from app.director import BRIEF,CARD,SHOT_FIELDS
    for plan in snapshot.get('director',[]):
        n=plan['episode_no'];fields=CARD if n else BRIEF
        title=f'第{n:02d}集_导演卡' if n else '导演创作阐述'
        folder=f'分集/第{n:02d}集' if n else '00_项目管理'
        state='已人工确认' if plan['effective_confirmed'] else '待复核（尚未确认或原文/阐述已变更）'
        if not plan['effective_confirmed']:warnings.append(title+'：'+state)
        body=f'状态：{state}\n\n'+ '\n\n'.join(f'## {label}\n\n{plan["payload"].get(key,"") or "待填写"}' for key,label in fields.items())
        md(f'{folder}/{title}_{version}.md',title,f'EP{n:02d}' if n else snapshot['project']['id'],body)
    md(f"项目说明_{version}.md",snapshot["project"]["name"],snapshot["project"]["id"],
       "本版本为不可覆盖快照。剧情、剧本、分镜和资产说明采用同一项目版本号。\n\n源资产修订用于追溯，不是另一套项目版本号。\n\n待复核：\n"+"\n".join("- "+w for w in warnings))
    for episode in snapshot["episodes"]:
        number=episode["episode_no"];identity=f"EP{number:02d}";folder=f"分集/第{number:02d}集";title=episode["title"]
        for kind,field in (("剧情","plot"),("剧本","script")):
            md(f"{folder}/第{number:02d}集_{kind}_{version}.md",title,identity,episode[field] or f"待编写{kind}；本文件不是模型生成结果。")
        board=episode["board"];body="待关联已保存分镜；未生成或伪造镜头。"
        if board:
            blocks=[f"分镜来源：{board['source']}（template 表示手工模板，需人工复核）。"]
            counter=0
            for part in board["payload"].get("episodes",[]):
                blocks.append(f"## {part['title']}")
                for i,shot in enumerate(part.get("shots",[]),1):
                    counter+=1
                    blocks.append(f"### {identity}-S{counter:03d} · 镜头ID {shot.get('id','')}\n\n场景：{shot.get('scene','')}\n\n画面：{shot.get('description','')}\n\n对白：{shot.get('dialogue','')}\n\n景别：{shot.get('shot_size','')}；运镜：{shot.get('camera_move','')}；时长：{shot.get('duration_sec','')}秒\n\n提示词：{shot.get('prompt','')}")
                    blocks.append('\n\n'.join(f'{label}：{shot.get(key,"") or "待填写"}' for key,label in SHOT_FIELDS.items()))
            body="\n\n".join(blocks)
        md(f"{folder}/第{number:02d}集_分镜_{version}.md",title+" · 分镜",identity,body)
        md(f"{folder}/第{number:02d}集_资产清单_{version}.md",title+" · 资产清单",identity,
           "\n".join(f"- {a['code']}：源资产修订 {a['version_no']}，资产ID {a['id']}" for a in episode["assets"]) or "尚未选择本集资产。")
    for item in snapshot["assets"]:
        a=item["snapshot"];kind=TYPES.get(a.get("asset_type"),("AS","其他"))[1];code=item["code"];folder=f"资产/{kind}/{code}_{safe_name(a['name'])}"
        image_lines=[];cover=a.get("cover_url","")
        local=cover_local_path(cover) if cover else None
        path=Path(local).resolve() if local else None
        if path and MEDIA_ROOT.resolve() in path.parents and path.suffix.lower() in {".png",".jpg",".jpeg",".webp",".gif",".bmp"} and path.stat().st_size<=100*1024*1024:
            image_name=f"{code}_参考图_{version}{path.suffix.lower()}";files[f"{folder}/{image_name}"]=path.read_bytes();image_lines=[f"![参考图]({image_name})"]
        elif cover:warnings.append(f"{code} 参考图未打包：不是可用的本机图片或超过100MB；未请求远端链接")
        else:warnings.append(f"{code} 尚无参考图")
        md(f"{folder}/{code}_说明_{version}.md",a["name"],code,f"资产类型：{kind}\n\n源资产ID：{item['id']}\n\n源资产修订：{item['version_no']}\n\n{a.get('summary','')}\n\n属性：\n```json\n{json.dumps(a.get('attributes',{}),ensure_ascii=False,indent=2)}\n```\n\n"+"\n".join(image_lines))
    md(f"项目说明_{version}.md",snapshot["project"]["name"],snapshot["project"]["id"],"本版本为不可覆盖快照。所有文件使用同一项目版本号；源资产修订仅用于追溯。\n\n待复核：\n"+("\n".join("- "+w for w in warnings) or "无。"))
    files[f"项目快照_{version}.json"]=json.dumps({"project_version":version,**snapshot},ensure_ascii=False,indent=2).encode("utf-8")
    return files


def render_files(snapshot,version):
    legacy=render_legacy_files(snapshot,version)
    if snapshot.get('export_layout')=='standard':
        from app.project_export import render
        return render(snapshot,version,legacy)
    return legacy


@router.post("/publish")
def publish(project_id:str,body:PublishRequest):
    if body.include_media and body.export_layout!='standard':raise HTTPException(400,'制作媒体归集请使用标准00～07目录。')
    if not VERSION.fullmatch(body.version):raise HTTPException(400,"版本号应为1.0.0或v1.0.0。")
    version="v"+body.version.removeprefix("v");release_id="pv-"+uuid.uuid4().hex
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM project_file_releases WHERE project_id=? AND version=?",(project_id,version)).fetchone():raise HTTPException(409,"这个版本号已使用，请递增版本号；旧版本不会被覆盖。")
        snapshot=collect_snapshot(con,project_id,body.episode_no)
        if body.include_media:
            from app.project_media import freeze
            snapshot['media_sources']=freeze(con,project_id,body.episode_no)
        snapshot['export_layout']=body.export_layout;snapshot['include_review']=body.include_review
        con.execute("INSERT INTO project_file_releases(id,project_id,version,status,created_at) VALUES(?,?,?,?,?)",(release_id,project_id,version,"building",now()))
    temp=RELEASE_ROOT/(release_id+".tmp");destination=RELEASE_ROOT/(release_id+".zip")
    try:
        RELEASE_ROOT.mkdir(parents=True,exist_ok=True)
        media=[]
        if body.include_media:
            from app.project_media import prepare
            prepared=prepare(snapshot.pop('media_sources'),version)
            if prepared['blocking']:raise HTTPException(409,'；'.join(prepared['blocking']))
            media=prepared['items'];snapshot['production_media']=media
            if not media:snapshot['warnings'].append('没有明确关联的制作素材，本次仅导出文档。')
        files=render_files(snapshot,version)
        manifest={"project_id":project_id,"project_version":version,'export_layout':body.export_layout,'include_review':body.include_review,'production_media_included':bool(media),'media_export_requested':body.include_media,'media_count':len(media),'media_quality_verified':False,"episode_count":len(snapshot["episodes"]),"episode_numbers":[e["episode_no"] for e in snapshot["episodes"]],"asset_count":len(snapshot["assets"]),"warnings":snapshot["warnings"],
                  "files":[{"path":name,"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest(),"project_version":version} for name,data in sorted(files.items())]}
        folder=safe_name(snapshot["project"]["name"])+"_"+version
        with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
            for name,data in files.items():archive.writestr(folder+"/"+name,data)
            if media:
                from app.project_media import stream_into
                manifest['files'].extend({**entry,'project_version':version} for entry in stream_into(archive,folder,media))
            archive.writestr(folder+'/'+('版本清单.json' if body.export_layout=='standard' else f"版本清单_{version}.json"),json.dumps(manifest,ensure_ascii=False,indent=2))
        with zipfile.ZipFile(temp) as archive:
            if archive.testzip():raise RuntimeError("版本包校验失败")
        with temp.open("rb") as stream:digest=hashlib.file_digest(stream,"sha256").hexdigest()
        os.replace(temp,destination)
        with connect() as con:con.execute("UPDATE project_file_releases SET status='ready',sha256=?,manifest=?,snapshot=? WHERE id=?",(digest,json.dumps(manifest,ensure_ascii=False),json.dumps(snapshot,ensure_ascii=False),release_id))
        return {"id":release_id,"version":version,"sha256":digest,"manifest":manifest,"download_url":f"/api/v1/projects/{project_id}/files/releases/{release_id}/download"}
    except Exception:
        temp.unlink(missing_ok=True);destination.unlink(missing_ok=True)
        with connect() as con:con.execute("DELETE FROM project_file_releases WHERE id=? AND status='building'",(release_id,))
        raise


@router.get("/releases/{release_id}/download")
def download(project_id:str,release_id:str):
    with connect() as con:
        p=project(con,project_id)
        row=con.execute("SELECT * FROM project_file_releases WHERE id=? AND project_id=? AND status='ready'",(release_id,project_id)).fetchone()
    if not row or not re.fullmatch(r"pv-[a-f0-9]{32}",release_id):raise HTTPException(404,"版本包不存在或尚未完成。")
    path=RELEASE_ROOT/(release_id+".zip")
    if not path.is_file():raise HTTPException(404,"版本文件已不在本机，请从备份恢复。")
    return FileResponse(path,filename=safe_name(p["name"])+"_"+row["version"]+".zip",headers={"X-Content-SHA256":row["sha256"]})


@router.get("/releases/{release_id}/episodes/{episode_no}/download")
def download_episode(project_id:str,release_id:str,episode_no:int):
    with connect() as con:
        project(con,project_id)
        row=con.execute("SELECT * FROM project_file_releases WHERE id=? AND project_id=? AND status='ready'",(release_id,project_id)).fetchone()
    if not row or not re.fullmatch(r"pv-[a-f0-9]{32}",release_id):raise HTTPException(404,"版本不存在。")
    snapshot=json.loads(row["snapshot"]);episode=next((e for e in snapshot["episodes"] if e["episode_no"]==episode_no),None)
    if not episode:raise HTTPException(404,"该版本不包含此集。")
    path=RELEASE_ROOT/(release_id+".zip")
    if not path.is_file():raise HTTPException(404,"版本文件不在本机。")
    prefixes=[f"分集/第{episode_no:02d}集/",'00_项目管理/']
    standard=snapshot.get('export_layout')=='standard'
    if standard:prefixes=[f'01_分集剧本/第{episode_no:02d}集_',f'05_分集分镜/第{episode_no:02d}集_',f'00_项目管理/单集导演卡/第{episode_no:02d}集_','00_项目管理/导演创作阐述_','00_项目管理/项目管理与连续性基准_']
    assets={a["id"]:a for a in snapshot["assets"]}
    for ref in episode["assets"]:
        item=assets[ref["id"]];a=item["snapshot"];kind=TYPES.get(a.get("asset_type"),("AS","其他"))[1]
        if standard:
            from app.project_export import asset_folder
            prefixes.append(asset_folder(item)+'/')
        else:prefixes.append(f"资产/{kind}/{item['code']}_{safe_name(a['name'])}/")
    from starlette.background import BackgroundTask
    from pathlib import PurePosixPath
    media_names={item['archive_path'] for item in snapshot.get('production_media',[]) if any(ref['episode_no']==episode_no for ref in item['refs'])}
    version=row['version'];root=f"EP{episode_no:02d}_{version}";target=RELEASE_ROOT/('extract-'+uuid.uuid4().hex+'.zip')
    entries=[];expected={f['path']:f for f in json.loads(row['manifest'] or '{}').get('files',[])}
    try:
        with zipfile.ZipFile(path) as source,zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
            for name in source.namelist():
                relative=name.split('/',1)[1] if '/' in name else ''
                if not any(relative.startswith(prefix) for prefix in prefixes) and relative not in media_names:continue
                if not relative or PurePosixPath(relative).is_absolute() or '..' in PurePosixPath(relative).parts or '\\' in relative:raise HTTPException(409,'源版本含不安全路径，停止提取。')
                digest=hashlib.sha256();size=0
                with source.open(name) as src,archive.open(root+'/'+relative,'w',force_zip64=True) as dst:
                    while True:
                        chunk=src.read(1024*1024)
                        if not chunk:break
                        digest.update(chunk);size+=len(chunk);dst.write(chunk)
                if relative not in expected or digest.hexdigest()!=expected[relative]['sha256'] or size!=expected[relative]['bytes']:raise HTTPException(409,'源版本文件校验不符，停止提取。')
                entries.append({'path':relative,'sha256':digest.hexdigest(),'bytes':size,'project_version':version})
            if not media_names<={item['path'] for item in entries}:raise HTTPException(409,'源版本缺少已登记的本集媒体，停止提取。')
            info_name=f'本集导出说明_{version}.md'
            info=document(episode['title'],version,f'EP{episode_no:02d}',f"从已发布版本 {version} 提取，未重新读取工作区或生成新内容。\n\n源版本ID：{release_id}\n\n源版本SHA256：{row['sha256']}").encode('utf-8')
            archive.writestr(root+'/'+info_name,info);entries.append({'path':info_name,'sha256':hashlib.sha256(info).hexdigest(),'bytes':len(info),'project_version':version})
            manifest={'project_id':project_id,'project_version':version,'parent_release_id':release_id,'episode_count':1,'production_media_included':bool(media_names),'media_count':len(media_names),'files':entries}
            archive.writestr(root+'/'+('版本清单.json' if standard else f'版本清单_{version}.json'),json.dumps(manifest,ensure_ascii=False,indent=2))
        return FileResponse(target,filename=root+'.zip',media_type='application/zip',background=BackgroundTask(target.unlink,missing_ok=True))
    except Exception:
        target.unlink(missing_ok=True);raise
