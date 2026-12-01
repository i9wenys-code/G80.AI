import { useState } from 'react'
import { api } from './api'
import { Activity, CheckCircle2, XCircle, AlertTriangle, RefreshCw, Play, Server, Database, Cpu, Image, Video, AudioLines, Film, FolderKanban, ShieldCheck, Clock3 } from 'lucide-react'

type Result={id:string;name:string;group:string;status:'passed'|'failed'|'warning'|'pending';detail:string;elapsed_ms?:number;checked_at?:string}
const checks=[
 {id:'backend',name:'后端 API 健康',group:'基础服务',path:'/health',method:'GET'},
 {id:'projects',name:'项目管理 API',group:'业务模块',path:'/api/v1/projects',method:'GET'},
 {id:'assets',name:'项目资产库 API',group:'业务模块',path:'/api/v1/asset-vault/items?limit=1',method:'GET'},
 {id:'tasks',name:'任务中心 API',group:'业务模块',path:'/api/v1/tasks?limit=1',method:'GET'},
 {id:'runtime',name:'本地 / 云端运行时 API',group:'AI 引擎',path:'/api/v1/runtime/status',method:'GET'},
 {id:'comfyui',name:'ComfyUI 连接代理',group:'AI 引擎',path:'/api/v1/comfyui/health',method:'GET'},
 {id:'video',name:'视频引擎配置 API',group:'AI 引擎',path:'/api/v1/videos/health',method:'GET'},
 {id:'voice',name:'语音服务配置 API',group:'AI 引擎',path:'/api/v1/voice/health',method:'GET'},
 {id:'editor',name:'FFmpeg 渲染服务 API',group:'媒体生产',path:'/api/v1/editor/health',method:'GET'},
 {id:'storage',name:'媒体存储 API',group:'媒体生产',path:'/api/v1/media/health',method:'GET'},
]
export default function IntegrationTestCenter(){
 const [results,setResults]=useState<Result[]>(checks.map(c=>({...c,status:'pending',detail:'尚未测试'})))
 const [running,setRunning]=useState(false)
 const [message,setMessage]=useState('测试将调用真实后端接口；接口未实现或无法连接时会如实标记失败。')
 const [lastRun,setLastRun]=useState('')
 const passed=results.filter(x=>x.status==='passed').length
 const failed=results.filter(x=>x.status==='failed').length
 const warnings=results.filter(x=>x.status==='warning').length
 async function runOne(c:typeof checks[number]){
  const start=performance.now()
  try{
   const data=await api<any>(c.path,{method:'GET'})
   const elapsed=Math.round(performance.now()-start)
   const healthy=data?.status==='error'||data?.ok===false||data?.healthy===false
   const result:Result={...c,status:healthy?'failed':'passed',detail:healthy?(data?.message||data?.detail||'服务返回异常状态'):'接口可访问并返回响应',elapsed_ms:elapsed,checked_at:new Date().toISOString()}
   setResults(prev=>prev.map(x=>x.id===c.id?result:x))
   return result
  }catch(e){
   const elapsed=Math.round(performance.now()-start)
   const result:Result={...c,status:'failed',detail:e instanceof Error?e.message:'请求失败',elapsed_ms:elapsed,checked_at:new Date().toISOString()}
   setResults(prev=>prev.map(x=>x.id===c.id?result:x))
   return result
  }
 }
 async function runAll(){
  setRunning(true);setMessage('正在逐项检查后端接口…')
  setResults(checks.map(c=>({...c,status:'pending',detail:'等待测试'})))
  const all:Result[]=[]
  for(const c of checks){all.push(await runOne(c))}
  setLastRun(new Date().toLocaleString())
  const ok=all.filter(x=>x.status==='passed').length
  setMessage(`测试完成：${ok}/${checks.length} 项接口检查通过。接口可访问不代表模型已成功生成内容，仍需执行端到端实测。`)
  setRunning(false)
 }
 function exportReport(){
  const report={product:'80era-AI',suite:'integration-smoke-tests',executed_at:lastRun||new Date().toISOString(),summary:{total:results.length,passed,failed,warnings},results}
  const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}))
  const a=document.createElement('a');a.href=url;a.download='80era-integration-test-report.json';a.click();URL.revokeObjectURL(url)
 }
 const grouped=Array.from(new Set(checks.map(x=>x.group)))
 return <div className="page integration-test-center">
  <div className="page-title"><div><div className="eyebrow">SYSTEM INTEGRATION · SMOKE TEST</div><h1>全系统集成测试中心</h1><p>检查 80era 后端、项目数据、资产库、任务中心、本地 AI 引擎和媒体生产服务是否可连接。</p></div><button className="primary-button" onClick={runAll} disabled={running}>{running?<RefreshCw size={13} className="spin"/>:<Play size={13}/>} 开始全部测试</button></div>
  <div className="integration-summary">
   <div className="panel"><small>检查项目</small><b>{results.length}</b><span>接口连通性</span></div>
   <div className="panel"><small>通过</small><b className="good">{passed}</b><span>真实响应正常</span></div>
   <div className="panel"><small>失败</small><b className="bad">{failed}</b><span>不可连接或异常</span></div>
   <div className="panel"><small>未测试</small><b>{results.filter(x=>x.status==='pending').length}</b><span>等待执行</span></div>
  </div>
  {grouped.map(group=><section className="panel integration-group" key={group}><div className="editor-panel-heading"><div><b><Activity size={14}/> {group}</b><small>逐项调用真实 API，不使用模拟成功数据</small></div></div>{checks.filter(c=>c.group===group).map(c=>{const r=results.find(x=>x.id===c.id)!;return <div className="integration-row" key={c.id}><div className="integration-row-icon">{c.group==='基础服务'?<Server size={15}/>:c.group==='业务模块'?<FolderKanban size={15}/>:c.group==='AI 引擎'?<Cpu size={15}/>:<Film size={15}/>}</div><div className="integration-row-main"><b>{c.name}</b><small>{c.method} {c.path}</small>{r.status!=='pending'&&<p>{r.detail}</p>}</div><div className="integration-row-meta">{r.elapsed_ms!==undefined&&<small><Clock3 size={11}/> {r.elapsed_ms} ms</small>}<span className={`integration-state ${r.status}`}>{r.status==='passed'?<CheckCircle2 size={12}/>:r.status==='failed'?<XCircle size={12}/>:<AlertTriangle size={12}/>} {r.status==='passed'?'通过':r.status==='failed'?'失败':'未测试'}</span></div><button className="outline-button" onClick={()=>runOne(c)} disabled={running}><RefreshCw size={11}/> 单项测试</button></div>})}</section>)}
  <div className="panel integration-footer"><div><b>测试说明</b><p>{message}</p>{lastRun&&<small>最近执行：{lastRun}</small>}</div><button className="outline-button" onClick={exportReport}><ShieldCheck size={12}/> 导出测试报告</button></div>
  <div className="integration-caveat">当前为接口级 Smoke Test。ComfyUI、Wan / LTX、TTS、FFmpeg 的真实生成能力，还必须分别执行带输入素材的端到端任务，并验证输出文件、时长、编码和内容质量。</div>
 </div>
}
