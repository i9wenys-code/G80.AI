import { useEffect, useState } from 'react'
import { api } from './api'
import { Play, RefreshCw, CheckCircle2, XCircle, AlertTriangle, Clock3, Download, Film, Image, AudioLines, Scissors, ClipboardCheck, LoaderCircle, ShieldCheck } from 'lucide-react'

type Stage={id:string;name:string;status:'pending'|'queued'|'running'|'passed'|'failed'|'skipped';detail?:string;duration_ms?:number;artifact_id?:string}
type AcceptanceRun={run_id:string;status:string;project_name:string;episode_name:string;created_at?:string;stages:Stage[];summary?:string;artifacts?:any[]}
const blueprint=[
 {id:'script',name:'剧本与分镜',description:'剧本解析、分集结构、镜头清单和对白数据'},
 {id:'character',name:'角色与场景资产',description:'角色参考图、场景图、道具及资产关联'},
 {id:'image',name:'关键帧图片生成',description:'实际提交图片工作流并检查输出文件'},
 {id:'video',name:'视频镜头生成',description:'本地或云端视频任务及 MP4 镜头输出'},
 {id:'voice',name:'配音与口型',description:'对白 TTS、音频时长和口型任务结果'},
 {id:'edit',name:'FFmpeg 成片合成',description:'拼接镜头、字幕、音轨并输出 MP4'},
 {id:'quality',name:'成片质量审核',description:'文件可解码、时长、分辨率、音画和字幕检查'},
 {id:'package',name:'生产报告与交付包',description:'保存产物 ID、日志、模型版本及测试报告'}
]
export default function EpisodeAcceptance(){
 const [project,setProject]=useState('80era 验收测试项目')
 const [episode,setEpisode]=useState('第 01 集')
 const [mode,setMode]=useState('hybrid')
 const [duration,setDuration]=useState(5)
 const [reference,setReference]=useState('')
 const [run,setRun]=useState<AcceptanceRun|null>(null)
 const [history,setHistory]=useState<AcceptanceRun[]>([])
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('验收任务会调用真实生产接口。请先配置模型、工作流、测试素材及云端授权。')
 async function loadHistory(){
  try{const r=await api<any>('/api/v1/acceptance/runs?limit=10');setHistory(Array.isArray(r)?r:(r.items||[]))}
  catch(e){setMessage(e instanceof Error?e.message:'验收历史接口尚未连接。')}
 }
 useEffect(()=>{loadHistory()},[])
 async function start(){
  if(!project.trim()||!episode.trim()){setMessage('请填写项目名称和集数。');return}
  setBusy(true);setMessage('正在提交整集端到端验收任务…')
  try{
   const r=await api<any>('/api/v1/acceptance/runs',{method:'POST',body:JSON.stringify({
    project_name:project,episode_name:episode,execution_mode:mode,duration_seconds:duration,
    reference_media_id:reference||null,stages:blueprint.map(x=>x.id),
    acceptance_profile:'episode-e2e-v1',require_real_artifacts:true,confirm_cloud_cost:mode!=='local'
   })})
   setRun(r.run||r);setMessage('验收任务已提交。请根据后端状态和真实产物检查结果判断是否通过。');loadHistory()
  }catch(e){setMessage(e instanceof Error?e.message:'验收任务提交失败；请确认后端验收编排服务已部署。')}
  finally{setBusy(false)}
 }
 async function refresh(id=run?.run_id){
  if(!id)return
  setBusy(true)
  try{const r=await api<any>(`/api/v1/acceptance/runs/${encodeURIComponent(id)}`);setRun(r.run||r);setMessage('已同步验收进度。');loadHistory()}
  catch(e){setMessage(e instanceof Error?e.message:'无法读取验收运行详情。')}
  finally{setBusy(false)}
 }
 function exportReport(){
  if(!run)return
  const report={product:'80era',acceptance_profile:'episode-e2e-v1',exported_at:new Date().toISOString(),run}
  const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}))
  const a=document.createElement('a');a.href=url;a.download=`80era-acceptance-${run.run_id}.json`;a.click();URL.revokeObjectURL(url)
 }
 const stages:Stage[]=run?.stages||blueprint.map(x=>({...x,status:'pending' as const}))
 const passed=stages.filter(x=>x.status==='passed').length
 const failed=stages.filter(x=>x.status==='failed').length
 const icon=(id:string)=>id==='image'||id==='character'?<Image size={14}/>:id==='video'?<Film size={14}/>:id==='voice'?<AudioLines size={14}/>:id==='edit'?<Scissors size={14}/>:<ClipboardCheck size={14}/>
 const status=(s:string)=>s==='passed'?<CheckCircle2 size={13}/>:s==='failed'?<XCircle size={13}/>:s==='running'?<LoaderCircle size={13}/>:<Clock3 size={13}/>
 return <div className="page episode-acceptance">
  <div className="page-title"><div><div className="eyebrow">END-TO-END · EPISODE ACCEPTANCE</div><h1>完整短剧生产验收中心</h1><p>从剧本到 MP4 成片执行真实端到端测试，并检查每个阶段的产物和质量结果。</p></div><button className="primary-button" onClick={start} disabled={busy}><Play size={13}/> 开始整集验收</button></div>
  <section className="panel acceptance-config"><div className="editor-panel-heading"><div><b><ClipboardCheck size={14}/> 验收任务配置</b><small>建议先用 5 秒固定镜头样片验证整条链路</small></div></div><div className="acceptance-fields"><label>项目名称<input value={project} onChange={e=>setProject(e.target.value)}/></label><label>集数<input value={episode} onChange={e=>setEpisode(e.target.value)}/></label><label>执行模式<select value={mode} onChange={e=>setMode(e.target.value)}><option value="local">仅本地</option><option value="cloud">仅云端</option><option value="hybrid">本地 + 云端</option></select></label><label>目标时长（秒）<select value={duration} onChange={e=>setDuration(Number(e.target.value))}><option value={5}>5 秒测试</option><option value={15}>15 秒测试</option><option value={30}>30 秒测试</option><option value={60}>60 秒测试</option></select></label><label className="acceptance-reference">参考素材 Media ID（可选）<input value={reference} onChange={e=>setReference(e.target.value)} placeholder="已有角色参考图或测试素材 ID"/></label></div><div className="acceptance-consent"><ShieldCheck size={13}/> 云端或混合模式会产生第三方费用及素材传输；后端必须在实际调用前再次确认费用、授权和数据范围。</div></section>
  <section className="panel acceptance-pipeline"><div className="editor-panel-heading"><div><b><Film size={14}/> 端到端验收流程</b><small>每个阶段必须有真实任务状态或产物，不能仅凭接口返回 200 判定通过</small></div><span className="acceptance-counter">{passed}/{stages.length} 通过 · {failed} 失败</span></div>{stages.map((s,i)=><div className="acceptance-stage" key={s.id}><span className="acceptance-stage-icon">{icon(s.id)}</span><span className="acceptance-stage-main"><b>{s.name||blueprint.find(x=>x.id===s.id)?.name}</b><small>{s.detail||blueprint.find(x=>x.id===s.id)?.description}</small>{s.artifact_id&&<code>Artifact: {s.artifact_id}</code>}</span><span className={`acceptance-state ${s.status}`}>{status(s.status)}{s.status==='passed'?'通过':s.status==='failed'?'失败':s.status==='running'?'执行中':s.status==='queued'?'排队中':s.status==='skipped'?'跳过':'待执行'}</span>{s.duration_ms!==undefined&&<small className="acceptance-duration">{(s.duration_ms/1000).toFixed(1)}s</small>}</div>)}</section>
  {run&&<section className="panel acceptance-run"><div><b>运行编号：{run.run_id}</b><small>状态：{run.status} · {run.project_name} · {run.episode_name}</small>{run.summary&&<p>{run.summary}</p>}</div><div className="acceptance-run-actions"><button className="outline-button" onClick={()=>refresh()} disabled={busy}><RefreshCw size={12}/> 刷新进度</button><button className="outline-button" onClick={exportReport}><Download size={12}/> 导出报告</button></div></section>}
  <section className="panel acceptance-history"><div className="editor-panel-heading"><div><b>最近验收记录</b><small>可重新载入历史任务</small></div><button className="outline-button" onClick={loadHistory}><RefreshCw size={12}/> 刷新</button></div>{history.length?history.map(h=><button key={h.run_id} onClick={()=>refresh(h.run_id)}><span><b>{h.project_name} · {h.episode_name}</b><small>{h.run_id}</small></span><strong>{h.status}</strong></button>):<div className="acceptance-empty">暂无历史验收记录，或后端接口尚未部署。</div>}</section>
  <div className="acceptance-message"><AlertTriangle size={14}/>{message}</div>
  <div className="acceptance-warning">验收通过必须基于真实 MP4 / WAV / 图片文件及媒体探测结果。当前前端负责提交任务、查看状态和导出报告；模型调度、FFmpeg 执行、文件验证及质量评分由后端验收服务完成。</div>
 </div>
}
