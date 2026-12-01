import { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import { useCurrentProject } from './currentProject'
import {Link} from 'react-router-dom'
import StageStrip from './StageStrip'
import QcChecklist from './QcChecklist'
import { ShieldCheck, ScanFace, Clapperboard, AudioLines, MonitorCheck, Plus, Trash2, LoaderCircle, AlertTriangle, CheckCircle2, FileVideo, RefreshCw, ClipboardCheck } from 'lucide-react'

type ReviewItem={id:string;name:string;type:'video'|'image'|'audio';mediaId:string;shotId:string;expectedCharacter:string;notes:string}
type FindingStatus='open'|'fixed'|'confirmed'|'waived'
type Finding={id:string;category:string;severity:'critical'|'high'|'medium'|'low';shotId?:string;title:string;detail:string;suggestion?:string
  status?:FindingStatus;task_id?:string|null;state_note?:string;item_code?:string}
/** 问题项的处置状态：待修 → 已修 → 已确认（有工单号就能回任务中心对账）。 */
const FINDING_STATUS_LABEL:Record<FindingStatus,string>={open:'待修',fixed:'已修',confirmed:'已确认',waived:'不采纳'}
const FINDING_STATUS_OPTIONS:FindingStatus[]=['open','fixed','confirmed','waived']
const emptyItem=():ReviewItem=>({id:crypto.randomUUID(),name:'待审核素材',type:'video',mediaId:'',shotId:'',expectedCharacter:'',notes:''})
const checks=[{id:'identity',label:'人物一致性',desc:'脸部、发型、服装与角色参考资产',icon:ScanFace},{id:'continuity',label:'镜头连续性',desc:'场景、道具、空间位置与动作衔接',icon:Clapperboard},{id:'avsync',label:'音画字幕同步',desc:'对白、口型、配音和字幕时间关系',icon:AudioLines},{id:'technical',label:'视频技术质量',desc:'黑屏、冻结帧、异常帧、音频峰值',icon:MonitorCheck}]
export default function QualityStudio(){
 const [items,setItems]=useState<ReviewItem[]>([])
 const [selected,setSelected]=useState<string[]>(checks.map(x=>x.id))
 // 质检报告按 project_id 归属，项目名只作展示：默认跟随当前项目，改名不会让报告成孤儿。
 const [currentProject]=useCurrentProject()
 const [project,setProject]=useState(currentProject?.name||'80era 短剧质量审核')
 useEffect(()=>{if(currentProject?.name)setProject(currentProject.name)},[currentProject?.id,currentProject?.name])
 const [referenceNotes,setReferenceNotes]=useState('')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [report,setReport]=useState<any>(null)
 const [uploadBusy,setUploadBusy]=useState(false)
 const [files,setFiles]=useState<Record<string,File>>({})
 const [retrying,setRetrying]=useState('')
 const [findingBusy,setFindingBusy]=useState('')
 // 清单编号下拉：问题项要对上标准，改的人才知道按哪条验收。
 const [checklist,setChecklist]=useState<{code:string;title:string;stage:string}[]>([])
 useEffect(()=>{api<{items:any[]}>('/api/v1/quality/checklist').then(r=>setChecklist(r.items||[])).catch(()=>{})},[])
 const addItem=()=>setItems(p=>[...p,emptyItem()])
 const patch=(id:string,p:Partial<ReviewItem>)=>setItems(v=>v.map(x=>x.id===id?{...x,...p}:x))
 const remove=(id:string)=>setItems(v=>v.filter(x=>x.id!==id))
 const findings:Finding[]=report?.findings||report?.issues||[]
 // 问题项处置状态单独存在后端：打开已有报告时把状态读回来，刷新页面也不会丢。
 const [findingStates,setFindingStates]=useState<Record<string,Finding>>({})
 useEffect(()=>{
   const rid=report?.review_id||report?.id
   if(!rid){setFindingStates({});return}
   let alive=true
   api<{items:Finding[]}>(`/api/v1/quality/reviews/${encodeURIComponent(rid)}/findings`)
     .then(r=>{if(alive)setFindingStates(Object.fromEntries((r.items||[]).map(f=>[f.id,f])))})
     .catch(()=>{/* 老报告没有状态表时按待修展示，不影响读报告 */})
   return()=>{alive=false}
 },[report?.review_id,report?.id])
 const merged=useMemo(()=>findings.map(f=>({...f,status:(findingStates[f.id]?.status||f.status||'open') as FindingStatus,
   task_id:findingStates[f.id]?.task_id??f.task_id??null,
   item_code:findingStates[f.id]?.item_code??f.item_code??''})),[findings,findingStates])
 const pendingCount=merged.filter(f=>f.status==='open'||f.status==='fixed').length
 const score=report?.score??report?.overall_score
 const counts=useMemo(()=>({critical:findings.filter(x=>x.severity==='critical').length,high:findings.filter(x=>x.severity==='high').length,medium:findings.filter(x=>x.severity==='medium').length,low:findings.filter(x=>x.severity==='low').length}),[findings])
 function toggle(id:string){setSelected(p=>p.includes(id)?p.filter(x=>x!==id):[...p,id])}
 async function upload(item:ReviewItem,file:File){
  setUploadBusy(true);setMessage('')
  try{
   const body=new FormData();body.append('file',file);body.append('media_type',item.type)
   const r=await api<any>('/api/v1/media/upload',{method:'POST',body})
   patch(item.id,{mediaId:r.media_id||r.id||''})
   setFiles(p=>({...p,[item.id]:file}))
   setMessage(`素材上传成功：${file.name}`)
  }catch{setFiles(p=>({...p,[item.id]:file}));setMessage('媒体上传接口暂不可用。已在当前页面保留文件选择；请接通媒体服务后再执行真实审核。')}
  finally{setUploadBusy(false)}
 }
 async function runReview(){
  if(!items.length){setMessage('请先添加至少一个待审核素材。');return}
  if(!selected.length){setMessage('请至少选择一项审核规则。');return}
  if(items.some(x=>!x.mediaId)){setMessage('请先上传素材或填写已存在的媒体 ID。');return}
  setBusy(true);setMessage('');setReport(null)
  try{
   const r=await api<any>('/api/v1/quality/reviews',{method:'POST',body:JSON.stringify({
    project_id:currentProject?.id||null,project_name:project,media_items:items.map(({id,...x})=>({...x,item_id:id})),
    checks:selected,character_reference_notes:referenceNotes,
    report_schema:'80era_quality_report_v1'
   })})
   setReport(r);setMessage(r.findings||r.issues?'审核结果已返回。':'审核任务已提交，请到任务中心查看进度。')
  }catch{setMessage('质量审核 API 暂不可用。当前已完成审核工作台界面；人物识别、音画分析和技术检测需要后端审核服务，不会生成虚构评分。')}
  finally{setBusy(false)}
 }
 async function createRework(f:Finding){
  setRetrying(f.id)
  try{
   const r=await api<{task_id:string}>(`/api/v1/tasks/rework`,{method:'POST',body:JSON.stringify({review_id:report?.review_id||report?.id,finding_id:f.id,shot_id:f.shotId,category:f.category,title:f.title,suggestion:f.suggestion||f.detail})})
   setFindingStates(prev=>({...prev,[f.id]:{...f,status:'open',task_id:r.task_id}}))
   setMessage(`已提交返工任务 ${r.task_id.slice(0,8)}：${f.shotId||f.title}。问题项已标记「待修」，可在任务中心跟进。`)
  }
  catch(e){setMessage(e instanceof Error?e.message:'返工任务接口暂不可用。')}
  finally{setRetrying('')}
 }
 // 问题项挂清单编号：修改单才能反查到「对的是哪条通过标准」。
 async function attachItemCode(f:Finding,itemCode:string){
  const rid=report?.review_id||report?.id
  if(!rid||!itemCode)return
  setFindingBusy(f.id)
  try{
   await api(`/api/v1/quality/reviews/${encodeURIComponent(rid)}/findings/${encodeURIComponent(f.id)}`,{
     method:'PATCH',body:JSON.stringify({status:f.status,item_code:itemCode})})
   setFindingStates(prev=>({...prev,[f.id]:{...f,status:f.status,item_code:itemCode,task_id:prev[f.id]?.task_id??f.task_id??null}}))
   setMessage(`问题项「${f.title}」已挂到检查项 ${itemCode}；返工单里会带上这条通过标准。`)
  }
  catch(e){setMessage(e instanceof Error?e.message:'挂编号失败')}
  finally{setFindingBusy('')}
 }
 async function setFindingStatus(f:Finding,status:FindingStatus){
  const rid=report?.review_id||report?.id
  if(!rid)return
  setFindingBusy(f.id)
  try{
   await api(`/api/v1/quality/reviews/${encodeURIComponent(rid)}/findings/${encodeURIComponent(f.id)}`,{
     method:'PATCH',body:JSON.stringify({status})})
   setFindingStates(prev=>({...prev,[f.id]:{...f,status,task_id:prev[f.id]?.task_id??f.task_id??null}}))
   setMessage(`问题项「${f.title}」已标记为「${FINDING_STATUS_LABEL[status]}」。`)
  }
  catch(e){setMessage(e instanceof Error?e.message:'问题项状态更新失败')}
  finally{setFindingBusy('')}
 }
 const sev=(s:string)=>({critical:'严重',high:'高',medium:'中',low:'低'}[s]||s)
 return <div className="page quality-studio">
  <StageStrip stage="edit" hint="审核报告是当时的证据；修没修由问题项状态标记，创建返工任务会自动回链到任务中心。"/>
  <div className="page-title"><div><div className="eyebrow">AI QUALITY CONTROL</div><h1>质量检查与人工审看</h1><p>本页提供技术检查与人工记录。当前作品的本地分段视觉复核在Agent制作中心，声音与口型自动检测尚未完成。</p></div><span className="video-status-tag"><ShieldCheck size={14}/> 审核规则可配置</span></div>
  <section className="panel pf-section"><p>已有视频不必重新生成。可在当前作品的Agent中心选择分集并创建流程，再使用「全片分段语义复核」；建立流程和分段草案都不调用模型。</p><Link className="outline-button" to="/agents">打开本地分段视觉复核</Link><Link className="outline-button" to="/rework-orders">查看修改单</Link></section>
  <QcChecklist/>
  <div className="quality-grid">
   <section className="quality-left">
    <div className="panel quality-config"><div className="image-section-title"><ClipboardCheck size={16}/><b>审核项目配置</b></div>
     <label className="video-field">项目名称<input value={project} onChange={e=>setProject(e.target.value)}/></label>
     <div className="quality-check-list">{checks.map(c=><label className={`quality-check ${selected.includes(c.id)?'active':''}`} key={c.id}><input type="checkbox" checked={selected.includes(c.id)} onChange={()=>toggle(c.id)}/><c.icon size={17}/><span><b>{c.label}</b><small>{c.desc}</small></span></label>)}</div>
     <label className="video-field">人物 / 场景参考说明<textarea rows={3} value={referenceNotes} onChange={e=>setReferenceNotes(e.target.value)} placeholder="填写角色标准外貌、服装版本、场景设定、道具状态等审核依据…"/></label>
    </div>
    <div className="panel quality-media"><div className="editor-panel-heading"><b>待审核素材与镜头</b><button className="outline-button" onClick={addItem}><Plus size={13}/> 添加素材</button></div>
     {!items.length&&<div className="quality-empty-small">尚未添加审核素材。可以逐个添加视频、图片或音频，并关联镜头编号。</div>}
     {items.map((it,i)=><div className="quality-media-item" key={it.id}><div className="quality-media-title"><b>素材 {String(i+1).padStart(2,'0')}</b><button className="icon-button" onClick={()=>remove(it.id)}><Trash2 size={13}/></button></div><div className="quality-fields"><label>素材名称<input value={it.name} onChange={e=>patch(it.id,{name:e.target.value})}/></label><label>素材类型<select value={it.type} onChange={e=>patch(it.id,{type:e.target.value as any})}><option value="video">视频</option><option value="image">图片</option><option value="audio">音频</option></select></label><label>镜头编号<input value={it.shotId} onChange={e=>patch(it.id,{shotId:e.target.value})} placeholder="如 EP01-SC02- SH03"/></label><label>关联角色<input value={it.expectedCharacter} onChange={e=>patch(it.id,{expectedCharacter:e.target.value})} placeholder="角色名称（可选）"/></label><label className="quality-media-id">媒体 ID<input value={it.mediaId} onChange={e=>patch(it.id,{mediaId:e.target.value})} placeholder="上传后自动填写，也可手动输入"/></label></div><label className="quality-file-button"><FileVideo size={14}/>{files[it.id]?.name||'选择并上传素材'}<input type="file" accept={it.type==='video'?'video/*':it.type==='audio'?'audio/*':'image/*'} disabled={uploadBusy} onChange={e=>{const f=e.target.files?.[0];if(f)upload(it,f)}}/></label></div>)}
     <button className="primary-button quality-run" onClick={runReview} disabled={busy||uploadBusy}>{busy?<><LoaderCircle size={14} className="spin"/> 正在提交审核…</>:<><ShieldCheck size={14}/> 开始质量审核</>}</button>
     {message&&<div className="analysis-message warn"><AlertTriangle size={14}/><span>{message}</span></div>}
    </div>
   </section>
   <section className="quality-right">
    <div className="panel quality-report"><div className="editor-panel-heading"><div><b>审核报告</b><small>展示后端真实返回的检测结果</small></div><span>{report?.status||'等待审核'}</span></div>
     {report?<><div className="quality-score"><div><strong>{score??'—'}</strong><small>综合评分 / 100</small></div><div className="quality-counts"><span>严重 <b>{counts.critical}</b></span><span>高 <b>{counts.high}</b></span><span>中 <b>{counts.medium}</b></span><span>低 <b>{counts.low}</b></span></div></div>
      {merged.length>0&&<div className="quality-finding-summary"><span className={pendingCount?'pending':'done'}>{pendingCount?`还有 ${pendingCount} 项未闭环（待修 + 已修待确认）`:'问题项已全部闭环'}</span>{FINDING_STATUS_OPTIONS.map(s=><span key={s} className={`finding-tally ${s}`}>{FINDING_STATUS_LABEL[s]} <b>{merged.filter(f=>f.status===s).length}</b></span>)}</div>}
      {merged.length?merged.map(f=><div className={`quality-finding finding-${f.status}`} key={f.id}><div className="quality-finding-top"><span className={`severity ${f.severity}`}>{sev(f.severity)}</span><b>{f.title}</b><small>{f.shotId||'未关联镜头'}</small></div><p>{f.detail}</p>{f.suggestion&&<div className="quality-suggestion">修复建议：{f.suggestion}</div>}
       <div className="quality-finding-actions">
        <label className="finding-status">处置状态<select value={f.status} disabled={findingBusy===f.id} onChange={e=>setFindingStatus(f,e.target.value as FindingStatus)}>{FINDING_STATUS_OPTIONS.map(s=><option key={s} value={s}>{FINDING_STATUS_LABEL[s]}</option>)}</select></label>
        {checklist.length>0&&<label className="finding-status">对照检查项<select value={f.item_code||''} disabled={findingBusy===f.id} onChange={e=>attachItemCode(f,e.target.value)}>
         {f.item_code?<option value={f.item_code}>{f.item_code}</option>:<option value="">未挂编号</option>}
         <optgroup label="06 代表镜头试拍">{checklist.filter(c=>c.stage==='trial').map(c=><option key={c.code} value={c.code}>{c.code} {c.title}</option>)}</optgroup>
         <optgroup label="08 成片审看">{checklist.filter(c=>c.stage==='final').map(c=><option key={c.code} value={c.code}>{c.code} {c.title}</option>)}</optgroup>
        </select></label>}
        {f.task_id?<Link className="finding-task" to="/tasks" title={f.task_id}>工单 {String(f.task_id).slice(0,8)} → 任务中心</Link>:<span className="finding-task muted">无关联工单</span>}
        <button className="outline-button" disabled={retrying===f.id} onClick={()=>createRework(f)}>{retrying===f.id?<LoaderCircle size={12} className="spin"/>:<RefreshCw size={12}/>} 创建返工任务</button>
       </div>
       {f.status==='fixed'&&<small className="finding-hint">已修待确认：人工看过成片再改成「已确认」，闭环才算完成。</small>}
      </div>):<div className="quality-empty-small">本次报告未返回具体问题项，或任务仍在执行中。</div>}</>:<div className="quality-empty"><div><ShieldCheck size={30}/></div><b>等待质量审核</b><span>添加素材并选择审核项目后，系统会显示真实审核报告。</span></div>}
    </div>
    {report?.limitations?.length>0&&<div className="panel quality-score-guide"><b><AlertTriangle size={14}/> 本次审核范围与限制</b><p>以下项目尚未由专用视觉模型自动判断，请人工复核：</p><ul>{report.limitations.map((x:string,i:number)=><li key={i}>{x}</li>)}</ul><small>评分范围：{report.score_scope==='technical_checks_only'?'仅技术检测':'未生成综合评分'}。人物一致性和镜头语义连续性不包含在该分数内。</small></div>}
    <div className="panel quality-score-guide"><b><CheckCircle2 size={14}/> 审核规则说明</b><p>人物一致性应以角色定妆参考图和资产版本为依据；镜头连续性需结合分镜顺序；音画同步需分析音频与口型时间戳；技术质量可通过 FFprobe / FFmpeg 检测。AI 视觉判断应提供置信度和人工复核入口。</p></div>
   </section>
  </div>
 </div>
}
