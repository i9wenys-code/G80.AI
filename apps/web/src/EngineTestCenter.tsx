import { useState } from 'react'
import { api, apiPaths } from './api'
import { Activity, CheckCircle2, XCircle, CircleDashed, RefreshCw, Server, Workflow, Boxes, ListChecks, HardDrive, Cloud, Image, Video, AudioLines, AlertTriangle, LoaderCircle, ExternalLink } from 'lucide-react'

type Check={id:string;label:string;detail:string;status:'idle'|'running'|'ok'|'fail';message?:string;duration?:number}
const initial:Check[]=[
{id:'health',label:'80era 后端健康检查',detail:'GET /api/v1/health',status:'idle'},
{id:'models',label:'模型中心 API',detail:'GET /api/v1/models',status:'idle'},
{id:'providers',label:'Provider 配置 API',detail:'GET /api/v1/providers',status:'idle'},
{id:'tasks',label:'任务中心 API',detail:'GET /api/v1/tasks',status:'idle'},
{id:'runtime',label:'运行时配置 API',detail:'GET /api/v1/settings/runtime',status:'idle'},
]
export default function EngineTestCenter(){
 const [checks,setChecks]=useState(initial)
 const [busy,setBusy]=useState(false)
 const [comfyUrl,setComfyUrl]=useState('http://127.0.0.1:8188')
 const [comfy,setComfy]=useState<Check>({id:'comfy',label:'ComfyUI 本地连接',detail:'通过后端代理检查 /system_stats',status:'idle'})
 const [notice,setNotice]=useState('')
 const done=checks.filter(x=>x.status==='ok').length+(comfy.status==='ok'?1:0)
 const fail=checks.filter(x=>x.status==='fail').length+(comfy.status==='fail'?1:0)
 async function runChecks(){
  setBusy(true);setNotice('')
  const endpoints=[['health',apiPaths.health],['models',apiPaths.models],['providers',apiPaths.providers],['tasks',apiPaths.tasks],['runtime',apiPaths.runtime]] as const
  setChecks(initial.map(x=>({...x,status:'running',message:undefined,duration:undefined})))
  for(const [id,path] of endpoints){
   const start=performance.now()
   try{
    const data=await api<any>(path)
    const duration=Math.round(performance.now()-start)
    const count=Array.isArray(data)?data.length:Array.isArray(data?.items)?data.items.length:undefined
    setChecks(prev=>prev.map(x=>x.id===id?{...x,status:'ok',duration,message:count===undefined?'接口响应正常':`接口响应正常 · ${count} 条记录`}:x))
   }catch(e){
    setChecks(prev=>prev.map(x=>x.id===id?{...x,status:'fail',duration:Math.round(performance.now()-start),message:e instanceof Error?e.message:'请求失败'}:x))
   }
  }
  setBusy(false)
 }
 async function testComfy(){
  setComfy({...comfy,status:'running',message:undefined})
  const start=performance.now()
  try{
   const r=await api<any>('/api/v1/runtime/connections/test',{method:'POST',body:JSON.stringify({kind:'comfyui',base_url:comfyUrl})})
   const ok=r.ok===true||r.status==='online'||r.status==='ok'
   setComfy({...comfy,status:ok?'ok':'fail',duration:Math.round(performance.now()-start),message:r.message||r.status||'后端已返回检测结果'})
  }catch(e){setComfy({...comfy,status:'fail',duration:Math.round(performance.now()-start),message:e instanceof Error?e.message:'连接测试失败'})}
 }
 const icon=(s:Check['status'])=>s==='ok'?<CheckCircle2 size={17}/>:s==='fail'?<XCircle size={17}/>:s==='running'?<LoaderCircle size={17} className="spin"/>:<CircleDashed size={17}/>
 return <div className="page engine-test-center">
  <div className="page-title"><div><div className="eyebrow">ENGINE INTEGRATION · SMOKE TEST</div><h1>真实模型连接与运行验证</h1><p>先验证 80era 后端、模型目录、Provider、任务中心和本地 ComfyUI 的连接状态，再进入实际生成联调。</p></div><button className="primary-button" onClick={runChecks} disabled={busy}>{busy?<><LoaderCircle size={14} className="spin"/> 正在检测</>:<><RefreshCw size={14}/> 一键检测基础接口</>}</button></div>
  <div className="engine-test-summary"><div className="panel"><b>{done}/6</b><span>检测通过</span></div><div className="panel"><b>{fail}</b><span>检测失败</span></div><div className="panel"><b>{checks.filter(x=>x.status==='idle').length+(comfy.status==='idle'?1:0)}</b><span>尚未检测</span></div></div>
  <div className="panel engine-check-panel"><div className="editor-panel-heading"><div><b><Server size={14}/> 后端基础服务</b><small>每项独立请求真实 API，不使用模拟状态</small></div><span>{done} / 6 通过</span></div>{checks.map(c=><div className="engine-check-row" key={c.id}><div className={`engine-check-icon ${c.status}`}>{icon(c.status)}</div><div className="engine-check-copy"><b>{c.label}</b><small>{c.detail}</small>{c.message&&<em>{c.message}</em>}</div>{c.duration!=null&&<span className="engine-latency">{c.duration} ms</span>}</div>)}</div>
  <div className="panel engine-check-panel"><div className="editor-panel-heading"><div><b><HardDrive size={14}/> 本地 ComfyUI 连接</b><small>通过 80era 后端代理访问本地服务，避免浏览器跨域限制</small></div><span className={`engine-status ${comfy.status}`}>{comfy.status==='ok'?'已连接':comfy.status==='fail'?'失败':comfy.status==='running'?'检测中':'待检测'}</span></div><label className="video-field">ComfyUI 地址<input value={comfyUrl} onChange={e=>setComfyUrl(e.target.value)} placeholder="http://127.0.0.1:8188"/></label><button className="outline-button" onClick={testComfy} disabled={comfy.status==='running'}><Activity size={13}/> 测试本地连接</button>{comfy.message&&<div className={`engine-result ${comfy.status}`}>{icon(comfy.status)}{comfy.message}{comfy.duration!=null?` · ${comfy.duration} ms`:''}</div>}</div>
  <div className="engine-next-grid">
   <div className="panel engine-next-card"><Image size={18}/><b>图片生成联调</b><p>下一步验证 ComfyUI workflow 提交、队列状态、输出图片回收。</p><span>需要有效 workflow JSON 和模型文件</span></div>
   <div className="panel engine-next-card"><Video size={18}/><b>视频生成联调</b><p>验证 Wan / LTX 工作流、显存峰值、生成耗时和输出视频。</p><span>按本地实际模型版本逐项测试</span></div>
   <div className="panel engine-next-card"><AudioLines size={18}/><b>语音生成联调</b><p>验证本地或云端 TTS、音频文件归档及角色音色配置。</p><span>需配置 TTS Provider</span></div>
  </div>
  <div className="engine-warning"><AlertTriangle size={14}/> 本版只执行连接与基础 API 冒烟测试，不会自动调用付费模型或启动高显存视频生成。图片、视频和语音生成测试应在 Provider 配置、工作流和费用确认后逐项执行。</div>
 </div>
}
