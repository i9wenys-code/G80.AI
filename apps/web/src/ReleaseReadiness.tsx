import { useMemo, useState } from 'react'
import { api } from './api'
import { Rocket, ShieldCheck, CheckCircle2, Circle, AlertTriangle, Download, RefreshCw, PackageCheck, FileCheck2, Monitor, Database, Cpu, Cloud, ClipboardCheck } from 'lucide-react'

type Gate={id:string;title:string;area:string;required:boolean;detail:string;done:boolean;evidence:string}
const initial:Gate[]=[
 {id:'web-build',title:'React 前端生产构建通过',area:'构建',required:true,detail:'在干净环境执行 npm ci 与 npm run build，保存构建日志。',done:false,evidence:''},
 {id:'desktop-build',title:'WebView2 桌面宿主发布通过',area:'构建',required:true,detail:'.NET restore / publish 成功，生产模式加载本地 wwwroot。',done:false,evidence:''},
 {id:'backend-package',title:'FastAPI 后端可部署',area:'后端',required:true,detail:'后端可执行包、依赖、迁移脚本及健康检查已实际验证。',done:false,evidence:''},
 {id:'database',title:'数据库初始化与迁移验证',area:'数据',required:true,detail:'新装初始化、升级迁移、备份恢复及数据保留测试通过。',done:false,evidence:''},
 {id:'local-ai',title:'本地 AI 引擎实机验证',area:'AI 引擎',required:true,detail:'在目标 Windows GPU 上完成 ComfyUI 与至少一条图像/视频工作流测试。',done:false,evidence:''},
 {id:'cloud-provider',title:'云端 Provider 授权与费用确认',area:'AI 引擎',required:true,detail:'密钥安全存储、权限检查、费用提示及用户确认流程通过。',done:false,evidence:''},
 {id:'episode-e2e',title:'整集生产端到端验收',area:'生产链路',required:true,detail:'真实素材经过剧本、分镜、生成、配音、剪辑并输出可解码 MP4。',done:false,evidence:''},
 {id:'media-quality',title:'媒体质量检查通过',area:'生产链路',required:true,detail:'ffprobe、音画时长、字幕、画幅和关键镜头质量检查通过。',done:false,evidence:''},
 {id:'security',title:'安全与隐私检查通过',area:'安全',required:true,detail:'密钥不落日志、API 仅本机监听、文件访问边界和权限检查通过。',done:false,evidence:''},
 {id:'installer',title:'Windows 安装与卸载测试通过',area:'发行',required:true,detail:'干净 Windows 10/11 x64 安装、启动、升级、卸载及保留数据测试通过。',done:false,evidence:''},
 {id:'signing',title:'安装包签名与哈希校验',area:'发行',required:true,detail:'发布签名、SHA-256、版本清单和回滚包验证通过。',done:false,evidence:''},
 {id:'docs-support',title:'用户文档与故障诊断齐备',area:'交付',required:false,detail:'安装说明、模型配置、常见故障和日志导出说明已准备。',done:false,evidence:''},
]
export default function ReleaseReadiness(){
 const [gates,setGates]=useState(initial)
 const [version,setVersion]=useState('0.30.0-rc.1')
 const [target,setTarget]=useState('Windows 10 / 11 x64')
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('此页面是发行门禁清单。只有实际测试完成并填写证据后，才应勾选对应项目。')
 const required=gates.filter(x=>x.required)
 const passed=required.filter(x=>x.done).length
 const ready=passed===required.length
 const grouped=useMemo(()=>Array.from(new Set(gates.map(x=>x.area))),[gates])
 function update(id:string,patch:Partial<Gate>){setGates(prev=>prev.map(g=>g.id===id?{...g,...patch}:g))}
 async function fetchBackendStatus(){
  setBusy(true)
  try{
   const r=await api<any>('/api/v1/release/readiness')
   if(Array.isArray(r.gates)){
    setGates(prev=>prev.map(g=>{const remote=r.gates.find((x: any)=>x.id===g.id);return remote?{...g,done:remote.status==='passed',evidence:remote.evidence||g.evidence}:g}))
   }
   if(r.version)setVersion(r.version)
   setMessage('已读取后端发行门禁状态；请核对每项证据是否对应本次候选版本。')
  }catch(e){setMessage(e instanceof Error?e.message:'发行门禁后端未连接；当前清单仅在本页面编辑，不代表自动化测试已通过。')}
  finally{setBusy(false)}
 }
 function exportManifest(){
  const manifest={product:'80era AI Studio',version,target,created_at:new Date().toISOString(),release_status:ready?'READY_FOR_FINAL_REVIEW':'BLOCKED',required_gates:{total:required.length,passed,blocked:required.length-passed},gates}
  const blob=new Blob([JSON.stringify(manifest,null,2)],{type:'application/json'})
  const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=`80era-${version}-release-readiness.json`;a.click();URL.revokeObjectURL(url)
 }
 return <div className="page release-readiness">
  <div className="page-title"><div><div className="eyebrow">RELEASE ENGINEERING · GO / NO-GO</div><h1>正式发行整合与验收中心</h1><p>统一检查构建、后端、AI 引擎、整集生产、安全和 Windows 安装交付条件。</p></div><button className="outline-button" onClick={fetchBackendStatus} disabled={busy}><RefreshCw size={13}/> 同步后端状态</button></div>
  <section className="panel release-hero"><div className="release-hero-icon"><Rocket size={22}/></div><div className="release-hero-main"><b>80era AI Studio</b><small>候选版本 <input value={version} onChange={e=>setVersion(e.target.value)}/> · 目标平台 <select value={target} onChange={e=>setTarget(e.target.value)}><option>Windows 10 / 11 x64</option><option>Windows 11 x64</option></select></small><p>发行状态由必需门禁决定。页面不会把未执行的测试标记为通过。</p></div><div className="release-score"><strong>{passed}/{required.length}</strong><small>必需门禁通过</small></div></section>
  <section className="panel release-progress"><div className="release-progress-head"><b><PackageCheck size={14}/> 发行门禁进度</b><span className={ready?'ready':'blocked'}>{ready?'可进入最终人工复核':'暂不可发行'}</span></div><div className="release-progress-bar"><span style={{width:`${passed/required.length*100}%`}}/></div><small>{ready?'所有必需项已勾选；仍需由发布负责人核验证据并批准发行。':`还有 ${required.length-passed} 项必需验收未完成。`}</small></section>
  {grouped.map(area=><section className="panel release-group" key={area}><div className="release-group-title"><b>{area}</b><small>{gates.filter(x=>x.area===area&&x.done).length}/{gates.filter(x=>x.area===area).length} 已完成</small></div>{gates.filter(x=>x.area===area).map(g=><div className="release-gate" key={g.id}><button className={`release-check ${g.done?'done':''}`} onClick={()=>update(g.id,{done:!g.done})} title="切换验收状态">{g.done?<CheckCircle2 size={17}/>:<Circle size={17}/>}</button><div className="release-gate-main"><div><b>{g.title}</b>{g.required&&<em>必需</em>}</div><small>{g.detail}</small><input value={g.evidence} onChange={e=>update(g.id,{evidence:e.target.value})} placeholder="填写证据：测试报告编号、日志路径、验收人或备注"/></div></div>)}</section>)}
  <section className="panel release-actions"><div><b><ShieldCheck size={14}/> 发布决策</b><p>{ready?'必需门禁均已勾选。请由负责人复核证据、签名产物并批准发布。':'当前版本仍有必需门禁未完成，不应生成正式发行包或对外宣称已通过验收。'}</p><small>勾选状态是人工记录；后端自动化结果需通过同步接口提供，最终发布仍需独立审批。</small></div><button className="primary-button" onClick={exportManifest}><Download size={13}/> 导出发行验收清单</button></section>
  <div className="release-note"><AlertTriangle size={14}/>{message}</div>
 </div>
}
