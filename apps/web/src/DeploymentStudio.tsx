import { useEffect, useState } from 'react'
import { api } from './api'
import { Download, RefreshCw, Server, HardDrive, Cpu, Database, Cloud, ShieldCheck, CheckCircle2, XCircle, AlertTriangle, Rocket, RotateCcw, LoaderCircle, ExternalLink, Monitor } from 'lucide-react'

type Check={id:string;name:string;status:'passed'|'failed'|'warning'|'pending';detail:string}
type Release={version:string;channel?:string;published_at?:string;notes?:string;download_url?:string;sha256?:string;mandatory?:boolean}
export default function DeploymentStudio(){
 const [checks,setChecks]=useState<Check[]>([
  {id:'os',name:'Windows 10 / 11 x64',status:'pending',detail:'等待检查'},
  {id:'webview',name:'WebView2 Runtime',status:'pending',detail:'由桌面安装器检测'},
  {id:'dotnet',name:'.NET Desktop Runtime',status:'pending',detail:'由桌面安装器检测'},
  {id:'python',name:'Python / 后端运行环境',status:'pending',detail:'由本地部署服务检测'},
  {id:'storage',name:'本地存储空间',status:'pending',detail:'由本地部署服务检测'},
  {id:'comfyui',name:'ComfyUI 服务',status:'pending',detail:'由本地部署服务检测'},
 ])
 const [busy,setBusy]=useState(false)
 const [updateBusy,setUpdateBusy]=useState(false)
 const [message,setMessage]=useState('部署检测需要桌面端本地代理支持；网页不会伪装成能读取 Windows 系统环境。')
 const [release,setRelease]=useState<Release|null>(null)
 const [currentVersion,setCurrentVersion]=useState('0.25.0')
 const [channel,setChannel]=useState('stable')
 const [consent,setConsent]=useState(false)
 const [updateState,setUpdateState]=useState('')
 useEffect(()=>{loadStatus()},[])
 async function loadStatus(){
  setBusy(true)
  try{
   const r=await api<any>('/api/v1/desktop/deployment/status')
   const incoming:Check[]=r.checks||[]
   if(incoming.length)setChecks(prev=>prev.map(x=>({...x,...(incoming.find(y=>y.id===x.id)||{})})))
   if(r.version)setCurrentVersion(r.version)
   setMessage('已从本地部署代理读取环境检测结果。')
  }catch(e){setMessage(e instanceof Error?e.message:'本地部署代理未连接；请先启动 80era 本地服务。')}
  finally{setBusy(false)}
 }
 async function runSetup(){
  if(!consent){setMessage('请先确认已备份重要项目数据，并同意执行环境检查。');return}
  setBusy(true)
  try{
   const r=await api<any>('/api/v1/desktop/deployment/check',{method:'POST',body:JSON.stringify({include_optional:['comfyui','python','storage'],no_install:true})})
   if(r.checks)setChecks(prev=>prev.map(x=>({...x,...(r.checks.find((y:Check)=>y.id===x.id)||{})})))
   setMessage(r.message||'环境检查完成。缺失依赖请按检查结果安装；本次操作不会静默安装软件。')
  }catch(e){setMessage(e instanceof Error?e.message:'环境检查接口不可用；请部署本地管理代理。')}
  finally{setBusy(false)}
 }
 async function checkUpdate(){
  setUpdateBusy(true);setRelease(null);setUpdateState('')
  try{
   const r=await api<any>(`/api/v1/desktop/updates/check?channel=${encodeURIComponent(channel)}&current_version=${encodeURIComponent(currentVersion)}`)
   setRelease(r.release||r.update||null)
   setUpdateState(r.update_available?'发现可用更新。':r.message||'当前已是最新版本。')
  }catch(e){setUpdateState(e instanceof Error?e.message:'更新服务暂不可用；未执行任何下载或安装。')}
  finally{setUpdateBusy(false)}
 }
 async function prepareUpdate(){
  if(!release)return
  if(!consent){setMessage('更新前请确认已备份项目和资产。');return}
  setUpdateBusy(true)
  try{
   const r=await api<any>('/api/v1/desktop/updates/prepare',{method:'POST',body:JSON.stringify({version:release.version,channel,sha256:release.sha256,confirmed_backup:true})})
   setUpdateState(r.message||'更新已提交给桌面更新代理。请等待代理验证签名、校验哈希并执行更新。')
  }catch(e){setUpdateState(e instanceof Error?e.message:'更新准备接口不可用；没有执行安装。')}
  finally{setUpdateBusy(false)}
 }
 const icon=(id:string)=>id==='webview'?<Monitor size={15}/>:id==='dotnet'?<Server size={15}/>:id==='python'?<Cpu size={15}/>:id==='storage'?<HardDrive size={15}/>:id==='comfyui'?<Cloud size={15}/>:<ShieldCheck size={15}/>
 const statusIcon=(s:string)=>s==='passed'?<CheckCircle2 size={13}/>:s==='failed'?<XCircle size={13}/>:<AlertTriangle size={13}/>
 return <div className="page deployment-studio">
  <div className="page-title"><div><div className="eyebrow">WINDOWS DEPLOYMENT · UPDATE CENTER</div><h1>一键部署与自动更新中心</h1><p>管理 Windows 环境检测、依赖状态、版本通道和安全更新流程。</p></div><button className="outline-button" onClick={loadStatus} disabled={busy}><RefreshCw size={13}/> 刷新状态</button></div>
  <div className="deployment-hero panel"><div className="deployment-hero-icon"><Rocket size={22}/></div><div><b>80era Desktop</b><small>当前版本 v{currentVersion} · {channel==='stable'?'正式通道':'测试通道'}</small><p>部署和更新操作由本地代理执行。网页界面只展示代理返回的真实状态。</p></div></div>
  <section className="panel deployment-section"><div className="editor-panel-heading"><div><b><ShieldCheck size={14}/> 环境与依赖检测</b><small>不会未经确认自动安装系统组件</small></div><button className="primary-button" onClick={runSetup} disabled={busy}><RefreshCw size={12}/> 检查环境</button></div><div className="deployment-checks">{checks.map(c=><div className="deployment-check" key={c.id}><span className="deployment-check-icon">{icon(c.id)}</span><span className="deployment-check-text"><b>{c.name}</b><small>{c.detail}</small></span><span className={`deployment-status ${c.status}`}>{statusIcon(c.status)}{c.status==='passed'?'正常':c.status==='failed'?'缺失/异常':c.status==='warning'?'需注意':'待检测'}</span></div>)}</div></section>
  <section className="panel deployment-section"><div className="editor-panel-heading"><div><b><Download size={14}/> 软件版本与更新</b><small>检查版本、获取更新说明，安装前校验签名与 SHA-256</small></div></div><div className="deployment-update-controls"><label>更新通道<select value={channel} onChange={e=>setChannel(e.target.value)}><option value="stable">正式版 Stable</option><option value="beta">测试版 Beta</option></select></label><button className="outline-button" onClick={checkUpdate} disabled={updateBusy}>{updateBusy?<LoaderCircle size={12}/>:<RefreshCw size={12}/>} 检查更新</button></div>{updateState&&<p className="deployment-message">{updateState}</p>}{release&&<div className="deployment-release"><div><b>发现版本 v{release.version}</b><small>{release.published_at||''} · {release.channel||channel}{release.mandatory?' · 必须更新':''}</small><p>{release.notes||'暂无更新说明'}</p>{release.sha256&&<code>SHA-256: {release.sha256}</code>}</div>{release.download_url&&<a href={release.download_url} target="_blank" rel="noreferrer"><ExternalLink size={12}/> 查看发布包</a>}<button className="primary-button" onClick={prepareUpdate} disabled={updateBusy}><Download size={12}/> 准备更新</button></div>}</section>
  <section className="panel deployment-safety"><b><ShieldCheck size={14}/> 更新前安全确认</b><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/> 我已备份重要项目、剧本、素材和配置，并同意执行环境检查或准备更新。</label><small>更新代理必须验证发布签名和哈希、检查磁盘空间、创建回滚点，并在更新失败时恢复旧版本。不要将 API Key 写入安装包或更新日志。</small></section>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/>{message}</div>}
  <div className="deployment-footnote"><Database size={13}/> 当前版本交付前端控制中心与 API 契约；Windows 系统检测、依赖安装、下载校验、升级替换和回滚需要本地桌面代理及签名发布服务器实现。</div>
 </div>
}
