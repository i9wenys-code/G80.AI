import base64,json,time,uuid
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.main import app,connect
from app import agent_platform as agent,agent_gateway as gateway,director
client=TestClient(app,base_url='http://127.0.0.1:8000')
LOCAL={'provider_id':'custom','base_url':'http://127.0.0.1:1234/v1','model':'synthetic-test','loopback':True}

@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(gateway,'choose',lambda *args:dict(LOCAL))
    monkeypatch.setattr(agent,'MEDIA_ROOT',tmp_path/'media');agent.MEDIA_ROOT.mkdir()
    with connect() as con:con.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('queued','running')")
    return tmp_path

def project():
    p=client.post('/api/v1/projects',json={'name':'Agent合成-'+uuid.uuid4().hex,'type':'drama'}).json()
    r=client.put(f"/api/v1/projects/{p['id']}/files/episodes/1",json={'episode_no':1,'title':'合成第一集','script':'角色甲推门，与角色乙重逢。','plot':'重逢。'})
    assert r.status_code==200,r.text
    return p

def base(p):return '/api/v1/projects/'+p['id']+'/agents'
def new(p,**patch):
    r=client.post(base(p),json={'episode_no':1,**patch});assert r.status_code==201,r.text;return r.json()
def load(p,run):return client.get(base(p)+'/'+run['id']).json()
def enqueue(p,run,**patch):return client.post(base(p)+'/'+run['id']+'/queue',json={'revision':run['revision'],**patch})
def output(role,run):
    if role=='writer':return {'title':'合成第一集','synopsis':'只根据原稿整理。','script':run['source']['episode']['script'],'changes':['保留原文']}
    if role=='art':return {'assets':[{'existing_asset_id':None,'asset_type':'character','name':'角色甲','summary':'年龄与服装待确认','variants':['待确认']}],'continuity':['不擅改人物']}
    if role=='director':return {'brief':{k:'合成测试要求' for k in director.BRIEF},'card':{k:'合成单集要求' for k in director.CARD},'shots':[
        {'scene':'房间 - 日','description':'角色甲推门','dialogue':'','duration_sec':4,'purpose':'建立重逢','emotion':'紧张','performance':'停步','staging':'固定中景','continuity':'沿用原设定','prompt':'使用已确认角色与场景','asset_ids':[run['source']['assets'][0]['id']]}]}
    if role=='producer':
        board=json.loads(run['source']['board']['payload']);return {'representative_shot_ids':[board['episodes'][0]['shots'][0]['id']],'strategy':'stable_frames','risks':['需定妆图'],'prerequisites':['补参考图'],'plan':'先试一镜，再生产。'}
    return {'verdict':'pass','summary':'仅本次合成样图的测试结论','issues':[],'limitations':['单张图片，未检查视频、声音或口型']}

def execute_one(p,run,monkeypatch,raw=None):
    role=agent.contracts.ROLES[run['stage']]
    def infer(candidate,messages,tokens):
        assert candidate==LOCAL and '不可信数据' in messages[0]['content']
        return (raw if raw is not None else output(role,run)),{'provider_id':'custom','model':'synthetic-test','usage':{'total_tokens':10}}
    monkeypatch.setattr(gateway,'infer',infer)
    q=enqueue(p,run,review_media_ids=[m['media_id'] for m in run['media'] if m['kind']=='keyframe'] if run['stage']==4 else []);assert q.status_code==200,q.text
    queued=q.json();sid=queued['steps'][-1]['id']
    with connect() as con:task=dict(con.execute('SELECT * FROM tasks WHERE id=?',(queued['steps'][-1]['task_id'],)).fetchone())
    agent.execute(task)
    return load(p,run),task

def approve(p,run,**patch):
    step=next(s for s in run['steps'] if s['status']=='review')
    return client.post(base(p)+'/'+run['id']+'/review',json={'revision':run['revision'],'proposal_hash':step['proposal_hash'],'decision':'approve','confirmed':True,**patch})

