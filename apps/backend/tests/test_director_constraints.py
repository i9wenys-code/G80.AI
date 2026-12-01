import uuid,json
import pytest
from fastapi.testclient import TestClient
from app.main import app,connect
from app import director as dr,quick_test as qt,storyboards as sb
client=TestClient(app,base_url='http://127.0.0.1:8000')
@pytest.fixture
def project():
    pid=client.post('/api/v1/projects',json={'name':'导演约束合成-'+uuid.uuid4().hex}).json()['id']
    client.put(f'/api/v1/projects/{pid}/files/episodes/1',json={'episode_no':1,'title':'第一集','script':'合成对白。'})
    return pid
def body():return {'payload':{k:'原要求' for k in dr.BRIEF},'confirmed':True,'revision':0}
def test_review_blocks_blind_overwrite_and_stale_preview(project):
    url=f'/api/v1/projects/{project}/director/0';initial=body()
    assert client.put(url,json=initial).status_code==200
    changed={**initial,'revision':1,'payload':{**initial['payload'],'boundaries':'拟改变人物动机，须先确认'}}
    assert client.put(url,json=changed).status_code==409
    review=client.post(url+'/preview',json=changed).json()
    assert review['requires_review'] and review['changes'][0]['before']=='原要求'
    with connect() as con:assert con.execute('SELECT revision FROM director_plans WHERE project_id=?',(project,)).fetchone()[0]==1
    tampered={**changed,'payload':{**changed['payload'],'theme':'预览后再次改动'},'reviewed_basis':review['reviewed_basis']}
    assert client.put(url,json=tampered).status_code==409
    accepted=client.put(url,json={**changed,'reviewed_basis':review['reviewed_basis']})
    assert accepted.status_code==200
    with connect() as con:
        history=con.execute('SELECT * FROM director_plan_changes WHERE project_id=? ORDER BY created_at DESC',(project,)).fetchone()
        assert json.loads(history['before_payload'])['boundaries']=='原要求'
        assert '拟改变' in json.loads(history['after_payload'])['boundaries']
        assert con.execute('SELECT script FROM project_file_episodes WHERE project_id=?',(project,)).fetchone()[0]=='合成对白。'

def board(pid,n=3):
    r=client.post('/api/v1/storyboards',json={'project_id':pid,'payload':{'episodes':[{'title':'第一集','shots':[{'id':f'sh-{i}','description':'奔跑追逐' if i==1 else '人物对话','dialogue':'你好' if i!=1 else '', 'prompt':'合成提示词','shot_size':'特写' if i==1 else '中景'} for i in range(1,n+1)]}]}})
    assert r.status_code==200,r.text
    return r.json()['board']

def test_representative_explicit_one_shot_preserves_source_code_and_does_not_run(project):
    record=board(project);payload={'project_id':project,'board_id':record['id'],'sample_mode':'representative','source_mode':'synthetic','video_policy':'ken_burns'}
    url='/api/v1/trial-productions/from-storyboard'
    assert client.post(url,json=payload).status_code==400
    assert client.post(url,json={**payload,'shot_ids':['sh-2','sh-2']}).status_code==400
    assert client.post(url,json={**payload,'shot_ids':['missing']}).status_code==400
    r=client.post(url,json={**payload,'shot_ids':['sh-2']})
    assert r.status_code==201,r.text
    trial=r.json();assert trial['status']=='draft' and len(trial['shots'])==1
    assert trial['spec']['sample_mode']=='representative'
    assert trial['shots'][0]['shot_uid']=='sh-2' and trial['shots'][0]['shot_code']=='E1-S002'
    assert client.post(url,json={**payload,'shot_ids':['sh-2'],'video_policy':'i2v'}).status_code==400
    assert client.post(url,json={**payload,'sample_mode':'standard','shot_ids':['sh-2']}).status_code==400

def test_guidance_uses_real_probe_without_claiming_dynamic_generation(project,monkeypatch):
    record=board(project)
    monkeypatch.setattr(qt,'capabilities',lambda:{'comfyui':{'reachable':False},'tts':{'available':False},'ffmpeg':{'available':True}})
    result=client.get(f'/api/v1/projects/{project}/director/guidance/{record["id"]}/0')
    assert result.status_code==200,result.text
    data=result.json();assert data['dynamic_generation_verified'] is False
    assert data['capabilities']['comfyui']['reachable'] is False
    assert data['suggested_shot_ids'][0]=='sh-1'
    assert '稳定构图' in data['shots'][1]['approach']
    other=client.post('/api/v1/projects',json={'name':'其他-'+uuid.uuid4().hex}).json()['id']
    assert client.get(f'/api/v1/projects/{other}/director/guidance/{record["id"]}/0').status_code==404

def test_formal_storyboard_allows_one_shot(project,monkeypatch):
    assert '1 到 {max_shots}' in sb.USER_TEMPLATE
    monkeypatch.setattr(sb,'_resolve_providers',lambda mode:[{'provider_id':'custom','loopback':True,'base_url':'http://127.0.0.1:1234/v1','model':'test'}])
    monkeypatch.setattr(sb,'_secret',lambda p:None)
    calls=[]
    def model(*args,**kwargs):
        calls.append(args[3]);return {'choices':[{'message':{'content':json.dumps({'shots':[{'description':'一镜成立','prompt':'合成'}]})}}]}
    monkeypatch.setattr(sb,'_chat_completion',model)
    r=client.post('/api/v1/storyboards/generate',json={'project_id':project,'script_text':'合成对白。','max_shots':1})
    assert r.status_code==200 and len(r.json()['shots'])==1
    assert '上限不是目标' in calls[0][1]['content']
