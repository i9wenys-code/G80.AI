import { useEffect, useState } from 'react'
import { api, Project } from './api'
import { Layers3, Plus, RefreshCw, CheckCircle2, Clock3, AlertTriangle, FolderKanban } from 'lucide-react'

type Pipeline={pipeline_id:string;project_name:string;episode_name:string;status:string;stages:{status:string}[]}
type BatchResult={project_name:string;created_count:number;items:{pipeline_id:string;episode_name:string;status:string;completed_stages:number;total_stages:number}[]}
export default function BatchProductionStudio(){
 const [projects,setProjects]=useState<Project[]>([])
 const [history,setHistory]=useState<Pipeline[]>([])
 const [project,setProject]=useState('')
 const [count,setCount]=useState(5)
 const [start,setStart]=useState(1)
 const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('local')
 const [source,setSource]=useState('')
 const [batch,setBatch]=useState<BatchResult|null>(null)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 async function load(){
  try{const [p,h]=await Promise.all([api<{items:Project[]}>('/api/v1/projects'),api<{items:Pipeline[]}>('/api/v1/episode-pipelines?limit=100')]);setProjects(p.items||[]);setHistory(h.items||[])}catch(e){setMessage(e instanceof Error?e.message:'读取项目或生产记录失败。')}
 }
 useEffect(()=>{load()},[])
 async function createBatch(){
  if(!project.trim()||!source.trim()){setMessage('请填写项目名称和本批次剧本/原文。');return}
  setBusy(true);setMessage('')
  try{
   const r=await api<BatchResult>('/api/v1/episode-pipelines/batch',{method:'POST',body:JSON.stringify({project_name:project,episode_prefix:'第',start_episode:start,count,execution_mode:mode,source_text:source})})
   setBatch(r);setMessage(`已建立 ${r.created_count} 集生产流程。各集第一阶段已就绪。`);await load()
  }catch(e){setMessage(e instanceof Error?e.message:'批量创建失败。')}
  finally{setBusy(false)}
 }
 const episodes=history.filter(x=>x.project_name===project)
 const complete=episodes.filter(x=>x.status==='completed').length
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">MULTI-PROJECT & BATCH PRODUCTION</div><h1>多项目与批量生产中心</h1><p>按项目管理多集生产任务，批量创建分集流程，查看每集九大阶段的进度与阻塞状态。</p></div></div>
  <div className="panel" style={{padding:20,marginBottom:16}}>
   <h3 style={{marginTop:0}}>批量创建分集任务</h3>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(170px,1fr))',gap:12}}>
    <label>项目名称<select value={project} onChange={e=>setProject(e.target.value)}><option value="">选择已有项目…</option>{projects.map(p=><option key={p.id} value={p.name}>{p.name}</option>)}</select></label>
    <label>起始集数<input type="number" min={1} max={10000} value={start} onChange={e=>setStart(Math.max(1,Number(e.target.value)||1))}/></label>
    <label>批量集数（最多 100）<input type="number" min={1} max={100} value={count} onChange={e=>setCount(Math.min(100,Math.max(1,Number(e.target.value)||1)))}/></label>
    <label>执行模式<select value={mode} onChange={e=>setMode(e.target.value as any)}><option value="local">本地优先</option><option value="cloud">云端</option><option value="hybrid">混合</option></select></label>
   </div>
   <label style={{display:'block',marginTop:12}}>本批次原文 / 剧本<textarea rows={5} value={source} onChange={e=>setSource(e.target.value)} placeholder="输入本批次使用的原文或剧本内容。若每集内容不同，建议逐集在整集生产中心创建。"/></label>
   <button className="primary-button" disabled={busy||!project} onClick={createBatch} style={{marginTop:12}}><Plus size={14}/> 创建 {count} 集生产流程</button>
  </div>
  {batch&&<div className="panel" style={{padding:20,marginBottom:16}}>
   <h3 style={{marginTop:0}}><CheckCircle2 size={16}/> 批次创建结果</h3><p>{batch.project_name} · 已建立 {batch.created_count} 集</p>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(140px,1fr))',gap:8}}>{batch.items.map(x=><div key={x.pipeline_id} className="stat-card"><b>{x.episode_name}</b><small>{x.status} · {x.completed_stages}/{x.total_stages}</small></div>)}</div>
  </div>}
  <div className="panel" style={{padding:20,marginBottom:16}}>
   <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:10}}><h3 style={{margin:0}}>项目生产概况</h3><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={13}/> 刷新</button></div>
   {projects.length===0?<p className="muted">当前没有真实项目，请先到「项目管理」创建项目。</p>:<div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(220px,1fr))',gap:12,marginTop:14}}>
    {projects.map(p=>{const list=history.filter(x=>x.project_name===p.name);const done=list.filter(x=>x.status==='completed').length;const blocked=list.filter(x=>x.status==='blocked').length;return <button key={p.id} className="outline-button" onClick={()=>setProject(p.name)} style={{padding:14,textAlign:'left',display:'block'}}><div style={{display:'flex',gap:8,alignItems:'center'}}><FolderKanban size={16}/><b>{p.name}</b></div><p style={{margin:'10px 0 4px'}}>{list.length} 集生产任务</p><small>{done} 集完成 · {blocked} 集阻塞</small></button>})}
   </div>}
  </div>
  <div className="panel" style={{padding:20}}>
   <h3 style={{marginTop:0}}>当前项目分集进度 {project&&`· ${project}`}</h3>
   {!project?<p className="muted">选择项目后查看该项目的分集进度。</p>:episodes.length===0?<p className="muted">该项目暂无整集生产记录。</p>:<div style={{display:'grid',gap:8}}>{episodes.map(x=>{const done=x.stages.filter(s=>s.status==='completed').length;return <div key={x.pipeline_id} style={{display:'grid',gridTemplateColumns:'minmax(90px,1fr) minmax(120px,2fr) auto',gap:12,alignItems:'center',padding:'10px 0',borderBottom:'1px solid var(--border)'}}><b>{x.episode_name}</b><div><div style={{height:7,background:'var(--border)',borderRadius:8,overflow:'hidden'}}><div style={{height:'100%',width:`${done/9*100}%`,background:'var(--accent,#7666e8)'}}/></div><small>{done}/9 阶段验收</small></div><small>{x.status==='completed'?'已完成':x.status==='blocked'?'已阻塞':'制作中'}</small></div>})}</div>}
  </div>
  {message&&<div className="analysis-message warn" style={{marginTop:12}}><AlertTriangle size={14}/>{message}</div>}
  <p className="muted" style={{marginTop:12}}><Clock3 size={13}/> 本版提供多项目统计与批量分集流程创建。批量创建不会自动提交模型推理任务；每集仍需进入专业模块完成生成、剪辑与审核。云端/混合模式仅记录执行意图，实际云端 Provider 适配仍需单独配置和验收。</p>
 </div>
}
