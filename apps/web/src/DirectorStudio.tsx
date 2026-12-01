import {useEffect,useState} from 'react'
import {Link} from 'react-router-dom'
import {AlertTriangle, Timer} from 'lucide-react'
import {api} from './api'
import {useCurrentProject} from './currentProject'
import StageStrip from './StageStrip'
type Plan={episode_no:number;payload:Record<string,string>;revision:number;effective_confirmed:boolean;stale:boolean}
type Workspace={plans:Plan[];episodes:{episode_no:number;title:string}[];brief_fields:Record<string,string>;card_fields:Record<string,string>}
type Review={changes:{field:string;label:string;before:string;after:string}[];reviewed_basis:string;requires_review:boolean;affected_episodes:number[];notice:string;confirmed:boolean}
type Timing={rows:{scene:string;start_sec:number;end_sec:number;duration_sec:number}[];errors:string[];warnings:string[];total_sec:number;total:string;target_duration_sec:number;empty_note:string;hint:string}
const cache=new Map<string,{payload:Record<string,string>;revision:number}>()
export default function DirectorStudio(){const [project]=useCurrentProject();return project?<Editor key={project.id} projectId={project.id} name={project.name}/>:<div className="page"><h1>导演工作台</h1><p>请先选择项目。<Link to="/projects">打开项目管理</Link></p></div>}
function Editor({projectId,name}:{projectId:string;name:string}){
 const [data,setData]=useState<Workspace|null>(null),[active,setActive]=useState(0),[payload,setPayload]=useState<Record<string,string>>({}),[revision,setRevision]=useState(0),[dirty,setDirty]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[failed,setFailed]=useState(false)
 const [review,setReview]=useState<Review|null>(null),[ack,setAck]=useState(false)
 // 场次时间：边填边算。空档、重叠、合计对不上目标时长，在保存前就看得见。
 const [timing,setTiming]=useState<Timing|null>(null)
 const base=`/api/v1/projects/${encodeURIComponent(projectId)}/director`,key=`${projectId}:${active}`
 function apply(d:Workspace,n:number){const saved=d.plans.find(p=>p.episode_no===n),draft=cache.get(`${projectId}:${n}`);setPayload(draft?.payload??saved?.payload??{});setRevision(draft?.revision??saved?.revision??0);setDirty(!!draft)}
 useEffect(()=>{let live=true;api<Workspace>(base).then(d=>{if(live){setData(d);apply(d,0)}}).catch(e=>{if(live){setFailed(true);setMessage(e.message)}});return()=>{live=false}},[projectId])
 useEffect(()=>{if(!dirty)return;const warn=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue=''};window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn)},[dirty])
 function change(field:string,value:string){const next={...payload,[field]:value};setPayload(next);setDirty(true);setMessage('');cache.set(key,{payload:next,revision})}
 async function save(confirmed:boolean,reviewed_basis?:string){if(busy)return;setBusy(true);setMessage('');try{if(!reviewed_basis){const r=await api<Review>(base+'/'+active+'/preview',{method:'POST',body:JSON.stringify({payload,revision,confirmed})});if(r.requires_review||confirmed&&r.changes.length>0){setReview({...r,confirmed});setAck(false);return}reviewed_basis=r.reviewed_basis}await api<Plan>(base+'/'+active,{method:'PUT',body:JSON.stringify({payload,revision,confirmed,reviewed_basis})});cache.delete(key);const d=await api<Workspace>(base);setData(d);apply(d,active);setFailed(false);setMessage(confirmed?'已保存并人工确认，可在分镜中明确选用。':'导演草稿已保存到本机，尚未确认。')}catch(e){setFailed(true);setMessage((e as Error).message)}finally{setBusy(false)}}
 // 打开已有卡时先把上次保存的解析结果显示出来，不用等用户再敲一下。
 useEffect(()=>{
  if(!active){setTiming(null);return}
  const saved=(data?.plans.find(p=>p.episode_no===active) as any)?.scene_timing as Timing|undefined
  if(saved)setTiming(saved)
 },[active,data])
 const sceneText=payload['scene_timing']??''
 useEffect(()=>{
  if(!active)return
  const t=setTimeout(()=>{
   api<Timing>(base+`/${active}/scene-timing/preview`,{method:'POST',body:JSON.stringify({text:sceneText})})
     .then(setTiming).catch(()=>{/* 预演接口不可用时不打扰填写，保存时后端仍会校验 */})
  },400)
  return()=>clearTimeout(t)
 },[sceneText,active,projectId])
 const plan=data?.plans.find(p=>p.episode_no===active),fields=active?data?.card_fields:data?.brief_fields
 return <div className="page"><div className="page-title"><div><div className="eyebrow">DIRECTOR WORKSPACE</div><h1>导演工作台</h1><p>{name} · 先明确故事目的、情绪和制作约束，再设计镜头。</p></div><Link className="outline-button" to="/storyboards">进入分集与分镜</Link></div>
 <StageStrip stage="script" hint="导演方案由你填写并确认；保存不调用模型，也不改剧本和资产。"/>
 <div className="panel pf-section"><p>执行顺序：创作阐述 → 单集导演卡 → 分镜 → 代表镜头试拍 → 导演审片。方案由你填写、核对并确认；保存不会调用模型，也不会改写剧本或资产。</p><Link to="/project-files">整理分集剧本与资产引用</Link></div>
 {review&&<div className="modal-backdrop"><section className="modal lifecycle-modal" role="dialog" aria-modal="true" aria-label="导演方案变更预览"><h3>导演方案变更预览</h3><p>{review.notice}</p><p>需复核集数：{review.affected_episodes.join('、')||'项目基准（尚无单集导演卡）'}</p>{review.changes.map(c=><div className="pf-preview" key={c.field}><b>{c.label}</b><p style={{whiteSpace:'pre-wrap'}}>原方案：{c.before||'未填写'}</p><p style={{whiteSpace:'pre-wrap'}}>新方案：{c.after||'清空'}</p></div>)}<label><input aria-label="已核对导演变更" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)}/> 我已核对人物动机、剧情顺序、结局及锁定设定的影响</label><div className="modal-actions"><button className="outline-button" onClick={()=>setReview(null)}>返回修改</button><button className="primary-button" disabled={!ack||busy} onClick={()=>{const r=review;setReview(null);void save(r.confirmed,r.reviewed_basis)}}>确认采用此方案</button></div></section></div>}
 {!data?<p role="status">{message||'正在读取导演方案…'}</p>:<section className="panel pf-section"><label className="script-field">方案范围<select aria-label="导演方案范围" disabled={busy} value={active} onChange={e=>{const n=Number(e.target.value);setActive(n);apply(data,n);setMessage('')}}><option value={0}>项目导演创作阐述</option>{data.episodes.map(e=><option key={e.episode_no} value={e.episode_no}>第{e.episode_no}集 · {e.title}</option>)}</select></label>
 {!data.episodes.length&&<p>保存独立分集剧本后，这里会出现对应集数，不固定六集。</p>}
 <p role="status">{dirty?'尚有未保存修改':plan?.stale?'原剧本或创作阐述已变更，本卡需重新核对确认':plan?.effective_confirmed?'已人工确认':'草稿 / 尚未确认'}</p>
 <p>确认必填：{active?'本集核心变化、人物目标与阻力、情绪走向、关键转折、结尾钩子、连续性与信息边界':'目标观众、主题与核心情绪、视觉与声音风格、制作约束、不可改变的设定与信息边界'}。</p>
 <fieldset disabled={busy} className="script-edit-fields">{Object.entries(fields??{}).map(([k,label])=><label className="script-field" key={k}>{label}{k==='scene_timing'&&<small className="scene-hint">每行一场：场次名 | 起点 | 终点。也可只写「场次 | 时长」，起点接上一场。</small>}<textarea aria-label={label} rows={k==='scene_timing'?5:3} maxLength={4000} value={payload[k]??''} onChange={e=>change(k,e.target.value)} placeholder={k==='blocking'?'写清人物位置、视线、距离，以及演员可以执行的动作。':k==='constraints'?'填写画幅、目标时长、可用场景及本地制作能力。':k==='scene_timing'?'第1场 咖啡馆相遇 | 0:00 | 0:45\n第2场 走廊擦肩 | 0:45 | 1:20':k==='test_shots'?'先写要优先验证的镜头，例如「对视近景」「递照片特写」。':'填写本作品的具体要求；未确定的内容先保留为草稿。'}/></label>)}</fieldset>
 {active>0&&<SceneTiming timing={timing}/>}
 <div className="pf-row"><button className="outline-button" disabled={busy} onClick={()=>void save(false)}>{busy?'保存中…':'保存导演草稿'}</button><button className="primary-button" disabled={busy} onClick={()=>void save(true)}>保存并人工确认</button><button className="outline-button" disabled={busy} onClick={()=>{if(!window.confirm('重新载入会放弃本方案未保存修改，是否继续？'))return;void api<Workspace>(base).then(d=>{cache.delete(key);setData(d);apply(d,active);setMessage('已重新载入。')}).catch(e=>{setFailed(true);setMessage(e.message)})}}>重新载入</button></div>
 {message&&<p role={failed?'alert':'status'} className={failed?'analysis-message warn':''}>{message}</p>}</section>}</div>
}