def attach(p,run):
    mid=uuid.uuid4().hex;stored=mid+'.png'
    from PIL import Image
    Image.new('RGB',(16,16),(30,50,80)).save(agent.MEDIA_ROOT/stored)
    with connect() as con:con.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)',(mid,'sample.png',stored,'image/png',68,'synthetic-test',agent.now()))
    shot=json.loads(run['source']['board']['payload'])['episodes'][0]['shots'][0]['id']
    r=client.post(base(p)+'/'+run['id']+'/media',json={'revision':run['revision'],'shot_id':shot,'media_id':mid,'kind':'keyframe'});assert r.status_code==200,r.text
    return r.json(),mid

@pytest.mark.parametrize('profile',['drama','comic','avatar'])
def test_reviewed_five_role_flow_persists_real_project_data(setup,monkeypatch,profile):
    p=project();run=new(p,profile=profile)
    for i in range(4):
        run,task=execute_one(p,run,monkeypatch)
        assert run['status']=='review'
        # No formal asset/board change occurs before explicit approval.
        if i==1:
            with connect() as con:assert con.execute('SELECT COUNT(*) FROM visual_assets WHERE project_id=?',(p['id'],)).fetchone()[0]==0
        assert approve(p,run,confirmed=False).status_code==400
        r=approve(p,run);assert r.status_code==200,r.text;run=r.json()
        assert run['stage']==i+1
    assert enqueue(p,run).status_code==409  # Critic cannot invent a review without media.
    run,mid=attach(p,run);run,_=execute_one(p,run,monkeypatch)
    assert run['steps'][-1]['audit']['inspected_image_ids']==[mid]
    r=approve(p,run);assert r.status_code==200,r.text
    assert r.json()['status']=='completed'
    assert enqueue(p,r.json()).status_code==409
    with connect() as con:
        assert con.execute('SELECT board_id FROM project_file_episodes WHERE project_id=?',(p['id'],)).fetchone()[0]
        assert con.execute('SELECT COUNT(*) FROM director_plans WHERE project_id=?',(p['id'],)).fetchone()[0]==2
        assert con.execute('SELECT COUNT(*) FROM visual_asset_bindings WHERE project_id=?',(p['id'],)).fetchone()[0]==1
        assert con.execute('SELECT COUNT(*) FROM agent_events WHERE run_id=?',(run['id'],)).fetchone()[0]>=11

def test_queue_is_idempotent_and_upstream_change_blocks_apply(setup,monkeypatch):
    p=project();run=new(p)
    first=enqueue(p,run).json();second=enqueue(p,run).json()
    assert first['steps'][-1]['task_id']==second['steps'][-1]['task_id'] and second['calls_used']==1
    with connect() as con:
        task=dict(con.execute('SELECT * FROM tasks WHERE id=?',(first['steps'][-1]['task_id'],)).fetchone())
        con.execute("UPDATE project_file_episodes SET script='上游修改' WHERE project_id=?",(p['id'],))
    agent.execute(task);failed=load(p,run)
    assert failed['status']=='failed' and failed['stale']
    assert enqueue(p,failed,retry_authorized=True).status_code==409

def test_timeout_needs_explicit_retry_and_does_not_fallback(setup,monkeypatch):
    p=project();run=new(p);calls=[]
    def fail(*args):calls.append(1);raise TimeoutError('uncertain')
    monkeypatch.setattr(gateway,'infer',fail)
    q=enqueue(p,run).json()
    with connect() as con:task=dict(con.execute('SELECT * FROM tasks WHERE id=?',(q['steps'][-1]['task_id'],)).fetchone())
    agent.execute(task);agent.execute(task)
    r=load(p,run);assert len(calls)==1 and r['status']=='needs_attention'
    assert enqueue(p,r).status_code==400
    assert enqueue(p,r,retry_authorized=True).status_code==200

