"""Frozen, same-video evidence and append-only human review; never calls a model."""
import json
from typing import Literal
from fastapi import APIRouter,HTTPException
from fastapi.responses import Response,FileResponse
from pydantic import BaseModel,ConfigDict,Field
from app.main import connect,now
from app import agent_platform as agent,semantic_review as visual,audio_review as audio

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/review-reports',tags=['review-reports'])
with connect() as con:
    con.executescript('''
    CREATE TABLE IF NOT EXISTS review_hub_reports(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,episode_no INTEGER NOT NULL,
      request_key TEXT NOT NULL,fingerprint TEXT NOT NULL,media_id TEXT NOT NULL,basis TEXT NOT NULL,
      payload TEXT NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      UNIQUE(project_id,run_id,request_key));
    CREATE TABLE IF NOT EXISTS review_hub_events(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,report_id TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS review_hub_actions(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,report_id TEXT NOT NULL,finding_key TEXT NOT NULL,
      finding_hash TEXT NOT NULL,task_id TEXT NOT NULL,status TEXT NOT NULL,resolution TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      UNIQUE(report_id,finding_key));
    ''')

def load(con,pid,rid,report_id):
    agent.fetch_run(con,pid,rid)
    row=con.execute('SELECT * FROM review_hub_reports WHERE id=? AND project_id=? AND run_id=?',(report_id,pid,rid)).fetchone()
    if not row:raise HTTPException(404,'没有本流程的统一审片报告。')
    return dict(row)

def visual_evidence(con,job,verify=True):
    snap=visual.snapshot(con,job)
    if not snap['segments'] or any(s['status']!='review' or not s['report'] or not s['audit'] for s in snap['segments']):raise HTTPException(409,'画面报告还有未完成区间，不能作为完整分段证据汇总。')
    if job['status'] in ('queued','running','needs_attention'):raise HTTPException(409,'画面报告尚在执行或结果未知。')
    if verify:
        visual.check_basis(con,job)
        for s in snap['segments']:
            folder=visual.OUTPUT/job['id']/s['audit']['attempt_id']
            for image in s['audit']['images']:
                path=folder/image['name']
                if not path.is_file() or visual.sha(path)!=image['sha256']:raise HTTPException(409,'画面证据文件缺失或变化。')
    return {'id':job['id'],'media_id':job['media_id'],'source_sha256':job['source_sha256'],'basis':job['basis'],
        'coverage':snap['coverage'],'references':snap['spec']['references'],'segments':snap['segments']}

def audio_evidence(con,job,verify=True):
    if job['status']!='review' or not job['report']:raise HTTPException(409,'对白报告尚未完成。')
    snap=audio.snapshot(job);report=snap['report']
    if verify:
        audio.check(con,job);folder=audio.OUTPUT/job['id']
        for path,expected in ((folder/'audio.wav',report['normalized_audio_sha256']),(folder/'request.json',report['request_sha256'])):
            if not path.is_file() or audio.sha(path)!=expected:raise HTTPException(409,'对白证据文件缺失或变化。')
    return {'id':job['id'],'media_id':job['media_id'],'source_sha256':job['source_sha256'],'basis':job['basis'],'spec':snap['spec'],'report':report}

