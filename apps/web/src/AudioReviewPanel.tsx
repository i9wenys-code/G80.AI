import {useEffect,useRef,useState} from 'react'
import {api,API_BASE} from './api'
import type {Run} from './AgentStudio'
type Job={id:string;status:string;error?:string;spec:{expected_text:string};report?:{transcript:{text:string;digital_silence:boolean;elapsed_sec:number;segments:{start:number;end:number;text:string}[]};comparison:{text_comparison_available:boolean;difference_count:number;differences:{type:string;expected:string;heard:string}[];subtitle_timing:{index:number;status:string;start_delta_sec?:number;end_delta_sec?:number}[];limits:string[]}}}
const labels:Record<string,string>={queued:'排队中',running:'本机识别中',review:'识别结束，待人工听看',failed:'执行失败',needs_attention:'执行中断，须核对本机进程'}
export default function AudioReviewPanel({projectId,run}:{projectId:string;run:Run}){
 const base=`/api/v1/projects/${projectId}/agents/${run.id}/audio-reviews`,alive=useRef(true),key=useRef(crypto.randomUUID())
 const [sources,setSources]=useState<{id:string;filename:string}[]>([]),[jobs,setJobs]=useState<Job[]>([]),[media,setMedia]=useState(''),[text,setText]=useState(''),[srt,setSrt]=useState(''),[ack,setAck]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState('')
 async function load(){if(run.project_id!==projectId)return;const d=await api<{sources:typeof sources;jobs:Job[]}>(base);if(!Array.isArray(d.sources)||!Array.isArray(d.jobs))throw new Error('对白复核接口返回格式不正确，请刷新或重启工作台。');if(alive.current){setSources(d.sources);setJobs(d.jobs)}}
 useEffect(()=>{alive.current=true;void load().catch(e=>{if(alive.current)setMessage((e as Error).message)});return()=>{alive.current=false}},[base])
 useEffect(()=>{if(!jobs.some(j=>['queued','running'].includes(j.status)))return;const timer=setInterval(()=>void load().catch(e=>{if(alive.current)setMessage((e as Error).message)}),4000);return()=>clearInterval(timer)},[jobs,base])
 function changed(){key.current=crypto.randomUUID();setAck(false)}
 async function act(fn:()=>Promise<void>){setBusy(true);setMessage('');try{await fn()}catch(e){if(alive.current)setMessage((e as Error).message)}finally{if(alive.current)setBusy(false)}}
 if(run.project_id!==projectId)return null
 return <section className="pf-preview"><h3>本机对白与字幕复核</h3><p>离线 Whisper small 在 CPU 识别本集声音，最长10分钟。时间码是估计；不能据此判断口型同步、声音身份或全片剧情通过。</p>
 <button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{const c=await api<{available:boolean;blocking?:string}>(base+'/capabilities');if(alive.current)setMessage(c.available?'本机离线识别依赖已校验；尚未执行识别。':c.blocking||'依赖未就绪')})}>检查本机识别能力</button>
 <details><summary>新建对白复核（一次识别，不覆盖字幕）</summary>
 <label className="script-field">本集声音或视频<select aria-label="对白复核素材" value={media} onChange={e=>{setMedia(e.target.value);changed()}}><option value="">选择已关联素材</option>{sources.map(s=><option key={s.id} value={s.id}>{s.filename}</option>)}</select></label>
 <label className="script-field">已确认的实际对白（可选，只填朗读正文）<textarea aria-label="复核对白" rows={4} value={text} onChange={e=>{setText(e.target.value);changed()}}/></label>
 <label className="script-field">定时字幕 SRT（可选；有字幕时以其正文为依据）<textarea aria-label="复核字幕SRT" rows={5} placeholder={'1\n00:00:00,000 --> 00:00:02,000\n对白正文'} value={srt} onChange={e=>{setSrt(e.target.value);changed()}}/></label>
 <p>不填依据时只转写；没有定时字幕时只比较文字。默认中文识别。BGM、口音、短句可能造成误识别，差异必须人工听看。</p>
 <label className="agent-check"><input aria-label="确认离线对白复核" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)}/>确认以上依据，授权一次本机离线识别；正文与音视频不上传云端</label>
 <button className="primary-button" disabled={busy||!media||!ack||run.stale||jobs.some(j=>['queued','running'].includes(j.status))} onClick={()=>void act(async()=>{await api(base,{method:'POST',body:JSON.stringify({revision:run.revision,request_key:key.current,media_id:media,expected_text:text,subtitle_srt:srt,language:'zh',confirmed:ack})});if(alive.current){await load();setAck(false);key.current=crypto.randomUUID();setMessage('已保存并排队。重复点击不会重复创建同一请求；识别完成后请人工听看。')}})}>保存并开始本机识别</button></details>
 <div className="agent-controls"><button className="outline-button" disabled={busy} onClick={()=>void act(load)}>刷新对白复核</button></div>{message&&<p role="status">{message}</p>}
 {jobs.map(j=><details key={j.id} open={['queued','running'].includes(j.status)}><summary>{labels[j.status]||j.status} · {j.id}</summary>{j.error&&<p role="alert">{j.error}</p>}{j.status==='needs_attention'&&<button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{await api(base+'/'+j.id+'/recover',{method:'POST',body:JSON.stringify({confirmed:true})});if(alive.current){await load();setMessage('已校验并恢复原报告，没有重新识别。')}})}>只恢复已完成报告（不重新识别）</button>}{j.report&&<><p>已保存识别报告 · {j.report.transcript.elapsed_sec} 秒 · {j.report.transcript.digital_silence?'检测到数字静音；请确认是否符合导演设计。':'请结合原声核对误听和漏听。'}</p><p>{j.report.transcript.text||'未识别到文字'}</p><p>{j.report.comparison.text_comparison_available?`文字差异 ${j.report.comparison.difference_count} 处（提示，不自动判错）`:'未提供对白依据，仅转写。'}</p>
 {j.report.comparison.differences.map((d,i)=><p key={i}>依据：{d.expected||'无'} / 识别：{d.heard||'无'}</p>)}
 {j.report.comparison.subtitle_timing.map(c=><p key={c.index}>字幕 {c.index}：{c.status==='insufficient_text_match'?'文字匹配不足，未估算偏移':`估计起点偏移 ${c.start_delta_sec} 秒，终点偏移 ${c.end_delta_sec} 秒；需人工听看`}</p>)}
 <details><summary>识别时间码</summary>{j.report.transcript.segments.map((s,i)=><p key={i}>{s.start.toFixed(2)}～{s.end.toFixed(2)} 秒：{s.text}</p>)}</details>
 <div className="agent-controls"><a className="outline-button" href={API_BASE+base+'/'+j.id+'/export/json'} download>导出复核报告</a><a className="outline-button" href={API_BASE+base+'/'+j.id+'/export/srt'} download>导出识别字幕草稿</a></div><p>{j.report.comparison.limits.join(' ')}</p></>}</details>)}
 </section>
}