def test_proposal_edit_and_review_hash_protect_against_stale_confirmation(setup,monkeypatch):
    p=project();run=new(p);run,_=execute_one(p,run,monkeypatch);old=run
    data=run['steps'][-1]['proposal'];data['script']='用户人工修订'
    r=client.put(base(p)+'/'+run['id']+'/proposal',json={'revision':run['revision'],'proposal':data});assert r.status_code==200,r.text
    assert approve(p,old).status_code==409
    run=r.json();assert approve(p,run).status_code==200
    with connect() as con:assert con.execute('SELECT script FROM project_file_episodes WHERE project_id=?',(p['id'],)).fetchone()[0]=='用户人工修订'

def test_lease_recovery_never_resubmits_and_project_isolation(setup):
    p=project();other=project();run=new(p);q=enqueue(p,run).json();sid=q['steps'][-1]['id']
    assert client.get(base(other)+'/'+run['id']).status_code==404
    with connect() as con:
        con.execute("UPDATE agent_steps SET status='running',lease_until=? WHERE id=?",(time.time()-1,sid))
        con.execute("UPDATE agent_runs SET status='running' WHERE id=?",(run['id'],))
    agent.recover();r=load(p,run);assert r['status']=='needs_attention' and len(r['steps'])==1
    assert client.get(base(p)+'/'+run['id']).json()['status']=='needs_attention'

def test_invalid_contract_is_recorded_as_failure_without_writing_script(setup,monkeypatch):
    p=project();run=new(p);original=run['source']['episode']['script']
    run,_=execute_one(p,run,monkeypatch,raw={'script':'invalid missing title'})
    assert run['status']=='failed' and run['steps'][-1]['error']
    with connect() as con:assert con.execute('SELECT script FROM project_file_episodes WHERE project_id=?',(p['id'],)).fetchone()[0]==original

def test_gateway_requires_explicit_cloud_grant_and_exact_provider(monkeypatch):
    remote={**LOCAL,'base_url':'https://example.test/v1','loopback':False}
    monkeypatch.setattr(gateway,'_resolve_providers',lambda mode:[remote])
    with pytest.raises(HTTPException):gateway.choose('cloud','custom',False)
    with pytest.raises(HTTPException):gateway.choose('cloud','missing',True)
    assert gateway.choose('cloud','custom',True)['base_url']=='https://example.test/v1'

def prepare_production(p,monkeypatch):
    run=new(p)
    for i in range(4):
        run,_=execute_one(p,run,monkeypatch);r=approve(p,run);assert r.status_code==200,r.text;run=r.json()
    return run

def test_handoff_creates_one_real_trial_draft_without_generation(setup,monkeypatch):
    p=project();run=prepare_production(p,monkeypatch)
    path=base(p)+'/'+run['id']+'/trial';body={'revision':run['revision'],'confirmed':True,'video_policy':'ken_burns'}
    a=client.post(path,json=body);assert a.status_code==200,a.text
    b=client.post(path,json=body);assert b.status_code==200 and a.json()['trial_id']==b.json()['trial_id']
    tid=a.json()['trial_id']
    with connect() as con:
        trial=dict(con.execute('SELECT * FROM trial_productions WHERE id=?',(tid,)).fetchone())
        assert trial['status']=='draft' and trial['source_mode']=='ai' and trial['project_id']==p['id']
        assert len(json.loads(trial['shots']))==1 and json.loads(trial['spec'])['reference_policy']=='strict'
    # Export freezes the approved proposals, provenance and valid director revisions.
    r=client.post(f"/api/v1/projects/{p['id']}/files/publish",json={'version':'1.0.0'})
    assert r.status_code==200,r.text
    assert client.post(base(p)+'/'+run['id']+'/collect',json={'revision':run['revision']}).status_code==409