def assemble(con,pid,rid,mid,visual_id,audio_id,verify=True,lip_id=None):
    run,context,path=visual.source(con,pid,rid,mid);v=a=l=None
    if visual_id:v=visual_evidence(con,visual.load(con,pid,rid,visual_id),verify)
    if audio_id:a=audio_evidence(con,audio.load(con,pid,rid,audio_id),verify)
    if lip_id:
        from app import lip_review
        l=lip_review.evidence(con,lip_review.load(con,pid,rid,lip_id),verify)
    if not (v or a or l):raise HTTPException(400,'至少明确选择一份已完成的画面、对白或片段口型报告。')
    basis=agent.digest(context);source_sha=visual.sha(path) if verify else (v or a or l)['source_sha256']
    for part in (v,a,l):
        if part and (part['media_id']!=mid or part['source_sha256']!=source_sha or part['basis']!=basis):raise HTTPException(409,'检查报告必须来自当前同一视频、同一集和同一内容依据；独立配音报告不能冒充成片声音检查。')
    findings=[]
    if v:
        for segment in v['segments']:
            for i,issue in enumerate(segment['report']['issues']):
                findings.append({'key':f"visual:{segment['id']}:{i}",'origin':'visual_sample','start_sec':segment['start_sec'],'end_sec':segment['end_sec'],
                    'category':issue['category'],'note':issue['description'],'evidence':issue['evidence'],'suggestion':issue['suggestion'],
                    'segment_id':segment['id'],'frame_indices':issue['frame_indices'],'requires_human_review':True})
    if a:
        comp=a['report']['comparison']
        for i,diff in enumerate(comp['differences']):findings.append({'key':f'audio:text:{i}','origin':'asr_text','category':'dialogue','start_sec':None,'end_sec':None,
            'note':'依据：'+(diff['expected'] or '无')+' / 识别：'+(diff['heard'] or '无'),'requires_human_review':True})
        for cue in comp['subtitle_timing']:
            if cue['status']=='within_half_second_hint':continue
            findings.append({'key':f"audio:subtitle:{len(findings)}",'origin':'asr_timing','category':'subtitle','start_sec':cue['start_sec'],'end_sec':cue['end_sec'],
                'note':f"字幕{cue['index']}："+('文字匹配不足，不能估算时间偏移' if cue['status']=='insufficient_text_match' else f"估计起止偏移 {cue['start_delta_sec']} / {cue['end_delta_sec']} 秒"),'requires_human_review':True})
    uncovered=['口型未由软件自动验证','帧间动作未由抽样画面验证','跨集叙事与资产连续性未自动验收','音色身份与混音质量未自动验证']
    if l:
        measurement=l['report']['measurement'];start,end=l['report']['interval'];metrics=measurement['metrics']
        uncovered[0]=f'口型只对所选{start}～{end}秒进行实验性音画偏移测量；未验证音素准确度或全片口型'
        if measurement['status']=='insufficient_evidence' or metrics and abs(metrics['audio_delay_relative_to_video_ms'])>80:
            findings.append({'key':'lip:measurement','origin':'lip_measurement','category':'lip_sync','start_sec':start,'end_sec':end,
                'note':'口型测量证据不足：'+','.join(measurement['reasons']) if measurement['status']=='insufficient_evidence' else f"片段估计声音相对画面偏移 {metrics['audio_delay_relative_to_video_ms']} 毫秒；需人工核对，不自动修复。",'requires_human_review':True})
    if not v:uncovered.append('未选择画面复核证据')
    if not a:uncovered.append('未选择成片声音识别证据')
    elif not a['report']['comparison']['text_comparison_available']:uncovered.append('对白没有确认的文本依据，仅转写')
    elif not a['spec']['cues']:uncovered.append('未提供定时字幕，未比较字幕时间')
    result={'media_id':mid,'source_sha256':source_sha,'basis':basis,'episode_no':run['episode_no'],
        'duration_sec':v['coverage']['partition_duration_sec'] if v else a['spec']['duration_sec'] if a else l['spec']['source_duration_sec'],
        'visual':v,'audio':a,'findings':findings,'uncovered':uncovered,'automatic_quality_pass':False,
        'notice':'画面仅覆盖抽样帧，ASR与字词时间可能有误；人工意见不能改写软件实际检查范围。'}
    if l:result['lip']=l
    return result

def freshness(con,report,verify=True):
    stored=json.loads(report['payload'])
    try:
        current=assemble(con,report['project_id'],report['run_id'],report['media_id'],(stored['visual'] or {}).get('id'),(stored['audio'] or {}).get('id'),verify,(stored.get('lip') or {}).get('id'))
        if agent.digest(current)!=agent.digest(stored):return {'current':False,'reason':'关联检查已重检或报告内容变化；旧快照保留，请建立新版汇总。'}
        return {'current':True if verify else None,'reason':'源视频、内容依据和所选证据已核对' if verify else '仅数据库依据检查，文件尚未重新校验；操作时重新校验文件'}
    except (HTTPException,OSError,ValueError,KeyError) as exc:
        return {'current':False,'reason':str(exc.detail if isinstance(exc,HTTPException) else exc)[:800]}

def require_fresh(con,report):
    state=freshness(con,report)
    if not state['current']:raise HTTPException(409,state['reason'])

def evidence_identity(payload):
    v=payload['visual'];a=payload['audio']
    identity={'source_sha256':payload['source_sha256'],'basis':payload['basis'],
        'visual_attempts':[(s['id'],s['audit']['attempt_id'],s['audit'].get('request_sha256')) for s in v['segments']] if v else None,
        'audio_attempt':(a['id'],a['report']['request_sha256']) if a else None}
    if payload.get('lip'):identity['lip_attempt']=(payload['lip']['id'],payload['lip']['report']['request_sha256'])
    return agent.digest(identity)

