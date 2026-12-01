import hashlib,json,os,time
import pytest
from test_agent_platform import setup,client,base,project,agent
from test_video_review import prepared as video_prepared
from app import semantic_review as semantic,compute_serial,quick_test,worker
from app.main import connect

REPORT={'observations':'两张样本中可见黑色画面，不能推断帧间动作或声音。','verdict':'review','issues':[
    {'category':'scene','severity':'review','description':'黑色画面待人工确认','evidence':'样本帧0可见黑色画面','frame_indices':[0],
     'suggestion':'核对是否为导演设计；不要自动删除。'}],'uncertainty':['未检查声音、口型或帧间动作']}

@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    monkeypatch.setattr(semantic,'OUTPUT',tmp_path/'semantic')
    monkeypatch.setattr(compute_serial,'ROOT',tmp_path/'compute')
    monkeypatch.setattr(quick_test,'MEDIA_ROOT',agent.MEDIA_ROOT)
    monkeypatch.setattr(semantic,'capabilities',lambda:{'available':True,'blocking':[]})
    monkeypatch.setattr(semantic,'engine_signature',lambda:{'runtime':{'python':'synthetic-unit-helper'},'version':'synthetic-v1'})
    monkeypatch.setattr(semantic,'resource_handoff',lambda allowed:None)
    return p,run,mid,path,shot,base(p)+'/'+run['id']+'/semantic-reviews'

def plan(prepared):
    p,run,mid,path,shot,url=prepared
    r=client.post(url,json={'revision':run['revision'],'media_id':mid,'segment_seconds':1,'call_limit':4,'confirmed':True})
    assert r.status_code==201,r.text
    job=r.json()
    r=client.put(url+'/'+job['id'],json={'revision':job['revision'],'intervals':[
       {'start_sec':0,'end_sec':1,'shot_ids':[shot]},{'start_sec':1,'end_sec':2,'shot_ids':[shot]}]})
    assert r.status_code==200,r.text;return r.json()

def current(prepared,jid):return next(j for j in client.get(prepared[-1]).json()['jobs'] if j['id']==jid)
def enqueue(prepared,job,**patch):return client.post(prepared[-1]+'/'+job['id']+'/queue',json={'revision':job['revision'],'confirmed':True,**patch})
def helper(request,output,on_pid):
    on_pid(None)
    return {'report':REPORT,'model':'synthetic-unit-test','mmproj':'synthetic','usage':{'total_tokens':1},'elapsed_sec':.01}

def test_cpu_plan_scope_contiguous_mapping_and_no_model_call(prepared,monkeypatch):
    p,run,mid,path,shot,url=prepared
    assert client.post(url,json={'revision':run['revision'],'media_id':mid}).status_code==400
    assert client.post(url,json={'revision':run['revision'],'media_id':'foreign-media','confirmed':True}).status_code==400
    assert client.post(url,json={'revision':run['revision'],'media_id':mid,'reference_media_ids':['foreign-image'],'confirmed':True}).status_code==400
    job=plan(prepared)
    assert job['calls_used']==0 and len(job['segments'])==2 and not job['coverage']['audio_checked']
    assert not worker.claim_one()
    assert client.put(url+'/'+job['id'],json={'revision':job['revision'],'intervals':[{'start_sec':.1,'end_sec':2}]}).status_code==400
    assert client.put(url+'/'+job['id'],json={'revision':job['revision'],'intervals':[{'start_sec':0,'end_sec':2,'shot_ids':['foreign-shot']}]}).status_code==400
    other=project();assert client.get(base(other)+'/'+run['id']+'/semantic-reviews').status_code==404
    assert enqueue(prepared,job,confirmed=False).status_code==400
    assert enqueue(prepared,job,execution_mode='cloud').status_code==422

