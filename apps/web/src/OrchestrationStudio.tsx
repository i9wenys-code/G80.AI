import {useEffect,useState} from 'react'
import {api} from './api'
import {Play,Pause,RotateCcw,RefreshCw,Workflow,CheckCircle2,AlertTriangle,Plus,StopCircle} from 'lucide-react'
type Step={id:string;name:string;task_type:string;depends_on:string[];status:string;task_id?:string|null;error?:string|null;payload?:Record<string,unknown>}
type Plan={id:string;name:string;project_name:string;status:string;steps:Step[];created_at:string}
export default function OrchestrationStudio(){
 const [plans,setPlans]=useState<Plan[]>([])
 const [name,setName]=useState('短剧本地生产流程')
 const [project,setProject]=useState('')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [selected,setSelected]=useState('')
 const [selectedStep,setSelectedStep]=useState('image')
 const [payloadText,setPayloadText]=useState('{}')
 async function load(){try{const r=await api<{items:Plan[]}>('/api/v1/orchestrations');setPlans(r.items||[])}catch(e){setMessage(e instanceof Error?e.message:'读取调度计划失败。')}}
 useEffect(()=>{load()},[])
 const current=plans.find(p=>p.id===selected)||plans[0]
 const editableStep=current?.steps.find(s=>s.id===selectedStep&&s.status==='pending')
 async function create(){
  if(!name.trim()||!project.trim()){setMessage('请填写计划名称和项目名称。');return}
  setBusy(true)
  try{
   const steps=[
    {id:'image',name:'关键帧/图片生成',task_type:'comfyui_workflow',depends_on:[],payload:{workflow:{}}},
    {id:'voice',name:'角色配音',task_type:'piper_tts',depends_on:[],payload:{text:'请在创建计划后编辑任务负载，填入实际对白和音色模型。'}},
    {id:'render',name:'视频合成',task_type:'ffmpeg_render',depends_on:['image','voice'],payload:{timeline:{clips:[]},output:{aspect_ratio:'9:16'}}}
   ]
   const r=await api<Plan>('/api/v1/orchestrations',{method:'POST',body:JSON.stringify({name,project_name:project,steps})})
   setSelected(r.id);setSelectedStep('image');setPayloadText(JSON.stringify(steps[0].payload,null,2));setMessage('已建立调度计划模板。请注意：模板任务负载为示例，正式执行前必须填入有效 ComfyUI 工作流、配音内容和媒体时间轴。');await load()
  }catch(e){setMessage(e instanceof Error?e.message:'创建调度计划失败。')}
  finally{setBusy(false)}
 }
 async function action(a:string){if(!current)return;setBusy(true);try{await api(`/api/v1/orchestrations/${current.id}/${a}`,{method:'POST',body:JSON.stringify({})});setMessage(`已执行操作：${a}`);await load()}catch(e){setMessage(e instanceof Error?e.message:'调度操作失败。')}finally{setBusy(false)}}
 async function saveStepPayload(){
  if(!current||!editableStep)return
  let payload:any
  try{payload=JSON.parse(payloadText)}catch{setMessage('任务负载 JSON 格式错误。');return}
  setBusy(true)
  try{await api(`/api/v1/orchestrations/${current.id}/steps/${editableStep.id}`,{method:'PUT',body:JSON.stringify({payload})});setMessage(`已保存步骤 ${editableStep.name} 的任务负载。`);await load()}
  catch(e){setMessage(e instanceof Error?e.message:'保存任务负载失败。')}
  finally{setBusy(false)}
 }
 async function dispatch(){if(!current)return;setBusy(true);try{const r=await api<any>(`/api/v1/orchestrations/${current.id}/dispatch`,{method:'POST',body:JSON.stringify({})});setMessage(`本次派发 ${r.count} 个依赖已满足的任务。`);await load()}catch(e){setMessage(e instanceof Error?e.message:'任务派发失败。')}finally{setBusy(false)}}
 const counts=current?{done:current.steps.filter(s=>s.status==='succeeded').length,queued:current.steps.filter(s=>s.status==='queued'||s.status==='running').length,failed:current.steps.filter(s=>s.status==='failed').length}:null
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">AUTOMATED PRODUCTION ORCHESTRATION</div><h1>AI 自动化生产调度中心</h1><p>建立有依赖关系的生产任务，按步骤派发本地 Worker，跟踪执行状态并支持暂停、恢复和取消。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={14}/>刷新</button></div>
  <div className="panel" style={{padding:18,marginBottom:16}}>
   <h3 style={{marginTop:0}}>创建调度计划</h3>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(210px,1fr))',gap:12}}>
    <label>计划名称<input value={name} onChange={e=>setName(e.target.value)}/></label>
    <label>项目名称<input value={project} onChange={e=>setProject(e.target.value)} placeholder="填写已有短剧/漫剧项目名称"/></label>
   </div>
   <p className="muted">创建的是三步示例 DAG：图片生成与配音并行，二者完成后才允许视频合成。示例负载需要替换成真实输入后才能执行。</p>
   <button className="primary-button" onClick={create} disabled={busy}><Plus size={14}/>创建示例调度计划</button>
  </div>
  <div className="panel" style={{padding:18,marginBottom:16}}>
   <h3 style={{marginTop:0}}>生产计划列表</h3>
   {!plans.length?<p className="muted">暂无调度计划。</p>:<div style={{display:'grid',gap:8}}>{plans.map(p=><button key={p.id} className={`model-row ${current?.id===p.id?'selected':''}`} onClick={()=>setSelected(p.id)}><span><b>{p.name}</b><small>{p.project_name} · {p.steps.length} 个步骤</small></span><em>{p.status}</em></button>)}</div>}
  </div>
  {current&&<div className="panel" style={{padding:18}}>
   <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:12,flexWrap:'wrap'}}><div><h3 style={{margin:'0 0 4px'}}>{current.name}</h3><small className="muted">{current.project_name} · {current.id}</small></div><div style={{display:'flex',gap:8,flexWrap:'wrap'}}>
    {current.status==='running'&&<button className="outline-button" onClick={()=>action('pause')} disabled={busy}><Pause size={13}/>暂停</button>}
    {current.status==='paused'&&<button className="outline-button" onClick={()=>action('resume')} disabled={busy}><Play size={13}/>恢复</button>}
    {['running','paused','failed'].includes(current.status)&&<button className="outline-button" onClick={()=>action('cancel')} disabled={busy}><StopCircle size={13}/>取消</button>}
    <button className="primary-button" onClick={dispatch} disabled={busy||current.status!=='running'}><Play size={13}/>派发就绪任务</button>
   </div></div>
   {counts&&<div className="model-provider-grid" style={{marginTop:14}}><div className="stat-card"><b>{counts.done}</b><small>已完成</small></div><div className="stat-card"><b>{counts.queued}</b><small>排队/运行中</small></div><div className="stat-card"><b>{counts.failed}</b><small>失败</small></div></div>}
   <div style={{display:'grid',gap:10,marginTop:16}}>{current.steps.map((s,i)=><div key={s.id} style={{display:'grid',gridTemplateColumns:'36px minmax(0,1fr) auto',gap:12,alignItems:'center',padding:12,border:'1px solid var(--border)',borderRadius:12}}><div className="avatar">{i+1}</div><div><b>{s.name}</b><small style={{display:'block',color:'var(--muted)'}}>{s.task_type} · 依赖：{s.depends_on.join(', ')||'无'} {s.task_id?`· Task ${s.task_id.slice(0,8)}`:''}</small>{s.error&&<small style={{color:'var(--danger)'}}>{s.error}</small>}</div><em>{s.status}</em></div>)}</div>
   <div style={{marginTop:18,paddingTop:16,borderTop:'1px solid var(--border)'}}><h4>编辑待执行步骤负载</h4><label>选择步骤<select value={selectedStep} onChange={e=>{setSelectedStep(e.target.value);const st=current.steps.find(x=>x.id===e.target.value);setPayloadText(JSON.stringify(st?.payload||{},null,2))}}>{current.steps.filter(s=>s.status==='pending').map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>{editableStep?<><textarea rows={10} value={payloadText} onChange={e=>setPayloadText(e.target.value)} style={{width:'100%',fontFamily:'monospace',marginTop:8}}/><button className="outline-button" onClick={saveStepPayload} disabled={busy} style={{marginTop:8}}>保存任务负载 JSON</button></>:<p className="muted">没有可编辑的待执行步骤。</p>}</div>
   <p className="muted" style={{marginTop:12}}>Worker 完成一个步骤后会自动尝试释放后续依赖步骤。失败步骤不会自动重试，需修正输入后重新创建计划；暂停状态下该计划的排队任务不会被 Worker 领取。</p>
  </div>}
  {message&&<div className="analysis-message warn" style={{marginTop:12}}><AlertTriangle size={14}/>{message}</div>}
 </div>
}
