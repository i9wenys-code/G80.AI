import {useEffect,useState} from 'react'
import {api} from './api'
import {RefreshCw,CheckCircle2,AlertTriangle,HardDrive,Film,AudioLines,ShieldCheck,FileVideo,ClipboardCheck,Monitor,Activity} from 'lucide-react'

type Check={id:string;label:string;ready:boolean;detail:string}
export default function ProductionAcceptance(){
 const [checks,setChecks]=useState<Check[]>([])
 const [renders,setRenders]=useState<any[]>([])
 const [busy,setBusy]=useState(false)
 const [error,setError]=useState('')
 const [note,setNote]=useState('')
 const [filename,setFilename]=useState('')
 const [result,setResult]=useState<any>(null)
 async function refresh(){
  setBusy(true);setError('')
  try{const r=await api<any>('/api/v1/production/readiness');setChecks(r.checks||[]);setRenders(r.recent_renders||[]);setNote(r.note||'')}
  catch(e){setError(e instanceof Error?e.message:'生产环境预检失败')}
  finally{setBusy(false)}
 }
 useEffect(()=>{void refresh()},[])
 async function validate(){
  if(!filename.trim()){setError('请填写 renders 目录中的 MP4 文件名。');return}
  setBusy(true);setError('');setResult(null)
  try{const r=await api<any>('/api/v1/production/artifacts/validate',{method:'POST',body:JSON.stringify({filename:filename.trim()})});setResult(r)}
  catch(e){setError(e instanceof Error?e.message:'MP4 验收失败')}
  finally{setBusy(false)}
 }
 const passed=checks.filter(x=>x.ready).length
 return <div className="page production-acceptance">
  <div className="page-title"><div><div className="eyebrow">EPISODE E2E · LOCAL ACCEPTANCE</div><h1>整集生产实机验收</h1><p>检查本机生产依赖，并对真实导出的 MP4 执行 ffprobe 验收。这里不会把流程记录冒充成生成成果。</p></div><button className="outline-button" onClick={()=>void refresh()} disabled={busy}><RefreshCw size={13}/>重新检测</button></div>
  <div className="acceptance-summary panel"><div><div className="eyebrow">LOCAL READINESS</div><h2>{passed} / {checks.length} 项环境检查通过</h2><p>ComfyUI、GPU、FFmpeg、ffprobe 和 Piper 均以当前 Windows 运行环境的实际检测结果为准。</p></div><div className="acceptance-summary-icon"><ClipboardCheck size={32}/></div></div>
  <div className="acceptance-check-grid">{checks.map(c=><div className="panel acceptance-check" key={c.id}><div className="acceptance-check-icon">{c.id==='gpu'?<Monitor size={18}/>:c.id==='ffmpeg'||c.id==='ffprobe'?<Film size={18}/>:c.id==='piper'?<AudioLines size={18}/>:<HardDrive size={18}/>}</div><div className="acceptance-check-copy"><b>{c.label}</b><small>{c.detail}</small></div><span className={c.ready?'acceptance-ok':'acceptance-warn'}>{c.ready?<CheckCircle2 size={16}/>:<AlertTriangle size={16}/>}{c.ready?'就绪':'未就绪'}</span></div>)}</div>
  <section className="panel acceptance-renders"><div className="runtime-heading"><div><FileVideo size={18}/><b>最近导出的 MP4</b></div><span className="runtime-pill">本机 renders 目录</span></div>
   {renders.length?renders.map(x=><button className="acceptance-render-row" key={x.name} onClick={()=>{setFilename(x.name);setResult(null)}}><span><b>{x.name}</b><small>{(x.size_bytes/1024/1024).toFixed(2)} MB · {new Date(x.modified_at).toLocaleString()}</small></span><span>选择验收</span></button>):<div className="runtime-empty">尚未发现 MP4 成片。请先完成本地视频生成与 FFmpeg 渲染。</div>}
   <label className="video-field">MP4 文件名<input value={filename} onChange={e=>setFilename(e.target.value)} placeholder="例如：episode-01.mp4"/></label>
   <button className="primary-button" onClick={()=>void validate()} disabled={busy}><ShieldCheck size={14}/>执行真实 MP4 验收</button>
  </section>
  {result&&<section className="panel acceptance-result"><div className="runtime-heading"><div><CheckCircle2 size={18}/><b>媒体验收报告</b></div><span className={result.valid?'acceptance-ok':'acceptance-warn'}>{result.valid?'视频流有效':'验收未通过'}</span></div>
   <div className="acceptance-metrics"><div><b>{result.duration_sec}s</b><small>时长</small></div><div><b>{(result.size_bytes/1024/1024).toFixed(2)} MB</b><small>文件大小</small></div><div><b>{result.video?.width||'—'} × {result.video?.height||'—'}</b><small>分辨率</small></div><div><b>{result.video?.codec_name||'—'}</b><small>视频编码</small></div><div><b>{result.has_audio?'存在':'缺失'}</b><small>音频流</small></div></div>
   <p>{result.message}</p>{result.issues?.map((x:string)=><p className="acceptance-warn" key={x}>{x}</p>)}<small>SHA-256：{result.sha256}</small>
  </section>}
  {error&&<div className="analysis-message warn"><AlertTriangle size={14}/>{error}</div>}
  <div className="runtime-footnote"><Activity size={14}/>{note||'此页面只检查本机状态和已经存在的 MP4，不会自动发起云端生成或产生 API 费用。'}</div>
 </div>
}