def test_queue_real_ffmpeg_evidence_manual_gate_rework_and_version_snapshot(prepared,monkeypatch):
    p,run,mid,path,shot,url=prepared;job=plan(prepared);calls=[]
    def wrapped(*args):calls.append(1);return helper(*args)
    monkeypatch.setattr(semantic,'run_helper',wrapped)
    q=enqueue(prepared,job);assert q.status_code==200,q.text
    assert enqueue(prepared,q.json()).json()['task_id']==q.json()['task_id']
    task=worker.claim_one();worker.process(task)
    job=current(prepared,job['id']);assert job['status']=='review' and len(calls)==2
    assert job['coverage']['completed_segments']==2 and job['coverage']['reviewed_partition_sec']==2
    assert not job['coverage']['audio_checked'] and not job['coverage']['motion_checked']
    part=job['segments'][0];assert client.get(url+'/'+job['id']+'/segments/'+part['id']+'/frames/0').status_code==200
    with connect() as con:
        for image in part['audit']['images']:assert con.execute('SELECT included FROM project_media_refs WHERE media_id=?',(image['media_id'],)).fetchone()[0]==0
    action=url+'/'+job['id']+'/segments/'+part['id']+'/rework'
    body={'issue_index':0,'report_hash':part['report_hash'],'confirmed':True}
    first=client.post(action,json=body);assert first.status_code==200,first.text
    assert client.post(action,json=body).json()['task_id']==first.json()['task_id']
    assert client.post(action,json={**body,'report_hash':'0'*64}).status_code==409
    manual={'revision':job['revision'],'decision':'accept_visual_scope','note':'合成验收，仅人工处理视觉样本'}
    assert client.post(url+'/'+job['id']+'/review',json=manual).status_code==400
    frame=semantic.OUTPUT/job['id']/part['audit']['attempt_id']/'frame-0.jpg';original=frame.read_bytes();frame.write_bytes(b'changed')
    assert client.get(url+'/'+job['id']+'/segments/'+part['id']+'/frames/0').status_code==409
    assert client.post(url+'/'+job['id']+'/review',json={**manual,'evidence_checked':True,'uncovered_scope_acknowledged':True}).status_code==409
    frame.write_bytes(original)
    accepted=client.post(url+'/'+job['id']+'/review',json={**manual,'evidence_checked':True,'uncovered_scope_acknowledged':True})
    assert accepted.status_code==200 and accepted.json()['status']=='human_reviewed'
    release=client.post(f"/api/v1/projects/{p['id']}/files/publish",json={'version':'0.0.1'}).json()
    with connect() as con:
        snapshot=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(release['id'],)).fetchone()[0])
        exported=snapshot['agents'][0]['semantic_reviews'][0]
        assert exported['coverage']['audio_checked'] is False and len(exported['attempt_history'])==2
    assert not worker.claim_one()  # Manual rework is planned, never GPU-generated.

def test_pause_after_current_segment_and_local_recheck_preserves_other_evidence(prepared,monkeypatch):
    job=plan(prepared);url=prepared[-1];calls=[]
    def pause_first(*args):
        calls.append(1)
        if len(calls)==1:assert client.post(url+'/'+job['id']+'/pause').status_code==200
        return helper(*args)
    monkeypatch.setattr(semantic,'run_helper',pause_first)
    enqueue(prepared,job);worker.process(worker.claim_one())
    job=current(prepared,job['id']);assert job['status']=='paused' and job['coverage']['completed_segments']==1
    assert job['calls_used']==1
    enqueue(prepared,job);worker.process(worker.claim_one())
    job=current(prepared,job['id']);assert job['status']=='review' and job['calls_used']==2
    other_audit=job['segments'][1]['audit'];selected=job['segments'][0]['id']
    assert enqueue(prepared,job,segment_id=selected).status_code==400
    enqueue(prepared,job,segment_id=selected,retry_authorized=True);worker.process(worker.claim_one())
    job=current(prepared,job['id']);assert job['calls_used']==3
    assert job['segments'][1]['audit']==other_audit and len(calls)==3

def test_failure_has_no_automatic_retry_and_source_changes_block_reuse(prepared,monkeypatch):
    p,run,mid,path,shot,url=prepared;job=plan(prepared);calls=[]
    def fail(*args):calls.append(1);raise ValueError('synthetic local process failed')
    monkeypatch.setattr(semantic,'run_helper',fail)
    enqueue(prepared,job);worker.process(worker.claim_one())
    job=current(prepared,job['id']);assert job['status']=='paused' and job['calls_used']==1 and len(calls)==1
    assert job['coverage']['unchecked_intervals'] and not worker.claim_one()
    with path.open('ab') as stream:stream.write(b'changed')
    assert enqueue(prepared,job,retry_authorized=True).status_code==409

