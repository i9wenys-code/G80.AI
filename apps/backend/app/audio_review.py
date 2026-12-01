"""Durable offline dialogue/subtitle review; no voice identity or lip-sync verdict."""
import difflib,json,math,os,re,subprocess,sys,threading,time,uuid
from pathlib import Path
from fastapi import APIRouter,HTTPException
from fastapi.responses import Response
from pydantic import BaseModel,ConfigDict,Field
from typing import Literal
from app.main import connect,now,find_media_binary
from app.data_paths import DATA_ROOT
from app import agent_platform as agent,project_media,video_review,semantic_review

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/audio-reviews',tags=['audio-review'])
OUTPUT=DATA_ROOT/'audio_reviews'
MODEL_SHA='9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794'
sha=video_review.sha
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS audio_review_jobs(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,request_key TEXT NOT NULL,
      fingerprint TEXT NOT NULL,media_id TEXT NOT NULL,source_sha256 TEXT NOT NULL,basis TEXT NOT NULL,
      spec TEXT NOT NULL,status TEXT NOT NULL,task_id TEXT NOT NULL,helper_pid INTEGER,lease_until REAL,
      report TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      UNIQUE(project_id,run_id,request_key))''')

def helper_path():return semantic_review.helper_path().with_name('local_audio_transcribe.py')
def runtime():return {'python':os.environ.get('80ERA_ASR_PYTHON',r'D:\python_80era\python.exe'),
    'model':os.environ.get('80ERA_ASR_MODEL',str(DATA_ROOT/'models/asr/small.pt'))}
def signature():
    cfg=runtime()
    if not Path(cfg['python']).is_file() or not Path(cfg['model']).is_file() or not helper_path().is_file():raise ValueError('缺少本机Python、Whisper small权重或离线执行脚本。')
    if sha(Path(cfg['model']))!=MODEL_SHA:raise ValueError('Whisper small权重校验失败，未调用识别。')
    return {**cfg,'model_sha256':MODEL_SHA,'helper_sha256':sha(helper_path())}
def child_alive(job):
    if not job.get('helper_pid'):return False
    import psutil
    try:
        cmd=psutil.Process(job['helper_pid']).cmdline()
        return any(Path(arg).name=='local_audio_transcribe.py' for arg in cmd) and any(str(job['id']) in arg for arg in cmd)
    except psutil.NoSuchProcess:return False
    except psutil.AccessDenied:return True

def no_active_child(con):
    if any(child_alive(dict(r)) for r in con.execute('SELECT * FROM audio_review_jobs WHERE helper_pid IS NOT NULL')):
        raise HTTPException(409,'上一次离线识别子进程仍在执行，请等它结束并刷新，不能重复启动。')
def normalized(text):return ''.join(c.lower() for c in text if c.isalnum())
def parse_srt(text):
    if not text.strip():return []
    cues=[]
    def clock(t):
        h,m,s,ms=map(int,re.split('[:,.]',t))
        if m>=60 or s>=60:raise ValueError('字幕分钟和秒必须小于60。')
        return h*3600+m*60+s+ms/1000
    for block in re.split(r'\n\s*\n',text.strip().replace('\r\n','\n')):
        lines=block.splitlines()
        if len(lines)<3 or not lines[0].strip().isdigit():raise ValueError('请使用含序号、时间码和正文的SRT。')
        match=re.fullmatch(r'\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*',lines[1])
        if not match:raise ValueError('字幕时间码格式不正确。')
        start,end=map(clock,match.groups());body='\n'.join(lines[2:]).strip()
        if not 0<=start<end<=600 or not normalized(body):raise ValueError('字幕需有正文和0～600秒有效时间。')
        if cues and start<cues[-1]['start_sec']:raise ValueError('字幕需按开始时间排序。')
        cues.append({'index':int(lines[0]),'start_sec':start,'end_sec':end,'text':body})
    if len(cues)>500:raise ValueError('最多500条字幕，请按集复核。')
    return cues

def comparison(spec,raw):
    expected=normalized(spec['expected_text']);heard=normalized(raw['text']);matcher=difflib.SequenceMatcher(None,expected,heard,autojunk=False)
    diffs=[{'type':tag,'expected_range':[a,b],'heard_range':[c,d],'expected':expected[a:b],'heard':heard[c:d]}
           for tag,a,b,c,d in matcher.get_opcodes() if tag!='equal'] if expected else []
    timed=[]
    for s in raw['segments']:
        for word in (s.get('words') or [{'word':s['text'],'start':s['start'],'end':s['end']}]):
            chars=normalized(word.get('word',''));start=float(word['start']);end=float(word['end'])
            for i,c in enumerate(chars):timed.append((c,start+(end-start)*i/len(chars),start+(end-start)*(i+1)/len(chars)))
    # Text alignment is reliable only when word/segment text covers the transcript exactly.
    clock_valid=''.join(c[0] for c in timed)==heard
    mapping={a+i:c+i for tag,a,b,c,d in matcher.get_opcodes() if tag=='equal' for i in range(b-a)}
    timing=[];offset=0
    for cue in spec['cues']:
        count=len(normalized(cue['text']));hits=[mapping[i] for i in range(offset,offset+count) if i in mapping];offset+=count
        item={**cue,'matched_fraction':round(len(hits)/count,3),'status':'insufficient_text_match'}
        if clock_valid and len(hits)/count>=.7:
            start,end=timed[hits[0]][1],timed[hits[-1]][2]
            delta_start=start-cue['start_sec'];delta_end=end-cue['end_sec']
            item.update(status='timing_hint' if max(abs(delta_start),abs(delta_end))>.5 else 'within_half_second_hint',
                estimated_speech_start=start,estimated_speech_end=end,start_delta_sec=round(delta_start,3),end_delta_sec=round(delta_end,3))
        timing.append(item)
    return {'expected_normalized':expected,'heard_normalized':heard,'normalization':'仅保留字母、数字与汉字并转小写；不转换繁简、不更改词义。',
        'text_comparison_available':bool(expected),'similarity_hint':round(matcher.ratio(),4) if expected else None,
        'difference_count':len(diffs),'differences':diffs[:80],'differences_truncated':len(diffs)>80,'subtitle_timing':timing,
        'overlapping_subtitles':[c['index'] for i,c in enumerate(spec['cues']) if i and c['start_sec']<spec['cues'][i-1]['end_sec']],
        'limits':['ASR可能误听、漏听或幻觉；差异和时间偏移须人工听看。','字词时间是估计，不是音素对齐。无定时字幕时只比较文字。','未检查口型、音色身份、配乐质量或全片剧情。']}

def source(con,pid,rid,mid):
    run=agent.fetch_run(con,pid,rid);ctx=agent.context(con,pid,run['episode_no'])
    if not any(r['media_id']==mid and r['kind'] in ('voice','video','final') for r in project_media.references(con,pid,run['episode_no'])):raise HTTPException(400,'请选择明确关联到本项目本集的声音或视频。')
    row=con.execute('SELECT * FROM media_assets WHERE id=?',(mid,)).fetchone()
    if not row or not row['mime_type'].startswith(('audio/','video/')):raise HTTPException(400,'素材不是声音或视频。')
    return run,ctx,project_media.source(dict(row))
def load(con,pid,rid,jid):
    agent.fetch_run(con,pid,rid)
    row=con.execute('SELECT * FROM audio_review_jobs WHERE id=? AND project_id=? AND run_id=?',(jid,pid,rid)).fetchone()
    if not row:raise HTTPException(404,'没有本流程的对白复核任务。')
    return dict(row)
def snapshot(job):
    result=dict(job);result['spec']=json.loads(result['spec']);result['report']=json.loads(result['report']) if result['report'] else None
    result['spec'].pop('engine',None);result.pop('lease_until',None);return result
def check(con,job):
    run,ctx,path=source(con,job['project_id'],job['run_id'],job['media_id'])
    if agent.digest(ctx)!=job['basis'] or sha(path)!=job['source_sha256']:raise HTTPException(409,'项目依据或源素材已变化，请基于新版建立复核。')
    return path
def probe(path):
    p=video_review.run_command([find_media_binary('ffprobe'),'-v','error','-show_streams','-show_format','-of','json',str(path)],30)
    if p.returncode:raise ValueError('无法探测声音。')
    data=json.loads(p.stdout);duration=float(data.get('format',{}).get('duration',0))
    if not math.isfinite(duration) or not 0<duration<=600 or not any(s.get('codec_type')=='audio' for s in data['streams']):raise ValueError('需要含声音流、时长0～600秒的本集素材。')
    return duration

@router.get('')
def listing(project_id:str,run_id:str):
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id);media={}
        for ref in project_media.references(con,project_id,run['episode_no']):
            if ref['kind'] not in ('voice','video','final'):continue
            row=con.execute('SELECT id,filename,mime_type FROM media_assets WHERE id=?',(ref['media_id'],)).fetchone()
            if row and row['mime_type'].startswith(('audio/','video/')):media[row['id']]=dict(row)
        return {'sources':list(media.values()),'jobs':[snapshot(dict(r)) for r in con.execute('SELECT * FROM audio_review_jobs WHERE project_id=? AND run_id=? ORDER BY rowid DESC',(project_id,run_id))]}
@router.get('/capabilities')
def capabilities(project_id:str,run_id:str):
    with connect() as con:agent.fetch_run(con,project_id,run_id)
    try:cfg=signature();return {'available':True,'model':'Whisper small 多语言','device':'CPU','local_only':True}
    except (OSError,ValueError) as exc:return {'available':False,'blocking':str(exc),'local_only':True}

class Create(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    request_key:str=Field(min_length=8,max_length=100)
    media_id:str=Field(min_length=1,max_length=100)
    expected_text:str=Field(default='',max_length=16000)
    subtitle_srt:str=Field(default='',max_length=40000)
    language:Literal['zh','en']='zh'
    confirmed:bool=False

@router.post('',status_code=201)
def create(project_id:str,run_id:str,body:Create):
    if not body.confirmed:raise HTTPException(400,'请确认对白和字幕是本次复核依据，并授权一次本机离线识别。')
    try:
        cues=parse_srt(body.subtitle_srt);expected=body.expected_text.strip()
        if cues:
            caption='\n'.join(c['text'] for c in cues)
            if expected and normalized(expected)!=normalized(caption):raise ValueError('填写的对白与字幕正文不同，请保留一种依据或先核对一致。')
            expected=caption
    except ValueError as exc:raise HTTPException(400,str(exc)) from exc
    fingerprint=agent.digest(body.model_dump(exclude={'confirmed','revision'}))
    with connect() as con:
        agent.fetch_run(con,project_id,run_id)
        old=con.execute('SELECT * FROM audio_review_jobs WHERE project_id=? AND run_id=? AND request_key=?',(project_id,run_id,body.request_key)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise HTTPException(409,'请求编号已用于其他内容，请刷新后重新提交。')
            return snapshot(dict(old))
        no_active_child(con)
        if con.execute("SELECT 1 FROM audio_review_jobs WHERE project_id=? AND run_id=? AND status IN ('queued','running')",(project_id,run_id)).fetchone():raise HTTPException(409,'本流程已有对白识别任务，请等待完成。')
        run,ctx,path=source(con,project_id,run_id,body.media_id);agent.current(con,run,body.revision)
    try:
        original=sha(path);duration=probe(path);engine=signature()
        if cues and cues[-1]['end_sec']>duration+.05:raise ValueError('字幕时间超过真实声音时长。')
    except (ValueError,OSError,subprocess.TimeoutExpired) as exc:raise HTTPException(409,str(exc)) from exc
    jid=agent.uid('audio');tid=agent.uid('atask');stamp=now()
    spec={'expected_text':expected,'cues':cues,'language':body.language,'duration_sec':duration,'engine':engine}
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        # Recheck while owning the writer lock; duplicate requests never create a second task.
        old=con.execute('SELECT * FROM audio_review_jobs WHERE project_id=? AND run_id=? AND request_key=?',(project_id,run_id,body.request_key)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise HTTPException(409,'请求内容冲突。')
            return snapshot(dict(old))
        no_active_child(con)
        if con.execute("SELECT 1 FROM audio_review_jobs WHERE project_id=? AND run_id=? AND status IN ('queued','running')",(project_id,run_id)).fetchone():raise HTTPException(409,'本流程已有对白识别任务。')
        latest,current,path2=source(con,project_id,run_id,body.media_id);agent.current(con,latest,body.revision)
        if agent.digest(current)!=agent.digest(ctx) or sha(path2)!=original:raise HTTPException(409,'提交期间依据发生变化。')
        con.execute('INSERT INTO audio_review_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(jid,project_id,run_id,body.request_key,fingerprint,body.media_id,original,agent.digest(ctx),agent.packed(spec),'queued',tid,None,None,None,None,stamp,stamp))
        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(tid,'audio_review','queued','local',agent.packed({'audio_job_id':jid}),None,None,stamp,stamp))
        return snapshot(load(con,project_id,run_id,jid))

def run_helper(request,output,on_pid):
    cfg=json.loads(request.read_text(encoding='utf-8'))
    with (request.parent/'private.log').open('wb') as log:
        process=subprocess.Popen([cfg['python'],str(helper_path()),str(request),str(output)],stdout=log,stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        on_pid(process.pid)
        try:code=process.wait(timeout=1800)
        except subprocess.TimeoutExpired:
            process.kill();process.wait(timeout=30);raise ValueError('本机识别超时，已停止本次子进程；没有自动重试。')
    if code or not output.is_file():raise ValueError('本机识别失败，请检查离线运行库和本次私有日志。')
    if output.stat().st_size>8*1024*1024:raise ValueError('识别报告超过8MB。')
    raw=json.loads(output.read_text(encoding='utf-8'))
    if raw.get('request_sha256')!=sha(request) or raw.get('model_sha256')!=MODEL_SHA or raw.get('cloud_calls')!=0:raise ValueError('离线结果校验失败。')
    return raw

def validated_report(job,raw,req,audio):
    spec=json.loads(job['spec'])
    if raw.get('request_sha256')!=sha(req) or raw.get('model_sha256')!=MODEL_SHA or raw.get('cloud_calls')!=0 or raw.get('lip_sync_checked') is not False:raise ValueError('识别报告来源校验失败。')
    request=json.loads(req.read_text(encoding='utf-8'))
    if request.get('audio_sha256')!=sha(audio) or request.get('helper_sha256')!=spec['engine']['helper_sha256']:raise ValueError('识别请求或声音证据变化。')
    if not isinstance(raw.get('text'),str) or len(raw['text'])>64000 or not isinstance(raw.get('segments'),list) or len(raw['segments'])>3000:raise ValueError('识别报告格式无效。')
    for s in raw['segments']:
        if not 0<=float(s['start'])<=float(s['end'])<=spec['duration_sec']+.1:raise ValueError('识别时间码超出源声音。')
        for w in s.get('words') or []:
            if not 0<=float(w['start'])<=float(w['end'])<=spec['duration_sec']+.1:raise ValueError('字词时间码超出源声音。')
    return {'transcript':raw,'comparison':comparison(spec,raw),'source_sha256':job['source_sha256'],'request_sha256':sha(req),
        'normalized_audio_sha256':sha(audio),'helper_sha256':spec['engine']['helper_sha256'],
        'status':'needs_human_review','lip_sync_checked':False,'voice_identity_checked':False}

def execute(task):
    jid=json.loads(task['payload'])['audio_job_id'];stop=threading.Event()
    with connect() as con:
        row=con.execute('SELECT * FROM audio_review_jobs WHERE id=? AND task_id=? AND status=\'queued\'',(jid,task['id'])).fetchone()
        if not row:
            con.execute("UPDATE tasks SET status='failed',error='音频任务状态不允许执行',updated_at=? WHERE id=?",(now(),task['id']));return
        job=dict(row);con.execute("UPDATE audio_review_jobs SET status='running',lease_until=?,updated_at=? WHERE id=?",(time.time()+60,now(),jid))
    def heartbeat():
        while not stop.wait(10):
            with connect() as con:con.execute("UPDATE audio_review_jobs SET lease_until=? WHERE id=? AND status='running'",(time.time()+60,jid))
    threading.Thread(target=heartbeat,daemon=True).start()
    try:
        with connect() as con:path=check(con,job)
        spec=json.loads(job['spec'])
        if spec['engine']!=signature():raise ValueError('离线执行版本已变化，请新建复核。')
        folder=OUTPUT/jid;folder.mkdir(parents=True,exist_ok=False);audio=folder/'audio.wav'
        result=video_review.run_command([find_media_binary('ffmpeg'),'-nostdin','-v','error','-i',str(path),'-map','0:a:0','-vn','-ar','16000','-ac','1','-c:a','pcm_s16le','-y',str(audio)],180)
        if result.returncode:raise ValueError('声音完整解码失败，未调用识别。')
        with connect() as con:check(con,job)
        req=folder/'request.json';out=folder/'response.json'
        req.write_text(agent.packed({**spec['engine'],'audio_name':audio.name,'audio_sha256':sha(audio),'language':spec['language']}),encoding='utf-8')
        def on_pid(pid):
            with connect() as con:con.execute('UPDATE audio_review_jobs SET helper_pid=? WHERE id=?',(pid,jid))
        raw=run_helper(req,out,on_pid)
        report=validated_report(job,raw,req,audio)
        with connect() as con:
            check(con,job)
            con.execute("UPDATE audio_review_jobs SET status='review',report=?,lease_until=NULL,error=NULL,updated_at=? WHERE id=?",(agent.packed(report),now(),jid))
            con.execute("UPDATE tasks SET status='succeeded',result=?,updated_at=? WHERE id=?",(agent.packed({'audio_job_id':jid,'human_review_required':True}),now(),task['id']))
    except Exception as exc:
        with connect() as con:
            con.execute("UPDATE audio_review_jobs SET status='failed',lease_until=NULL,error=?,updated_at=? WHERE id=?",(str(exc)[:1600],now(),jid))
            con.execute("UPDATE tasks SET status='failed',error=?,updated_at=? WHERE id=?",(str(exc)[:1600],now(),task['id']))
    finally:stop.set()

def recover():
    # Never replay an interrupted recognition automatically, even if its child already finished.
    with connect() as con:
        for row in con.execute("SELECT id,task_id FROM audio_review_jobs WHERE status IN ('queued','running') AND lease_until IS NOT NULL AND lease_until<?",(time.time(),)).fetchall():
            con.execute("UPDATE audio_review_jobs SET status='needs_attention',error='执行中断；核对原进程后可恢复已完成报告，不能自动重试。',updated_at=? WHERE id=?",(now(),row['id']))
            con.execute("UPDATE tasks SET status='failed',error='音频识别执行中断，未自动重试',updated_at=? WHERE id=?",(now(),row['task_id']))

class Recover(BaseModel):
    confirmed:bool=False
@router.post('/{job_id}/recover')
def recover_result(project_id:str,run_id:str,job_id:str,body:Recover):
    if not body.confirmed:raise HTTPException(400,'请确认只恢复已完成的本机报告，不重新识别。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');job=load(con,project_id,run_id,job_id)
        if job['status']!='needs_attention':raise HTTPException(409,'只有中断的任务可以恢复。')
        if child_alive(job):raise HTTPException(409,'原识别子进程仍在运行，请等待它结束。')
        check(con,job);folder=OUTPUT/job_id;req=folder/'request.json';out=folder/'response.json'
        try:
            if not out.is_file() or out.stat().st_size>8*1024*1024:raise ValueError('没有完整结果；可保留记录并明确新建识别。')
            report=validated_report(job,json.loads(out.read_text(encoding='utf-8')),req,folder/'audio.wav')
        except (ValueError,OSError,KeyError,TypeError) as exc:raise HTTPException(409,str(exc)) from exc
        con.execute("UPDATE audio_review_jobs SET status='review',report=?,error=NULL,lease_until=NULL,updated_at=? WHERE id=?",(agent.packed(report),now(),job_id))
        con.execute("UPDATE tasks SET status='succeeded',result=?,error=NULL,updated_at=? WHERE id=?",(agent.packed({'audio_job_id':job_id,'recovered_without_inference':True}),now(),job['task_id']))
        return snapshot(load(con,project_id,run_id,job_id))

@router.get('/{job_id}/export/{kind}')
def export(project_id:str,run_id:str,job_id:str,kind:Literal['json','srt']):
    with connect() as con:job=load(con,project_id,run_id,job_id)
    if not job['report']:raise HTTPException(409,'尚无已保存的识别报告。')
    report=json.loads(job['report'])
    if kind=='json':body=agent.packed(report);mime='application/json'
    else:
        def stamp(t):
            ms=round(float(t)*1000);return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'
        body='\n\n'.join(f"{i+1}\n{stamp(s['start'])} --> {stamp(s['end'])}\n{s['text'].strip()}" for i,s in enumerate(report['transcript']['segments']));mime='application/x-subrip'
    return Response(body,media_type=mime,headers={'Content-Disposition':f'attachment; filename="{job_id}.{kind}"'})
