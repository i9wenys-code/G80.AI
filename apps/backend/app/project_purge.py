"""Fail-closed permanent cleanup of explicitly recycled, core-only projects."""
import hashlib,json,logging,os,re,sqlite3,uuid,zipfile
from contextlib import closing
from pathlib import Path
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now
from app.data_paths import DATA_ROOT
from app import project_recycle as recycle,project_files,full_episode
from app.project_job_cleanup import inspect_jobs,source_file,archive_name
from app import project_history_cleanup as history

router=APIRouter(prefix='/api/v1/project-recycle',tags=['project-purge'])
BACKUP_ROOT=DATA_ROOT/'project_purge_backups'
CORE=('project_specs','script_drafts','storyboard_boards','project_file_episodes','project_file_releases','project_file_asset_codes','director_plans','director_plan_changes','project_workflow_checkpoints','project_completion_events','visual_asset_bindings','visual_asset_refs','visual_assets','agent_runs','agent_steps','agent_media_links','agent_handoffs','agent_events','project_media_refs','agent_video_reviews','editor_timelines','quality_reviews')
KEEP=('project_recycle_bin','project_recycle_events')
# 项目的产出记录：试生产 / 生产运行 / 批次任务。它们属于项目，永久清理时随项目一起删。
# 这张单子曾经缺这三张表，结果是「做过一次试生产（哪怕替身 synthetic）的项目就永远删不掉」，
# 界面上表现为「确认永久清理」一直是灰的——用户看到的就是「删除不能用」。
# 删除顺序里它们排在 agent_handoffs / quality_reviews 之后，所以 trial_id、quality_review_id
# 这些指过来的列不会留下悬空引用。
PRODUCTION=('trial_productions','production_runs','batch_items')
def ident(value):return '"'+value.replace('"','""')+'"'
def marks(ids):return ','.join('?' for _ in ids)
def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def selected(con,pids):
    return [dict(r) for r in con.execute(f'SELECT p.* FROM projects p JOIN project_recycle_bin b ON b.project_id=p.id WHERE p.id IN ({marks(pids)}) ORDER BY p.id',pids)]

