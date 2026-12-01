import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from './api'
import { Workflow, Plus, RefreshCw, ExternalLink, CheckCircle2, Circle, LoaderCircle, AlertTriangle, Play } from 'lucide-react'

type Stage={id:string;name:string;module:string;required:string[];status:string;artifacts:Record<string,any>;notes:string;task_id?:string;task_type?:string}
type Pipeline={pipeline_id:string;project_name:string;episode_name:string;execution_mode:string;status:string;source_text:string;stages:Stage[];note?:string}
const labels:Record<string,string>={pending:'待处理',ready:'可开始',running:'进行中',completed:'已完成',blocked:'已阻塞'}
export default function EpisodePipelineStudio(){
 const [project,setProject]=useState('80era 短剧项目')
 const [episode,setEpisode]=useState('第 01 集')
 const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('local')
 const [source,setSource]=useState('')
 const [pipeline,setPipeline]=useState<Pipeline|null>(null)
 const [history,setHistory]=useState<Pipeline[]>([])
 const [active,setActive]=useState('')
 const [artifacts,setArtifacts]=useState('{}')
 const [notes,setNotes]=useState('')
 const [taskPayload,setTaskPayload]=useState('{}')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 async function loadHistory(){
  try{const r=await api<any>('/api/v1/episode-pipelines?limit=30');setHistory(r.items||[])}catch{}
 }
 useEffect(()=>{loadHistory()},[])
 async function create(){
  if(!source.trim()){setMessage('请先粘贴小说原文或剧本内容。');return}
  setBusy(true);setMessage('')
  try{const r=await api<Pipeline>('/api/v1/episode-pipelines',{method:'POST',body:JSON.stringify({project_name:project,episode_name:episode,execution_mode:mode,source_text:source})});setPipeline(r);setActive(r.stages[0].id);setArtifacts('{}');setNotes('');setTaskPayload('{}');setMessage('整集生产流程已创建。第一阶段已就绪。');loadHistory()}
  catch(e){setMessage(e instanceof Error?e.message:'创建流程失败。')}
  finally{setBusy(false)}
 }
 async function refresh(id=pipeline?.pipeline_id){
  if(!id)return
  setBusy(true)
  try{const r=await api<Pipeline>(`/api/v1/episode-pipelines/${id}`);setPipeline(r);setMessage('流程状态已刷新。')}
  catch(e){setMessage(e instanceof Error?e.message:'读取流程失败。')}
  finally{setBusy(false)}
 }
 async function dispatchStage(stage:Stage){
  if(!pipeline)return
  let payload:any
  try{payload=JSON.parse(taskPayload)}catch{setMessage('任务负载必须是有效 JSON。');return}
  setBusy(true);setMessage('')
  try{
   const r=await api<any>(`/api/v1/episode-pipelines/${pipeline.pipeline_id}/stages/${stage.id}/dispatch`,{method:'POST',body:JSON.stringify({payload})})
   await refresh(pipeline.pipeline_id);setMessage(`已提交本地任务 ${r.task_id}，Worker 完成后会自动回写阶段产物。`)
  }catch(e){setMessage(e instanceof Error?e.message:'任务派发失败。')}
  finally{setBusy(false)}
 }
 async function stageAction(stage:Stage,action:'start'|'complete'){
  if(!pipeline)return
  setBusy(true);setMessage('')
  try{
   let body:any={action}
   if(action==='complete'){
    try{body.artifacts=JSON.parse(artifacts)}catch{setMessage('产物引用必须是有效 JSON。');setBusy(false);return}
    body.notes=notes
   }
   const r=await api<Pipeline>(`/api/v1/episode-pipelines/${pipeline.pipeline_id}/stages/${stage.id}`,{method:'PUT',body:JSON.stringify(body)})
   setPipeline(r);setMessage(action==='start'?'阶段已启动。':'阶段已验收，下一阶段已解锁。');loadHistory()
  }catch(e){setMessage(e instanceof Error?e.message:'阶段更新失败。')}
  finally{setBusy(false)}
 }
 const current=pipeline?.stages.find(x=>x.id===active)
 const completed=pipeline?.stages.filter(x=>x.status==='completed').length||0
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">END-TO-END EPISODE PIPELINE</div><h1>整集端到端生产中心</h1><p>以单集为单位串联剧本、分镜、资产、图片、视频、配音、剪辑、审核与发布；每个环节通过真实产物引用验收后才解锁下一环节。</p></div></div>
  <div className="panel" style={{padding:20,marginBottom:16}}>
   <h3 style={{marginTop:0}}>创建整集生产任务</h3>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:12}}>
    <label>项目名称<input value={project} onChange={e=>setProject(e.target.value)}/></label>
    <label>集数<input value={episode} onChange={e=>setEpisode(e.target.value)}/></label>
    <label>执行模式<select value={mode} onChange={e=>setMode(e.target.value as any)}><option value="local">本地优先</option><option value="cloud">云端</option><option value="hybrid">混合</option></select></label>
   </div>
   <label style={{display:'block',marginTop:12}}>小说原文 / 剧本<textarea rows={5} value={source} onChange={e=>setSource(e.target.value)} placeholder="粘贴本集小说原文或已有剧本。创建后将作为第一阶段输入保存。"/></label>
   <button className="primary-button" disabled={busy} onClick={create} style={{marginTop:12}}><Plus size={14}/> 创建整集流程</button>
  </div>
  <div className="panel" style={{padding:20,marginBottom:16}}>
   <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:12,flexWrap:'wrap'}}><h3 style={{margin:0}}>生产流程进度</h3><button className="outline-button" onClick={()=>refresh()} disabled={!pipeline||busy}><RefreshCw size={13}/> 刷新</button></div>
   {!pipeline?<p className="muted">创建流程后，这里会显示九个生产阶段及其验收状态。</p>:<>
    <p><b>{pipeline.project_name}</b> · {pipeline.episode_name} · {pipeline.execution_mode} · {pipeline.status}</p>
    <div style={{height:8,background:'var(--border)',borderRadius:8,overflow:'hidden'}}><div style={{height:'100%',width:`${completed/pipeline.stages.length*100}%`,background:'var(--accent,#7666e8)'}}/></div>
    <small>{completed} / {pipeline.stages.length} 个阶段已验收</small>
    <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(220px,1fr))',gap:10,marginTop:16}}>
     {pipeline.stages.map((st,i)=><button key={st.id} onClick={()=>{setActive(st.id);setArtifacts(JSON.stringify(st.artifacts||{},null,2));setNotes(st.notes||'');setTaskPayload(st.id==='voice'?JSON.stringify({text:'请填写本集角色对白',voice_id:'C:/path/to/voice.onnx'},null,2):st.id==='edit'?JSON.stringify({timeline:{clips:[]},output:{aspect_ratio:'9:16',resolution:'1080p',fps:24}},null,2):'{}')}} className="outline-button" style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:12,textAlign:'left',borderColor:active===st.id?'var(--accent,#7666e8)':undefined}}>
      <span><b>{String(i+1).padStart(2,'0')} · {st.name}</b><small style={{display:'block',opacity:.7}}>{labels[st.status]||st.status}</small></span>
      {st.status==='completed'?<CheckCircle2 size={17}/>:st.status==='running'?<LoaderCircle size={17}/>:<Circle size={17}/>}
     </button>)}
    </div>
   </>}
  </div>
  {current&&pipeline&&<div className="panel" style={{padding:20,marginBottom:16}}>
   <div style={{display:'flex',justifyContent:'space-between',gap:12,flexWrap:'wrap'}}><div><h3 style={{margin:'0 0 6px'}}>{current.name}</h3><small>阶段状态：{labels[current.status]||current.status}</small></div><Link className="outline-button" to={current.module} style={{textDecoration:'none',display:'inline-flex',alignItems:'center',gap:6}}>打开专业模块 <ExternalLink size={13}/></Link></div>
   <p>在专业模块完成实际工作后，将真实产物 ID、文件引用或工程 ID 登记在下面。只有满足必需产物，系统才允许验收并解锁下一阶段。</p>
   <small>必需产物字段：{current.required.join('、')}</small>
   {(['images','videos','voice','edit'].includes(current.id))&&<div style={{marginTop:14,padding:14,border:'1px solid var(--border)',borderRadius:12}}><b>本地 Worker 任务派发</b><p className="muted">图片/视频阶段需要 ComfyUI API workflow；配音需要 Piper 文本与音色模型；剪辑需要有效媒体 ID 时间轴。任务成功后系统自动登记执行结果并解锁下一阶段。</p><label style={{display:'block'}}>任务负载 JSON<textarea rows={7} value={taskPayload} onChange={e=>setTaskPayload(e.target.value)} style={{fontFamily:'monospace'}}/></label><button className="primary-button" disabled={busy||!['ready','running'].includes(current.status)} onClick={()=>dispatchStage(current)} style={{marginTop:10}}><Play size={13}/>提交本地 Worker</button>{current.task_id&&<small style={{display:'block',marginTop:8}}>最近任务：{current.task_id} · {current.task_type||''}</small>}</div>}
   <label style={{display:'block',marginTop:12}}>产物引用 JSON<textarea rows={4} value={artifacts} onChange={e=>setArtifacts(e.target.value)} placeholder='例如：{"storyboard_ref":"真实分镜ID"}'/></label>
   <label style={{display:'block',marginTop:12}}>交接备注<textarea rows={2} value={notes} onChange={e=>setNotes(e.target.value)}/></label>
   <div style={{display:'flex',gap:8,marginTop:12,flexWrap:'wrap'}}>
    {current.status!=='running'&&current.status!=='completed'&&<button className="primary-button" disabled={busy} onClick={()=>stageAction(current,'start')}><Play size={13}/> 开始阶段</button>}
    {current.status!=='completed'&&<button className="primary-button" disabled={busy||!['running','ready'].includes(current.status)} onClick={()=>stageAction(current,'complete')}><CheckCircle2 size={13}/> 验收并解锁下一阶段</button>}
    {current.status==='completed'&&<span className="success-text"><CheckCircle2 size={14}/> 已完成并留存产物引用</span>}
   </div>
  </div>}
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/>{message}</div>}
  <div className="panel" style={{padding:20}}>
   <h3 style={{marginTop:0}}>历史整集任务</h3>
   {history.length?history.map(x=><button key={x.pipeline_id} className="outline-button" style={{display:'flex',width:'100%',justifyContent:'space-between',marginBottom:8}} onClick={()=>{setPipeline(x);setActive(x.stages.find(s=>s.status!=='completed')?.id||x.stages[0].id);setArtifacts('{}');setNotes('');setTaskPayload('{}')}}><span>{x.project_name} · {x.episode_name}</span><small>{x.status} · {x.stages.filter(s=>s.status==='completed').length}/9</small></button>):<small>暂无历史任务</small>}
  </div>
  <p className="muted" style={{marginTop:12}}><AlertTriangle size={13}/> 本中心提供流程门禁和模块交接，不会伪称九个环节已由 AI 自动执行。模型生成、剪辑和审核仍由各专业模块与已配置的本地/云端 Provider 实际完成。</p>
 </div>
}