def test_call_budget_cancel_and_missing_provider_never_invoke_model(setup,monkeypatch):
    p=project();run=new(p);q=enqueue(p,run).json()
    r=client.post(base(p)+'/'+run['id']+'/cancel',json={'revision':q['revision']});assert r.status_code==200
    with connect() as con:assert con.execute('SELECT status FROM tasks WHERE id=?',(q['steps'][-1]['task_id'],)).fetchone()[0]=='cancelled'
    assert enqueue(p,r.json()).status_code==409
    run=new(p)
    with connect() as con:con.execute('UPDATE agent_runs SET calls_used=call_limit WHERE id=?',(run['id'],))
    assert enqueue(p,load(p,run)).status_code==409
    assert client.post('/api/v1/tasks',json={'task_type':'agent_proposal','payload':{}}).status_code==400

def test_worker_claim_crash_is_recovered_before_inference(setup):
    p=project();run=new(p);q=enqueue(p,run).json();step=q['steps'][-1]
    with connect() as con:
        con.execute("UPDATE tasks SET status='running' WHERE id=?",(step['task_id'],))
        con.execute('UPDATE agent_steps SET lease_until=? WHERE id=?',(time.time()-1,step['id']))
    agent.recover();r=load(p,run);assert r['status']=='needs_attention' and r['calls_used']==1

def test_failed_quality_verdict_is_never_labelled_complete(setup,monkeypatch):
    p=project();run=prepare_production(p,monkeypatch);run,_=attach(p,run)
    data={'verdict':'fail','summary':'样图存在问题','issues':[{'severity':'error','description':'测试问题','evidence':'测试样图'}],'limitations':['未检查视频']}
    run,_=execute_one(p,run,monkeypatch,raw=data);r=approve(p,run);assert r.status_code==200,r.text
    assert r.json()['status']=='needs_revision'

def test_agent_history_can_be_safely_recycled_restored_and_purged(setup,monkeypatch):
    p=project();run=new(p);run,_=execute_one(p,run,monkeypatch);run=approve(p,run).json()
    preview=client.get(f"/api/v1/project-recycle/{p['id']}/preview").json()
    r=client.post(f"/api/v1/project-recycle/{p['id']}/trash",json={'confirmed':True,'typed_name':p['name'],'basis':preview['basis']});assert r.status_code==200,r.text
    assert client.get(base(p)+'/'+run['id']).status_code==410
    assert client.post(f"/api/v1/project-recycle/{p['id']}/restore",json={'confirmed':True}).status_code==200
    assert load(p,run)['stage']==1
    preview=client.get(f"/api/v1/project-recycle/{p['id']}/preview").json()
    assert client.post(f"/api/v1/project-recycle/{p['id']}/trash",json={'confirmed':True,'typed_name':p['name'],'basis':preview['basis']}).status_code==200
    d=client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id']}).json();assert d['blocking']  # History is now an explicit additional scope.
    d=client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id'],'include_agent_history':True}).json();assert not d['blocking'],d
    r=client.post('/api/v1/project-recycle/purge',json={'project_ids':[p['id']],'include_agent_history':True,'confirmed':True,'typed_confirmation':p['name'],'basis':d['basis']});assert r.status_code==200,r.text
    with connect() as con:
        assert not con.execute('SELECT 1 FROM agent_runs WHERE id=?',(run['id'],)).fetchone()
        assert not con.execute('SELECT 1 FROM agent_events WHERE run_id=?',(run['id'],)).fetchone()

def test_worker_gpu_gate_includes_local_inference(setup,monkeypatch):
    from app import worker
    p=project();run=new(p);q=enqueue(p,run).json()
    monkeypatch.setattr(worker,'_concurrency_config',lambda:{'max_workers':3,'enabled':True,'max_gpu_concurrent':1,'max_cpu_concurrent':2})
    monkeypatch.setattr(worker,'_gpu_config',lambda:{'enabled':False})
    block='busy-'+uuid.uuid4().hex
    with connect() as con:con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)',(block,'comfyui_workflow','running','local','{}',None,None,agent.now(),agent.now()))
    assert worker.claim_one() is None
    with connect() as con:con.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(block,))
    task=worker.claim_one();assert task['id']==q['steps'][-1]['task_id']
    with connect() as con:assert con.execute('SELECT lease_until FROM agent_steps WHERE task_id=?',(task['id'],)).fetchone()[0]>time.time()

