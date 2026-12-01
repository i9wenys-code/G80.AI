import {useEffect,useState} from 'react'
import {api} from './api'
import {RefreshCw,Save,Layers3,Cpu,HardDrive,Activity,ShieldCheck} from 'lucide-react'
type Status={scheduler:{enabled:boolean;max_workers:number;max_gpu_concurrent:number;max_cpu_concurrent:number};counts:Record<string,number>}
export default function ConcurrencyStudio(){
 const [data,setData]=useState<Status|null>(null)
 const [enabled,setEnabled]=useState(true)
 const [workers,setWorkers]=useState(3)
 const [gpu,setGpu]=useState(1)
 const [cpu,setCpu]=useState(2)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 async function load(){setBusy(true);try{const r=await api<Status>('/api/v1/concurrency/status');setData(r);setEnabled(r.scheduler.enabled);setWorkers(r.scheduler.max_workers);setGpu(r.scheduler.max_gpu_concurrent);setCpu(r.scheduler.max_cpu_concurrent)}catch(e){setMessage(e instanceof Error?e.message:'并发状态读取失败。')}finally{setBusy(false)}}
 useEffect(()=>{load()},[])
 async function save(){setBusy(true);try{await api('/api/v1/concurrency/config',{method:'PUT',body:JSON.stringify({enabled,max_workers:workers,max_gpu_concurrent:gpu,max_cpu_concurrent:cpu})});setMessage('并发调度策略已保存。');await load()}catch(e){setMessage(e instanceof Error?e.message:'保存失败，请检查并发数量关系。')}finally{setBusy(false)}}
 const count=(type:string,status:string)=>data?.counts[`${type}:${status}`]||0
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">PARALLEL MODEL EXECUTION</div><h1>多模型并发生成中心</h1><p>为 GPU 推理与 CPU/媒体处理设置独立并发上限，让图片、视频、配音和剪辑任务协同执行。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={14}/>刷新</button></div>
  <div className="model-provider-grid" style={{marginBottom:16}}>
   <div className="stat-card"><b>{count('comfyui_workflow','running')}</b><small>GPU 推理运行中</small></div>
   <div className="stat-card"><b>{count('comfyui_workflow','queued')}</b><small>GPU 推理排队</small></div>
   <div className="stat-card"><b>{count('ffmpeg_render','running')+count('piper_tts','running')}</b><small>媒体 / 配音运行中</small></div>
   <div className="stat-card"><b>{count('ffmpeg_render','queued')+count('piper_tts','queued')}</b><small>媒体 / 配音排队</small></div>
  </div>
  <div className="panel" style={{padding:20}}>
   <h3 style={{marginTop:0}}>并发策略</h3>
   <label style={{display:'flex',alignItems:'center',gap:8,marginBottom:14}}><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>启用资源分类并发限制</label>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:14}}>
    <label>Worker 最大任务数<input type="number" min={1} max={16} value={workers} onChange={e=>setWorkers(Number(e.target.value))}/><small className="muted">所有正在执行的任务总数上限</small></label>
    <label>GPU 推理并发数<input type="number" min={1} max={4} value={gpu} onChange={e=>setGpu(Number(e.target.value))}/><small className="muted">ComfyUI 工作流任务</small></label>
    <label>CPU / 媒体并发数<input type="number" min={1} max={12} value={cpu} onChange={e=>setCpu(Number(e.target.value))}/><small className="muted">Piper TTS、FFmpeg 等任务</small></label>
   </div>
   <button className="primary-button" onClick={save} disabled={busy||gpu>workers||cpu>workers} style={{marginTop:16}}><Save size={14}/>保存并发策略</button>
   {(gpu>workers||cpu>workers)&&<p className="muted">GPU 与 CPU 并发上限均不能超过 Worker 总数。</p>}
  </div>
  <div className="panel" style={{padding:18,marginTop:16}}>
   <h3 style={{marginTop:0}}>资源隔离规则</h3>
   <div style={{display:'grid',gap:12}}>
    <div style={{display:'flex',gap:10,alignItems:'center'}}><Cpu/><span><b>GPU 推理池</b><small style={{display:'block'}} className="muted">ComfyUI 任务独立计数，并同时经过显存准入检查。</small></span></div>
    <div style={{display:'flex',gap:10,alignItems:'center'}}><HardDrive/><span><b>CPU / 媒体池</b><small style={{display:'block'}} className="muted">Piper TTS、FFmpeg 使用独立并发额度。</small></span></div>
    <div style={{display:'flex',gap:10,alignItems:'center'}}><Layers3/><span><b>统一 Worker 池</b><small style={{display:'block'}} className="muted">通过数据库事务领取任务，避免多个 Worker 重复领取同一任务。</small></span></div>
   </div>
  </div>
  <div className="task-infra-note" style={{marginTop:14}}><ShieldCheck size={15}/> 并发限制是任务准入控制，不代表 GPU 模型可以无损共享显存。RTX 5060 Ti 16GB 建议 GPU 并发从 1 开始；提高并发前必须用实际工作流验证显存峰值。</div>
  {message&&<div className="analysis-message warn" style={{marginTop:12}}>{message}</div>}
 </div>
}
