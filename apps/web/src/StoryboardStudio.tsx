import { useEffect, useMemo, useRef, useState } from 'react'
import {
  api, apiPaths, type StoryboardBoard, type StoryboardShot, type DirectorReference,
  type VisualAsset, type VisualAssetBinding,
} from './api'
import { useCurrentProject } from './currentProject'
import {Link} from 'react-router-dom'
import StageStrip from './StageStrip'
import ShotAssetBinding from './ShotAssetBinding'
import {episodeScript,storyboardInputKey,storyboardHandoffKey,type SavedScript} from './scriptToStoryboard'
import { Clapperboard, Sparkles, Plus, Trash2, Download, LoaderCircle, AlertTriangle, Film, Save, CheckCircle2 } from 'lucide-react'

type Shot = StoryboardShot
type Episode = { title:string; shots:Shot[] }
type Storyboard = { title:string; episodes:Episode[]; source:'model'|'template';director_plan?:DirectorReference|null }

const DRAFT_KEY='80era.storyboardDraft'
/** 资产类型 → 绑定记录里的角色名，和 ShotAssetBinding 的标签保持一致。 */
const TYPE_ROLE:Record<string,string>={character:'角色',scene:'场景',prop:'道具',wardrobe:'服装',style:'风格'}
type Draft = { board:Storyboard; script:string; projectId:string|null }

function readDraft():Draft|null{
  try{
    const raw=localStorage.getItem(DRAFT_KEY)
    if(!raw)return null
    const parsed=JSON.parse(raw) as Draft
    return parsed && parsed.board && Array.isArray(parsed.board.episodes) ? parsed : null
  }catch{return null}
}

/** 镜头稳定 id：绑定记录挂在它上面，镜号怎么改都不影响归属。 */
function newShotId():string{
  const raw = typeof crypto!=='undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID().replace(/-/g,'')
    : Math.random().toString(16).slice(2)+Date.now().toString(16)
  return `sh-${raw.slice(0,10)}`
}

function makeTemplate(script:string):Storyboard {
  const blocks=script.split(/\n+/).map(x=>x.trim()).filter(Boolean)
  const title=blocks.find(x=>/第.{1,5}[集章节]/.test(x))||'第一集'
  const content=blocks.filter(x=>x!==title && !x.startsWith('#'))
  const candidates=content.length?content.slice(0,12):['建立环境与人物','人物目标出现','矛盾发生','人物作出选择','结尾留下悬念']
  const shots:Shot[]=candidates.map((line,i)=>({
    id:newShotId(),
    shot_no:i+1,scene:`场景 ${Math.floor(i/3)+1}`,description:line.replace(/^\d+[.、]\s*/,''),dialogue:'',
    shot_size:['全景','中景','近景','特写'][i%4],camera_move:['固定镜头','缓慢推进','轻微横移'][i%3],
    duration_sec:4,prompt:`${line}，电影感构图，人物与场景保持连续性`,
    control_mode:'',hero:false
  }))
  return {title,source:'template',episodes:[{title,shots}]}
}

function shotCodeOf(episodeIndex:number,shotIndex:number){
  return `E${episodeIndex+1}-S${String(shotIndex+1).padStart(3,'0')}`
}

const MODE_LABEL:Record<string,string>={ref_asset:'Ref-Asset',i2v:'I2V',first_last:'First-Last',text:'文生图'}

/** 生成方式的后果要说在选之前：选错了不该等到试生产跑失败才发现。 */
function controlModeHint(shot:Shot,hint?:{control_mode_effective?:string;reference_count?:number}){
  const mode=shot.control_mode||''
  if(mode==='first_last')return <small className="field-warning">本机还没有首尾帧工作流，试生产会直接报错停下，不会悄悄换成别的方案。</small>
  if(mode==='ref_asset'){
    if(hint&&hint.reference_count===0)return <small className="field-warning">这一镜还没绑定参考图，试生产会拒绝执行。先给镜头绑定已锁定的角色/场景。</small>
    return <small>用绑定的参考图重画关键帧，脸最稳；没有参考图时试生产会报错而不是退回文生图。</small>
  }
  if(mode==='i2v')return <small>直接用绑定的首帧出视频；没有首帧时试生产会失败，不会退回运镜。</small>
  if(hint?.control_mode_effective)return <small>当前实际按「{MODE_LABEL[hint.control_mode_effective]||hint.control_mode_effective}」执行。</small>
  return <small>没设置时按素材推断：有绑定首帧走 I2V，有参考图走 Ref-Asset，都没有就走文生图。</small>
}

function toBoard(record:StoryboardBoard):Storyboard{
  return {
    title: record.title,
    director_plan:record.payload?.director_plan,
    source: record.source==='model' ? 'model' : 'template',
    episodes: (record.payload?.episodes ?? []).map(e=>({
      title: e.title,
      shots: e.shots.map((s,i)=>({...s, shot_no: i+1})),
    })),
  }
}

export default function StoryboardStudio(){
  const [project]=useCurrentProject()
  return <StoryboardProject key={project?.id??'_unassigned'}/>
}

type ScriptInput={projectId:string|null;script:string;draftId:string;episodeIndex:number;episodeTitle:string;sourceTitle:string}
function readInput(projectId:string|null):ScriptInput|null{
  try{
    const stored=JSON.parse(localStorage.getItem(storyboardInputKey(projectId))??'null')
    return stored?.projectId===projectId&&typeof stored.script==='string'?stored:null
  }catch{return null}
}

