import json,time,shutil
import pytest
from test_agent_platform import setup,client,base,project,agent
from test_video_review import prepared as video_prepared
from app import lip_repair as repair,worker,video_review,quick_test
from app.main import connect,find_media_binary

@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    converted=path.with_name('converted.mp4');proc=video_review.run_command([find_media_binary('ffmpeg'),'-v','error','-i',str(path),'-vf','fps=25','-c:v','libx264','-c:a','copy','-y',str(converted)],30);assert proc.returncode==0
    converted.replace(path)
    with connect() as con:con.execute('UPDATE media_assets SET size_bytes=? WHERE id=?',(path.stat().st_size,mid))
    monkeypatch.setattr(repair,'OUTPUT',tmp_path/'repairs');monkeypatch.setattr(repair,'signature',lambda:{'python':'synthetic-helper','helper_sha256':'synthetic-sha','manifest_sha256':repair.MANIFEST_SHA})
    monkeypatch.setattr(repair,'resources',lambda:None);monkeypatch.setattr(repair,'run_helper',helper);monkeypatch.setattr(quick_test,'MEDIA_ROOT',agent.MEDIA_ROOT)
    return p,run,mid,path,base(p)+'/'+run['id']+'/lip-repairs'
def create(p,**patch):return client.post(p[-1],json={'revision':p[1]['revision'],'request_key':'unique-repair-request','media_id':p[2],'confirmed':True,'single_face_confirmed':True,'model_scope_acknowledged':True,**patch})
def get(p,jid):return next(j for j in client.get(p[-1]).json()['jobs'] if j['id']==jid)
def helper(request,output,on_pid):
    cfg=json.loads(request.read_text(encoding='utf-8'));folder=request.parent;on_pid(None);source=cfg['video'];preview=folder/'candidate-preview.mp4';master=folder/'candidate-master.mkv'
    shutil.copyfile(source,preview)
    proc=video_review.run_command([find_media_binary('ffmpeg'),'-v','error','-i',source,'-c:v','ffv1','-c:a','copy','-y',str(master)],30);assert proc.returncode==0
    from PIL import Image
    masks=folder/'masks';masks.mkdir();hashes={}
    for i in range(50):
        target=masks/f'{i:04}.png';Image.new('L',(160,240),0).save(target);hashes[target.name]=repair.sha(target)
    raw={'request_sha256':repair.sha(request),'source_sha256':cfg['source_sha256'],'model_manifest_sha256':repair.MANIFEST_SHA,
        'master_sha256':repair.sha(master),'preview_sha256':repair.sha(preview),'lossless_outside_mask_max_difference':0,'original_audio_stream_copied':True,
        'source_frames_looped':False,'mean_changed_area_pixel_difference':1,'mask_sha256':hashes,'frames':50,'cloud_calls':0,'automatic_quality_pass':False}
    # Synthetic executor validates persistence/registration only, not generation or artistic quality.
    output.write_text(json.dumps(raw),encoding='utf-8');return raw

def test_local_confirmation_same_project_and_idempotence(prepared):
    p=prepared
    for key in ('confirmed','single_face_confirmed','model_scope_acknowledged'):assert create(p,**{key:False}).status_code==400
    assert create(p,execution_mode='cloud').status_code==422
    assert create(p,media_id='foreign').status_code==400
    first=create(p);assert first.status_code==201,first.text
    assert create(p).json()['id']==first.json()['id']
    assert create(p,request_key='another-repair').status_code==409
    other=project();assert client.get(base(other)+'/'+p[1]['id']+'/lip-repairs').status_code==404

