import json,sqlite3,uuid,zipfile
import pytest
from test_agent_platform import setup,client,project
from test_video_review import prepared as video_prepared
from app import project_purge as purge,project_recycle as recycle,project_files as files,backup_center as backup,project_restore_drill as drill
from app.main import connect

@pytest.fixture
def prepared(video_prepared,monkeypatch,tmp_path):
    p,run,mid,path,shot=video_prepared
    monkeypatch.setattr(purge,'BACKUP_ROOT',tmp_path/'purges');monkeypatch.setattr(recycle,'BACKUP_ROOT',tmp_path/'recycle');monkeypatch.setattr(files,'RELEASE_ROOT',tmp_path/'versions')
    monkeypatch.setattr(backup,'DATA_ROOT',tmp_path/'managed')
    file=backup.DATA_ROOT/'continuity_reviews'/'synthetic'/'manifest.json';file.parent.mkdir(parents=True);file.write_text('{"synthetic":true}',encoding='utf-8')
    url=f"/api/v1/projects/{p['id']}/continuity-reviews"
    r=client.post(url,json={'request_key':uuid.uuid4().hex,'sides':[{'episode_no':1,'media_id':mid,'start_sec':0,'end_sec':1},{'episode_no':1,'media_id':mid,'start_sec':1,'end_sec':2}],'relation':'adjacent_shots','expected':'合成检查','confirmed':True});assert r.status_code==201,r.text
    job=r.json()
    with connect() as con:
        con.execute("UPDATE tasks SET status='cancelled' WHERE id=?",(job['task_id'],));con.execute("UPDATE continuity_review_jobs SET status='failed' WHERE id=?",(job['id'],))
    d=client.get(f"/api/v1/project-recycle/{p['id']}/preview").json()
    r=client.post(f"/api/v1/project-recycle/{p['id']}/trash",json={'confirmed':True,'typed_name':p['name'],'basis':d['basis']});assert r.status_code==200,r.text
    return p,job,file
def plan(p,include=True):
    r=client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id'],'include_agent_history':include});assert r.status_code==200,r.text;return r.json()
def commit(d):return client.post('/api/v1/project-recycle/purge',json={'project_ids':d['project_ids'],'all_items':False,'include_agent_history':d['include_agent_history'],'confirmed':True,'typed_confirmation':d['confirmation'],'basis':d['basis']})

def test_explicit_history_cleanup_verified_isolated_restore_and_preserved_files(prepared):
    p,j,file=prepared;other=project();blocked=plan(p,False);assert blocked['blocking'] and blocked['agent_history_count']>1
    assert commit(blocked).status_code==409
    d=plan(p);assert not d['blocking'],d['blocking'];r=commit(d);assert r.status_code==200,r.text
    assert file.is_file() and client.get('/api/v1/projects/'+other['id']).status_code==200
    with connect() as con:
        assert not con.execute('SELECT 1 FROM continuity_review_jobs WHERE id=?',(j['id'],)).fetchone()
        assert not con.execute('SELECT 1 FROM tasks WHERE id=?',(j['task_id'],)).fetchone()
    operation=r.json()['backup_name'].split('\\')[0].split('/')[0]
    endpoint='/api/v1/project-recycle/purge-backups/'+operation+'/restore-drill'
    assert client.post(endpoint,json={}).status_code==400
    first=client.post(endpoint,json={'confirmed':True});assert first.status_code==200,first.text
    data=first.json();assert not data['live_data_replaced'] and not data['tasks_started']
    from pathlib import Path
    target=Path(data['directory']);assert (target/'continuity_reviews/synthetic/manifest.json').read_bytes()==file.read_bytes()
    with sqlite3.connect(target/'database/80era.db') as con:assert con.execute('SELECT 1 FROM continuity_review_jobs WHERE id=?',(j['id'],)).fetchone()
    assert client.get('/api/v1/projects/'+p['id']).status_code==404
    second=client.post(endpoint,json={'confirmed':True});assert second.status_code==200 and second.json()['directory']!=data['directory']

def test_unknown_execution_and_foreign_history_reference_block(prepared):
    p,j,_=prepared
    with connect() as con:con.execute("UPDATE continuity_review_jobs SET status='needs_attention' WHERE id=?",(j['id'],))
    assert any('未知' in s for s in plan(p)['blocking'])
    with connect() as con:
        con.execute("UPDATE continuity_review_jobs SET status='failed' WHERE id=?",(j['id'],))
        con.execute('CREATE TABLE IF NOT EXISTS future_history_link(run_id TEXT,note TEXT)')
        con.execute('INSERT INTO future_history_link VALUES(?,?)',(j['id'],'protected'))
    assert any('未分类' in s for s in plan(p)['blocking'])
    with connect() as con:con.execute('DELETE FROM future_history_link WHERE run_id=?',(j['id'],))

def test_managed_file_change_stales_preview_and_backup_tamper_blocks_drill(prepared):
    p,j,file=prepared;d=plan(p);file.write_text('changed',encoding='utf-8');assert commit(d).status_code==409
    r=commit(plan(p));assert r.status_code==200,r.text
    bundle=purge.BACKUP_ROOT/r.json()['backup_name'];bundle.write_bytes(b'changed')
    operation=bundle.parent.name
    r=client.post('/api/v1/project-recycle/purge-backups/'+operation+'/restore-drill',json={'confirmed':True});assert r.status_code==409
    assert not (purge.BACKUP_ROOT/'_restore_drills').exists()

