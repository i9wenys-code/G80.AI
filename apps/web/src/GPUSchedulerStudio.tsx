import {useEffect,useState} from 'react'
import {api} from './api'
import ComputeLeasePanel from './ComputeLeasePanel'
import {Cpu,RefreshCw,Save,ShieldAlert,MemoryStick,Activity,HardDrive} from 'lucide-react'
type GPU={index:number;name:string;memory_total_mb:number;memory_used_mb:number;memory_free_mb:number;utilization_percent:number;temperature_c:number}
type Status={available:boolean;gpus:GPU[];error?:string|null;scheduler:{enabled:boolean;reserve_vram_mb:number;max_gpu_utilization:number;unknown_vram_policy:'queue'|'allow'};queued_gpu_tasks:number;running_gpu_tasks:number}
export default function GPUSchedulerStudio(){
 const [data,setData]=useState<Status|null>(null)
 const [reserve,setReserve]=useState(1800)
 const [maxUtil,setMaxUtil]=useState(95)
 const [enabled,setEnabled]=useState(true)
 const [unknown,setUnknown]=useState<'queue'|'allow'>('queue')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 async function load(){setBusy(true);try{const r=await api<Status>('/api/v1/gpu/status');setData(r);setReserve(r.scheduler.reserve_vram_mb);setMaxUtil(r.scheduler.max_gpu_utilization);setEnabled(r.scheduler.enabled);setUnknown(r.scheduler.unknown_vram_policy)}catch(e){setMessage(e instanceof Error?e.message:'GPU 状态读取失败。')}finally{setBusy(false)}}
 useEffect(()=>{load()},[])
 async function save(){setBusy(true);try{const r=await api<any>('/api/v1/gpu/config',{method:'PUT',body:JSON.stringify({enabled,reserve_vram_mb:reserve,max_gpu_utilization:maxUtil,unknown_vram_policy:unknown})});setMessage('GPU 调度策略已保存。');await load()}catch(e){setMessage(e instanceof Error?e.message:'保存失败。')}finally{setBusy(false)}}
 const fmt=(n:number)=>`${(n/1024).toFixed(1)} GB`
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">GPU MEMORY & RESOURCE SCHEDULER</div><h1>GPU 显存智能调度中心</h1><p>读取 NVIDIA 实际显存状态，为 ComfyUI 推理任务设置显存保留量和利用率门槛，避免资源不足时盲目启动。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={14}/>刷新状态</button></div>
  {!data?.available?<div className="panel" style={{padding:18,marginBottom:16}}><div style={{display:'flex',gap:10,alignItems:'center'}}><ShieldAlert size={22}/><b>暂未读取到 NVIDIA GPU 状态</b></div><p className="muted">{data?.error||'正在读取 nvidia-smi。请在 Windows 安装 NVIDIA 驱动，并确保 nvidia-smi 可从命令行调用。'}</p><small className="muted">不会显示模拟显存数值；未知硬件状态下默认将 GPU 任务保留在队列中。</small></div>:<div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(260px,1fr))',gap:12,marginBottom:16}}>
   {data.gpus.map(g=><div className="panel" key={g.index} style={{padding:18}}><div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}><b><Cpu size={16}/> {g.name}</b><small>GPU {g.index}</small></div><div style={{fontSize:26,fontWeight:700,marginTop:14}}>{fmt(g.memory_used_mb)} / {fmt(g.memory_total_mb)}</div><small className="muted">显存已用 / 总量 · 可用 {fmt(g.memory_free_mb)}</small><div style={{height:9,background:'var(--border)',borderRadius:8,overflow:'hidden',margin:'12px 0'}}><div style={{height:'100%',width:`${Math.min(100,g.memory_used_mb/g.memory_total_mb*100)}%`,background:'var(--accent,#7666e8)'}}/></div><div style={{display:'flex',justifyContent:'space-between'}}><span><Activity size={13}/> GPU {g.utilization_percent}%</span><span><HardDrive size={13}/> {g.temperature_c}°C</span></div></div>)}
  </div>}
  <div className="model-provider-grid" style={{marginBottom:16}}><div className="stat-card"><b>{data?.queued_gpu_tasks??'—'}</b><small>GPU 排队任务</small></div><div className="stat-card"><b>{data?.running_gpu_tasks??'—'}</b><small>GPU 执行任务</small></div><div className="stat-card"><b>{data?.available?data.gpus.length:'—'}</b><small>检测到 GPU 数量</small></div></div>
  <ComputeLeasePanel/>
  <div className="panel" style={{padding:20}}><h3 style={{marginTop:0}}>显存调度策略</h3>
   <label style={{display:'flex',alignItems:'center',gap:8,marginBottom:14}}><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>启用 GPU 任务准入检查</label>
   <label>保留显存（MB）<input type="number" min={512} max={32768} step={256} value={reserve} onChange={e=>setReserve(Number(e.target.value))}/><small className="muted">给桌面、驱动和其他程序预留显存。建议从 1536–2048 MB 开始。</small></label>
   <label style={{display:'block',marginTop:14}}>GPU 利用率上限（%）<input type="number" min={10} max={100} value={maxUtil} onChange={e=>setMaxUtil(Number(e.target.value))}/></label>
   <label style={{display:'block',marginTop:14}}>无法读取显卡状态时<select value={unknown} onChange={e=>setUnknown(e.target.value as any)}><option value="queue">保持排队（安全）</option><option value="allow">允许继续派发（风险较高）</option></select></label>
   <button className="primary-button" onClick={save} disabled={busy} style={{marginTop:16}}><Save size={14}/>保存调度策略</button>
  </div>
  <div className="panel" style={{padding:18,marginTop:16}}><h3 style={{marginTop:0}}>当前调度规则</h3><ul><li>ComfyUI 工作流任务受 GPU 准入检查约束。</li><li>可用显存必须大于任务预估显存加预留显存。</li><li>GPU 利用率达到上限时，新任务继续排队。</li><li>任务可在 payload 中提供 <code>estimated_vram_mb</code>；未提供时仅按预留显存和 GPU 利用率判断。</li><li>Piper TTS 和 FFmpeg 任务不受本规则阻塞。</li><li>本版不主动卸载模型、不终止推理，也不保证显存预估绝对准确。</li></ul></div>
  {message&&<div className="analysis-message warn" style={{marginTop:12}}>{message}</div>}
 </div>
}