def test_real_media_registration_default_exclusion_manual_review_and_version(prepared):
    p=prepared;original=repair.sha(p[3]);j=create(p).json();worker.process(worker.claim_one());job=get(p,j['id']);assert job['status']=='review',job.get('error')
    assert repair.sha(p[3])==original and not job['result']['original_media_replaced'] and not job['result']['automatic_quality_pass']
    with connect() as con:
        for mid in job['result']['media'].values():assert con.execute('SELECT included FROM project_media_refs WHERE project_id=? AND media_id=?',(p[0]['id'],mid)).fetchone()[0]==0
    url=p[-1]+'/'+j['id']+'/review';body={'revision':0,'decision':'reject_candidate','original_compared':True,'limits_acknowledged':True,'note':'合成测试：保存退回意见，不代表自动嘴型验收。'}
    assert client.post(url,json={**body,'original_compared':False}).status_code==400
    r=client.post(url,json=body);assert r.status_code==200,r.text;assert r.json()['status']=='rejected_candidate'
    assert client.post(url,json=body).status_code==409
    release=client.post(f"/api/v1/projects/{p[0]['id']}/files/publish",json={'version':'0.0.1'});assert release.status_code==200
    with connect() as con:
        snapshot=json.loads(con.execute('SELECT snapshot FROM project_file_releases WHERE id=?',(release.json()['id'],)).fetchone()[0]);assert snapshot['agents'][0]['lip_repairs'][0]['status']=='rejected_candidate'
    assert not worker.claim_one()

def test_source_or_model_drift_prevents_generation(prepared,monkeypatch):
    p=prepared;j=create(p).json();original=p[3].read_bytes();p[3].write_bytes(b'changed')
    monkeypatch.setattr(repair,'run_helper',lambda *a:pytest.fail('must not infer'));worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed';p[3].write_bytes(original)
    j=create(p,request_key='new-explicit-request').json();monkeypatch.setattr(repair,'signature',lambda:{'changed':True});worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed'

def test_missing_resources_prevents_output_and_does_not_clear_other_models(prepared,monkeypatch):
    p=prepared;j=create(p).json()
    def busy():raise ValueError('external GPU work present')
    monkeypatch.setattr(repair,'resources',busy);monkeypatch.setattr(repair,'run_helper',lambda *a:pytest.fail('must not infer'))
    worker.process(worker.claim_one());assert get(p,j['id'])['status']=='failed' and not (repair.OUTPUT/j['id']).exists()

def test_interrupt_restore_reuses_candidates_and_does_not_infer_again(prepared,monkeypatch):
    p=prepared;j=create(p).json();worker.process(worker.claim_one());done=get(p,j['id']);mids=done['result']['media']
    with connect() as con:
        con.execute('UPDATE project_media_refs SET included=1 WHERE project_id=? AND media_id=?',(p[0]['id'],mids['master']))
        con.execute("UPDATE lip_repair_jobs SET status='running',result=NULL,lease_until=? WHERE id=?",(time.time()-5,j['id']))
    repair.recover();assert get(p,j['id'])['status']=='needs_attention' and not worker.claim_one()
    target=p[-1]+'/'+j['id']+'/recover';assert client.post(target,json={}).status_code==400
    monkeypatch.setattr(repair,'child_alive',lambda j:True);assert client.post(target,json={'confirmed':True}).status_code==409
    monkeypatch.setattr(repair,'child_alive',lambda j:False);monkeypatch.setattr(repair,'run_helper',lambda *a:pytest.fail('must not rerun'))
    r=client.post(target,json={'confirmed':True});assert r.status_code==200,r.text;assert r.json()['result']['media']==mids
    with connect() as con:
        assert con.execute('SELECT included FROM project_media_refs WHERE project_id=? AND media_id=?',(p[0]['id'],mids['preview'])).fetchone()[0]==0
        assert con.execute('SELECT included FROM project_media_refs WHERE project_id=? AND media_id=?',(p[0]['id'],mids['master'])).fetchone()[0]==1

def test_mask_or_candidate_tamper_blocks_recovery_and_review(prepared):
    p=prepared;j=create(p).json();worker.process(worker.claim_one())
    (repair.OUTPUT/j['id']/'candidate-preview.mp4').write_bytes(b'changed')
    assert client.post(p[-1]+'/'+j['id']+'/review',json={'revision':0,'decision':'keep_candidate','original_compared':True,'limits_acknowledged':True,'note':'不得保留损坏候选'}).status_code==409
    with connect() as con:con.execute("UPDATE lip_repair_jobs SET status='needs_attention',result=NULL WHERE id=?",(j['id'],))
    assert client.post(p[-1]+'/'+j['id']+'/recover',json={'confirmed':True}).status_code==409
