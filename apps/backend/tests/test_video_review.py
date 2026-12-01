import json,os,uuid
import pytest
from test_agent_platform import setup,project,prepare_production,client,agent,base,execute_one
from app import project_media,video_review as video
from app.main import connect,find_media_binary

@pytest.fixture
def prepared(setup,monkeypatch):
    monkeypatch.setattr(project_media,'MEDIA_ROOT',agent.MEDIA_ROOT);monkeypatch.setattr(video,'MEDIA_ROOT',agent.MEDIA_ROOT)
    p=project();run=prepare_production(p,monkeypatch)
    ffmpeg=find_media_binary('ffmpeg')
    if not ffmpeg or not find_media_binary('ffprobe'):pytest.skip('FFmpeg/ffprobe unavailable')
    mid=uuid.uuid4().hex;path=agent.MEDIA_ROOT/(mid+'.mp4')
    proc=video.run_command([ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-f','lavfi','-i','color=c=black:s=160x240:d=2:r=10',
        '-f','lavfi','-i','anullsrc=r=16000:cl=mono','-t','2','-c:v','libx264','-preset','ultrafast','-c:a','aac','-shortest','-y',str(path)],30)
    assert proc.returncode==0,proc.stderr.decode('utf-8','replace')
    with connect() as con:con.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)',(mid,'合成两秒黑场.mp4',path.name,'video/mp4',path.stat().st_size,'synthetic-video-test',agent.now()))
    shot=json.loads(run['source']['board']['payload'])['episodes'][0]['shots'][0]['id']
    r=client.post(f"/api/v1/projects/{p['id']}/media",json={'episode_no':1,'shot_id':shot,'media_id':mid,'kind':'video'});assert r.status_code==200,r.text
    return p,run,mid,path,shot

def inspect(p,run,mid,shot,**patch):
    return client.post(base(p)+'/'+run['id']+'/video-review',json={'revision':run['revision'],'media_id':mid,'confirmed':True,'samples':[{'at_sec':0.2,'shot_id':shot},{'at_sec':1.0,'shot_id':shot}],**patch})

def test_actual_ffmpeg_decode_samples_provenance_and_visual_handoff(prepared,monkeypatch):
    p,run,mid,path,shot=prepared
    r=inspect(p,run,mid,shot);assert r.status_code==200,r.text
    data=r.json();assert data['report']['decode_passed'] and len(data['frames'])==2
    assert any(i['type']=='black' for i in data['report']['issues'])
    assert data['run']['calls_used']==run['calls_used']  # Technical inspection did not invoke a model.
    for frame in data['frames']:
        assert (agent.MEDIA_ROOT/frame['stored_name']).is_file()
        with connect() as con:assert con.execute('SELECT included FROM project_media_refs WHERE media_id=?',(frame['media_id'],)).fetchone()[0]==0
    updated,_=execute_one(p,data['run'],monkeypatch)
    audit=updated['steps'][-1]['audit'];assert len(audit['video_samples'])==2
    assert all(v['source_video_id']==mid for v in audit['video_samples'].values())
    assert client.get(base(p)+'/'+run['id']+'/video-review').json()['reports'][0]['source_sha256']==video.sha(path)

def test_time_and_project_boundaries_before_sampling(prepared):
    p,run,mid,path,shot=prepared
    assert inspect(p,run,mid,shot,confirmed=False).status_code==400
    assert inspect(p,run,mid,shot,samples=[{'at_sec':99,'shot_id':shot}]).status_code==400
    assert inspect(p,run,mid,'foreign-shot').status_code==400
    assert inspect(p,run,'foreign-media',shot).status_code==400
    with connect() as con:assert not con.execute('SELECT 1 FROM agent_video_reviews WHERE run_id=?',(run['id'],)).fetchone()

def test_source_video_change_invalidates_its_existing_frames(prepared):
    p,run,mid,path,shot=prepared
    r=inspect(p,run,mid,shot);assert r.status_code==200,r.text
    data=r.json();stat=path.stat();os.utime(path,ns=(stat.st_atime_ns,stat.st_mtime_ns+1_000_000_000))
    frame=data['frames'][0]['media_id']
    queued=client.post(base(p)+'/'+run['id']+'/queue',json={'revision':data['run']['revision'],'execution_mode':'local','review_media_ids':[frame]})
    assert queued.status_code==409 and '来源视频' in queued.json()['detail']
