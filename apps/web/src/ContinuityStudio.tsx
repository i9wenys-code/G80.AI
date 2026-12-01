import { useEffect, useState } from 'react'
import { api } from './api'
import { Users, Plus, Trash2, Upload, RefreshCw, Save, ScanFace, Shirt, Camera, CheckCircle2, AlertTriangle, LoaderCircle, Link2, Sparkles, ShieldCheck } from 'lucide-react'

type Character={id:string;name:string;description:string;face_traits:string;hair:string;costume:string;accessories:string;reference_media_id:string;reference_url?:string;reference_views?:{view:string;media_id:string;url?:string}[];visual_style?:string;negative_traits?:string}
type Shot={id:string;shot_id:string;scene:string;description:string;character_id:string;costume_note:string;reference_media_id:string;reference_url?:string;reference_views?:{view:string;media_id:string;url?:string}[];visual_style?:string;negative_traits?:string}
type Finding={category:string;severity:string;detail:string;suggestion?:string}
type VisualView={view:string;label:string;media_id:string;status:string;score:number|null;similarity?:number;method:string;message:string}
type VisualCheck={status:string;similarity_score:number|null;message:string;identity_verified:boolean;limitations:string;method?:string;best_view?:string;views?:VisualView[];scored_views?:number;embedding?:{available:boolean;provider:string;model:string;reason:string;thresholds:{match:number;review:number}};coarse_fallback?:{available:boolean;reason?:string}}
type IdentityCapability={mode:string;embedding:{available:boolean;provider:string;model:string;reason:string;providers:{name:string;model:string;available:boolean;reason:string}[]};fallback:{available:boolean;reason?:string;path?:string};thresholds:{match:number;review:number};notes:string[]}
const STATUS_LABEL:Record<string,string>={likely_same_person:'同人可能性高',review_required:'需人工复核',likely_different_person:'差异明显',coarse_match:'粗筛相近',unavailable:'不可用'}
const blankCharacter=():Character=>({id:crypto.randomUUID(),name:'新角色',description:'',face_traits:'',hair:'',costume:'',accessories:'',reference_media_id:'',reference_views:[],visual_style:'',negative_traits:''})
const blankShot=():Shot=>({id:crypto.randomUUID(),shot_id:'镜头 01',scene:'',description:'',character_id:'',costume_note:'',reference_media_id:'',reference_views:[],visual_style:'',negative_traits:''})
export default function ContinuityStudio(){
 const [characters,setCharacters]=useState<Character[]>([])
 const [shots,setShots]=useState<Shot[]>([])
 const [selected,setSelected]=useState('')
 const [busy,setBusy]=useState(false)
 const [uploading,setUploading]=useState(false)
 const [message,setMessage]=useState('')
 const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('local')
 const [cloudConsent,setCloudConsent]=useState(false)
 const [referenceView,setReferenceView]=useState('front')
 const [findings,setFindings]=useState<Finding[]>([])
 const [score,setScore]=useState<number|null>(null)
 const [analysisId,setAnalysisId]=useState('')
 const [visualChecks,setVisualChecks]=useState<Record<string,VisualCheck>>({})
 const [capability,setCapability]=useState<IdentityCapability|null>(null)
 const current=characters.find(c=>c.id===selected)||characters[0]
 useEffect(()=>{load()},[])
 async function load(){
  setBusy(true)
  try{const [c,s]=await Promise.all([api<any>('/api/v1/continuity/characters'),api<any>('/api/v1/continuity/shots')]);const cs=Array.isArray(c)?c:(c.items||[]);const ss=Array.isArray(s)?s:(s.items||[]);setCharacters(cs);setShots(ss);if(cs[0])setSelected(cs[0].id);setMessage(`已加载 ${cs.length} 个角色、${ss.length} 个镜头关联。`)}
  catch(e){setMessage(e instanceof Error?e.message:'连续性档案接口暂不可用。可先创建本页草稿，后端接通后保存。')}
  finally{setBusy(false)}
  // 能力探测单独请求：旧后端没有这个接口时整页照常用，只是不显示能力条。
  api<IdentityCapability>('/api/v1/continuity/identity-capability').then(setCapability).catch(()=>setCapability(null))
 }
 function patchCharacter(p:Partial<Character>){if(!current)return;setCharacters(v=>v.map(c=>c.id===current.id?{...c,...p}:c))}
 async function save(){
  setBusy(true)
  try{await api('/api/v1/continuity/characters',{method:'PUT',body:JSON.stringify({items:characters})});await api('/api/v1/continuity/shots',{method:'PUT',body:JSON.stringify({items:shots})});setMessage('角色档案与镜头关联已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'保存接口暂不可用。')}
  finally{setBusy(false)}
 }
 async function uploadReference(file?:File){
  if(!file||!current)return
  if(!file.type.startsWith('image/')){setMessage('参考图必须是图片文件。');return}
  setUploading(true)
  try{const fd=new FormData();fd.append('file',file);fd.append('purpose','character_continuity_reference');const r=await api<any>('/api/v1/media/upload',{method:'POST',body:fd});patchCharacter({reference_media_id:r.media_id||r.id||'',reference_url:r.url||r.preview_url});setMessage('人物参考图已上传，媒体 ID 已关联角色。')}
  catch(e){setMessage(e instanceof Error?e.message:'参考图上传失败。')}
  finally{setUploading(false)}
 }
 async function uploadAngleReference(file?:File){
  if(!file||!current)return
  if(!file.type.startsWith('image/')){setMessage('参考图必须是图片文件。');return}
  setUploading(true)
  try{
   const fd=new FormData();fd.append('file',file);fd.append('purpose',`character_reference_${referenceView}`)
   const r=await api<any>('/api/v1/media/upload',{method:'POST',body:fd})
   const ref={view:referenceView,media_id:r.media_id||r.id||'',url:r.url||r.preview_url}
   patchCharacter({reference_views:[...(current.reference_views||[]).filter(x=>x.view!==referenceView),ref]})
   setMessage(`${referenceView} 角度参考图已上传并关联角色。`)
  }catch(e){setMessage(e instanceof Error?e.message:'角度参考图上传失败。')}
  finally{setUploading(false)}
 }
 async function uploadShotFrame(shotId:string,file?:File){
  if(!file)return
  if(!file.type.startsWith('image/')){setMessage('镜头检测素材必须是图片。');return}
  setUploading(true)
  try{
   const fd=new FormData();fd.append('file',file);fd.append('purpose','continuity_shot_frame')
   const r=await api<any>('/api/v1/media/upload',{method:'POST',body:fd})
   patchShot(shotId,{reference_media_id:r.media_id||r.id||'',reference_url:r.url||r.preview_url})
   setMessage('镜头画面已上传。请保存档案后执行视觉粗筛。')
  }catch(e){setMessage(e instanceof Error?e.message:'镜头画面上传失败。')}
  finally{setUploading(false)}
 }
 async function checkShotVisual(shot:Shot){
  if(!shot.character_id||!shot.reference_media_id){setMessage('请先为镜头绑定角色并上传镜头画面。');return}
  setBusy(true)
  try{
   await save()
   const r=await api<VisualCheck>('/api/v1/continuity/visual-check',{method:'POST',body:JSON.stringify({character_id:shot.character_id,shot_media_id:shot.reference_media_id})})
   setVisualChecks(v=>({...v,[shot.id]:r}))
   setMessage('镜头视觉粗筛完成，请结合原图人工复核。')
  }catch(e){setMessage(e instanceof Error?e.message:'视觉粗筛失败。')}
  finally{setBusy(false)}
 }
 async function analyze(){
  if(!characters.length||!shots.length){setMessage('请至少建立一个角色和一个镜头关联。');return}
  if(mode!=='local'&&!cloudConsent){setMessage('云端或混合分析前，请授权发送角色参考图及镜头素材。');return}
  setBusy(true);setMessage('');setFindings([]);setScore(null)
  try{const r=await api<any>('/api/v1/continuity/analyze',{method:'POST',body:JSON.stringify({execution_mode:mode,cloud_upload_authorized:cloudConsent,characters,shots,checks:['face','hair','costume','accessories','scene','shot_continuity']})});setFindings(r.findings||[]);setScore(r.score??null);setAnalysisId(r.analysis_id||r.task_id||'');setMessage('连续性分析结果已返回，请逐项人工复核。')}
  catch(e){setMessage(e instanceof Error?e.message:'连续性分析接口暂不可用；未生成虚构评分。')}
  finally{setBusy(false)}
 }
 function addCharacter(){const c=blankCharacter();setCharacters(v=>[...v,c]);setSelected(c.id)}
 function addShot(){setShots(v=>[...v,blankShot()])}
 function patchShot(id:string,p:Partial<Shot>){setShots(v=>v.map(s=>s.id===id?{...s,...p}:s))}
 return <div className="page continuity-studio">
  <div className="page-title"><div><div className="eyebrow">CHARACTER IDENTITY · SHOT CONTINUITY</div><h1>多镜头人物一致性管理中心</h1><p>建立角色视觉圣经，将人物参考图、外观设定与每个镜头绑定，检查跨镜头身份和服装连续性。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={13}/> 刷新档案</button></div>
  <div className="continuity-toolbar panel"><div><b><Users size={15}/> 角色档案</b><small>{characters.length} 个角色 · 统一管理面部、发型、服装和配饰</small></div><div className="continuity-actions"><button className="outline-button" onClick={addCharacter}><Plus size={12}/> 新建角色</button><button className="primary-button" onClick={save} disabled={busy}><Save size={12}/> 保存档案</button></div></div>
  {capability&&<div className={`panel identity-cap ${capability.embedding.available?'ok':capability.fallback.available?'warn':'bad'}`}>
   <b>{capability.embedding.available?<CheckCircle2 size={14}/>:<AlertTriangle size={14}/>} 身份比对：{capability.embedding.available?`人脸嵌入已启用 · ${capability.embedding.provider} / ${capability.embedding.model}`:capability.fallback.available?'只有粗筛（未装人脸嵌入）':'暂不可用'}</b>
   <small>{capability.embedding.available?`余弦相似度 ≥ ${capability.thresholds.match} 记「同人可能性高」，< ${capability.thresholds.review} 记「差异明显」，中间为灰区需人工复核；判定线未在本机素材上校准。`:(capability.embedding.reason||capability.fallback.reason||'未检测到可用的人脸模型。')}</small>
   {!capability.embedding.available&&<small>启用路线一：把 face_detection_yunet_2023mar.onnx 与 face_recognition_sface_2021dec.onnx 放进 data\models\face\，重启工作台即生效，不用装新包。路线二：装 insightface + onnxruntime 并准备好 buffalo_l。两条都不需要重新打包。</small>}
  </div>}
  <div className="continuity-layout">
   <aside className="panel continuity-roster"><b>角色列表</b>{characters.map(c=><button key={c.id} className={current?.id===c.id?'active':''} onClick={()=>setSelected(c.id)}><span className="continuity-avatar"><Users size={15}/></span><span><b>{c.name}</b><small>{c.reference_media_id?'已绑定参考图':'待补充参考图'}</small></span></button>)}{!characters.length&&<p className="continuity-empty">暂无角色档案，点击“新建角色”开始。</p>}</aside>
   <section className="panel continuity-detail">{current?<><div className="continuity-section-title"><b><ScanFace size={15}/> 角色视觉圣经</b><button className="icon-button" onClick={()=>{setCharacters(v=>v.filter(c=>c.id!==current.id));setSelected(characters.find(c=>c.id!==current.id)?.id||'')}}><Trash2 size={13}/></button></div><label className="video-field">角色名称<input value={current.name} onChange={e=>patchCharacter({name:e.target.value})}/></label><label className="video-field">人物身份与背景<textarea rows={2} value={current.description} onChange={e=>patchCharacter({description:e.target.value})}/></label><label className="video-field">面部特征<input value={current.face_traits} onChange={e=>patchCharacter({face_traits:e.target.value})} placeholder="脸型、眼睛、眉形、显著特征"/></label><label className="video-field">发型与发色<input value={current.hair} onChange={e=>patchCharacter({hair:e.target.value})}/></label><label className="video-field">固定服装<input value={current.costume} onChange={e=>patchCharacter({costume:e.target.value})}/></label><label className="video-field">配饰与识别元素<input value={current.accessories} onChange={e=>patchCharacter({accessories:e.target.value})}/></label><div className="continuity-reference"><div><b><Camera size={14}/> 主参考图</b><small>{current.reference_media_id||'尚未绑定参考图'}</small></div>{current.reference_url&&<img src={current.reference_url} alt="角色参考图"/>}<label className="outline-button"><Upload size={12}/> {uploading?'上传中':'上传参考图'}<input type="file" accept="image/*" onChange={e=>uploadReference(e.target.files?.[0])}/></label></div><label className="video-field">整体视觉风格<input value={current.visual_style||''} onChange={e=>patchCharacter({visual_style:e.target.value})} placeholder="写实电影感 / 3D 漫剧 / 二次元厚涂"/></label><label className="video-field">禁止变化的特征<input value={current.negative_traits||''} onChange={e=>patchCharacter({negative_traits:e.target.value})} placeholder="不得改变眼睛颜色、脸型、标志性痣等"/></label><div className="continuity-reference"><div><b><Camera size={14}/> 多角度参考图</b><small>为跨镜头人物一致性准备正面、侧面、45 度和全身参考</small></div><div className="continuity-actions"><select value={referenceView} onChange={e=>setReferenceView(e.target.value)}><option value="front">正面</option><option value="left">左侧面</option><option value="right">右侧面</option><option value="three_quarter">45 度</option><option value="full_body">全身</option><option value="expression">标准表情</option></select><label className="outline-button"><Upload size={12}/> {uploading?'上传中':'上传角度图'}<input type="file" accept="image/*" onChange={e=>uploadAngleReference(e.target.files?.[0])}/></label></div>{(current.reference_views||[]).map(v=><div key={v.view} className="continuity-shot-row"><b>{v.view}</b><small>{v.media_id}</small>{v.url&&<img src={v.url} alt={v.view} style={{width:64,height:64,objectFit:'cover',borderRadius:8}}/>}</div>)}</div></>:<div className="continuity-empty">先创建一个角色档案。</div>}</section>
  </div>
  <section className="panel continuity-shots">
   <div className="continuity-section-title"><div><b><Link2 size={15}/> 镜头角色关联</b><small>每个镜头绑定出场角色，并记录该镜头服装与场景变化</small></div><button className="outline-button" onClick={addShot}><Plus size={12}/> 添加镜头</button></div>
   {shots.map(s=><div className="continuity-shot-row" key={s.id}>
    <label>镜头编号<input value={s.shot_id} onChange={e=>patchShot(s.id,{shot_id:e.target.value})}/></label>
    <label>出场角色<select value={s.character_id} onChange={e=>patchShot(s.id,{character_id:e.target.value})}><option value="">选择角色</option>{characters.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
    <label>场景<input value={s.scene} onChange={e=>patchShot(s.id,{scene:e.target.value})}/></label>
    <label>服装变化备注<input value={s.costume_note} onChange={e=>patchShot(s.id,{costume_note:e.target.value})} placeholder="无变化 / 第三场换外套"/></label>
    <div className="continuity-shot-media">
     <label className="outline-button"><Upload size={12}/>上传镜头帧<input type="file" accept="image/*" onChange={e=>uploadShotFrame(s.id,e.target.files?.[0])}/></label>
     {s.reference_url&&<img src={s.reference_url} alt="镜头帧" style={{width:40,height:40,objectFit:'cover',borderRadius:6}}/>}
     <button className="outline-button" disabled={busy||!s.reference_media_id||!s.character_id} onClick={()=>checkShotVisual(s)}><ScanFace size={12}/>视觉粗筛</button>
    </div>
    <button className="icon-button" onClick={()=>setShots(v=>v.filter(x=>x.id!==s.id))}><Trash2 size={13}/></button>
    {visualChecks[s.id]&&<div className="continuity-finding identity-result">
     <b>{STATUS_LABEL[visualChecks[s.id].status]||visualChecks[s.id].status}：{visualChecks[s.id].similarity_score===null?'无法评分':`${visualChecks[s.id].similarity_score}/100`}</b>
     <p>{visualChecks[s.id].message}</p>
     {(visualChecks[s.id].views||[]).length>0&&<div className="identity-views">{visualChecks[s.id].views!.map(v=><div key={v.view} className={`identity-view ${v.status}`}><b>{v.label}</b><span>{v.score===null?'—':`${v.score}/100`}</span><small>{v.message}</small></div>)}</div>}
     <small>{visualChecks[s.id].limitations}</small>
    </div>}
   </div>)}
   {!shots.length&&<div className="continuity-empty">尚未关联镜头。添加镜头后，将角色绑定到分镜编号。</div>}
  </section>
  <section className="panel continuity-analysis"><div className="continuity-section-title"><div><b><Sparkles size={15}/> 跨镜头一致性审核</b><small>检查面部、发型、服装、配饰及场景连续性</small></div>{score!==null&&<strong>{score}/100</strong>}</div><div className="continuity-mode">{(['local','cloud','hybrid'] as const).map(m=><button key={m} className={mode===m?'active':''} onClick={()=>setMode(m)}>{m==='local'?'本地分析':m==='cloud'?'云端分析':'混合分析'}</button>)}</div>{mode!=='local'&&<label className="comfy-consent"><input type="checkbox" checked={cloudConsent} onChange={e=>setCloudConsent(e.target.checked)}/> 我授权将本次角色参考图和镜头素材发送到云端分析</label>}<button className="primary-button" onClick={analyze} disabled={busy||!characters.length||!shots.length}>{busy?<LoaderCircle size={13} className="spin"/>:<ScanFace size={13}/>} 开始一致性分析</button>{analysisId&&<small className="continuity-analysis-id">分析任务：{analysisId}</small>}{findings.map((f,i)=><div className="continuity-finding" key={i}><span className={`severity ${f.severity}`}>{f.severity}</span><b>{f.category}</b><p>{f.detail}</p>{f.suggestion&&<small>建议：{f.suggestion}</small>}</div>)}</section>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/>{message}</div>}
  <div className="continuity-footnote"><ShieldCheck size={14}/> 身份比对优先用本机人脸嵌入（余弦相似度），没有模型时退回 OpenCV 人脸检测 + 感知哈希粗筛；两者都不是身份核验，结果会受角度、光线和画风影响，最终以人工复核为准。嵌入只在本机推理，不上传、不落库。云端分析只有在后端适配器实际完成后才能启用。</div>
 </div>
}
