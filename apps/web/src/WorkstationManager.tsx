import {useEffect,useState} from 'react'
import {api} from './api'
import {Activity,CheckCircle2,AlertTriangle,RefreshCw,Copy,HardDrive,Cpu,Monitor,Code2,Film,Workflow,Terminal,FolderOpen,ShieldCheck} from 'lucide-react'
import {ComfyServiceCard,useComfyService} from './comfyService'

type Check={available:boolean;path?:string|null;version?:string|null;error?:string}
type Diagnostics={platform:string;python:Check;python_launcher:Check;node:Check;npm:Check;ffmpeg:Check;dotnet:Check;gpu:{available:boolean;gpus:Array<{name:string;memory_total_mb:number;memory_free_mb:number;utilization_percent:number;temperature_c:number}>;error?:string};comfyui:{available:boolean;url:string;status_code?:number;error?:string};worker_script:Check;data_directory:string;disk:{total_bytes?:number;free_bytes?:number;used_bytes?:number};config:{comfyui_url:string;comfyui_python:string;comfyui_main:string}}
function fmt(n?:number){return n===undefined?'—':`${(n/1024/1024/1024).toFixed(1)} GB`}
function CheckRow({name,item}:{name:string;item:Check}){return <div className="env-check-row"><span>{name}</span><span className={item.available?'env-ok':'env-missing'}>{item.available?<CheckCircle2 size={14}/>:<AlertTriangle size={14}/>} {item.available?(item.version||'已检测'): '未检测到'}</span><small>{item.path||item.error||''}</small></div>}
export default function WorkstationManager(){
 const [data,setData]=useState<Diagnostics|null>(null)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [url,setUrl]=useState('http://127.0.0.1:8188')
 const comfy=useComfyService()
 async function load(){setBusy(true);try{const r=await api<Diagnostics>('/api/v1/workstation/diagnostics');setData(r);setUrl(r.config.comfyui_url);setMessage('环境诊断已更新。')}catch(e){setMessage(e instanceof Error?e.message:'环境诊断失败')}finally{setBusy(false)}}
 useEffect(()=>{void load()},[])
 async function save(){setBusy(true);try{await api('/api/v1/workstation/config',{method:'PUT',body:JSON.stringify({comfyui_url:url})});setMessage('ComfyUI 本机地址已保存。');await load()}catch(e){setMessage(e instanceof Error?e.message:'配置保存失败')}finally{setBusy(false)}}
 const copy=async(text:string)=>{try{await navigator.clipboard.writeText(text);setMessage('命令已复制。')}catch{setMessage('无法访问剪贴板，请手动复制命令。')}}
 const passed=data?[data.python.available||data.python_launcher.available,data.node.available,data.ffmpeg.available,data.gpu.available,data.comfyui.available].filter(Boolean).length:0
 return <div className="page">
  <div className="page-title"><div><div className="eyebrow">PERSONAL WINDOWS WORKSTATION</div><h1>Windows 启动与环境管理</h1><p>检查运行依赖、GPU、ComfyUI、本地数据目录，并查看一键启动脚本使用方式。</p></div><button className="outline-button" onClick={()=>void load()} disabled={busy}><RefreshCw size={14}/>重新检测</button></div>
  {data&&<div className="stats-row"><div className="stat-card"><span>关键环境检查</span><b>{passed}/5</b><small>Python、Node、FFmpeg、GPU、ComfyUI</small></div><div className="stat-card"><span>GPU 显存</span><b>{data.gpu.gpus[0]?fmt(data.gpu.gpus[0].memory_total_mb*1024*1024):'未检测'}</b><small>{data.gpu.gpus[0]?.name||data.gpu.error||'未发现 NVIDIA GPU'}</small></div><div className="stat-card"><span>数据盘剩余</span><b>{fmt(data.disk.free_bytes)}</b><small>80era 数据目录所在磁盘</small></div></div>}
  <div className="panel settings-panel"><div className="panel-heading"><div><h3><Monitor size={17}/>运行环境</h3><p>数据来自当前运行 80era API 的 Windows/主机环境；若 API 部署在其他机器，显示的是后端主机环境。</p></div><span className="soft-icon"><Activity size={18}/></span></div>
   {data?<div className="env-check-grid"><CheckRow name="Python" item={data.python.available?data.python:data.python_launcher}/><CheckRow name="Node.js" item={data.node}/><CheckRow name="npm" item={data.npm}/><CheckRow name="FFmpeg" item={data.ffmpeg}/><CheckRow name=".NET SDK" item={data.dotnet}/><CheckRow name="Worker 启动脚本" item={data.worker_script}/><div className="env-check-row"><span>NVIDIA GPU</span><span className={data.gpu.available?'env-ok':'env-missing'}>{data.gpu.available?<CheckCircle2 size={14}/>:<AlertTriangle size={14}/>} {data.gpu.available?`${data.gpu.gpus.length} 张 GPU`:'未检测到'}</span><small>{data.gpu.gpus.map(g=>`${g.name} · ${g.memory_free_mb} MB 可用显存`).join('；')||data.gpu.error}</small></div><div className="env-check-row"><span>ComfyUI 服务</span><span className={data.comfyui.available?'env-ok':'env-missing'}>{data.comfyui.available?<CheckCircle2 size={14}/>:<AlertTriangle size={14}/>} {data.comfyui.available?'在线':'离线'}</span><small>{data.comfyui.url}</small></div></div>:<p>正在读取环境信息…</p>}
  </div>
  <div className="panel settings-panel"><div className="panel-heading"><div><h3><Workflow size={17}/>ComfyUI 本机连接</h3><p>仅允许本机回环地址，避免误配置为外部服务。</p></div></div><label>ComfyUI 地址<input value={url} onChange={e=>setUrl(e.target.value)} placeholder="http://127.0.0.1:8188"/></label><button className="primary-button" disabled={busy} onClick={()=>void save()}>保存地址并重新检测</button></div>
  <ComfyServiceCard service={comfy}/>
  <div className="panel settings-panel"><div className="panel-heading"><div><h3><Terminal size={17}/>Windows 一键启动</h3><p>在项目根目录用 PowerShell 跑启动脚本，它会起本地 API 和 Worker。ComfyUI 由上面的开关决定是否自动拉起。</p></div></div><div className="env-command"><code>powershell -ExecutionPolicy Bypass -File .\scripts\start-80era.ps1 -WithWorker -WithDesktop</code><button onClick={()=>void copy('powershell -ExecutionPolicy Bypass -File .\\scripts\\start-80era.ps1 -WithWorker -WithDesktop')}><Copy size={13}/>复制</button></div><div className="env-command"><code>powershell -ExecutionPolicy Bypass -File .\scripts\stop-80era.ps1</code><button onClick={()=>void copy('powershell -ExecutionPolicy Bypass -File .\\scripts\\stop-80era.ps1')}><Copy size={13}/>复制</button></div><div className="setting-info"><ShieldCheck size={17}/><span>启动脚本只管理自己记录的 PID，不会扫描并结束所有 Python 或 ComfyUI 进程。日常用桌面快捷方式即可，不需要跑这里。</span></div></div>
  {message&&<div className="analysis-message success">{message}</div>}
  <div className="privacy-note"><HardDrive size={17}/><div><b>数据目录</b><span>{data?.data_directory||'等待检测'}。建议将项目素材与模型权重放在独立磁盘；当前诊断不会移动任何文件。</span></div></div>
 </div>
}
