"""Completion/archive checks and a blank successor project. No model calls or content copying."""
from __future__ import annotations
import hashlib
import json
import re
import uuid
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now
from app import project_files as files

router=APIRouter(prefix="/api/v1/projects/{project_id}/lifecycle",tags=["project-lifecycle"])

with connect() as con:
    con.execute("""CREATE TABLE IF NOT EXISTS project_completion_events(
        id TEXT PRIMARY KEY,project_id TEXT NOT NULL,release_id TEXT NOT NULL,
        previous_status TEXT,warnings TEXT,backup_acknowledged INTEGER,created_at TEXT NOT NULL)""")


def check(con,project_id):
    project=files.project(con,project_id)
    episodes=list(con.execute("SELECT * FROM project_file_episodes WHERE project_id=? ORDER BY episode_no",(project_id,)))
    release=con.execute("SELECT * FROM project_file_releases WHERE project_id=? AND status='ready' ORDER BY created_at DESC LIMIT 1",(project_id,)).fetchone()
    blocked=[];warnings=[]
    if not episodes:blocked.append("尚未建立独立分集文档，请先到‘分集文件与版本’确认导入。")
    for episode in episodes:
        for field,label in (("plot","剧情"),("script","剧本")):
            if not episode[field].strip():blocked.append(f"第{episode['episode_no']}集{label}尚未填写。")
        if not episode["board_id"]:blocked.append(f"第{episode['episode_no']}集尚未关联分镜。")
    if not release:blocked.append("尚未发布最终项目版本。")
    else:
        snapshot=json.loads(release["snapshot"])
        from app.director import plans
        if snapshot.get('director',[])!=plans(con,project_id):blocked.append('导演方案已变更或需要复核，请重新发布最终版本。')
        if any(snapshot["project"].get(key)!=project.get(key) for key in ("name","type","description")):
            blocked.append("项目名称、类型或简介已变更，请重新发布最终版本。")
        frozen={e["id"]:e for e in snapshot["episodes"]}
        if set(frozen)!={e["id"] for e in episodes} or any(frozen.get(e["id"],{}).get("updated_at")!=e["updated_at"] for e in episodes):
            blocked.append("分集工作区已在最后发布版本后变更，请保存并发布新版本。")
        for e in episodes:
            if e["board_id"]:
                board=con.execute("SELECT * FROM storyboard_boards WHERE id=? AND project_id=?",(e["board_id"],project_id)).fetchone()
                old=frozen.get(e["id"],{}).get("board")
                if not board or not old or old["payload"]!=json.loads(board["payload"]) or old["source"]!=board["source"]:blocked.append(f"第{e['episode_no']}集分镜已变更或缺失，请重新发布版本。")
                elif board["source"]!="model":warnings.append(f"第{e['episode_no']}集使用手工分镜，请确认已逐镜核对。")
        assets={a["id"]:a for a in snapshot["assets"]}
        refs={r[0] for r in con.execute("SELECT r.asset_id FROM project_file_asset_refs r JOIN project_file_episodes e ON e.id=r.episode_id WHERE e.project_id=?",(project_id,))}
        own=list(con.execute("SELECT id,version_no FROM visual_assets WHERE project_id=? AND status<>'archived'",(project_id,)))
        old_own={a["id"] for a in snapshot["assets"] if con.execute("SELECT 1 FROM visual_assets WHERE id=? AND project_id=?",(a["id"],project_id)).fetchone()}
        if {a["id"] for a in own}!=old_own or any(a["id"] not in refs and assets.get(a["id"],{}).get("version_no")!=a["version_no"] for a in own):
            blocked.append("项目资产已变更，请检查资产清单并重新发布版本。")
        if re.fullmatch(r"pv-[0-9a-f]{32}",release["id"]):
            path=files.RELEASE_ROOT/(release["id"]+".zip")
            if not path.is_file():blocked.append("最终版本包不在本机，请先恢复备份。")
            else:
                with path.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
                if digest!=release["sha256"]:blocked.append("最终版本包校验失败，请恢复正确备份。")
        else:blocked.append("最终版本标识无效，请重新发布版本。")
        warnings.extend(json.loads(release["manifest"])["warnings"])
    for table in ("production_runs","trial_productions","batch_items"):
        cols={r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if {"project_id","status"}.issubset(cols) and con.execute(f"SELECT 1 FROM {table} WHERE project_id=? AND status IN ('running','processing','queued','pending') LIMIT 1",(project_id,)).fetchone():blocked.append("当前项目还有排队或运行中的生产任务。")
    if con.execute("SELECT 1 FROM project_file_releases WHERE project_id=? AND status='building' LIMIT 1",(project_id,)).fetchone():blocked.append("版本包正在生成，请完成后重新检查。")
    last=con.execute("SELECT release_id,created_at FROM project_completion_events WHERE project_id=? ORDER BY created_at DESC LIMIT 1",(project_id,)).fetchone()
    return {"project":project,"blocking":list(dict.fromkeys(blocked)),"warnings":list(dict.fromkeys(warnings)),"can_complete":not blocked,
            "release":{"id":release["id"],"version":release["version"],"sha256":release["sha256"],"download_url":f"/api/v1/projects/{project_id}/files/releases/{release['id']}/download"} if release else None,
            "last_completion":dict(last) if last else None}


@router.get("/check")
def readiness(project_id:str):
    with connect() as con:return check(con,project_id)


class CompleteRequest(BaseModel):
    release_id:str
    confirmed:bool=False
    backup_acknowledged:bool=False
    warnings_acknowledged:bool=False


@router.post("/complete")
def complete(project_id:str,body:CompleteRequest):
    if not body.confirmed or not body.backup_acknowledged:raise HTTPException(400,"请先确认已下载最终版本备份，再确认完成并归档。")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        result=check(con,project_id)
        if result["blocking"]:raise HTTPException(409,"；".join(result["blocking"]))
        if result["release"]["id"]!=body.release_id:raise HTTPException(409,"最终版本已变化，请重新检查并下载备份。")
        if result["warnings"] and not body.warnings_acknowledged:raise HTTPException(400,"请先核对待复核项并明确确认。")
        event="pc-"+uuid.uuid4().hex
        con.execute("INSERT INTO project_completion_events VALUES(?,?,?,?,?,?,?)",(event,project_id,body.release_id,result["project"]["status"],json.dumps(result["warnings"],ensure_ascii=False),1,now()))
        con.execute("UPDATE projects SET status='archived',updated_at=? WHERE id=?",(now(),project_id))
        return {"project":files.project(con,project_id),"completion_id":event,"final_version":result["release"]["version"],"message":"已完成并归档，工作区、资产和版本包全部保留。"}


class NextProject(BaseModel):
    name:str=Field(min_length=1,max_length=160)
    type:str=Field(default="短剧",min_length=1,max_length=40)
    description:str=Field(default="",max_length=2000)


@router.post("/next")
def next_project(project_id:str,body:NextProject):
    name=body.name.strip()
    if not name:raise HTTPException(400,"请填写新作品名称。")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE");files.project(con,project_id)
        if con.execute("SELECT 1 FROM projects WHERE name=?",(name,)).fetchone():raise HTTPException(409,"已有同名项目，请换一个新作品名称。")
        pid=str(uuid.uuid4());stamp=now()
        con.execute("INSERT INTO projects(id,name,type,description,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(pid,name,body.type,body.description,"planning",stamp,stamp))
        return {"project":files.project(con,pid),"content_copied":False,"message":"已创建空白作品，未复制旧剧情、草稿、分镜或资产引用。"}
