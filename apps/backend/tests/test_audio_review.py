import json,time
import pytest
from test_agent_platform import setup,client,base,project,agent
from test_video_review import prepared as video_prepared
from app import audio_review as audio,worker
from app.main import connect

@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    monkeypatch.setattr(audio,'OUTPUT',tmp_path/'audio')
    monkeypatch.setattr(audio,'signature',lambda:{'python':'synthetic-helper','model':'synthetic-model','helper_sha256':'synthetic-sha','model_sha256':audio.MODEL_SHA})
    return p,run,mid,path,shot,base(p)+'/'+run['id']+'/audio-reviews'

def create(prepared,**patch):
    p,run,mid,path,shot,url=prepared
    return client.post(url,json={'revision':run['revision'],'media_id':mid,'request_key':'unique-audio-request','expected_text':'你好世界','confirmed':True,**patch})

def helper(request,output,on_pid):
    on_pid(None)
    raw={'request_sha256':audio.sha(request),'model_sha256':audio.MODEL_SHA,'cloud_calls':0,'text':'你好世界',
        'segments':[{'start':.2,'end':1.8,'text':'你好世界','words':[{'word':'你好','start':.2,'end':.8},{'word':'世界','start':1,'end':1.8}]}],
        'elapsed_sec':.01,'digital_silence':False,'lip_sync_checked':False}
    output.write_text(json.dumps(raw),encoding='utf-8');return raw

def get(prepared,jid):return next(j for j in client.get(prepared[-1]).json()['jobs'] if j['id']==jid)

def test_authorization_project_scope_idempotency_and_active_gate(prepared):
    assert create(prepared,confirmed=False).status_code==400
    assert create(prepared,media_id='foreign').status_code==400
    assert create(prepared,execution_mode='cloud').status_code==422
    first=create(prepared);assert first.status_code==201,first.text
    assert create(prepared).json()['id']==first.json()['id']
    assert create(prepared,expected_text='其他').status_code==409
    assert create(prepared,request_key='another-request').status_code==409
    other=project();assert client.get(base(other)+'/'+prepared[1]['id']+'/audio-reviews').status_code==404

def test_real_audio_decode_report_srt_and_no_automatic_quality_pass(prepared,monkeypatch):
    monkeypatch.setattr(audio,'run_helper',helper)
    r=create(prepared);assert r.status_code==201,r.text
    task=worker.claim_one();assert task['task_type']=='audio_review';worker.process(task)
    job=get(prepared,r.json()['id']);assert job['status']=='review',job.get('error')
    report=job['report'];assert not report['lip_sync_checked'] and report['status']=='needs_human_review'
    assert report['comparison']['difference_count']==0
    assert report['source_sha256']==audio.sha(prepared[3])
    assert (audio.OUTPUT/job['id']/'audio.wav').is_file()
    export=client.get(prepared[-1]+'/'+job['id']+'/export/srt');assert '00:00:00,200 --> 00:00:01,800' in export.text
    assert client.get(prepared[-1]+'/'+job['id']+'/export/json').json()['transcript']['text']=='你好世界'
    assert not worker.claim_one()
    assert client.get(base(prepared[0])+'/'+prepared[1]['id']).json()['stage']==prepared[1]['stage']

def test_caption_validation_offsets_diff_and_unmapped_scope(prepared):
    assert create(prepared,subtitle_srt='invalid').status_code==400
    srt='1\n00:00:00,000 --> 00:00:02,000\n你好世界'
    assert create(prepared,subtitle_srt=srt,expected_text='不一样').status_code==400
    assert create(prepared,subtitle_srt=srt.replace('02,000','03,000')).status_code==409
    raw={'text':'你好世界','segments':[{'start':1,'end':2,'text':'你好世界'}]}
    spec={'expected_text':'你好世界','cues':audio.parse_srt(srt)}
    report=audio.comparison(spec,raw);assert report['subtitle_timing'][0]['start_delta_sec']==1
    assert report['subtitle_timing'][0]['status']=='timing_hint'
    report=audio.comparison({'expected_text':'你好朋友','cues':[]},raw)
    assert report['difference_count'] and report['differences'][0]['expected']=='朋友'
    assert not audio.comparison({'expected_text':'','cues':[]},raw)['text_comparison_available']
    assert audio.normalized('你好， WORLD!')=='你好world'

