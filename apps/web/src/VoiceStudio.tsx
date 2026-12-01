import { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import {Link} from 'react-router-dom'
import { AudioLines, Mic2, Sparkles, Cloud, HardDrive, Layers3, LoaderCircle, AlertTriangle, ShieldCheck, Plus, Trash2, Clock3, Volume2, RefreshCw, Save, Play, Subtitles } from 'lucide-react'

type Voice={id:string;name:string;character:string;provider:string;voice_id:string;speed:number;pitch:number;style:string;sample_url?:string}
type Line={id:string;character:string;text:string;emotion:string;voiceId:string;speed:number;start:number;audio_url?:string;status:'draft'|'queued'|'done'|'failed'}
const makeLine=():Line=>({id:crypto.randomUUID(),character:'角色A',text:'',emotion:'自然',voiceId:'',speed:1,start:0,status:'draft'})
export default function VoiceStudio(){
 const [mode,setMode]=useState<'local'|'cloud'|'hybrid'>('local')
 const [provider,setProvider]=useState('local-tts')
 const [voices,setVoices]=useState<Voice[]>([])
 const [lines,setLines]=useState<Line[]>([makeLine()])
 const [consent,setConsent]=useState(false)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [projectName,setProjectName]=useState('80era 配音项目')
 const [audioUrl,setAudioUrl]=useState('')
 const [voiceLoading,setVoiceLoading]=useState(false)
 const [voiceSaveBusy,setVoiceSaveBusy]=useState(false)
 const [voicePreviewBusy,setVoicePreviewBusy]=useState<string|null>(null)
 const cloud=mode!=='local'

 async function loadVoiceProfiles(){
  setVoiceLoading(true)
  try{const r=await api<any>('/api/v1/voice/profiles');const items=Array.isArray(r)?r:(r.items||[]);setVoices(items.map((v:any)=>({id:v.id||crypto.randomUUID(),name:v.name||'未命名音色',character:v.character||'',provider:v.provider||provider,voice_id:v.voice_id||'',speed:v.speed||1,pitch:v.pitch||0,style:v.style||'自然',sample_url:v.sample_url})));setMessage(`已读取 ${items.length} 个角色音色档案。`)}
  catch(e){setMessage(e instanceof Error?e.message:'音色档案接口暂不可用。')}
  finally{setVoiceLoading(false)}
 }
 async function saveVoiceProfiles(){
  setVoiceSaveBusy(true)
  try{await api('/api/v1/voice/profiles',{method:'PUT',body:JSON.stringify({profiles:voices})});setMessage('角色音色档案已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'音色档案保存接口暂不可用。')}
  finally{setVoiceSaveBusy(false)}
 }
 async function previewVoice(v:Voice){
  if(!v.voice_id.trim()){setMessage(`请先为「${v.name}」填写 Provider Voice ID。`);return}
  setVoicePreviewBusy(v.id)
  try{const r=await api<any>('/api/v1/voice/preview',{method:'POST',body:JSON.stringify({provider:v.provider||provider,voice_id:v.voice_id,text:'你好，这里是角色声音试听。',speed:v.speed,pitch:v.pitch,style:v.style})});if(r.audio_url){setAudioUrl(r.audio_url);setMessage(`已生成「${v.name}」试听音频。`)}else setMessage('试听任务已提交，但后端未返回 audio_url。')}
  catch(e){setMessage(e instanceof Error?e.message:'音色试听接口暂不可用。')}
  finally{setVoicePreviewBusy(null)}
 }
 function exportSrt(){
  const rows=lines.filter(l=>l.text.trim()).sort((a,b)=>a.start-b.start)
  const stamp=(n:number)=>{const ms=Math.max(0,Math.round(n*1000));const h=Math.floor(ms/3600000),m=Math.floor(ms%3600000/60000),sec=Math.floor(ms%60000/1000),mill=ms%1000;return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(sec).padStart(2,'0')},${String(mill).padStart(3,'0')}`}
  const content=rows.map((l,i)=>`${i+1}\n${stamp(l.start)} --> ${stamp(l.start+Math.max(2,l.text.length/5))}\n${l.character}：${l.text}`).join('\n\n')
  const url=URL.createObjectURL(new Blob([content],{type:'text/plain;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download='80era-对白字幕.srt';a.click();URL.revokeObjectURL(url)
 }
 useEffect(()=>{loadVoiceProfiles()},[])

 const totalChars=useMemo(()=>lines.reduce((n,l)=>n+l.text.length,0),[lines])
 function changeMode(m:'local'|'cloud'|'hybrid'){setMode(m);setProvider(m==='local'?'local-tts':m==='cloud'?'cloud-tts':'local-first')}
 function patchLine(id:string,p:Partial<Line>){setLines(prev=>prev.map(l=>l.id===id?{...l,...p}:l))}
 function addVoice(){setVoices(v=>[...v,{id:crypto.randomUUID(),name:`音色 ${v.length+1}`,character:'新角色',provider,voice_id:'',speed:1,pitch:0,style:'自然'}])}
 async function generate(){
  if(!lines.some(l=>l.text.trim())){setMessage('请至少填写一条角色对白或旁白。');return}
  if(cloud&&!consent){setMessage('云端或混合模式需要授权本次发送文本及音色配置。');return}
  setBusy(true);setMessage('')
  try{
   const r=await api<any>('/api/v1/voice/generate',{method:'POST',body:JSON.stringify({project_name:projectName,execution_mode:mode,provider,cloud_upload_authorized:consent,lines:lines.filter(l=>l.text.trim()).map(l=>({line_id:l.id,character:l.character,text:l.text,emotion:l.emotion,voice_id:l.voiceId,speed:l.speed,start_sec:l.start})),output_format:'wav'})})
   if(r.lines)setLines(prev=>prev.map(l=>{const result=r.lines.find((x:any)=>x.line_id===l.id);return result?({...l,...result,status:result.status==='queued'?'queued':result.status==='succeeded'?'done':result.status||'queued'}):l}))
   if(r.audio_url)setAudioUrl(r.audio_url)
   setMessage(r.audio_url||r.lines?'语音生成结果已返回。':'语音任务已提交，请在任务中心查看进度。')
  }catch{setMessage('语音生成 API 暂不可用。当前保留了配音编辑和任务提交界面，不会伪造音频结果。')}
  finally{setBusy(false)}
 }
 return <div className="page voice-studio">
  <div className="page-title"><div><div className="eyebrow">VOICE & LIP SYNC</div><h1>配音与口型同步中心</h1><p>为不同角色分配音色，生成对白与旁白，并将音频关联到视频口型同步任务。</p></div><span className="video-status-tag"><ShieldCheck size={14}/> 本地优先 · 云端授权</span></div>
  <div className="voice-layout">
   <section className="voice-main">
    <div className="voice-config panel">
     <div className="image-section-title"><AudioLines size={16}/><b>配音项目设置</b></div>
     <label className="video-field">项目名称<input value={projectName} onChange={e=>setProjectName(e.target.value)}/></label>
     <div className="image-mode-cards">{([{id:'local',label:'本地合成',sub:'本地 TTS 服务',icon:HardDrive},{id:'cloud',label:'云端合成',sub:'云端语音 API',icon:Cloud},{id:'hybrid',label:'混合模式',sub:'本地优先 / 云端补充',icon:Layers3}] as const).map(x=><button key={x.id} className={mode===x.id?'active':''} onClick={()=>changeMode(x.id)}><x.icon size={16}/><b>{x.label}</b><small>{x.sub}</small></button>)}</div>
     <label className="video-field">语音服务<select value={provider} onChange={e=>setProvider(e.target.value)}>{(mode==='local'?[['local-tts','本地 TTS（后端配置）'],['piper','Piper（本地）'],['xtts','多语种 TTS（本地）']]:mode==='cloud'?[['cloud-tts','云端 TTS（后端配置）']]:[['local-first','本地优先，云端补充']]).map(x=><option key={x[0]} value={x[0]}>{x[1]}</option>)}</select></label>
     <div className="voice-list-head"><b>角色声音配置</b><div className="voice-profile-actions"><button className="text-link" onClick={loadVoiceProfiles} disabled={voiceLoading}><RefreshCw size={12}/> 刷新</button><button className="text-link" onClick={saveVoiceProfiles} disabled={voiceSaveBusy}><Save size={12}/> 保存</button><button className="text-link" onClick={addVoice}><Plus size={13}/> 添加音色</button></div></div>
     {voices.length===0&&<div className="voice-empty-small">尚未配置角色音色。可以先添加角色声音映射。</div>}
     {voices.map(v=><div className="voice-profile" key={v.id}><div className="voice-avatar"><Mic2 size={16}/></div><div className="voice-profile-fields"><input aria-label="音色名称" value={v.name} onChange={e=>setVoices(prev=>prev.map(x=>x.id===v.id?{...x,name:e.target.value}:x))}/><input aria-label="角色名" value={v.character} onChange={e=>setVoices(prev=>prev.map(x=>x.id===v.id?{...x,character:e.target.value}:x))} placeholder="关联角色"/><input aria-label="服务音色 ID" value={v.voice_id} onChange={e=>setVoices(prev=>prev.map(x=>x.id===v.id?{...x,voice_id:e.target.value}:x))} placeholder="Provider Voice ID"/></div><div className="voice-profile-buttons"><button className="icon-button" title="试听音色" onClick={()=>previewVoice(v)} disabled={voicePreviewBusy===v.id}>{voicePreviewBusy===v.id?<LoaderCircle size={13}/>:<Play size={13}/>}</button><button className="icon-button" title="删除音色" onClick={()=>setVoices(prev=>prev.filter(x=>x.id!==v.id))}><Trash2 size={14}/></button></div></div>)}
    </div>
    <div className="voice-lines panel">
     <div className="voice-lines-head"><div><b>对白与旁白时间轴</b><span>{lines.length} 条台词 · {totalChars} 字符</span></div><div className="voice-profile-actions"><button className="outline-button" onClick={exportSrt}><Subtitles size={12}/> 导出 SRT</button><button className="outline-button" onClick={()=>setLines(prev=>[...prev,makeLine()])}><Plus size={13}/> 添加台词</button></div></div>
     {lines.map((l,i)=><div className="voice-line" key={l.id}><div className="voice-line-index">{String(i+1).padStart(2,'0')}</div><div className="voice-line-fields"><div className="voice-line-top"><input value={l.character} onChange={e=>patchLine(l.id,{character:e.target.value})} placeholder="角色名称"/><select value={l.emotion} onChange={e=>patchLine(l.id,{emotion:e.target.value})}>{['自然','开心','悲伤','愤怒','紧张','低沉','惊讶','耳语','旁白'].map(x=><option key={x}>{x}</option>)}</select><select value={l.voiceId} onChange={e=>patchLine(l.id,{voiceId:e.target.value})}><option value="">默认音色</option>{voices.map(v=><option key={v.id} value={v.id}>{v.name} · {v.character}</option>)}</select></div><textarea rows={2} value={l.text} onChange={e=>patchLine(l.id,{text:e.target.value})} placeholder="输入角色对白或旁白…"/><div className="voice-line-bottom"><label>开始时间（秒）<input type="number" min="0" value={l.start} onChange={e=>patchLine(l.id,{start:Math.max(0,Number(e.target.value)||0)})}/></label><label>语速<input type="number" min=".5" max="2" step=".1" value={l.speed} onChange={e=>patchLine(l.id,{speed:Math.max(.5,Math.min(2,Number(e.target.value)||1))})}/></label><span className={`voice-line-status ${l.status}`}>{l.status==='done'?'已生成':l.status==='failed'?'失败':l.status==='queued'?'排队中':'待生成'}</span></div></div><button className="icon-button" title="删除台词" onClick={()=>setLines(prev=>prev.filter(x=>x.id!==l.id))}><Trash2 size={14}/></button></div>)}
     <div className="voice-submit-row">{cloud&&<label className="image-consent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/><span><b>授权本次将对白文本和音色配置发送至云端</b><small>如需上传声音样本或视频，将另行确认。</small></span></label>}<button className="primary-button" onClick={generate} disabled={busy}>{busy?<><LoaderCircle size={14} className="spin"/> 正在生成…</>:<><Sparkles size={14}/> 生成配音</>}</button></div>
     {message&&<div className="analysis-message warn"><AlertTriangle size={14}/><span>{message}</span></div>}
     {audioUrl&&<div className="voice-audio-result"><Volume2 size={16}/><audio controls src={audioUrl}/><a href={audioUrl} download>下载音频</a></div>}
    </div>
   </section>
   <aside className="voice-side">
    <div className="panel lipsync-panel"><h3>本地数字人入口</h3><p>参考图＋短音频驱动生成已集中到当前项目的Agent制作中心，支持任务保存、结果预览和人工审片。已有单人短片可在同一页面生成独立嘴部编辑候选；支持范围与模型通知需核对。长片和云端修复未开放。</p><Link className="outline-button" to="/agents">打开Agent数字人生成</Link></div>
    <div className="panel voice-timeline-note"><b><Clock3 size={14}/> 时间轴说明</b><p>当前可编辑每句台词的开始时间和语速。精确字级时间戳、自动字幕和音视频波形对齐，需要后端返回词级时间戳后再实现。</p></div>
   </aside>
  </div>
 </div>
}