def test_expired_worker_imports_completed_local_result_without_new_model_call(prepared):
    job=plan(prepared);url=prepared[-1];queued=enqueue(prepared,job).json();worker.claim_one()
    sid=job['segments'][0]['id'];aid='synthetic-attempt';folder=semantic.OUTPUT/job['id']/aid;folder.mkdir(parents=True)
    request=folder/'request.json';request.write_text('{}');digest=semantic.sha(request)
    from PIL import Image
    images=[]
    for i in (0,1):
        p=folder/f'frame-{i}.jpg';Image.new('RGB',(16,16)).save(p)
        images.append({'name':p.name,'sha256':semantic.sha(p)})
    audit={'attempt_id':aid,'images':images,'frame_times':[.25,.75],'request_sha256':digest}
    with connect() as con:
        con.execute("UPDATE semantic_review_jobs SET status='running',owner='lost',lease_until=?,calls_used=1 WHERE id=?",(time.time()-1,job['id']))
        con.execute("UPDATE semantic_review_segments SET status='running',attempts=1 WHERE id=?",(sid,))
        con.execute('INSERT INTO semantic_review_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)',(aid,prepared[0]['id'],job['id'],sid,'running',digest,os.getpid(),json.dumps(audit),None,None,agent.now()))
    path=url+'/'+job['id']+'/recover'
    assert client.post(path,json={'confirmed':True}).status_code==409  # Original PID exists.
    with connect() as con:con.execute('UPDATE semantic_review_attempts SET helper_pid=NULL WHERE id=?',(aid,))
    (folder/'response.json').write_text(json.dumps({'request_sha256':digest,'report':REPORT,'model':'synthetic-unit-test','mmproj':'synthetic','usage':{},'elapsed_sec':.1}),encoding='utf-8')
    response=client.post(path,json={'confirmed':True});assert response.status_code==200,response.text
    job=response.json();assert job['calls_used']==1 and job['segments'][0]['status']=='review'
    assert job['segments'][0]['audit']['recovered_without_new_call']
    assert not worker.claim_one()

def test_report_schema_rejects_unbounded_or_ungrounded_claims():
    invalid=json.loads(json.dumps(REPORT));invalid['issues'][0]['frame_indices']=[5]
    with pytest.raises(ValueError):semantic.validate_report(invalid)

def test_resource_wait_does_not_consume_model_attempt_or_auto_retry(prepared,monkeypatch):
    job=plan(prepared);calls=[]
    def blocked(allowed):raise ValueError('synthetic GPU busy before inference')
    monkeypatch.setattr(semantic,'resource_handoff',blocked)
    monkeypatch.setattr(semantic,'run_helper',lambda *a:calls.append(1))
    enqueue(prepared,job);worker.process(worker.claim_one())
    job=current(prepared,job['id'])
    assert job['status']=='paused' and job['calls_used']==0 and not calls
    assert job['segments'][0]['status']=='pending' and not worker.claim_one()

def test_unknown_owned_process_preserves_attempt_and_blocks_automatic_gpu_replay(prepared,monkeypatch):
    job=plan(prepared)
    def unknown(*args):raise semantic.LocalExecutionUnknown('synthetic uncertain owned process')
    monkeypatch.setattr(semantic,'run_helper',unknown)
    enqueue(prepared,job);worker.process(worker.claim_one())
    job=current(prepared,job['id'])
    assert job['status']=='needs_attention' and job['segments'][0]['status']=='needs_attention'
    assert compute_serial.status()['requires_review'] and not worker.claim_one()
    assert enqueue(prepared,job,retry_authorized=True).status_code==409
    invalid=json.loads(json.dumps(REPORT));invalid['issues'][0]['severity']='error';invalid['verdict']='no_issue_observed'
    with pytest.raises(ValueError):semantic.validate_report(invalid)