function StoryboardProject(){
  const [currentProject] = useCurrentProject()
  const projectId=currentProject?.id ?? null

  const [libraryAssets,setLibraryAssets]=useState<VisualAsset[]>([])
  const [bindings,setBindings]=useState<VisualAssetBinding[]>([])
  const [libTick,setLibTick]=useState(0)
  const [bindBusy,setBindBusy]=useState(false)

  const [initialInput]=useState(()=>readInput(projectId))
  const [script,setScript]=useState(()=>initialInput?.script??(readDraft()?.projectId===projectId?readDraft()?.script:'')??'')
  const scriptRef=useRef(script)
  scriptRef.current=script
  const inputTouched=useRef(Boolean(initialInput||script))
  const draftRequest=useRef(0)
  const [savedScripts,setSavedScripts]=useState<{id:string;title:string;updated_at:string}[]>([])
  const [selectedScriptId,setSelectedScriptId]=useState(initialInput?.draftId??'')
  const [savedScript,setSavedScript]=useState<SavedScript|null>(null)
  const [selectedEpisode,setSelectedEpisode]=useState(initialInput?.episodeIndex??0)
  const [scriptLoading,setScriptLoading]=useState(false)
  const [scriptLoadError,setScriptLoadError]=useState('')
  const [inputSource,setInputSource]=useState({draftId:initialInput?.draftId??'',episodeIndex:initialInput?.episodeIndex??0,episodeTitle:initialInput?.episodeTitle??'',sourceTitle:initialInput?.sourceTitle??''})
  const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('local')
  const [consent,setConsent]=useState(false)
  const [directorEpisode,setDirectorEpisode]=useState('')
  const [directorEpisodes,setDirectorEpisodes]=useState<{episode_no:number;title:string}[]>([])
  const [directorPlans,setDirectorPlans]=useState<{episode_no:number;revision:number;effective_confirmed:boolean}[]>([])
  useEffect(()=>{if(projectId)void api<{episodes:{episode_no:number;title:string}[];plans:{episode_no:number;revision:number;effective_confirmed:boolean}[]}>(`/api/v1/projects/${encodeURIComponent(projectId)}/director`).then(d=>{setDirectorEpisodes(d.episodes??[]);setDirectorPlans(d.plans??[])}).catch(()=>setDirectorEpisodes([]))},[projectId])
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [messageTone,setMessageTone]=useState<'info'|'warn'>('warn')

  const [board,setBoard]=useState<Storyboard|null>(()=>{
    // 没有项目时才用本地草稿；有项目一律以后端分镜为准，避免旧草稿盖掉已保存版本。
    if(projectId)return null
    const draft=readDraft()
    return draft && draft.projectId===projectId && draft.board ? draft.board : null
  })
  const [boardId,setBoardId]=useState<string|null>(null)
  const [boards,setBoards]=useState<StoryboardBoard[]>([])
  const [saveState,setSaveState]=useState<'idle'|'saving'|'saved'|'error'>('idle')
  const [savedAt,setSavedAt]=useState<string>('')
  const [active,setActive]=useState(0)
  const [trialBusy,setTrialBusy]=useState(false)
  const [maxShots,setMaxShots]=useState(12),[sampleIds,setSampleIds]=useState<string[]>([]),[sampleSource,setSampleSource]=useState('synthetic'),[sampleVideo,setSampleVideo]=useState('ken_burns')
  const [guidance,setGuidance]=useState<{note:string;i2v_workflow_present:boolean;dynamic_generation_verified:boolean;capabilities:{comfyui:{reachable:boolean};tts:{available:boolean};ffmpeg:{available:boolean}};suggested_shot_ids:string[];hero_shot_ids?:string[];control_modes?:{id:string;label:string}[];shots:{shot_id:string;reason:string;approach:string;control_mode?:string;control_mode_effective?:string;hero?:boolean;reference_count?:number}[]}|null>(null)
  useEffect(()=>{setSampleIds([]);setGuidance(null)},[boardId,active])

  const skipSave=useRef(false)
  const saveTimer=useRef<number|null>(null)
  const shots=board?.episodes[active]?.shots||[]
  useEffect(()=>{setSampleIds(ids=>ids.filter(id=>shots.some(s=>s.id===id)));setGuidance(null)},[JSON.stringify(shots)])

  function applyScript(saved:SavedScript,index:number,confirmReplace=false){
    if(saved.project_id!==projectId)throw new Error('草稿不属于当前项目，未载入任何正文。')
    const next=episodeScript(saved,index)
    if(confirmReplace&&scriptRef.current.trim()&&scriptRef.current!==next&&!window.confirm('载入所选集数会替换输入区内容，已有分镜不会被删除。是否继续？'))return
    inputTouched.current=true;scriptRef.current=next;setScript(next)
    setInputSource({draftId:saved.id,episodeIndex:index,episodeTitle:saved.draft.episodes[index].title,sourceTitle:saved.draft.title})
    setMessageTone('info');setMessage(`已载入“${saved.draft.episodes[index].title}”的已保存剧本。请点击“生成分镜”；载入操作不会调用模型，也不会改动已有分镜。`)
  }
  async function readSavedScript(id:string,index=0,autoApply=false,fromHandoff=false){
    const request=++draftRequest.current
    let handoffHandled=false
    setScriptLoading(true);setScriptLoadError('')
    try{
      const detail=await api<SavedScript>(`/api/v1/story/script/drafts/${encodeURIComponent(id)}`)
      if(request!==draftRequest.current)return
      if(detail.project_id!==projectId)throw new Error('草稿属于其他项目，拒绝载入。')
      if(!detail.draft.episodes.length)throw new Error('该草稿没有可用剧集。')
      const episodeIndex=Math.max(0,Math.min(index,detail.draft.episodes.length-1))
      setSavedScript(detail);setSelectedScriptId(id);setSelectedEpisode(episodeIndex)
      if(fromHandoff){applyScript(detail,episodeIndex,true);handoffHandled=true}
      else if(autoApply&&!inputTouched.current&&!scriptRef.current.trim())applyScript(detail,episodeIndex)
    }catch(error){if(request===draftRequest.current)setScriptLoadError(error instanceof Error?error.message:'读取草稿失败，请重试。')}
    finally{
      if(request===draftRequest.current)setScriptLoading(false)
      if(handoffHandled){try{localStorage.removeItem(storyboardHandoffKey(projectId))}catch{/* Optional handoff pointer only. */}}
    }
  }
  useEffect(()=>{
    let alive=true
    void (async()=>{
      setScriptLoading(true)
      try{
        const query=projectId?`?project_id=${encodeURIComponent(projectId)}`:''
        const response=await api<{items:{id:string;title:string;updated_at:string}[]}>(`/api/v1/story/script/drafts${query}`)
        if(!alive)return
        setSavedScripts(response.items)
        let handoff:{draftId:string;episodeIndex:number}|null=null,remembered:string|null=null
        try{handoff=JSON.parse(localStorage.getItem(storyboardHandoffKey(projectId))??'null');remembered=localStorage.getItem(`80era.lastScriptDraft.${projectId??'_unassigned'}`)}catch{/* Use the latest database draft. */}
        const preferred=response.items.find(item=>item.id===handoff?.draftId)??response.items.find(item=>item.id===initialInput?.draftId)??response.items.find(item=>item.id===remembered)??response.items[0]
        if(preferred)await readSavedScript(preferred.id,handoff?.draftId===preferred.id?handoff.episodeIndex:initialInput?.episodeIndex??0,true,handoff?.draftId===preferred.id)
        else setScriptLoading(false)
      }catch(error){if(alive){setScriptLoading(false);setScriptLoadError(error instanceof Error?error.message:'读取已保存草稿失败。')}}
    })()
    return()=>{alive=false;draftRequest.current++}
  },[projectId])
  useEffect(()=>{
    if(!inputTouched.current)return
    try{localStorage.setItem(storyboardInputKey(projectId),JSON.stringify({projectId,script,...inputSource}))}catch{/* Input stays in memory when storage is unavailable. */}
  },[script,inputSource,projectId])

  // 加载当前项目的分镜列表，并自动打开最近一次编辑的分镜
  useEffect(()=>{
    if(!projectId){setBoards([]);setBoardId(null);setSaveState('idle');return}
    let alive=true
    setBoard(null);setBoardId(null);setActive(0)
    void api<{items:StoryboardBoard[]}>(`${apiPaths.storyboards}?project_id=${encodeURIComponent(projectId)}`)
      .then(async r=>{
        if(!alive)return
        setBoards(r.items)
        if(!r.items.length)return
        const detail=await api<{board:StoryboardBoard}>(`${apiPaths.storyboards}/${r.items[0].id}`)
        if(!alive)return
        skipSave.current=true
        setBoard(toBoard(detail.board));setBoardId(detail.board.id);setActive(0)
        setSaveState('saved');setSavedAt(fmtTime(detail.board.updated_at))
      })
      .catch(()=>{/* 后端不可用时保持空状态，由用户手动生成 */})
    return ()=>{alive=false}
  },[projectId])

  // 资产与绑定按项目一次性取回，所有镜头共用
  useEffect(()=>{
    if(!projectId){setLibraryAssets([]);setBindings([]);return}
    let alive=true
    void Promise.all([
      api<{items:VisualAsset[]}>(`${apiPaths.visualAssets}?scope=project&project_id=${encodeURIComponent(projectId)}`).then(r=>r.items).catch(()=>[] as VisualAsset[]),
      api<{items:VisualAsset[]}>(`${apiPaths.visualAssets}?scope=global`).then(r=>r.items).catch(()=>[] as VisualAsset[]),
      api<{items:VisualAssetBinding[]}>(`${apiPaths.visualAssets}/bindings/list?project_id=${encodeURIComponent(projectId)}`).then(r=>r.items).catch(()=>[] as VisualAssetBinding[]),
    ]).then(([own,global,bound])=>{
      if(!alive)return
      setLibraryAssets([...own,...global])
      setBindings(bound)
    })
    return ()=>{alive=false}
  },[projectId,libTick])

  // 无项目时退回本地草稿；有项目时由自动保存写入数据库
  useEffect(()=>{
    if(projectId)return
    try{
      if(board)localStorage.setItem(DRAFT_KEY,JSON.stringify({board,script,projectId}))
      else if(readDraft()?.projectId===projectId)localStorage.removeItem(DRAFT_KEY)
    }catch{/* 隐私模式/配额不足时退化为仅内存 */}
  },[board,script,projectId])

  // 自动保存：编辑停止 900ms 后 PUT 整份分镜，镜头 id 原样保留
  useEffect(()=>{
    if(!projectId||!boardId||!board)return
    if(skipSave.current){skipSave.current=false;return}
    if(saveTimer.current)window.clearTimeout(saveTimer.current)
    setSaveState('saving')
    saveTimer.current=window.setTimeout(()=>{
      void (async()=>{
        try{
          await api(`${apiPaths.storyboards}/${boardId}`,{
            method:'PUT',
            body:JSON.stringify({title:board.title,source:board.source,payload:{episodes:board.episodes,director_plan:board.director_plan}}),
          })
          setSaveState('saved');setSavedAt(fmtTime(new Date().toISOString()))
        }catch(e){
          setSaveState('error')
          setMessageTone('warn')
          setMessage(`自动保存失败：${e instanceof Error?e.message:'未知错误'}。请勿关闭页面，重试后再继续编辑。`)
        }
      })()
    },900)
    return ()=>{if(saveTimer.current)window.clearTimeout(saveTimer.current)}
  },[board,boardId,projectId])

  async function refreshBoards(){
    if(!projectId)return
    try{
      const r=await api<{items:StoryboardBoard[]}>(`${apiPaths.storyboards}?project_id=${encodeURIComponent(projectId)}`)
      setBoards(r.items)
    }catch{/* 列表失败不影响当前编辑 */}
  }

  async function openBoard(id:string){
    if(id===boardId)return
    try{
      const detail=await api<{board:StoryboardBoard}>(`${apiPaths.storyboards}/${id}`)
      skipSave.current=true
      setBoard(toBoard(detail.board));setBoardId(id);setActive(0)
      setSaveState('saved');setSavedAt(fmtTime(detail.board.updated_at))
      setMessage('')
    }catch(e){
      setMessageTone('warn')
      setMessage(e instanceof Error?e.message:'打开分镜失败')
    }
  }

  async function persist(next:Storyboard):Promise<string|null>{
    if(!projectId)return null
    const r=await api<{board:StoryboardBoard}>(apiPaths.storyboards,{
      method:'POST',
      body:JSON.stringify({
        project_id:projectId,title:next.title,source:next.source,
        payload:{episodes:next.episodes,director_plan:next.director_plan},
      }),
    })
    // 以服务端返回的 payload 为准：镜头 id 由后端确认，前端不要自己留一份可能不一致的副本
    skipSave.current=true
    setBoard(toBoard(r.board))
    setActive(0)
    setSaveState('saved');setSavedAt(fmtTime(r.board.updated_at))
    await refreshBoards()
    return r.board.id
  }

  async function generate(){
    if(!script.trim())return
    if(mode!=='local'&&!consent){setMessageTone('warn');setMessage('云端或混合模式需要先授权本次发送剧本内容。');return}
    setBusy(true);setMessage('')
    try{
      const r=await api<{
        status:string; message:string; shots:Shot[]; episode:string;
        engine?:string; truncated?:boolean;director_plan?:DirectorReference|null;
      }>('/api/v1/storyboards/generate',{
        method:'POST',
        body:JSON.stringify({
          script_text:script,execution_mode:mode,cloud_upload_authorized:consent,
          episode:inputSource.episodeTitle||board?.episodes[active]?.title||'',project_id:projectId,
          director_episode_no:directorEpisode?Number(directorEpisode):null,
          max_shots:maxShots,
        }),
      })
      if(r.status==='ok'&&r.shots.length){
        const next:Storyboard={
          title:r.episode||'第一集',
          source:'model',
          director_plan:r.director_plan,
          episodes:[{title:r.episode||'第一集',shots:r.shots}],
        }
        const id=await persist(next)
        if(id)setBoardId(id)
        else {setBoard(next);setActive(0)}
        setMessageTone('info')
        setMessage(r.message||'分镜结果已由模型服务返回，请逐镜审核。')
      }else{
        setMessageTone('warn')
        setMessage(`${r.message||'模型未返回可用分镜'}。未创建模板，已有分镜保持不变；可重试或手动创建模板。`)
      }
    }catch(e){
      setMessageTone('warn')
      setMessage(`拆镜接口调用失败（${e instanceof Error?e.message:'网络错误'}）。当前输入和已有分镜已保留，未创建模板。`)
    }finally{setBusy(false)}
  }

  async function createManualTemplate(){
    if(!script.trim()||busy)return
    setBusy(true)
    try{
      const next=makeTemplate(script)
      const id=await persist(next)
      if(id)setBoardId(id)
      else{setBoard(next);setActive(0)}
      setMessageTone('warn');setMessage('已手动创建规则模板；这不是 AI 分镜结果，请逐镜填写和审核。')
    }catch(error){setMessageTone('warn');setMessage(`模板保存失败：${error instanceof Error?error.message:'请重试'}，当前分镜未替换。`)}
    finally{setBusy(false)}
  }

  /** 按镜头文字里出现的资产名/编号自动绑定，省掉几十次逐镜点选。
   *  只认已锁定资产（分镜生成上下文也只喂 locked），未命中就留空让人工判断。 */
  async function autoBind(){
    if(!board||!projectId||bindBusy)return
    const locked=libraryAssets.filter(a=>a.status==='locked'&&a.name.trim())
    if(!locked.length){setMessageTone('warn');setMessage('当前没有已锁定资产，自动绑定只认已锁定资产。请先在资产中心锁定，或手动绑定。');return}
    // 名字越长越先匹配，避免「许念」这种短名抢先吃掉「许念的助理」
    const ordered=[...locked].sort((a,b)=>b.name.length-a.name.length)
    const have=new Set(bindings.filter(b=>b.shot_uid).map(b=>`${b.shot_uid}:${b.asset_id}`))
    const episodeTitle=board.episodes[active]?.title||''
    const todo:{shotId:string;shotCode:string;asset:VisualAsset}[]=[]
    board.episodes[active]?.shots.forEach((s,i)=>{
      const code=shotCodeOf(active,i)
      const haystack=`${s.scene} ${s.description} ${s.dialogue||''} ${s.prompt||''}`
      for(const a of ordered){
        if(!haystack.includes(a.name))continue
        if(have.has(`${s.id}:${a.id}`))continue
        if(todo.some(t=>t.shotId===s.id&&t.asset.id===a.id))continue
        todo.push({shotId:s.id,shotCode:code,asset:a})
      }
    })
    if(!todo.length){setMessageTone('info');setMessage('没有新的可自动绑定项：要么已经绑好，要么镜头文字里没出现资产全名。');return}
    if(!window.confirm(`将在第${active+1}集自动绑定 ${todo.length} 条资产记录（${new Set(todo.map(t=>t.shotId)).size} 个镜头）。只做绑定，不改镜头文字。是否继续？`))return
    setBindBusy(true);setMessage('')
    let done=0;const failed:string[]=[]
    for(const t of todo){
      try{
        await api(`${apiPaths.visualAssets}/bindings`,{method:'POST',body:JSON.stringify({
          asset_id:t.asset.id,project_id:projectId,episode:episodeTitle,
          shot_code:t.shotCode,shot_uid:t.shotId,role:TYPE_ROLE[t.asset.asset_type]||'资产',
        })})
        done++
      }catch(e){failed.push(`${t.asset.name}：${e instanceof Error?e.message:'失败'}`)}
    }
    setLibTick(v=>v+1);setBindBusy(false)
    setMessageTone(failed.length?'warn':'info')
    setMessage(`已自动绑定 ${done} 条${failed.length?`，${failed.length} 条失败：${failed.slice(0,3).join('；')}`:''}。请逐镜核对，绑错可在镜头卡片里解除。`)
  }

  /** 采用建议 = 选镜 + 把候选镜标成代表作；用户之后可以自行取消，不会被系统再改回去。 */
  function adoptSuggestion(){
    if(!board||!guidance)return
    const picked=new Set(guidance.suggested_shot_ids)
    const episodes=board.episodes.map((e,i)=>i===active?{...e,shots:e.shots.map(s=>({...s,hero:picked.has(s.id)}))}:e)
    setBoard({...board,episodes})
    setSampleIds(guidance.suggested_shot_ids)
    setMessageTone('info')
    setMessage(`已选 ${guidance.suggested_shot_ids.length} 镜试拍，并标为代表作；可在镜头卡片里取消。`)
  }
  function patchShot(index:number,patch:Partial<Shot>){
    if(!board)return
    const episodes=board.episodes.map((e,i)=>i===active?{...e,shots:e.shots.map((s,j)=>j===index?{...s,...patch}:s)}:e)
    setBoard({...board,episodes})
  }
  function addShot(){
    if(!board)return
    const episodes=board.episodes.map((e,i)=>i===active?{...e,shots:[...e.shots,{
      id:newShotId(),shot_no:e.shots.length+1,scene:'新场景',description:'请填写镜头画面内容',
      dialogue:'',shot_size:'中景',camera_move:'固定镜头',duration_sec:4,prompt:'',
      control_mode:'',hero:false,
    }]}:e)
    setBoard({...board,episodes})
  }
  function removeShot(index:number){
    if(!board)return
    setBoard({...board,episodes:board.episodes.map((e,j)=>j===active?{...e,shots:e.shots.filter((_,k)=>k!==index).map((s,i)=>({...s,shot_no:i+1}))}:e)})
  }
  function exportCsv(){
    if(!board)return
    // 绑定按镜头 id 取（旧记录没有 id 时退回镜号），下游生成才知道这一镜用的是哪个资产版本
    const assetCell=(shot:Shot,code:string)=>bindings
      .filter(b=>b.shot_uid ? b.shot_uid===shot.id : b.shot_code===code)
      .map(b=>{
        const asset=libraryAssets.find(a=>a.id===b.asset_id)
        return `${b.role||'资产'}「${asset?.name||b.asset_id}」v${b.asset_version_no}`
      }).join(' / ')
    const rows=[['集数','镜号','场景','画面描述','对白','景别','运镜','时长秒','生成提示词','绑定资产','叙事目的','观众情绪','表演动作','构图调度','剪辑衔接','声音设计','连续性'],
      ...board.episodes.flatMap((e,ei)=>e.shots.map((s,si)=>[
        e.title,s.shot_no,s.scene,s.description,s.dialogue,s.shot_size,s.camera_move,s.duration_sec,s.prompt,
        assetCell(s,shotCodeOf(ei,si)),
        s.purpose,s.emotion,s.performance,s.staging,s.edit_relation,s.sound_design,s.continuity,
      ]))]
    const csv=rows.map(row=>row.map(v=>`"${String(v??'').replace(/"/g,'""')}"`).join(',')).join('\r\n')
    const url=URL.createObjectURL(new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8'}))
    const a=document.createElement('a');a.href=url;a.download='80era_分镜清单.csv';a.click();URL.revokeObjectURL(url)
  }

  async function sendToTrial(){
    if(!projectId){setMessageTone('warn');setMessage('先在顶栏选择项目，分镜保存后才能真正送去试生产。');return}
    if(!boardId){setMessageTone('warn');setMessage('分镜还没保存到项目里，稍等自动保存完成再送。');return}
    const count=shots.length
    if(count<5||count>10){
      setMessageTone('warn')
      setMessage(`本集 ${count} 镜，试生产只验证 5–10 镜。请调整镜头数量后再送，不要在试生产里偷偷截断。`)
      return
    }
    setTrialBusy(true)
    try{
      const r=await api<{id:string}>('/api/v1/trial-productions/from-storyboard',{
        method:'POST',
        body:JSON.stringify({
          board_id:boardId,episode_index:active,project_id:projectId,
          source_mode:'synthetic',reference_policy:'auto',
        }),
      })
      setMessageTone('info');setMessage(`已创建试生产草稿 ${r.id}：${count} 镜，镜头 id 与资产绑定已带过去。`)
      window.location.hash='#/trial-production'
    }catch(e){
      setMessageTone('warn');setMessage(e instanceof Error?e.message:'送去试生产失败')
    }finally{setTrialBusy(false)}
  }

  async function sendRepresentative(){
    if(!boardId||!projectId||sampleIds.length<1||sampleIds.length>10||saveState!=='saved')return
    setTrialBusy(true)
    try{const r=await api<{id:string}>('/api/v1/trial-productions/from-storyboard',{method:'POST',body:JSON.stringify({board_id:boardId,project_id:projectId,episode_index:active,shot_ids:sampleIds,sample_mode:'representative',source_mode:sampleSource,video_policy:sampleVideo,reference_policy:'auto'})});setMessageTone('info');setMessage(`已创建 ${sampleIds.length} 镜代表试拍草稿 ${r.id}，尚未执行生成；请在试生产页核对来源与视频策略后运行。`)}catch(e){setMessageTone('warn');setMessage((e as Error).message)}finally{setTrialBusy(false)}
  }

  const totalDuration=useMemo(()=>board?.episodes.reduce((n,e)=>n+e.shots.reduce((m,s)=>m+s.duration_sec,0),0)||0,[board])

  return <div className="page storyboard-page">
    <StageStrip stage="boards" hint="分镜依赖已确认的导演方案；时长只能填 2–10 秒，越界会直接报错。"/>
    <div className="page-title"><div><div className="eyebrow">SHOT LIST & STORYBOARD</div><h1>分集与分镜引擎</h1><p>将剧本转为可执行镜头清单，管理画面、对白、景别、运镜、时长和生成提示词。</p></div></div>
    <div className="storyboard-input panel">
      <div className="analysis-config-head"><div><h3><Clapperboard size={16}/> 剧本输入</h3><p>{projectId?'分镜会保存到当前项目，刷新或换设备都能继续改。':'未选择项目：分镜只保留在本机草稿里，选择项目后才会入库。'}</p></div><span className="story-count">{script.replace(/\s/g,'').length.toLocaleString()} 字符</span></div>
      <div style={{display:'flex',gap:12,alignItems:'end',flexWrap:'wrap',marginBottom:14}}>
        <label className="script-field" style={{flex:'1 1 260px'}}>已保存剧本<select aria-label="已保存剧本" value={selectedScriptId} disabled={busy||scriptLoading} onChange={e=>{if(e.target.value){inputTouched.current=true;void readSavedScript(e.target.value)}}}><option value="">{scriptLoading?'正在读取已保存剧本…':savedScripts.length?'选择已保存剧本':'当前项目暂无已保存剧本'}</option>{savedScripts.map(item=><option key={item.id} value={item.id}>{item.title} · {new Date(item.updated_at).toLocaleString()}</option>)}</select></label>
        <label className="script-field" style={{flex:'1 1 180px'}}>选择集数<select aria-label="选择集数" value={selectedEpisode} disabled={busy||scriptLoading||!savedScript} onChange={e=>setSelectedEpisode(Number(e.target.value))}>{savedScript?.draft.episodes.map((episode,index)=><option key={index} value={index}>{episode.title}</option>)}</select></label>
        <button className="outline-button" disabled={busy||scriptLoading||!savedScript} onClick={()=>{if(savedScript)applyScript(savedScript,selectedEpisode,true)}}>载入本集剧本</button>
      </div>
      {scriptLoadError&&<div className="analysis-message warn" role="alert">{scriptLoadError}　当前输入内容已保留。</div>}
      {inputSource.sourceTitle&&<p style={{color:'#087443',fontWeight:600}}>输入来源：{inputSource.sourceTitle} · {inputSource.episodeTitle}（已保存草稿）</p>}
      <textarea className="storyboard-script-input" rows={7} value={script} disabled={busy} onChange={e=>{inputTouched.current=true;scriptRef.current=e.target.value;setScript(e.target.value)}} placeholder="从上方载入已保存剧本及对应集数，或在这里粘贴剧本正文。示例提示不算实际输入。" />
      <label className="script-field">本次拆镜上限（不是目标镜数）<input aria-label="拆镜上限" type="number" min={1} max={24} value={maxShots} disabled={busy} onChange={e=>setMaxShots(Math.max(1,Math.min(24,Number(e.target.value)||1)))}/></label><p>一镜成立即可一镜完成；对话优先稳定构图与反应镜头，关键动作另作动态试拍。</p>
      {projectId&&<div className="pf-row"><label className="script-field">导演方案<select aria-label="选用导演方案" value={directorEpisode} disabled={busy} onChange={e=>setDirectorEpisode(e.target.value)}><option value="">暂不选用导演方案</option>{directorEpisodes.map(e=><option key={e.episode_no} value={e.episode_no}>第{e.episode_no}集 · {e.title}</option>)}</select></label><button className="outline-button" disabled={busy||!directorEpisode} onClick={()=>{if(script.trim()&&!window.confirm('载入导演卡对应的已保存剧本会替换输入区，是否继续？'))return;void api<{episodes:{episode_no:number;title:string;script:string}[]}>(`/api/v1/projects/${encodeURIComponent(projectId)}/files`).then(d=>{const e=d.episodes.find(x=>x.episode_no===Number(directorEpisode));if(!e)throw new Error('对应分集不存在');inputTouched.current=true;scriptRef.current=e.script;setScript(e.script);setInputSource({draftId:'',episodeIndex:0,episodeTitle:e.title,sourceTitle:'分集文件与版本'});setMessage('已载入导演卡对应的剧本。')}).catch(e=>setMessage(e.message))}}>载入导演卡对应剧本</button><Link to="/director">填写与确认导演卡</Link><small>选用时会校验对应的已保存剧本、人工确认及过期状态；云端授权包含导演方案和关联锁定资产设定。</small></div>}
      <div className="storyboard-generate-row"><div className="analysis-mode-switch">{(['local','cloud','hybrid'] as const).map(m=><button key={m} disabled={busy} className={mode===m?'active':''} onClick={()=>setMode(m)}>{m==='local'?'本地':m==='cloud'?'云端':'混合'}</button>)}</div>{mode!=='local'&&<label className="storyboard-consent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/> 授权本次发送剧本至云端</label>}<button className="outline-button" onClick={()=>void createManualTemplate()} disabled={busy||!script.trim()}>手动创建分镜模板</button><button className="primary-button" onClick={generate} disabled={busy||!script.trim()}>{busy?<><LoaderCircle className="spin" size={14}/> 正在拆镜</>:<><Sparkles size={14}/> 生成分镜</>}</button></div>
      {message&&<div className={messageTone==='warn'?'analysis-message warn':'analysis-message'}>
        {messageTone==='warn'?<AlertTriangle size={14}/>:<CheckCircle2 size={14}/>}
        <span>{message}</span>
        {messageTone==='warn'&&/导演卡|创作阐述/.test(message)&&<Link to="/director">去导演工作台核对并重封</Link>}
      </div>}
    </div>

    {board&&<div className="storyboard-result">
      <section className="panel pf-section"><h3>代表镜头试拍</h3><p>勾选1～10镜；不同制作方式建议分批试拍。保存分镜后创建试拍草稿，不自动运行模型。</p><div className="pf-row"><button className="outline-button" disabled={!boardId||busy||trialBusy} onClick={()=>{setTrialBusy(true);void api<typeof guidance>(`/api/v1/projects/${encodeURIComponent(projectId!)}/director/guidance/${boardId}/${active}`).then(setGuidance).catch(e=>{setMessageTone('warn');setMessage(e.message)}).finally(()=>setTrialBusy(false))}}>检测本机能力与试拍建议</button>{guidance&&<button className="outline-button" title="同时把这些镜头标为代表作" onClick={adoptSuggestion}>采用建议选镜</button>}<label>试拍来源<select aria-label="代表试拍来源" value={sampleSource} onChange={e=>setSampleSource(e.target.value)}><option value="synthetic">合成测试（非AI画面）</option><option value="ai">本机AI生成（需实际预检）</option></select></label><label>本批视频方式<select aria-label="代表试拍视频方式" value={sampleVideo} onChange={e=>setSampleVideo(e.target.value)}><option value="ken_burns">稳定画面 / Ken Burns运镜</option><option value="i2v">图生视频（缺能力即失败）</option></select></label><button className="primary-button" disabled={!boardId||!projectId||trialBusy||sampleIds.length<1||sampleIds.length>10||saveState!=='saved'} onClick={()=>void sendRepresentative()}>创建代表镜头试拍草稿（{sampleIds.length}镜）</button><Link to="/trial-production">打开试生产</Link></div>{guidance&&<div className="pf-preview"><p>{guidance.note}</p><p>ComfyUI：{guidance.capabilities.comfyui.reachable?'在线':'未连接'}；配音节点：{guidance.capabilities.tts.available?'已检测':'未检测'}；FFmpeg：{guidance.capabilities.ffmpeg.available?'可用':'不可用'}；图生视频工作流文件：{guidance.i2v_workflow_present?'存在，仍需实际预检':'未找到'}。</p></div>}</section>
      {board.director_plan&&<div className="analysis-message">采用第{board.director_plan.episode_no}集导演卡 · 创作阐述修订{board.director_plan.brief_revision} / 导演卡修订{board.director_plan.card_revision}。{directorPlans.find(p=>p.episode_no===0)?.revision!==board.director_plan.brief_revision||directorPlans.find(p=>p.episode_no===board.director_plan?.episode_no)?.revision!==board.director_plan.card_revision||!directorPlans.find(p=>p.episode_no===board.director_plan?.episode_no)?.effective_confirmed?'方案已变化或未确认，请复核本分镜。':'请逐镜审核叙事与连续性。'}</div>}
      <div className="storyboard-summary">
        <div>
          <b>{board.title}</b>
          <span>{board.episodes.length} 集 · {board.episodes.reduce((n,e)=>n+e.shots.length,0)} 个镜头 · 预计 {totalDuration} 秒 · {board.source==='model'?'模型结果':'规则模板'}</span>
        </div>
        <div className="storyboard-summary-actions">
          {projectId&&boards.length>1&&<select className="storyboard-board-select" value={boardId??''} onChange={e=>void openBoard(e.target.value)} title="切换已保存的分镜">
            {boards.map(b=><option key={b.id} value={b.id}>{b.title} · {b.shot_count} 镜</option>)}
          </select>}
          {projectId&&<span className={`storyboard-save ${saveState}`}>{saveIcon(saveState)}{saveLabel(saveState,savedAt)}</span>}
          <button className="outline-button" onClick={()=>void autoBind()} disabled={bindBusy||!projectId} title="按镜头文字里出现的已锁定资产名自动建立绑定，不改镜头内容"><Clapperboard size={14}/>{bindBusy?'绑定中…':'自动绑定已锁定资产'}</button>
          <button className="outline-button" onClick={exportCsv}><Download size={14}/> 导出镜头 CSV</button>
          <button className="primary-button" onClick={sendToTrial} disabled={trialBusy||!projectId} title="把本集 5–10 镜送去试生产，镜头 id 与资产绑定一起带走">
            <Film size={14}/>{trialBusy?'创建中…':'送去试生产'}
          </button>
        </div>
      </div>
      <div className="storyboard-layout">
        <aside className="storyboard-episodes panel"><b>分集</b>{board.episodes.map((e,i)=><button key={i} className={active===i?'selected':''} onClick={()=>setActive(i)}>{e.title}<small>{e.shots.length} 镜</small></button>)}</aside>
        <div className="shot-list">
          <div className="shot-list-head"><div><b>镜头清单</b><span>镜头 id 稳定，改镜号不会让资产绑定错位</span></div><button className="outline-button" onClick={addShot}><Plus size={14}/> 添加镜头</button></div>
          {shots.map((s,i)=><div className="shot-card panel" key={s.id}>
            <div className="shot-number">SHOT {String(i+1).padStart(3,'0')} <em>{s.id}</em></div>
            <label><input aria-label={`选择代表镜头${i+1}`} type="checkbox" checked={sampleIds.includes(s.id)} onChange={e=>setSampleIds(ids=>e.target.checked?[...ids,s.id]:ids.filter(id=>id!==s.id))}/> 选择此镜试拍</label>{guidance?.shots.find(x=>x.shot_id===s.id)&&<p>{guidance.shots.find(x=>x.shot_id===s.id)!.reason}。{guidance.shots.find(x=>x.shot_id===s.id)!.approach}</p>}
            <div className="shot-fields">
              <label>场景<input value={s.scene} onChange={e=>patchShot(i,{scene:e.target.value})}/></label>
              <label className="wide">画面描述<textarea rows={2} value={s.description} onChange={e=>patchShot(i,{description:e.target.value})}/></label>
              <label>对白 / 旁白<input value={s.dialogue} onChange={e=>patchShot(i,{dialogue:e.target.value})}/></label>
              <label>景别<select value={s.shot_size} onChange={e=>patchShot(i,{shot_size:e.target.value})}>{['远景','全景','中景','近景','特写','大特写'].map(x=><option key={x}>{x}</option>)}</select></label>
              <label>运镜<select value={s.camera_move} onChange={e=>patchShot(i,{camera_move:e.target.value})}>{['固定镜头','缓慢推进','缓慢拉远','横移','跟拍','摇镜','俯拍','仰拍','手持'].map(x=><option key={x}>{x}</option>)}</select></label>
              <label>时长（秒）<input
                type="number" min="2" max="10" value={s.duration_sec}
                aria-invalid={s.duration_sec<2||s.duration_sec>10}
                className={s.duration_sec<2||s.duration_sec>10?'invalid':''}
                onChange={e=>patchShot(i,{duration_sec:Number(e.target.value)})}
              />{s.duration_sec<2||s.duration_sec>10
                ? <small className="field-warning">只能填 2–10 秒，保存会被后端拒绝，不会替你改值。</small>
                : null}</label>
              <label>生成方式
                <select aria-label={`第${i+1}镜生成方式`} value={s.control_mode||''} onChange={e=>patchShot(i,{control_mode:e.target.value})}>
                  <option value="">按素材推断</option>
                  <option value="ref_asset">Ref-Asset（参考图生关键帧）</option>
                  <option value="i2v">I2V（用绑定首帧）</option>
                  <option value="first_last">First-Last（首尾帧，暂无机型）</option>
                </select>
                {controlModeHint(s, guidance?.shots.find(x=>x.shot_id===s.id))}
              </label>
              <label className="shot-hero">
                <input type="checkbox" checked={!!s.hero} onChange={e=>patchShot(i,{hero:e.target.checked})}/>
                代表作（本集质量锚点，试拍与验收优先看这一镜）
              </label>
              <label className="wide">AI 画面提示词<textarea rows={2} value={s.prompt} onChange={e=>patchShot(i,{prompt:e.target.value})}/></label>
              {Object.entries({purpose:'叙事目的',emotion:'观众情绪',performance:'可执行表演动作',staging:'构图与调度',edit_relation:'前后镜头衔接',sound_design:'声音设计',continuity:'连续性要求'}).map(([field,label])=><label key={field} className="wide">{label}<textarea rows={2} value={(s[field as keyof Shot] as string|undefined)??''} onChange={e=>patchShot(i,{[field]:e.target.value})}/></label>)}
            </div>
            <ShotAssetBinding
              projectId={projectId}
              episode={board.episodes[active]?.title||''}
              shotCode={shotCodeOf(active,i)}
              shotUid={s.id}
              assets={libraryAssets}
              bindings={bindings}
              onChanged={()=>setLibTick(v=>v+1)}
              onAppendPrompt={text=>patchShot(i,{prompt:[s.prompt,text].filter(x=>x&&x.trim()).join('；')})}
            />
            <button className="shot-delete" title="删除镜头" onClick={()=>removeShot(i)}><Trash2 size={14}/></button>
          </div>)}
        </div>
      </div>
    </div>}
    {!board&&<div className="storyboard-empty panel"><Film size={30}/><b>{script.trim()?'剧本已载入，等待生成分镜':projectId?'当前项目还没有分镜':'等待剧本输入'}</b><span>{script.trim()?'点击上方“生成分镜”后，镜头清单才会显示在这里。保存剧本不会自动调用模型生成分镜。':'先从上方载入已保存剧本和对应集数，或粘贴剧本正文。'}</span></div>}
  </div>
}

function fmtTime(iso:string):string{
  const d=new Date(iso)
  if(Number.isNaN(d.getTime()))return ''
  return `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}:${String(d.getSeconds()).padStart(2,'0')}`
}

function saveIcon(state:'idle'|'saving'|'saved'|'error'){
  if(state==='saving')return <LoaderCircle size={11} className="spin"/>
  if(state==='error')return <AlertTriangle size={11}/>
  if(state==='saved')return <CheckCircle2 size={11}/>
  return <Save size={11}/>
}

function saveLabel(state:'idle'|'saving'|'saved'|'error',savedAt:string):string{
  if(state==='saving')return '保存中…'
  if(state==='error')return '保存失败'
  if(state==='saved')return savedAt?`已保存 ${savedAt}`:'已保存'
  return '未保存'
}
