import io,json,uuid,zipfile,hashlib
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect
from app import project_files as pf
client=TestClient(app,base_url='http://127.0.0.1:8000')

if not hasattr(hashlib,'file_digest'):
    # 沙箱是 Python 3.10；发布版固定 3.13，file_digest 是 3.11 才有的。只给沙箱补等价实现。
    def _file_digest(stream,algo,_h=hashlib):
        h=_h.new(algo) if isinstance(algo,str) else algo
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
        return h
    hashlib.file_digest=_file_digest

@pytest.fixture
def project(tmp_path,monkeypatch):
    monkeypatch.setattr(pf,'RELEASE_ROOT',tmp_path/'releases')
    return client.post('/api/v1/projects',json={'name':'流程合成测试-'+uuid.uuid4().hex}).json()['id']
def base(pid):return f'/api/v1/projects/{pid}'
def flow(pid):return client.get(base(pid)+'/workflow').json()
def checkpoint(pid,key,status='doing',notes='继续事项',**patch):
    s=next(s for s in flow(pid)['stages'] if s['key']==key)
    return client.put(base(pid)+'/workflow/'+key,json={'status':status,'notes':notes,'revision':s['revision'],'basis':s['basis'],**patch})
def episode(pid,n,text):
    r=client.put(base(pid)+f'/files/episodes/{n}',json={'episode_no':n,'title':f'第{n}集','plot':'合成摘要','script':text})
    assert r.status_code==200,r.text
def publish(pid,**patch):
    r=client.post(base(pid)+'/files/publish',json={'version':'1.0.0',**patch})
    assert r.status_code==200,r.text
    return r.json()

def test_checkpoint_resume_conflict_and_content_race(project):
    pid=project
    d=flow(pid);assert len(d['stages'])==10 and d['current_stage']=='create'
    assert all(s['status']=='todo' for s in d['stages'])
    assert checkpoint(pid,'import',notes='从第二集继续').status_code==200
    assert flow(pid)['current_stage']=='import'
    assert next(s for s in flow(pid)['stages'] if s['key']=='import')['notes']=='从第二集继续'
    assert checkpoint(pid,'import',revision=0).status_code==409
    old=next(s for s in flow(pid)['stages'] if s['key']=='script')
    episode(pid,2,'甲：合成对白。')
    assert client.put(base(pid)+'/workflow/script',json={'status':'done','notes':'旧视图','revision':0,'basis':old['basis']}).status_code==409
    assert client.get(base('missing')+'/workflow').status_code==404
    assert client.put(base(pid)+'/workflow/unknown',json={'status':'doing','notes':'','revision':0,'basis':'0'*64}).status_code==400

def test_upstream_edit_marks_downstream_stale_without_deleting_work(project):
    pid=project;episode(pid,2,'甲：原对白。')
    for key in ('create','script','boards','production'):assert checkpoint(pid,key,status='done').status_code==200
    assert checkpoint(pid,'assets',notes='仅修改进度备注').status_code==200
    with connect() as con:assert con.execute('SELECT script FROM project_file_episodes WHERE project_id=?',(pid,)).fetchone()[0]=='甲：原对白。'
    assert not next(s for s in flow(pid)['stages'] if s['key']=='script')['stale']
    episode(pid,2,'甲：修改对白。')
    stages={s['key']:s for s in flow(pid)['stages']}
    assert not stages['create']['stale']
    assert stages['script']['stale'] and stages['boards']['stale'] and stages['production']['stale']
    assert stages['boards']['status']=='done'
    assert checkpoint(pid,'boards',status='done',notes='已复核修改').status_code==200
    assert not next(s for s in flow(pid)['stages'] if s['key']=='boards')['stale']

def test_scope_deletion_and_merge_protection(project):
    pid=project;checkpoint(pid,'create',notes='项目A备注')
    other=client.post('/api/v1/projects',json={'name':'空白-'+uuid.uuid4().hex}).json()['id']
    assert all(not s['notes'] for s in flow(other)['stages'])
    assert client.post('/api/v1/projects/merge',json={'source_ids':[pid],'target_id':other}).status_code==409
    assert client.delete(base(pid)).status_code==200
    with connect() as con:assert con.execute('SELECT COUNT(*) FROM project_workflow_checkpoints WHERE project_id=?',(pid,)).fetchone()[0]==0

