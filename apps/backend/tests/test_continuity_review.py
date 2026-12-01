import json,time,zipfile,io
import pytest
from test_agent_platform import setup,client,project,agent
from test_video_review import prepared as video_prepared
from app import continuity_review as review,worker,project_media,compute_serial,video_review
from app.main import connect,find_media_binary

REPORT={'observations':'合成两侧均为黑色，无法判断人物或动作。','verdict':'review','issues':[{'category':'scene','description':'两侧黑场需要确认','evidence':'A0及B2为黑色画面','frame_indices':[0,2],'suggestion':'人工核对黑场设计'}],'uncertainty':['未检查声音和完整动作']}
@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    monkeypatch.setattr(review,'OUTPUT',tmp_path/'continuity')
    real=review.signature(False)
    monkeypatch.setattr(review,'signature',lambda model:{**real,'vision':{'runtime':{}} if model else None})
    monkeypatch.setattr(review.vision,'resource_handoff',lambda *a:None)
    monkeypatch.setattr(review,'run_vision',visual)
    return p,mid,path,shot,f"/api/v1/projects/{p['id']}/continuity-reviews"
def visual(request,output,on_pid):
    on_pid(99999990)
    raw={'request_sha256':review.sha(request),'report':REPORT,'model':'synthetic','mmproj':'synthetic','usage':{'total_tokens':10},'elapsed_sec':.1,'images_received':4,'cloud_calls':0}
    output.write_text(json.dumps(raw),encoding='utf-8');return raw
def create(p,**patch):
    return client.post(p[-1],json={'request_key':'synthetic-pair-request','sides':[{'episode_no':1,'media_id':p[1],'start_sec':0,'end_sec':1,'shot_id':p[3]},{'episode_no':1,'media_id':p[1],'start_sec':1,'end_sec':2,'shot_id':p[3]}],'relation':'adjacent_shots','expected':'同一场景延续；静止黑场为合成测试。','confirmed':True,**patch})
def detail(p,j):return client.get(p[-1]+'/'+j['id']).json()
def execute(p,**kw):
    r=create(p,**kw);assert r.status_code==201,r.text
    worker.process(worker.claim_one());j=detail(p,r.json());assert j['status']=='review',j.get('error');return j

def test_boundaries_and_idempotence(prepared):
    p=prepared
    assert create(p,confirmed=False).status_code==400
    assert create(p,use_visual_model=True).status_code==400
    assert create(p,relation='episode_transition').status_code==400
    assert create(p,execution_mode='cloud').status_code==422
    sides=[{'episode_no':1,'media_id':'foreign','start_sec':0,'end_sec':1}]*2
    sides[1]={**sides[1],'start_sec':1,'end_sec':2}
    assert create(p,sides=sides).status_code==400
    j=create(p);assert j.status_code==201,j.text
    assert create(p).json()['id']==j.json()['id']
    assert create(p,expected='different').status_code==409
    other=project();assert client.get(f"/api/v1/projects/{other['id']}/continuity-reviews/"+j.json()['id']).status_code==404

def test_real_frame_scan_evidence_manual_review_version_and_no_model(prepared,monkeypatch):
    p=prepared;original=review.sha(p[2]);monkeypatch.setattr(review,'run_vision',lambda *a:pytest.fail('CPU must not infer'))
    j=execute(p);assert j['current'] and review.sha(p[2])==original
    assert not j['report']['automatic_quality_pass'] and j['report']['visual'] is None
    assert all(s['decoded_frames']==24 and s['transitions']==23 and len(s['series'])==23 and s['hints'] for s in j['report']['motion']['sides'])
    url=p[-1]+'/'+j['id'];body={'revision':0,'decision':'reviewed_scope','note':'只验证合成片段，不代表完整动作通过','evidence_checked':True,'limits_acknowledged':True}
    assert client.post(url+'/review',json={**body,'evidence_checked':False}).status_code==400
    for i in range(4):assert client.get(url+'/frames/'+str(i)).status_code==200
    frame=review.OUTPUT/j['id']/'side-0-0.jpg';saved=frame.read_bytes();frame.write_bytes(b'changed')
    assert client.get(url+'/frames/0').status_code==409
    assert not detail(p,j)['current']
    assert client.post(url+'/review',json=body).status_code==409
    frame.write_bytes(saved)
    r=client.post(url+'/review',json=body);assert r.status_code==200,r.text
    assert client.post(url+'/review',json=body).status_code==409
    published=client.post(f"/api/v1/projects/{p[0]['id']}/files/publish",json={'version':'0.0.1'});assert published.status_code==200,published.text
    with connect() as con:
        snap=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(published.json()['id'],)).fetchone()[0]);assert snap['continuity_reviews'][0]['status']=='reviewed_scope'
    with zipfile.ZipFile(io.BytesIO(client.get(published.json()['download_url']).content)) as archive:
        assert len([n for n in archive.namelist() if '/连续性证据/' in n and n.endswith('.jpg')])==4
    assert client.get(url+'/export').json()['report']['motion']['audio_checked'] is False

