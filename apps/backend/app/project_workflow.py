"""Manual, durable production checkpoints with evidence and stale-content detection."""
import hashlib,json
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field
from app.main import connect,now
# 与《短剧生产管线流程图》的 10 步对齐：剧本定稿之后先做资产信息提取，再建立资产。
# 〔闸门〕是图里的质量闸门，只用来显示，不加额外判定。key 全部复用旧值，历史断点不会变孤儿。
STAGES=[('create','新建作品','/projects'),('import','导入与整理','/project-files'),('script','剧本定稿与导演卡〔闸门〕','/director'),('extract','剧本资产信息提取','/assets'),('assets','建立资产','/assets'),('boards','场次调度与分镜','/storyboards'),('trial','代表镜头试拍〔止损闸门〕','/trial-production'),('production','正式生产','/production-center'),('edit','剪辑与导演审看〔质量闸门〕','/delivery-center'),('release','发布与归档','/project-files')]
# 每个阶段的「依据」= 它读取的那几类内容。按阶段声明，不按下标切片：
# 中间插一步，后面所有断点的 basis 都会变，整页集体变「待复核」，用户会以为数据坏了。
# 这里仍是「截至本阶段的上游全集」，所以 create/import/script/boards…release 的摘要与旧版逐字节一致，
# 只有 assets（旧顺序里排在 script 前面）换了口径——它当前是「进行中」，不会误报过期。
DEPENDS={'create':('project',),'import':('project','content'),'script':('project','content','assets','director'),'extract':('project','content','director'),'assets':('project','content','director','assets'),'boards':('project','content','assets','director','boards'),'trial':('project','content','assets','director','boards','trial'),'production':('project','content','assets','director','boards','trial','production'),'edit':('project','content','assets','director','boards','trial','production','edit'),'release':('project','content','assets','director','boards','trial','production','edit','release')}
router=APIRouter(prefix='/api/v1/projects/{project_id}/workflow',tags=['project-workflow'])
with connect() as con:
    con.execute('''CREATE TABLE IF NOT EXISTS project_workflow_checkpoints(project_id TEXT NOT NULL,
      stage_key TEXT NOT NULL,status TEXT NOT NULL,notes TEXT NOT NULL,revision INTEGER NOT NULL,
      basis TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(project_id,stage_key),
      FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE)''')

def project(con,pid):
    from app.project_access import ensure_active
    ensure_active(con,pid)
    row=con.execute('SELECT * FROM projects WHERE id=?',(pid,)).fetchone()
    if not row:raise HTTPException(404,'项目不存在。')
    return dict(row)

def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()

def rows(con,table,pid,name):
    columns={r[1] for r in con.execute(f'PRAGMA table_info({table})')}
    def content(row):return {k:row[k] for k in row.keys() if k not in ('created_at','updated_at')}
    if 'project_id' in columns:
        # 补 project_id 之前写入的老行（剪辑时间轴/质检报告）只有名字：名字唯一时一并认领，
        # 否则加列之后这些老记录会在证据行里凭空消失。
        sql=f'SELECT * FROM {table} WHERE project_id=?';params=[pid]
        if 'project_name' in columns and name and con.execute('SELECT COUNT(*) FROM projects WHERE name=?',(name,)).fetchone()[0]==1:
            sql+=' OR (project_id IS NULL AND project_name=?)';params.append(name)
        return [content(r) for r in con.execute(sql+' ORDER BY rowid',params)]
    if 'project_name' in columns:
        if con.execute('SELECT COUNT(*) FROM projects WHERE name=?',(name,)).fetchone()[0]!=1:return []
        return [content(r) for r in con.execute(f'SELECT * FROM {table} WHERE project_name=? ORDER BY rowid',(name,))]
    return []

def snapshot(con,pid):
    return [dict(r) for r in con.execute('SELECT * FROM project_workflow_checkpoints WHERE project_id=? ORDER BY stage_key',(pid,))]