def test_standard_layout_totals_optional_review_and_single_episode_scope(project):
    pid=project;episode(pid,2,'甲：第二集正文。');episode(pid,7,'乙：第七集正文。')
    checkpoint(pid,'import',status='done',notes='独立拆分已核对')
    release=publish(pid)
    data=client.get(release['download_url']).content
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        paths=[n.split('/',1)[1] for n in z.namelist()]
        for prefix in ('00_项目管理/','01_分集剧本/','02_角色资产/','03_场景资产/','04_道具资产/','05_分集分镜/','06_制作产物/','07_成片与交付/'):
            assert any(n.startswith(prefix) for n in paths)
        assert '01_分集剧本/第02集_独立剧本_v1.0.0.md' in paths
        assert '01_分集剧本/第07集_独立剧本_v1.0.0.md' in paths
        assert not any('合并审阅' in p for p in paths)
        manifest=json.loads(z.read(next(n for n in z.namelist() if n.endswith('/版本清单.json'))))
        assert manifest['production_media_included'] is False
        assert manifest['export_layout']=='standard' and manifest['episode_count']==2
        root=z.namelist()[0].split('/')[0]
        for item in manifest['files']:assert hashlib.sha256(z.read(root+'/'+item['path'])).hexdigest()==item['sha256']
    second=publish(pid,version='1.1.0',include_review=True)
    with zipfile.ZipFile(io.BytesIO(client.get(second['download_url']).content)) as z:
        body=z.read(next(n for n in z.namelist() if '合并审阅版_' in n)).decode()
        assert '第二集正文' in body and '第七集正文' in body
    single=client.get(base(pid)+f"/files/releases/{second['id']}/episodes/2/download")
    with zipfile.ZipFile(io.BytesIO(single.content)) as z:
        assert not any('第07集' in n or '合并审阅版' in n or '项目快照' in n for n in z.namelist())
        assert any('第02集_独立剧本' in n for n in z.namelist())
    assert client.get(release['download_url']).content==data

def test_legacy_layout_remains_downloadable_after_new_layout(project):
    pid=project;episode(pid,1,'甲：测试。')
    old=publish(pid,export_layout='legacy');original=client.get(old['download_url']).content
    with zipfile.ZipFile(io.BytesIO(original)) as z:assert any('/分集/第01集/第01集_剧本_' in n for n in z.namelist())
    publish(pid,version='1.1.0')
    single=client.get(base(pid)+f"/files/releases/{old['id']}/episodes/1/download")
    assert single.status_code==200
    with zipfile.ZipFile(io.BytesIO(single.content)) as z:assert any('第01集_剧本_' in n for n in z.namelist())
    assert client.get(old['download_url']).content==original

def test_current_stage_moves_to_next_todo_after_done(project):
    """C3：刚把阶段标成已完成，页面还停在原地，用户得自己找下一步。"""
    pid=project
    assert flow(pid)['next_stage']=='create'
    checkpoint(pid,'create',status='done')
    d=flow(pid)
    assert d['stages'][0]['status']=='done'
    assert d['current_stage']=='import', '做完一阶段后焦点应推到下一个待办'
    assert d['next_stage']=='import'
    # 进行中的阶段不能被"已完成"的上游顶掉：用户正在干活，别把页面跳走。
    checkpoint(pid,'import',status='doing')
    assert flow(pid)['current_stage']=='import'

def test_all_done_keeps_last_stage_current(project):
    pid=project
    for key in ('create','import','script','extract','assets','boards','trial','production','edit','release'):
        assert checkpoint(pid,key,status='done').status_code==200
    d=flow(pid)
    assert all(s['status']=='done' for s in d['stages'])
    assert d['next_stage'] is None
    assert d['current_stage']=='release', '全部完成后停在最后一阶段，不要越界'
