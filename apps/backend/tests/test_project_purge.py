import hashlib,json,sqlite3,uuid,zipfile
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect
from app import project_purge as purge,project_recycle as recycle,project_files as files,full_episode
client=TestClient(app,base_url='http://127.0.0.1:8000')
@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(purge,'BACKUP_ROOT',tmp_path/'purge-backups');monkeypatch.setattr(recycle,'BACKUP_ROOT',tmp_path/'recycle-backups');monkeypatch.setattr(files,'RELEASE_ROOT',tmp_path/'versions');monkeypatch.setattr(full_episode,'JOBS_ROOT',tmp_path/'jobs');monkeypatch.setattr(full_episode,'_JOBS',{})
    with connect() as con:con.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('queued','running','processing','pending')")
    return tmp_path
def project():return client.post('/api/v1/projects',json={'name':'永久清理合成-'+uuid.uuid4().hex}).json()
def trash(p):
    preview=client.get(f"/api/v1/project-recycle/{p['id']}/preview").json()
    r=client.post(f"/api/v1/project-recycle/{p['id']}/trash",json={'confirmed':True,'typed_name':p['name'],'basis':preview['basis']});assert r.status_code==200,r.text
def plan(p):
    r=client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id']});assert r.status_code==200,r.text;return r.json()
def commit(d,**patch):return client.post('/api/v1/project-recycle/purge',json={'project_ids':d['project_ids'],'all_items':d['all_items'],'confirmed':True,'typed_confirmation':d['confirmation'],'basis':d['basis'],**patch})
def release(p):
    pid=p['id'];assert client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={'episode_no':1,'title':'第一集','plot':'合成剧情','script':'合成对白'}).status_code==200
    r=client.post(f'/api/v1/projects/{pid}/files/publish',json={'version':'1.0.0'});assert r.status_code==200,r.text;return r.json()

def test_project_core_and_version_purge_has_verified_restorable_backup(setup):
    p=project();other=project();version=release(p);original=(files.RELEASE_ROOT/(version['id']+'.zip')).read_bytes()
    trash(p);d=plan(p);assert not d['blocking'],d
    assert commit(d,typed_confirmation='wrong').status_code==400
    r=commit(d);assert r.status_code==200,r.text
    result=r.json();backup=purge.BACKUP_ROOT/result['backup_name']
    assert hashlib.sha256(backup.read_bytes()).hexdigest()==result['backup_sha256']
    assert not (files.RELEASE_ROOT/(version['id']+'.zip')).exists()
    assert client.get('/api/v1/projects/'+p['id']).status_code==404
    assert client.post(f"/api/v1/project-recycle/{p['id']}/restore",json={'confirmed':True}).status_code==404
    assert client.get('/api/v1/projects/'+other['id']).status_code==200
    with zipfile.ZipFile(backup) as z:
        assert z.read('versions/'+version['id']+'.zip')==original
        database=setup/'restored.db';database.write_bytes(z.read('database.db'))
        with sqlite3.connect(database) as con:
            assert con.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            assert con.execute('SELECT script FROM project_file_episodes WHERE project_id=?',(p['id'],)).fetchone()[0]=='合成对白'
            assert con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(p['id'],)).fetchone()
        manifest=json.loads(z.read('manifest.json'))
        for f in manifest['files']:assert hashlib.sha256(z.read(f['path'])).hexdigest()==f['sha256']

