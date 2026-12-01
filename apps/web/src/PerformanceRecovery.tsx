import { useEffect, useState } from 'react'
import { api } from './api'
import { Activity, Cpu, HardDrive, Cloud, RefreshCw, Play, Pause, RotateCcw, CheckCircle2, XCircle, AlertTriangle, Clock3, ListRestart, Zap, ShieldCheck, Server } from 'lucide-react'

type Resource={gpu_name?:string;vram_total_mb?:number;vram_used_mb?:number;gpu_utilization?:number;cpu_percent?:number;ram_total_mb?:number;ram_used_mb?:number;disk_free_gb?:number;sampled_at?:string}
type QueueTask={id:string;name:string;status:string;mode?:string;provider?:string;model?:string;progress?:number;created_at?:string;retry_count?:number;error?:string}
type Policy={max_local_video_jobs:number;max_local_image_jobs:number;vram_reserve_mb:number;auto_retry:boolean;max_retries:number;fallback_to_cloud:boolean;require_cloud_confirmation:boolean}
const defaultPolicy:Policy={max_local_video_jobs:1,max_local_image_jobs:1,vram_reserve_mb:2048,auto_retry:true,max_retries:2,fallback_to_cloud:false,require_cloud_confirmation:true}
export default function PerformanceRecovery(){
 const [resource,setResource]=useState<Resource|null>(null)
 const [tasks,setTasks]=useState<QueueTask[]>([])
 const [policy,setPolicy]=useState<Policy>(defaultPolicy)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('资源指标和任务队列由本地调度代理提供。页面不会伪造 GPU 使用率或任务状态。')
 const [lastUpdated,setLastUpdated]=useState('')
 async function refresh(){
  setBusy(true)
  try{
   const [r,q,p]=await Promise.all([
    api<any>('/api/v1/desktop/monitor/resources'),
    api<any>('/api/v1/desktop/scheduler/queue'),
    api<any>('/api/v1/desktop/scheduler/policy')
   ])
   setResource(r.resource||r);setTasks(q.items||q.tasks||[])
   if(p.policy)setPolicy({...defaultPolicy,...p.policy})
   setLastUpdated(new Date().toLocaleTimeString())
   setMessage('已同步本地资源和任务调度状态。')
  }catch(e){setMessage(e instanceof Error?e.message:'监控或调度代理未连接；请启动本地服务。')}
  finally{setBusy(false)}
 }
 useEffect(()=>{refresh();const timer=window.setInterval(()=>{refresh()},10000);return()=>window.clearInterval(timer)},[])
 async function savePolicy(){
  setBusy(true)
  try{await api('/api/v1/desktop/scheduler/policy',{method:'PUT',body:JSON.stringify(policy)});setMessage('调度策略已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'策略保存失败。')}
  finally{setBusy(false)}
 }
 async function taskAction(id:string,action:'pause'|'resume'|'retry'|'cancel'){
  setBusy(true)
  try{await api(`/api/v1/tasks/${encodeURIComponent(id)}/${action}`,{method:'POST',body:JSON.stringify({source:'performance-recovery-center'})});await refresh();setMessage(`任务操作已提交：${action}`)}
  catch(e){setMessage(e instanceof Error?e.message:'任务操作失败；请检查任务状态和权限。')}
  finally{setBusy(false)}
 }
 const pct=(used?:number,total?:number)=>used!==undefined&&total?Math.min(100,Math.max(0,used/total*100)):0
 const gb=(mb?:number)=>mb===undefined?'—':`${(mb/1024).toFixed(1)} GB`
 const running=tasks.filter(t=>t.status==='running').length
 const failed=tasks.filter(t=>t.status==='failed').length
 return <div className="page performance-recovery">
  <div className="page-title"><div><div className="eyebrow">RESOURCE SCHEDULER · RECOVERY</div><h1>性能优化与异常恢复中心</h1><p>监控 GPU / 显存、管理本地任务并配置重试与云端回退策略。</p></div><button className="outline-button" onClick={refresh} disabled={busy}><RefreshCw size={13}/> 刷新状态</button></div>
  <section className="performance-resource-grid">
   <div className="panel performance-resource"><div><Cpu size={15}/><b>GPU / VRAM</b></div><strong>{resource?.gpu_name||'等待本地代理'}</strong><small>显存 {gb(resource?.vram_used_mb)} / {gb(resource?.vram_total_mb)}</small><div className="performance-bar"><span style={{width:`${pct(resource?.vram_used_mb,resource?.vram_total_mb)}%`}}/></div><small>GPU 利用率：{resource?.gpu_utilization===undefined?'—':`${resource.gpu_utilization}%`}</small></div>
   <div className="panel performance-resource"><div><Activity size={15}/><b>CPU / RAM</b></div><strong>{resource?.cpu_percent===undefined?'—':`${resource.cpu_percent}%`}</strong><small>CPU 使用率</small><div className="performance-bar"><span style={{width:`${Math.min(100,resource?.cpu_percent||0)}%`}}/></div><small>内存 {gb(resource?.ram_used_mb)} / {gb(resource?.ram_total_mb)}</small></div>
   <div className="panel performance-resource"><div><HardDrive size={15}/><b>磁盘空间</b></div><strong>{resource?.disk_free_gb===undefined?'—':`${resource.disk_free_gb.toFixed(1)} GB`}</strong><small>可用空间</small><p>模型缓存与视频输出应预留充足空间。</p></div>
   <div className="panel performance-resource"><div><ListRestart size={15}/><b>任务队列</b></div><strong>{running} <small>运行中</small></strong><small>{tasks.length} 项可见任务 · {failed} 项失败</small><p>本地任务并发由显存预算控制。</p></div>
  </section>
  <section className="panel performance-policy"><div className="editor-panel-heading"><div><b><Zap size={14}/> 调度与恢复策略</b><small>建议 RTX 5060 Ti 16GB 初始采用单视频任务并发，预留显存给系统与编码器</small></div></div>
   <div className="performance-policy-fields">
    <label>本地视频并发<select value={policy.max_local_video_jobs} onChange={e=>setPolicy({...policy,max_local_video_jobs:Number(e.target.value)})}><option value={1}>1 个任务</option><option value={2}>2 个任务（需实测）</option></select></label>
    <label>本地图片并发<select value={policy.max_local_image_jobs} onChange={e=>setPolicy({...policy,max_local_image_jobs:Number(e.target.value)})}><option value={1}>1 个任务</option><option value={2}>2 个任务</option><option value={3}>3 个任务</option></select></label>
    <label>显存预留（MB）<input type="number" min={1024} step={256} value={policy.vram_reserve_mb} onChange={e=>setPolicy({...policy,vram_reserve_mb:Math.max(1024,Number(e.target.value))})}/></label>
    <label>最大自动重试<select value={policy.max_retries} onChange={e=>setPolicy({...policy,max_retries:Number(e.target.value)})}><option value={0}>不重试</option><option value={1}>1 次</option><option value={2}>2 次</option><option value={3}>3 次</option></select></label>
   </div>
   <div className="performance-toggles"><label><input type="checkbox" checked={policy.auto_retry} onChange={e=>setPolicy({...policy,auto_retry:e.target.checked})}/> 自动重试可恢复错误</label><label><input type="checkbox" checked={policy.fallback_to_cloud} onChange={e=>setPolicy({...policy,fallback_to_cloud:e.target.checked})}/> 本地失败后允许云端回退</label><label><input type="checkbox" checked={policy.require_cloud_confirmation} onChange={e=>setPolicy({...policy,require_cloud_confirmation:e.target.checked})}/> 云端调用前必须确认费用与素材传输</label></div>
   <button className="primary-button" onClick={savePolicy} disabled={busy}>保存调度策略</button>
  </section>
  <section className="panel performance-queue"><div className="editor-panel-heading"><div><b><Server size={14}/> 生产任务队列</b><small>支持暂停、恢复、重试和取消；最终操作以服务端状态机为准</small></div><span className="performance-updated">更新于 {lastUpdated||'—'}</span></div>
   {tasks.length?tasks.map(t=><div className="performance-task" key={t.id}><div className="performance-task-main"><b>{t.name||t.id}</b><small>{t.id} · {t.mode||'未知模式'} · {t.provider||'未指定 Provider'} · {t.model||'未指定模型'}</small>{t.error&&<p>{t.error}</p>}<div className="performance-task-bar"><span style={{width:`${Math.max(0,Math.min(100,t.progress||0))}%`}}/></div></div><span className={`performance-task-status ${t.status}`}>{t.status}</span><div className="performance-task-actions">{t.status==='running'&&<button onClick={()=>taskAction(t.id,'pause')} disabled={busy} title="暂停"><Pause size={12}/></button>}{(t.status==='paused'||t.status==='queued')&&<button onClick={()=>taskAction(t.id,'resume')} disabled={busy} title="恢复"><Play size={12}/></button>}{t.status==='failed'&&<button onClick={()=>taskAction(t.id,'retry')} disabled={busy} title="重试"><RotateCcw size={12}/></button>}{!['succeeded','cancelled','failed'].includes(t.status)&&<button onClick={()=>taskAction(t.id,'cancel')} disabled={busy} title="取消"><XCircle size={12}/></button>}</div></div>):<div className="performance-empty">暂无任务记录，或任务调度 API 尚未连接。</div>}
  </section>
  <div className="performance-safety"><ShieldCheck size={14}/> 显存不足、驱动崩溃、网络超时和模型错误应区分处理。只有可恢复错误才自动重试；云端回退必须经过用户授权，不能自动上传未授权素材。</div>
  <div className="performance-message"><AlertTriangle size={14}/>{message}</div>
 </div>
}
