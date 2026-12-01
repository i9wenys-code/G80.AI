import { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import StageStrip from './StageStrip'
import { Workflow, Play, Pause, RotateCcw, CheckCircle2, Circle, Clock3, Cloud, HardDrive, Layers3, Settings2, AlertTriangle, LoaderCircle, ChevronRight, ListChecks, UserCheck, RefreshCw, History, ClipboardCheck, Download } from 'lucide-react'

type Step={id:string;name:string;description:string;module:string;enabled:boolean;requiresApproval:boolean;mode:'inherit'|'local'|'cloud';status:'pending'|'queued'|'running'|'succeeded'|'failed'|'skipped';taskId?:string;error?:string}
const blueprint=[
 ['story','小说解析与剧本策划','解析原文、人物关系、冲突与分集剧本','story'],
 ['storyboard','分集与分镜生成','生成场次、镜头、对白、景别和运镜','storyboards'],
 ['assets','角色与场景资产准备','检查角色参考图、服装、场景和道具资产','assets'],
 ['images','关键帧与图片生成','按分镜生成关键帧及场景图片','image'],
 ['videos','视频镜头生成','将关键帧和提示词提交视频模型','video'],
 ['voice','配音与口型同步','生成角色对白、旁白并关联口型任务','voice'],
 ['edit','剪辑与成片合成','调用时间轴工程及 FFmpeg 渲染','editor'],
 ['quality','质量审核','执行人物、连续性、音画和技术检查','quality'],
 ['publish','合规检查与交付包','整理授权台账、AI 标识和发布资料','publish']
] as const
const initialSteps=():Step[]=>blueprint.map(([id,name,description,module])=>({id,name,description,module,enabled:true,requiresApproval:['assets','quality','publish'].includes(id),mode:'inherit',status:'pending'}))
export default function ProductionStudio(){
 const [projectId,setProjectId]=useState('')
 const [projectName,setProjectName]=useState('80era 短剧项目')
 const [episode,setEpisode]=useState('第 01 集')
 const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('hybrid')
 const [steps,setSteps]=useState<Step[]>(initialSteps)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [run,setRun]=useState<any>(null)
 const [approvals,setApprovals]=useState<Record<string,boolean>>({})
 const [history,setHistory]=useState<any[]>([])
 const [historyBusy,setHistoryBusy]=useState(false)
 const [preflight,setPreflight]=useState<any>(null)
 const [preflightBusy,setPreflightBusy]=useState(false)
 const [pollBusy,setPollBusy]=useState(false)
 useEffect(()=>{loadHistory()},[])

 async function loadHistory(){
  setHistoryBusy(true)
  try{const r=await api<any>('/api/v1/production/runs?limit=20');setHistory(Array.isArray(r)?r:(r.items||[]))}
  catch(e){setMessage(e instanceof Error?e.message:'生产历史接口暂不可用。')}
  finally{setHistoryBusy(false)}
 }
 async function refreshRun(){
  const id=run?.run_id||run?.id
  if(!id){setMessage('当前没有可刷新的生产运行。');return}
  setPollBusy(true)
  try{
   const r=await api<any>(`/api/v1/production/runs/${encodeURIComponent(id)}`)
   setRun(r)
   if(Array.isArray(r.steps))setSteps(prev=>prev.map(s=>({...s,...(r.steps.find((x:any)=>x.step_id===s.id||x.id===s.id)||{})})))
   setMessage('已同步最新生产进度。')
   loadHistory()
  }catch(e){setMessage(e instanceof Error?e.message:'生产运行状态查询失败。')}
  finally{setPollBusy(false)}
 }
 async function runPreflight(){
  if(!projectName.trim()||!episode.trim()){setMessage('请填写项目名称和集数。');return}
  setPreflightBusy(true);setPreflight(null)
  try{
   const r=await api<any>('/api/v1/production/preflight',{method:'POST',body:JSON.stringify({project_id:projectId||null,project_name:projectName,episode_name:episode,execution_mode:mode,steps:enabled.map(s=>({step_id:s.id,module:s.module,execution_mode:s.mode==='inherit'?mode:s.mode,requires_approval:s.requiresApproval}))})})
   setPreflight(r);setMessage(r.ready===false?'预检发现阻塞项，请处理后再启动。':'预检已完成，请检查依赖和授权状态。')
  }catch(e){setMessage(e instanceof Error?e.message:'生产预检接口暂不可用；请部署后端依赖检查服务。')}
  finally{setPreflightBusy(false)}
 }
 function exportRunReport(){
  if(!run){setMessage('当前没有生产运行报告。');return}
  const report={project_name:projectName,episode,run,steps,exported_at:new Date().toISOString()}
  const blob=new Blob([JSON.stringify(report,null,2)],{type:'application/json'})
  const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='80era-production-run-report.json';a.click();URL.revokeObjectURL(url)
 }

 const completed=steps.filter(s=>s.status==='succeeded'||s.status==='skipped').length
 const enabled=steps.filter(s=>s.enabled)
 const progress=enabled.length?Math.round(completed/enabled.length*100):0
 const running=steps.some(s=>s.status==='running'||s.status==='queued')
 const update=(id:string,p:Partial<Step>)=>setSteps(prev=>prev.map(s=>s.id===id?{...s,...p}:s))
 async function start(){
  if(!projectName.trim()){setMessage('请填写项目名称。');return}
  if(!enabled.length){setMessage('请至少启用一个生产步骤。');return}
  setBusy(true);setMessage('')
  try{
   const r=await api<any>('/api/v1/production/runs',{method:'POST',body:JSON.stringify({project_id:projectId||null,project_name:projectName,episode_name:episode,execution_mode:mode,steps:enabled.map(s=>({step_id:s.id,module:s.module,execution_mode:s.mode==='inherit'?mode:s.mode,requires_approval:s.requiresApproval})),workflow_version:'80era_episode_v1'})})
   setRun(r);setMessage(r.run_id||r.id?'整集生产流程已创建。后续状态以任务中心和流程接口返回为准。':'流程提交已返回，请检查任务中心。');loadHistory()
   if(r.steps)setSteps(prev=>prev.map(s=>({...s,...(r.steps.find((x:any)=>x.step_id===s.id)||{})})))
  }catch{setMessage('生产流程 API 暂不可用。当前是流程编排前端；需部署后端工作流引擎后才能真正串联各模型和生产模块。')}
  finally{setBusy(false)}
 }
 async function control(action:'pause'|'resume'|'cancel'){
  const id=run?.run_id||run?.id
  if(!id){setMessage('尚未创建生产流程。');return}
  setBusy(true)
  try{const r=await api<any>(`/api/v1/production/runs/${encodeURIComponent(id)}/${action}`,{method:'POST'});setRun((p:any)=>({...p,...r}));setMessage(({pause:'流程暂停请求已提交。',resume:'流程恢复请求已提交。',cancel:'流程取消请求已提交。'} as any)[action])}
  catch{setMessage(`流程${action==='pause'?'暂停':action==='resume'?'恢复':'取消'}接口暂不可用。`)}
  finally{setBusy(false)}
 }
 async function approve(s:Step){
  const id=run?.run_id||run?.id
  if(!id){setMessage('请先启动生产流程。');return}
  setBusy(true)
  try{await api(`/api/v1/production/runs/${encodeURIComponent(id)}/steps/${encodeURIComponent(s.id)}/approve`,{method:'POST',body:JSON.stringify({approved:true})});setApprovals(p=>({...p,[s.id]:true}));setMessage(`已提交「${s.name}」人工审核通过。`)}
  catch{setMessage('人工审核接口暂不可用，请由后端实现审核节点状态流转。')}
  finally{setBusy(false)}
 }
 async function retry(s:Step){
  const id=run?.run_id||run?.id
  if(!id)return
  setBusy(true)
  try{await api(`/api/v1/production/runs/${encodeURIComponent(id)}/steps/${encodeURIComponent(s.id)}/retry`,{method:'POST'});update(s.id,{status:'queued',error:undefined});setMessage(`已提交步骤重试：${s.name}`)}
  catch{setMessage('步骤重试接口暂不可用。')}
  finally{setBusy(false)}
 }
 const statusLabel=(s:Step['status'])=>({pending:'待执行',queued:'排队中',running:'执行中',succeeded:'已完成',failed:'失败',skipped:'已跳过'}[s]||s)
 const statusIcon=(s:Step['status'])=>s==='succeeded'?<CheckCircle2 size={17}/>:s==='running'||s==='queued'?<LoaderCircle size={17} className="spin"/>:s==='failed'?<AlertTriangle size={17}/>:<Circle size={17}/>
 return <div className="page production-studio">
  <StageStrip stage="production" hint="批量生产前先完成试生产并核对结果；排队不等于出片。"/>
  <div className="page-title"><div><div className="eyebrow">END-TO-END PRODUCTION PIPELINE</div><h1>全流程自动化生产中心</h1><p>以整集为单位编排剧本、分镜、资产、图片、视频、配音、剪辑、审核和交付流程。</p></div><span className="video-status-tag"><Workflow size={14}/> 工作流编排</span></div>
  <div className="panel production-config"><div className="image-section-title"><Settings2 size={16}/><b>生产任务配置</b></div><div className="production-fields"><label>项目名称<input value={projectName} onChange={e=>setProjectName(e.target.value)}/></label><label>项目 ID（可选）<input value={projectId} onChange={e=>setProjectId(e.target.value)} placeholder="关联已有项目"/></label><label>生产集数<input value={episode} onChange={e=>setEpisode(e.target.value)}/></label><label>默认执行模式<select value={mode} onChange={e=>setMode(e.target.value as any)}><option value="local">本地优先</option><option value="cloud">云端</option><option value="hybrid">混合调度</option></select></label></div><div className="production-mode-note">{mode==='local'?<HardDrive size={14}/>:mode==='cloud'?<Cloud size={14}/>:<Layers3 size={14}/>} {mode==='local'?'优先使用本地已配置的模型和服务。':mode==='cloud'?'使用已配置的云端 Provider；上传前须完成数据授权。':'按步骤和 Provider 能力选择本地或云端；路由策略由后端执行。'}</div></div>
  <div className="production-overview"><div className="panel production-progress-card"><div><span>流程进度</span><b>{progress}%</b></div><div className="production-progress"><i style={{width:`${progress}%`}}/></div><small>{completed} / {enabled.length} 个启用步骤已完成</small></div><div className="panel production-progress-card"><span>运行状态</span><b className="production-state">{run?.status||'未启动'}</b><small>{run?.run_id||run?.id||'创建流程后生成运行编号'}</small></div></div>
  <div className="panel production-workflow"><div className="editor-panel-heading"><div><b>整集生产流程</b><small>可启用 / 禁用步骤、选择执行位置和人工审核节点</small></div><span>{enabled.length} 个步骤启用</span></div>
   <div className="production-step-list">{steps.map((s,i)=><div className={`production-step ${s.status}`} key={s.id}><div className="production-step-number">{String(i+1).padStart(2,'0')}</div><div className="production-step-icon">{statusIcon(s.status)}</div><div className="production-step-content"><div className="production-step-heading"><b>{s.name}</b><span className={`production-step-status ${s.status}`}>{statusLabel(s.status)}</span></div><p>{s.description}</p><div className="production-step-controls"><label><input type="checkbox" checked={s.enabled} onChange={e=>update(s.id,{enabled:e.target.checked})}/> 启用</label><label>执行位置<select value={s.mode} onChange={e=>update(s.id,{mode:e.target.value as any})}><option value="inherit">继承默认</option><option value="local">本地</option><option value="cloud">云端</option></select></label><label><input type="checkbox" checked={s.requiresApproval} onChange={e=>update(s.id,{requiresApproval:e.target.checked})}/> 人工审核</label>{s.status==='failed'&&<button className="text-link" onClick={()=>retry(s)} disabled={busy}><RotateCcw size={12}/> 重试步骤</button>}{s.requiresApproval&&s.status==='running'&&<button className="text-link" onClick={()=>approve(s)} disabled={busy||approvals[s.id]}><UserCheck size={12}/> {approvals[s.id]?'已提交审核':'审核通过'}</button>}</div>{s.error&&<small className="production-error">{s.error}</small>}</div><ChevronRight size={15} className="production-chevron"/></div>)}</div>
   <div className="production-actions"><div className="production-preflight-actions"><button className="outline-button" onClick={runPreflight} disabled={busy||preflightBusy}>{preflightBusy?<LoaderCircle size={13} className="spin"/>:<ClipboardCheck size={13}/>} 生产环境预检</button>{run&&<><button className="outline-button" onClick={refreshRun} disabled={pollBusy}><RefreshCw size={13}/> 刷新进度</button><button className="outline-button" onClick={exportRunReport}><Download size={13}/> 导出运行报告</button></>}</div><button className="outline-button" onClick={()=>{setSteps(initialSteps());setRun(null);setMessage('已重置本地流程配置。')}}><RotateCcw size={13}/> 重置流程配置</button><div>{run&&<><button className="outline-button" disabled={busy||!running} onClick={()=>control('pause')}><Pause size={13}/> 暂停</button><button className="outline-button" disabled={busy} onClick={()=>control('resume')}><Play size={13}/> 恢复</button></>}<button className="primary-button" onClick={start} disabled={busy}>{busy?<><LoaderCircle size={14} className="spin"/> 正在处理</>:<><Play size={14}/> 启动整集生产</>}</button></div></div>
   </div>
  {preflight&&<div className="panel production-preflight"><div className="editor-panel-heading"><b><ClipboardCheck size={14}/> 生产环境预检结果</b><span>{preflight.ready===false?'存在阻塞项':'已返回检查结果'}</span></div>{(preflight.checks||preflight.items||[]).map((x:any,i:number)=><div className="production-preflight-row" key={i}><b>{x.name||x.check||`检查项 ${i+1}`}</b><span className={x.status==='failed'||x.ok===false?'bad':'good'}>{x.status||(x.ok===false?'未通过':'通过')}</span><small>{x.detail||x.message||''}</small></div>)}</div>}
  <div className="panel production-history"><div className="editor-panel-heading"><div><b><History size={14}/> 最近生产记录</b><small>从后端读取已持久化的整集生产运行</small></div><button className="outline-button" onClick={loadHistory} disabled={historyBusy}><RefreshCw size={12}/> 刷新记录</button></div>{history.length?history.map((h:any,i:number)=><button className="production-history-row" key={h.run_id||h.id||i} onClick={async()=>{const id=h.run_id||h.id;if(!id)return;setPollBusy(true);try{const r=await api<any>(`/api/v1/production/runs/${encodeURIComponent(id)}`);setRun(r);if(Array.isArray(r.steps))setSteps(prev=>prev.map(s=>({...s,...(r.steps.find((x:any)=>x.step_id===s.id||x.id===s.id)||{})})));setProjectName(r.project_name||projectName);setEpisode(r.episode_name||episode);setMessage('已载入历史生产运行。')}catch(e){setMessage(e instanceof Error?e.message:'无法载入该生产记录。')}finally{setPollBusy(false)}}}><span><b>{h.project_name||'未命名项目'}</b><small>{h.episode_name||''} · {h.run_id||h.id}</small></span><strong>{h.status||'unknown'}</strong></button>):<div className="quality-empty-small">暂无生产记录，或后端历史接口尚未接通。</div>}</div>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/><span>{message}</span></div>}
  <div className="production-footnote"><ListChecks size={14}/> 本工作台负责流程配置与 API 编排。真实自动化需要后端持久化工作流、各模块 Provider 适配器、任务状态事件、人工审批和失败恢复能力。流程不会因前端显示“已启动”就被视为已完成。</div>
 </div>
}
