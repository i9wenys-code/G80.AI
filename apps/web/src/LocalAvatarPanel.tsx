import {useEffect,useRef,useState} from 'react'
import {api,API_BASE} from './api'
import type {Run} from './AgentStudio'

type Source={id:string;filename:string;mime_type:string}
type Job={id:string;status:string;request_id:string;error?:string;spec:{shot_id:string;audio_duration_sec:number};result?:{media_id?:string;video_url?:string;sha256?:string;prompt_id?:string;stale?:boolean}}
type ClipOption={name:string;hint:string;recommended:boolean}
type Cap={available:boolean;blocking:string[];limits:string[];clip_options?:ClipOption[]}
const labels:Record<string,string>={queued:'排队中',running:'正在本机生成',review:'已生成，待人工审片',approved:'已人工确认',rejected:'已人工退回，结果保留',failed:'失败',needs_attention:'结果未知，先核对服务端',cancelled:'已取消排队',stale:'上游或审片阶段已变化，旧产物保留'}
export default function LocalAvatarPanel({projectId,run,shots,onComplete}:{projectId:string;run:Run;shots:{id:string;scene:string}[];onComplete:(r:Run)=>void}){
 const base=`/api/v1/projects/${projectId}/agents/${run.id}/avatar`
 const alive=useRef(true),request=useRef(crypto.randomUUID())
 const [sources,setSources]=useState<Source[]>([]),[jobs,setJobs]=useState<Job[]>([]),[cap,setCap]=useState<Cap|null>(null)
 const [shot,setShot]=useState(shots[0]?.id||''),[image,setImage]=useState(''),[audio,setAudio]=useState(''),[seed,setSeed]=useState(81237)
 const [clipModel,setClipModel]=useState('')
 const [prompt,setPrompt]=useState('A single adult host faces the camera. Speak naturally with lips matching the provided audio. Preserve the reference face, hairstyle, clothing and background. Fixed camera, natural subtle expression.')
 const [ack,setAck]=useState(false),[newAttempt,setNewAttempt]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState('')
 const [rejection,setRejection]=useState<Record<string,string>>({})
 const [checks,setChecks]=useState<Record<string,{identity?:boolean;sync?:boolean;performance?:boolean}>>({})
 const eligible=run.steps.some(s=>s.role==='producer'&&s.status==='approved'&&(s.proposal as Record<string,unknown>|null)?.strategy==='avatar_lipsync')
 const can=run.project_id===projectId&&run.stage===4&&!run.stale&&['ready','rejected','failed','needs_attention'].includes(run.status)&&eligible
 useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[])
 useEffect(()=>{setAck(false)},[run.revision])
 async function load(){const data=await api<{sources:Source[];jobs:Job[]}>(base);if(alive.current){setSources(data.sources||[]);setJobs(data.jobs||[])}}
 useEffect(()=>{void load().catch(e=>{if(alive.current)setMessage((e as Error).message)})},[base,run.revision])
 useEffect(()=>{if(!jobs.some(j=>['queued','running'].includes(j.status)))return;const timer=setInterval(()=>{void load().catch(e=>{if(alive.current)setMessage((e as Error).message)})},4000);return()=>clearInterval(timer)},[base,jobs])
 function changed(){setAck(false);request.current=crypto.randomUUID()}
 async function act(fn:()=>Promise<void>){setBusy(true);setMessage('');try{await fn()}catch(e){if(alive.current)setMessage((e as Error).message)}finally{if(alive.current)setBusy(false)}}
 async function refreshRun(){const result=await api<Run>(`/api/v1/projects/${projectId}/agents/${run.id}`);if(alive.current)onComplete(result)}
 async function inspect(){await act(async()=>{const data=await api<Cap>(base+'/capabilities');if(alive.current){setCap(data);if(!clipModel&&data.clip_options?.length){const rec=data.clip_options.find(c=>c.recommended)||data.clip_options[0];setClipModel(rec.name)}setAck(false);setMessage(data.available?'节点和模型预检通过；尚不代表口型质量合格。':data.blocking.join('；'))}})}
 async function upload(file:File){await act(async()=>{
  if(!can)throw Error('当前作品或流程已变化，请先刷新。')
  if(!shot)throw Error('请先选择镜头。')
  const isImage=file.type.startsWith('image/');if(!isImage&&!file.type.startsWith('audio/'))throw Error('请选择人物图片或音频。')
  if(file.size>(isImage?8:50)*1024*1024)throw Error(isImage?'图片最多8MB。':'音频最多50MB。')
  const data=new FormData();data.append('file',file);data.append('purpose','local-avatar-input')
  const media=await api<{media_id:string}>('/api/v1/media/upload',{method:'POST',body:data})
  await api(`/api/v1/projects/${projectId}/media`,{method:'POST',body:JSON.stringify({episode_no:run.episode_no,shot_id:shot,media_id:media.media_id,kind:isImage?'keyframe':'voice'})})
  if(alive.current){if(isImage)setImage(media.media_id);else setAudio(media.media_id);changed();await load();setMessage('已保存在本机并关联本集；尚未开始生成。')}
 })}
 async function submit(){await act(async()=>{
  const job=await api<Job>(base,{method:'POST',body:JSON.stringify({revision:run.revision,request_id:request.current,execution_mode:'local',shot_id:shot,image_media_id:image,audio_media_id:audio,clip_model:clipModel||undefined,prompt,seed,confirmed:ack,new_attempt_authorized:newAttempt})})
  if(alive.current){setAck(false);setNewAttempt(false);setMessage('任务已保存：'+(labels[job.status]||job.status)+'。相同输入默认返回已有任务。');await load()}
 })}
 if(run.project_id!==projectId||!eligible&&run.profile!=='avatar')return null
 return <section className="pf-preview"><h3>本地数字人音频驱动</h3><p>使用人物参考图与0～8秒音频，生成新的说话视频。音频会参与联合采样；不是对已有视频后期改口型。实验性结果必须播放核对，默认不纳入交付。</p>
 {!eligible&&<p>请先将制片方案设为「虚拟人口型」并批准，再提交数字人任务。</p>}
 <div className="agent-controls"><button className="outline-button" disabled={busy} onClick={()=>void inspect()}>检查数字人本机能力</button><button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{await load();await refreshRun()})}>刷新数字人任务与流程</button><button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{await api(base+'/recover',{method:'POST',body:'{}'});await load();setMessage('已核对过期执行租约，没有重新提交模型。')})}>核对中断任务</button></div>
 {cap&&<><p role="status">{cap.available?'本机工作流可执行，质量仍待审阅':'本机能力未就绪'}</p><ul>{[...cap.blocking,...cap.limits].map(text=><li key={text}>{text}</li>)}</ul></>}
 <div className="agent-controls"><label>数字人镜头<select aria-label="数字人镜头" value={shot} onChange={e=>{setShot(e.target.value);changed()}}>{shots.map(s=><option key={s.id} value={s.id}>{s.id} · {s.scene}</option>)}</select></label>
 <label>本集人物参考<select aria-label="数字人人物参考" value={image} onChange={e=>{setImage(e.target.value);changed()}}><option value="">选择已关联图片</option>{sources.filter(s=>s.mime_type.startsWith('image/')).map(s=><option key={s.id} value={s.id}>{s.filename}</option>)}</select></label>
 <label>本集驱动音频<select aria-label="数字人驱动音频" value={audio} onChange={e=>{setAudio(e.target.value);changed()}}><option value="">选择已关联音频</option>{sources.filter(s=>s.mime_type.startsWith('audio/')).map(s=><option key={s.id} value={s.id}>{s.filename}</option>)}</select></label>
 <label>文本编码器<select aria-label="数字人文本编码器" value={clipModel} onChange={e=>{setClipModel(e.target.value);changed()}} disabled={!cap?.clip_options?.length}><option value="">先点击「检查本机能力」加载</option>{cap?.clip_options?.map(c=><option key={c.name} value={c.name}>{c.name}{c.recommended?'（推荐）':''}</option>)}</select></label>
 <label>导入参考图或短音频<input aria-label="导入数字人素材" type="file" accept="image/png,image/jpeg,image/webp,audio/*" disabled={busy||!can} onChange={e=>{const file=e.target.files?.[0];if(file)void upload(file);e.target.value=''}}/></label></div>
 {clipModel&&cap?.clip_options?.length?<p role="note">{cap.clip_options.find(c=>c.name===clipModel)?.hint}</p>:null}
 {image&&<img alt="数字人人物参考" style={{maxHeight:180,maxWidth:'100%'}} src={API_BASE+'/api/v1/media/'+image+'/file'}/>}{audio&&<audio controls src={API_BASE+'/api/v1/media/'+audio+'/file'}/>}
 <label className="script-field">表演与画面要求<textarea aria-label="数字人表演要求" value={prompt} maxLength={1200} onChange={e=>{setPrompt(e.target.value);changed()}}/></label>
 <label>种子<input aria-label="数字人种子" type="number" min={0} max={4294967295} value={seed} onChange={e=>{setSeed(Number(e.target.value));changed()}}/></label>
 <label className="agent-check"><input aria-label="允许数字人新尝试" type="checkbox" checked={newAttempt} onChange={e=>{setNewAttempt(e.target.checked);changed()}}/> 明确另起一次生成；未勾选时相同输入沿用已有任务，失败也不自动重试</label>
 <label className="agent-check"><input aria-label="确认本地数字人生成" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)}/> 已核对人物与音频，确认在本机生成；随后播放审片，不把出片当作口型已通过</label>
 <button className="primary-button" disabled={busy||!can||!cap?.available||!ack||!image||!audio||!shot||prompt.trim().length<4||!Number.isInteger(seed)} onClick={()=>void submit()}>提交本地数字人生成</button>
 {message&&<p role="status">{message}</p>}
 {jobs.map(job=><div className="pf-preview" key={job.id}><b>{labels[job.status]||job.status}</b><p>{job.spec.shot_id} · 音频 {job.spec.audio_duration_sec.toFixed(2)}秒 · {job.id}</p>{job.error&&<p role="alert">{job.error}</p>}{job.result?.prompt_id&&<p>ComfyUI任务：{job.result.prompt_id}</p>}
 {job.status==='queued'&&<button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{await api(base+'/'+job.id+'/cancel',{method:'POST',body:'{}'});await load()})}>取消数字人排队</button>}
 {job.result?.video_url&&<video controls preload="metadata" style={{maxWidth:'100%',maxHeight:360}} src={API_BASE+job.result.video_url}/>}
 {job.status==='review'&&<><p>没有自动口型评分。播放核对后分别确认；结果仍需到「分集文件与版本」手动选择是否纳入交付。</p>{(['identity','sync','performance'] as const).map((key,i)=><label className="agent-check" key={key}><input aria-label={['确认数字人人物','确认数字人嘴型','确认数字人表演'][i]} type="checkbox" checked={!!checks[job.id]?.[key]} onChange={e=>setChecks(old=>({...old,[job.id]:{...old[job.id],[key]:e.target.checked}}))}/>{['人物与参考一致','对白、嘴型及音画时间关系可接受','表演与画面无明显异常'][i]}</label>)}<button className="outline-button" disabled={busy||run.stale||!checks[job.id]?.identity||!checks[job.id]?.sync||!checks[job.id]?.performance} onClick={()=>void act(async()=>{await api(base+'/'+job.id+'/review',{method:'POST',body:JSON.stringify({sha256:job.result?.sha256,identity_confirmed:true,sync_confirmed:true,performance_confirmed:true})});await load();setMessage('人工审片确认已保存；没有生成自动口型评分，也没有自动发布。')})}>保存数字人人工审片</button><label className="script-field">退回原因<textarea aria-label="数字人退回原因" maxLength={1000} value={rejection[job.id]||''} onChange={e=>setRejection(old=>({...old,[job.id]:e.target.value}))}/></label><button className="outline-button" disabled={busy||run.stale||!rejection[job.id]?.trim()} onClick={()=>void act(async()=>{await api(base+'/'+job.id+'/review',{method:'POST',body:JSON.stringify({sha256:job.result?.sha256,decision:'reject',note:rejection[job.id]})});await load();setMessage('退回原因已保存，原产物保留，没有自动重新生成。')})}>退回数字人结果</button></>}
 </div>)}
 </section>
}