def workspace(con,pid):
    from app.asset_extract import candidates
    p=project(con,pid);name=p['name'];episode=rows(con,'project_file_episodes',pid,name)
    refs=[dict(r) for r in con.execute('SELECT r.* FROM project_file_asset_refs r JOIN project_file_episodes e ON e.id=r.episode_id WHERE e.project_id=? ORDER BY r.episode_id,r.asset_id',(pid,))]
    assets=rows(con,'visual_assets',pid,name)
    content=[{'id':e['id'],'episode_no':e['episode_no'],'title':e['title'],'plot':e['plot'],'script':e['script']} for e in episode]
    facts={'project':{k:p.get(k) for k in ('name','type','description')},'content':content,'assets':[assets,refs],
           'director':rows(con,'director_plans',pid,name),
           'boards':[rows(con,'storyboard_boards',pid,name),[(e['id'],e['board_id']) for e in episode]],
           'trial':rows(con,'trial_productions',pid,name),
           'production':[rows(con,'production_runs',pid,name),rows(con,'batch_items',pid,name),rows(con,'project_media_refs',pid,name)],
           'edit':[rows(con,'editor_timelines',pid,name),rows(con,'quality_reviews',pid,name),rows(con,'agent_video_reviews',pid,name)],
           'release':rows(con,'project_file_releases',pid,name)}
    # 第 04 步的证据就是「正文里能抽出多少条候选」，读的是现算的结果，不另存一份。
    try:
        cand=candidates(con,pid)['counts'];extract=f"角色 {cand['character']} · 场景 {cand['scene']} · 道具 {cand['prop']} · 风格 {cand.get('style',0)} · 音频 {cand.get('audio',0)}"
    except Exception:
        extract='提读取不到（分集正文或数据库暂不可用）'
    evidence={'create':f"类型：{p.get('type') or '未设置'}",'import':f'{len(episode)} 集已保存文档',
              'script':f'{sum(bool(e["script"].strip()) for e in episode)} 集有正文 / {len(facts["director"])} 份导演方案',
              'extract':extract,
              'assets':f'{len(assets)} 项目资产 / {len(refs)} 集资产引用','boards':f'{len(facts["boards"][0])} 份已保存分镜',
              'trial':f'{len(facts["trial"])} 条试生产记录',
              'production':f'{len(facts["production"][0])} 次生产运行 / {len(facts["production"][1])} 个批次项 / {len(facts["production"][2])} 项素材引用',
              'edit':f'{len(facts["edit"][0])} 条剪辑时间轴 / {len(facts["edit"][1])} 条审核记录 / {len(facts["edit"][2])} 条视频技术检查',
              'release':f'{sum(r["status"]=="ready" for r in facts["release"])} 个已发布版本'}
    saved={r['stage_key']:r for r in snapshot(con,pid)};stages=[]
    for key,label,path in STAGES:
        record=saved.get(key);basis=digest([facts[k] for k in DEPENDS[key]]);stale=bool(record and record['status']=='done' and record['basis']!=basis)
        stages.append({'key':key,'label':label,'path':path,'status':record['status'] if record else 'todo','notes':record['notes'] if record else '', 'revision':record['revision'] if record else 0,'updated_at':record['updated_at'] if record else None,'stale':stale,'evidence':evidence[key],'basis':basis})
    latest=max(saved.values(),key=lambda r:r['updated_at'],default=None)
    # 刚把某阶段标成「已完成」，页面还停在这一步，用户得自己找下一步：
    # 这时把焦点推到下一个未完成阶段；仍在进行中的阶段保持不动。
    current=latest['stage_key'] if latest else 'create'
    if latest and latest['status']=='done':
        idx=next(i for i,s in enumerate(stages) if s['key']==latest['stage_key'])
        nxt=next((s for s in stages[idx+1:] if s['status']!='done'),None)
        if nxt:current=nxt['key']
    nxt_todo=next((s['key'] for s in stages if s['status']!='done'),None)
    return {'project_id':pid,'stages':stages,'current_stage':current,'next_stage':nxt_todo,'note':'进度由人工记录；证据数量不等于质量验收。上游数据变化只提示复核，不删除或重新生成产物。'}

@router.get('')
def get(project_id:str):
    with connect() as con:return workspace(con,project_id)

class Checkpoint(BaseModel):
    status:str=Field(pattern='^(todo|doing|done)$')
    notes:str=Field(default='',max_length=8000)
    revision:int=Field(default=0,ge=0)
    basis:str=Field(min_length=64,max_length=64)

@router.put('/{stage_key}')
def save(project_id:str,stage_key:str,body:Checkpoint):
    if stage_key not in {r[0] for r in STAGES}:raise HTTPException(400,'流程阶段不存在。')
    with connect() as con:
        con.execute('BEGIN IMMEDIATE');data=workspace(con,project_id);stage=next(s for s in data['stages'] if s['key']==stage_key)
        if stage['revision']!=body.revision:raise HTTPException(409,'此阶段已被其他窗口修改，请重新载入后合并。')
        if stage['basis']!=body.basis:raise HTTPException(409,'项目内容已变化，请重新载入并核对后保存进度。')
        con.execute('INSERT INTO project_workflow_checkpoints VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,stage_key) DO UPDATE SET status=excluded.status,notes=excluded.notes,revision=excluded.revision,basis=excluded.basis,updated_at=excluded.updated_at',(project_id,stage_key,body.status,body.notes,body.revision+1,body.basis,now()))
        return workspace(con,project_id)
