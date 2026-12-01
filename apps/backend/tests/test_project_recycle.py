import json,uuid,hashlib,sqlite3
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect,_migrate_legacy_data
from app import project_recycle as recycle,project_files as files,full_episode
client=TestClient(app,base_url='http://127.0.0.1:8000')

@pytest.fixture
def project(tmp_path,monkeypatch):
    monkeypatch.setattr(recycle,'BACKUP_ROOT',tmp_path/'backups');monkeypatch.setattr(files,'RELEASE_ROOT',tmp_path/'releases');monkeypatch.setattr(full_episode,'_JOBS',{})
    # Tests share one isolated database. Clear leftover synthetic active tasks from earlier test modules.
    with connect() as con:con.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('queued','running','processing','pending')")
    return client.post('/api/v1/projects',json={'name':'回收合成-'+uuid.uuid4().hex}).json()
def preview(pid):return client.get(f'/api/v1/project-recycle/{pid}/preview').json()
def trash(p,**patch):
    d=preview(p['id']);return client.post(f"/api/v1/project-recycle/{p['id']}/trash",json={'confirmed':True,'typed_name':p['name'],'basis':d['basis'],**patch})

def test_populated_project_backup_recovery_preserves_identity_and_release(project):
    p=project;pid=p['id'];body={'episode_no':2,'title':'第二集','script':'合成对白','plot':'合成剧情'}
    client.put(f'/api/v1/projects/{pid}/files/episodes/2',json=body)
    release=client.post(f'/api/v1/projects/{pid}/files/publish',json={'version':'1.0.0'}).json()
    original=client.get(release['download_url']).content
    assert client.delete('/api/v1/projects/'+pid).status_code==409
    assert trash(p,typed_name='wrong').status_code==400
    r=trash(p);assert r.status_code==200,r.text
    record=r.json();backup=recycle.BACKUP_ROOT/record['backup_name']
    assert hashlib.sha256(backup.read_bytes()).hexdigest()==record['backup_sha256']
    with sqlite3.connect(backup) as con:assert con.execute('SELECT COUNT(*) FROM projects WHERE id=?',(pid,)).fetchone()[0]==1
    assert pid not in [r['id'] for r in client.get('/api/v1/projects').json()['items']]
    assert client.get('/api/v1/projects/'+pid).status_code==410
    assert client.put(f'/api/v1/projects/{pid}/files/episodes/2',json={**body,'script':'不应保存'}).status_code==410
    assert client.get('/api/v1/project-recycle').json()['items'][0]['id']==pid
    restored=client.post(f'/api/v1/project-recycle/{pid}/restore',json={'confirmed':True})
    assert restored.status_code==200 and restored.json()['project']==p
    assert client.get(release['download_url']).content==original
    assert client.get(f'/api/v1/projects/{pid}/files').json()['episodes'][0]['script']=='合成对白'
    assert pid in [r['id'] for r in client.get('/api/v1/projects').json()['items']]

def test_stale_preview_and_active_task_prevent_recycle(project):
    p=project;pid=p['id'];d=preview(pid)
    client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={'episode_no':1,'title':'新增','script':'新内容'})
    assert trash(p,basis=d['basis']).status_code==409
    task='recycle-task-'+uuid.uuid4().hex
    with connect() as con:con.execute("INSERT INTO tasks(id,task_type,status,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)",(task,'test','running',json.dumps({'project_id':pid}),'test','test'))
    assert preview(pid)['blocking']
    assert trash(p).status_code==409
    with connect() as con:con.execute("UPDATE tasks SET status='cancelled' WHERE id=?",(task,))
    assert not preview(pid)['blocking']

def test_backup_failure_keeps_project_and_other_projects_untouched(project,monkeypatch):
    p=project
    def failed(path):raise OSError('simulated full disk')
    monkeypatch.setattr(recycle,'backup_database',failed)
    assert trash(p).status_code==503
    assert client.get('/api/v1/projects/'+p['id']).status_code==200
    with connect() as con:assert not con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(p['id'],)).fetchone()

def test_archived_project_can_load_restore_and_keep_status(project):
    p=project;pid=p['id'];client.patch('/api/v1/projects/'+pid,json={'status':'archived'})
    assert client.get('/api/v1/projects/'+pid).json()['project']['status']=='archived'
    assert trash(p).status_code==200
    assert client.post(f'/api/v1/project-recycle/{pid}/restore',json={'confirmed':True}).json()['project']['status']=='archived'

def test_explicit_workspace_does_not_import_legacy_data(tmp_path,monkeypatch):
    monkeypatch.setenv('80ERA_DATA_DIR',str(tmp_path/'new-workspace'))
    _migrate_legacy_data(tmp_path/'new-workspace')
    assert not (tmp_path/'new-workspace/database/80era.db').exists()
