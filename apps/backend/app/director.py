"""Project-scoped, manually confirmed directing plans; never edits scripts/assets."""
import hashlib
import json
import uuid
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.main import connect, now

router=APIRouter(prefix='/api/v1/projects/{project_id}/director',tags=['director'])
BRIEF={'audience':'目标观众','theme':'主题与核心情绪','style':'视觉与声音风格','rhythm':'叙事节奏','constraints':'时长、画幅与制作约束','boundaries':'不可改变的设定与信息边界'}
CARD={'core':'本集核心变化','objective':'人物目标与阻力','emotion':'情绪走向','turning_point':'关键转折','hook':'结尾钩子','blocking':'场次调度与可执行表演','scene_timing':'场次时间分配','sound':'声音与沉默','continuity':'连续性与信息边界','test_shots':'优先试拍镜头'}
SCENE_TIMING_HINT='每行一场：场次名 | 起点 | 终点（秒或分:秒）。例：第1场 咖啡馆相遇 | 0:00 | 0:45。用来对分镜时长，不影响剧本指纹。'
SHOT_FIELDS={'purpose':'叙事目的','emotion':'观众情绪','performance':'可执行表演动作','staging':'构图与调度','edit_relation':'前后镜头衔接','sound_design':'声音设计','continuity':'连续性要求'}
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS director_plans(project_id TEXT NOT NULL,episode_no INTEGER NOT NULL,
      payload TEXT NOT NULL,revision INTEGER NOT NULL,confirmed INTEGER NOT NULL,brief_revision INTEGER NOT NULL,
      script_hash TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(project_id,episode_no))''')
    con.execute('''CREATE TABLE IF NOT EXISTS director_plan_changes(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,
      episode_no INTEGER NOT NULL,before_payload TEXT NOT NULL,after_payload TEXT NOT NULL,
      previous_revision INTEGER NOT NULL,new_revision INTEGER NOT NULL,confirmed INTEGER NOT NULL,created_at TEXT NOT NULL)''')

def require_project(con,pid):
    from app.project_access import ensure_active
    ensure_active(con,pid)
    if not con.execute('SELECT 1 FROM projects WHERE id=?',(pid,)).fetchone():raise HTTPException(404,'项目不存在。')

def script_hash(con,pid,number):
    row=con.execute('SELECT script FROM project_file_episodes WHERE project_id=? AND episode_no=?',(pid,number)).fetchone()
    if not row:raise HTTPException(404,'请先在分集文件与版本中保存本集剧本。')
    refs=[dict(r) for r in con.execute('SELECT r.asset_id,r.version_no,r.snapshot,a.status FROM project_file_asset_refs r JOIN project_file_episodes e ON e.id=r.episode_id JOIN visual_assets a ON a.id=r.asset_id WHERE e.project_id=? AND e.episode_no=? ORDER BY r.asset_id',(pid,number))]
    return hashlib.sha256(json.dumps({'script':row['script'],'asset_refs':refs},ensure_ascii=False,sort_keys=True).encode()).hexdigest()

def snapshot(con,pid):
    return [{**dict(row),'payload':json.loads(row['payload'])} for row in con.execute('SELECT * FROM director_plans WHERE project_id=? ORDER BY episode_no',(pid,))]

def plans(con,pid):
    require_project(con,pid)
    rows=snapshot(con,pid);brief=next((r for r in rows if r['episode_no']==0),None)
    for row in rows:
        stale=False
        if row['episode_no']:
            try:stale=row['script_hash']!=script_hash(con,pid,row['episode_no']) or not brief or not brief['confirmed'] or row['brief_revision']!=brief['revision']
            except HTTPException:stale=True
        row['stale']=stale;row['effective_confirmed']=bool(row['confirmed'] and not stale)
    return rows

class PlanInput(BaseModel):
    payload:dict[str,str]
    revision:int=Field(default=0,ge=0)
    confirmed:bool=False
    reviewed_basis:str|None=Field(default=None,max_length=64)

def change_preview(con,pid,number,body):
    require_project(con,pid)
    fields=CARD if number else BRIEF
    if not 0<=number<=999 or set(body.payload)-set(fields) or any(len(v)>4000 for v in body.payload.values()):raise HTTPException(400,'导演字段或集号无效。')
    old=con.execute('SELECT * FROM director_plans WHERE project_id=? AND episode_no=?',(pid,number)).fetchone()
    if body.revision!=(old['revision'] if old else 0):raise HTTPException(409,'导演方案已被其他窗口修改，请重新载入后合并。')
    before=json.loads(old['payload']) if old else {}
    changes=[{'field':k,'label':label,'before':before.get(k,''),'after':body.payload.get(k,'')} for k,label in fields.items() if before.get(k,'')!=body.payload.get(k,'')]
    source=script_hash(con,pid,number) if number else ''
    brief=con.execute('SELECT revision FROM director_plans WHERE project_id=? AND episode_no=0',(pid,)).fetchone()
    basis=hashlib.sha256(json.dumps([pid,number,body.revision,before,body.payload,body.confirmed,source,brief['revision'] if brief else 0],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    affected=[r[0] for r in con.execute('SELECT episode_no FROM director_plans WHERE project_id=? AND episode_no>0',(pid,))] if not number else [number]
    return {'changes':changes,'reviewed_basis':basis,'affected_episodes':affected,'requires_review':bool(old and old['confirmed'] and changes),'notice':'涉及人物动机、剧情顺序、结局或锁定设定时，请核对影响后定稿；此操作仅保存导演方案，不改写剧本或资产。'}

@router.post('/{episode_no}/preview')
def preview(project_id:str,episode_no:int,body:PlanInput):
    with connect() as con:return change_preview(con,project_id,episode_no,body)

def _scene_timing_view(project_id:str,payload:dict[str,str])->dict:
    """场次时间分配：解析成行 + 提前报出空档/重叠/总长对不上，保存导演卡前就能看见。"""
    from app import project_spec, scene_timing
    with connect() as con:
        target=float(project_spec.load_spec(con,project_id)['target_duration_sec'] or 0)
    data=scene_timing.analyze_text(payload.get('scene_timing',''),target)
    data['hint']=SCENE_TIMING_HINT
    return data

@router.get('')
def workspace(project_id:str):
    with connect() as con:
        rows=plans(con,project_id)
        episodes=[dict(r) for r in con.execute('SELECT episode_no,title FROM project_file_episodes WHERE project_id=? ORDER BY episode_no',(project_id,))]
    for row in rows:
        if row['episode_no']:
            row['scene_timing']=_scene_timing_view(project_id,row['payload'])
    return {'plans':rows,'episodes':episodes,'brief_fields':BRIEF,'card_fields':CARD,
            'scene_timing_hint':SCENE_TIMING_HINT}

@router.post('/{episode_no}/scene-timing/preview')
def preview_scene_timing(project_id:str,episode_no:int,body:dict):
    """不保存也能算：边填边看每场多久、有没有空档、合计对不对得上目标时长。"""
    if not 1<=episode_no<=999:raise HTTPException(400,'场次时间只属于单集导演卡。')
    with connect() as con:require_project(con,project_id)
    return _scene_timing_view(project_id,{'scene_timing':str(body.get('text') or '')})

def store_plan(con,project_id,episode_no,body):
    if not 0<=episode_no<=999:raise HTTPException(400,'集号无效。')
    fields=CARD if episode_no else BRIEF
    if set(body.payload)-set(fields) or any(len(v)>4000 for v in body.payload.values()):raise HTTPException(400,'导演字段无效或超过4000字。')
    required=('core','objective','emotion','turning_point','hook','continuity') if episode_no else ('audience','theme','style','constraints','boundaries')
    if body.confirmed and any(not body.payload.get(k,'').strip() for k in required):raise HTTPException(400,'确认前请填写必填的创作与连续性信息。')
    require_project(con,project_id)
    old=con.execute('SELECT * FROM director_plans WHERE project_id=? AND episode_no=?',(project_id,episode_no)).fetchone()
    if body.revision!=(old['revision'] if old else 0):raise HTTPException(409,'导演方案已被其他窗口修改，请重新载入后合并。')
    review=change_preview(con,project_id,episode_no,body)
    if (review['requires_review'] or body.reviewed_basis is not None) and body.reviewed_basis!=review['reviewed_basis']:raise HTTPException(409,'请先预览并确认变更；方案、原文或关联资产已变化时需重新预览。')
    brief=con.execute('SELECT revision,confirmed FROM director_plans WHERE project_id=? AND episode_no=0',(project_id,)).fetchone()
    digest=script_hash(con,project_id,episode_no) if episode_no else ''
    if episode_no and body.confirmed and (not brief or not brief['confirmed']):raise HTTPException(409,'请先确认项目导演创作阐述。')
    con.execute('INSERT INTO director_plans VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(project_id,episode_no) DO UPDATE SET payload=excluded.payload,revision=excluded.revision,confirmed=excluded.confirmed,brief_revision=excluded.brief_revision,script_hash=excluded.script_hash,updated_at=excluded.updated_at',
        (project_id,episode_no,json.dumps(body.payload,ensure_ascii=False),body.revision+1,int(body.confirmed),brief['revision'] if brief else 0,digest,now()))
    if review['changes'] or old and bool(old['confirmed'])!=body.confirmed:
        con.execute('INSERT INTO director_plan_changes VALUES(?,?,?,?,?,?,?,?,?)',('dc-'+uuid.uuid4().hex,project_id,episode_no,old['payload'] if old else '{}',json.dumps(body.payload,ensure_ascii=False),body.revision,body.revision+1,int(body.confirmed),now()))
    return next(r for r in plans(con,project_id) if r['episode_no']==episode_no)

@router.put('/{episode_no}')
def save(project_id:str,episode_no:int,body:PlanInput):
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        return store_plan(con,project_id,episode_no,body)


def _card_stale_reason(con,pid,number,brief,card):
    """把「导演卡过期」拆成具体原因：笼统的一句话看不出该改剧本、改阐述还是重封卡。"""
    if not brief:return '还没有项目导演创作阐述（导演工作台第 0 集），先填完并确认。'
    if not card:return '还没有本集导演卡，先在导演工作台填写并确认。'
    if not brief['confirmed']:return '项目导演创作阐述尚未确认，先确认阐述再看本集导演卡。'
    try:digest=script_hash(con,pid,number)
    except HTTPException:return '本集剧本还没保存（分集文件与版本），先保存剧本再重封导演卡。'
    if card['script_hash']!=digest:
        return ('剧本或关联资产在本集导演卡确认之后改过（指纹对不上），导演卡已过期；'
                '核对后点「只重封导演卡」重新确认，或运行 80era-开始.cmd → [4]。')
    if card['brief_revision']!=brief['revision']:
        return ('创作阐述改过而本集导演卡没跟着重封，先重新确认本集导演卡。')
    if not card['confirmed']:return '本集导演卡还没确认，在导演工作台点确认。'
    return '本集导演卡当前无效，请到导演工作台核对后重新确认。'


def generation_context(pid,number,script):
    with connect() as con:
        rows=plans(con,pid);brief=next((r for r in rows if r['episode_no']==0),None);card=next((r for r in rows if r['episode_no']==number),None)
        if not card or not card['effective_confirmed']:
            raise HTTPException(409,_card_stale_reason(con,pid,number,brief,card))
        if hashlib.sha256(script.strip().encode()).hexdigest()!=hashlib.sha256(con.execute('SELECT script FROM project_file_episodes WHERE project_id=? AND episode_no=?',(pid,number)).fetchone()['script'].strip().encode()).hexdigest():raise HTTPException(409,'当前输入与导演卡对应的已保存剧本不一致，请保存剧本后重新确认导演卡。')
        assets=[{'asset_id':r['asset_id'],'version_no':r['version_no'],'setting':json.loads(r['snapshot'])} for r in con.execute("SELECT r.* FROM visual_assets a JOIN project_file_asset_refs r ON r.asset_id=a.id JOIN project_file_episodes e ON e.id=r.episode_id WHERE e.project_id=? AND e.episode_no=? AND a.status='locked'",(pid,number))]
    context=json.dumps({'导演创作阐述':brief['payload'],'单集导演卡':card['payload'],'已锁定资产设定':assets},ensure_ascii=False)
    if len(context)>32000:raise HTTPException(400,'导演方案与资产设定过长，请精简后重试；不会静默截断设定。')
    return context,{'project_id':pid,'episode_no':number,'brief_revision':brief['revision'],'card_revision':card['revision']}

@router.get('/guidance/{board_id}/{episode_index}')
def production_guidance(project_id:str,board_id:str,episode_index:int):
    from app import quick_test,trial_production as trial,visual_assets
    from app.storyboards import CONTROL_MODE_LABELS,effective_control_mode,normalize_control_mode
    with connect() as con:
        require_project(con,project_id)
        board=con.execute('SELECT payload FROM storyboard_boards WHERE id=? AND project_id=?',(board_id,project_id)).fetchone()
        if not board:raise HTTPException(404,'分镜不存在或不属于当前项目。')
        episodes=json.loads(board['payload'])['episodes']
        if not 0<=episode_index<len(episodes):raise HTTPException(400,'分集不存在。')
        chapter=episodes[episode_index]['shots']
        # 绑定决定「实际会怎么生成」：没显式设过生成方式时，界面要显示推断结果而不是空白。
        resolved=visual_assets.resolve_for_shots(con,project_id,[{'shot_uid':str(s.get('id') or ''),'shot_code':''} for s in chapter])
    caps=quick_test.capabilities();workflow=quick_test.COMFY_WF_DIR/trial.VIDEO_WORKFLOW
    suggestions=[]
    for i,(shot,binding) in enumerate(zip(chapter,resolved),1):
        text=' '.join(str(shot.get(k,'')) for k in ('description','performance','purpose'))
        action=any(word in text for word in ('奔跑','追逐','打斗','摔倒','跳跃','追赶','爆炸','转身'))
        dialogue=bool(shot.get('dialogue','').strip())
        priority=(3 if action else 0)+(2 if shot.get('shot_size') in ('特写','大特写') else 0)+(1 if shot.get('purpose') else 0)
        reason='动作与人物一致性难度较高，优先验证' if action else '近景/特写可验证人物与情绪风格' if priority>=2 else '验证构图、视线与镜头衔接'
        approach='关键动作先验证图生视频；当前未验证完整视频链路，无法执行时重新设计为可表现的稳定画面' if action else '优先稳定构图、视线匹配和反应镜头；可先用静态关键帧与克制运镜验证'
        if dialogue:approach+='；核对口型需求和对白停顿，配音可用不代表口型已接通'
        explicit=normalize_control_mode(shot.get('control_mode'))
        mode=effective_control_mode(explicit,has_reference=bool(binding['count']),has_keyframe=False)
        suggestions.append({'shot_id':shot['id'],'shot_no':i,'priority':priority,'reason':reason,'approach':approach,'dynamic_candidate':action,
                            'hero':bool(shot.get('hero')),
                            'control_mode':explicit,'control_mode_effective':mode,
                            'control_mode_label':CONTROL_MODE_LABELS.get(mode,'未设置（按素材推断）') if mode in CONTROL_MODE_LABELS else '文生图（无参考素材）',
                            'reference_count':binding['count']})
    ranked=sorted(suggestions,key=lambda s:(-s['priority'],s['shot_no']))[:min(3,len(suggestions))]
    heroes=[s['shot_id'] for s in suggestions if s['hero']]
    return {'capabilities':caps,'i2v_workflow_present':workflow.is_file(),'dynamic_generation_verified':False,'shots':suggestions,'suggested_shot_ids':[s['shot_id'] for s in ranked],'hero_shot_ids':heroes,
            'control_modes':[{'id':k,'label':v} for k,v in CONTROL_MODE_LABELS.items()],
            'note':'启发式试拍建议，需由用户选择；能力来自本机探测，节点或工作流文件存在不等于视频已跑通。不会自动生成媒体或修改分镜。'}
