import { useEffect, useMemo, useRef, useState } from 'react'
import { api, RuntimeMode } from './api'
import { useCurrentProject } from './currentProject'
import {storyboardHandoffKey} from './scriptToStoryboard'
import ScriptDraftLibrary from './ScriptDraftLibrary'
import { FilePenLine, Sparkles, Download, Plus, Trash2, Save, LoaderCircle, AlertTriangle, ShieldCheck } from 'lucide-react'

type Episode = { title:string; logline:string; scenes:string[] }
type Draft = { title:string; genre:string; logline:string; characters:{name:string;bio:string}[]; episodes:Episode[]; source:'model'|'template'; generation_id?:string; truncated?:boolean }
type ReviewChecks = {characters:boolean;plot:boolean;dialogue:boolean}
const emptyReview = ():ReviewChecks => ({characters:false,plot:false,dialogue:false})

function buildStarterDraft(text:string, title:string):Draft {
  const first = text.split(/\n\s*\n/).map(x=>x.trim()).filter(Boolean).slice(0,2).join(' ').slice(0,180)
  const eps=['第一集：故事开端'].map((t,i)=>({
    title:t,
    logline:i===0?'建立主角、目标与核心困境。':i===1?'让主角遭遇阻碍，推动主要矛盾升级。':'揭示新信息，形成下一阶段悬念。',
    scenes:['场景一：建立场景环境与人物关系。','场景二：人物目标与阻碍发生碰撞。','场景三：以行动、信息或反转形成集尾钩子。']
  }))
  return {title:title||'短剧改编初稿',genre:'待确定',logline:first||'请根据原著内容补充故事梗概。',characters:[],episodes:eps,source:'template'}
}
export default function ScriptStudio({text,fileName,mode}:{text:string;fileName:string;mode:RuntimeMode}) {
  const [draft,setDraft]=useState<Draft|null>(null)
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [messageError,setMessageError]=useState(false)
  const [saving,setSaving]=useState(false)
  const [saveFeedback,setSaveFeedback]=useState<{kind:'saving'|'success'|'error';text:string}|null>(null)
  const [saveToast,setSaveToast]=useState(false)
  const [lastSavedAt,setLastSavedAt]=useState<string|null>(null)
  const savePending=useRef(false)
  const [savedId,setSavedId]=useState<string|null>(null)
  const [dirty,setDirty]=useState(false)
  const [showReview,setShowReview]=useState(false)
  const [review,setReview]=useState<ReviewChecks>(emptyReview)
  const [saved,setSaved]=useState<{id:string;title:string;updated_at:string}[]>([])
  const [currentProject]=useCurrentProject()
  const draftRef=useRef(draft)
  draftRef.current=draft
  const editorTouched=useRef(false)
  const [draftListError,setDraftListError]=useState('')
  const generating=useRef(false)
  const [active,setActive]=useState(0)
  const [cloudConsent,setCloudConsent]=useState(false)
  const [instruction,setInstruction]=useState('仅生成第1集，约2—3分钟。保留原文人物关系和核心事件，写出具体场景、动作和对白，结尾保留悬念，不提前揭露后续真相。')
  const [projectTitle,setProjectTitle]=useState(fileName.replace(/\.[^.]+$/,''))
  const current=draft?.episodes[active]
  const canGenerate=text.trim().length>0
  const draftPointerKey=`80era.lastScriptDraft.${currentProject?.id??'_unassigned'}`

  function rememberDraft(id:string){try{localStorage.setItem(draftPointerKey,id)}catch{/* List recovery still works if browser storage is unavailable. */}}
  function onDraftDeleted(id:string){
    try{
      if(localStorage.getItem(draftPointerKey)===id)localStorage.removeItem(draftPointerKey)
      const handoff=JSON.parse(localStorage.getItem(storyboardHandoffKey(currentProject?.id??null))??'null')
      if(handoff?.draftId===id)localStorage.removeItem(storyboardHandoffKey(currentProject?.id??null))
    }catch{/* Optional pointers only; database state is authoritative. */}
    if(savedId===id){
      setSavedId(null);setLastSavedAt(null)
      if(!dirty){setDraft(null);draftRef.current=null;setReview(emptyReview());setActive(0)}
    }
  }
  function restoreDraft(r:{id:string;draft:Draft;review_checks:ReviewChecks;updated_at:string;project_id?:string|null}){
    if((r.project_id??null)!==(currentProject?.id??null))throw new Error('该草稿属于其他项目，请切换到对应项目后打开。')
    editorTouched.current=true
    setDraft(r.draft);setSavedId(r.id);setReview(r.review_checks);setDirty(false);setActive(0);setShowReview(true)
    setProjectTitle(r.draft.title);setLastSavedAt(r.updated_at);setSaveFeedback(null);rememberDraft(r.id)
    setMessageError(false);setMessage('已恢复本机保存的草稿，可继续编辑。')
  }

  async function refreshSaved(){
    const query=currentProject?.id?`?project_id=${encodeURIComponent(currentProject.id)}`:''
    const response=await api<{items:{id:string;title:string;updated_at:string}[]}>(`/api/v1/story/script/drafts${query}`)
    setSaved(response.items)
    setDraftListError('')
  }
  useEffect(()=>{
    let active=true
    const query=currentProject?.id?`?project_id=${encodeURIComponent(currentProject.id)}`:''
    void (async()=>{
      try{
        const response=await api<{items:{id:string;title:string;updated_at:string}[]}>(`/api/v1/story/script/drafts${query}`)
        if(!active)return
        setSaved(response.items);setDraftListError('')
        let remembered:string|null=null
        try{remembered=localStorage.getItem(draftPointerKey)}catch{/* Recover the latest saved draft instead. */}
        const previous=response.items.find(item=>item.id===remembered)??response.items[0]
        if(!previous||editorTouched.current||draftRef.current)return
        const restored=await api<{id:string;draft:Draft;review_checks:ReviewChecks;updated_at:string;project_id?:string|null}>(`/api/v1/story/script/drafts/${previous.id}`)
        if(active&&!editorTouched.current&&!draftRef.current)restoreDraft(restored)
      }catch(error){if(active)setDraftListError(`读取已保存草稿失败：${error instanceof Error?error.message:'请重试'}。已保存数据不会因此删除。`)}
    })()
    return()=>{active=false}
  },[currentProject?.id])
  useEffect(()=>{if(fileName&&!draftRef.current&&!editorTouched.current)setProjectTitle(fileName.replace(/\.[^.]+$/,''))},[fileName])
  useEffect(()=>{
    if(!saveFeedback)return
    setSaveToast(true)
    if(saveFeedback.kind!=='success')return
    const timer=window.setTimeout(()=>setSaveToast(false),8000)
    return()=>window.clearTimeout(timer)
  },[saveFeedback])
  useEffect(()=>{
    if(!dirty)return
    const warn=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''}
    window.addEventListener('beforeunload',warn)
    return()=>window.removeEventListener('beforeunload',warn)
  },[dirty])
  function changeDraft(patch:Partial<Draft>){
    if(!draft)return
    editorTouched.current=true;setDraft({...draft,...patch});setDirty(true);setReview(emptyReview());setSaveFeedback(null)
  }
  async function saveDraft(){
    if(!draft||savePending.current)return
    savePending.current=true
    setSaving(true);setMessageError(false);setSaveFeedback({kind:'saving',text:'正在保存到本机并读取确认，请稍候…'})
    const controller=new AbortController()
    const timeout=window.setTimeout(()=>controller.abort(),15000)
    let committed=false
    try{
      const r=await api<{id:string;reviewed:boolean;updated_at:string}>(`/api/v1/story/script/drafts${savedId?`/${savedId}`:''}`,{
        method:savedId?'PUT':'POST',signal:controller.signal,body:JSON.stringify({draft,project_id:currentProject?.id??null,review_checks:review})})
      committed=true;setSavedId(r.id)
      const verified=await api<{draft:Draft;review_checks:ReviewChecks;updated_at:string}>(`/api/v1/story/script/drafts/${r.id}`,{signal:controller.signal})
      const content=(d:Draft)=>JSON.stringify({title:d.title,genre:d.genre,logline:d.logline,characters:d.characters,episodes:d.episodes,source:d.source,generation_id:d.generation_id??null})
      if(content(verified.draft)!==content(draft)||(['characters','plot','dialogue'] as const).some(key=>verified.review_checks[key]!==review[key]))throw new Error('保存后的内容与当前编辑内容不一致，请再次保存。')
      setDirty(false);setLastSavedAt(verified.updated_at);rememberDraft(r.id)
      const notice=`保存成功 · ${new Date(verified.updated_at).toLocaleTimeString('zh-CN',{hour12:false})} · 已保存到本机${currentProject?'当前项目':''}，并已读取确认。${r.reviewed?'已核对。':'尚未完成全部核对。'}`
      setSaveFeedback({kind:'success',text:notice});setMessage(notice)
      void refreshSaved().catch(()=>{})
    }catch(error){
      const reason=controller.signal.aborted?'等待超过15秒，请检查后端连接':error instanceof Error?error.message:'请重试'
      const notice=`${committed?'已提交保存，但读取确认未完成':'保存失败'}：${reason}。当前编辑内容仍保留，可重试或先“导出 MD”留底。`
      setMessageError(true);setMessage(notice);setSaveFeedback({kind:'error',text:notice})
    }finally{window.clearTimeout(timeout);savePending.current=false;setSaving(false)}
  }
  async function loadDraft(id:string){
    if(!id||(dirty&&!window.confirm('当前草稿尚未保存，载入其他草稿将替换编辑区。是否继续？')))return
    editorTouched.current=true
    try{
      const r=await api<{id:string;draft:Draft;review_checks:ReviewChecks;updated_at:string;project_id?:string|null}>(`/api/v1/story/script/drafts/${id}`)
      restoreDraft(r)
    }catch(error){setMessageError(true);setMessage(error instanceof Error?error.message:'载入失败。')}
  }

  async function generate(){
    if(generating.current)return
    if(mode!=='local'&&!cloudConsent){setMessage('云端或混合模式需要先授权本次发送小说正文。');return}
    if(dirty&&!window.confirm('当前草稿尚未保存。生成成功后会替换编辑区，是否继续？'))return
    editorTouched.current=true
    generating.current=true
    setBusy(true);setMessageError(false);setMessage('模型正在生成真实剧本，较长正文可能需要数分钟，请勿重复提交。')
    try{
      const r=await api<Draft>('/api/v1/story/script/generate',{method:'POST',body:JSON.stringify({
        source_text:text,source_file_name:fileName,title:projectTitle,instruction,
        execution_mode:mode,cloud_upload_authorized:cloudConsent,
        output_schema:'80era_script_v1',target_format:'vertical_short_drama'
      })})
      if(r.source!=='model'||!r.episodes?.length)throw new Error('接口未返回有效的模型草稿。')
      setDraft(r);setSavedId(null);setLastSavedAt(null);setSaveFeedback(null);setDirty(true);setReview(emptyReview());setShowReview(true);setActive(0)
      setMessage(`真实模型草稿已生成。请点击“核对草稿”，检查后点击“保存草稿”。${r.truncated?'原文超过单次上限，本次仅使用开头12000字。':''}`)
    }catch(error){
      setMessageError(true);setMessage(`剧本生成失败：${error instanceof Error?error.message:'请求失败'}；未创建模板，原有草稿已保留。`)
    }finally{generating.current=false;setBusy(false)}
  }
  function updateEpisode(patch:Partial<Episode>){
    if(!draft)return
    changeDraft({episodes:draft.episodes.map((e,i)=>i===active?{...e,...patch}:e)})
  }
  function updateScene(index:number,value:string){
    if(!current)return
    const scenes=[...current.scenes];scenes[index]=value;updateEpisode({scenes})
  }
  function addEpisode(){
    if(!draft)return
    const episodes=[...draft.episodes,{title:`第${draft.episodes.length+1}集`,logline:'新一集剧情概要待编写。',scenes:['场景一：']}]
    changeDraft({episodes});setActive(episodes.length-1)
  }
  function sendToStoryboard(){
    if(!savedId||dirty||saving||busy)return
    try{
      localStorage.setItem(storyboardHandoffKey(currentProject?.id??null),JSON.stringify({draftId:savedId,episodeIndex:active}))
      window.location.hash='#/storyboards'
    }catch{
      setSaveFeedback({kind:'error',text:'无法传递当前集数，请到“分集与分镜”手动选择已保存剧本和对应集数。'})
    }
  }
  function exportMarkdown(){
    if(!draft)return
    const md=[`# ${draft.title}`,``, `**类型：** ${draft.genre}`,`**来源：** ${draft.source==='model'?'模型草稿':'手工结构模板（不是 AI 改编结果）'}`,`**核对状态：** ${Object.values(review).every(Boolean)?'已核对':'待核对'}`,``,`## 故事梗概`,``,draft.logline,``,`## 人物小传`,``,...(draft.characters.length?draft.characters.map(c=>`### ${c.name}\n${c.bio}`):['_待补充人物小传_']),``,`## 分集剧本`,``,...draft.episodes.flatMap((e,i)=>[`## ${e.title}`,``,e.logline,``,...e.scenes.map((s,j)=>`${j+1}. ${s}`),``])].join('\n')
    const url=URL.createObjectURL(new Blob([md],{type:'text/markdown;charset=utf-8'}))
    const a=document.createElement('a');a.href=url;a.download=`${draft.title||'80era剧本'}.md`;a.click();URL.revokeObjectURL(url)
  }
  const totalScenes=useMemo(()=>draft?.episodes.reduce((n,e)=>n+e.scenes.length,0)||0,[draft])
  return <div className="script-studio">
    <div className="script-config panel">
      <div className="script-config-head"><div><h3><FilePenLine size={16}/> AI 短剧剧本生成</h3><p>将原著内容转化为故事梗概、人物小传和分集剧情草稿</p></div><span className="story-count">{text.replace(/\s/g,'').length.toLocaleString()} 字符</span></div>
      {!text.trim()&&<p className="analysis-message">无需导入原文即可载入、编辑和保存已有草稿；继续生成新剧集时再导入原文。</p>}
      <label className="script-field">剧本名称<input value={projectTitle} onChange={e=>{editorTouched.current=true;setProjectTitle(e.target.value)}} placeholder="输入剧本名称"/></label>
      <label className="script-field">改编要求<textarea value={instruction} onChange={e=>setInstruction(e.target.value)} rows={2}/></label>
      <label className="script-field">已保存草稿<select value="" disabled={busy||saving} onChange={e=>void loadDraft(e.target.value)}><option value="">{saved.length?'选择草稿载入':'当前项目暂无已保存草稿'}</option>{saved.map(item=><option key={item.id} value={item.id}>{item.title} · {new Date(item.updated_at).toLocaleString()}</option>)}</select></label>
      <ScriptDraftLibrary projectId={currentProject?.id??null} items={saved} disabled={busy||saving} currentId={savedId} dirty={dirty} onChanged={refreshSaved} onDeleted={onDraftDeleted} onFeedback={(kind,text)=>setSaveFeedback({kind,text})}/>
      {draftListError&&<div className="analysis-message warn" role="alert"><span>{draftListError}</span><button className="outline-button" onClick={()=>void refreshSaved().catch(error=>setDraftListError(error instanceof Error?error.message:'读取失败'))}>重试读取草稿</button></div>}
      {mode!=='local'&&<label className="cloud-consent"><input type="checkbox" checked={cloudConsent} onChange={e=>setCloudConsent(e.target.checked)}/><span><b>授权本次将小说正文发送至云端模型</b><small>仅对本次剧本生成有效。</small></span></label>}
      <button className="primary-button" onClick={generate} disabled={!canGenerate||busy||saving}>{busy?<><LoaderCircle className="spin" size={15}/> 正在生成…</>:<><Sparkles size={15}/> 生成剧本草稿</>}</button>
      <button className="outline-button" disabled={busy||saving} onClick={()=>{if(dirty&&!window.confirm('新建模板会替换尚未保存的编辑内容，是否继续？'))return;editorTouched.current=true;setDraft(buildStarterDraft(text,projectTitle));setSavedId(null);setLastSavedAt(null);setSaveFeedback(null);setDirty(true);setReview(emptyReview());setActive(0);setMessageError(false);setMessage('已手动新建结构模板；这不是 AI 改编结果。')}}>手动新建模板</button>
      {message&&<div className={`analysis-message ${messageError?'warn':''}`}>{messageError?<AlertTriangle size={14}/>:<ShieldCheck size={14}/>}<span>{message}</span></div>}
    </div>
    {draft&&<div className="script-editor">
      <div className="script-toolbar script-save-toolbar"><div><b>{draft.title}</b><span>{draft.episodes.length} 集 · {totalScenes} 个场景条目 · {draft.source==='model'?'模型草稿':'手工结构模板'} · {dirty?'尚有未保存修改':'已保存到本机'}{lastSavedAt?` · 上次保存 ${new Date(lastSavedAt).toLocaleTimeString('zh-CN',{hour12:false})}`:''}</span></div><div style={{display:'flex',gap:8,flexWrap:'wrap'}}><button className="outline-button" onClick={()=>setShowReview(v=>!v)}>核对草稿</button><button className="primary-button" disabled={saving||busy} onClick={()=>void saveDraft()}>{saving?<LoaderCircle className="spin" size={14}/>:<Save size={14}/>}{saving?'正在保存…':!dirty&&savedId?'已保存 · 再次保存':'保存草稿'}</button><button className="outline-button" onClick={exportMarkdown}><Download size={14}/> 导出 MD</button><button className="outline-button" disabled={!savedId||dirty||saving||busy} title="请先保存当前草稿，再把选中的这一集送到分镜" onClick={sendToStoryboard}>本集送到分镜</button></div>{saveFeedback&&<div className={`script-save-feedback ${saveFeedback.kind}`} role={saveFeedback.kind==='error'?'alert':'status'} aria-live="polite">{saveFeedback.kind==='saving'?<LoaderCircle className="spin" size={16}/>:saveFeedback.kind==='error'?<AlertTriangle size={16}/>:<ShieldCheck size={16}/>}<span>{saveFeedback.text}</span></div>}</div>
      <fieldset disabled={saving||busy} className="script-edit-fields">
      {showReview&&<div className="panel" style={{margin:16,padding:16}}><h3>核对草稿</h3><p>逐项对照原文；修改内容后需重新核对，再点击“保存草稿”。</p><label className="script-field">故事梗概<textarea value={draft.logline} rows={3} onChange={e=>changeDraft({logline:e.target.value})}/></label>{draft.characters.map((character,i)=><label className="script-field" key={i}>{character.name} · 人物小传<textarea rows={2} value={character.bio} onChange={e=>changeDraft({characters:draft.characters.map((c,j)=>j===i?{...c,bio:e.target.value}:c)})}/></label>)}{([['characters','人物姓名、身份和关系与原文一致'],['plot','核心事件及顺序正确，没有混入制作附录或提前泄露后续真相'],['dialogue','场景、动作和对白具体，集尾悬念清楚']] as const).map(([key,label])=><label key={key} style={{display:'flex',gap:8,marginTop:10}}><input type="checkbox" checked={review[key]} onChange={e=>{setReview({...review,[key]:e.target.checked});setDirty(true);setSaveFeedback(null)}}/>{label}</label>)}</div>}
      <div className="script-body">
        <aside className="episode-sidebar"><div className="episode-side-head">分集目录<button className="icon-button" onClick={addEpisode} title="新增一集"><Plus size={15}/></button></div>{draft.episodes.map((e,i)=><button key={i} className={active===i?'selected':''} onClick={()=>setActive(i)}><small>EP {String(i+1).padStart(2,'0')}</small><span>{e.title}</span></button>)}</aside>
        <section className="episode-editor"><div className="episode-heading"><div><span>EPISODE {String(active+1).padStart(2,'0')}</span><h3>{current?.title}</h3></div><button className="subtle-button" onClick={()=>{if(!draft||draft.episodes.length<=1)return;const eps=draft.episodes.filter((_,i)=>i!==active);changeDraft({episodes:eps});setActive(Math.max(0,active-1))}}><Trash2 size={13}/> 删除本集</button></div>
          <label className="script-field">集标题<input value={current?.title||''} onChange={e=>updateEpisode({title:e.target.value})}/></label>
          <label className="script-field">本集剧情概要<textarea rows={3} value={current?.logline||''} onChange={e=>updateEpisode({logline:e.target.value})}/></label>
          <div className="scene-list-head"><b>场次 / 剧情节点</b><button className="text-link" onClick={()=>updateEpisode({scenes:[...(current?.scenes||[]),'新场景：请填写地点、人物和动作。']})}><Plus size={13}/> 添加场景</button></div>
          {current?.scenes.map((scene,i)=><div className="scene-edit-row" key={i}><span>{String(i+1).padStart(2,'0')}</span><textarea rows={2} value={scene} onChange={e=>updateScene(i,e.target.value)}/><button className="icon-button" title="删除场景" onClick={()=>updateEpisode({scenes:current.scenes.filter((_,j)=>j!==i)})}><Trash2 size={14}/></button></div>)}
        </section>
      </div></fieldset>
    </div>}
    {saveToast&&saveFeedback&&<div className={`script-save-toast ${saveFeedback.kind}`} role="status"><span>{saveFeedback.text}</span><button className="subtle-button" aria-label="关闭保存提示" onClick={()=>setSaveToast(false)}>关闭</button></div>}
  </div>
}
