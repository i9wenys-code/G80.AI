import json
import pytest
from test_agent_platform import setup,client,base,project,agent
from test_video_review import prepared as video_prepared
from test_semantic_review import prepared as visual_prepared,plan as visual_plan,enqueue as visual_enqueue,helper as visual_helper
from test_audio_review import helper as audio_helper
from app import review_hub as hub,audio_review as audio,semantic_review as visual,worker
from app.main import connect

@pytest.fixture
def prepared(visual_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot,vurl=visual_prepared
    monkeypatch.setattr(visual,'run_helper',visual_helper)
    v=visual_plan(visual_prepared);visual_enqueue(visual_prepared,v);worker.process(worker.claim_one())
    monkeypatch.setattr(audio,'OUTPUT',tmp_path/'audio')
    monkeypatch.setattr(audio,'signature',lambda:{'python':'synthetic-helper','model':'synthetic-model','helper_sha256':'synthetic-sha','model_sha256':audio.MODEL_SHA})
    monkeypatch.setattr(audio,'run_helper',audio_helper)
    aurl=base(p)+'/'+run['id']+'/audio-reviews'
    r=client.post(aurl,json={'revision':run['revision'],'request_key':'review-hub-audio','media_id':mid,'expected_text':'不一样的对白','confirmed':True});assert r.status_code==201,r.text
    a=r.json();worker.process(worker.claim_one())
    return {'p':p,'run':run,'mid':mid,'path':path,'visual':v['id'],'audio':a['id'],'url':base(p)+'/'+run['id']+'/review-reports'}

def create(p,**patch):
    return client.post(p['url'],json={'revision':p['run']['revision'],'request_key':'unique-review-report','media_id':p['mid'],'visual_job_id':p['visual'],'audio_job_id':p['audio'],'confirmed':True,**patch})
def load(p,rid):return client.get(p['url']+'/'+rid).json()
def human(p,r,**patch):
    return client.post(p['url']+'/'+r['id']+'/review',json={'revision':r['revision'],'decision':'reviewed_scope','watched_source':True,'evidence_checked':True,'limitations_acknowledged':True,'note':'合成验收：只记录人工意见，未判定口型自动通过。',**patch})
def action(p,r,key=None):
    return client.post(p['url']+'/'+r['id']+'/rework',json={'revision':r['revision'],'finding_key':key or r['findings'][0]['key'],'confirmed':True})

def test_frozen_same_video_report_scope_idempotence_no_models(prepared,monkeypatch):
    p=prepared;monkeypatch.setattr(visual,'run_helper',lambda *a:pytest.fail('must not infer'));monkeypatch.setattr(audio,'run_helper',lambda *a:pytest.fail('must not infer'))
    assert create(p,confirmed=False).status_code==400
    assert create(p,visual_job_id=None,audio_job_id=None).status_code==400
    assert create(p,media_id='foreign').status_code==400
    assert create(p,execution_mode='cloud').status_code==422
    r=create(p);assert r.status_code==201,r.text;r=r.json()
    assert create(p).json()['id']==r['id']
    assert create(p,audio_job_id=None).status_code==409
    assert r['payload']['visual'] and r['payload']['audio'] and not r['payload']['automatic_quality_pass']
    assert not r['payload']['visual']['coverage']['lip_sync_checked']
    assert any('口型' in text for text in r['payload']['uncovered']);assert r['freshness']['current']
    other=project();assert client.get(base(other)+'/'+p['run']['id']+'/review-reports/'+r['id']).status_code==404
    assert not worker.claim_one()

def test_completed_evidence_and_same_media_required(prepared):
    p=prepared
    with connect() as con:
        con.execute("UPDATE audio_review_jobs SET media_id='separate-voice' WHERE id=?",(p['audio'],))
    assert create(p).status_code==400
    with connect() as con:
        con.execute('UPDATE audio_review_jobs SET media_id=? WHERE id=?',(p['mid'],p['audio']))
        con.execute("UPDATE semantic_review_segments SET status='pending' WHERE job_id=? AND ordinal=0",(p['visual'],))
    assert create(p).status_code==409
    r=create(p,visual_job_id=None);assert r.status_code==201,r.text
    assert '未选择画面复核证据' in r.json()['payload']['uncovered']

def test_manual_review_history_acknowledgements_and_export_snapshot(prepared):
    p=prepared;r=create(p).json();url=p['url']+'/'+r['id']
    assert human(p,r,watched_source=False).status_code==400
    first=human(p,r);assert first.status_code==200,first.text
    assert human(p,r).status_code==409
    r=first.json();assert r['status']=='reviewed_scope' and len(r['events'])==1
    second=human(p,r,decision='needs_revision',note='补充人工意见，保留前次意见');assert second.status_code==200
    r=second.json();assert len(r['events'])==2 and r['events'][0]['payload']['decision']=='reviewed_scope'
    exported=client.get(url+'/export').json();assert len(exported['events'])==2 and exported['freshness']['current']
    release=client.post(f"/api/v1/projects/{p['p']['id']}/files/publish",json={'version':'0.0.1'});assert release.status_code in (200,201),release.text
    with connect() as con:
        snap=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(release.json()['id'],)).fetchone()[0])
        report=snap['agents'][0]['review_reports'][0];assert len(report['events'])==2 and not report['payload']['automatic_quality_pass']

