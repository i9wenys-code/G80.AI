"""CPU decode checks plus explicitly selected video frames; not automated lip-sync grading."""
import hashlib,json,math,os,re,subprocess,uuid,threading
from pathlib import Path
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now,MEDIA_ROOT,find_media_binary
from app import agent_platform as agent,project_media

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/video-review',tags=['video-review'])
_IN_PROGRESS=set()
_LOCK=threading.Lock()
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS agent_video_reviews(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,media_id TEXT NOT NULL,
      source_sha256 TEXT NOT NULL,report TEXT NOT NULL,frames TEXT NOT NULL,created_at TEXT NOT NULL)''')

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def run_command(args,timeout):
    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)

def probe(path):
    binary=find_media_binary('ffprobe')
    if not binary:raise ValueError('缺少ffprobe，无法检查真实视频。')
    result=run_command([binary,'-v','error','-show_streams','-show_format','-of','json',str(path)],30)
    if result.returncode:raise ValueError('视频探测失败：'+result.stderr.decode('utf-8','replace')[-1200:])
    data=json.loads(result.stdout);streams=data.get('streams',[]);video=next((s for s in streams if s.get('codec_type')=='video'),None)
    duration=float(data.get('format',{}).get('duration') or (video or {}).get('duration') or 0)
    if not video or not math.isfinite(duration) or not 0<duration<=600:raise ValueError('需要时长0～600秒且含视频流的文件；更长作品请分集或分段检查。')
    return {'duration_sec':duration,'width':video.get('width'),'height':video.get('height'),'video_codec':video.get('codec_name'),
            'has_audio':any(s.get('codec_type')=='audio' for s in streams)}

def scan(path,metadata):
    binary=find_media_binary('ffmpeg')
    if not binary:raise ValueError('缺少FFmpeg，无法执行解码扫描。')
    p=run_command([binary,'-nostdin','-hide_banner','-nostats','-loglevel','info','-i',str(path),'-map','0:v:0',
                   '-vf','blackdetect=d=0.35:pix_th=0.10,freezedetect=n=-60dB:d=1.5','-an','-f','null','-'],180)
    log=p.stderr.decode('utf-8','replace');issues=[]
    for match in re.finditer(r'black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)',log):
        issues.append({'type':'black','start_sec':float(match[1]),'end_sec':float(match[2]),'duration_sec':float(match[3]),'requires_human_review':True})
    for match in re.finditer(r'freeze_start:\s*([\d.]+)',log):issues.append({'type':'possible_freeze','start_sec':float(match[1]),'requires_human_review':True})
    if not metadata['has_audio']:issues.append({'type':'no_audio_stream','requires_human_review':True})
    return {**metadata,'decode_passed':p.returncode==0,'issues':issues[:60],
            'decode_error':log[-1600:] if p.returncode else None,'scan_scope':'full_video_decode_up_to_600_seconds',
            'limits':['黑场与静止可能是导演设计，只作复核提示。','未判断人物身份、口型准确度、音画同步或剧情质量；抽帧视觉结论只覆盖所选帧。']}

class Sample(BaseModel):
    at_sec:float=Field(ge=0,le=600,allow_inf_nan=False)
    shot_id:str=Field(min_length=1,max_length=80)

class Inspect(BaseModel):
    revision:int=Field(ge=0)
    media_id:str=Field(min_length=1,max_length=100)
    samples:list[Sample]=Field(min_length=1,max_length=4)
    confirmed:bool=False

@router.get('')
def list_reports(project_id:str,run_id:str):
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id)
        refs=project_media.references(con,project_id,run['episode_no']);sources={}
        for ref in refs:
            if ref['kind'] not in ('video','final'):continue
            m=con.execute('SELECT id,filename,size_bytes,mime_type FROM media_assets WHERE id=?',(ref['media_id'],)).fetchone()
            if m:sources[m['id']]=dict(m)
        reports=[{**dict(r),'report':json.loads(r['report']),'frames':json.loads(r['frames'])} for r in con.execute('SELECT * FROM agent_video_reviews WHERE run_id=? ORDER BY created_at DESC',(run_id,))]
        return {'sources':list(sources.values()),'reports':reports,'checking':run_id in _IN_PROGRESS}

@router.post('')
def inspect_video(project_id:str,run_id:str,body:Inspect):
    with _LOCK:
        if run_id in _IN_PROGRESS:raise HTTPException(409,'本流程正在检查视频，请等待结果，不重复启动。')
        if len(_IN_PROGRESS)>=2:raise HTTPException(409,'已有两项本机视频检查，请等待完成后再提交。')
        _IN_PROGRESS.add(run_id)
    try:return _inspect_video(project_id,run_id,body)
    finally:
        with _LOCK:_IN_PROGRESS.discard(run_id)

def _inspect_video(project_id,run_id,body):
    if not body.confirmed:raise HTTPException(400,'请先确认本机视频解码与抽帧，不会因此调用模型。')
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id);source=agent.current(con,run,body.revision)
        if run['status'] not in ('ready','rejected','failed','needs_attention'):raise HTTPException(409,'请在待执行阶段检查视频；待审报告不会随素材静默变化。')
        ids={s['id'] for e in json.loads(source['board']['payload'])['episodes'] for s in e['shots']} if source['board'] else set()
        if any(s.shot_id not in ids for s in body.samples):raise HTTPException(400,'抽帧必须明确关联当前分镜的镜头编号。')
        refs=project_media.references(con,project_id,run['episode_no'])
        if not any(r['media_id']==body.media_id and r['kind'] in ('video','final') for r in refs):raise HTTPException(400,'视频未明确关联到本项目本集。')
        row=con.execute('SELECT * FROM media_assets WHERE id=?',(body.media_id,)).fetchone()
        if not row or not row['mime_type'].startswith('video/'):raise HTTPException(400,'请选择已登记的视频素材。')
        path=project_media.source({'media_id':row['id'],'stored_name':row['stored_name']})
    original=sha(path);created=[];frames=[];committed=False
    try:
        meta=probe(path)
        if any(s.at_sec>=meta['duration_sec'] for s in body.samples):raise HTTPException(400,'抽帧时刻必须小于实际视频时长。')
        report=scan(path,meta)
        report['source_stat']={'bytes':path.stat().st_size,'mtime_ns':path.stat().st_mtime_ns}
        if report['decode_passed']:
            from PIL import Image
            binary=find_media_binary('ffmpeg')
            for sample in body.samples:
                mid='rv-'+uuid.uuid4().hex;target=MEDIA_ROOT/(mid+'.png');created.append(target)
                p=run_command([binary,'-nostdin','-hide_banner','-loglevel','error','-ss',str(sample.at_sec),'-i',str(path),
                    '-frames:v','1','-vf','scale=640:-2','-y',str(target)],45)
                if p.returncode or not target.is_file():raise ValueError('视频抽帧失败，没有登记占位图片。')
                with Image.open(target) as im:im.verify()
                frames.append({'media_id':mid,'stored_name':target.name,'shot_id':sample.shot_id,'at_sec':sample.at_sec,'sha256':sha(target),'bytes':target.stat().st_size})
        if sha(path)!=original:raise HTTPException(409,'检查期间源视频已变化，请重新核对；本次未保存结论。')
        with connect() as con:
            con.execute('BEGIN IMMEDIATE');run=agent.fetch_run(con,project_id,run_id);agent.current(con,run,body.revision)
            for frame in frames:
                con.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)',(frame['media_id'],f"视频抽帧 {frame['at_sec']}秒.png",frame['stored_name'],'image/png',frame['bytes'],'video-review-frame',now()))
                con.execute('INSERT INTO agent_media_links VALUES(?,?,?,?,?,?,?)',(agent.uid('aml'),project_id,run_id,frame['shot_id'],frame['media_id'],'keyframe',now()))
                project_media.register(con,project_id,run['episode_no'],frame['shot_id'],frame['media_id'],'keyframe')
                con.execute('UPDATE project_media_refs SET included=0 WHERE project_id=? AND media_id=?',(project_id,frame['media_id']))
            rid=agent.uid('vr')
            con.execute('INSERT INTO agent_video_reviews VALUES(?,?,?,?,?,?,?,?)',(rid,project_id,run_id,body.media_id,original,agent.packed(report),agent.packed(frames),now()))
            con.execute('UPDATE agent_runs SET revision=revision+1,updated_at=? WHERE id=?',(now(),run_id))
            agent.event(con,run,'video_checked',{'review_id':rid,'source_media_id':body.media_id,'source_sha256':original,'decode_passed':report['decode_passed'],'frames':frames,'model_called':False})
            result={'run':agent.view(con,agent.fetch_run(con,project_id,run_id)),'report':report,'frames':frames,'review_id':rid}
        committed=True;return result
    except (ValueError,OSError,subprocess.TimeoutExpired) as exc:raise HTTPException(409,'视频检查未完成：'+str(exc)[:1200]) from exc
    finally:
        if not committed:
            for target in created:
                if MEDIA_ROOT.resolve() in target.resolve().parents and target.name.startswith('rv-'):target.unlink(missing_ok=True)
