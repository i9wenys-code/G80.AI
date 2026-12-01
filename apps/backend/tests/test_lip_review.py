import json,time,wave
import pytest
from test_agent_platform import setup,client,base,project,agent
from test_video_review import prepared as video_prepared
from app import lip_review as lip,worker,review_hub
from app.main import connect

@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    monkeypatch.setattr(lip,'OUTPUT',tmp_path/'lip')
    monkeypatch.setattr(lip,'signature',lambda:{'python':'synthetic-helper','helper_sha256':'synthetic-sha','vendor_sha256':'synthetic-vendor','model_sha256':lip.MODEL_SHA,'face_model_sha256':lip.FACE_SHA})
    monkeypatch.setattr(lip,'run_helper',helper)
    return p,run,mid,path,base(p)+'/'+run['id']+'/lip-reviews'

def create(p,**patch):
    return client.post(p[-1],json={'revision':p[1]['revision'],'media_id':p[2],'request_key':'unique-lip-request','start_sec':0,'end_sec':2,'confirmed':True,'single_face_acknowledged':True,'research_use_acknowledged':True,**patch})
def get(p,jid):return next(j for j in client.get(p[-1]).json()['jobs'] if j['id']==jid)
def helper(request,output,on_pid):
    from PIL import Image
    folder=request.parent;on_pid(None)
    with wave.open(str(folder/'audio.wav'),'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000);wav.writeframes(bytes(64000))
    images=[]
    for i,at in enumerate((0,.96,1.96)):
        path=folder/f'frame-{i}.jpg';Image.new('RGB',(160,240),'black').save(path,'JPEG');images.append({'name':path.name,'sha256':lip.sha(path),'at_sec':at})
    result={'request_sha256':lip.sha(request),'model_sha256':lip.MODEL_SHA,'face_model_sha256':lip.FACE_SHA,'cloud_calls':0,
        'status':'insufficient_evidence','reasons':['single_face_coverage_below_95_percent','audio_is_silent_or_too_quiet'],'metrics':None,
        'single_face_fraction':0,'multiple_face_frames':0,'duration_sec':2,'video_frames':50,'mouth_motion_range':0,'elapsed_sec':.1,'images':images,
        'audio_sha256':lip.sha(folder/'audio.wav'),'automatic_quality_pass':False,'phoneme_accuracy_checked':False}
    output.write_text(json.dumps(result),encoding='utf-8');return result

def test_grants_scope_interval_and_duplicate_submission(prepared):
    p=prepared
    for key in ('confirmed','single_face_acknowledged','research_use_acknowledged'):assert create(p,**{key:False}).status_code==400
    assert create(p,end_sec=1).status_code==400
    assert create(p,end_sec=16).status_code==400
    assert create(p,end_sec=3).status_code==409
    assert create(p,execution_mode='cloud').status_code==422
    assert create(p,media_id='foreign').status_code==400
    first=create(p);assert first.status_code==201,first.text
    assert create(p).json()['id']==first.json()['id']
    assert create(p,crop_mode='already_cropped').status_code==409
    assert create(p,request_key='second-request').status_code==409
    other=project();assert client.get(base(other)+'/'+p[1]['id']+'/lip-reviews').status_code==404

def test_real_interval_decode_inconclusive_evidence_and_frozen_export(prepared):
    p=prepared;r=create(p);assert r.status_code==201,r.text;task=worker.claim_one();assert task['task_type']=='lip_review';worker.process(task)
    job=get(p,r.json()['id']);assert job['status']=='review',job.get('error')
    assert job['report']['measurement']['status']=='insufficient_evidence' and not job['report']['automatic_quality_pass']
    assert 'engine' not in job['spec'] and not worker.claim_one()
    assert client.get(p[-1]+'/'+job['id']+'/frames/0').status_code==200
    assert client.get(p[-1]+'/'+job['id']+'/export').json()['evidence_current']
    (lip.OUTPUT/job['id']/'frame-0.jpg').write_bytes(b'changed')
    assert client.get(p[-1]+'/'+job['id']+'/frames/0').status_code==409
    assert not client.get(p[-1]+'/'+job['id']+'/export').json()['evidence_current']

def test_source_and_engine_drift_prevent_model_calls(prepared,monkeypatch):
    p=prepared;j=create(p).json();original=p[3].read_bytes();p[3].write_bytes(b'changed')
    monkeypatch.setattr(lip,'run_helper',lambda *a:pytest.fail('must not infer'))
    worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed';assert not (lip.OUTPUT/j['id']).exists();p[3].write_bytes(original)
    j=create(p,request_key='new-after-failure').json();monkeypatch.setattr(lip,'signature',lambda:{'changed':True})
    worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed' and not (lip.OUTPUT/j['id']).exists()

def test_interruption_recovery_does_not_replay_or_ignore_running_child(prepared,monkeypatch):
    p=prepared;j=create(p).json();worker.process(worker.claim_one())
    with connect() as con:con.execute("UPDATE lip_review_jobs SET status='running',report=NULL,helper_pid=999999,lease_until=? WHERE id=?",(time.time()-5,j['id']))
    lip.recover();assert get(p,j['id'])['status']=='needs_attention' and not worker.claim_one()
    url=p[-1]+'/'+j['id']+'/recover';assert client.post(url,json={}).status_code==400
    monkeypatch.setattr(lip,'child_alive',lambda j:True)
    assert client.post(url,json={'confirmed':True}).status_code==409
    assert create(p,request_key='duplicate-while-orphan-active').status_code==409
    monkeypatch.setattr(lip,'child_alive',lambda j:False)
    r=client.post(url,json={'confirmed':True});assert r.status_code==200,r.text;assert r.json()['status']=='review'

def test_tampered_input_blocks_recovery(prepared):
    p=prepared;j=create(p).json();worker.process(worker.claim_one())
    with connect() as con:con.execute("UPDATE lip_review_jobs SET status='needs_attention',report=NULL WHERE id=?",(j['id'],))
    (lip.OUTPUT/j['id']/'clip.avi').write_bytes(b'changed')
    assert client.post(p[-1]+'/'+j['id']+'/recover',json={'confirmed':True}).status_code==409

def test_valid_measurement_cannot_claim_quality_probability_or_wrong_direction(prepared,monkeypatch):
    p=prepared
    def wrong(*args):
        raw=helper(*args);raw.update(status='measured_hint',reasons=[],single_face_fraction=1)
        raw['metrics']={'offset_frames':3,'audio_delay_relative_to_video_ms':120,'confidence_gap':10,'distance_curve':[5]*31}
        return raw
    monkeypatch.setattr(lip,'run_helper',wrong);j=create(p).json();worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed'

def test_lip_only_hub_scope_and_uniform_version_snapshot(prepared):
    p=prepared;j=create(p).json();worker.process(worker.claim_one())
    url=base(p[0])+'/'+p[1]['id']+'/review-reports'
    r=client.post(url,json={'revision':p[1]['revision'],'request_key':'lip-only-hub','media_id':p[2],'lip_job_id':j['id'],'confirmed':True})
    assert r.status_code==201,r.text;r=r.json()
    assert r['payload']['lip']['id']==j['id'] and not r['payload']['automatic_quality_pass']
    assert any(f['origin']=='lip_measurement' for f in r['findings'])
    assert any('全片口型' in s for s in r['payload']['uncovered'])
    release=client.post(f"/api/v1/projects/{p[0]['id']}/files/publish",json={'version':'0.0.1'});assert release.status_code==200,release.text
    with connect() as con:
        snap=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(release.json()['id'],)).fetchone()[0]);a=snap['agents'][0]
        assert a['lip_reviews'][0]['id']==j['id'] and a['review_reports'][0]['payload']['lip']['id']==j['id']
    path=lip.OUTPUT/j['id']/'audio.wav';path.write_bytes(b'changed')
    assert not client.get(url+'/'+r['id']).json()['freshness']['current']
