import hashlib,io,json,uuid,zipfile
import pytest
from test_agent_platform import setup,project,client,agent
from app import project_media as media,project_files as files
from app.main import connect

@pytest.fixture(autouse=True)
def roots(setup,monkeypatch):
    monkeypatch.setattr(media,'MEDIA_ROOT',agent.MEDIA_ROOT)
    monkeypatch.setattr(files,'RELEASE_ROOT',setup/'versions')

def add(data=b'actual synthetic bytes',mime='image/png',ext='.png'):
    mid=uuid.uuid4().hex;stored=mid+ext;(media.MEDIA_ROOT/stored).write_bytes(data)
    with connect() as con:con.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?)',(mid,'synthetic'+ext,stored,mime,len(data),'test',agent.now()))
    return mid,media.MEDIA_ROOT/stored

def link(p,mid,**patch):return client.post('/api/v1/projects/'+p['id']+'/media',json={'episode_no':1,'shot_id':'shot-test','media_id':mid,'kind':'keyframe',**patch})

def publish(p,version='1.2.0'):
    r=client.post('/api/v1/projects/'+p['id']+'/files/publish',json={'version':version,'include_media':True});assert r.status_code==200,r.text;return r.json()

def test_delivery_streams_only_explicit_project_files_with_hashes(setup):
    p=project();other=project();mid,path=add();final,video=add(b'synthetic video bytes','video/mp4','.mp4');outside,_=add(b'not selected')
    assert link(p,mid).status_code==200
    assert link(p,mid,shot_id='second-shot').status_code==200
    assert link(p,final,kind='final',shot_id='episode').status_code==200
    assert link(other,outside).status_code==200
    release=publish(p);manifest=release['manifest']
    assert manifest['production_media_included'] and manifest['media_count']==2 and not manifest['media_quality_verified']
    data=(files.RELEASE_ROOT/(release['id']+'.zip')).read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for f in manifest['files']:
            content=z.read(next(n for n in z.namelist() if n.endswith('/'+f['path'])))
            assert hashlib.sha256(content).hexdigest()==f['sha256']
        assert len([n for n in z.namelist() if mid in n and n.endswith('.png')])==1
        assert any(n.startswith(next(iter(z.namelist())).split('/')[0]+'/07_成片与交付/') and n.endswith('.mp4') for n in z.namelist())
        assert not any(outside in n for n in z.namelist())
    assert path.exists() and video.exists()
    path.write_bytes(b'changed after release')
    episode=client.get(f"/api/v1/projects/{p['id']}/files/releases/{release['id']}/episodes/1/download")
    assert episode.status_code==200
    with zipfile.ZipFile(io.BytesIO(episode.content)) as z:assert z.read(next(n for n in z.namelist() if mid in n and n.endswith('.png')))==b'actual synthetic bytes'

def test_missing_or_changed_files_stop_publication_and_allow_retry(setup,monkeypatch):
    p=project();mid,path=add();assert link(p,mid).status_code==200;original=media.stream_into
    def change(archive,folder,items):path.write_bytes(b'changed');return original(archive,folder,items)
    monkeypatch.setattr(media,'stream_into',change)
    r=client.post('/api/v1/projects/'+p['id']+'/files/publish',json={'version':'1.0.0','include_media':True})
    assert r.status_code==409
    with connect() as con:assert not con.execute('SELECT 1 FROM project_file_releases WHERE project_id=?',(p['id'],)).fetchone()
    monkeypatch.setattr(media,'stream_into',original);path.unlink()
    r=client.get('/api/v1/projects/'+p['id']+'/media/preview');assert r.json()['blocking']
    assert link(p,mid,included=False).status_code==200
    release=publish(p,'1.0.0');assert not release['manifest']['production_media_included']

def test_explicit_mime_and_path_boundaries(setup):
    p=project();mid,path=add()
    assert link(p,mid,kind='final').status_code==400
    assert link(p,mid).status_code==200
    with connect() as con:con.execute('UPDATE media_assets SET stored_name=? WHERE id=?',('../outside.png',mid))
    assert client.get('/api/v1/projects/'+p['id']+'/media/preview').json()['blocking']
    assert link(p,mid,included=False).status_code==200

def test_automatic_collection_does_not_reset_delivery_choices(setup):
    p=project();mid,path=add();assert link(p,mid).status_code==200
    assert link(p,mid,included=False).status_code==200
    with connect() as con:media.register(con,p['id'],1,'shot-test',mid,'keyframe',preserve_selection=True)
    assert not client.get('/api/v1/projects/'+p['id']+'/media').json()['items'][0]['included']