def snapshot(con,report,verify=False):
    result=dict(report);result['payload']=json.loads(result['payload']);result['freshness']=freshness(con,report,verify)
    result['events']=[{**dict(r),'payload':json.loads(r['payload'])} for r in con.execute('SELECT * FROM review_hub_events WHERE report_id=? ORDER BY rowid',(report['id'],))]
    result['actions']=[{**dict(r),'resolution':json.loads(r['resolution']) if r['resolution'] else None} for r in con.execute('SELECT * FROM review_hub_actions WHERE report_id=? ORDER BY rowid',(report['id'],))]
    result['findings']=list(result['payload']['findings'])
    for event in result['events']:
        if event['kind']=='finding':result['findings'].append({'key':'human:'+event['id'],'origin':'human',**event['payload']})
    return result

@router.get('')
def listing(project_id:str,run_id:str):
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id);refs=visual.project_media.references(con,project_id,run['episode_no']);sources={}
        for ref in refs:
            if ref['kind'] not in ('video','final'):continue
            row=con.execute('SELECT id,filename,mime_type FROM media_assets WHERE id=?',(ref['media_id'],)).fetchone()
            if row and row['mime_type'].startswith('video/'):sources[row['id']]=dict(row)
        reports=[snapshot(con,dict(r)) for r in con.execute('SELECT * FROM review_hub_reports WHERE project_id=? AND run_id=? ORDER BY rowid DESC LIMIT 20',(project_id,run_id))]
        visual_jobs=[{'id':r['id'],'media_id':r['media_id'],'status':r['status']} for r in con.execute('SELECT * FROM semantic_review_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))]
        audio_jobs=[{'id':r['id'],'media_id':r['media_id'],'status':r['status']} for r in con.execute('SELECT * FROM audio_review_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))]
        lip_jobs=[{'id':r['id'],'media_id':r['media_id'],'status':r['status']} for r in con.execute('SELECT * FROM lip_review_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))] if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lip_review_jobs'").fetchone() else []
        return {'sources':list(sources.values()),'reports':reports,'visual_jobs':visual_jobs,'audio_jobs':audio_jobs,'lip_jobs':lip_jobs,'list_limit':20,
            'total_reports':con.execute('SELECT COUNT(*) FROM review_hub_reports WHERE project_id=? AND run_id=?',(project_id,run_id)).fetchone()[0]}

class Create(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    request_key:str=Field(min_length=8,max_length=100)
    media_id:str=Field(min_length=1,max_length=100)
    visual_job_id:str|None=Field(default=None,max_length=100)
    audio_job_id:str|None=Field(default=None,max_length=100)
    lip_job_id:str|None=Field(default=None,max_length=100)
    confirmed:bool=False

@router.post('',status_code=201)
def create(project_id:str,run_id:str,body:Create):
    if not body.confirmed:raise HTTPException(400,'请确认汇总所选同版视频证据；本操作不调用模型。')
    request=body.model_dump(exclude={'confirmed','revision'})
    if not body.lip_job_id:request.pop('lip_job_id',None)
    fingerprint=agent.digest(request)
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');run=agent.fetch_run(con,project_id,run_id)
        old=con.execute('SELECT * FROM review_hub_reports WHERE project_id=? AND run_id=? AND request_key=?',(project_id,run_id,body.request_key)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise HTTPException(409,'请求编号已用于不同内容。')
            return snapshot(con,dict(old))
        agent.current(con,run,body.revision);payload=assemble(con,project_id,run_id,body.media_id,body.visual_job_id,body.audio_job_id,lip_id=body.lip_job_id)
        rid=agent.uid('review');stamp=now()
        con.execute('INSERT INTO review_hub_reports VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,project_id,run_id,run['episode_no'],body.request_key,fingerprint,body.media_id,payload['basis'],agent.packed(payload),'draft',0,stamp,stamp))
        return snapshot(con,load(con,project_id,run_id,rid),True)

def event(con,report,kind,payload):
    eid=agent.uid('review-event');con.execute('INSERT INTO review_hub_events VALUES(?,?,?,?,?,?)',(eid,report['project_id'],report['id'],kind,agent.packed(payload),now()));return eid

class Human(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    decision:Literal['reviewed_scope','needs_revision']
    watched_source:bool=False
    evidence_checked:bool=False
    limitations_acknowledged:bool=False
    note:str=Field(min_length=1,max_length=4000)

@router.post('/{report_id}/review')
def review(project_id:str,run_id:str,report_id:str,body:Human):
    if not (body.watched_source and body.evidence_checked and body.limitations_acknowledged) or not body.note.strip():raise HTTPException(400,'请实际审看片源、核对证据与未覆盖范围，并填写人工意见。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');report=load(con,project_id,run_id,report_id)
        if report['revision']!=body.revision:raise HTTPException(409,'报告已变化，请刷新。')
        require_fresh(con,report)
        if body.decision=='reviewed_scope' and con.execute("SELECT 1 FROM review_hub_actions WHERE report_id=? AND status='open'",(report_id,)).fetchone():raise HTTPException(409,'仍有未处理返工单，请先关联复检报告或说明不采纳原因。')
        event(con,report,'human_review',{**body.model_dump(),'method':'human_declared_review','automatic_quality_pass':False})
        con.execute('UPDATE review_hub_reports SET status=?,revision=revision+1,updated_at=? WHERE id=?',(body.decision,now(),report_id))
        return snapshot(con,load(con,project_id,run_id,report_id))

class Finding(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    start_sec:float=Field(ge=0,le=600,allow_inf_nan=False)
    end_sec:float=Field(gt=0,le=600,allow_inf_nan=False)
    category:Literal['plot','lip_sync','dialogue','subtitle','continuity','sound','other']
    note:str=Field(min_length=1,max_length=2000)

@router.post('/{report_id}/findings')
def finding(project_id:str,run_id:str,report_id:str,body:Finding):
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');report=load(con,project_id,run_id,report_id);require_fresh(con,report)
        if report['revision']!=body.revision:raise HTTPException(409,'报告已变化。')
        if not body.start_sec<body.end_sec<=json.loads(report['payload'])['duration_sec'] or not body.note.strip():raise HTTPException(400,'请填写有效的片内时间区间和观察。')
        if con.execute("SELECT COUNT(*) FROM review_hub_events WHERE report_id=? AND kind='finding'",(report_id,)).fetchone()[0]>=50:raise HTTPException(400,'每份报告最多50条人工观察，请整理后新建复检报告。')
        event(con,report,'finding',body.model_dump(exclude={'revision'}))
        con.execute("UPDATE review_hub_reports SET status='needs_revision',revision=revision+1,updated_at=? WHERE id=?",(now(),report_id))
        return snapshot(con,load(con,project_id,run_id,report_id))

class Rework(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    finding_key:str=Field(min_length=1,max_length=150)
    confirmed:bool=False

@router.post('/{report_id}/rework')
def rework(project_id:str,run_id:str,report_id:str,body:Rework):
    if not body.confirmed:raise HTTPException(400,'请确认仅建立人工返工单，不调用模型或改写素材。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');report=load(con,project_id,run_id,report_id)
        old=con.execute('SELECT * FROM review_hub_actions WHERE report_id=? AND finding_key=?',(report_id,body.finding_key)).fetchone()
        if old:return dict(old)
        if report['revision']!=body.revision:raise HTTPException(409,'报告已变化，请刷新。')
        require_fresh(con,report);item=next((f for f in snapshot(con,report)['findings'] if f['key']==body.finding_key),None)
        if not item:raise HTTPException(404,'没有这个问题。')
        tid=agent.uid('review-rework');aid=agent.uid('review-action');stamp=now()
        payload={'project_id':project_id,'run_id':run_id,'review_report_id':report_id,'episode':report['episode_no'],
                 'finding':item,'source_sha256':json.loads(report['payload'])['source_sha256'],
                 'finding_key':body.finding_key,'automatic_generation':False,'requires_human_action':True}
        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(tid,'manual_rework','planned','local',agent.packed(payload),None,None,stamp,stamp))
        con.execute('INSERT INTO review_hub_actions VALUES(?,?,?,?,?,?,?,?,?,?)',(aid,project_id,report_id,body.finding_key,agent.digest(item),tid,'open',None,stamp,stamp))
        event(con,report,'rework_created',{'action_id':aid,'task_id':tid,'finding_key':body.finding_key})
        con.execute("UPDATE review_hub_reports SET status='needs_revision',revision=revision+1,updated_at=? WHERE id=?",(stamp,report_id))
        return dict(con.execute('SELECT * FROM review_hub_actions WHERE id=?',(aid,)).fetchone())

class Resolve(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    decision:Literal['verified_with_new_report','waived']
    replacement_report_id:str|None=Field(default=None,max_length=100)
    note:str=Field(min_length=1,max_length=2000)
    confirmed:bool=False

@router.post('/{report_id}/actions/{action_id}/resolve')
def resolve(project_id:str,run_id:str,report_id:str,action_id:str,body:Resolve):
    if not body.confirmed or not body.note.strip():raise HTTPException(400,'请明确核对返工结论并填写原因。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');report=load(con,project_id,run_id,report_id)
        row=con.execute('SELECT * FROM review_hub_actions WHERE id=? AND report_id=?',(action_id,report_id)).fetchone()
        if not row:raise HTTPException(404,'返工单不存在。')
        if row['status']!='open':return {'status':row['status'],'reused':True}
        if report['revision']!=body.revision:raise HTTPException(409,'报告已变化。')
        if body.decision=='verified_with_new_report':
            other=con.execute('SELECT * FROM review_hub_reports WHERE id=? AND project_id=? AND episode_no=?',(body.replacement_report_id,project_id,report['episode_no'])).fetchone()
            if not other or other['id']==report_id or other['status']!='reviewed_scope':raise HTTPException(409,'需关联本项目同集、另一份已人工审阅的复检报告。')
            require_fresh(con,dict(other))
            previous=json.loads(report['payload']);replacement=json.loads(other['payload'])
            if evidence_identity(replacement)==evidence_identity(previous):raise HTTPException(409,'复检尝试与原报告相同，请先实际重检或明确不采纳。')
            attempts=[]
            if replacement['audio'] and (not previous['audio'] or replacement['audio']['id']!=previous['audio']['id']):
                item=con.execute('SELECT created_at FROM audio_review_jobs WHERE id=?',(replacement['audio']['id'],)).fetchone()
                if item:attempts.append(item[0])
            prior={s['audit']['attempt_id'] for s in (previous['visual'] or {}).get('segments',[])}
            if replacement.get('lip') and (not previous.get('lip') or replacement['lip']['id']!=previous['lip']['id']):
                item=con.execute('SELECT created_at FROM lip_review_jobs WHERE id=?',(replacement['lip']['id'],)).fetchone()
                if item:attempts.append(item[0])
            for s in (replacement['visual'] or {}).get('segments',[]):
                if s['audit']['attempt_id'] not in prior:
                    item=con.execute('SELECT created_at FROM semantic_review_attempts WHERE id=?',(s['audit']['attempt_id'],)).fetchone()
                    if item:attempts.append(item[0])
            if not any(at>row['created_at'] for at in attempts):raise HTTPException(409,'需要返工单建立后的真实检查尝试；更早的另一份报告不能冒充本次复检。')
        resolution={**body.model_dump(),'at':now()};status='resolved' if body.decision=='verified_with_new_report' else 'waived'
        con.execute('UPDATE review_hub_actions SET status=?,resolution=?,updated_at=? WHERE id=?',(status,agent.packed(resolution),now(),action_id))
        con.execute("UPDATE tasks SET status=?,result=?,updated_at=? WHERE id=? AND task_type='manual_rework' AND status='planned'",('succeeded' if status=='resolved' else 'cancelled',agent.packed(resolution),now(),row['task_id']))
        event(con,report,'rework_resolved',{'action_id':action_id,**resolution})
        con.execute('UPDATE review_hub_reports SET revision=revision+1,updated_at=? WHERE id=?',(now(),report_id))
        return {'status':status,'automatic_generation':False}

@router.get('/{report_id}')
def detail(project_id:str,run_id:str,report_id:str):
    with connect() as con:return snapshot(con,load(con,project_id,run_id,report_id),True)

@router.get('/{report_id}/export')
def export(project_id:str,run_id:str,report_id:str):
    with connect() as con:report=snapshot(con,load(con,project_id,run_id,report_id),True)
    return Response(agent.packed(report),media_type='application/json',headers={'Content-Disposition':f'attachment; filename="{report_id}.json"'})

@router.get('/{report_id}/frames/{segment_id}/{frame_index}')
def frame(project_id:str,run_id:str,report_id:str,segment_id:str,frame_index:int):
    if frame_index not in (0,1):raise HTTPException(400,'只有本区间的两个样本帧。')
    with connect() as con:
        report=load(con,project_id,run_id,report_id);v=json.loads(report['payload'])['visual']
    segment=next((s for s in (v or {}).get('segments',[]) if s['id']==segment_id),None)
    if not segment:raise HTTPException(404,'没有本报告的画面证据。')
    folder=(visual.OUTPUT/v['id']/segment['audit']['attempt_id']).resolve()
    image=segment['audit']['images'][frame_index];path=folder/image['name']
    if path.is_symlink() or not folder.is_relative_to(visual.OUTPUT.resolve()) or not path.resolve().is_relative_to(folder) or not path.is_file() or visual.sha(path)!=image['sha256']:raise HTTPException(409,'本版证据文件缺失或变化。')
    return FileResponse(path,media_type='image/jpeg',headers={'Cache-Control':'no-store'})
