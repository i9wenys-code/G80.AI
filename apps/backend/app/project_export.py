"""Standard numbered project document bundle, built from one immutable snapshot."""
import json
from app.project_files import document,safe_name,TYPES
FOLDERS={'character':'02_角色资产','scene':'03_场景资产','prop':'04_道具资产','wardrobe':'02_角色资产/服装造型','style':'02_角色资产/风格参考'}

def asset_folder(item):
    a=item['snapshot']
    return FOLDERS.get(a.get('asset_type'),'00_项目管理/其他资产')+'/'+item['code']+'_'+safe_name(a['name'])

def render(snapshot,version,legacy):
    files={};pid=snapshot['project']['id']
    if snapshot.get('continuity_reviews'):
        import re
        from app.continuity_review import OUTPUT,sha
        index=[]
        for review in snapshot['continuity_reviews']:
            entry={'job_id':review['id'],'status':review['status'],'evidence':[],'notice':'只表示本次所选片段；不代表全动作或整季通过。'}
            report=review.get('report')
            if report and re.fullmatch(r'continuity-[0-9a-f]{32}',review['id']):
                for i,im in enumerate(report['motion']['images']):
                    source=OUTPUT/review['id']/f'side-{i//2}-{i%2}.jpg'
                    if not source.is_file() or source.is_symlink() or sha(source)!=im['sha256']:
                        snapshot['warnings'].append('连续性原版证据缺失或变化：'+review['id']);continue
                    path=f"00_项目管理/连续性证据/{review['id']}/证据{i}_{version}.jpg";files[path]=source.read_bytes();entry['evidence'].append({'path':path,'sha256':im['sha256']})
            index.append(entry)
        files[f'00_项目管理/连续性对照索引_{version}.json']=json.dumps({'project_version':version,'checks':index},ensure_ascii=False,indent=2).encode('utf-8')
    if snapshot.get('agents'):
        files[f'00_项目管理/Agent确认记录与素材索引_{version}.json']=json.dumps({'project_version':version,'agents':snapshot['agents'],'notice':'媒体索引记录真实来源编号；本文件不代表已打包媒体或完整视频通过验收。'},ensure_ascii=False,indent=2).encode('utf-8')
    def md(path,title,identity,body):files[path]=document(title,version,identity,body).encode('utf-8')
    for path,data in legacy.items():
        if path.startswith('资产/'):
            _,kind,folder,filename=path.split('/',3)
            code=folder.split('_',1)[0];asset=next(a for a in snapshot['assets'] if a['code']==code)
            files[asset_folder(asset)+'/'+filename]=data
        elif path.startswith('00_项目管理/'):
            files[path]=data
        elif path.startswith('分集/'):
            filename=path.rsplit('/',1)[1]
            if '_分镜_' in filename:files['05_分集分镜/'+filename]=data
            elif '_导演卡_' in filename:files['00_项目管理/单集导演卡/'+filename]=data
    for e in snapshot['episodes']:
        code=f"EP{e['episode_no']:02d}";name=f"第{e['episode_no']:02d}集"
        refs='\n'.join(f"- {a['code']}（源资产修订 {a['version_no']}）" for a in e['assets']) or '尚未选择本集资产。'
        body=f"## 本集剧情摘要\n\n{e['plot'] or '待编写'}\n\n## 本集资产引用\n\n{refs}\n\n## 剧本正文\n\n{e['script'] or '待编写；本文件不是模型生成结果。'}"
        md(f'01_分集剧本/{name}_独立剧本_{version}.md',e['title'],code,body)
    for kind,label in [('character','角色'),('scene','场景'),('prop','道具')]:
        items=[a for a in snapshot['assets'] if a['snapshot'].get('asset_type')==kind]
        lines=['编号 | 名称 | 源资产修订 | 说明文档','--- | --- | --- | ---']
        for a in items:
            name=a['snapshot']['name'].replace('|','\\|').replace('\n',' ')
            folder=asset_folder(a).split('/',1)[1]
            from urllib.parse import quote
            link=quote(folder+'/'+a['code']+'_说明_'+version+'.md',safe='/')
            lines.append(f"{a['code']} | {name} | {a['version_no']} | [查看设定]({link})")
        body='\n'.join(lines) if items else '当前版本没有已登记的此类资产；未生成或伪造设定及参考图。'
        md(f'{FOLDERS[kind]}/{label}资产总表_{version}.md',label+'资产总表',pid,body)
    workflow=snapshot.get('workflow',{});status={'todo':'未开始','doing':'进行中','done':'已完成（人工记录）'}
    progress=[]
    for s in workflow.get('stages',[]):
        progress.append(f"## {s['label']}\n\n状态：{'待复核' if s['stale'] else status.get(s['status'],s['status'])}\n\n证据：{s['evidence']}\n\n继续事项：{s['notes'] or '未填写'}")
    md(f'00_项目管理/制作进度_{version}.md','九阶段制作进度',pid,'进度为人工记录，不代替成片验收。\n\n'+'\n\n'.join(progress))
    warning='\n'.join('- '+w for w in snapshot['warnings']) or '无。'
    body=f"项目：{snapshot['project']['name']}\n\n类型：{snapshot['project'].get('type') or '未填写'}\n\n简介：{snapshot['project'].get('description') or '未填写'}\n\n已保存集数：{len(snapshot['episodes'])}\n\n固定编号：CH角色、SC场景、PR道具。各集以编号引用设定；锁定设定的变更需人工确认。未知年龄、服装、灯光、道具状态不会自动补成事实。\n\n导演创作阐述及单集导演卡独立存放；未建立时应先完善基准。\n\n本包包含文档与可用的本机参考图；实际制作媒体请以06／07目录和版本清单为准，包含文件不代表通过验收。\n\n待复核：\n{warning}"
    md(f'00_项目管理/项目管理与连续性基准_{version}.md','项目管理与连续性基准',pid,body)
    if snapshot.get('include_review'):
        body='自动从本版本的独立分集汇总，仅供审阅；请修改对应单集后发布新版本。\n\n'+'\n\n'.join(f"## 第{e['episode_no']:02d}集：{e['title']}\n\n{e['script'] or '待编写'}" for e in snapshot['episodes'])
        md(f'00_项目管理/合并审阅版_{version}.md','合并审阅版',pid,body)
    media=snapshot.get('production_media',[])
    for folder,title in [('06_制作产物','制作产物'),('07_成片与交付','成片与交付')]:
        count=sum(item['archive_path'].startswith(folder+'/') for item in media)
        md(f'{folder}/目录说明_{version}.md',title,pid,f'本目录包含{count}个明确关联的实际文件；源文件保留。包含素材不等于通过质量验收。' if count else '本目录没有打包实际媒体；请先在本集素材中关联文件，并在发布时勾选包含制作素材与成片。未将空目录标为生产完成。')
    if media:
        files[f'06_制作产物/素材来源与校验_{version}.json']=json.dumps({'project_version':version,'items':[{k:v for k,v in item.items() if k!='stored_name'} for item in media],'quality_verified':False},ensure_ascii=False,indent=2).encode('utf-8')
    files[f'00_项目管理/项目快照_{version}.json']=json.dumps({'project_version':version,**snapshot},ensure_ascii=False,indent=2).encode('utf-8')
    if snapshot.get('director_changes'):files[f'00_项目管理/导演方案变更记录_{version}.json']=json.dumps({'project_version':version,'changes':snapshot['director_changes']},ensure_ascii=False,indent=2).encode('utf-8')
    return files
