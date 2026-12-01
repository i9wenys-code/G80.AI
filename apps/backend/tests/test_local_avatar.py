import json,math,time,uuid,wave,struct
import pytest
from test_agent_platform import setup,project,prepare_production,client,agent,base
from app import local_avatar as avatar,project_media,compute_serial,quick_test,worker
from app.main import connect,find_media_binary

@pytest.fixture
def prepared(setup,monkeypatch):
    monkeypatch.setattr(avatar,'MEDIA_ROOT',agent.MEDIA_ROOT)
    monkeypatch.setattr(project_media,'MEDIA_ROOT',agent.MEDIA_ROOT)
    monkeypatch.setattr(quick_test,'MEDIA_ROOT',agent.MEDIA_ROOT)
    monkeypatch.setattr(avatar,'OUTPUT',setup/'avatar')
    monkeypatch.setattr(compute_serial,'ROOT',setup/'compute')
    monkeypatch.setattr(avatar,'capabilities',lambda:{'available':True,'blocking':[]})
    p=project();run=prepare_production(p,monkeypatch)
    shot=json.loads(run['source']['board']['payload'])['episodes'][0]['shots'][0]['id']
    with connect() as con:
        step=con.execute("SELECT id,proposal FROM agent_steps WHERE run_id=? AND role='producer'",(run['id'],)).fetchone()
        data=json.loads(step['proposal']);data['strategy']='avatar_lipsync'
        con.execute('UPDATE agent_steps SET proposal=? WHERE id=?',(json.dumps(data),step['id']))
    image='im-'+uuid.uuid4().hex;audio='au-'+uuid.uuid4().hex
    from PIL import Image
    Image.new('RGB',(128,128),(50,100,130)).save(agent.MEDIA_ROOT/(image+'.png'))
    with wave.open(str(agent.MEDIA_ROOT/(audio+'.wav')),'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(32000)
        wav.writeframes(b''.join(struct.pack('<h',int(1000*math.sin(i/32000*440*math.tau))) for i in range(16000)))
    with connect() as con:
        for mid,ext,mime,kind in ((image,'.png','image/png','keyframe'),(audio,'.wav','audio/wav','voice')):
            path=agent.MEDIA_ROOT/(mid+ext)
            con.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)',(mid,path.name,path.name,mime,path.stat().st_size,'avatar-unit-fixture',agent.now()))
            project_media.register(con,p['id'],1,shot,mid,kind)
    body={'revision':run['revision'],'request_id':uuid.uuid4().hex,'shot_id':shot,'image_media_id':image,'audio_media_id':audio,'prompt':'虚构成年主持人，正面固定机位，按音频自然说话。','confirmed':True}
    return p,run,body,base(p)+'/'+run['id']+'/avatar'

def queued(prepared):
    p,run,body,path=prepared
    response=client.post(path,json=body);assert response.status_code==201,response.text
    return response.json()

def test_scope_consent_idempotency_and_explicit_retry(prepared):
    p,run,body,path=prepared
    assert client.post(path,json={**body,'confirmed':False}).status_code==400
    assert client.post(path,json={**body,'audio_media_id':'other-project-audio'}).status_code==400
    assert client.post(path,json={**body,'shot_id':'foreign-shot'}).status_code==400
    assert client.post(path,json={**body,'execution_mode':'cloud'}).status_code==422
    job=queued(prepared)
    assert client.post(path,json=body).json()['id']==job['id']
    assert client.post(path,json={**body,'request_id':uuid.uuid4().hex}).json()['id']==job['id']
    assert client.post(path,json={**body,'prompt':'更改了输入参数的请求'}).status_code==409
    other=project()
    assert client.get(base(other)+'/'+run['id']+'/avatar').status_code==404
    newer=client.post(path,json={**body,'request_id':uuid.uuid4().hex,'new_attempt_authorized':True}).json()
    assert newer['id']!=job['id']
    assert client.post(path+'/'+newer['id']+'/cancel').status_code==200
    with connect() as con:assert con.execute('SELECT status FROM tasks WHERE id=?',(newer['task_id'],)).fetchone()[0]=='cancelled'

def test_graph_really_encodes_and_preserves_audio_inside_sampling(prepared):
    spec=queued(prepared)['spec'];wf=avatar.workflow(spec,'reference.png','drive.wav')
    assert wf['6']['inputs']['first_frame']==['20',0]
    assert wf['9']['class_type']=='VAEEncodeAudio' and wf['9']['inputs']['audio']==['8',0]
    assert wf['10']['inputs']['value']==0 and wf['11']['inputs']=={'samples':['9',0],'mask':['10',0]}
    assert wf['12']['inputs']['audio_latent']==['11',0] and wf['16']['inputs']['latent_image']==['12',0]
    assert wf['16']['class_type']=='SelfLiftAvatarH3Sampler' and wf['18']['inputs']['audio']==['8',0]
    assert spec['frames']%17==5 and spec['duration_sec']>=spec['audio_duration_sec']

def test_local_transport_rejects_remote_credentials_paths_and_redirects(monkeypatch):
    for address in ('https://example.com','http://127.0.0.1:8188/other','http://user:secret@127.0.0.1:8188','http://127.0.0.1:8188?token=x'):
        monkeypatch.setenv('80ERA_COMFYUI_URL',address)
        with pytest.raises(ValueError):avatar.base_url()
    assert avatar.NoRedirect().redirect_request(None,None,None,None,None,None) is None

