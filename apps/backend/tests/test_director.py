import io,json,uuid,zipfile
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect
from app import director as dr,project_files as pf,storyboards as sb
client=TestClient(app,base_url='http://127.0.0.1:8000')

@pytest.fixture
def project(tmp_path,monkeypatch):
    monkeypatch.setattr(pf,'RELEASE_ROOT',tmp_path/'releases')
    pid=client.post('/api/v1/projects',json={'name':'导演测试-'+uuid.uuid4().hex}).json()['id']
    script='甲：请看信封。乙停下动作，避开视线。'
    assert client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={'episode_no':1,'title':'第一集','plot':'发现信封','script':script}).status_code==200
    return pid,script

def base(pid):return f'/api/v1/projects/{pid}/director'
def save(pid,n,revision=0,confirmed=True,**changes):
    body={'revision':revision,'confirmed':confirmed,'payload':{**{k:'测试要求：'+label for k,label in (dr.CARD if n else dr.BRIEF).items()},**changes}}
    preview=client.post(base(pid)+f'/{n}/preview',json=body)
    if preview.status_code!=200:return preview
    return client.put(base(pid)+f'/{n}',json={**body,'reviewed_basis':preview.json()['reviewed_basis']})
def ready(pid):
    assert save(pid,0).status_code==200
    assert save(pid,1).status_code==200

def test_manual_confirmation_required_and_project_isolation(project):
    pid,script=project
    assert save(pid,1).status_code==409
    assert save(pid,0,theme='').status_code==400
    assert save(pid,0,confirmed=False,theme='').status_code==200
    assert save(pid,0,revision=0).status_code==409
    assert save(pid,0,revision=1).status_code==200
    assert save(pid,1).json()['effective_confirmed'] is True
    other=client.post('/api/v1/projects',json={'name':'空白-'+uuid.uuid4().hex}).json()['id']
    assert client.get(base(other)).json()['plans']==[]
    assert save(other,1).status_code==404
    assert client.get(base('missing')).status_code==404
    assert client.delete('/api/v1/projects/'+pid).status_code==409

def test_changed_script_or_brief_invalidates_card(project):
    pid,script=project;ready(pid)
    assert dr.generation_context(pid,1,script)
    assert save(pid,0,revision=1,style='新的风格').status_code==200
    assert client.get(base(pid)).json()['plans'][1]['stale'] is True
    assert client.post('/api/v1/storyboards/generate',json={'project_id':pid,'director_episode_no':1,'script_text':script}).status_code==409
    assert save(pid,1,revision=1).status_code==200
    client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={'episode_no':1,'title':'第一集','script':script+'新对白。'})
    assert client.get(base(pid)).json()['plans'][1]['effective_confirmed'] is False

def test_stale_card_error_says_which_part_is_stale(project):
    """过期原因要能照着做：只丢一句「尚未确认或已过期」看不出该改哪一步。"""
    pid,script=project
    with pytest.raises(Exception) as e1:dr.generation_context(pid,1,script)
    assert '还没有本集导演卡' in str(e1.value.detail) or '还没有项目导演创作阐述' in str(e1.value.detail)
    assert save(pid,0,confirmed=False).status_code==200
    assert save(pid,1).status_code==409  # 阐述没确认就不让存卡
    assert save(pid,0,revision=1).status_code==200
    assert save(pid,1).status_code==200
    dr.generation_context(pid,1,script)
    # 剧本改了 → 指纹对不上，提示要重封卡
    client.put(f'/api/v1/projects/{pid}/files/episodes/1',
               json={'episode_no':1,'title':'第一集','script':script+'多一句。'})
    with pytest.raises(Exception) as e2:dr.generation_context(pid,1,script+'多一句。')
    assert '指纹对不上' in str(e2.value.detail) and '[4]' in str(e2.value.detail)
    # 先把剧本改动重封掉，只改阐述 → 明确说卡要跟着阐述重封，不甩剧本
    assert save(pid,1,revision=1).status_code==200
    dr.generation_context(pid,1,script+'多一句。')
    assert save(pid,0,revision=2,style='换风格').status_code==200
    with pytest.raises(Exception) as e3:dr.generation_context(pid,1,script+'多一句。')
    assert '创作阐述改过' in str(e3.value.detail)


