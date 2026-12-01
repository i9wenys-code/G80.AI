import {useEffect,useRef,useState} from 'react'
import {api,API_BASE} from './api'
type Side={episode_no:number;media_id:string;start_sec:number;end_sec:number;shot_id:string|null}
type Episode={episode_no:number;title:string;media:{id:string;filename:string}[];shots:{id:string;scene:string}[]}
type Finding={category:string;description:string;evidence:string;frame_indices:number[];suggestion:string}
type Job={id:string;status:string;revision:number;current?:boolean;stale_reason?:string;error?:string;sources:Side[];spec:{expected:string};report:null|{motion:{sides:{decoded_frames:number;transitions:number;hints:{kind:string;start_sec:number;end_sec:number}[]}[]};visual:null|{observations:string;verdict:string;issues:Finding[];uncertainty:string[]};asset_comparison:unknown;uncovered:string[]};events:unknown[];actions:{task_id:string}[]}
const empty:Side={episode_no:1,media_id:'',start_sec:0,end_sec:1,shot_id:null}
const states:Record<string,string>={queued:'排队中',running:'本机检查中',review:'待人工复核',reviewed_scope:'已记录本次范围复核',needs_revision:'需返工',failed:'检查失败',needs_attention:'中断，需核对'}
export default function ContinuityPanel({projectId}:{projectId:string}){
 const [episodes,setEpisodes]=useState<Episode[]>([]),[jobs,setJobs]=useState<Job[]>([]),[job,setJob]=useState<Job|null>(null)
 const [sides,setSides]=useState<Side[]>([{...empty},{...empty,start_sec:1,end_sec:2}]),[relation,setRelation]=useState('adjacent_shots'),[expected,setExpected]=useState('')
 const [visual,setVisual]=useState(false),[visualAck,setVisualAck]=useState(false),[cache,setCache]=useState(false),[ack,setAck]=useState(false)
 const [note,setNote]=useState(''),[evidence,setEvidence]=useState(false),[limits,setLimits]=useState(false),[processAck,setProcessAck]=useState(false)
 const [busy,setBusy]=useState(false),[notice,setNotice]=useState('');const generation=useRef(0),selected=useRef('')
 const base='/api/v1/projects/'+encodeURIComponent(projectId)+'/continuity-reviews'
 async function refresh(g=generation.current){
  const data=await api<{episodes:Episode[];jobs:Job[]}>(base)
  if(g!==generation.current)return
  setEpisodes(Array.isArray(data?.episodes)?data.episodes:[]);setJobs(Array.isArray(data?.jobs)?data.jobs:[])
  if(selected.current){const detail=await api<Job>(base+'/'+selected.current);if(g===generation.current&&selected.current===detail.id)setJob(detail)}
 }
 useEffect(()=>{const g=++generation.current;selected.current='';setJob(null);setJobs([]);setEpisodes([]);setSides([{...empty},{...empty,start_sec:1,end_sec:2}]);setVisual(false);setAck(false);setVisualAck(false);setNote('');setEvidence(false);setLimits(false);setNotice('');setBusy(false)
  void refresh(g).catch(e=>{if(g===generation.current)setNotice(String(e.message))})
  const t=setInterval(()=>void refresh(g).catch(()=>{}),4000);return()=>{generation.current++;clearInterval(t)}
 },[projectId])
 async function action(fn:()=>Promise<void>){const g=generation.current;setBusy(true);setNotice('');try{await fn()}catch(e){if(g===generation.current)setNotice(e instanceof Error?e.message:String(e))}finally{if(g===generation.current)setBusy(false)}}
 async function post(path:string,body:unknown){return api<Job>(base+path,{method:'POST',body:JSON.stringify(body)})}
 async function choose(id:string){selected.current=id;setJob(null);setNote('');setEvidence(false);setLimits(false);setProcessAck(false);const g=generation.current;const next=await api<Job>(base+'/'+id);if(g===generation.current&&selected.current===id)setJob(next)}
 function side(i:number,patch:Partial<Side>){setSides(old=>old.map((s,n)=>n===i?{...s,...patch}:s));setAck(false);setVisualAck(false)}
 const valid=sides.every(s=>s.media_id&&s.end_sec-s.start_sec>=1&&s.end_sec-s.start_sec<=10)&&expected.trim()&&ack&&(!visual||visualAck)
 const reviewable=job?.current&&['review','reviewed_scope','needs_revision'].includes(job.status)
 return <details className="pf-preview"><summary>多镜头与跨集连续性对照</summary>
 <p>选择A末端与B起始，每侧1～10秒。默认扫描所选片段全部解码帧，生成静止／突变提示。光流不理解动作；四张交界样本不能证明完整动作、身份或跨集一致性。不会改写原片、资产或自动重生成。</p>
 {!episodes.some(e=>e.media.length>0)&&<p>当前项目尚无可选分集视频。请先保存分集，再在生产流程中登记本集视频或成片。</p>}
 {sides.map((s,i)=>{const ep=episodes.find(e=>e.episode_no===s.episode_no);return <fieldset key={i}><legend>{i===0?'A · 前镜头末端':'B · 后镜头起始'}</legend><div className="agent-controls">
 <label>集数<select aria-label={'连续性集数'+i} value={s.episode_no} onChange={e=>side(i,{episode_no:Number(e.target.value),media_id:'',shot_id:null})}><option value="">选择分集</option>{episodes.map(e=><option key={e.episode_no} value={e.episode_no}>第{e.episode_no}集 · {e.title}</option>)}</select></label>
 <label>本集视频<select aria-label={'连续性视频'+i} value={s.media_id} onChange={e=>side(i,{media_id:e.target.value})}><option value="">选择本集已登记视频</option>{ep?.media.map(m=><option key={m.id} value={m.id}>{m.filename}</option>)}</select></label>
 <label>对应分镜<select aria-label={'连续性分镜'+i} value={s.shot_id||''} onChange={e=>side(i,{shot_id:e.target.value||null})}><option value="">不绑定镜头（不判断剧情符合）</option>{ep?.shots.map(t=><option key={t.id} value={t.id}>{t.id} · {t.scene}</option>)}</select></label>
 <label>起点秒<input aria-label={'连续性起点'+i} type="number" min={0} max={600} step="0.1" value={s.start_sec} onChange={e=>side(i,{start_sec:Number(e.target.value)})}/></label>
 <label>终点秒<input aria-label={'连续性终点'+i} type="number" min={0} max={600} step="0.1" value={s.end_sec} onChange={e=>side(i,{end_sec:Number(e.target.value)})}/></label></div></fieldset>})}
 <label className="script-field">关系<select aria-label="连续性关系" value={relation} onChange={e=>{setRelation(e.target.value);setAck(false)}}><option value="adjacent_shots">相邻镜头</option><option value="episode_transition">跨集衔接</option><option value="intentional_change">导演有意变化</option></select></label>
 <label className="script-field">导演预期／允许变化<textarea aria-label="连续性导演预期" maxLength={2000} value={expected} onChange={e=>{setExpected(e.target.value);setAck(false)}} placeholder="例如：同一时间地点，角色外套与手中信封应延续；允许反打改变画面方向。"/></label>
 <label className="agent-check"><input aria-label="启用本机视觉对照" type="checkbox" checked={visual} onChange={e=>{setVisual(e.target.checked);setVisualAck(false)}}/> 额外使用本机视觉模型对照四张交界样本</label>
 {visual&&<><label className="agent-check"><input aria-label="授权一次本机视觉对照" type="checkbox" checked={visualAck} onChange={e=>setVisualAck(e.target.checked)}/> 授权一次本机视觉调用，不调用云端、不自动重试</label><label className="agent-check"><input type="checkbox" checked={cache} onChange={e=>setCache(e.target.checked)}/> 显存不足时允许释放空闲ComfyUI模型缓存（不清任务）</label></>}
 <label className="agent-check"><input aria-label="确认连续性片段范围" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)}/> 已核对两侧集数、时间范围和导演预期</label>
 <button className="primary-button" disabled={busy||!valid||jobs.some(j=>['queued','running'].includes(j.status))} onClick={()=>void action(async()=>{const g=generation.current;const next=await post('',{request_key:crypto.randomUUID(),sides,relation,expected,use_visual_model:visual,visual_call_authorized:visualAck,allow_idle_cache_release:cache,confirmed:ack});if(g!==generation.current)return;selected.current=next.id;setJob(next);setAck(false);setNotice('对照任务已保存并排队；尚未形成质量结论。');await refresh(g)})}>保存并开始本机对照</button>
 <button className="outline-button" disabled={busy} onClick={()=>void action(()=>refresh())}>刷新连续性记录</button>
 {notice&&<p role="status">{notice}</p>}
 <label className="script-field">已保存对照（最近30条）<select aria-label="已保存连续性记录" value={job?.id||''} onChange={e=>{const id=e.target.value;if(id)void action(()=>choose(id))}}><option value="">选择对照记录</option>{jobs.map(j=><option key={j.id} value={j.id}>{states[j.status]||j.status} · {j.id}</option>)}</select></label>
 {job&&<div><h4>{states[job.status]||job.status}</h4><p>预期：{job.spec.expected}</p>{job.error&&<p role="alert">{job.error}</p>}
 {job.current===false&&<p role="alert">基准已变化：{job.stale_reason}。历史证据保留，请新建对照。</p>}
 <div className="agent-controls">{job.sources.map((s,i)=><div key={i} style={{flex:'1 1 240px',minWidth:0}}><p>{i===0?'A':'B'} · 第{s.episode_no}集 · {s.start_sec}～{s.end_sec}秒 · {s.shot_id||'未绑定镜头'}</p><video style={{width:'100%',maxHeight:300}} controls preload="metadata" src={API_BASE+'/api/v1/media/'+encodeURIComponent(s.media_id)+'/file#t='+s.start_sec+','+s.end_sec}/></div>)}</div>
 {job.report&&<><h4>已保存证据</h4><div className="agent-controls">{[0,1,2,3].map(i=><figure key={i} style={{flex:'1 1 140px',margin:0}}><img style={{maxWidth:'100%',maxHeight:220}} src={API_BASE+base+'/'+job.id+'/frames/'+i} alt={(i<2?'A末端':'B起始')+'证据'+i}/><figcaption>证据{i} · {i<2?'A末端':'B起始'}</figcaption></figure>)}</div>
 {job.report.motion.sides.map((s,i)=><div key={i}><p>{i===0?'A':'B'}：完整解码{s.decoded_frames}帧，检查{s.transitions}次帧间变化。共{s.hints.length}条阈值提示，不是错误判定。</p><details><summary>静止／突变提示</summary>{s.hints.map((h,n)=><p key={n}>{h.kind==='static'?'近似静止':'画面变化较大'}：片内{h.start_sec}～{h.end_sec}秒</p>)}</details></div>)}
 <details><summary>固定资产引用对照（事实记录）</summary><pre className="agent-source">{JSON.stringify(job.report.asset_comparison,null,2)}</pre></details>
 {job.report.visual?<><p>{job.report.visual.observations}</p>{job.report.visual.issues.map((f,i)=><div className="pf-preview" key={i}><p>{f.category} · {f.description}</p><p>依据帧{f.frame_indices.join('、')}：{f.evidence}</p><p>建议：{f.suggestion}</p><button className="outline-button" disabled={busy||!job.current} onClick={()=>void action(async()=>{const r=await api<{task_id:string}>(base+'/'+job.id+'/rework',{method:'POST',body:JSON.stringify({revision:job.revision,issue_index:i,confirmed:true})});setNotice('已保存人工返工单：'+r.task_id+'；没有重生成。');await refresh()})}>建立人工返工单（不重生成）</button></div>)}<p>模型未覆盖：{job.report.visual.uncertainty.join('；')}</p></>:<p>本次没有调用视觉模型，不作人物、服装或场景语义判断。</p>}
 <p>未覆盖：{job.report.uncovered.join('；')}</p><label className="script-field">人工意见<textarea aria-label="连续性人工意见" value={note} onChange={e=>setNote(e.target.value)} maxLength={2000}/></label>
 <label className="agent-check"><input aria-label="确认连续性证据" type="checkbox" checked={evidence} onChange={e=>setEvidence(e.target.checked)}/> 已播放两侧片段并核对证据和导演预期</label><label className="agent-check"><input aria-label="确认连续性范围限制" type="checkbox" checked={limits} onChange={e=>setLimits(e.target.checked)}/> 确认仅复核本次范围，不代表全片或整季通过</label>
 {(['reviewed_scope','needs_revision'] as const).map(d=><button key={d} className="outline-button" disabled={busy||!reviewable||!evidence||!limits||!note.trim()} onClick={()=>void action(async()=>{await post('/'+job.id+'/review',{revision:job.revision,decision:d,evidence_checked:evidence,limits_acknowledged:limits,note});setNotice('人工复核意见已保存。');await refresh()})}>{d==='reviewed_scope'?'保存本次范围复核':'保存需返工意见'}</button>)}
 <a className="outline-button" href={API_BASE+base+'/'+job.id+'/export'} download>导出对照记录JSON</a><details><summary>人工记录与返工历史</summary><pre className="agent-source">{JSON.stringify({events:job.events,actions:job.actions},null,2)}</pre></details></>}
 {job.status==='needs_attention'&&<><label className="agent-check"><input type="checkbox" checked={processAck} onChange={e=>setProcessAck(e.target.checked)}/> 已核对本机执行进程</label><button className="outline-button" disabled={busy||!processAck} onClick={()=>void action(async()=>{await post('/'+job.id+'/recover',{revision:job.revision,process_checked:processAck});setNotice('已收集原完成结果，没有重新调用模型。');await refresh()})}>收集已有完成结果（不重试）</button></>}
 </div>}</details>
}