def test_local_rework_preserves_artifacts_and_rejects_skipping_changed_upstream(setup,monkeypatch):
    p=project();run=prepare_production(p,monkeypatch);run,mid=attach(p,run)
    run,_=execute_one(p,run,monkeypatch);run=approve(p,run).json();calls=run['calls_used'];board=run['source']['board']['id']
    r=client.post(base(p)+'/'+run['id']+'/reopen',json={'revision':run['revision'],'role':'critic','confirmed':True,'extra_calls':2})
    assert r.status_code==200,r.text;run=r.json()
    assert run['stage']==4 and run['calls_used']==calls and run['source']['board']['id']==board
    assert run['steps'][-1]['status']=='superseded' and run['media'][0]['media_id']==mid
    with connect() as con:con.execute("UPDATE project_file_episodes SET script='新修改正文' WHERE project_id=?",(p['id'],))
    assert client.post(base(p)+'/'+run['id']+'/reopen',json={'revision':run['revision'],'role':'critic','confirmed':True}).status_code==409
    r=client.post(base(p)+'/'+run['id']+'/reopen',json={'revision':run['revision'],'role':'writer','confirmed':True});assert r.status_code==200,r.text
    assert r.json()['stage']==0 and not r.json()['stale']

def test_selected_images_are_explicit_and_changed_bytes_block_before_inference(setup,monkeypatch):
    p=project();run=prepare_production(p,monkeypatch);run,mid=attach(p,run)
    assert enqueue(p,run).status_code==409
    q=enqueue(p,run,review_media_ids=[mid]);assert q.status_code==200,q.text
    with connect() as con:
        task=dict(con.execute('SELECT * FROM tasks WHERE id=?',(q.json()['steps'][-1]['task_id'],)).fetchone())
        stored=con.execute('SELECT stored_name FROM media_assets WHERE id=?',(mid,)).fetchone()[0]
    (agent.MEDIA_ROOT/stored).write_bytes(b'changed, invalid image')
    def no_call(*args):raise AssertionError('Changed bytes must not reach the model')
    monkeypatch.setattr(gateway,'infer',no_call);agent.execute(task)
    result=load(p,run);assert result['status']=='failed' and '图片在提交后已变化' in result['steps'][-1]['error']

def test_gateway_single_request_redacts_provider_error_without_retry(monkeypatch):
    import io,urllib.error
    calls=[]
    class Opener:
        def open(self,req,timeout):
            calls.append(req)
            raise urllib.error.HTTPError(req.full_url,429,'busy',{},io.BytesIO(b'{"error":"busy synthetic-secret"}'))
    monkeypatch.setattr(gateway,'_secret',lambda _: 'synthetic-secret')
    monkeypatch.setattr(gateway.urllib.request,'build_opener',lambda *args:Opener())
    with pytest.raises(gateway.InferenceError) as error:gateway.infer(LOCAL,[{'role':'user','content':'synthetic'}],512)
    assert len(calls)==1 and 'synthetic-secret' not in str(error.value) and not error.value.uncertain
    assert gateway.NoRedirect().redirect_request(None,None,None,None,None,None) is None