def test_mutated_source_and_engine_fail_before_recognition(prepared,monkeypatch):
    r=create(prepared);assert r.status_code==201
    monkeypatch.setattr(audio,'run_helper',lambda *args:pytest.fail('must not infer'))
    original=prepared[3].read_bytes();prepared[3].write_bytes(b'changed')
    worker.process(worker.claim_one());job=get(prepared,r.json()['id']);assert job['status']=='failed'
    assert not (audio.OUTPUT/job['id']).exists();prepared[3].write_bytes(original)

def test_interrupt_recovery_does_not_replay_and_scope_checked(prepared,monkeypatch):
    monkeypatch.setattr(audio,'run_helper',helper)
    job=create(prepared).json();worker.process(worker.claim_one())
    with connect() as con:
        con.execute("UPDATE audio_review_jobs SET status='running',report=NULL,helper_pid=999999,lease_until=? WHERE id=?",(time.time()-5,job['id']))
    audio.recover();assert get(prepared,job['id'])['status']=='needs_attention';assert not worker.claim_one()
    url=prepared[-1]+'/'+job['id']+'/recover'
    assert client.post(url,json={}).status_code==400
    monkeypatch.setattr(audio,'child_alive',lambda j:True)
    assert client.post(url,json={'confirmed':True}).status_code==409
    assert create(prepared,request_key='different-request').status_code==409
    monkeypatch.setattr(audio,'child_alive',lambda j:False)
    response=client.post(url,json={'confirmed':True});assert response.status_code==200,response.text
    assert response.json()['status']=='review' and not worker.claim_one()

def test_recovery_rejects_tampered_audio_evidence(prepared,monkeypatch):
    monkeypatch.setattr(audio,'run_helper',helper)
    job=create(prepared).json();worker.process(worker.claim_one())
    with connect() as con:con.execute("UPDATE audio_review_jobs SET status='needs_attention',report=NULL WHERE id=?",(job['id'],))
    (audio.OUTPUT/job['id']/'audio.wav').write_bytes(b'changed')
    assert client.post(prepared[-1]+'/'+job['id']+'/recover',json={'confirmed':True}).status_code==409

def test_composition_uses_selected_voice_instead_of_generated_video_audio(prepared,tmp_path):
    import numpy as np
    from app import trial_production as trial,video_review
    from app.main import find_media_binary
    ffmpeg=find_media_binary('ffmpeg');video=tmp_path/'with-unrelated-audio.mp4';voice=tmp_path/'selected-voice.wav'
    p=video_review.run_command([ffmpeg,'-v','error','-f','lavfi','-i','color=c=blue:s=160x240:d=2:r=10',
        '-f','lavfi','-i','sine=frequency=440:duration=2','-c:v','libx264','-c:a','aac','-shortest','-y',str(video)],30);assert p.returncode==0
    p=video_review.run_command([ffmpeg,'-v','error','-f','lavfi','-i','sine=frequency=880:duration=1','-y',str(voice)],30);assert p.returncode==0
    result=trial._compose(video,voice,None,tmp_path/'final.mp4',2)
    p=video_review.run_command([ffmpeg,'-v','error','-i',str(result),'-vn','-ar','16000','-ac','1','-f','f32le','-'],30);assert p.returncode==0
    samples=np.frombuffer(p.stdout,dtype=np.float32);part=samples[3200:11200];peak=np.argmax(np.abs(np.fft.rfft(part)))*16000/len(part)
    assert abs(peak-880)<5  # Actual decoded sound, not a command-string assertion.
    assert len(samples)/16000>=1.95 and np.max(np.abs(samples[24000:]))<.001
