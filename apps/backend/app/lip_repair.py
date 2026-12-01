"""Local short-video mouth-edit candidates; original media and creative assets are never replaced."""
import json,os,subprocess,threading,time
from fractions import Fraction
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from app.main import connect,now,find_media_binary
from app.data_paths import DATA_ROOT
from app import agent_platform as agent,semantic_review as visual,video_review,project_media,local_avatar,compute_serial

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/lip-repairs',tags=['lip-repairs'])
OUTPUT=DATA_ROOT/'lip_repairs';sha=video_review.sha
MANIFEST_SHA='7b27e1b5a73c5e62c72bfdddf0ab81782ec22232514d6a6150b2042d3b381d08'
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS lip_repair_jobs(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,request_key TEXT NOT NULL,fingerprint TEXT NOT NULL,
      media_id TEXT NOT NULL,source_sha256 TEXT NOT NULL,basis TEXT NOT NULL,spec TEXT NOT NULL,status TEXT NOT NULL,
      task_id TEXT NOT NULL,helper_pid INTEGER,lease_until REAL,result TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      UNIQUE(project_id,run_id,request_key))''')

def helper_path():return visual.helper_path().with_name('local_video_lip_repair.py')
def signature():
    cfg={'python':os.environ.get('80ERA_REPAIR_PYTHON',r'D:\python_80era\python.exe'),
        'models':os.environ.get('80ERA_REPAIR_MODELS',str(DATA_ROOT/'models/musetalk')),
        'face_model':os.environ.get('80ERA_LIP_FACE_MODEL',str(DATA_ROOT/'models/lipsync/face_landmarker.task'))}
    manifest=Path(cfg['models'])/'manifest.json'
    if not Path(cfg['python']).is_file() or not helper_path().is_file() or not manifest.is_file() or not Path(cfg['face_model']).is_file():raise ValueError('缺少本地修复脚本、Python或模型文件；不会自动下载或使用云端。')
    if sha(manifest)!=MANIFEST_SHA:raise ValueError('MuseTalk固定模型清单不同，不能混用权重。')
    stats={}
    for f in json.loads(manifest.read_text(encoding='utf-8'))['files']:
        path=Path(cfg['models'])/f['file']
        if not path.is_file() or path.stat().st_size!=f['bytes']:raise ValueError('修复权重缺失或大小不同：'+f['file'])
        stat=path.stat();stats[f['file']]=[stat.st_size,stat.st_mtime_ns]
    return {**cfg,'helper_sha256':sha(helper_path()),'manifest_sha256':MANIFEST_SHA,'model_stats':stats}
def load(con,pid,rid,jid):
    agent.fetch_run(con,pid,rid);row=con.execute('SELECT * FROM lip_repair_jobs WHERE id=? AND project_id=? AND run_id=?',(jid,pid,rid)).fetchone()
    if not row:raise HTTPException(404,'没有本流程的嘴型修复候选任务。')
    return dict(row)
def snapshot(job):
    r=dict(job);r['spec']=json.loads(r['spec']);r['spec'].pop('engine',None);r['result']=json.loads(r['result']) if r['result'] else None;r.pop('lease_until',None);return r
def check(con,job):
    run,ctx,path=visual.source(con,job['project_id'],job['run_id'],job['media_id'])
    if agent.digest(ctx)!=job['basis'] or sha(path)!=job['source_sha256']:raise HTTPException(409,'源片或上游依据已变化；原记录保留，不能沿用此次候选。')
    return path
def child_alive(job):
    if not job.get('helper_pid'):return False
    import psutil
    try:
        args=psutil.Process(job['helper_pid']).cmdline()
        return any(Path(a).name=='local_video_lip_repair.py' for a in args) and any(job['id'] in a for a in args)
    except psutil.NoSuchProcess:return False
    except psutil.AccessDenied:return True

@router.get('')
def listing(project_id:str,run_id:str):
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id);sources={}
        for ref in project_media.references(con,project_id,run['episode_no']):
            if ref['kind'] not in ('video','final'):continue
            row=con.execute('SELECT id,filename,mime_type FROM media_assets WHERE id=?',(ref['media_id'],)).fetchone()
            if row and row['mime_type'].startswith('video/'):sources[row['id']]=dict(row)
        return {'sources':list(sources.values()),'jobs':[snapshot(dict(r)) for r in con.execute('SELECT * FROM lip_repair_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))]}
@router.get('/capabilities')
def capabilities(project_id:str,run_id:str):
    with connect() as con:agent.fetch_run(con,project_id,run_id)
    try:signature();return {'available':True,'notice':'模型文件清单就绪；执行时仍会核对完整权重哈希和可用GPU。仅生成2～8秒单人短片候选，不代表质量通过。','local_only':True}
    except (OSError,ValueError) as exc:return {'available':False,'blocking':str(exc),'local_only':True}

class Create(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    request_key:str=Field(min_length=8,max_length=100)
    media_id:str=Field(min_length=1,max_length=100)
    confirmed:bool=False
    single_face_confirmed:bool=False
    model_scope_acknowledged:bool=False

@router.post('',status_code=201)
def create(project_id:str,run_id:str,body:Create):
    if not (body.confirmed and body.single_face_confirmed and body.model_scope_acknowledged):raise HTTPException(400,'请核对单人短片、模型范围并确认生成独立候选；不替换原片或原音轨。')
    fingerprint=agent.digest({'media_id':body.media_id,'request_key':body.request_key})
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');run=agent.fetch_run(con,project_id,run_id)
        old=con.execute('SELECT * FROM lip_repair_jobs WHERE project_id=? AND run_id=? AND request_key=?',(project_id,run_id,body.request_key)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise HTTPException(409,'请求编号已用于其他内容。')
            return snapshot(dict(old))
        if con.execute("SELECT 1 FROM lip_repair_jobs WHERE project_id=? AND run_id=? AND status IN ('queued','running')",(project_id,run_id)).fetchone() or any(child_alive(dict(r)) for r in con.execute('SELECT * FROM lip_repair_jobs WHERE helper_pid IS NOT NULL')):raise HTTPException(409,'已有候选任务或遗留子进程，先等待并核对。')
        ctx=agent.current(con,run,body.revision);_,_,path=visual.source(con,project_id,run_id,body.media_id)
        try:
            source_sha=sha(path);meta=video_review.probe(path);engine=signature()
            if not meta['has_audio'] or not 2<=meta['duration_sec']<=8.05 or max(meta['width'],meta['height'])>1280:raise ValueError('先选择2～8秒、含原音轨、最长边不超过1280像素的单人镜头短片。长片请先按镜头导出。')
            rates=video_review.run_command([find_media_binary('ffprobe'),'-v','error','-select_streams','v:0','-show_entries','stream=r_frame_rate,avg_frame_rate','-of','json',str(path)],30)
            if rates.returncode:raise ValueError('无法确认源片帧率。')
            stream=json.loads(rates.stdout)['streams'][0];fps=Fraction(stream['avg_frame_rate'])
            if fps!=Fraction(stream['r_frame_rate']) or not 15<=float(fps)<=60:raise ValueError('目前仅支持15～60fps恒定帧率短片；未重定时可变帧率原片。')
            audio=video_review.run_command([find_media_binary('ffprobe'),'-v','error','-select_streams','a:0','-show_entries','stream=codec_name','-of','json',str(path)],30)
            if audio.returncode or json.loads(audio.stdout)['streams'][0]['codec_name']!='aac':raise ValueError('当前候选预览需要原音轨为AAC的短片；没有自动转换或替换原声。')
            meta['fps']=float(fps)
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:raise HTTPException(409,str(exc)) from exc
        jid=agent.uid('repair');tid=agent.uid('rtask');stamp=now()
        spec={'engine':engine,'source_metadata':meta,'manual_review':None,'grants':{'single_face':True,'model_scope':True,'local_only':True}}
        con.execute('INSERT INTO lip_repair_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(jid,project_id,run_id,body.request_key,fingerprint,body.media_id,source_sha,agent.digest(ctx),agent.packed(spec),'queued',tid,None,None,None,None,stamp,stamp))
        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(tid,'lip_repair','queued','local',agent.packed({'repair_job_id':jid}),None,None,stamp,stamp))
        return snapshot(load(con,project_id,run_id,jid))

def resources():
    from app.main import _nvidia_smi_snapshot
    snap=_nvidia_smi_snapshot()
    if not snap.get('available') or not any(g['memory_free_mb']>=6144 for g in snap['gpus']):raise ValueError('本次试修需要至少6GB空闲显存；没有自动卸载或结束其他模型。')
    try:
        queue=local_avatar.api_json('/queue')
        if queue.get('queue_running') or queue.get('queue_pending'):raise ValueError('ComfyUI有外部任务，请完成后明确新建试修；不会中断其任务。')
    except OSError as exc:
        # A refused local connection means no ComfyUI queue is running there.
        if '10061' not in str(exc) and 'refused' not in str(exc).lower():raise ValueError('不能确定本地生成服务状态，未启动试修。') from exc

class UnknownLocalExecution(RuntimeError):uncertain=True
def run_helper(request,output,on_pid):
    cfg=json.loads(request.read_text(encoding='utf-8'))
    with (request.parent/'private.log').open('wb') as log:
        process=subprocess.Popen([cfg['python'],str(helper_path()),str(request)],stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        try:on_pid(process.pid);code=process.wait(timeout=600)
        except BaseException as exc:
            try:
                if process.poll() is None:process.kill();process.wait(timeout=30)
            except Exception as stop_error:raise UnknownLocalExecution('无法确认自己的修复子进程已停止，未自动重试。') from stop_error
            raise exc
    if code or not output.is_file():raise ValueError('本地试修失败；原片保留，请核对本次私有日志。')
    if output.stat().st_size>100000:raise ValueError('候选结果超出限制。')
    return json.loads(output.read_text(encoding='utf-8'))

def validate(job,folder,raw):
    spec=json.loads(job['spec']);request=folder/'request.json'
    if raw.get('request_sha256')!=sha(request) or raw.get('source_sha256')!=job['source_sha256'] or raw.get('model_manifest_sha256')!=MANIFEST_SHA or raw.get('cloud_calls')!=0 or raw.get('automatic_quality_pass') is not False:raise ValueError('候选来源或范围校验失败。')
    if raw.get('lossless_outside_mask_max_difference')!=0 or not raw.get('original_audio_stream_copied') or raw.get('source_frames_looped') is not False or raw.get('mean_changed_area_pixel_difference',0)<=0:raise ValueError('候选没有满足原帧、原声和局部编辑约束。')
    for name,key in (('candidate-master.mkv','master_sha256'),('candidate-preview.mp4','preview_sha256')):
        path=folder/name
        if not path.is_file() or path.is_symlink() or sha(path)!=raw.get(key):raise ValueError('候选文件缺失或变化。')
        meta=video_review.probe(path)
        if (meta['width'],meta['height'])!=(spec['source_metadata']['width'],spec['source_metadata']['height']) or abs(meta['duration_sec']-spec['source_metadata']['duration_sec'])>.12:raise ValueError('候选尺寸或时长与原片不符。')
    for name,digest in raw.get('mask_sha256',{}).items():
        if Path(name).name!=name or not (folder/'masks'/name).is_file() or sha(folder/'masks'/name)!=digest:raise ValueError('编辑遮罩证据变化。')
    if len(raw.get('mask_sha256',{}))!=raw['frames']:raise ValueError('没有保留每帧编辑遮罩。')
    return {'audit':{k:v for k,v in raw.items() if k not in ('video','master')},'helper_sha256':spec['engine']['helper_sha256'],
        'scope':'short_single_face_mouth_edit_candidate','automatic_quality_pass':False,'original_media_replaced':False}

def collect(job,result):
    from app import quick_test
    with connect() as con:check(con,job);run=agent.fetch_run(con,job['project_id'],job['run_id'])
    media={}
    for role,name in (('master','candidate-master.mkv'),('preview','candidate-preview.mp4')):
        filename=job['id']+'-'+name
        with connect() as con:existing=con.execute("SELECT * FROM media_assets WHERE purpose='lip-repair-candidate' AND filename=? ORDER BY rowid LIMIT 1",(filename,)).fetchone()
        if existing:
            if sha(project_media.source(dict(existing)))!=result['audit'][role+'_sha256']:raise ValueError('已登记候选发生变化，未重复登记或覆盖。')
            mid=existing['id']
        else:mid=quick_test.register_media(str(OUTPUT/job['id']/name),'lip-repair-candidate',filename)
        with connect() as con:
            con.execute('BEGIN IMMEDIATE');check(con,job)
            prior=con.execute('SELECT included FROM project_media_refs WHERE project_id=? AND media_id=?',(job['project_id'],mid)).fetchone()
            project_media.register(con,job['project_id'],run['episode_no'],'',mid,'video',preserve_selection=True)
            if not prior:con.execute('UPDATE project_media_refs SET included=0 WHERE project_id=? AND media_id=?',(job['project_id'],mid))
        media[role]=mid
    return {**result,'media':media}

def execute(task):
    jid=json.loads(task['payload'])['repair_job_id'];stop=threading.Event()
    with connect() as con:
        row=con.execute("SELECT * FROM lip_repair_jobs WHERE id=? AND task_id=? AND status='queued'",(jid,task['id'])).fetchone()
        if not row:
            con.execute("UPDATE tasks SET status='failed',error='修复任务状态不允许执行',updated_at=? WHERE id=?",(now(),task['id']));return
        job=dict(row);con.execute("UPDATE lip_repair_jobs SET status='running',lease_until=?,updated_at=? WHERE id=?",(time.time()+60,now(),jid))
    def heartbeat():
        while not stop.wait(10):
            with connect() as con:con.execute("UPDATE lip_repair_jobs SET lease_until=? WHERE id=? AND status='running'",(time.time()+60,jid))
    threading.Thread(target=heartbeat,daemon=True).start()
    try:
        with connect() as con:path=check(con,job)
        spec=json.loads(job['spec'])
        if signature()!=spec['engine']:raise ValueError('模型或执行器已变化，请新建候选。')
        resources();folder=OUTPUT/jid;folder.mkdir(parents=True,exist_ok=False);request=folder/'request.json'
        request.write_text(agent.packed({**spec['engine'],'video':str(path),'source_sha256':job['source_sha256'],'ffmpeg':find_media_binary('ffmpeg')}),encoding='utf-8')
        def on_pid(pid):
            with connect() as con:con.execute('UPDATE lip_repair_jobs SET helper_pid=? WHERE id=?',(pid,jid))
        raw=run_helper(request,folder/'result.json',on_pid);result=validate(job,folder,raw)
        result=collect(job,result)
        with connect() as con:
            check(con,job);con.execute("UPDATE lip_repair_jobs SET status='review',result=?,lease_until=NULL,error=NULL,updated_at=? WHERE id=?",(agent.packed(result),now(),jid))
            con.execute("UPDATE tasks SET status='succeeded',result=?,updated_at=? WHERE id=?",(agent.packed({'repair_job_id':jid,'candidate_only':True}),now(),task['id']))
    except Exception as exc:
        with connect() as con:
            con.execute("UPDATE lip_repair_jobs SET status=?,error=?,lease_until=NULL,updated_at=? WHERE id=?",('needs_attention' if getattr(exc,'uncertain',False) else 'failed',str(exc)[:1600],now(),jid))
            con.execute("UPDATE tasks SET status='failed',error=?,updated_at=? WHERE id=?",(str(exc)[:1600],now(),task['id']))
        if getattr(exc,'uncertain',False):raise
    finally:stop.set()

def recover():
    with connect() as con:
        for row in con.execute("SELECT id,task_id FROM lip_repair_jobs WHERE status IN ('queued','running') AND lease_until IS NOT NULL AND lease_until<?",(time.time(),)).fetchall():
            con.execute("UPDATE lip_repair_jobs SET status='needs_attention',error='执行中断；保留候选和原片，未自动重新生成。',updated_at=? WHERE id=?",(now(),row['id']))
            con.execute("UPDATE tasks SET status='failed',error='修复候选执行中断，未自动重试',updated_at=? WHERE id=?",(now(),row['task_id']))

class RecoverInput(BaseModel):
    confirmed:bool=False

@router.post('/{job_id}/recover')
def recover_result(project_id:str,run_id:str,job_id:str,body:RecoverInput):
    if not body.confirmed:raise HTTPException(400,'请确认只恢复原候选，不重新生成。')
    with connect() as con:
        job=load(con,project_id,run_id,job_id)
        if job['status']!='needs_attention' or child_alive(job):raise HTTPException(409,'原子进程仍在运行或任务不是中断状态。')
        check(con,job)
    folder=OUTPUT/job_id;path=folder/'result.json'
    try:
        if not path.is_file() or path.stat().st_size>100000:raise ValueError('没有可核对的完整候选结果，请保留记录；新尝试需另行确认。')
        raw=json.loads(path.read_text(encoding='utf-8'))
        if raw.get('helper_pid'):
            alive={**job,'helper_pid':raw['helper_pid']}
            if child_alive(alive):raise ValueError('原子进程仍在清理，请等待其结束。')
        result=collect(job,validate(job,folder,raw))
    except (ValueError,OSError,KeyError,TypeError) as exc:raise HTTPException(409,str(exc)) from exc
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');latest=load(con,project_id,run_id,job_id)
        if latest['status']!='needs_attention':raise HTTPException(409,'任务已变化，请刷新。')
        check(con,job);con.execute("UPDATE lip_repair_jobs SET status='review',result=?,error=NULL,lease_until=NULL,updated_at=? WHERE id=?",(agent.packed(result),now(),job_id))
        con.execute("UPDATE tasks SET status='succeeded',result=?,error=NULL,updated_at=? WHERE id=?",(agent.packed({'repair_job_id':job_id,'recovered_without_generation':True}),now(),job['task_id']))
        return snapshot(load(con,project_id,run_id,job_id))

class HumanReview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    decision:Literal['keep_candidate','reject_candidate']
    original_compared:bool=False
    limits_acknowledged:bool=False
    note:str=Field(min_length=1,max_length=2000)

@router.post('/{job_id}/review')
def review(project_id:str,run_id:str,job_id:str,body:HumanReview):
    if not body.original_compared or not body.limits_acknowledged or not body.note.strip():raise HTTPException(400,'请实际对照原片、核对嘴型与人物连续性并记录意见。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');job=load(con,project_id,run_id,job_id);spec=json.loads(job['spec'])
        if job['status']!='review' or body.revision!=0:raise HTTPException(409,'本次候选已处理或尚未完成。')
        check(con,job)
        result=json.loads(job['result']);folder=OUTPUT/job_id
        for role,name in (('master','candidate-master.mkv'),('preview','candidate-preview.mp4')):
            if not (folder/name).is_file() or sha(folder/name)!=result['audit'][role+'_sha256']:raise HTTPException(409,'候选证据变化。')
            row=con.execute('SELECT * FROM media_assets WHERE id=?',(result['media'][role],)).fetchone()
            if not row or sha(project_media.source(dict(row)))!=result['audit'][role+'_sha256']:raise HTTPException(409,'已归集候选变化，请重新核对。')
        spec['manual_review']={**body.model_dump(),'at':now(),'method':'human_candidate_only'}
        con.execute('UPDATE lip_repair_jobs SET status=?,spec=?,updated_at=? WHERE id=?',('kept_candidate' if body.decision=='keep_candidate' else 'rejected_candidate',agent.packed(spec),now(),job_id))
        return snapshot(load(con,project_id,run_id,job_id))
