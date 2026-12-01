import { useEffect, useState } from 'react'
import { api } from './api'
import { Cpu, HardDrive, Activity, RefreshCw, Server, CheckCircle2, XCircle, AlertTriangle, Cloud, FolderSearch, Gauge, ShieldCheck } from 'lucide-react'

type Probe={id:string;name:string;status:'passed'|'failed'|'warning'|'pending';detail:string}
type Gpu={name:string;vram_total_mb:number;vram_used_mb:number;driver_version?:string;utilization_percent?:number}
type Model={id:string;name:string;mode:'local'|'cloud';requirement:string;status:'ready'|'missing'|'cloud'|'unknown';recommendation:string;path?:string}
export default function LocalAIEnvironment(){
 const [probes,setProbes]=useState<Probe[]>([
  {id:'gpu',name:'NVIDIA GPU',status:'pending',detail:'等待本地代理检测'},
  {id:'cuda',name:'CUDA / PyTorch',status:'pending',detail:'等待本地代理检测'},
  {id:'comfyui',name:'ComfyUI',status:'pending',detail:'等待本地代理检测'},
  {id:'python',name:'Python 环境',status:'pending',detail:'等待本地代理检测'},
  {id:'disk',name:'模型磁盘空间',status:'pending',detail:'等待本地代理检测'},
 ])
 const [gpu,setGpu]=useState<Gpu|null>(null)
 const [models,setModels]=useState<Model[]>([])
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('GPU、模型文件和本地服务状态由 Windows 本地代理读取；未连接代理时不会显示虚构检测结果。')
 const [comfyPath,setComfyPath]=useState('')
 const [modelRoot,setModelRoot]=useState('')
 const [saved,setSaved]=useState(false)
 useEffect(()=>{refresh()},[])
 async function refresh(){
  setBusy(true)
  try{
   const r=await api<any>('/api/v1/desktop/ai-environment/status')
   if(r.probes)setProbes(p=>p.map(x=>({...x,...(r.probes.find((y:Probe)=>y.id===x.id)||{})})))
   setGpu(r.gpu||null);setModels(r.models||[])
   if(r.comfyui_path)setComfyPath(r.comfyui_path)
   if(r.model_root)setModelRoot(r.model_root)
   setMessage(r.message||'已读取本地 AI 环境检测结果。')
  }catch(e){setMessage(e instanceof Error?e.message:'本地 AI 环境代理未连接。请启动 80era Desktop Agent。')}
  finally{setBusy(false)}
 }
 async function scan(){
  setBusy(true)
  try{
   const r=await api<any>('/api/v1/desktop/ai-environment/scan',{method:'POST',body:JSON.stringify({scan_gpu:true,scan_python:true,scan_comfyui:true,scan_models:true,comfyui_path:comfyPath||null,model_root:modelRoot||null,read_only:true})})
   if(r.probes)setProbes(p=>p.map(x=>({...x,...(r.probes.find((y:Probe)=>y.id===x.id)||{})})))
   setGpu(r.gpu||null);setModels(r.models||[])
   setMessage(r.message||'扫描完成。扫描仅读取环境和文件元数据，不会下载模型或更改系统配置。')
  }catch(e){setMessage(e instanceof Error?e.message:'环境扫描接口不可用；请部署 Windows 本地代理。')}
  finally{setBusy(false)}
 }
 async function savePaths(){
  setBusy(true);setSaved(false)
  try{await api('/api/v1/desktop/ai-environment/paths',{method:'PUT',body:JSON.stringify({comfyui_path:comfyPath,model_root:modelRoot})});setSaved(true);setMessage('路径配置已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'路径配置接口不可用。')}
  finally{setBusy(false)}
 }
 const statusIcon=(s:string)=>s==='passed'||s==='ready'?<CheckCircle2 size={13}/>:s==='failed'||s==='missing'?<XCircle size={13}/>:<AlertTriangle size={13}/>
 const fmt=(n?:number)=>n===undefined?'—':`${(n/1024).toFixed(1)} GB`
 return <div className="page local-ai-environment">
  <div className="page-title"><div><div className="eyebrow">LOCAL AI · HARDWARE & MODEL SCANNER</div><h1>本地 AI 模型环境检测中心</h1><p>检测 GPU、显存、CUDA、Python、ComfyUI 和模型文件，并为本地 / 云端执行提供依据。</p></div><button className="primary-button" onClick={scan} disabled={busy}><RefreshCw size={13}/> {busy?'扫描中':'扫描本机环境'}</button></div>
  <div className="local-ai-hero panel"><div className="local-ai-gpu-icon"><Cpu size={23}/></div><div className="local-ai-gpu-info"><b>{gpu?.name||'尚未检测到 GPU 信息'}</b><small>{gpu?`显存 ${fmt(gpu.vram_total_mb)} · 已使用 ${fmt(gpu.vram_used_mb)} · 驱动 ${gpu.driver_version||'未知'}`:'需要 Windows 本地代理和 NVIDIA 驱动支持'}</small>{gpu&&<div className="local-ai-vram"><span style={{width:`${Math.min(100,Math.max(0,gpu.vram_used_mb/gpu.vram_total_mb*100))}%`}}/></div>}</div><div className="local-ai-gpu-util">{gpu?.utilization_percent??'—'}<small>% GPU</small></div></div>
  <div className="local-ai-probes panel"><div className="editor-panel-heading"><div><b><Activity size={14}/> 环境检查</b><small>只读检测，不自动安装依赖</small></div><button className="outline-button" onClick={refresh} disabled={busy}>刷新</button></div>{probes.map(p=><div className="local-ai-probe" key={p.id}><span>{p.id==='gpu'?<Cpu size={14}/>:p.id==='disk'?<HardDrive size={14}/>:p.id==='comfyui'?<Server size={14}/>:<Gauge size={14}/>}</span><b>{p.name}</b><small>{p.detail}</small><em className={p.status}>{statusIcon(p.status)}{p.status==='passed'?'正常':p.status==='failed'?'异常':p.status==='warning'?'需注意':'待检测'}</em></div>)}</div>
  <section className="panel local-ai-models"><div className="editor-panel-heading"><div><b><FolderSearch size={14}/> 模型文件扫描与运行建议</b><small>模型是否可运行需结合量化、分辨率、帧数、卸载策略和显存余量判断</small></div></div>{models.length?models.map(m=><div className="local-ai-model" key={m.id}><div><b>{m.name}</b><small>{m.requirement}</small><p>{m.recommendation}</p>{m.path&&<code>{m.path}</code>}</div><span className={`local-ai-model-status ${m.status}`}>{statusIcon(m.status)}{m.status==='ready'?'已找到':m.status==='missing'?'缺少文件':m.status==='cloud'?'云端模型':'待检查'}</span></div>):<div className="local-ai-empty">尚无模型扫描结果。执行扫描后显示模型文件位置与建议。</div>}</section>
  <section className="panel local-ai-paths"><div className="editor-panel-heading"><div><b><HardDrive size={14}/> 本地路径配置</b><small>保存路径不会移动、删除或下载文件</small></div></div><label>ComfyUI 安装目录<input value={comfyPath} onChange={e=>setComfyPath(e.target.value)} placeholder="例如 D:\AI\ComfyUI"/></label><label>模型根目录<input value={modelRoot} onChange={e=>setModelRoot(e.target.value)} placeholder="例如 D:\AI\Models"/></label><button className="outline-button" onClick={savePaths} disabled={busy}>保存路径</button>{saved&&<small className="local-ai-saved">配置已保存</small>}</section>
  <div className="local-ai-note"><ShieldCheck size={14}/> 运行建议是资源规划提示，不是模型兼容性保证。任何生成前仍应由 ComfyUI 工作流检查模型版本、节点依赖和显存预算；云端任务须另行确认授权及费用。</div>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/>{message}</div>}
 </div>
}