def test_changed_input_blocks_before_model_and_expired_claim_never_replays(prepared,monkeypatch):
    job=queued(prepared)
    with connect() as con:
        audio=con.execute('SELECT stored_name FROM media_assets WHERE id=?',(job['spec']['audio_media_id'],)).fetchone()
    with (agent.MEDIA_ROOT/audio[0]).open('ab') as stream:stream.write(b'changed')
    calls=[];monkeypatch.setattr(avatar,'upload',lambda *a:calls.append(1))
    task=worker.claim_one();assert task['id']==job['task_id'];worker.process(task)
    with connect() as con:
        row=con.execute('SELECT status,error FROM agent_avatar_jobs WHERE id=?',(job['id'],)).fetchone()
        assert row[0]=='failed' and '变化' in row[1] and not calls
        con.execute("UPDATE tasks SET status='running' WHERE id=?",(job['task_id'],))
        con.execute("UPDATE agent_avatar_jobs SET status='queued',lease_until=? WHERE id=?",(time.time()-1,job['id']))
    avatar.recover()
    with connect() as con:assert con.execute('SELECT status FROM agent_avatar_jobs WHERE id=?',(job['id'],)).fetchone()[0]=='needs_attention'

def test_real_cpu_media_review_export_and_unchanged_input_retry_after_revision(prepared,monkeypatch):
    p,run,body,path=prepared;job=queued(prepared);calls=[]
    def infer(job,spec,folder):
        calls.append(job['id']);target=folder/'synthetic-unit.mp4'
        result=avatar.run_command([find_media_binary('ffmpeg'),'-nostdin','-hide_banner','-loglevel','error','-f','lavfi','-i','color=blue:s=128x128:d=1',
           '-f','lavfi','-i','anullsrc=r=16000:cl=mono','-t','1','-c:v','libx264','-c:a','aac','-shortest','-y',str(target)])
        assert result.returncode==0
        return target,{'sha256':avatar.digest(target),'audio_drives_sampling':True,'lip_sync_quality_verified':False,'engine':'synthetic-unit-test'}
    monkeypatch.setattr(avatar,'infer',infer)
    task=worker.claim_one();worker.process(task);worker.process(task)
    data=client.get(path).json();result=data['jobs'][0]
    assert result['status']=='review' and calls==[job['id']]
    assert client.post(path,json=body).json()['id']==job['id']  # Old revision is OK for an identical request ID.
    mid=result['result']['media_id']
    with connect() as con:assert con.execute('SELECT included FROM project_media_refs WHERE media_id=?',(mid,)).fetchone()[0]==0
    assert client.post(path+'/'+job['id']+'/review',json={'sha256':result['result']['sha256']}).status_code==400
    review={'sha256':result['result']['sha256'],'identity_confirmed':True,'sync_confirmed':True,'performance_confirmed':True}
    assert client.post(path+'/'+job['id']+'/review',json=review).json()['status']=='approved'
    release=client.post(f"/api/v1/projects/{p['id']}/files/publish",json={'version':'0.0.1'}).json()
    with connect() as con:
        snapshot=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(release['id'],)).fetchone()[0])
        assert snapshot['agents'][0]['avatar_jobs'][0]['result']['human_review']['method']=='manual'
        stored=con.execute('SELECT stored_name FROM media_assets WHERE id=?',(mid,)).fetchone()[0]
    original=(agent.MEDIA_ROOT/stored).read_bytes()
    with (agent.MEDIA_ROOT/stored).open('ab') as stream:stream.write(b'changed')
    assert client.post(path+'/'+job['id']+'/review',json=review).status_code==409
    (agent.MEDIA_ROOT/stored).write_bytes(original)
    rejected=client.post(path+'/'+job['id']+'/review',json={'sha256':review['sha256'],'decision':'reject','note':'合成验收：需重新核对嘴型，不自动生成'})
    assert rejected.status_code==200 and rejected.json()['status']=='rejected'
    assert rejected.json()['result']['human_review']['note'].startswith('合成验收')
    assert not worker.claim_one()

def test_unknown_execution_keeps_prompt_evidence_and_fences_new_gpu_calls(prepared,monkeypatch):
    job=queued(prepared)
    def fail(job,spec,folder):
        with connect() as con:con.execute('UPDATE agent_avatar_jobs SET result=? WHERE id=?',(json.dumps({'prompt_id':'already-submitted'}),job['id']))
        raise TimeoutError('server may still be running')
    monkeypatch.setattr(avatar,'infer',fail)
    task=worker.claim_one();worker.process(task)
    with connect() as con:
        row=con.execute('SELECT status,result FROM agent_avatar_jobs WHERE id=?',(job['id'],)).fetchone()
        assert row[0]=='needs_attention' and json.loads(row[1])['prompt_id']=='already-submitted'
    assert compute_serial.status()['requires_review']
    assert not worker.claim_one()  # No automatic retry task was created.

def test_missing_model_is_not_advertised_as_available(monkeypatch):
    monkeypatch.setattr(avatar,'api_json',lambda *a:{n:{} for n in avatar.REQUIRED})
    cap=avatar.capabilities()
    assert not cap['available'] and any(avatar.MODELS['audio_vae'] in item for item in cap['blocking'])

def test_incomplete_submit_response_is_unknown_not_an_ordinary_failure(prepared,monkeypatch):
    job=queued(prepared);folder=avatar.OUTPUT/'incomplete';folder.mkdir(parents=True)
    image=folder/'ref.png';image.write_bytes(b'test');audio=folder/'drive.wav';audio.write_bytes(b'test')
    monkeypatch.setattr(avatar,'materialize',lambda *a:(image,audio))
    monkeypatch.setattr(avatar,'upload',lambda path,*a:path.name)
    monkeypatch.setattr(avatar,'api_json',lambda *a:{})
    with pytest.raises(avatar.SubmissionUnknown) as error:avatar.infer(job,job['spec'],folder)
    assert compute_serial.uncertain(error.value)
