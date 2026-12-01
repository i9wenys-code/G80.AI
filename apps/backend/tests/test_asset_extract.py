"""第 04 步：剧本资产信息提取。只读候选 + 显式建立资产。"""
import os
import tempfile
import uuid

import pytest

# 必须在 import app.main 之前设置：DATA_ROOT 是导入时定死的，本模块按文件名排最前，
# 不设就会把测试数据写进默认数据目录，后面的模块再设环境变量也已经晚了。
if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-asset-extract-test-")

from fastapi.testclient import TestClient

from app.main import app, connect

client = TestClient(app, base_url='http://127.0.0.1:8000')

SCRIPT = """本集目标：三秒内建立重逢冲突。
主要场景：广告公司会议室、公司走廊。

1-1 日 内 公司会议室

（特写）会议室门牌，年度品牌项目启动会。

林知夏：不好意思，路上临时改了方案，我来晚了。

顾言川抬头，林知夏下意识想移开目光。

林知夏：（怔住，几乎听不见）……顾言川？

顾言川：林知夏。

许念坐在顾言川斜对面，指尖微微收紧。

1-3 日 内 公司走廊

顾言川从文件夹里抽出一张旧照片。

顾言川：那这张照片，也只是同事之间的纪念？

林知夏打开投屏，手指却无意识地捏紧翻页笔。
"""


@pytest.fixture
def project():
    return client.post('/api/v1/projects', json={'name': '提取测试-' + uuid.uuid4().hex}).json()['id']


def base(pid):
    return f'/api/v1/projects/{pid}'


def write_episode(pid, n=1, text=SCRIPT):
    r = client.put(base(pid) + f'/files/episodes/{n}', json={'episode_no': n, 'title': f'第{n}集', 'plot': '', 'script': text})
    assert r.status_code == 200, r.text


def candidates(pid):
    r = client.get(base(pid) + '/asset-candidates')
    assert r.status_code == 200, r.text
    return r.json()


def by_name(data, kind=None):
    return {i['name']: i for i in data['items'] if kind is None or i['kind'] == kind}


def make_asset(pid, name, asset_type='character'):
    r = client.post('/api/v1/visual-assets', json={'name': name, 'asset_type': asset_type, 'scope': 'project', 'project_id': pid})
    assert r.status_code == 200, r.text
    return r.json()['asset']['id']


def test_extracts_characters_scenes_and_props_with_evidence(project):
    write_episode(project)
    data = candidates(project)
    names = by_name(data)

    assert {'林知夏', '顾言川'} <= set(names), '开口说话的角色要进候选'
    assert names['林知夏']['kind'] == 'character' and names['林知夏']['mentions'] >= 3
    assert names['林知夏']['importance'] == '主角'
    assert '林知夏：' in names['林知夏']['evidence'], '证据要指回正文原句'
    # 剧本标签不是人物：场次头、目标、主要场景这些都不能变成角色。
    for label in ('本集目标', '主要场景', '注'):
        assert label not in {n for n, i in names.items() if i['kind'] == 'character'}

    scenes = by_name(data, 'scene')
    assert {'公司会议室', '公司走廊'} <= set(scenes)
    assert scenes['公司会议室']['detail'].startswith('日 内')

    props = by_name(data, 'prop')
    assert {'旧照片', '翻页笔'} <= set(props)
    assert props['旧照片']['episodes'] == [1]
    # 长词优先：「旧照片」那一次不能被「照片」重复数，剩下的「这张照片」才计入。
    assert props['旧照片']['mentions'] == 1 and props['照片']['mentions'] == 1

    assert data['counts']['total'] == len(data['items'])
    assert data['analysis'] is None


def test_first_appearance_sets_mentions_and_counts_every_episode(project):
    write_episode(project, 1, SCRIPT)
    write_episode(project, 2, '顾言川：第二集开场。\n\n1-1 夜 外 公司楼下\n顾言川拿着手机。')
    data = candidates(project)
    gu = by_name(data)['顾言川']
    assert gu['episodes'] == [1, 2]
    assert gu['mentions'] >= 4
    assert '公司楼下' in by_name(data, 'scene')


def test_repeated_scene_head_does_not_repeat_the_time_label(project):
    """同一场景出现两次（都是「日 内」）时详情只写一次；换了「夜 外」才追加。"""
    write_episode(project, 1, '1-1 日 内 公司会议室\n林知夏：早。\n\n1-4 日 内 公司会议室\n林知夏：还是这里。')
    write_episode(project, 2, '1-1 夜 外 公司会议室\n林知夏：下班了。')
    room = by_name(candidates(project), 'scene')['公司会议室']
    assert room['mentions'] == 3
    assert room['detail'] == '日 内 · 夜 外', room['detail']


