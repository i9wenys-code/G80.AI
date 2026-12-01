import { useEffect, useMemo, useState } from 'react'
import { api, API_BASE, fetchProjectSpec, type ProjectSpec } from './api'
import { useCurrentProject } from './currentProject'
import StageStrip from './StageStrip'
import { Film, Plus, Trash2, ArrowUp, ArrowDown, Scissors, Music2, Captions, Video, Image as ImageIcon, Download, LoaderCircle, AlertTriangle, Settings2, Clapperboard, RefreshCw, Upload, Save, CheckCircle2 } from 'lucide-react'

type Clip={id:string;name:string;track:'video'|'audio'|'subtitle';source:string;start:number;duration:number;trimIn:number;volume:number}
const makeClip=(track:Clip['track']):Clip=>({id:crypto.randomUUID(),name:track==='video'?'新视频片段':track==='audio'?'新音频片段':'新字幕片段',track,source:'',start:0,duration:5,trimIn:0,volume:1})
const initial:Clip[]=[
 {id:'demo-v1',name:'镜头 01 · 开场',track:'video',source:'shot_001.mp4',start:0,duration:5,trimIn:0,volume:1},
 {id:'demo-v2',name:'镜头 02 · 人物特写',track:'video',source:'shot_002.mp4',start:5,duration:5,trimIn:0,volume:1},
 {id:'demo-a1',name:'角色对白',track:'audio',source:'dialogue_001.wav',start:0.5,duration:8,trimIn:0,volume:1},
 {id:'demo-a2',name:'背景音乐',track:'audio',source:'bgm.wav',start:0,duration:10,trimIn:0,volume:.25},
 {id:'demo-s1',name:'开场字幕',track:'subtitle',source:'欢迎来到故事世界',start:0.5,duration:3,trimIn:0,volume:1},
]
export default function EditorStudio(){
 const [clips,setClips]=useState<Clip[]>([])
 // 项目名默认跟着当前项目走：写死一个「80era 短剧成片」会让保存的时间线挂到别人的项目名下。
 const [projectName,setProjectName]=useState('')
 const [ratio,setRatio]=useState('9:16')
 const [resolution,setResolution]=useState('1080p')
 const [fps,setFps]=useState(24)
 // 项目参数表：导出尺寸优先跟随项目规格，避免"分镜出 768×1280、剪辑放大到 1080p"的二次重采样。
 const [currentProject]=useCurrentProject()
 const [spec,setSpec]=useState<ProjectSpec|null>(null)
 useEffect(()=>{
   let alive=true
   if(!currentProject?.id){setSpec(null);setProjectName('');return}
   setProjectName(currentProject.name)
   fetchProjectSpec(currentProject.id)
     .then(s=>{if(!alive)return;setSpec(s);setRatio(s.aspect_ratio);setFps(s.fps)
       // 只有落在预设档位上时才改档位，自定义尺寸走 spec 的精确宽高（见下方 payload）。
       const nearest=s.height>=1800?'1440p':s.height>=1000?'1080p':'720p'
       setResolution(nearest)})
     .catch(()=>{if(alive)setSpec(null)})
   return ()=>{alive=false}
 },[currentProject?.id,currentProject?.name])
 const [format,setFormat]=useState('mp4')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [renderTask,setRenderTask]=useState<any>(null)
 const [preview,setPreview]=useState('')
 // 示例片段挂的是假文件名（shot_001.mp4），导出必然失败或出黑片：宁可拦住，也不让用户以为已出片。
 const demoCount=clips.filter(c=>c.id.startsWith('demo-')).length
 const [uploading,setUploading]=useState(false)
 const [selectedClip,setSelectedClip]=useState<string>('')
 const [renderBusy,setRenderBusy]=useState(false)
 const timelineEnd=useMemo(()=>Math.max(10,...clips.map(c=>c.start+c.duration)),[clips])
 const duration=useMemo(()=>Math.max(0,...clips.filter(c=>c.track==='video').map(c=>c.start+c.duration)),[clips])
 const tracks=[{id:'video',label:'视频轨道',icon:Video},{id:'audio',label:'音频轨道',icon:Music2},{id:'subtitle',label:'字幕轨道',icon:Captions}] as const
 const data=clips.length?clips:[]
 function add(track:Clip['track']){setClips(p=>[...p,makeClip(track)])}
 function patch(id:string,p:Partial<Clip>){setClips(pv=>pv.map(c=>c.id===id?{...c,...p}:c))}
 function remove(id:string){setClips(p=>p.filter(c=>c.id!==id))}
 function move(id:string,delta:number){setClips(prev=>{const i=prev.findIndex(c=>c.id===id),j=i+delta;if(i<0||j<0||j>=prev.length)return prev;const a=[...prev];[a[i],a[j]]=[a[j],a[i]];return a})}
 function loadDemo(){setClips(initial);setMessage('已载入时间轴示例结构。示例片段用的是假文件名，导出按钮已禁用；换成自己的素材或点「清空示例」后再导出。')}
 function clearDemo(){setClips(p=>p.filter(c=>!c.id.startsWith('demo-')));setMessage('示例片段已清空。导入自己的视频/音频后即可导出。')}
 async function exportVideo(){
  if(!projectName.trim()){setMessage('请先选择项目或在「项目名称」里填写名称，否则时间线没有归属。');return}
  if(demoCount){setMessage(`时间轴里还有 ${demoCount} 个示例片段，它们指向不存在的文件，导出会失败。请先「清空示例」或用好素材替换。`);return}
  if(!clips.some(c=>c.track==='video')){setMessage('请先添加至少一个视频片段。');return}
  setBusy(true);setMessage('');setRenderTask(null)
  try{
   const r=await api<any>('/api/v1/editor/render',{method:'POST',body:JSON.stringify({
    project_name:projectName,
    // 带上项目规格的精确宽高：Worker 优先用它，比例+档位只是没有规格时的兜底。
    output:{format,aspect_ratio:ratio,resolution,fps,width:spec?.width,height:spec?.height},
    timeline:{duration_sec:duration,clips:clips.map(({id,...c})=>({...c,clip_id:id}))},
    render_engine:'ffmpeg'
   })})
   setRenderTask(r);setMessage(r.output_url?'成片渲染完成。':'渲染任务已提交，请刷新任务状态查看结果。')
  }catch(e){
   // 后端文案写得很准（哪一段没关联媒体、缺几个视频片段），原样透传，不要吞成"暂不可用"。
   const text=e instanceof Error?e.message:''
   setMessage(text && !/^无法连接/.test(text)
     ? text
     : 'FFmpeg 渲染 API 暂不可用：请确认后端已启动、Worker 在运行。时间轴编辑本身不会丢，但不会生成虚假成片。')
  }
  finally{setBusy(false)}
 }

 async function importFile(track:Clip['track'],file?:File){
  if(!file)return
  setUploading(true);setMessage('')
  try{
   const fd=new FormData();fd.append('file',file);fd.append('purpose',track==='video'?'editor_video':track==='audio'?'editor_audio':'editor_subtitle')
   const r=await api<any>('/api/v1/media/upload',{method:'POST',body:fd})
   const mediaId=String(r.media_id||r.id||'')
   if(!mediaId)throw new Error('媒体上传接口未返回 media_id')
   const c=makeClip(track);c.name=file.name;c.source=mediaId;c.duration=track==='video'?(r.duration_sec||5):(r.duration_sec||5)
   setClips(p=>[...p,c]);setSelectedClip(c.id)
   if(track==='video'&&file.type.startsWith('video/'))setPreview(URL.createObjectURL(file))
   setMessage(`素材已上传并加入时间轴：${file.name}`)
  }catch(e){setMessage(e instanceof Error?e.message:'素材上传失败，请检查媒体上传接口。')}
  finally{setUploading(false)}
 }
 async function refreshRender(){
  const id=renderTask?.task_id||renderTask?.id
  if(!id)return
  setRenderBusy(true)
  try{const r=await api<any>(`/api/v1/editor/render/${encodeURIComponent(id)}`);setRenderTask(r);setMessage((['completed','succeeded'].includes(r.status)?'成片渲染完成。':'渲染状态已更新。'))}
  catch(e){setMessage(e instanceof Error?e.message:'渲染状态查询接口暂不可用。')}
  finally{setRenderBusy(false)}
 }
 async function saveTimeline(){
  // 带上 project_id：时间轴按 ID 归属，项目以后改名也不会变成孤儿工程。
  if(!projectName.trim()){setMessage('请先选择项目或填写项目名称，再保存工程。');return}
  try{const r=await api<any>('/api/v1/editor/timelines',{method:'POST',body:JSON.stringify({project_id:currentProject?.id||null,project_name:projectName,aspect_ratio:ratio,resolution,fps,clips:clips.map(({id,...c})=>({...c,clip_id:id}))})});setMessage(r.message||'时间轴工程已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'时间轴保存接口暂不可用。')}
 }

 return <div className="page editor-studio">
  <StageStrip stage="edit" hint="剪辑与验收：时间轴保存到当前项目，导出由本机 FFmpeg 执行。"/>
  <div className="page-title"><div><div className="eyebrow">POST-PRODUCTION · TIMELINE</div><h1>视频后期制作中心</h1><p>将生成镜头、配音、背景音乐和字幕组织到多轨道时间轴，提交 FFmpeg 合成任务。</p></div><button className="primary-button" onClick={exportVideo} disabled={busy||demoCount>0} title={demoCount?'时间轴里还有示例片段（假文件名），请先清空或替换':'提交 FFmpeg 渲染'}>{busy?<><LoaderCircle size={14} className="spin"/> 正在提交</>:<><Film size={14}/> 导出成片</>}</button></div>
  {demoCount>0&&<div className="editor-demo-warn"><AlertTriangle size={14}/><span><b>当前时间轴是示例：</b>{demoCount} 个片段的文件名（shot_001.mp4 等）只是演示，本机没有这些文件，导出已禁用。</span><button className="outline-button" onClick={clearDemo}>清空示例</button></div>}
  <div className="editor-topbar panel"><label>项目名称<input value={projectName} onChange={e=>setProjectName(e.target.value)} placeholder={currentProject?.name?'':'请先在上方选择项目'}/></label><label>画面比例<select value={ratio} onChange={e=>setRatio(e.target.value)}><option>9:16</option><option>16:9</option><option>1:1</option><option>4:5</option></select></label><label>分辨率<select value={resolution} onChange={e=>setResolution(e.target.value)}><option>720p</option><option>1080p</option><option>1440p</option></select>{spec&&<small className="muted">按项目规格 {spec.width}×{spec.height}</small>}</label><label>帧率<select value={fps} onChange={e=>setFps(Number(e.target.value))}><option value={24}>24 FPS</option><option value={25}>25 FPS</option><option value={30}>30 FPS</option></select></label><label>格式<select value={format} onChange={e=>setFormat(e.target.value)}><option value="mp4">MP4</option><option value="mov">MOV</option></select></label><button className="outline-button" onClick={saveTimeline} disabled={uploading||!projectName.trim()} title={projectName.trim()?'保存时间线工程':'先填写项目名称'}><Save size={13}/> 保存工程</button><button className="outline-button" onClick={loadDemo}><Clapperboard size={13}/> 载入示例</button></div>
  <div className="editor-main-grid">
   <section className="editor-preview-column">
    <div className="editor-preview panel">{preview?<video src={preview} controls/>:<div className="editor-preview-empty"><Film size={34}/><b>预览窗口</b><span>导入本地视频可在此预览；项目素材预览需接入媒体服务。</span></div>}<div className="preview-footer"><span>时间轴预览</span><span>{duration.toFixed(1)} 秒</span></div></div>
    <div className="panel editor-media-bin"><div className="editor-panel-heading"><b>素材与轨道</b><span>{clips.length} 个片段</span></div>{tracks.map(t=><div className="editor-add-row" key={t.id}><span><t.icon size={14}/>{t.label}</span><div><label className="outline-button">{uploading?<LoaderCircle size={12}/>:<Upload size={12}/>} 导入文件<input type="file" accept={t.id==='video'?'video/*':t.id==='audio'?'audio/*':'.srt,.vtt,.txt'} onChange={e=>importFile(t.id,e.target.files?.[0])}/></label><button className="icon-button" onClick={()=>add(t.id)} title="添加空片段"><Plus size={14}/></button></div></div>)}</div>
   </section>
   <section className="editor-timeline-column">
    <div className="panel editor-timeline"><div className="editor-panel-heading"><div><b>多轨道时间轴</b><small>编辑片段起始时间、时长和音量</small></div><span>总长 {timelineEnd.toFixed(1)}s</span></div>
     <div className="timeline-ruler"><span>0s</span><span>{(timelineEnd/4).toFixed(1)}s</span><span>{(timelineEnd/2).toFixed(1)}s</span><span>{(timelineEnd*.75).toFixed(1)}s</span><span>{timelineEnd.toFixed(1)}s</span></div>
     {tracks.map(t=><div className="timeline-track" key={t.id}><div className="timeline-track-label"><t.icon size={13}/>{t.label}</div><div className="timeline-track-lane">{clips.filter(c=>c.track===t.id).map(c=><button key={c.id} className={`timeline-clip ${c.track} ${c.id.startsWith('demo-')?'demo':''} ${selectedClip===c.id?"selected":""}`} style={{left:`${c.start/timelineEnd*100}%`,width:`${Math.max(4,c.duration/timelineEnd*100)}%`}} onClick={()=>{setSelectedClip(c.id);setMessage(`已选中：${c.name}`)}} title={c.name}>{c.name}</button>)}</div></div>)}
     {!clips.length&&<div className="timeline-empty">导入视频、音频或字幕素材，开始搭建时间轴。</div>}
    </div>
    <div className="panel editor-clip-inspector"><div className="editor-panel-heading"><b>片段属性编辑</b><span>精确调整</span></div>{clips.length?clips.map((c,i)=><div className="clip-edit-row" key={c.id}><div className="clip-edit-title"><span className={`clip-dot ${c.track}`}/><b>{c.name}</b>{c.id.startsWith('demo-')&&<small className="demo-tag">示例</small>}<div><button onClick={()=>move(c.id,-1)} title="上移"><ArrowUp size={12}/></button><button onClick={()=>move(c.id,1)} title="下移"><ArrowDown size={12}/></button><button onClick={()=>remove(c.id)} title="删除"><Trash2 size={12}/></button></div></div><div className="clip-edit-fields"><label>起始秒<input type="number" min="0" step=".1" value={c.start} onChange={e=>patch(c.id,{start:Math.max(0,Number(e.target.value)||0)})}/></label><label>时长秒<input type="number" min=".1" step=".1" value={c.duration} onChange={e=>patch(c.id,{duration:Math.max(.1,Number(e.target.value)||.1)})}/></label><label>源裁切秒<input type="number" min="0" step=".1" value={c.trimIn} onChange={e=>patch(c.id,{trimIn:Math.max(0,Number(e.target.value)||0)})}/></label>{c.track==='audio'&&<label>音量<input type="number" min="0" max="2" step=".1" value={c.volume} onChange={e=>patch(c.id,{volume:Math.max(0,Math.min(2,Number(e.target.value)||0))})}/></label>}</div></div>):<div className="timeline-empty">选择或导入素材后，可在此编辑片段属性。</div>}</div>
   </section>
  </div>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/><span>{message}</span></div>}
  {renderTask&&<div className="panel render-result"><b>渲染任务</b><span>{renderTask.status||'已提交'} · {renderTask.task_id||renderTask.id||''}</span><button className="outline-button" onClick={refreshRender} disabled={renderBusy}><RefreshCw size={12}/> 刷新状态</button>{renderTask.output_url&&<a href={`${API_BASE}${renderTask.output_url}`} download><Download size={13}/> 下载成片</a>}</div>}
  <div className="editor-export-note"><Settings2 size={14}/> 当前为时间轴编辑与渲染请求前端。真正剪切、混音、字幕烧录和编码由后端 FFmpeg Worker 执行；需将片段 source 映射为项目媒体文件 ID 或安全文件 URI，不能只依赖本机文件名。</div>
 </div>
}
