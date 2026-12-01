"""Local reference-image + audio generation. Outputs require explicit human review."""
import hashlib,json,math,os,subprocess,threading,time,urllib.parse,urllib.request,uuid
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now,MEDIA_ROOT,find_media_binary
from app.data_paths import DATA_ROOT
from app import agent_platform as agent,project_media,compute_serial
from app.comfy_memory import release_comfy_models_if_commit_low

router=APIRouter(prefix='/api/v1/projects/{project_id}/agents/{run_id}/avatar',tags=['local-avatar'])
OUTPUT=DATA_ROOT/'local_avatar'
MODELS={'unet':'minimax_h3_fl2va_pruned_int8_convrot.safetensors',
        'lora':'minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors',
        'clip':'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors',
        'video_vae':'minimax_h3_video_vae_fp16.safetensors','audio_vae':'minimax_h3_audio_vae_fp32.safetensors'}

# 用户可选的 CLIP 文本编码器。默认仍是官方 32B minimax 版；小模型更省显存，
# 但口型与人物一致性未经真机验证，选择后由 capabilities 如实提示，不冒充已验证。
CLIP_HINTS = {
    'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors': '官方推荐，约15GB；口型与一致性最佳，16GB显存需低显存卸载，较慢',
    'qwen3vl_8b_int8_convrot.safetensors': '约4GB，更省显存；口型质量未真机验证',
    'qwen3vl_4b_fp8_scaled.safetensors': '约2GB，最省显存；口型质量未真机验证',
    'qwen_3_4b.safetensors': '约2GB，最省显存；未验证',
    'qwen_2.5_vl_7b_fp8_scaled.safetensors': '约4GB，未验证',
    'qwen3.5_9b_int8_convrot.safetensors': '约6GB，未验证',
}
REQUIRED=('UNETLoader','LoraLoaderModelOnly','CLIPLoader','VAELoader','MiniMaxH3ImageToVideo',
          'LTXVSeparateAVLatent','LoadAudio','VAEEncodeAudio','SolidMask','SetLatentNoiseMask',
          'LTXVConcatAVLatent','ConditioningZeroOut','KSamplerSelect','BasicScheduler',
          'SelfLiftAvatarH3Sampler','VAEDecode','CreateVideo','SaveVideo','LoadImage')
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS agent_avatar_jobs(
      id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL,shot_id TEXT NOT NULL,
      task_id TEXT NOT NULL,request_id TEXT NOT NULL,request_hash TEXT NOT NULL,basis TEXT NOT NULL,
      spec TEXT NOT NULL,status TEXT NOT NULL,result TEXT,error TEXT,owner TEXT,lease_until REAL,
      created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(run_id,request_id))''')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class SubmissionUnknown(RuntimeError):
    uncertain=True

def base_url():
    value=os.environ.get('80ERA_COMFYUI_URL','http://127.0.0.1:8188').rstrip('/')
    u=urllib.parse.urlsplit(value)
    if u.scheme!='http' or u.hostname not in ('127.0.0.1','localhost','::1') or u.username or u.password or u.query or u.fragment or u.path:
        raise ValueError('数字人仅允许本机回环 ComfyUI 根地址，禁止远端和重定向。')
    return value

def open_local(path,data=None,headers=None,timeout=30):
    req=urllib.request.Request(base_url()+path,data=data,headers=headers or {})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(req,timeout=timeout)

def api_json(path,body=None):
    with open_local(path,json.dumps(body).encode() if body is not None else None,{'Content-Type':'application/json'}) as response:
        return json.loads(response.read(16*1024*1024))

def choices(info,node,field):
    value=info.get(node,{}).get('input',{}).get('required',{}).get(field,[[]])
    if not value:return []
    if isinstance(value[0],list):return value[0]
    return value[1].get('options',[]) if len(value)>1 and isinstance(value[1],dict) else []

def clip_options(info=None):
    info = info if info is not None else api_json('/object_info')
    return [{'name':n,'hint':CLIP_HINTS.get(n,'未验证，请谨慎选择'),'recommended':n==MODELS['clip']}
            for n in choices(info,'CLIPLoader','clip_name') if n.endswith('.safetensors')]

def capabilities():
    blocking=[]
    try:
        info=api_json('/object_info')
        blocking.extend('缺少节点：'+n for n in REQUIRED if n not in info)
        for key,node,field in (('unet','UNETLoader','unet_name'),('lora','LoraLoaderModelOnly','lora_name'),
                               ('clip','CLIPLoader','clip_name'),('video_vae','VAELoader','vae_name'),('audio_vae','VAELoader','vae_name')):
            if MODELS[key] not in choices(info,node,field):blocking.append('缺少本地模型：'+MODELS[key])
    except Exception as exc:blocking.append('本机ComfyUI预检失败：'+type(exc).__name__+': '+str(exc)[:300])
    for binary in ('ffmpeg','ffprobe'):
        import shutil
        if not Path(find_media_binary(binary)).is_file() and not shutil.which(find_media_binary(binary)):blocking.append('缺少'+binary)
    return {'available':not blocking,'engine':'selflift-avatar-h3-local','blocking':blocking,
            'route':'参考图＋已确认音频→音频VAE→保留掩码→音视频联合采样',
            'clip_options':clip_options(info) if not blocking else [],
            'lip_sync_quality_verified':False,'postproduction_video_retiming_supported':False,
            'limits':['实验性音频驱动生成；成功出片不证明口型准确。','只支持单人参考图与0～8秒音频，非已有视频后期改口型。','不自动下载模型，不调用云端；结果默认不纳入交付。']}

def run_command(args,timeout=30):
    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)

def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def media_path(row):
    path=MEDIA_ROOT/row['stored_name']
    if path.is_symlink() or MEDIA_ROOT.resolve() not in path.resolve().parents or not path.is_file():raise ValueError('输入素材缺失或路径不安全。')
    return path

def probe_audio(path):
    p=run_command([find_media_binary('ffprobe'),'-v','error','-show_streams','-show_format','-of','json',str(path)])
    if p.returncode:raise ValueError('音频无法探测。')
    data=json.loads(p.stdout);duration=float(data.get('format',{}).get('duration') or 0)
    if not math.isfinite(duration) or not 0<duration<=8 or not any(s.get('codec_type')=='audio' for s in data.get('streams',[])):
        raise ValueError('需要真实的0～8秒音频；长文案请先按镜头分段。')
    return duration

def sources(con,project_id,number):
    result={}
    for ref in project_media.references(con,project_id,number):
        row=con.execute('SELECT * FROM media_assets WHERE id=?',(ref['media_id'],)).fetchone()
        if row and row['mime_type'].split('/')[0] in ('image','audio'):result[row['id']]=dict(row)
    return result

def load(con,pid,rid,jid):
    agent.fetch_run(con,pid,rid)
    row=con.execute('SELECT * FROM agent_avatar_jobs WHERE id=? AND project_id=? AND run_id=?',(jid,pid,rid)).fetchone()
    if not row:raise HTTPException(404,'没有本流程的数字人任务。')
    return dict(row)

def view(row):
    result=dict(row)
    for key in ('spec','result'):result[key]=json.loads(result[key]) if result[key] else None
    result.pop('owner',None);result.pop('lease_until',None)
    return result

@router.get('/capabilities')
def preflight(project_id:str,run_id:str):
    with connect() as con:agent.fetch_run(con,project_id,run_id)
    return capabilities()

@router.get('')
def list_jobs(project_id:str,run_id:str):
    with connect() as con:
        run=agent.fetch_run(con,project_id,run_id)
        rows=sources(con,project_id,run['episode_no'])
        return {'sources':[{k:r[k] for k in ('id','filename','mime_type')} for r in rows.values()],
                'jobs':[view(dict(r)) for r in con.execute('SELECT * FROM agent_avatar_jobs WHERE run_id=? ORDER BY rowid DESC',(run_id,))]}

class Generate(BaseModel):
    revision:int=Field(ge=0)
    request_id:str=Field(min_length=16,max_length=80,pattern=r'^[a-zA-Z0-9_-]+$')
    execution_mode:Literal['local']='local'
    shot_id:str=Field(min_length=1,max_length=80)
    image_media_id:str=Field(min_length=1,max_length=100)
    audio_media_id:str=Field(min_length=1,max_length=100)
    clip_model:str|None=Field(default=None,max_length=120)
    prompt:str=Field(min_length=4,max_length=1200)
    seed:int=Field(default=81237,ge=0,le=2**32-1)
    confirmed:bool=False
    new_attempt_authorized:bool=False

@router.post('',status_code=201)
def generate(project_id:str,run_id:str,body:Generate):
    if not body.confirmed:raise HTTPException(400,'请确认人物参考与音频已核对，允许在本机生成；结果仍需人工审片。')
    with connect() as con:
        agent.fetch_run(con,project_id,run_id)
        prior=con.execute('SELECT * FROM agent_avatar_jobs WHERE run_id=? AND request_id=?',(run_id,body.request_id)).fetchone()
        if prior:
            stored=json.loads(prior['spec'])
            if any(stored.get(k)!=v for k,v in body.model_dump(exclude={'revision','request_id','confirmed','new_attempt_authorized'}).items()):raise HTTPException(409,'同一个提交编号不能改变输入，请重新确认。')
            return view(dict(prior))
        run=agent.fetch_run(con,project_id,run_id);source=agent.current(con,run,body.revision)
        if run['stage']!=4 or run['status'] not in ('ready','rejected','failed','needs_attention'):raise HTTPException(409,'请先批准制片方案，并在待审片阶段生成。')
        proposal=con.execute("SELECT proposal FROM agent_steps WHERE run_id=? AND role='producer' AND status='approved' ORDER BY rowid DESC LIMIT 1",(run_id,)).fetchone()
        if not proposal or json.loads(proposal[0])['strategy']!='avatar_lipsync':raise HTTPException(409,'当前制片方案不是数字人口型策略，请先核对并批准相应方案。')
        shots={s['id'] for e in json.loads(source['board']['payload'])['episodes'] for s in e['shots']} if source['board'] else set()
        if body.shot_id not in shots:raise HTTPException(400,'请选择当前分镜镜头。')
        rows=sources(con,project_id,run['episode_no'])
        try:image=rows[body.image_media_id];audio=rows[body.audio_media_id]
        except KeyError:raise HTTPException(400,'输入素材必须明确关联到本项目本集，不能使用其他项目的素材编号。')
        basis=run['basis']
    try:
        from PIL import Image
        if image['mime_type'] not in ('image/png','image/jpeg','image/webp') or not audio['mime_type'].startswith('audio/'):raise ValueError('需要PNG/JPEG/WEBP人物参考与音频文件。')
        ip=media_path(image);ap=media_path(audio)
        if ip.stat().st_size>8*1024*1024 or ap.stat().st_size>50*1024*1024:raise ValueError('参考图最多8MB，音频最多50MB。')
        with Image.open(ip) as im:
            if im.width*im.height>40_000_000 or im.format not in ('PNG','JPEG','WEBP'):raise ValueError('图片格式或像素超限。')
            im.verify()
        duration=probe_audio(ap);frames=max(5,math.ceil(duration*24))
        while frames%17!=5:frames+=1
        spec={**body.model_dump(exclude={'revision','request_id','confirmed','new_attempt_authorized'}),
              'image_sha256':digest(ip),'audio_sha256':digest(ap),'audio_duration_sec':duration,
              'frames':frames,'duration_sec':frames/24,'width':512,'height':896,'fps':24,'models':MODELS}
    except (ValueError,OSError,subprocess.TimeoutExpired) as exc:raise HTTPException(400,str(exc)) from exc
    request_hash=agent.digest({'basis':basis,'spec':spec})
    with connect() as con:
        existing=con.execute('SELECT * FROM agent_avatar_jobs WHERE run_id=? AND request_id=?',(run_id,body.request_id)).fetchone()
        if existing:
            if existing['request_hash']!=request_hash:raise HTTPException(409,'同一个提交编号不能改变输入，请刷新并重新确认。')
            return view(dict(existing))
        previous=con.execute('SELECT * FROM agent_avatar_jobs WHERE run_id=? AND request_hash=? ORDER BY rowid DESC LIMIT 1',(run_id,request_hash)).fetchone()
        if previous and not body.new_attempt_authorized:return view(dict(previous))
    cap=capabilities()
    if not cap['available']:raise HTTPException(409,'；'.join(cap['blocking']))
    if body.clip_model and body.clip_model not in {c['name'] for c in cap.get('clip_options',[])}:
        raise HTTPException(400,'所选CLIP模型不可用：'+body.clip_model)
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');run=agent.fetch_run(con,project_id,run_id);agent.current(con,run,body.revision)
        # Recheck idempotency after the network preflight.
        previous=con.execute('SELECT * FROM agent_avatar_jobs WHERE run_id=? AND (request_id=? OR request_hash=? AND ?=0) ORDER BY rowid DESC LIMIT 1',(run_id,body.request_id,request_hash,int(body.new_attempt_authorized))).fetchone()
        if previous:
            if previous['request_id']==body.request_id and previous['request_hash']!=request_hash:raise HTTPException(409,'提交编号已用于不同输入，未重复生成。')
            return view(dict(previous))
        jid=agent.uid('avatar');tid=agent.uid('avtask');stamp=now()
        con.execute('INSERT INTO agent_avatar_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (jid,project_id,run_id,body.shot_id,tid,body.request_id,request_hash,basis,agent.packed(spec),'queued',None,None,None,None,stamp,stamp))
        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(tid,'avatar_h3','queued','local',agent.packed({'project_id':project_id,'avatar_job_id':jid}),None,None,stamp,stamp))
        agent.event(con,run,'avatar_queued',{'job_id':jid,'task_id':tid,'input_sha256':{'image':spec['image_sha256'],'audio':spec['audio_sha256']},'new_attempt_authorized':body.new_attempt_authorized})
        return view(load(con,project_id,run_id,jid))

def workflow(spec,image_name,audio_name):
    def n(kind,**inputs):return {'class_type':kind,'inputs':inputs}
    return {
      '1':n('UNETLoader',unet_name=spec['models']['unet'],weight_dtype='default'),
      '2':n('LoraLoaderModelOnly',model=['1',0],lora_name=spec['models']['lora'],strength_model=1.0),
      '3':n('CLIPLoader',clip_name=spec.get('clip_model') or spec['models']['clip'],type='minimax',device='default'),
      '4':n('VAELoader',vae_name=spec['models']['video_vae']),'5':n('VAELoader',vae_name=spec['models']['audio_vae']),
      '6':n('MiniMaxH3ImageToVideo',clip=['3',0],vae=['4',0],prompt=spec['prompt'],width=spec['width'],height=spec['height'],length=spec['frames'],first_frame=['20',0]),
      '7':n('LTXVSeparateAVLatent',av_latent=['6',1]),'8':n('LoadAudio',audio=audio_name),
      '9':n('VAEEncodeAudio',audio=['8',0],vae=['5',0]),'10':n('SolidMask',value=0.0,width=1,height=1),
      '11':n('SetLatentNoiseMask',samples=['9',0],mask=['10',0]),
      '12':n('LTXVConcatAVLatent',video_latent=['7',0],audio_latent=['11',0]),
      '13':n('ConditioningZeroOut',conditioning=['6',0]),'14':n('KSamplerSelect',sampler_name='euler'),
      '15':n('BasicScheduler',model=['2',0],scheduler='simple',steps=8,denoise=1.0),
      '16':n('SelfLiftAvatarH3Sampler',model=['2',0],positive=['6',0],negative=['13',0],vae=['4',0],latent_image=['12',0],sampler=['14',0],sigmas=['15',0],seed=spec['seed'],cfg=1.0,transition_step=4,lowres_scale=0.75,rho=0.6,w_min=0.5,w_max=1.0,upscaler_model='none',highres_tiling=False),
      '17':n('VAEDecode',samples=['16',0],vae=['4',0]),'18':n('CreateVideo',images=['17',0],audio=['8',0],fps=24),
      '19':n('SaveVideo',video=['18',0],filename_prefix='80era_avatar',format='auto'),'20':n('LoadImage',image=image_name)}

def upload(path,name,mime):
    boundary='80era'+uuid.uuid4().hex
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n').encode()+path.read_bytes()+(f'\r\n--{boundary}--\r\n').encode()
    with open_local('/upload/image',body,{'Content-Type':'multipart/form-data; boundary='+boundary},120) as response:result=json.load(response)
    filename=str(result.get('name',''));folder=str(result.get('subfolder',''))
    if not filename or Path(filename).name!=filename or '..' in Path(folder).parts:raise ValueError('ComfyUI未返回安全的输入文件名。')
    return folder+'/'+filename if folder else filename

def materialize(job,spec,folder):
    from PIL import Image
    with connect() as con:
        image=con.execute('SELECT * FROM media_assets WHERE id=?',(spec['image_media_id'],)).fetchone()
        audio=con.execute('SELECT * FROM media_assets WHERE id=?',(spec['audio_media_id'],)).fetchone()
    if not image or not audio:raise ValueError('输入素材登记已缺失。')
    ip=media_path(image);ap=media_path(audio)
    if digest(ip)!=spec['image_sha256'] or digest(ap)!=spec['audio_sha256']:raise ValueError('输入文件在提交后变化，请重新核对；未开始生成。')
    snapshot=folder/'reference.png'
    with Image.open(ip) as im:im.convert('RGB').save(snapshot)
    wav=folder/'drive.wav'
    result=run_command([find_media_binary('ffmpeg'),'-nostdin','-hide_banner','-loglevel','error','-i',str(ap),'-af',f"apad,atrim=duration={spec['duration_sec']}",'-ar','32000','-ac','2','-c:a','pcm_s16le','-y',str(wav)],60)
    if result.returncode:raise ValueError('驱动音频规范化失败。')
    if digest(ip)!=spec['image_sha256'] or digest(ap)!=spec['audio_sha256']:raise ValueError('输入文件在规范化期间变化；未开始生成。')
    return snapshot,wav

def infer(job,spec,folder):
    snapshot,wav=materialize(job,spec,folder)
    graph=workflow(spec,upload(snapshot,job['id']+'.png','image/png'),upload(wav,job['id']+'.wav','audio/wav'))
    graph_path=folder/'workflow.json';graph_path.write_text(agent.packed(graph),encoding='utf-8')
    audit={'audio_drives_sampling':True,'audio_mask':0,'graph_sha256':digest(graph_path),'normalized_audio_sha256':digest(wav),
           'source_image_sha256':spec['image_sha256'],'source_audio_sha256':spec['audio_sha256'],'engine':'selflift-avatar-h3-local',
           'lip_sync_quality_verified':False,'postproduction_retiming':False}
    release_comfy_models_if_commit_low(base_url())
    try:submission=api_json('/prompt',{'prompt':graph,'client_id':job['id']})
    except json.JSONDecodeError as exc:raise SubmissionUnknown('提交响应不完整，服务端可能已接收；请核对队列，未自动重试。') from exc
    pid=submission.get('prompt_id')
    if not pid:
        if submission.get('error') or submission.get('node_errors'):raise ValueError('ComfyUI拒绝工作流：'+str(submission)[:800])
        raise SubmissionUnknown('提交响应缺少任务编号，结果未知；请核对服务端后再决定新尝试。')
    audit['prompt_id']=pid
    with connect() as con:con.execute('UPDATE agent_avatar_jobs SET result=?,updated_at=? WHERE id=?',(agent.packed(audit),now(),job['id']))
    deadline=time.monotonic()+1200
    while time.monotonic()<deadline:
        try:history=api_json('/history/'+urllib.parse.quote(pid,safe=''))
        except Exception as exc:raise SubmissionUnknown('任务已提交，查询中断；请核对ComfyUI任务 '+pid+'。') from exc
        entry=history.get(pid)
        if entry:
            status=entry.get('status',{})
            if status.get('status_str')=='error':raise ValueError('本地数字人工作流失败：'+json.dumps(status,ensure_ascii=False)[-1000:])
            if status.get('completed'):
                files=[f for node in entry.get('outputs',{}).values() for kind in ('videos','images','gifs') for f in node.get(kind,[]) if Path(f.get('filename','')).suffix.lower()=='.mp4']
                if not files:raise ValueError('工作流结束但没有真实MP4输出。')
                target=folder/'result.mp4';params=urllib.parse.urlencode({k:files[0].get(k,'') for k in ('filename','subfolder','type')})
                with open_local('/view?'+params,timeout=120) as response,target.open('wb') as out:
                    size=0
                    while chunk:=response.read(1024*1024):
                        size+=len(chunk)
                        if size>200*1024*1024:raise ValueError('数字人输出超过200MB，未登记。')
                        out.write(chunk)
                from app.video_review import probe,scan
                report=scan(target,probe(target))
                if not report['decode_passed'] or not report['has_audio']:raise ValueError('生成视频解码失败或缺少音轨，未登记成功。')
                if abs(report['duration_sec']-spec['duration_sec'])>0.15:raise ValueError('生成视频时长与音频驱动时间轴不符。')
                return target,{**audit,'sha256':digest(target),'bytes':target.stat().st_size,'technical_report':report}
        time.sleep(2)
    raise TimeoutError('本地数字人等待超时，原任务可能继续；请核对ComfyUI历史，禁止自动重试。')

def execute(task):
    jid=json.loads(task['payload'])['avatar_job_id'];owner=uuid.uuid4().hex;stop=threading.Event()
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');row=con.execute('SELECT * FROM agent_avatar_jobs WHERE id=?',(jid,)).fetchone()
        if not row or row['status']!='queued':
            con.execute("UPDATE tasks SET status='failed',error='数字人任务不存在或已处理，未重复生成',updated_at=? WHERE id=? AND status='running'",(now(),task['id']))
            return
        job=dict(row)
        con.execute("UPDATE agent_avatar_jobs SET status='running',owner=?,lease_until=?,updated_at=? WHERE id=?",(owner,time.time()+60,now(),jid))
    def heartbeat():
        while not stop.wait(15):
            with connect() as con:con.execute("UPDATE agent_avatar_jobs SET lease_until=? WHERE id=? AND owner=? AND status='running'",(time.time()+60,jid,owner))
    thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
    try:
        with compute_serial.guard('comfy','本地数字人 · '+jid):
            with connect() as con:
                run=agent.fetch_run(con,job['project_id'],job['run_id'])
                if agent.digest(agent.context(con,job['project_id'],run['episode_no']))!=job['basis']:raise ValueError('上游在排队后变化，未开始生成。')
            folder=OUTPUT/jid;folder.mkdir(parents=True,exist_ok=True);spec=json.loads(job['spec'])
            target,result=infer(job,spec,folder)
            from app import quick_test
            mid=quick_test.register_media(str(target),'local-avatar','本地数字人待审片.mp4')
            result.update(media_id=mid,video_url='/api/v1/media/'+mid+'/file',human_review_required=True)
            with connect() as con:
                con.execute('BEGIN IMMEDIATE')
                owned=con.execute("SELECT 1 FROM agent_avatar_jobs WHERE id=? AND owner=? AND status='running'",(jid,owner)).fetchone()
                if not owned:
                    (folder/'unapplied-result.json').write_text(agent.packed(result),encoding='utf-8')
                    return
                con.execute('UPDATE agent_avatar_jobs SET result=? WHERE id=? AND owner=?',(agent.packed(result),jid,owner))
            with connect() as con:
                con.execute('BEGIN IMMEDIATE');latest=agent.fetch_run(con,job['project_id'],job['run_id'])
                if not con.execute("SELECT 1 FROM agent_avatar_jobs WHERE id=? AND owner=? AND status='running'",(jid,owner)).fetchone():return
                stale=agent.digest(agent.context(con,job['project_id'],latest['episode_no']))!=job['basis'] or latest['stage']!=4 or latest['status'] not in ('ready','rejected','failed','needs_attention')
                if not stale:
                    con.execute('INSERT OR IGNORE INTO agent_media_links VALUES(?,?,?,?,?,?,?)',(agent.uid('aml'),job['project_id'],job['run_id'],job['shot_id'],mid,'video',now()))
                    project_media.register(con,job['project_id'],latest['episode_no'],job['shot_id'],mid,'video')
                    con.execute('UPDATE project_media_refs SET included=0 WHERE project_id=? AND media_id=?',(job['project_id'],mid))
                    con.execute('UPDATE agent_runs SET revision=revision+1,updated_at=? WHERE id=?',(now(),job['run_id']))
                result['stale']=stale;status='stale' if stale else 'review'
                con.execute('UPDATE agent_avatar_jobs SET status=?,result=?,owner=NULL,lease_until=NULL,updated_at=? WHERE id=? AND owner=?',(status,agent.packed(result),now(),jid,owner))
                con.execute("UPDATE tasks SET status='succeeded',result=?,updated_at=? WHERE id=?",(agent.packed({'avatar_job_id':jid,'media_id':mid,'human_review_required':True}),now(),job['task_id']))
                agent.event(con,latest,'avatar_generated',{'job_id':jid,'media_id':mid,'sha256':result['sha256'],'stale':stale,'human_review_required':True})
    except Exception as exc:
        state='needs_attention' if compute_serial.uncertain(exc) else 'failed'
        with connect() as con:
            con.execute('UPDATE agent_avatar_jobs SET status=?,error=?,owner=NULL,lease_until=NULL,updated_at=? WHERE id=? AND owner=?',(state,type(exc).__name__+': '+str(exc)[:1400],now(),jid,owner))
            con.execute("UPDATE tasks SET status='failed',error=?,updated_at=? WHERE id=?",(str(exc)[:1400],now(),job['task_id']))
    finally:stop.set();thread.join(timeout=2)

def recover():
    with connect() as con:
        rows=con.execute("SELECT j.id,j.task_id FROM agent_avatar_jobs j JOIN tasks t ON t.id=j.task_id WHERE t.status='running' AND j.status IN ('queued','running') AND j.lease_until<?",(time.time(),)).fetchall()
        for row in rows:
            con.execute("UPDATE agent_avatar_jobs SET status='needs_attention',error='执行器中断，原ComfyUI任务可能仍在运行。请核对历史后再决定新尝试。',owner=NULL,lease_until=NULL,updated_at=? WHERE id=?",(now(),row['id']))
            con.execute("UPDATE tasks SET status='failed',error='数字人执行结果未知，未自动重试',updated_at=? WHERE id=?",(now(),row['task_id']))

@router.post('/recover')
def recover_jobs(project_id:str,run_id:str):
    with connect() as con:agent.fetch_run(con,project_id,run_id)
    recover();return list_jobs(project_id,run_id)

@router.post('/{job_id}/cancel')
def cancel(project_id:str,run_id:str,job_id:str):
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');job=load(con,project_id,run_id,job_id)
        task=con.execute('SELECT status FROM tasks WHERE id=?',(job['task_id'],)).fetchone()
        if job['status']!='queued' or not task or task[0]!='queued':raise HTTPException(409,'任务已被领取，不能假装取消服务端生成；请核对ComfyUI。')
        con.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?",(now(),job['task_id']))
        con.execute("UPDATE agent_avatar_jobs SET status='cancelled',updated_at=? WHERE id=?",(now(),job_id))
        return view(load(con,project_id,run_id,job_id))

class Review(BaseModel):
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    decision:Literal['approve','reject']='approve'
    note:str=Field(default='',max_length=1000)
    identity_confirmed:bool=False
    sync_confirmed:bool=False
    performance_confirmed:bool=False

@router.post('/{job_id}/review')
def review(project_id:str,run_id:str,job_id:str,body:Review):
    if body.decision=='approve' and not all((body.identity_confirmed,body.sync_confirmed,body.performance_confirmed)):raise HTTPException(400,'请播放核对人物、对白口型及表演后分别确认。')
    if body.decision=='reject' and not body.note.strip():raise HTTPException(400,'请填写退回原因，结果和原文件会保留。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');job=load(con,project_id,run_id,job_id);run=agent.fetch_run(con,project_id,run_id)
        result=json.loads(job['result']) if job['result'] else {}
        if job['status'] not in ('review','approved') or result.get('sha256')!=body.sha256:raise HTTPException(409,'不是当前待审结果。')
        if agent.digest(agent.context(con,project_id,run['episode_no']))!=job['basis']:raise HTTPException(409,'上游已变化，不能将旧样片标为当前通过。')
        media=con.execute('SELECT * FROM media_assets WHERE id=?',(result['media_id'],)).fetchone()
        if not media or digest(media_path(media))!=body.sha256:raise HTTPException(409,'视频文件已变化，请重新检查。')
        if body.decision=='reject':
            result['human_review']={'decision':'reject','note':body.note,'at':now(),'method':'manual'}
            con.execute("UPDATE agent_avatar_jobs SET status='rejected',result=?,updated_at=? WHERE id=?",(agent.packed(result),now(),job_id))
            agent.event(con,run,'avatar_human_rejected',{'job_id':job_id,'sha256':body.sha256,'note':body.note,'new_generation_started':False})
            return view(load(con,project_id,run_id,job_id))
        result['human_review']={'identity':True,'sync':True,'performance':True,'at':now(),'method':'manual'}
        con.execute("UPDATE agent_avatar_jobs SET status='approved',result=?,updated_at=? WHERE id=?",(agent.packed(result),now(),job_id))
        agent.event(con,run,'avatar_human_approved',{'job_id':job_id,'sha256':body.sha256,'method':'manual','automatic_lip_score':False})
        return view(load(con,project_id,run_id,job_id))