def test_silent_character_is_found_through_existing_asset_names(project):
    """只在动作行里出现、从不开口的角色，靠「项目里已有的资产名」去正文里对，不靠猜。"""
    write_episode(project)
    make_asset(project, '许念')
    data = candidates(project)
    xu = by_name(data)['许念']
    assert xu['kind'] == 'character' and xu['mentions'] == 1 and xu['episodes'] == [1]
    assert xu['source'] == '项目已有资产名称' and xu['existing']['id']


def test_existing_assets_are_matched_not_duplicated(project):
    write_episode(project)
    make_asset(project, '林知夏')
    data = candidates(project)
    lin = by_name(data)['林知夏']
    assert lin['existing'] and lin['existing']['status'] == 'draft'
    assert data['counts']['matched'] == 1
    assert any('已经有同名资产' in note for note in data['notes'])


def test_create_assets_uses_project_codes_and_skips_duplicates(project):
    write_episode(project)
    make_asset(project, '林知夏')
    r = client.post(base(project) + '/asset-candidates/create', json={'items': [
        {'kind': 'character', 'name': '林知夏'},
        {'kind': 'character', 'name': '顾言川'},
        {'kind': 'scene', 'name': '公司走廊'},
    ]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [c['name'] for c in body['created']] == ['顾言川', '公司走廊']
    assert [c['reason'] for c in body['skipped']] == ['项目里已有同名资产']
    codes = {c['name']: c['code'] for c in body['created']}
    assert codes['顾言川'].startswith('CH') and codes['公司走廊'].startswith('SC'), '编号沿用项目资产编号规则'
    assert codes['顾言川'] != codes['公司走廊'], '编号不能撞'

    detail = client.get(f"/api/v1/visual-assets/{body['created'][0]['id']}").json()
    assert detail['asset']['status'] == 'draft' and detail['asset']['version_no'] == 1
    assert len(detail['versions']) == 1
    assert detail['asset']['summary'].startswith('由第 04 步')
    with connect() as con:
        assert con.execute('SELECT COUNT(*) FROM visual_asset_refs WHERE project_id=?', (project,)).fetchone()[0] >= 3

    # 再点一次不会堆副本。
    again = client.post(base(project) + '/asset-candidates/create', json={'items': [{'kind': 'character', 'name': '顾言川'}]})
    assert again.json()['created'] == [] and again.json()['skipped']


def test_empty_project_explains_the_next_step(project):
    data = candidates(project)
    assert data['items'] == [] and data['counts']['total'] == 0
    assert any('还没有分集正文' in note for note in data['notes'])


def test_candidates_are_scoped_to_the_project(project):
    other = client.post('/api/v1/projects', json={'name': '别人的-' + uuid.uuid4().hex}).json()['id']
    write_episode(project)
    assert candidates(other)['items'] == []
    assert client.get(base('missing') + '/asset-candidates').status_code == 404


def test_style_and_audio_candidates_carry_five_tags_and_a_route(project):
    """第 04 步按流程图抽风格与音频，每条带重要级/复杂度/一致性/隐私/批量，并算出本地或云端。"""
    write_episode(project, 1, SCRIPT + '\n1-2 日 内 公司会议室\n林知夏：接着说方案。\n\n'
                                       '风格：冷色调，浅景深，手持跟拍。\n配乐：钢琴单音主题，重逢时进入。\n')
    data = candidates(project)
    names = by_name(data)

    assert names['冷色调']['kind'] == 'style' and names['冷色调']['source'].startswith('剧本正文')
    assert names['钢琴单音主题']['kind'] == 'audio'
    keys = {'importance', 'consistency', 'complexity', 'privacy', 'batch', 'route', 'route_reason'}
    assert all(keys <= set(item) for item in data['items']), '每条候选都要带齐五类标签与分流建议'

    # 主要角色与主场景走云端；只出现一次的道具与次要场景走本地。
    assert names['林知夏']['route'] == 'cloud' and names['林知夏']['importance'] == '主角'
    assert names['公司会议室']['route'] == 'cloud'
    assert names['翻页笔']['route'] == 'local' and names['翻页笔']['batch'] == '批量'
    assert names['林知夏·音色']['kind'] == 'audio' and names['林知夏·音色']['route'] == 'cloud'
    assert names['林知夏·音色']['source'].startswith('由主要角色推导')

    assert data['counts']['style'] >= 1 and data['counts']['audio'] >= 2
    assert data['routes']['local'] + data['routes']['cloud'] == data['counts']['total']
    assert data['registry']['notes'], '要说明本地/云端模型当前能不能用'


def test_privacy_terms_force_characters_to_local(project):
    write_episode(project, 1, '林知夏：这是他的身份证和病历。\n顾言川：别给别人看。\n')
    data = candidates(project)
    lin = by_name(data)['林知夏']
    assert lin['privacy'] is True and lin['route'] == 'local'
    assert lin['route_reason'].startswith('Q1')
    assert any(p['term'] == '身份证' for p in data['privacy'])


def test_sound_design_cues_are_notes_not_assets(project):
    """「（声音设计）环境声抽离」是现场提示，不该被建成音频资产。"""
    write_episode(project, 1, '1-1 夜 内 公司走廊\n（声音设计）环境声短暂抽离，只留下空调低鸣。\n林知夏：好。\n')
    data = candidates(project)
    assert not any(i['kind'] == 'audio' for i in data['items'])
    assert data['audio_notes'] and data['audio_notes'][0]['text'].startswith('环境声短暂抽离')
    assert any('没有可用的音色或配乐线索' in note for note in data['notes'])


def test_audio_asset_gets_au_code_and_has_no_portrait(project):
    write_episode(project)
    r = client.post(base(project) + '/asset-candidates/create', json={'items': [
        {'kind': 'audio', 'name': '林知夏·音色'},
        {'kind': 'style', 'name': '冷色调'},
    ]})
    assert r.status_code == 200, r.text
    codes = {c['name']: c['code'] for c in r.json()['created']}
    assert codes['林知夏·音色'].startswith('AU') and codes['冷色调'].startswith('ST'), codes
    audio_id = next(c['id'] for c in r.json()['created'] if c['kind'] == 'audio')
    assert client.get(f'/api/v1/asset-portraits/{audio_id}/prompt').status_code == 400
    detail = client.get(f'/api/v1/visual-assets/{audio_id}').json()
    assert detail['asset']['asset_type'] == 'audio'


def test_route_hint_is_kept_on_the_card_but_does_not_pick_the_model(project):
    """分流建议存进 attributes 供 05 提示；不是配置，生成仍由人在面板里选。"""
    write_episode(project)
    r = client.post(base(project) + '/asset-candidates/create', json={'items': [
        {'kind': 'character', 'name': '顾言川', 'route': 'cloud', 'reason': '主角，出场 5 次以上，云端画质更稳'},
    ]})
    assert r.status_code == 200, r.text
    asset_id = r.json()['created'][0]['id']
    attrs = client.get(f'/api/v1/visual-assets/{asset_id}').json()['asset']['attributes']
    assert attrs['route_hint'] == {'route': 'cloud', 'reason': '主角，出场 5 次以上，云端画质更稳'}
    # 建议不影响配图：生成方式仍然由请求里的 mode 决定，卡上只是备注。
    assert 'mode' not in attrs and 'execution_mode' not in attrs

    # 改设定时前端会整份提交 attributes：带上 route_hint 才不会被抹掉（这里直接模拟那次 PATCH）。
    r2 = client.patch(f'/api/v1/visual-assets/{asset_id}', json={
        'summary': '男主，广告公司总监',
        'attributes': {**attrs, 'appearance': '深色西装'},
    })
    assert r2.status_code == 200, r2.text
    kept = client.get(f'/api/v1/visual-assets/{asset_id}').json()['asset']['attributes']
    assert kept['route_hint']['route'] == 'cloud' and kept['appearance'] == '深色西装'


def test_create_without_route_hint_writes_no_hint(project):
    write_episode(project)
    r = client.post(base(project) + '/asset-candidates/create', json={'items': [{'kind': 'prop', 'name': '旧照片'}]})
    asset_id = r.json()['created'][0]['id']
    attrs = client.get(f'/api/v1/visual-assets/{asset_id}').json()['asset']['attributes']
    assert 'route_hint' not in attrs


def test_workflow_shows_extract_step_between_script_and_assets(project):
    write_episode(project)
    stages = client.get(base(project) + '/workflow').json()['stages']
    keys = [s['key'] for s in stages]
    assert keys.index('script') < keys.index('extract') < keys.index('assets')
    extract = next(s for s in stages if s['key'] == 'extract')
    assert extract['path'] == '/assets' and '角色 2' in extract['evidence'] and '音频' in extract['evidence']
    assert extract['status'] == 'todo'
