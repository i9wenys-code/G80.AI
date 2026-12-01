import uuid
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect
from app import project_files as pf

client=TestClient(app,base_url='http://127.0.0.1:8000')

@pytest.fixture
def ready(tmp_path,monkeypatch):
    monkeypatch.setattr(pf,'RELEASE_ROOT',tmp_path/'releases')
    pid=client.post('/api/v1/projects',json={'name':'生命周期测试-'+uuid.uuid4().hex}).json()['id']
    board=client.post('/api/v1/storyboards',json={'project_id':pid,'source':'manual','payload':{'episodes':[{'title':'第一集','shots':[{'description':'合成测试镜头','prompt':'test'}]}]}})
    assert board.status_code==200,board.text
    bid=board.json()['board']['id']
    payload={'episode_no':1,'title':'第一集','plot':'合成剧情','script':'甲：测试对白。','board_id':bid,'asset_refs':[]}
    assert client.put(f'/api/v1/projects/{pid}/files/episodes/1',json=payload).status_code==200
    r=client.post(f'/api/v1/projects/{pid}/files/publish',json={'version':'1.0.0'})
    assert r.status_code==200,r.text
    return pid,bid,payload,r.json()

def base(pid):return f'/api/v1/projects/{pid}/lifecycle'
def body(release):return {'release_id':release['id'],'confirmed':True,'backup_acknowledged':True,'warnings_acknowledged':True}

def test_complete_preserves_content_and_requires_backup_and_review(ready):
    pid,bid,payload,release=ready
    check=client.get(base(pid)+'/check').json()
    assert check['can_complete'] and check['warnings']
    assert client.post(base(pid)+'/complete',json={'release_id':release['id']}).status_code==400
    assert client.post(base(pid)+'/complete',json={**body(release),'warnings_acknowledged':False}).status_code==400
    assert client.post(base(pid)+'/complete',json={**body(release),'release_id':'stale'}).status_code==409
    result=client.post(base(pid)+'/complete',json=body(release))
    assert result.status_code==200,result.text
    assert result.json()['project']['status']=='archived'
    workspace=client.get(f'/api/v1/projects/{pid}/files').json()
    assert workspace['episodes'][0]['script']==payload['script']
    assert client.get(release['download_url']).status_code==200
    assert client.get(base(pid)+'/check').json()['last_completion']['release_id']==release['id']

@pytest.mark.parametrize('change',['episode','board','asset','zip'])
def test_changed_workspace_or_missing_backup_blocks_completion(ready,change):
    pid,bid,payload,release=ready
    if change=='episode':client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={**payload,'script':'已修改对白'})
    if change=='board':client.put('/api/v1/storyboards/'+bid,json={'payload':{'episodes':[{'title':'第一集','shots':[{'description':'修改后的镜头','prompt':'test'}]}]}})
    if change=='asset':client.post('/api/v1/visual-assets',json={'scope':'project','project_id':pid,'asset_type':'character','name':'新角色'})
    if change=='zip':(pf.RELEASE_ROOT/(release['id']+'.zip')).write_bytes(b'corrupt')
    check=client.get(base(pid)+'/check').json()
    assert not check['can_complete'] and check['blocking']
    assert client.post(base(pid)+'/complete',json=body(release)).status_code==409

def test_blank_successor_does_not_copy_and_selectable_status(ready):
    pid,bid,payload,release=ready
    name='下一部-'+uuid.uuid4().hex
    result=client.post(base(pid)+'/next',json={'name':name,'type':'漫剧'})
    assert result.status_code==200,result.text
    created=result.json()['project'];assert created['id']!=pid and created['status']=='planning'
    assert result.json()['content_copied'] is False
    workspace=client.get(f"/api/v1/projects/{created['id']}/files").json()
    assert workspace['episodes']==[] and workspace['assets']==[] and workspace['releases']==[]
    assert client.get('/api/v1/storyboards',params={'project_id':created['id']}).json()['items']==[]
    assert client.get(f'/api/v1/projects/{pid}/files').json()['episodes'][0]['script']==payload['script']
    assert client.post(base(pid)+'/next',json={'name':name}).status_code==409
    assert client.post(base(pid)+'/next',json={'name':'   '}).status_code==400

def test_empty_project_cannot_complete():
    pid=client.post('/api/v1/projects',json={'name':'空白-'+uuid.uuid4().hex}).json()['id']
    check=client.get(base(pid)+'/check').json()
    assert not check['can_complete'] and len(check['blocking'])>=2
    assert client.get(base('missing')+'/check').status_code==404

def test_queued_production_blocks_completion(ready):
    pid,bid,payload,release=ready
    with connect() as con:
        con.execute("INSERT INTO production_runs(id,project_id,project_name,episode_name,execution_mode,status,workflow_version,steps,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",('run-'+uuid.uuid4().hex,pid,'测试','第一集','local','queued','test','[]','2026-11-27','2026-11-27'))
    check=client.get(base(pid)+'/check').json()
    assert not check['can_complete'] and any('任务' in x for x in check['blocking'])
    assert client.post(base(pid)+'/complete',json=body(release)).status_code==409