def test_backup_nested_manifest_scope_and_old_scope_preservation(tmp_path,monkeypatch):
    monkeypatch.setattr(backup,'DATA_ROOT',tmp_path/'data');monkeypatch.setattr(backup,'DB_PATH',backup.DATA_ROOT/'database/80era.db');monkeypatch.setattr(backup,'BACKUP_ROOT',backup.DATA_ROOT/'backups');monkeypatch.setattr(backup,'QUARANTINE_ROOT',backup.BACKUP_ROOT/'_quarantine')
    backup.DB_PATH.parent.mkdir(parents=True)
    with sqlite3.connect(backup.DB_PATH) as con:con.execute('CREATE TABLE synthetic(v TEXT)');con.execute("INSERT INTO synthetic VALUES('before')")
    con.close()
    sentinel=backup.DATA_ROOT/'continuity_reviews/job/manifest.json';sentinel.parent.mkdir(parents=True);sentinel.write_text('preserve',encoding='utf-8')
    for name in ('models/private.gguf','project_purge_backups/private.zip'):
        path=backup.DATA_ROOT/name;path.parent.mkdir(parents=True);path.write_text('excluded',encoding='utf-8')
    b=backup.create_backup();manifest=backup._load_manifest(b['id']);names={i['path'] for i in manifest['files']}
    assert 'continuity_reviews/job/manifest.json' in names and not any(n.startswith(('models/','project_purge_backups/')) for n in names)
    assert backup.verify_backup(b['id'])['ok']
    # Simulate a legacy backup: it did not cover continuity evidence, which must remain untouched.
    manifest['files']=[i for i in manifest['files'] if i['path']==backup.DB_REL];manifest['scope']=['media_uploads',backup.DB_REL]
    (backup.BACKUP_ROOT/b['id']/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    result=backup.restore_backup(b['id'],True);assert sentinel.read_text(encoding='utf-8')=='preserve'
    assert 'continuity_reviews' in result['preserved_uncovered_scopes']
    for rel in ('media_uploads/../secrets','media_uploads/file:stream','../database/80era.db'):
        with pytest.raises(RuntimeError):backup._assert_allowed_rel(rel)

def test_unclassified_production_history_stays_protected(prepared):
    p,_,_=prepared
    with connect() as con:
        con.execute('CREATE TABLE IF NOT EXISTS future_production_history(project_id TEXT,details TEXT)')
        con.execute('INSERT INTO future_production_history VALUES(?,?)',(p['id'],'keep unknown production format'))
    d=plan(p);assert any('future_production_history' in x for x in d['blocking'])
    assert commit(d).status_code==409

def test_crafted_archive_path_is_rejected_before_creating_drill_directory(prepared):
    p,_,_=prepared;r=commit(plan(p));assert r.status_code==200,r.text
    bundle=purge.BACKUP_ROOT/r.json()['backup_name']
    with zipfile.ZipFile(bundle) as z:content={n:z.read(n) for n in z.namelist()}
    manifest=json.loads(content['manifest.json']);raw=b'escape';import hashlib
    bad={'path':'application/media_uploads/../../outside','sha256':hashlib.sha256(raw).hexdigest()};manifest['files'].append(bad)
    with zipfile.ZipFile(bundle,'w') as z:
        for name,value in content.items():
            if name!='manifest.json':z.writestr(name,value)
        z.writestr(bad['path'],raw);z.writestr('manifest.json',json.dumps(manifest))
    journal=bundle.parent/'journal.json';data=json.loads(journal.read_text(encoding='utf-8'));data['backup_sha256']=purge.sha(bundle);journal.write_text(json.dumps(data),encoding='utf-8')
    r=client.post('/api/v1/project-recycle/purge-backups/'+bundle.parent.name+'/restore-drill',json={'confirmed':True});assert r.status_code==409
    assert not (purge.BACKUP_ROOT/'_restore_drills').exists()

def test_backup_busy_and_mid_copy_change_do_not_publish_a_valid_backup(tmp_path,monkeypatch):
    from fastapi import HTTPException
    from app import compute_serial
    monkeypatch.setattr(backup,'DATA_ROOT',tmp_path/'data');monkeypatch.setattr(backup,'DB_PATH',backup.DATA_ROOT/'database/80era.db');monkeypatch.setattr(backup,'BACKUP_ROOT',backup.DATA_ROOT/'backups')
    monkeypatch.setattr(compute_serial,'status',lambda:{'busy':True,'requires_review':False,'video_checks_active':0})
    with pytest.raises(HTTPException) as exc:backup.create_backup()
    assert exc.value.status_code==409 and not backup.BACKUP_ROOT.exists()
    monkeypatch.setattr(compute_serial,'status',lambda:{'busy':False,'requires_review':False,'video_checks_active':0})
    backup.DB_PATH.parent.mkdir(parents=True)
    con=sqlite3.connect(backup.DB_PATH);con.execute('CREATE TABLE synthetic(v TEXT)');con.close()
    file=backup.DATA_ROOT/'workflows/fixture.txt';file.parent.mkdir();file.write_text('before',encoding='utf-8')
    original_copy=backup.shutil.copy2
    def changed(src,dst,*a,**kw):
        result=original_copy(src,dst,*a,**kw)
        if str(src)==str(file):file.write_text('user changed while copying',encoding='utf-8')
        return result
    monkeypatch.setattr(backup.shutil,'copy2',changed)
    with pytest.raises(HTTPException):backup.create_backup()
    assert file.read_text(encoding='utf-8')=='user changed while copying'
    assert not list(backup.BACKUP_ROOT.glob('*/manifest.json'))