def test_human_findings_manual_work_and_explicit_waiver(prepared):
    p=prepared;r=create(p).json();url=p['url']+'/'+r['id']
    finding={'revision':r['revision'],'start_sec':.5,'end_sec':1.5,'category':'lip_sync','note':'人工观察：此区间需要逐帧核对嘴型。'}
    assert client.post(url+'/findings',json={**finding,'end_sec':3}).status_code==400
    response=client.post(url+'/findings',json=finding);assert response.status_code==200,response.text;r=response.json()
    key=r['findings'][-1]['key'];a=action(p,r,key);assert a.status_code==200;a=a.json()
    assert action(p,r,key).json()['id']==a['id'];r=load(p,r['id'])
    assert human(p,r).status_code==409
    with connect() as con:assert con.execute('SELECT status FROM tasks WHERE id=?',(a['task_id'],)).fetchone()[0]=='planned'
    assert not worker.claim_one()
    resolution={'revision':r['revision'],'decision':'waived','note':'人工确认是导演设计，保留这条审片观察。','confirmed':True}
    target=url+'/actions/'+a['id']+'/resolve';assert client.post(target,json={**resolution,'confirmed':False}).status_code==400
    assert client.post(target,json=resolution).json()['status']=='waived'
    assert client.post(target,json=resolution).json()['reused'];r=load(p,r['id']);assert human(p,r).status_code==200
    assert len(r['events'])==3  # finding, created, resolved; no record silently erased.

def test_source_mutation_invalidates_actions_but_preserves_old_report(prepared):
    p=prepared;r=create(p).json();original=p['path'].read_bytes();p['path'].write_bytes(b'changed')
    assert not load(p,r['id'])['freshness']['current']
    assert human(p,r).status_code==409 and action(p,r).status_code==409
    old=client.get(p['url']+'/'+r['id']+'/export').json();assert not old['freshness']['current'] and old['payload']==r['payload']
    p['path'].write_bytes(original)

def test_evidence_recheck_invalidates_frozen_bundle(prepared):
    p=prepared;r=create(p).json()
    with connect() as con:
        row=con.execute('SELECT id,report FROM semantic_review_segments WHERE job_id=? AND ordinal=0',(p['visual'],)).fetchone()
        report=json.loads(row['report']);report['observations']='新的复检观察'
        con.execute('UPDATE semantic_review_segments SET report=? WHERE id=?',(agent.packed(report),row['id']))
    stale=load(p,r['id']);assert not stale['freshness']['current'] and stale['payload']==r['payload']
    fresh=create(p,request_key='new-review-evidence').json();assert fresh['freshness']['current']

def test_rework_requires_new_current_manually_reviewed_evidence(prepared):
    p=prepared;old=create(p).json();a=action(p,old).json();old=load(p,old['id'])
    target=p['url']+'/'+old['id']+'/actions/'+a['id']+'/resolve'
    body={'revision':old['revision'],'decision':'verified_with_new_report','replacement_report_id':old['id'],'note':'核对复检证据','confirmed':True}
    assert client.post(target,json=body).status_code==409
    duplicate=create(p,request_key='same-evidence-new-container').json();duplicate=human(p,duplicate).json()
    assert client.post(target,json={**body,'replacement_report_id':duplicate['id']}).status_code==409
    aurl=base(p['p'])+'/'+p['run']['id']+'/audio-reviews'
    new_audio=client.post(aurl,json={'revision':p['run']['revision'],'request_key':'actual-recheck-request','media_id':p['mid'],'expected_text':'不一样的对白','confirmed':True})
    assert new_audio.status_code==201,new_audio.text;worker.process(worker.claim_one());p['audio']=new_audio.json()['id']
    fresh=create(p,request_key='actual-new-evidence').json()
    assert client.post(target,json={**body,'replacement_report_id':fresh['id']}).status_code==409
    fresh=human(p,fresh).json();assert fresh['status']=='reviewed_scope'
    with connect() as con:
        created=con.execute('SELECT created_at FROM audio_review_jobs WHERE id=?',(p['audio'],)).fetchone()[0]
        con.execute("UPDATE audio_review_jobs SET created_at='2000-01-01T00:00:00+00:00' WHERE id=?",(p['audio'],))
    assert client.post(target,json={**body,'replacement_report_id':fresh['id']}).status_code==409
    with connect() as con:con.execute('UPDATE audio_review_jobs SET created_at=? WHERE id=?',(created,p['audio']))
    result=client.post(target,json={**body,'replacement_report_id':fresh['id']});assert result.status_code==200,result.text
    assert result.json()['status']=='resolved'
    with connect() as con:assert con.execute('SELECT status FROM tasks WHERE id=?',(a['task_id'],)).fetchone()[0]=='succeeded'
    assert not worker.claim_one()

def test_missing_binary_evidence_prevents_human_acceptance(prepared):
    p=prepared;r=create(p).json();path=audio.OUTPUT/p['audio']/'audio.wav';path.write_bytes(b'tampered')
    assert human(p,r).status_code==409
    assert not load(p,r['id'])['freshness']['current']

def test_frozen_frame_is_pinned_even_after_current_attempt_changes(prepared,tmp_path):
    p=prepared;r=create(p).json();segment=r['payload']['visual']['segments'][0];url=p['url']+'/'+r['id']+'/frames/'+segment['id']+'/0'
    first=client.get(url);assert first.status_code==200 and first.headers['cache-control']=='no-store'
    with connect() as con:
        audit=dict(segment['audit']);audit['attempt_id']='different-new-attempt'
        con.execute('UPDATE semantic_review_segments SET audit=? WHERE id=?',(agent.packed(audit),segment['id']))
    # Current job can change; the immutable report must keep serving its original sample.
    assert client.get(url).content==first.content
    image=segment['audit']['images'][0];path=visual.OUTPUT/p['visual']/segment['audit']['attempt_id']/image['name'];path.write_bytes(b'changed')
    assert client.get(url).status_code==409