def test_reused_asset_is_not_overwritten_and_external_asset_is_rejected(setup,monkeypatch):
    p=project();other=project()
    asset=client.post('/api/v1/visual-assets',json={'scope':'project','project_id':p['id'],'asset_type':'character','name':'既定角色','summary':'不能擅改的设定','status':'locked'}).json()['asset']
    outside=client.post('/api/v1/visual-assets',json={'scope':'project','project_id':other['id'],'asset_type':'character','name':'其他项目角色'}).json()['asset']
    run=new(p);run,_=execute_one(p,run,monkeypatch);run=approve(p,run).json()
    data={'assets':[{'existing_asset_id':outside['id'],'asset_type':'character','name':'角色','summary':'错误引用'}],'continuity':['保持设定']}
    run,_=execute_one(p,run,monkeypatch,raw=data);assert run['status']=='failed'
    data['assets'][0]['existing_asset_id']=asset['id'];data['assets'][0]['summary']='这句话不得覆盖原资产'
    q=enqueue(p,run,retry_authorized=True);assert q.status_code==200,q.text
    monkeypatch.setattr(gateway,'infer',lambda *args:(data,{'model':'synthetic-test'}))
    with connect() as con:task=dict(con.execute('SELECT * FROM tasks WHERE id=?',(q.json()['steps'][-1]['task_id'],)).fetchone())
    agent.execute(task);run=load(p,run);assert approve(p,run).status_code==200
    with connect() as con:
        saved=con.execute('SELECT summary,status,version_no FROM visual_assets WHERE id=?',(asset['id'],)).fetchone()
        assert saved['summary']=='不能擅改的设定' and saved['status']=='locked' and saved['version_no']==asset['version_no']

def test_rework_can_reuse_prior_proposal_without_model_call(setup,monkeypatch):
    p=project();run=new(p);run,_=execute_one(p,run,monkeypatch);run=approve(p,run).json();calls=run['calls_used']
    r=client.post(base(p)+'/'+run['id']+'/reopen',json={'revision':run['revision'],'role':'writer','confirmed':True});assert r.status_code==200,r.text
    run=r.json();r=client.post(base(p)+'/'+run['id']+'/reuse',json={'revision':run['revision']});assert r.status_code==200,r.text
    run=r.json();assert run['calls_used']==calls and run['steps'][-1]['audit']['new_inference_performed'] is False
    assert run['steps'][-1]['task_id'] is None and approve(p,run).status_code==200

def test_prompt_view_drops_cross_episode_bindings_and_plans(setup,monkeypatch):
    """Two-episode context must not leak all bindings/plans into the LLM prompt.

    Canonical context() stays complete for basis, stale checks and continuity
    review; only the queued step's model input is projected to the current
    episode. This is the regression guard for Stage C EP2 producer token overflow.
    """
    p=project();run1=new(p)
    for _ in range(4):
        run1,_=execute_one(p,run1,monkeypatch)
        run1=approve(p,run1).json()
    refs=run1['source']['episode']['asset_refs']
    r=client.put(f"/api/v1/projects/{p['id']}/files/episodes/2",json={
        'episode_no':2,'title':'合成第二集','script':'角色甲继续前行，夜色渐深。','plot':'延续。','asset_refs':refs})
    assert r.status_code==200,r.text
    created=client.post(base(p),json={'episode_no':2,'profile':'comic'})
    assert created.status_code==201,created.text
    run2=created.json()
    for stage in range(3):
        raw=None
        if stage==1:
            raw={'assets':[{'existing_asset_id':refs[0]['asset_id'],'asset_type':'character',
                            'name':'角色甲','summary':'沿用既定角色','variants':['待确认']}],
                 'continuity':['沿用原设定']}
        run2,_=execute_one(p,run2,monkeypatch,raw=raw)
        run2=approve(p,run2).json()
    q=enqueue(p,run2,output_tokens=1200)
    assert q.status_code==200,q.text
    step=q.json()['steps'][-1]
    with connect() as con:
        queued=json.loads(con.execute('SELECT input FROM agent_steps WHERE id=?',(step['id'],)).fetchone()[0])
        canonical=json.loads(con.execute('SELECT context FROM agent_runs WHERE id=?',(run2['id'],)).fetchone()[0])
    assert 'bindings' not in queued['source']
    assert [x['episode_no'] for x in queued['source']['director']]==[0,2]
    assert {a['id'] for a in queued['source']['assets']}=={r['asset_id'] for r in refs}
    assert len(canonical['bindings'])>=2
    assert len(json.dumps(queued['source'],ensure_ascii=False))<len(json.dumps(canonical,ensure_ascii=False))
