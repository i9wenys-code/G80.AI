import copy,json,uuid,zipfile
import pytest
from test_project_purge import setup,client,project,trash,commit
from app import project_purge as purge,full_episode
from app.main import connect

def job(p,status='failed',**spec):
    full_episode.JOBS_ROOT.mkdir(parents=True,exist_ok=True)
    jid='full-20261127T000000Z-'+uuid.uuid4().hex[:6]
    data={'job_id':jid,'title':'合成整集任务','status':status,'spec':{'project_id':p['id'],**spec},'steps':[]}
    path=full_episode.JOBS_ROOT/(jid+'.json');path.write_text(json.dumps(data),encoding='utf-8')
    full_episode._JOBS[jid]=copy.deepcopy(data)
    return path,data

def preview(p,include=True):
    r=client.get('/api/v1/project-recycle/purge-preview',params={'project_id':p['id'],'include_episode_jobs':include})
    assert r.status_code==200,r.text
    return r.json()

def clean(d):return commit(d,include_episode_jobs=d['include_episode_jobs'])

def test_explicit_jobs_preview_backup_removal_and_media_preservation(setup):
    p=project();trash(p);path,data=job(p)
    media=setup/'generated.mp4';media.write_bytes(b'keep generated media')
    d=preview(p,False);assert d['blocking'] and len(d['episode_jobs'])==1
    assert clean(d).status_code==409 and path.exists()
    d=preview(p);assert not d['blocking'],d
    # The explicit choice is bound to the preview; changing scope invalidates the request.
    assert commit(d).status_code==409
    r=clean(d);assert r.status_code==200,r.text
    assert not path.exists() and data['job_id'] not in full_episode._JOBS
    assert media.read_bytes()==b'keep generated media'
    assert client.get('/api/v1/full-episode/jobs/'+data['job_id']).status_code==404
    with zipfile.ZipFile(purge.BACKUP_ROOT/r.json()['backup_name']) as z:
        assert json.loads(z.read('full_episode/jobs/'+path.name))==data

@pytest.mark.parametrize('status',['queued','running','cancelling','unknown'])
def test_nonterminal_jobs_are_never_removed(setup,status):
    p=project();trash(p);path,data=job(p,status)
    d=preview(p);assert d['blocking'];assert clean(d).status_code==409;assert path.exists()

def test_unique_legacy_name_is_supported_but_duplicate_names_block(setup):
    p=project();trash(p);path,data=job(p,project_id=None,project_name=p['name'])
    assert not preview(p)['blocking']
    with connect() as con:con.execute('UPDATE projects SET name=? WHERE id=?',(p['name'],project()['id']))
    d=preview(p);assert any('归属不唯一' in x for x in d['blocking']);assert clean(d).status_code==409

def test_other_project_id_wins_over_matching_name(setup):
    p=project();other=project();trash(p);path,data=job(other,project_name=p['name'])
    d=preview(p);assert not d['episode_jobs'] and not d['blocking']
    assert clean(d).status_code==200;assert path.exists()

def test_active_thread_or_unknown_reference_prevents_cleanup(setup,monkeypatch):
    p=project();trash(p);path,data=job(p)
    monkeypatch.setattr(full_episode,'_ACTIVE',{data['job_id']})
    assert preview(p)['blocking']
    monkeypatch.setattr(full_episode,'_ACTIVE',set())
    with connect() as con:
        con.execute('CREATE TABLE IF NOT EXISTS future_job_refs(job_id TEXT)')
        con.execute('INSERT INTO future_job_refs VALUES(?)',(data['job_id'],))
    d=preview(p);assert any('future_job_refs' in b for b in d['blocking'])
    assert clean(d).status_code==409 and path.exists()

def test_changed_job_or_backup_failure_keeps_records(setup,monkeypatch):
    p=project();trash(p);path,data=job(p);d=preview(p)
    data['title']='changed';path.write_text(json.dumps(data),encoding='utf-8');full_episode._JOBS[data['job_id']]=copy.deepcopy(data)
    assert clean(d).status_code==409
    def fail(*args):raise OSError('backup disk full')
    monkeypatch.setattr(purge,'make_backup',fail)
    assert clean(preview(p)).status_code==503 and path.exists()

def test_job_file_move_failure_restores_core_and_memory(setup,monkeypatch):
    p=project();trash(p);path,data=job(p);d=preview(p)
    def fail(*args):raise PermissionError('file in use')
    monkeypatch.setattr(purge.os,'replace',fail)
    assert clean(d).status_code==503 and path.exists()
    assert data['job_id'] in full_episode._JOBS
    with connect() as con:assert con.execute('SELECT 1 FROM projects WHERE id=?',(p['id'],)).fetchone()

def test_invalid_job_filename_is_blocked(setup):
    p=project();trash(p);path,data=job(p);path.rename(path.with_name('outside.json'))
    d=preview(p);assert any('编号不匹配' in b for b in d['blocking'])
    assert clean(d).status_code==409
