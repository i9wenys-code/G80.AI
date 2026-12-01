import { useEffect, useState } from 'react'
import { api } from './api'
import { Cloud, Cpu, RefreshCw, ShieldCheck, Workflow, AlertTriangle, CheckCircle2, Save } from 'lucide-react'
type Model={id:string;provider_id:string;name:string;modality:string;execution_mode:string;adapter:string;workflow_path?:string;description:string}
type Provider={id:string;name:string;execution_mode:string;credential_configured:boolean;health_status:string}
export default function ModelOrchestration(){
 const [models,setModels]=useState<Model[]>([])
 const [providers,setProviders]=useState<Provider[]>([])
 const [selected,setSelected]=useState('')
 const [workflow,setWorkflow]=useState('')
 const [mode,setMode]=useState('local')
 const [message,setMessage]=useState('选择模型后检查其执行条件。云端模型目前仅登记配置状态，不会发起计费请求。')
 const [busy,setBusy]=useState(false)
 const [probeResult,setProbeResult]=useState<Record<string,any>>({})
 const [recommendModality,setRecommendModality]=useState('image')
 const [recommendations,setRecommendations]=useState<any[]>([])
 async function load(){
  setBusy(true)
  try{
   const [m,p]=await Promise.all([api<any>('/api/v1/models'),api<any>('/api/v1/providers/status')])
   setModels(m.items||[]);setProviders(p.items||[])
   if(!selected&&m.items?.length)setSelected(m.items[0].id)
   setMessage('模型注册表和 Provider 环境变量状态已刷新。')
  }catch(e){setMessage(e instanceof Error?e.message:'无法连接模型注册中心。')}
  finally{setBusy(false)}
 }
 useEffect(()=>{load()},[])
 const current=models.find(m=>m.id===selected)
 async function probeProvider(providerId:string){
  setBusy(true)
  try{const r=await api<any>(`/api/v1/providers/${encodeURIComponent(providerId)}/probe`,{method:'POST',body:JSON.stringify({})});setProbeResult(v=>({...v,[providerId]:r}));setMessage(r.reachable?`${providerId} 已连通。`:r.reason||r.status);await load()}
  catch(e){setMessage(e instanceof Error?e.message:'Provider 探测失败。')}
  finally{setBusy(false)}
 }
 async function recommend(){
  setBusy(true)
  try{const r=await api<any>('/api/v1/models/recommend',{method:'POST',body:JSON.stringify({modality:recommendModality,preferred_mode:mode})});setRecommendations(r.items||[]);setMessage(r.note||'模型候选已生成。')}
  catch(e){setMessage(e instanceof Error?e.message:'模型推荐失败。')}
  finally{setBusy(false)}
 }
 async function checkRoute(){
  if(!selected)return
  setBusy(true)
  try{const r=await api<any>('/api/v1/models/route',{method:'POST',body:JSON.stringify({model_id:selected,execution_mode:mode})});setMessage(`${r.status}：${r.reason||'模型满足本地任务路由条件。'}`)}
  catch(e){setMessage(e instanceof Error?e.message:'模型路由检查失败。')}
  finally{setBusy(false)}
 }
 async function saveWorkflow(){
  if(!selected)return
  let parsed:any
  try{parsed=JSON.parse(workflow)}catch{setMessage('工作流 JSON 格式无效。');return}
  setBusy(true)
  try{await api(`/api/v1/models/${encodeURIComponent(selected)}/workflow`,{method:'POST',body:JSON.stringify({workflow:parsed})});setMessage('ComfyUI API 格式工作流已保存到本地模型配置。');await load()}
  catch(e){setMessage(e instanceof Error?e.message:'工作流保存失败。')}
  finally{setBusy(false)}
 }
 return <div className="page model-orchestration">
  <div className="page-title"><div><div className="eyebrow">MODEL REGISTRY · LOCAL / CLOUD ROUTING</div><h1>多模型统一调度中心</h1><p>统一登记本地 ComfyUI 工作流和云端 Provider，安全探测连接，并按任务类型推荐候选模型。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={13}/> 刷新</button></div>
  <div className="model-provider-grid">{providers.map(p=><div className="panel model-provider" key={p.id}><div>{p.execution_mode==='local'?<Cpu size={15}/>:<Cloud size={15}/>}<b>{p.name}</b></div><span className={p.credential_configured?'configured':'not-configured'}>{p.credential_configured?'环境变量已配置':'未配置凭据'}</span><small>{p.id} · {p.health_status}</small><button className="outline-button" onClick={()=>probeProvider(p.id)} disabled={busy}>安全探测</button>{probeResult[p.id]&&<small>{probeResult[p.id].reachable?'连接成功':probeResult[p.id].status}</small>}</div>)}</div>
  <section className="panel model-registry">
   <div className="editor-panel-heading"><div><b>任务模型推荐</b><small>按任务类型和本地/云端偏好筛选候选模型；不会自动发起推理。</small></div></div>
   <div className="model-route-controls"><label>任务类型<select value={recommendModality} onChange={e=>setRecommendModality(e.target.value)}><option value="image">图片</option><option value="video">视频</option><option value="audio">音频</option><option value="text">文本</option></select></label><button className="outline-button" onClick={recommend} disabled={busy}>推荐候选模型</button></div>
   {recommendations.map(m=><div className="model-row" key={m.id}><span><b>{m.name}</b><small>{m.provider_id} · {m.execution_mode} · {m.readiness_note}</small></span><em>{m.route_ready?'条件满足':'待配置'}</em></div>)}
  </section>
  <section className="panel model-registry"><div className="editor-panel-heading"><div><b><Workflow size={14}/> 模型注册表</b><small>模型目录是配置清单；登记不代表模型文件已安装或远端 API 已验证。</small></div></div>{models.map(m=><button className={`model-row ${selected===m.id?'selected':''}`} key={m.id} onClick={()=>setSelected(m.id)}><span><b>{m.name}</b><small>{m.id} · {m.provider_id} · {m.modality}</small></span><em>{m.execution_mode==='local'?'本地':'云端'}</em></button>)}</section>
  {current&&<section className="panel model-detail"><b>{current.name}</b><p>{current.description}</p><div className="model-route-controls"><label>执行模式<select value={mode} onChange={e=>setMode(e.target.value)}><option value="local">本地</option><option value="cloud">云端</option><option value="hybrid">混合</option></select></label><button className="primary-button" onClick={checkRoute} disabled={busy}>检查路由条件</button></div>{current.adapter==='comfyui'&&<div className="model-workflow"><label>ComfyUI API-format 工作流 JSON</label><textarea value={workflow} onChange={e=>setWorkflow(e.target.value)} placeholder='粘贴从 ComfyUI 导出的 API 格式 workflow JSON' rows={9}/><button className="outline-button" onClick={saveWorkflow} disabled={busy||!workflow.trim()}><Save size={12}/> 保存本地工作流模板</button></div>}</section>}
  <div className="model-safety"><ShieldCheck size={14}/> API Key 只从 Windows 环境变量读取，不会由此页面回显或保存。ComfyUI 使用 /system_stats 做只读探测；云端仅检查凭据配置，不发起计费 API 请求。</div>
  <div className="model-message"><AlertTriangle size={14}/>{message}</div>
 </div>
}
