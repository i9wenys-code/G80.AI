import {useEffect,useMemo,useState} from 'react'
import {Link} from 'react-router-dom'
import {LoaderCircle,ImageOff,Sparkles,Mic2} from 'lucide-react'
import {api,ApiError,API_BASE,mediaSrc} from './api'
import {useCurrentProject} from './currentProject'
import StageStrip from './StageStrip'
import ProjectMediaPanel from './ProjectMediaPanel'
import ZoomImage from './ZoomImage'
type Ref={asset_id:string;version_no:number}
type Episode={id?:string;episode_no:number;title:string;plot:string;script:string;board_id:string|null;asset_refs:Ref[]}
type Asset={id:string;name:string;asset_type:string;version_no:number;fixed_code:string|null;status:string;cover_url?:string;summary?:string}
type Release={id:string;version:string;status:string;created_at:string;sha256:string;manifest:{episode_numbers:number[];warnings:string[]}|null}
type Workspace={project:{name:string};episodes:Episode[];assets:Asset[];releases:Release[]}
type Split={episode_no:number;title:string;content:string;selected:boolean}
const typeNames:Record<string,string>={character:'角色',scene:'场景',prop:'道具',wardrobe:'服装',style:'风格',audio:'音频'}
const batchTypes:Record<string,string>={'角色':'character','人物':'character','character':'character','场景':'scene','scene':'scene','道具':'prop','prop':'prop','服装':'wardrobe','wardrobe':'wardrobe','风格':'style','style':'style','音频':'audio','音色':'audio','配乐':'audio','audio':'audio'}
const cache=new Map<string,{editor:Episode|null;dirty:boolean}>()
/** 去掉 Markdown 标记与图片占位，避免星号、井号被带进分镜提示词。 */
export function cleanMarkdown(text:string){
  return text
    .replace(/!\[[^\]]*\]\([^)]*\)/g,'')
    .replace(/^\s{0,3}#{1,6}\s*/gm,'')
    .replace(/\*\*\*([^*]+)\*\*\*/g,'$1')
    .replace(/\*\*([^*]+)\*\*/g,'$1')
    .replace(/__([^_]+)__/g,'$1')
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g,'$1$2')
    .replace(/^\s{0,3}>\s?/gm,'')
    .replace(/^\s*([-*_])\1{2,}\s*$/gm,'')
    .replace(/`([^`]+)`/g,'$1')
    .replace(/[ \t]+$/gm,'')
    .replace(/\n{3,}/g,'\n\n')
    .trim()
}
export default function ProjectFiles(){
  const [project]=useCurrentProject()
  return project?<WorkspaceEditor key={project.id} projectId={project.id}/>:<div className="page"><h1>分集文件与版本</h1><p>请先在顶栏选择项目，或到<Link to="/projects">全部项目</Link>创建项目。</p></div>
}
function WorkspaceEditor({projectId}:{projectId:string}){
  const base=`/api/v1/projects/${encodeURIComponent(projectId)}/files`
  const [data,setData]=useState<Workspace|null>(null),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState(false)
  const [editor,setEditor]=useState<Episode|null>(()=>cache.get(projectId)?.editor??null),[dirty,setDirty]=useState(()=>cache.get(projectId)?.dirty??false)
  const [drafts,setDrafts]=useState<{id:string;title:string}[]>([]),[draftId,setDraftId]=useState(''),[draftPreview,setDraftPreview]=useState<{title:string;episodes:{title:string}[]}|null>(null),[confirmDraft,setConfirmDraft]=useState(false)
  const [boards,setBoards]=useState<{id:string;title:string}[]>([])
  const [source,setSource]=useState(''),[split,setSplit]=useState<Split[]>([]),[confirmSplit,setConfirmSplit]=useState(false),[splitNote,setSplitNote]=useState(''),[destination,setDestination]=useState<'plot'|'script'>('script'),[replace,setReplace]=useState(false)
  const [version,setVersion]=useState('1.0.0'),[assetName,setAssetName]=useState(''),[assetType,setAssetType]=useState('character'),[assetSummary,setAssetSummary]=useState('')
  const [batchText,setBatchText]=useState(''),[showBatch,setShowBatch]=useState(false)
  // 同时只展开一个资产的生成面板：每展开一个都会去读工作流目录与 Provider 配置。
  const [portrait,setPortrait]=useState('')
  const [includeReview,setIncludeReview]=useState(false)
  const [includeMedia,setIncludeMedia]=useState(false)
  async function refresh(){
    const [workspace,scripts,savedBoards]=await Promise.all([api<Workspace>(base),api<{items:typeof drafts}>(`/api/v1/story/script/drafts?project_id=${encodeURIComponent(projectId)}`),api<{items:typeof boards}>(`/api/v1/storyboards?project_id=${encodeURIComponent(projectId)}`)])
    setData(workspace);setDrafts(scripts.items);setBoards(savedBoards.items);if(!dirty&&editor?.id){const fresh=workspace.episodes.find(e=>e.id===editor.id);if(fresh)setEditor(fresh)}
  }
  useEffect(()=>{void refresh().catch(e=>{setError(true);setNotice(e instanceof Error?e.message:'读取失败')})},[projectId])
  useEffect(()=>{cache.set(projectId,{editor,dirty})},[editor,dirty,projectId])
  useEffect(()=>{if(!dirty)return;const warn=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue=''};window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn)},[dirty])
  async function run(action:()=>Promise<void>){if(busy)return;setBusy(true);setError(false);setNotice('正在处理…');try{await action()}catch(e){setError(true);setNotice(e instanceof Error?e.message:'操作失败，请重试。')}finally{setBusy(false)}}
  function change(patch:Partial<Episode>){if(editor){setEditor({...editor,...patch});setDirty(true)}}
  function select(row:Episode){if(dirty&&!window.confirm('当前分集有未保存修改，是否放弃并切换？'))return;setEditor(structuredClone(row));setDirty(false);setNotice('')}
  function newEpisode(){if(dirty&&!window.confirm('当前分集尚未保存，是否新建另一集？'))return;const n=Math.max(0,...(data?.episodes.map(e=>e.episode_no)??[]))+1;setEditor({episode_no:n,title:`第${n}集`,plot:'',script:'',board_id:null,asset_refs:[]});setDirty(true)}
  async function save(){
    if(!editor)return
    if(!editor.id&&data?.episodes.some(e=>e.episode_no===editor.episode_no))throw Error('集号已存在，请从左侧选择后编辑。')
    const saved=await api<Episode>(`${base}/episodes/${editor.episode_no}`,{method:'PUT',body:JSON.stringify(editor)})
    setEditor(saved);setDirty(false);await refresh();setNotice('本集已保存到本机。发布项目版本后会生成每集独立的 MD 文件。')
  }
  async function previewDraft(){const r=await api<{project_id:string;draft:{title:string;episodes:{title:string}[]}}>(`/api/v1/story/script/drafts/${draftId}`);if(r.project_id!==projectId)throw Error('草稿不属于当前项目。');setDraftPreview(r.draft);setConfirmDraft(false);setNotice(`识别到${r.draft.episodes.length}集，请检查标题后确认。`)}
  async function importDraft(){if(replace&&!window.confirm('将覆盖相同集号的工作区剧情和剧本；已发布版本不变。是否继续？'))return;const r=await api<{imported:number}>(`${base}/import-draft`,{method:'POST',body:JSON.stringify({draft_id:draftId,confirmed:confirmDraft,replace_existing:replace})});await refresh();setNotice(`已导入${r.imported}集；原始草稿保留。`)}
  async function previewSource(){
    const r=await api<{items:Omit<Split,'selected'>[];appendix_excluded:boolean;preamble_excluded:boolean}>(`${base}/preview-split`,{method:'POST',body:JSON.stringify({text:source})})
    let cleaned=0
    const items=r.items.map(x=>{const content=cleanMarkdown(x.content),title=cleanMarkdown(x.title);if(content!==x.content||title!==x.title)cleaned++;return {...x,title,content,selected:true}})
    setSplit(items);setConfirmSplit(false)
    setSplitNote(`${items.length}集。${r.appendix_excluded?'已排除制作附录。':''}${r.preamble_excluded?'集标题前的说明未合入，请检查。':''}${cleaned?`已自动清理${cleaned}集里的 Markdown 星号与井号，可直接改动下方正文。`:''}`)
    setNotice('预览不会写入项目，请人工确认。')
  }
  async function importSource(){if(replace&&!window.confirm('将覆盖所选集号的对应文档；旧版本包不变。是否继续？'))return;const r=await api<{imported:number}>(`${base}/import-split`,{method:'POST',body:JSON.stringify({confirmed:confirmSplit,replace_existing:replace,destination,items:split.filter(x=>x.selected).map(({selected,...x})=>x)})});await refresh();setNotice(`已导入${r.imported}集${destination==='plot'?'剧情':'剧本'}，另一类文档需另行编写。`)}
  async function createAsset(){const r=await api<{asset:{id:string}}>('/api/v1/visual-assets',{method:'POST',body:JSON.stringify({scope:'project',project_id:projectId,asset_type:assetType,name:assetName,summary:assetSummary})});await register(r.asset.id);setAssetName('');setAssetSummary('')}
  function parseBatch(){
    const rows:{asset_type:string;name:string;summary:string}[]=[]
    for(const raw of batchText.split('\n')){
      const line=raw.trim();if(!line||line.startsWith('#'))continue
      const parts=line.split(/[|｜\t]/).map(s=>s.trim())
      const typeKey=batchTypes[(parts[0]||'').toLowerCase()]??batchTypes[parts[0]||'']
      if(parts.length<2||!typeKey)throw Error(`无法识别这一行：${line}\n格式应为：角色|林知夏|约28岁，中长发及肩`)
      if(!parts[1])throw Error(`缺少资产名称：${line}`)
      rows.push({asset_type:typeKey,name:parts[1],summary:parts.slice(2).join('｜')})
    }
    if(!rows.length)throw Error('没有可导入的资产行。')
    return rows
  }
  async function createAssetsBatch(){
    const rows=parseBatch()
    if(!window.confirm(`将新建 ${rows.length} 个资产并自动分配编号，是否继续？`))return
    const ids:string[]=[]
    for(const row of rows){
      const r=await api<{asset:{id:string}}>('/api/v1/visual-assets',{method:'POST',body:JSON.stringify({scope:'project',project_id:projectId,...row})})
      ids.push(r.asset.id)
    }
    await api(`${base}/assets/register`,{method:'POST',body:JSON.stringify({asset_ids:ids})})
    await refresh();setBatchText('');setNotice(`已建立 ${rows.length} 个资产并分配固定编号；可到视觉资产中心上传定妆图。`)
  }
  async function syncAllVersions(){
    if(!data)return
    const stale=data.assets.filter(a=>editor?.asset_refs.some(r=>r.asset_id===a.id&&r.version_no!==a.version_no))
    if(!stale.length){setNotice('当前选中集的资产引用已是最新修订，无需同步。');return}
    if(!window.confirm(`第${editor?.episode_no}集有 ${stale.length} 个资产引用落后于最新修订，将同步为当前版本。是否继续？`))return
    change({asset_refs:(editor?.asset_refs??[]).map(r=>{const latest=data.assets.find(a=>a.id===r.asset_id);return latest?{...r,version_no:latest.version_no}:r})})
    setNotice('修订号已在页面上更新，请点「保存本集文档」写入。')
  }
  async function register(id:string){await api(`${base}/assets/register`,{method:'POST',body:JSON.stringify({asset_ids:[id]})});await refresh();setNotice('固定资产编号已分配，可到视觉资产库继续完善参考图。')}
  async function publish(){if(dirty)throw Error('请先保存本集修改。');const r=await api<{version:string;manifest:{warnings:string[]}}>(`${base}/publish`,{method:'POST',body:JSON.stringify({version,export_layout:'standard',include_review:includeReview,include_media:includeMedia})});await refresh();setNotice(`已发布${r.version}，有${r.manifest.warnings.length}项待复核；旧版本不会覆盖。`);const parts=r.version.slice(1).split('.').map(Number);setVersion(`${parts[0]}.${parts[1]}.${parts[2]+1}`)}
  function download(path:string){const a=document.createElement('a');a.href=API_BASE+path;a.rel='noopener';a.click()}
  if(!data)return <div className="page"><h1>分集文件与版本</h1><p role="status">{notice||'正在读取当前项目…'}</p><button className="outline-button" onClick={()=>void run(async()=>{await refresh();setNotice('已读取项目。')})}>重试读取</button></div>
  const episodeCount=data.episodes.length
  const noCover=data.assets.filter(a=>a.asset_type!=='audio'&&!a.cover_url).length
  const noBoard=data.episodes.filter(e=>!e.board_id).length
  // 列表按时间倒序；建包中的那条不算「最近发布」，否则引导条会一直指着它。
  const latest=data.releases.find(r=>r.status==='ready')??data.releases[0]
  const guide=!episodeCount?{text:'还没有分集。到第 1 步导入已保存草稿，或把多集原文拆开。',to:'pf-1'}
    :noCover?{text:`${noCover} 个资产还没有定妆图。到第 3 步逐行生成，或从视觉资产库上传。`,to:'pf-3'}
    :noBoard?{text:`${noBoard} 集还没关联分镜。到第 2 步选一集，关联已保存的分镜。`,to:'pf-2'}
    :!latest?{text:'内容齐了，可以发布第一个项目版本。',to:'pf-4'}
    :{text:`最近发布 ${latest.version}。改了内容就保存本集，再发布一个新版本号。`,to:'pf-4'}
  const staleCount=editor?data.assets.filter(a=>editor.asset_refs.some(r=>r.asset_id===a.id&&r.version_no!==a.version_no)).length:0
  return <div className="page project-files-page">
    <div className="page-title"><div><div className="eyebrow">EPISODES · ASSETS · VERSIONS</div><h1>分集文件与版本</h1><p>{data.project.name} · 工作区保存在本机，发布时生成统一版本的文件。</p></div><Link className="outline-button" to="/assets">管理角色 / 场景 / 道具参考图</Link></div>
    <div className="pf-section"><StageStrip stage="import" hint="每集独立保存；发布时生成统一版本的文档包。"/></div>
    <div className="pf-guide"><Sparkles size={14}/><span><b>现在该做什么</b>{guide.text}</span><button className="subtle-button" onClick={()=>document.getElementById(guide.to)?.scrollIntoView({behavior:'smooth',block:'start'})}>去这一节</button></div>
    {notice&&<div className={`analysis-message pf-notice ${error?'warn':''}`} role={error?'alert':'status'}>{notice}</div>}

    <section className="panel pf-section" id="pf-1">
      <div className="pf-head"><h3>1．确认分集并导入</h3><span className="pf-chip">{episodeCount} 集</span></div>
      <p className="pf-lead">只把「第1集 / EP01」这类标题当作剧集，章节和制作附录不算。导入不调用模型。</p>
      <div className="pf-row"><label className="pf-grow">已保存草稿<select aria-label="导入已保存草稿" value={draftId} disabled={busy} onChange={e=>{setDraftId(e.target.value);setDraftPreview(null);setConfirmDraft(false)}}><option value="">请选择当前项目草稿</option>{drafts.map(d=><option key={d.id} value={d.id}>{d.title}</option>)}</select></label><button className="outline-button" disabled={busy||dirty||!draftId} onClick={()=>void run(previewDraft)}>预览草稿分集</button></div>
      {draftPreview&&<div className="pf-preview"><b>{draftPreview.title} · {draftPreview.episodes.length}集</b><ol>{draftPreview.episodes.map((e,i)=><li key={i}>{e.title}</li>)}</ol><label><input type="checkbox" checked={confirmDraft} onChange={e=>setConfirmDraft(e.target.checked)}/> 已核对这些条目是实际剧集</label><button className="primary-button" disabled={busy||dirty||!confirmDraft} onClick={()=>void run(importDraft)}>确认导入草稿分集</button></div>}
      <details className="pf-source"><summary>从多集 MD / TXT 原文拆分（先预览，再确认）</summary><input type="file" accept=".md,.txt" disabled={busy} onChange={e=>{const file=e.target.files?.[0];if(file)void run(async()=>{setSource(await file.text());setSplit([]);setConfirmSplit(false);setNotice('文件已在本机读取，尚未导入。')})}}/><textarea className="pf-text" aria-label="多集原文" rows={6} value={source} disabled={busy} onChange={e=>{setSource(e.target.value);setSplit([]);setConfirmSplit(false)}}/><button className="outline-button" disabled={busy||dirty||!source.trim()} onClick={()=>void run(previewSource)}>预览拆分</button>
        {!!split.length&&<div><p>{splitNote}</p>{split.map((row,i)=><details key={i}><summary><input type="checkbox" checked={row.selected} onChange={e=>{setSplit(split.map((v,j)=>j===i?{...v,selected:e.target.checked}:v));setConfirmSplit(false)}}/> {row.title}</summary><div className="pf-row"><label>集号<input type="number" min={1} max={999} value={row.episode_no} onChange={e=>{setSplit(split.map((v,j)=>j===i?{...v,episode_no:Number(e.target.value)}:v));setConfirmSplit(false)}}/></label><label>标题<input value={row.title} onChange={e=>{setSplit(split.map((v,j)=>j===i?{...v,title:e.target.value}:v));setConfirmSplit(false)}}/></label></div><textarea className="pf-text" rows={5} value={row.content} onChange={e=>{setSplit(split.map((v,j)=>j===i?{...v,content:e.target.value}:v));setConfirmSplit(false)}}/></details>)}<label>导入为<select value={destination} onChange={e=>setDestination(e.target.value as 'plot'|'script')}><option value="script">每集剧本</option><option value="plot">每集剧情</option></select></label><label><input type="checkbox" checked={confirmSplit} onChange={e=>setConfirmSplit(e.target.checked)}/> 已检查集号、标题和正文，确认导入</label><button className="primary-button" disabled={busy||dirty||!confirmSplit||!split.some(x=>x.selected)} onClick={()=>void run(importSource)}>确认导入所选分集</button></div>}</details>
      <label className="pf-overwrite"><input type="checkbox" checked={replace} onChange={e=>setReplace(e.target.checked)}/> 覆盖相同集号的已有内容（默认不覆盖，旧版本包不变）</label>
    </section>

    <section className="panel pf-section" id="pf-2">
      <div className="pf-head"><h3>2．每集文档与资产引用</h3><span className={`pf-chip ${dirty?'wait':'ok'}`}>{dirty?'有未保存修改':'已保存'}</span></div>
      <p className="pf-lead">每集独立保存；资产引用在保存时冻结修订号，发布打包用的就是这份快照。</p>
      <div className="pf-grid"><aside><button className="outline-button" disabled={busy} onClick={newEpisode}>新增一集</button>{data.episodes.map(row=><button className={`pf-episode ${editor?.episode_no===row.episode_no?'selected':''}`} key={row.id} disabled={busy} onClick={()=>select(row)}><b>EP{String(row.episode_no).padStart(2,'0')} · {row.title}</b><small>{row.asset_refs.length}个资产 · {row.board_id?'已关联分镜':'待关联分镜'}</small></button>)}{!data.episodes.length&&<p>暂无独立分集，请先导入或新增。</p>}</aside>
      {editor?<fieldset disabled={busy} className="script-edit-fields">
        <div className="pf-row"><label>固定集号<input aria-label="固定集号" type="number" min={1} max={999} disabled={Boolean(editor.id)} value={editor.episode_no} onChange={e=>change({episode_no:Number(e.target.value)})}/></label><label className="pf-grow">本集标题<input aria-label="本集标题" value={editor.title} onChange={e=>change({title:e.target.value})}/></label></div>
        <label className="script-field">剧情文档 · {editor.plot.length} 字<textarea aria-label="剧情文档" rows={4} value={editor.plot} onChange={e=>change({plot:e.target.value})}/></label>
        <div className="pf-field"><div className="pf-label-row"><span>剧本文档（场景 / 动作 / 对白） · {editor.script.length} 字</span><button className="subtle-button" disabled={busy} onClick={()=>{const script=cleanMarkdown(editor.script),plot=cleanMarkdown(editor.plot);if(script===editor.script&&plot===editor.plot){setNotice('本集已无 Markdown 标记。');return}change({script,plot});setNotice('已清理 ** 与 # 等标记，请核对后点「保存本集文档」。')}}>清理 Markdown 标记</button></div><textarea aria-label="剧本文档" rows={10} value={editor.script} onChange={e=>change({script:e.target.value})}/></div>
        <label className="script-field">关联本集已保存分镜<select aria-label="关联本集分镜" value={editor.board_id??''} onChange={e=>change({board_id:e.target.value||null})}><option value="">未关联（导出时标为待生成）</option>{boards.map(b=><option key={b.id} value={b.id}>{b.title}</option>)}</select></label>
        <div className="pf-head pf-subhead"><h4>本集资产清单</h4><span className="pf-chip">{editor.asset_refs.length}/{data.assets.length}</span></div>
        <p className="pf-lead">勾选本集用到的资产；保存时锁定当前修订。不同集共用同一个固定编号。</p>
        {staleCount>0&&<div className="pf-row"><span className="pf-warn-text">{staleCount} 个资产引用落后于最新修订</span><button className="outline-button" disabled={busy} onClick={()=>void run(syncAllVersions)}>同步全部到最新修订</button></div>}
        {!data.assets.length&&<p>当前暂无资产，请在第3步建立角色、场景和道具。</p>}
        {data.assets.map(a=>{const ref=editor.asset_refs.find(r=>r.asset_id===a.id);return <div className="pf-asset-ref" key={a.id}><label><input type="checkbox" checked={Boolean(ref)} onChange={e=>change({asset_refs:e.target.checked?[...editor.asset_refs,{asset_id:a.id,version_no:a.version_no}]:editor.asset_refs.filter(r=>r.asset_id!==a.id)})}/>{a.fixed_code??'待分配编号'} · {typeNames[a.asset_type]??a.asset_type} · {a.name}（修订{a.version_no}）</label>{ref&&ref.version_no!==a.version_no&&<button className="outline-button" onClick={()=>change({asset_refs:editor.asset_refs.map(r=>r.asset_id===a.id?{...r,version_no:a.version_no}:r)})}>已选修订{ref.version_no} · 同步</button>}</div>})}
        <div className="pf-save-bar"><button className="primary-button" disabled={busy||!editor.title.trim()} onClick={()=>void run(save)}>{busy?'正在处理…':'保存本集文档'}</button><b className={dirty?'dirty':''}>{dirty?'尚有未保存修改':'本集已保存到本机'}</b>{notice&&<span className="pf-inline-note" role="status">{notice}</span>}</div>
      </fieldset>:<p>请从左侧选择一集。</p>}</div>
    </section>

    <section className="panel pf-section" id="pf-3">
      <div className="pf-head"><h3>3．独立资产与固定编号</h3><span className="pf-chip">{data.assets.length} 个资产</span></div>
      <p className="pf-lead">CH 角色 · SC 场景 · PR 道具。编号在项目内固定，发布新版本不会重新编号。</p>
      <div className="pf-form-grid"><label>类型<select aria-label="新资产类型" value={assetType} onChange={e=>setAssetType(e.target.value)}><option value="character">角色</option><option value="scene">场景</option><option value="prop">道具</option></select></label><label>名称<input aria-label="新资产名称" placeholder="例如：林知夏" value={assetName} onChange={e=>setAssetName(e.target.value)}/></label><label>说明<input aria-label="新资产说明" placeholder="外貌 / 布局 / 道具" value={assetSummary} onChange={e=>setAssetSummary(e.target.value)}/></label></div><div className="pf-row"><button className="outline-button" disabled={busy||!assetName.trim()} onClick={()=>void run(createAsset)}>建立资产并编号</button></div>
      <details className="pf-source"><summary>批量导入资产（一行一个：类型|名称|说明）</summary><p>类型可写中文，分隔符用竖线或 Tab；# 开头的行跳过。</p><textarea aria-label="批量资产" className="pf-text" rows={7} value={batchText} disabled={busy} onChange={e=>setBatchText(e.target.value)} placeholder={'角色|林知夏|约28岁女性，中长发及肩，浅色职业装搭配白衬衫\n场景|公司会议室|写字楼高层，整面落地窗，白天自然光\n道具|旧照片|手持尺寸实体照片，边缘泛旧'}/><div className="pf-row"><button className="primary-button" disabled={busy||!batchText.trim()} onClick={()=>void run(createAssetsBatch)}>批量建立并编号</button><button className="outline-button" disabled={busy||!batchText.trim()} onClick={()=>void run(async()=>{const rows=parseBatch();setNotice(`解析到 ${rows.length} 个资产：${rows.map(r=>`${typeNames[r.asset_type]}·${r.name}`).join('、')}（尚未写入）`)})}>只检查格式</button></div></details>
      {!data.assets.length&&<p>还没有资产。先建立角色、场景、道具，或在第 04 步从剧本提取。</p>}
      {data.assets.map(a=><div className="pf-asset-ref pf-asset-row" key={a.id}>
        <span className="pf-asset-main"><span className={`pf-asset-thumb${a.cover_url?'':' empty'}`}>{a.cover_url?<ZoomImage src={mediaSrc(a.cover_url)} alt={`${a.name}定妆图`}/>:a.asset_type==='audio'?<Mic2 size={13}/>:<ImageOff size={13}/>}</span><span>{a.fixed_code??'未编号'} · {typeNames[a.asset_type]??a.asset_type} · {a.name}</span>{!a.cover_url&&a.asset_type!=='audio'&&<span className="pf-chip wait">无定妆图</span>}{a.status==='locked'&&<span className="pf-chip">已锁定</span>}</span>
        <span className="pf-asset-ops">{!a.fixed_code&&<button className="outline-button" disabled={busy} onClick={()=>void run(()=>register(a.id))}>分配固定编号</button>}<button className="outline-button" disabled={busy} onClick={()=>setPortrait(p=>p===a.id?'':a.id)}>{portrait===a.id?'收起':'生成定妆图'}</button></span>
        {portrait===a.id&&<AssetPortraitRow assetId={a.id} locked={a.status==='locked'} onApplied={()=>void refresh().catch(()=>{})} onClose={()=>setPortrait('')}/>}
      </div>)}</section>

    <ProjectMediaPanel projectId={projectId} episodes={data.episodes}/>

    <section className="panel pf-section" id="pf-4">
      <div className="pf-head"><h3>4．发布统一版本</h3>{latest&&<span className="pf-chip ok">最近 {latest.version}</span>}</div>
      <p className="pf-lead">发布冻结当前已保存内容，生成 00–07 目录、每集独立剧本、分镜、资产总表、参考图与 SHA256 清单。缺失内容列为待复核。</p>
      <div className="pf-row"><label>项目版本号<input aria-label="项目版本号" value={version} onChange={e=>setVersion(e.target.value)} placeholder="1.0.0"/></label><button className="primary-button" disabled={busy||dirty||!data.episodes.length} onClick={()=>void run(publish)}>发布项目版本</button>{dirty&&<span className="pf-warn-text">请先保存本集修改</span>}</div>
      <details className="pf-source"><summary>发布包里有什么？导出选项（可选）</summary><p>00–07 统一目录里含每集独立剧本（含摘要与资产引用）、独立分镜、三类资产总表、本机参考图和 SHA256 清单。未选下面的选项时只导出文档。项目版本号与软件版本分别管理，旧版本不会被覆盖。</p>
        <label className="pf-overwrite"><input aria-label="导出合并审阅版" type="checkbox" checked={includeReview} onChange={e=>setIncludeReview(e.target.checked)} disabled={busy}/> 同时导出合并审阅版（只读汇总，不作为制作输入）</label>
        <label className="pf-overwrite"><input aria-label="包含制作媒体与成片" type="checkbox" checked={includeMedia} onChange={e=>setIncludeMedia(e.target.checked)} disabled={busy}/> 包含已关联并纳入交付的制作媒体与成片（文件缺失或变化会停止发布）</label></details>
      {!data.releases.length&&<p>还没有发布过版本。保存好所有分集后，填一个版本号点「发布项目版本」。</p>}
      {data.releases.map(r=>{const warns=r.manifest?.warnings??[];return <div className="pf-release" key={r.id}>
        <div className="pf-release-head"><b>v{r.version}</b><span className={`pf-chip ${r.status==='ready'?'ok':'wait'}`}>{r.status==='ready'?'已发布':'构建中'}</span><small>{new Date(r.created_at).toLocaleString()}</small></div>
        {warns.length>0&&<details className="pf-warnbox" open={warns.length<=3}><summary>{warns.length} 项待复核</summary><ul>{warns.map((w,i)=><li key={i}>{w}</li>)}</ul></details>}
        <div className="pf-row"><button className="outline-button" disabled={r.status!=='ready'} onClick={()=>download(`${base}/releases/${r.id}/download`)}>下载整个项目版本</button><button className="outline-button" disabled={!editor||!r.manifest?.episode_numbers.includes(editor.episode_no)} onClick={()=>{if(editor)download(`${base}/releases/${r.id}/episodes/${editor.episode_no}/download`)}}>导出当前选中一集</button></div>
        <details className="pf-hashbox"><summary>文件校验值</summary><small className="pf-hash">SHA256：{r.sha256||'构建完成后生成'}</small></details>
      </div>})}
    </section>
  </div>
}

type PortraitModel={id:string;label:string;available:boolean;reason:string;model?:string;needs_model?:boolean;kind?:'pipeline'|'ui'|'provider'|'planned';detail?:string}
type PortraitModels={local:PortraitModel[];cloud:PortraitModel[];default:string;default_size:string;comfy_note?:string}
type PortraitJob={id:string;url:string;angle_label:string}

/** 分集页第 3 节的行内生成入口。
 *
 * 和资产库那块面板共用同一套 /asset-portraits 接口，所以两边做的是同一件事：
 * 这里生成、点「设为定妆图」写的就是视觉资产库看到的那张卡。这里只出正面一张，
 * 多角度图组仍到资产库补——分集页是用来确认「有没有图」的，不是修图台。 */
function AssetPortraitRow({assetId,locked,onApplied,onClose}:{assetId:string;locked:boolean;onApplied:()=>void;onClose:()=>void}){
  const [models,setModels]=useState<PortraitModels|null>(null)
  const [mode,setMode]=useState<'local'|'cloud'>('local')
  const [modelId,setModelId]=useState('')
  const [cloudModel,setCloudModel]=useState('')
  const [confirmCloud,setConfirmCloud]=useState(false)
  const [thin,setThin]=useState(false)
  const [busy,setBusy]=useState(false)
  const [stale,setStale]=useState(false)
  const [error,setError]=useState('')
  const [done,setDone]=useState('')
  const [job,setJob]=useState<PortraitJob|null>(null)
  useEffect(()=>{void(async()=>{
    try{
      const data=await api<PortraitModels>('/api/v1/asset-portraits/models')
      setModels(data)
      const pick=data.default||''
      setModelId(pick)
      if(pick.startsWith('cloud:'))setMode('cloud')
    }catch(e){
      // 前端热部署、后端要重编 EXE：调不通时如实说缺什么，而不是报「生成失败」。
      if(e instanceof ApiError&&e.status===404){setStale(true);return}
      setError(e instanceof Error?e.message:'模型清单读取失败')
    }
    try{
      const d=await api<{asset:{summary?:string;attributes?:Record<string,unknown>}}>(`/api/v1/visual-assets/${encodeURIComponent(assetId)}`)
      const attrs=d.asset.attributes||{}
      // 提示词全靠这张卡的设定；只填了名字，出图等于抽卡，提前说清楚。
      setThin(!String(attrs.appearance??'').trim()&&!String(d.asset.summary??'').trim())
    }catch{/* 读不到卡不影响生成 */}
  })()},[assetId])
  const options=useMemo(()=>!models?[]:(mode==='local'?models.local:models.cloud),[models,mode])
  const chosen=options.find(x=>x.id===modelId)||options[0]
  useEffect(()=>{if(chosen&&chosen.id!==modelId)setModelId(chosen.id);if(chosen?.model&&!cloudModel)setCloudModel(chosen.model)},[chosen,modelId,cloudModel])
  const ready=Boolean(chosen?.available&&chosen.kind!=='planned'&&(mode==='local'||(confirmCloud&&(cloudModel.trim()||chosen?.model))))
  async function generate(){
    if(!ready)return
    setBusy(true);setError('');setDone('');setJob(null)
    try{
      const q=new URLSearchParams({angle:'front'})
      const text=await api<{prompt:string;negative:string}>(`/api/v1/asset-portraits/${encodeURIComponent(assetId)}/prompt?${q.toString()}`)
      const res=await api<{job:PortraitJob}>(`/api/v1/asset-portraits/${encodeURIComponent(assetId)}/generate`,{method:'POST',body:JSON.stringify({mode,model_id:chosen?.id||modelId,angle:'front',prompt:text.prompt,negative:text.negative,size:models?.default_size||'',cloud_model:cloudModel.trim(),confirm_cloud:confirmCloud,apply:'none'})})
      setJob(res.job)
    }catch(e){setError(e instanceof Error?e.message:'生成失败')}finally{setBusy(false)}
  }
  async function applyCover(){
    if(!job)return
    setBusy(true);setError('')
    try{
      const r=await api<{version_no:number}>(`/api/v1/asset-portraits/jobs/${encodeURIComponent(job.id)}/apply`,{method:'POST',body:JSON.stringify({apply:'cover',angle:'front'})})
      setDone(`已设为定妆图，资产升到 v${r.version_no}。本集资产引用若落后，到第 2 步点一次「同步全部资产到最新修订」。`)
      setJob(null);onApplied()
    }catch(e){setError(e instanceof Error?e.message:'写入资产失败')}finally{setBusy(false)}
  }
  if(stale)return <div className="pf-asset-portrait"><div className="analysis-message warn"><span>当前后端还没有「定妆图生成」接口。请在 80era-开始.cmd 里选 [a] 重建 80era-api.exe；重建前可继续到视觉资产库上传图片。</span></div><button className="subtle-button" onClick={onClose}>收起</button></div>
  return <div className="pf-asset-portrait">
    <div className="pf-row">
      <select aria-label="生成方式" value={mode} disabled={busy} onChange={e=>{setMode(e.target.value as 'local'|'cloud');setModelId('');setJob(null)}}><option value="local">本地（ComfyUI 工作流）</option><option value="cloud">云端（OpenAI 兼容）</option></select>
      <select aria-label="生成模型" value={modelId} disabled={busy} onChange={e=>{setModelId(e.target.value);const next=options.find(x=>x.id===e.target.value);if(next?.model)setCloudModel(next.model)}}>
        {options.length===0&&<option value="">未配置</option>}
        {options.map(o=><option key={o.id} value={o.id} disabled={!o.available}>{o.label}{o.detail&&o.kind!=='planned'?` · ${o.detail}`:''}{o.available?'':'（不可用）'}</option>)}
      </select>
      {mode==='cloud'&&<input aria-label="云端模型名" placeholder="云端模型名，如 gpt-image-1" value={cloudModel} disabled={busy} onChange={e=>setCloudModel(e.target.value)}/>}
      <button className="primary-button" disabled={busy||!ready} onClick={()=>void generate()}>{busy?<LoaderCircle size={13} className="spin"/>:<Sparkles size={13}/>}{busy?'生成中…':'生成定妆图'}</button>
      <button className="subtle-button" disabled={busy} onClick={onClose}>收起</button>
    </div>
    {mode==='cloud'&&<label className="pf-overwrite"><input type="checkbox" checked={confirmCloud} disabled={busy} onChange={e=>setConfirmCloud(e.target.checked)}/> 云端按次计费，确认这次会真实调用接口</label>}
    {chosen&&!chosen.available&&<small className="pf-asset-hint">{chosen.reason}</small>}
    {mode==='cloud'&&/^(gpt-4|gpt-3\.5|o1|o3|o4)/i.test(cloudModel.trim())&&!/image|dall/i.test(cloudModel)&&<small className="pf-asset-hint">{cloudModel.trim()} 是文本模型，出不了图；图像模型通常叫 gpt-image-1。</small>}
    {mode==='local'&&models?.comfy_note&&<small className="pf-asset-hint">{models.comfy_note}</small>}
    {!options.length&&<small className="pf-asset-hint">没有可用的生成方式：本地要 ComfyUI 文生图工作流，云端要在「本地 / 云端引擎」里配好接口地址与密钥。</small>}
    {thin&&<small className="pf-asset-hint">这张卡只有名字/说明，没填外观等设定——生成只能靠猜。建议先到视觉资产库补齐设定再回来生成。</small>}
    {locked&&<small className="pf-asset-hint">资产已锁定：可以生成预览，但不能写入。要换定妆图请先在资产库解锁。</small>}
    {error&&<div className="analysis-message warn"><span>{error}</span></div>}
    {done&&<div className="analysis-message"><span>{done}</span></div>}
    {job&&<div className="pf-portrait-result"><span className="pf-asset-thumb"><ZoomImage src={mediaSrc(job.url)} alt="生成的定妆图"/></span><span><button className="primary-button" disabled={busy||locked} onClick={()=>void applyCover()}>{locked?'已锁定':'设为定妆图'}</button><small>点图可放大看细节；不满意可重新生成；要按角度补图请到视觉资产库。</small></span></div>}
  </div>
}