def test_visual_cross_side_evidence_and_manual_rework_dedup(prepared):
    p=prepared;j=execute(p,use_visual_model=True,visual_call_authorized=True)
    assert j['report']['visual_audit']['images_received']==4
    for indices in ([0,1],[2,3],[0,4]):
        with pytest.raises(ValueError):review.validate_pair({**REPORT,'issues':[{**REPORT['issues'][0],'frame_indices':indices}]})
    url=p[-1]+'/'+j['id']+'/rework';body={'revision':0,'issue_index':0,'confirmed':True}
    a=client.post(url,json=body);assert a.status_code==200,a.text
    assert client.post(url,json=body).json()['task_id']==a.json()['task_id'];assert not worker.claim_one()

def test_cross_episode_and_stale_source(prepared):
    p=prepared
    r=client.put(f"/api/v1/projects/{p[0]['id']}/files/episodes/2",json={'episode_no':2,'title':'合成第二集','script':'同一房间，角色继续等待。','plot':'等待'});assert r.status_code==200,r.text
    with connect() as con:project_media.register(con,p[0]['id'],2,'',p[1],'video')
    sides=[{'episode_no':ep,'media_id':p[1],'start_sec':0,'end_sec':1} for ep in (1,2)]
    j=execute(p,sides=sides,relation='episode_transition')
    assert not j['report']['asset_comparison']['shot_mapping_complete']
    original=p[2].read_bytes();p[2].write_bytes(b'changed');assert not detail(p,j)['current'];p[2].write_bytes(original)

def test_recover_collects_existing_report_without_another_inference(prepared,monkeypatch):
    p=prepared;j=execute(p,use_visual_model=True,visual_call_authorized=True)
    with connect() as con:
        con.execute("UPDATE continuity_review_jobs SET status='running',lease_until=?,report=NULL WHERE id=?",(time.time()-1,j['id']))
        con.execute("UPDATE tasks SET status='running' WHERE id=?",(j['task_id'],))
    review.recover();monkeypatch.setattr(review,'run_vision',lambda *a:pytest.fail('must not retry'))
    url=p[-1]+'/'+j['id']+'/recover';assert client.post(url,json={'revision':0}).status_code==400
    r=client.post(url,json={'revision':0,'process_checked':True});assert r.status_code==200,r.text
    assert r.json()['status']=='review' and r.json()['revision']==1

def test_changed_basis_stops_queued_job_before_processing(prepared,monkeypatch):
    p=prepared;r=create(p);assert r.status_code==201
    with connect() as con:con.execute("UPDATE project_file_episodes SET script='changed' WHERE project_id=?",(p[0]['id'],))
    monkeypatch.setattr(review,'run_motion',lambda *a:pytest.fail('must not process stale input'))
    worker.process(worker.claim_one());assert detail(p,r.json())['status']=='failed'

def test_gpu_busy_defers_same_job_without_model_or_scan(prepared,monkeypatch):
    from contextlib import contextmanager
    p=prepared;j=create(p,use_visual_model=True,visual_call_authorized=True).json()
    @contextmanager
    def busy(*args):raise compute_serial.Busy('synthetic GPU occupied');yield
    monkeypatch.setattr(compute_serial,'guard',busy)
    monkeypatch.setattr(review,'run_motion',lambda *a:pytest.fail('must not start under occupied GPU'))
    task=worker.claim_one();worker.process(task);after=detail(p,j)
    assert after['status']=='queued'
    with connect() as con:
        row=con.execute('SELECT status,payload FROM tasks WHERE id=?',(task['id'],)).fetchone()
        assert row['status']=='queued' and json.loads(row['payload'])['_gpu_not_before']>time.time()

def test_actual_cut_hint_without_error_verdict(prepared):
    p=prepared;tmp=p[2].with_name('cut.mp4')
    command=[find_media_binary('ffmpeg'),'-v','error','-i',str(p[2]),'-vf',"drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='gte(t,0.5)'",'-c:v','libx264','-an','-y',str(tmp)]
    assert video_review.run_command(command,30).returncode==0;tmp.replace(p[2])
    j=execute(p);assert any(h['kind']=='abrupt_change' for h in j['report']['motion']['sides'][0]['hints'])
    assert j['report']['automatic_quality_pass'] is False
