"""Explicit project media ownership and streaming, immutable delivery exports."""
import hashlib,json,os,re,uuid
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now,MEDIA_ROOT
from app import project_files as files

router=APIRouter(prefix='/api/v1/projects/{project_id}/media',tags=['project-media'])
KINDS=('keyframe','video','voice','final')
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS project_media_refs(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,episode_no INTEGER NOT NULL,shot_id TEXT NOT NULL,
      media_id TEXT NOT NULL,kind TEXT NOT NULL,included INTEGER NOT NULL,created_at TEXT NOT NULL,
      UNIQUE(project_id,episode_no,shot_id,media_id,kind))''')

def register(con,pid,episode,shot,mid,kind,included=True,preserve_selection=False):
    files.project(con,pid)
    if not included:
        if not any(r['episode_no']==episode and r['shot_id']==shot and r['media_id']==mid and r['kind']==kind for r in references(con,pid)):
            raise HTTPException(404,'没有对应的项目素材关联。')
    if not con.execute('SELECT 1 FROM project_file_episodes WHERE project_id=? AND episode_no=?',(pid,episode)).fetchone():raise HTTPException(404,'请先保存对应分集。')
    row=con.execute('SELECT * FROM media_assets WHERE id=?',(mid,)).fetchone()
    if not row and included:raise HTTPException(404,'素材尚未登记，请先导入或生成真实文件。')
    expected={'keyframe':'image/','video':'video/','voice':'audio/','final':'video/'}[kind]
    if included and not row['mime_type'].startswith(expected):raise HTTPException(400,'素材类型与用途不符。')
    conflict='DO NOTHING' if preserve_selection else 'DO UPDATE SET included=excluded.included'
    con.execute('''INSERT INTO project_media_refs VALUES(?,?,?,?,?,?,?,?)
      ON CONFLICT(project_id,episode_no,shot_id,media_id,kind) '''+conflict,
      ('pm-'+uuid.uuid4().hex,pid,episode,shot,mid,kind,int(included),now()))

def references(con,pid,episode=None):
    files.project(con,pid);result={}
    def add(row):
        if episode is not None and row['episode_no']!=episode:return
        result[(row['episode_no'],row['shot_id'],row['media_id'],row['kind'])]=dict(row)
    # Legacy agent links remain readable; explicit project registry choices override them.
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_media_links'").fetchone():
        for r in con.execute('''SELECT l.id,l.project_id,r.episode_no,l.shot_id,l.media_id,l.kind,1 AS included,l.created_at
            FROM agent_media_links l JOIN agent_runs r ON r.id=l.run_id AND r.project_id=l.project_id WHERE l.project_id=? ORDER BY l.created_at,l.id''',(pid,)):add(r)
    for r in con.execute('SELECT * FROM project_media_refs WHERE project_id=? ORDER BY created_at,id',(pid,)):add(r)
    return list(result.values())

def source(item):
    path=MEDIA_ROOT/item['stored_name'];resolved=path.resolve()
    if path.is_symlink() or MEDIA_ROOT.resolve() not in resolved.parents or not path.is_file():raise HTTPException(409,'素材缺失或路径不安全：'+item['media_id'])
    return path

def freeze(con,pid,episode=None):
    refs=references(con,pid,episode);items={};missing=[]
    for ref in refs:
        if not ref['included']:continue
        mid=ref['media_id']
        if mid in items:items[mid]['refs'].append(ref);continue
        row=con.execute('SELECT * FROM media_assets WHERE id=?',(mid,)).fetchone()
        if not row:missing.append('素材登记缺失：'+mid);continue
        if ref['kind']=='final' and con.execute("SELECT 1 FROM trial_productions WHERE project_id=? AND final_media_id=? AND stale_final=1 LIMIT 1",(pid,mid)).fetchone():
            missing.append('成片对应试拍已有变更或重跑失败，请重合成或取消纳入交付：'+mid);continue
        items[mid]={'media_id':mid,'filename':row['filename'],'stored_name':row['stored_name'],'mime_type':row['mime_type'],'refs':[ref]}
    return {'items':list(items.values()),'blocking':missing}

def prepare(frozen,version='预览'):
    items=[];missing=list(frozen['blocking'])
    for old in frozen['items']:
        item=dict(old)
        try:
            path=source(item)
            with path.open('rb') as f:item['sha256']=hashlib.file_digest(f,'sha256').hexdigest()
            item['bytes']=path.stat().st_size
        except (OSError,HTTPException) as exc:missing.append(str(exc.detail) if isinstance(exc,HTTPException) else '无法读取素材：'+item['media_id']);continue
        final=any(r['kind']=='final' for r in item['refs']);first=item['refs'][0]
        ext=Path(item['stored_name']).suffix.lower()
        if not re.fullmatch(r'\.[a-z0-9]{1,8}',ext):missing.append('素材扩展名无效：'+item['media_id']);continue
        folder='07_成片与交付' if final else '06_制作产物'
        episode_folder='共享素材' if len({r['episode_no'] for r in item['refs']})>1 else f"第{first['episode_no']:02d}集"
        item['archive_path']=f"{folder}/{episode_folder}/{files.safe_name(item['media_id'])}_{version}{ext}"
        items.append(item)
    return {'items':items,'blocking':list(dict.fromkeys(missing)),'total_bytes':sum(x['bytes'] for x in items),
            'notice':'只打包明确关联到本项目的素材；包含文件不代表视频通过验收。共享源文件保留，不扫描或删除其他目录。'}

def inventory(con,pid,episode=None,version='预览'):return prepare(freeze(con,pid,episode),version)

class MediaInput(BaseModel):
    episode_no:int=Field(ge=1,le=999)
    shot_id:str=Field(default='',max_length=80)
    media_id:str=Field(min_length=1,max_length=100)
    kind:Literal['keyframe','video','voice','final']='keyframe'
    included:bool=True

@router.get('')
def list_refs(project_id:str):
    with connect() as con:
        refs=references(con,project_id)
        for r in refs:
            media=con.execute('SELECT filename,mime_type,size_bytes FROM media_assets WHERE id=?',(r['media_id'],)).fetchone()
            r.update(dict(media) if media else {'filename':'登记缺失','mime_type':'','size_bytes':0})
    return {'items':refs}

@router.post('')
def link(project_id:str,body:MediaInput):
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');register(con,project_id,body.episode_no,body.shot_id,body.media_id,body.kind,body.included)
    return list_refs(project_id)

@router.get('/preview')
def preview(project_id:str,episode_no:int|None=None):
    with connect() as con:data=inventory(con,project_id,episode_no)
    for item in data['items']:item.pop('stored_name',None)
    return data

def stream_into(archive,folder,items):
    """Bounded memory; reject missing/changed files rather than publishing false manifests."""
    entries=[]
    for item in items:
        path=source(item);digest=hashlib.sha256();size=0
        with path.open('rb') as src,archive.open(folder+'/'+item['archive_path'],'w',force_zip64=True) as dst:
            while True:
                block=src.read(1024*1024)
                if not block:break
                size+=len(block)
                if size>item['bytes']:raise HTTPException(409,'素材在打包期间增长，未发布该版本。')
                digest.update(block);dst.write(block)
        if size!=item['bytes'] or digest.hexdigest()!=item['sha256']:raise HTTPException(409,'素材在打包期间发生变化，未发布该版本。')
        entries.append({'path':item['archive_path'],'bytes':size,'sha256':digest.hexdigest()})
    return entries