def test_trial_production_rows_are_project_output_and_do_not_block(setup):
    # 回归：试生产记录（尤其是 synthetic 替身）曾把「永久删除」整个拦死——拦截文案只写表名，
    # 界面上的确认按钮因此永远是灰的，用户只看到「删除不能用」。它们属于项目产出，不该拦。
    p=project()
    with connect() as con:con.execute("INSERT INTO trial_productions(id,title,project_id,template_id,source_mode,status,phase,progress,width,height,fps,spec,shots,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ('trial-'+uuid.uuid4().hex,'合成试生产',p['id'],'lingshan_ep01:5','synthetic','draft','draft',0,512,896,24,'{}','[]','2026-11-30T00:00:00Z','2026-11-30T00:00:00Z'))
    trash(p);d=plan(p);assert not d['blocking'],d
    assert [c for c in d['counts'] if c['table']=='trial_productions'][0]['count']==1
    r=commit(d);assert r.status_code==200,r.text
    assert client.get('/api/v1/projects/'+p['id']).status_code==404
    # 预览说会删就得真删：留下的行会让试生产列表里挂一条项目已不存在的记录。
    with connect() as con:assert con.execute('SELECT COUNT(*) FROM trial_productions WHERE project_id=?',(p['id'],)).fetchone()[0]==0

def test_shared_asset_reference_blocks_without_mutation(setup):
    p=project();other=project()
    a=client.post('/api/v1/visual-assets',json={'scope':'project','project_id':p['id'],'asset_type':'character','name':'共享保护测试'}).json()['asset']
    with connect() as con:con.execute('INSERT INTO visual_asset_refs VALUES(?,?,?)',(other['id'],a['id'],'test'))
    trash(p);d=plan(p);assert any('引用' in x for x in d['blocking'])
    assert commit(d).status_code==409
    with connect() as con:assert con.execute('SELECT 1 FROM visual_assets WHERE id=?',(a['id'],)).fetchone()

def test_stale_preview_or_backup_failure_does_not_purge(setup,monkeypatch):
    p=project();trash(p);d=plan(p)
    with connect() as con:con.execute("UPDATE projects SET description='changed' WHERE id=?",(p['id'],))
    assert commit(d).status_code==409
    def fail(*args):raise OSError('simulated disk error')
    monkeypatch.setattr(purge,'make_backup',fail)
    assert commit(plan(p)).status_code==503
    with connect() as con:assert con.execute('SELECT 1 FROM projects WHERE id=?',(p['id'],)).fetchone()

def test_file_move_failure_rolls_back_project_and_version(setup,monkeypatch):
    p=project();version=release(p);trash(p);d=plan(p)
    def fail(*args):raise PermissionError('locked file')
    monkeypatch.setattr(purge.os,'replace',fail)
    assert commit(d).status_code==503
    assert (files.RELEASE_ROOT/(version['id']+'.zip')).is_file()
    with connect() as con:assert con.execute('SELECT 1 FROM project_file_episodes WHERE project_id=?',(p['id'],)).fetchone()

def test_unknown_project_reference_fails_closed(setup):
    p=project();trash(p)
    with connect() as con:
        con.execute('CREATE TABLE IF NOT EXISTS future_reference(project_id TEXT,note TEXT)')
        con.execute('INSERT INTO future_reference VALUES(?,?)',(p['id'],'do not orphan'))
    d=plan(p);assert any('future_reference' in x for x in d['blocking'])
    assert commit(d).status_code==409
    with connect() as con:con.execute('DELETE FROM future_reference WHERE project_id=?',(p['id'],))

def test_only_recycled_projects_can_be_purged(setup):
    p=project()
    assert client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id']}).status_code==409

def test_clear_all_rechecks_exact_recycle_set(setup):
    # Keep earlier synthetic trash in the shared test DB out of this batch; no business records are deleted here.
    with connect() as con:con.execute('DELETE FROM project_recycle_bin')
    a=project();b=project();trash(a);trash(b)
    d=client.get('/api/v1/project-recycle/purge-preview').json();assert len(d['projects'])==2 and not d['blocking']
    c=project();trash(c);assert commit(d).status_code==409
    d=client.get('/api/v1/project-recycle/purge-preview').json()
    r=commit(d);assert r.status_code==200,r.text
    assert client.get('/api/v1/project-recycle').json()['items']==[]


def test_global_asset_is_preserved_when_project_reference_is_removed(setup):
    p=project()
    a=client.post('/api/v1/visual-assets',json={'scope':'global','asset_type':'character','name':'全局保留合成资产'}).json()['asset']
    with connect() as con:con.execute('INSERT INTO visual_asset_refs VALUES(?,?,?)',(p['id'],a['id'],'test'))
    trash(p);d=plan(p);assert not d['blocking']
    assert commit(d).status_code==200
    with connect() as con:assert con.execute('SELECT 1 FROM visual_assets WHERE id=?',(a['id'],)).fetchone()


def test_second_move_failure_restores_first_version(setup,monkeypatch):
    p=project();release(p)
    r=client.post(f"/api/v1/projects/{p['id']}/files/publish",json={'version':'1.1.0'});assert r.status_code==200,r.text
    originals={path.name:path.read_bytes() for path in files.RELEASE_ROOT.glob('*.zip')}
    trash(p);d=plan(p);replace=purge.os.replace;calls=0
    def fail_second(source,target):
        nonlocal calls
        calls+=1
        if calls==2:raise PermissionError('second file locked')
        return replace(source,target)
    monkeypatch.setattr(purge.os,'replace',fail_second)
    assert commit(d).status_code==503
    assert {path.name:path.read_bytes() for path in files.RELEASE_ROOT.glob('*.zip')}==originals
    with connect() as con:assert con.execute('SELECT 1 FROM projects WHERE id=?',(p['id'],)).fetchone()


def test_invalid_version_path_blocks_cleanup(setup):
    p=project();v=release(p);trash(p)
    with connect() as con:con.execute('UPDATE project_file_releases SET id=? WHERE id=?',('../outside-'+uuid.uuid4().hex,v['id']))
    d=plan(p);assert any('标识无效' in b for b in d['blocking'])
    assert commit(d).status_code==409