def test_mismatched_input_rejected_before_model_call(project,monkeypatch):
    pid,script=project;ready(pid)
    def forbidden(*args,**kwargs):raise AssertionError('Must not call model')
    monkeypatch.setattr(sb,'_chat_completion',forbidden)
    assert client.post('/api/v1/storyboards/generate',json={'project_id':pid,'director_episode_no':1,'script_text':'其他集正文'}).status_code==409

def test_director_context_reaches_model_and_shot_fields_roundtrip(project,monkeypatch):
    pid,script=project;ready(pid);calls=[]
    monkeypatch.setattr(sb,'_secret',lambda p:'test')
    monkeypatch.setattr(sb,'_resolve_providers',lambda mode:[{'provider_id':'custom','loopback':False,'base_url':'https://example.invalid/v1','model':'test'}])
    shot={'description':'手指停在封口','prompt':'信封特写',**{k:'导演要求-'+label for k,label in dr.SHOT_FIELDS.items()}}
    def model(*args,**kwargs):
        calls.append(args[3]);return {'choices':[{'message':{'content':json.dumps({'episode':'第一集','shots':[shot]},ensure_ascii=False)}}]}
    monkeypatch.setattr(sb,'_chat_completion',model)
    request={'project_id':pid,'director_episode_no':1,'script_text':script,'execution_mode':'cloud'}
    assert client.post('/api/v1/storyboards/generate',json=request).json()['status']=='unauthorized'
    assert not calls
    result=client.post('/api/v1/storyboards/generate',json={**request,'cloud_upload_authorized':True})
    assert result.status_code==200,result.text
    assert result.json()['status']=='ok',result.text
    assert '单集导演卡' in calls[0][-1]['content']
    shots=result.json()['shots']
    record=client.post('/api/v1/storyboards',json={'project_id':pid,'payload':{'director_plan':result.json()['director_plan'],'episodes':[{'title':'第一集','shots':shots}]}}).json()['board']
    assert record['payload']['episodes'][0]['shots'][0]['purpose']==shot['purpose']
    assert record['payload']['director_plan']['card_revision']==1
    assert client.put('/api/v1/storyboards/'+record['id'],json={'payload':{'director_plan':{**result.json()['director_plan'],'project_id':'other'},'episodes':[{'title':'第一集','shots':shots}]}}).status_code==400

def test_director_exports_are_versioned_immutable_and_single_episode_includes_brief(project):
    pid,script=project;ready(pid)
    release=client.post(f'/api/v1/projects/{pid}/files/publish',json={'version':'1.0.0'}).json()
    old=client.get(release['download_url']).content
    with zipfile.ZipFile(io.BytesIO(old)) as z:
        assert any('导演创作阐述_v1.0.0.md' in n for n in z.namelist())
        assert any('第01集_导演卡_v1.0.0.md' in n for n in z.namelist())
    single=client.get(f"/api/v1/projects/{pid}/files/releases/{release['id']}/episodes/1/download")
    with zipfile.ZipFile(io.BytesIO(single.content)) as z:assert any('导演创作阐述' in n for n in z.namelist())
    save(pid,0,revision=1,theme='新的主题')
    assert client.get(release['download_url']).content==old
    assert any('导演方案' in x for x in client.get(f'/api/v1/projects/{pid}/lifecycle/check').json()['blocking'])

def test_locked_asset_reference_change_requires_reconfirmation(project):
    pid,script=project
    asset=client.post('/api/v1/visual-assets',json={'scope':'project','project_id':pid,'asset_type':'character','name':'测试角色','summary':'不可改变的设定'}).json()['asset']
    with connect() as con:con.execute("UPDATE visual_assets SET status='locked' WHERE id=?",(asset['id'],))
    body={'episode_no':1,'title':'第一集','script':script,'asset_refs':[{'asset_id':asset['id'],'version_no':1}]}
    assert client.put(f'/api/v1/projects/{pid}/files/episodes/1',json=body).status_code==200
    ready(pid)
    context,ref=dr.generation_context(pid,1,script)
    assert '不可改变的设定' in context
    assert client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={**body,'asset_refs':[]}).status_code==200
    assert client.get(base(pid)).json()['plans'][1]['stale'] is True
    with connect() as con:assert con.execute('SELECT summary FROM visual_assets WHERE id=?',(asset['id'],)).fetchone()[0]=='不可改变的设定'
