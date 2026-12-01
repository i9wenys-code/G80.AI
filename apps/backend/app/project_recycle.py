"""Reversible project removal with impact preview, local backup and optimistic checks."""
import hashlib,json,sqlite3,uuid
from contextlib import closing
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now
from app.data_paths import DATA_ROOT,DB_PATH

router=APIRouter(prefix='/api/v1/project-recycle',tags=['project-recycle'])
BACKUP_ROOT=DATA_ROOT/'project_recycle_backups'
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS project_recycle_bin(project_id TEXT PRIMARY KEY,deleted_at TEXT NOT NULL,
      backup_name TEXT NOT NULL,backup_sha256 TEXT NOT NULL,FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE)''')
    con.execute('''CREATE TABLE IF NOT EXISTS project_recycle_events(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,
      action TEXT NOT NULL,created_at TEXT NOT NULL,details TEXT NOT NULL)''')

def raw_project(con,pid):
    row=con.execute('SELECT * FROM projects WHERE id=?',(pid,)).fetchone()
    if not row:raise HTTPException(404,'项目不存在。')
    return dict(row)

# 表名 → 人话。回收站预览、永久清理的拦截提示都用这一份，避免同一个表在两处叫两个名字。
TABLES=[('project_specs','项目参数（画幅/尺寸/帧率）'),('agent_video_reviews','视频技术检查与抽帧记录'),('project_media_refs','本集素材关联'),('agent_runs','Agent流程'),('agent_steps','Agent提案'),('agent_media_links','镜头媒体关联'),('agent_handoffs','试拍交接'),('agent_events','Agent确认与审阅记录'),('script_drafts','已保存草稿'),('project_file_episodes','独立分集文档'),('storyboard_boards','分镜'),('visual_assets','项目资产'),('project_file_releases','已发布版本'),('director_plans','导演方案'),('director_plan_changes','导演变更记录'),('project_workflow_checkpoints','制作进度'),('visual_asset_bindings','镜头资产绑定'),('visual_asset_refs','资产引用'),('production_runs','生产记录'),('trial_productions','试生产记录'),('batch_items','批次任务'),('editor_timelines','剪辑时间轴'),('quality_reviews','质检报告')]
LABELS=dict(TABLES)

def label_of(table):
    return LABELS.get(table,table)

def preview_data(con,pid):
    p=raw_project(con,pid);related={};counts=[];blocking=[]
    for table,label in TABLES:
        if 'project_id' not in {r[1] for r in con.execute(f'PRAGMA table_info({table})')}:continue
        rows=[dict(r) for r in con.execute(f'SELECT * FROM {table} WHERE project_id=? ORDER BY rowid',(pid,))]
        related[table]=rows;counts.append({'label':label,'count':len(rows)})
        if table in ('production_runs','trial_productions','batch_items') and any(r.get('status') in ('queued','running','processing','pending') for r in rows):blocking.append('项目仍有排队或运行中的生产任务，请完成或取消后再试。')
    for row in con.execute("SELECT payload FROM tasks WHERE status IN ('queued','running','processing','pending')"):
        try:payload=json.loads(row['payload'])
        except (TypeError,ValueError):payload={}
        if payload.get('project_id')==pid or payload.get('project_name')==p['name'] or not payload.get('project_id') and not payload.get('project_name'):blocking.append('存在本项目或无法明确归属的活动任务，请完成后再清理。')
    from app import full_episode
    jobs=list(full_episode._JOBS.values())
    seen={job.get('job_id') for job in jobs}
    for path in full_episode.JOBS_ROOT.glob('*.json'):
        try:
            job=json.loads(path.read_text(encoding='utf-8'))
            if job.get('job_id') not in seen:jobs.append(job)
        except (OSError,ValueError):continue
    for job in jobs:
        spec=job.get('spec') or {}
        if job.get('status') in ('queued','running') and (spec.get('project_id')==pid or spec.get('project_name')==p['name']):blocking.append('项目仍有正在执行的整集任务。')
    basis=hashlib.sha256(json.dumps([p,related],ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
    return {'project':p,'counts':counts,'blocking':list(dict.fromkeys(blocking)),'basis':basis,'trashed':bool(con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(pid,)).fetchone()),'notice':'移入回收站会从普通项目列表隐藏，正文、分镜、资产、版本及媒体保留，可恢复加载；不会释放磁盘空间。'}

@router.get('')
def list_items():
    with connect() as con:items=[dict(r) for r in con.execute('SELECT p.*,b.deleted_at,b.backup_name,b.backup_sha256 FROM project_recycle_bin b JOIN projects p ON p.id=b.project_id ORDER BY b.deleted_at DESC')]
    return {'items':items}

@router.get('/{project_id}/preview')
def preview(project_id:str):
    with connect() as con:return preview_data(con,project_id)

class TrashRequest(BaseModel):
    confirmed:bool=False
    typed_name:str=Field(max_length=160)
    basis:str=Field(min_length=64,max_length=64)

def backup_database(path):
    with closing(sqlite3.connect('file:'+DB_PATH.as_posix()+'?mode=ro',uri=True)) as source,closing(sqlite3.connect(path)) as target:source.backup(target)
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

@router.post('/{project_id}/trash')
def trash(project_id:str,body:TrashRequest):
    with connect() as con:before=preview_data(con,project_id)
    if not body.confirmed or body.typed_name!=before['project']['name']:raise HTTPException(400,'请核对关联内容，并输入完整项目名称确认。')
    if before['trashed']:raise HTTPException(409,'项目已在回收站中。')
    if before['blocking']:raise HTTPException(409,'；'.join(before['blocking']))
    if before['basis']!=body.basis:raise HTTPException(409,'项目内容已变化，请重新预览后确认。')
    name='before-recycle-'+uuid.uuid4().hex+'.db';path=BACKUP_ROOT/name
    try:
        BACKUP_ROOT.mkdir(parents=True,exist_ok=True)
        digest=backup_database(path)
        with connect() as con:
            con.execute('BEGIN IMMEDIATE');current=preview_data(con,project_id)
            if current['trashed'] or current['basis']!=body.basis or current['blocking']:raise HTTPException(409,'项目状态或关联内容变化，请重新预览。')
            stamp=now();con.execute('INSERT INTO project_recycle_bin VALUES(?,?,?,?)',(project_id,stamp,name,digest))
            con.execute('INSERT INTO project_recycle_events VALUES(?,?,?,?,?)',('pr-'+uuid.uuid4().hex,project_id,'trash',stamp,json.dumps({'counts':current['counts'],'backup_name':name,'backup_sha256':digest},ensure_ascii=False)))
        return {'project':current['project'],'backup_name':name,'backup_sha256':digest,'message':'已移入回收站，关联内容完整保留，可恢复后加载。'}
    except (OSError,sqlite3.Error) as exc:
        path.unlink(missing_ok=True);raise HTTPException(503,'本机备份或数据库操作未成功，项目未移入回收站，请检查存储空间后重试。') from exc
    except Exception:
        path.unlink(missing_ok=True);raise

class RestoreRequest(BaseModel):
    confirmed:bool=False

@router.post('/{project_id}/restore')
def restore(project_id:str,body:RestoreRequest):
    if not body.confirmed:raise HTTPException(400,'请确认恢复项目。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');p=raw_project(con,project_id)
        if not con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(project_id,)).fetchone():raise HTTPException(409,'项目不在回收站。')
        con.execute('DELETE FROM project_recycle_bin WHERE project_id=?',(project_id,))
        con.execute('INSERT INTO project_recycle_events VALUES(?,?,?,?,?)',('pr-'+uuid.uuid4().hex,project_id,'restore',now(),'{}'))
    return {'project':p,'message':'项目已恢复，原状态、编号及关联内容保留。'}