/** 场次时间表：把「每场占多少秒」摊开，空档/重叠/总长对不上在保存前就说。 */
function SceneTiming({timing}:{timing:Timing|null}){
 const rows=timing?.rows||[]
 return <section className="scene-timing">
  <div className="scene-timing-head"><b><Timer size={14}/> 场次时间分配</b>
   {timing&&<span className="scene-total">合计 <b>{timing.total}</b>{timing.target_duration_sec>0?` / 目标 ${fmt(timing.target_duration_sec)}`:''}</span>}
  </div>
  {!rows.length
   ?<p className="scene-empty">{timing?.empty_note||'在上方「场次时间分配」里写「第1场 | 0:00 | 0:45」这样一行，这里会算出每场时长。'}</p>
   :<div className="scene-bars">{rows.map((r,i)=>{
     const total=timing?.total_sec||1
     return <div className="scene-bar" key={`${r.scene}-${i}`} title={`${r.scene}：${fmt(r.start_sec)} → ${fmt(r.end_sec)}`}>
      <span className="scene-name">{r.scene}</span>
      <span className="scene-track"><i style={{width:`${Math.max(2,(r.duration_sec/total)*100)}%`}}/></span>
      <span className="scene-len">{fmt(r.duration_sec)}</span>
     </div>})}</div>}
  {timing&&timing.errors.length>0&&<ul className="scene-problems">{timing.errors.map((e,i)=><li key={'e'+i}><AlertTriangle size={12}/>{e}</li>)}</ul>}
  {timing&&timing.warnings.length>0&&<ul className="scene-problems warn">{timing.warnings.map((w,i)=><li key={'w'+i}>{w}</li>)}</ul>}
  <p className="scene-foot">场次时间不参与剧本指纹，补填不会让已确认的卡「过期」；但改了它仍算拍摄计划变更，保存时会走一次变更预览。</p>
 </section>
}
function fmt(sec:number){const t=Math.max(0,Math.round(sec||0));const m=Math.floor(t/60);const s=t%60;return `${m}:${String(s).padStart(2,'0')}`}
