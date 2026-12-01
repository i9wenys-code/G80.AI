"""Persistent local SyncNet interval measurements. Never a lip-quality acceptance or repair."""
import json,math,os,subprocess,threading,time
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,HTTPException
from fastapi.responses import FileResponse,Response
from pydantic import BaseModel,ConfigDict,Field
from app.main import connect,now,find_media_binary
from app.data_paths import DATA_ROOT
from app import agent_platform as agent,semantic_review as visual,audio_review as audio,video_review

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/lip-reviews',tags=['lip-reviews'])
OUTPUT=DATA_ROOT/'lip_reviews';sha=video_review.sha
MODEL_SHA='961e8696f888fce4f3f3a6c3d5b3267cf5b343100b238e79b2659bff2c605442'
FACE_SHA='64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff'
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS lip_review_jobs(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,request_key TEXT NOT NULL,fingerprint TEXT NOT NULL,
      media_id TEXT NOT NULL,source_sha256 TEXT NOT NULL,basis TEXT NOT NULL,spec TEXT NOT NULL,status TEXT NOT NULL,
      task_id TEXT NOT NULL,helper_pid INTEGER,lease_until REAL,report TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      UNIQUE(project_id,run_id,request_key))''')

def helper_path():return visual.helper_path().with_name('local_lip_sync.py')
def signature():
    cfg={'python':os.environ.get('80ERA_LIP_PYTHON',r'D:\python_80era\python.exe'),
         'model':os.environ.get('80ERA_LIP_MODEL',str(DATA_ROOT/'models/lipsync/syncnet_v2.model')),
         'face_model':os.environ.get('80ERA_LIP_FACE_MODEL',str(DATA_ROOT/'models/lipsync/face_landmarker.task'))}
    if not Path(cfg['python']).is_file() or not helper_path().is_file():raise ValueError('缺少本机Python或口型执行脚本。')
    for key,expected in (('model',MODEL_SHA),('face_model',FACE_SHA)):
        if not Path(cfg[key]).is_file() or sha(Path(cfg[key]))!=expected:raise ValueError('口型研究权重缺失或哈希不一致：'+key)
    vendor=helper_path().parent/'_vendor';parts={}
    for name in ('python_speech_features/__init__.py','python_speech_features/base.py','python_speech_features/sigproc.py','python_speech_features_LICENSE.txt'):
        path=vendor/name
        if not path.is_file():raise ValueError('缺少离线MFCC依赖或许可证。')
        parts[name]=sha(path)
    return {**cfg,'helper_sha256':sha(helper_path()),'vendor_sha256':agent.digest(parts),'model_sha256':MODEL_SHA,'face_model_sha256':FACE_SHA}

def load(con,pid,rid,jid):
    agent.fetch_run(con,pid,rid)
    row=con.execute('SELECT * FROM lip_review_jobs WHERE id=? AND project_id=? AND run_id=?',(jid,pid,rid)).fetchone()
    if not row:raise HTTPException(404,'没有本流程的口型测量任务。')
    return dict(row)
def snapshot(job):
    result=dict(job);result['spec']=json.loads(result['spec']);result['spec'].pop('engine',None)
    result['report']=json.loads(result['report']) if result['report'] else None;result.pop('lease_until',None);return result
def check(con,job):
    run,ctx,path=visual.source(con,job['project_id'],job['run_id'],job['media_id'])
    if agent.digest(ctx)!=job['basis'] or sha(path)!=job['source_sha256']:raise HTTPException(409,'视频或上游依据已变化；旧结果保留，请建立新版测量。')
    return path
def child_alive(job):
    if not job.get('helper_pid'):return False
    import psutil
    try:
        args=psutil.Process(job['helper_pid']).cmdline()
        return any(Path(a).name=='local_lip_sync.py' for a in args) and any(job['id'] in a for a in args)
    except psutil.NoSuchProcess:return False
    except psutil.AccessDenied:return True

@router.get('')
def listing(project_id:str,run_id:str):
    data=visual.listing(project_id,run_id)
    with connect() as con:return {'sources':[s for s in data['sources'] if s['mime_type'].startswith('video/')],
        'jobs':[snapshot(dict(r)) for r in con.execute('SELECT * FROM lip_review_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))]}
@router.get('/capabilities')
def capabilities(project_id:str,run_id:str):
    with connect() as con:agent.fetch_run(con,project_id,run_id)
    try:signature();return {'available':True,'local_only':True,'model':'SyncNet v2 + MediaPipe','research_model':True,'automatic_quality_pass':False}
    except (OSError,ValueError) as exc:return {'available':False,'blocking':str(exc),'local_only':True}

class Create(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    request_key:str=Field(min_length=8,max_length=100)
    media_id:str=Field(min_length=1,max_length=100)
    start_sec:float=Field(ge=0,le=600,allow_inf_nan=False)
    end_sec:float=Field(gt=0,le=600,allow_inf_nan=False)
    crop_mode:Literal['tracked_face','already_cropped']='tracked_face'
    confirmed:bool=False
    single_face_acknowledged:bool=False
    research_use_acknowledged:bool=False

@router.post('',status_code=201)
def create(project_id:str,run_id:str,body:Create):
    if not (body.confirmed and body.single_face_acknowledged and body.research_use_acknowledged):raise HTTPException(400,'请确认选择单人稳定对白片段、研究模型范围，并授权一次本机测量；不自动修复视频。')
    if not 2<=body.end_sec-body.start_sec<=15:raise HTTPException(400,'请选择2～15秒连续对白片段。')
    fingerprint=agent.digest(body.model_dump(exclude={'revision','confirmed','single_face_acknowledged','research_use_acknowledged'}))
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');run=agent.fetch_run(con,project_id,run_id)
        old=con.execute('SELECT * FROM lip_review_jobs WHERE project_id=? AND run_id=? AND request_key=?',(project_id,run_id,body.request_key)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise HTTPException(409,'请求编号已用于其他内容。')
            return snapshot(dict(old))
        if con.execute("SELECT 1 FROM lip_review_jobs WHERE project_id=? AND run_id=? AND status IN ('queued','running')",(project_id,run_id)).fetchone() or any(child_alive(dict(r)) for r in con.execute('SELECT * FROM lip_review_jobs WHERE helper_pid IS NOT NULL')):raise HTTPException(409,'已有本机口型任务或遗留子进程，请先等待并核对。')
        ctx=agent.current(con,run,body.revision);_,_,path=visual.source(con,project_id,run_id,body.media_id)
        try:
            original=sha(path);meta=video_review.probe(path);engine=signature()
            if not meta['has_audio'] or body.end_sec>meta['duration_sec']+.001:raise ValueError('所选视频需有真实音轨，结束时间不能超出视频。')
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:raise HTTPException(409,str(exc)) from exc
        spec={'start_sec':body.start_sec,'end_sec':body.end_sec,'crop_mode':body.crop_mode,'source_duration_sec':meta['duration_sec'],'engine':engine,'grants':{'single_face':True,'research_scope':True,'local_only':True}}
        jid=agent.uid('lip');tid=agent.uid('ltask');stamp=now()
        con.execute('INSERT INTO lip_review_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(jid,project_id,run_id,body.request_key,fingerprint,body.media_id,original,agent.digest(ctx),agent.packed(spec),'queued',tid,None,None,None,None,stamp,stamp))
        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(tid,'lip_review','queued','local',agent.packed({'lip_job_id':jid}),None,None,stamp,stamp))
        return snapshot(load(con,project_id,run_id,jid))

def run_helper(request,output,on_pid):
    spec=json.loads(request.read_text(encoding='utf-8'))
    with (request.parent/'private.log').open('wb') as log:
        process=subprocess.Popen([spec['python'],str(helper_path()),str(request),str(output)],stdout=log,stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        try:
            on_pid(process.pid);code=process.wait(timeout=600)
        except BaseException:
            if process.poll() is None:process.kill();process.wait(timeout=30)
            raise
    if code or not output.is_file():raise ValueError('本机口型测量失败，请核对依赖和本次私有日志。')
    if output.stat().st_size>200000:raise ValueError('口型结果超出限制。')
    return json.loads(output.read_text(encoding='utf-8'))

def validate(job,raw,folder):
    spec=json.loads(job['spec']);request=folder/'request.json';body=json.loads(request.read_text(encoding='utf-8'))
    if raw.get('request_sha256')!=sha(request) or raw.get('model_sha256')!=MODEL_SHA or raw.get('face_model_sha256')!=FACE_SHA or raw.get('cloud_calls')!=0 or raw.get('automatic_quality_pass') is not False or raw.get('phoneme_accuracy_checked') is not False:raise ValueError('口型报告来源或范围校验失败。')
    if body.get('clip_sha256')!=sha(folder/'clip.avi') or body.get('helper_sha256')!=spec['engine']['helper_sha256'] or raw.get('audio_sha256')!=sha(folder/'audio.wav'):raise ValueError('测量输入或音频证据变化。')
    if raw.get('status') not in ('measured_hint','insufficient_evidence') or not isinstance(raw.get('reasons'),list):raise ValueError('口型报告状态不正确。')
    if not 0<=raw['single_face_fraction']<=1 or not 0<raw['duration_sec']<=15.08:raise ValueError('口型报告范围无效。')
    metrics=raw.get('metrics')
    if metrics:
        if not -15<=metrics['offset_frames']<=15 or metrics['audio_delay_relative_to_video_ms']!=-metrics['offset_frames']*40:raise ValueError('偏移方向或范围不正确。')
        if metrics.get('confidence_is_probability') is not False or not isinstance(metrics['offset_frames'],int) or len(metrics['distance_curve'])!=31 or not all(math.isfinite(v) and v>=0 for v in metrics['distance_curve']) or not math.isfinite(metrics['confidence_gap']) or metrics['confidence_gap']<0:raise ValueError('模型距离无效；不能将距离差当作概率。')
    if raw['status']=='measured_hint' and (not metrics or raw['reasons'] or metrics['confidence_gap']<3 or abs(metrics['offset_frames'])==15 or raw['single_face_fraction']<.95 or raw['multiple_face_frames']):raise ValueError('证据不足时不能输出有效测量提示。')
    if raw['status']=='insufficient_evidence' and not raw['reasons']:raise ValueError('需说明无法可靠测量的原因。')
    if len(raw.get('images',[]))!=3:raise ValueError('缺少本次片段证据帧。')
    for i,image in enumerate(raw['images']):
        path=folder/f'frame-{i}.jpg'
        if image['name']!=path.name or path.is_symlink() or not path.is_file() or sha(path)!=image['sha256'] or not 0<=image['at_sec']<raw['duration_sec']:raise ValueError('口型证据帧变化或时间越界。')
    return {'measurement':raw,'source_sha256':job['source_sha256'],'request_sha256':sha(request),'clip_sha256':body['clip_sha256'],
        'helper_sha256':spec['engine']['helper_sha256'],'vendor_sha256':spec['engine']['vendor_sha256'],'interval':[spec['start_sec'],spec['end_sec']],
        'automatic_quality_pass':False,'limits':['只测所选单人片段；距离差不是概率或嘴型合格率。','偏移为音轨相对画面的估计，正值表示声音偏晚；不自动平移或修复。','未验证音素、身份、全片口型或多人／漫剧适用性。','研究模型使用范围见作者说明；权重不随软件分发。']}

def execute(task):
    jid=json.loads(task['payload'])['lip_job_id'];stop=threading.Event()
    with connect() as con:
        row=con.execute("SELECT * FROM lip_review_jobs WHERE id=? AND task_id=? AND status='queued'",(jid,task['id'])).fetchone()
        if not row:
            con.execute("UPDATE tasks SET status='failed',error='口型任务状态不允许执行',updated_at=? WHERE id=?",(now(),task['id']));return
        job=dict(row);con.execute("UPDATE lip_review_jobs SET status='running',lease_until=?,updated_at=? WHERE id=?",(time.time()+60,now(),jid))
    def heartbeat():
        while not stop.wait(10):
            with connect() as con:con.execute("UPDATE lip_review_jobs SET lease_until=? WHERE id=? AND status='running'",(time.time()+60,jid))
    threading.Thread(target=heartbeat,daemon=True).start()
    try:
        with connect() as con:path=check(con,job)
        spec=json.loads(job['spec'])
        if signature()!=spec['engine']:raise ValueError('执行脚本、依赖或模型已变化，请新建测量。')
        folder=OUTPUT/jid;folder.mkdir(parents=True,exist_ok=False);clip=folder/'clip.avi'
        cmd=[find_media_binary('ffmpeg'),'-nostdin','-v','error','-ss',str(spec['start_sec']),'-i',str(path),'-t',str(spec['end_sec']-spec['start_sec']),
            '-map','0:v:0','-map','0:a:0','-vf',"fps=25,scale='min(640,iw)':'min(640,ih)':force_original_aspect_ratio=decrease",'-ar','16000','-ac','1','-c:v','ffv1','-c:a','pcm_s16le','-y',str(clip)]
        p=video_review.run_command(cmd,120)
        if p.returncode:raise ValueError('所选片段无法规范化，未调用测量模型。')
        with connect() as con:check(con,job)
        request=folder/'request.json';output=folder/'response.json'
        request.write_text(agent.packed({**spec['engine'],'clip_name':clip.name,'clip_sha256':sha(clip),'crop_mode':spec['crop_mode'],'ffmpeg':find_media_binary('ffmpeg')}),encoding='utf-8')
        def on_pid(pid):
            with connect() as con:con.execute('UPDATE lip_review_jobs SET helper_pid=? WHERE id=?',(pid,jid))
        raw=run_helper(request,output,on_pid);report=validate(job,raw,folder)
        with connect() as con:
            check(con,job);con.execute("UPDATE lip_review_jobs SET status='review',report=?,error=NULL,lease_until=NULL,updated_at=? WHERE id=?",(agent.packed(report),now(),jid))
            con.execute("UPDATE tasks SET status='succeeded',result=?,updated_at=? WHERE id=?",(agent.packed({'lip_job_id':jid,'human_review_required':True}),now(),task['id']))
    except Exception as exc:
        with connect() as con:
            current=dict(con.execute('SELECT * FROM lip_review_jobs WHERE id=?',(jid,)).fetchone());status='needs_attention' if child_alive(current) else 'failed'
            con.execute('UPDATE lip_review_jobs SET status=?,error=?,lease_until=NULL,updated_at=? WHERE id=?',(status,str(exc)[:1600],now(),jid))
            con.execute("UPDATE tasks SET status='failed',error=?,updated_at=? WHERE id=?",(str(exc)[:1600],now(),task['id']))
    finally:stop.set()

def recover():
    with connect() as con:
        for row in con.execute("SELECT id,task_id FROM lip_review_jobs WHERE status IN ('queued','running') AND lease_until IS NOT NULL AND lease_until<?",(time.time(),)).fetchall():
            con.execute("UPDATE lip_review_jobs SET status='needs_attention',error='执行中断，未自动重复测量；请核对原子进程和完整结果。',updated_at=? WHERE id=?",(now(),row['id']))
            con.execute("UPDATE tasks SET status='failed',error='口型测量中断，未自动重试',updated_at=? WHERE id=?",(now(),row['task_id']))

class Recover(BaseModel):
    confirmed:bool=False
@router.post('/{job_id}/recover')
def recover_result(project_id:str,run_id:str,job_id:str,body:Recover):
    if not body.confirmed:raise HTTPException(400,'请确认只校验原结果，不重新测量。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');job=load(con,project_id,run_id,job_id)
        if job['status']!='needs_attention' or child_alive(job):raise HTTPException(409,'原任务仍在执行或不属于中断状态。')
        check(con,job);folder=OUTPUT/job_id;output=folder/'response.json'
        try:
            if not output.is_file() or output.stat().st_size>200000:raise ValueError('没有可核对的完整结果，保留记录；新尝试需明确新建。')
            report=validate(job,json.loads(output.read_text(encoding='utf-8')),folder)
        except (OSError,ValueError,KeyError,TypeError) as exc:raise HTTPException(409,str(exc)) from exc
        con.execute("UPDATE lip_review_jobs SET status='review',report=?,error=NULL,lease_until=NULL,updated_at=? WHERE id=?",(agent.packed(report),now(),job_id))
        con.execute("UPDATE tasks SET status='succeeded',result=?,error=NULL,updated_at=? WHERE id=?",(agent.packed({'lip_job_id':job_id,'recovered_without_inference':True}),now(),job['task_id']))
        return snapshot(load(con,project_id,run_id,job_id))

def evidence(con,job,verify=True):
    if job['status']!='review' or not job['report']:raise HTTPException(409,'口型测量尚未完成。')
    snap=snapshot(job)
    if verify:
        check(con,job);folder=OUTPUT/job['id'];report=snap['report']
        for path,expected in ((folder/'request.json',report['request_sha256']),(folder/'clip.avi',report['clip_sha256']),(folder/'audio.wav',report['measurement']['audio_sha256'])):
            if not path.is_file() or sha(path)!=expected:raise HTTPException(409,'口型测量证据缺失或变化。')
        for image in report['measurement']['images']:
            path=folder/image['name']
            if not path.is_file() or sha(path)!=image['sha256']:raise HTTPException(409,'口型样本帧变化。')
    return {'id':job['id'],'media_id':job['media_id'],'source_sha256':job['source_sha256'],'basis':job['basis'],'spec':snap['spec'],'report':snap['report']}

@router.get('/{job_id}/frames/{index}')
def frame(project_id:str,run_id:str,job_id:str,index:int):
    if index not in (0,1,2):raise HTTPException(400,'只有三个片段样本帧。')
    with connect() as con:job=load(con,project_id,run_id,job_id)
    report=snapshot(job)['report']
    if not report:raise HTTPException(409,'尚无已保存报告。')
    image=report['measurement']['images'][index];path=OUTPUT/job_id/f'frame-{index}.jpg'
    if not path.is_file() or path.is_symlink() or sha(path)!=image['sha256']:raise HTTPException(409,'原版证据帧变化。')
    return FileResponse(path,media_type='image/jpeg',headers={'Cache-Control':'no-store'})

@router.get('/{job_id}/export')
def export(project_id:str,run_id:str,job_id:str):
    with connect() as con:
        job=load(con,project_id,run_id,job_id);result=snapshot(job)
        try:evidence(con,job);result['evidence_current']=True
        except (OSError,HTTPException) as exc:result['evidence_current']=False;result['evidence_error']=str(getattr(exc,'detail',exc))
    return Response(agent.packed(result),media_type='application/json',headers={'Content-Disposition':f'attachment; filename="{job_id}.json"'})