def plan(con,pids,all_items=False,include_episode_jobs=False,include_agent_history=False):
    pids=sorted(set(pids))
    if not pids or len(pids)>100:raise HTTPException(400,'请选择1～100个回收项目；超过100个请分批处理。')
    projects=selected(con,pids)
    if len(projects)!=len(pids):raise HTTPException(409,'所选项目已恢复或不存在，请刷新回收站。')
    if all_items and {r[0] for r in con.execute('SELECT project_id FROM project_recycle_bin')}!=set(pids):raise HTTPException(409,'回收站项目列表已变化，请重新预览。')
    blocked=[];rows={};files=[]
    for p in projects:blocked.extend(recycle.preview_data(con,p['id'])['blocking'])
    for table, in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        columns={r[1] for r in con.execute(f'PRAGMA table_info({ident(table)})')}
        if 'project_id' in columns:
            found=[dict(r) for r in con.execute(f'SELECT * FROM {ident(table)} WHERE project_id IN ({marks(pids)}) ORDER BY rowid',pids)]
            if found:rows[table]=found
            # 试生产/生产记录/批次任务是项目产出，清理时一并消失，不算拦截项。
            if found and table not in CORE+KEEP+PRODUCTION+(history.TABLES if include_agent_history else ()):
                blocked.append(f'{recycle.label_of(table)}（{table}，{len(found)} 条）还没纳入永久清理，已拦下以免误删。'
                               f'要连它一起清，得先把 {table} 加进白名单（app/project_purge.py 的 CORE 或 PRODUCTION）。')
        elif 'project_name' in columns:
            names=[p['name'] for p in projects]
            if con.execute(f'SELECT 1 FROM {ident(table)} WHERE project_name IN ({marks(names)}) LIMIT 1',names).fetchone():blocked.append(f'{recycle.label_of(table)}（{table}）有只按项目名关联的旧记录，无法确认归属，暂不清理。')
    # 补 project_id 之前写入的剪辑时间轴/质检报告只有名字。它们会跟着名字一起被清掉，
    # 预览里就必须如实显示，否则清理"完成"之后才冒出看不见的遗留行。
    names=[p['name'] for p in projects]
    for table in ('editor_timelines','quality_reviews'):
        columns={r[1] for r in con.execute(f'PRAGMA table_info({ident(table)})')}
        if 'project_id' not in columns or 'project_name' not in columns:continue
        legacy=[dict(r) for r in con.execute(f'SELECT * FROM {ident(table)} WHERE project_id IS NULL AND project_name IN ({marks(names)}) ORDER BY rowid',names)]
        if legacy:rows.setdefault(table,[]).extend(legacy)
    assets=[a['id'] for a in rows.get('visual_assets',[])]
    if any(a['scope']!='project' for a in rows.get('visual_assets',[])):blocked.append('存在共享资产所有权记录，请先整理共享范围。')
    if assets:
        for table in ('visual_asset_refs','visual_asset_bindings','project_file_asset_codes'):
            if con.execute(f'SELECT 1 FROM {table} WHERE asset_id IN ({marks(assets)}) AND (project_id IS NULL OR project_id NOT IN ({marks(pids)})) LIMIT 1',[*assets,*pids]).fetchone():blocked.append('项目资产仍被其他项目或未归属镜头引用。')
        if con.execute(f'SELECT 1 FROM project_file_asset_refs r JOIN project_file_episodes e ON e.id=r.episode_id WHERE r.asset_id IN ({marks(assets)}) AND e.project_id NOT IN ({marks(pids)}) LIMIT 1',[*assets,*pids]).fetchone():blocked.append('其他项目分集仍引用本项目资产。')
        for row in con.execute(f'SELECT snapshot FROM project_file_releases WHERE project_id NOT IN ({marks(pids)}) AND snapshot IS NOT NULL',pids):
            try:
                if any(a.get('id') in assets for a in json.loads(row['snapshot']).get('assets',[])):blocked.append('其他项目已发布快照仍引用本项目资产。')
            except (ValueError,AttributeError,TypeError):blocked.append('存在无法读取的其他项目版本快照，不能确认共享资产引用。')
        rows['visual_asset_versions']=[dict(r) for r in con.execute(f'SELECT * FROM visual_asset_versions WHERE asset_id IN ({marks(assets)}) ORDER BY rowid',assets)]
    episodes=[e['id'] for e in rows.get('project_file_episodes',[])]
    if episodes:rows['project_file_asset_refs']=[dict(r) for r in con.execute(f'SELECT * FROM project_file_asset_refs WHERE episode_id IN ({marks(episodes)}) ORDER BY rowid',episodes)]
    history_tasks,history_blocked=history.inspect(con,pids,rows,include_agent_history);blocked.extend(history_blocked)
    history_task_ids={t['id'] for t in history_tasks}
    if history_tasks:rows['agent_tasks']=history_tasks
    for table, in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        if table in CORE+KEEP+PRODUCTION+('visual_asset_versions','project_file_asset_refs')+(history.TABLES if include_agent_history else ()):continue
        columns={r[1] for r in con.execute(f'PRAGMA table_info({ident(table)})')}
        for column,owned in [('asset_id',assets),('episode_id',episodes),('board_id',[b['id'] for b in rows.get('storyboard_boards',[])]),('task_id',[s['task_id'] for s in rows.get('agent_steps',[]) if s['task_id']])]:
            if owned and column in columns and con.execute(f'SELECT 1 FROM {ident(table)} WHERE {ident(column)} IN ({marks(owned)}) LIMIT 1',owned).fetchone():blocked.append(f'{table} 存在未分类引用，暂不清理。')
    for row in con.execute('SELECT * FROM tasks'):
        if row['id'] in history_task_ids:continue
        try:
            owner=json.loads(row['payload'])
            if owner.get('project_id') in pids or owner.get('project_name') in [p['name'] for p in projects]:
                owned_steps={s['id'] for s in rows.get('agent_steps',[])}
                if row['task_type']=='agent_proposal' and owner.get('agent_step_id') in owned_steps and row['status'] in ('succeeded','failed','cancelled'):
                    rows.setdefault('agent_tasks',[]).append(dict(row))
                else:blocked.append('存在关联的通用任务历史或活动任务，需专门清理流程，当前保留。')
        except (ValueError,AttributeError,TypeError):continue
    for table,column,owned in [('project_file_episodes','board_id',[b['id'] for b in rows.get('storyboard_boards',[])]),('project_file_episodes','source_draft_id',[d['id'] for d in rows.get('script_drafts',[])])]:
        if owned and con.execute(f'SELECT 1 FROM {table} WHERE {column} IN ({marks(owned)}) AND project_id NOT IN ({marks(pids)}) LIMIT 1',[*owned,*pids]).fetchone():blocked.append('其他项目仍引用待清理的剧本或分镜。')
    root=project_files.RELEASE_ROOT.resolve()
    for release in rows.get('project_file_releases',[]):
        rid=release['id']
        if release['status']!='ready':blocked.append('版本包尚在构建，请完成后再清理。');continue
        if not re.fullmatch(r'pv-[0-9a-f]{32}',rid):blocked.append('版本文件标识无效，无法安全定位。');continue
        path=project_files.RELEASE_ROOT/(rid+'.zip')
        if path.is_symlink() or root not in path.resolve().parents:blocked.append('版本文件路径越界或为链接，不执行清理。');continue
        if not path.is_file():blocked.append('存在缺失的版本ZIP，无法建立完整清理备份。');continue
        digest=sha(path)
        if digest!=release['sha256']:blocked.append('版本ZIP校验失败，请先恢复正确文件。');continue
        files.append({'name':path.name,'bytes':path.stat().st_size,'sha256':digest})
    jobs,job_files,job_blocking=inspect_jobs(con,projects,include_episode_jobs)
    files.extend(job_files);blocked.extend(job_blocking)
    preserved=[]
    if include_agent_history:
        from app import backup_center as backup
        try:
            for rel,path in backup._iter_scope_files():
                if rel!=backup.DB_REL:preserved.append({'path':rel,'bytes':path.stat().st_size,'sha256':sha(path)})
        except (OSError,RuntimeError) as exc:blocked.append('托管文件无法完整备份：'+str(exc))
    basis=hashlib.sha256(json.dumps([projects,rows,files,jobs,all_items,include_episode_jobs,include_agent_history,preserved],sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
    counts=[{'table':k,'count':len(v)} for k,v in rows.items() if k not in KEEP and v]
    return {'history_task_ids':sorted(history_task_ids),'agent_history_count':sum(len(rows.get(t,[])) for t in history.TABLES+history.AGENT_TABLES),'include_agent_history':include_agent_history,'preserved_files':preserved,'episode_jobs':jobs,'include_episode_jobs':include_episode_jobs,'project_ids':pids,'projects':projects,'counts':counts,'files':files,'blocking':list(dict.fromkeys(blocked)),'basis':basis,'all_items':all_items,'confirmation':'清空回收站' if all_items else projects[0]['name'],'notice':'永久删除已列出的项目记录、版本ZIP、明确纳入的任务与Agent审片历史。通用媒体、原版审片证据、模型、共享资产与旧备份保留；纳入历史时额外备份整个工作台托管文件，磁盘占用不保证下降。'}

@router.get('/purge-preview')
def preview(project_id:str|None=None,include_episode_jobs:bool=False,include_agent_history:bool=False):
    with connect() as con:
        pids=[project_id] if project_id else [r[0] for r in con.execute('SELECT project_id FROM project_recycle_bin')]
        return plan(con,pids,all_items=project_id is None,include_episode_jobs=include_episode_jobs,include_agent_history=include_agent_history)

class PurgeRequest(BaseModel):
    project_ids:list[str]=Field(min_length=1,max_length=100)
    all_items:bool=False
    include_episode_jobs:bool=False
    include_agent_history:bool=False
    confirmed:bool=False
    typed_confirmation:str=Field(max_length=160)
    basis:str=Field(min_length=64,max_length=64)

def make_backup(operation,planned):
    operation.mkdir(parents=True)
    database=operation/'database.db';digest=recycle.backup_database(database)
    with closing(sqlite3.connect('file:'+database.as_posix()+'?mode=ro',uri=True)) as con:
        if con.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise OSError('Backup database integrity failure')
    entries=[{'path':'database.db','sha256':digest}]+[{'path':archive_name(f),'sha256':f['sha256']} for f in planned['files']]+[{'path':'application/'+f['path'],'sha256':f['sha256']} for f in planned['preserved_files']]
    manifest={'project_ids':planned['project_ids'],'created_at':now(),'files':entries,'include_agent_history':planned['include_agent_history'],'restore_note':'数据库为整个工作台清理前快照，项目仍在回收站。application下为额外托管文件（不含模型及旧备份）。先用隔离恢复演练验证；不可覆盖当前工作台。'}
    bundle=operation/'backup.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
        z.write(database,'database.db')
        for f in planned['files']:z.write(source_file(f),archive_name(f))
        from app import backup_center as backup
        for f in planned['preserved_files']:z.write(backup.checked_path(backup.DATA_ROOT,f['path']),'application/'+f['path'])
        z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    with zipfile.ZipFile(bundle) as z:
        if z.testzip():raise OSError('Backup CRC failure')
        for entry in entries:
            with z.open(entry['path']) as f:
                if hashlib.file_digest(f,'sha256').hexdigest()!=entry['sha256']:raise OSError('Backup hash mismatch')
    database.unlink();return bundle,sha(bundle)

@router.post('/purge')
def purge(body:PurgeRequest):
    if len(set(body.project_ids))!=len(body.project_ids) or not body.all_items and len(body.project_ids)!=1:raise HTTPException(400,'单项目清理只能选择一个项目；批量需使用清空回收站。')
    with connect() as con:before=plan(con,body.project_ids,body.all_items,body.include_episode_jobs,body.include_agent_history)
    if not body.confirmed or body.typed_confirmation!=before['confirmation']:raise HTTPException(400,'请核对清单，勾选不可恢复确认并输入指定名称。')
    if before['blocking']:raise HTTPException(409,'；'.join(before['blocking']))
    if before['basis']!=body.basis:raise HTTPException(409,'清理范围或内容已变化，请重新预览。')
    operation=BACKUP_ROOT/('purge-'+uuid.uuid4().hex);moved=[];committed=False
    try:
        bundle,digest=make_backup(operation,before)
        (operation/'journal.json').write_text(json.dumps({'status':'backed_up','plan':before,'backup_sha256':digest},ensure_ascii=False,indent=2),encoding='utf-8')
        with full_episode._LOCK,connect() as con:
            con.execute('BEGIN IMMEDIATE');current=plan(con,body.project_ids,body.all_items,body.include_episode_jobs,body.include_agent_history)
            if current['basis']!=body.basis or current['blocking']:raise HTTPException(409,'备份期间数据发生变化，未执行清理，请重新预览。')
            stage=operation/'staged';stage.mkdir()
            for f in current['files']:
                source=source_file(f);target=stage/f['name']
                os.replace(source,target);moved.append((source,target))
            ids=current['project_ids'];episode_ids=[r[0] for r in con.execute(f'SELECT id FROM project_file_episodes WHERE project_id IN ({marks(ids)})',ids)]
            asset_ids=[r[0] for r in con.execute(f'SELECT id FROM visual_assets WHERE project_id IN ({marks(ids)})',ids)]
            if episode_ids:con.execute(f'DELETE FROM project_file_asset_refs WHERE episode_id IN ({marks(episode_ids)})',episode_ids)
            if asset_ids:con.execute(f'DELETE FROM visual_asset_versions WHERE asset_id IN ({marks(asset_ids)})',asset_ids)
            task_ids=[r[0] for r in con.execute(f'SELECT task_id FROM agent_steps WHERE project_id IN ({marks(ids)})',ids)]
            task_ids+=current['history_task_ids']
            if task_ids:con.execute(f'DELETE FROM tasks WHERE id IN ({marks(task_ids)})',task_ids)
            order=('project_specs','quality_reviews','editor_timelines','agent_video_reviews','project_media_refs','agent_media_links','agent_handoffs','agent_events','agent_steps','agent_runs','trial_productions','batch_items','production_runs','project_file_asset_codes' ,'visual_asset_bindings','visual_asset_refs','project_file_releases','project_file_episodes','storyboard_boards','script_drafts','director_plans','director_plan_changes','project_workflow_checkpoints','project_completion_events','visual_assets')
            for table in ((tuple(reversed(history.TABLES)) if body.include_agent_history else ())+order):con.execute(f'DELETE FROM {table} WHERE project_id IN ({marks(ids)})',ids)
            # 补 project_id 之前写入的剪辑时间轴/质检报告只有名字。项目永久删除后名字
            # 可能被新项目复用，留着这些老行等于给未来埋一条串数据的线索，一并清掉。
            legacy_names=[r['name'] for r in current['projects']]
            for table in ('editor_timelines','quality_reviews'):
                con.execute(f'DELETE FROM {table} WHERE project_id IS NULL AND project_name IN ({marks(legacy_names)})',legacy_names)
            con.execute(f'DELETE FROM project_recycle_bin WHERE project_id IN ({marks(ids)})',ids)
            con.execute(f'DELETE FROM projects WHERE id IN ({marks(ids)})',ids)
            for pid in ids:con.execute('INSERT INTO project_recycle_events VALUES(?,?,?,?,?)',('pe-'+uuid.uuid4().hex,pid,'purge',now(),json.dumps({'backup':str(bundle.relative_to(BACKUP_ROOT)),'sha256':digest,'project_ids':ids})))
        committed=True
        with full_episode._LOCK:
            for item in current['files']:
                if item.get('kind')=='episode_job':
                    full_episode._JOBS.pop(item['job_id'],None)
                    full_episode._CANCELLED.discard(item['job_id'])
        for source,target in moved:
            try:target.unlink()
            except OSError:pass  # A retained staged copy is harmless; never roll back a committed database here.
        try:(operation/'completed.json').write_text(json.dumps({'status':'completed','project_ids':ids}),encoding='utf-8')
        except OSError:pass
        return {'message':'永久清理完成，不能从回收站直接恢复；校验备份已保留。','project_ids':ids,'backup_name':str(bundle.relative_to(BACKUP_ROOT)),'backup_sha256':digest,'files_removed':len(moved)}
    except Exception as exc:
        logging.getLogger(__name__).exception('Project purge failed; retained recovery journal at %s',operation)
        if not committed:
            for source,target in reversed(moved):
                if target.exists():os.replace(target,source)
        if isinstance(exc,HTTPException):raise
        raise HTTPException(503,'清理未完成，请保留本机备份及journal记录后检查文件占用；不执行批量强制删除。') from exc
