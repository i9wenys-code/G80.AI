import {useEffect,useState} from 'react'
import {api} from './api'
import {Cpu,Cloud,HardDrive,RefreshCw,Plug,ShieldCheck,Eye,EyeOff,CheckCircle2,AlertTriangle,Server,Zap,Settings2,Trash2,KeyRound} from 'lucide-react'

type Provider={id:string;name:string;execution_mode:string;enabled:boolean;health_status:string;base_url?:string;default_model?:string;credential_configured?:boolean}
type RuntimeMode='local'|'cloud'|'hybrid'
const providerOptions=[{id:'openai',name:'OpenAI',hint:'官方 API · GPT 文本 / 图像等可用能力'},{id:'minimax',name:'MiniMax',hint:'MiniMax API · 以账号实际开放的 API 为准'},{id:'custom',name:'自定义兼容接口',hint:'OpenAI-compatible /v1/models 接口'}]
export default function RuntimeCenter(){
 const [providers,setProviders]=useState<Provider[]>([])
 const [provider,setProvider]=useState('openai')
 const [baseUrl,setBaseUrl]=useState('https://api.openai.com/v1')
 const [defaultModel,setDefaultModel]=useState('')
 const [apiKey,setApiKey]=useState('')
 const [showKey,setShowKey]=useState(false)
 const [mode,setMode]=useState<RuntimeMode>('local')
 const [gpu,setGpu]=useState<any>(null)
 const [comfy,setComfy]=useState<any>(null)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [error,setError]=useState('')
 const [test,setTest]=useState<any>(null)
 async function load(){
  setBusy(true);setError('')
  try{
   const [pr,rt,diag]=await Promise.all([
    api<{items:Provider[]}>('/api/v1/providers/status'),
    api<{mode:RuntimeMode}>('/api/v1/settings/runtime'),
    api<any>('/api/v1/workstation/diagnostics')
   ])
   setProviders(pr.items||[]);setMode(rt.mode||'local');setGpu(diag.gpu);setComfy(diag.comfyui)
   const selected=(pr.items||[]).find(x=>x.id===provider)
   if(selected){setBaseUrl(selected.base_url||'');setDefaultModel(selected.default_model||'')}
  }catch(e){setError(e instanceof Error?e.message:'读取模型运行中心失败')}
  finally{setBusy(false)}
 }
 useEffect(()=>{void load()},[])
 function selectProvider(id:string){
  setProvider(id);setTest(null);setApiKey('')
  const p=providers.find(x=>x.id===id)
  setBaseUrl(p?.base_url||(id==='openai'?'https://api.openai.com/v1':id==='minimax'?'https://api.minimax.io/v1':''))
  setDefaultModel(p?.default_model||'')
 }
 async function save(){
  setBusy(true);setMessage('');setError('')
  try{
   const r=await api<any>(`/api/v1/providers/${provider}/credentials`,{method:'PUT',body:JSON.stringify({base_url:baseUrl,default_model:defaultModel,api_key:apiKey||null})})
   setMessage(r.message||'Provider 配置已保存。');setApiKey('');await load()
  }catch(e){setError(e instanceof Error?e.message:'Provider 保存失败')}
  finally{setBusy(false)}
 }
 async function probe(){
  setBusy(true);setTest(null);setError('')
  try{const r=await api<any>(`/api/v1/providers/${provider}/test`,{method:'POST',body:JSON.stringify({})});setTest(r);await load()}
  catch(e){setError(e instanceof Error?e.message:'连接测试失败')}
  finally{setBusy(false)}

 }
 async function remove(){
  if(!window.confirm('确定从 Windows 凭据管理器删除该 Provider 的 API Key？'))return
  setBusy(true);setError('')
  try{const r=await api<any>(`/api/v1/providers/${provider}/credentials`,{method:'DELETE'});setMessage(r.message);setApiKey('');setTest(null);await load()}
  catch(e){setError(e instanceof Error?e.message:'删除凭据失败')}
  finally{setBusy(false)}
 }
 async function saveMode(next:RuntimeMode){
  setMode(next);setBusy(true);setError('')
  try{await api('/api/v1/settings/runtime',{method:'PUT',body:JSON.stringify({mode:next})});setMessage('默认运行策略已保存。')}
  catch(e){setError(e instanceof Error?e.message:'运行策略保存失败')}
  finally{setBusy(false)}
 }
 const current=providers.find(x=>x.id===provider)
 const isLoopbackBase=/^http:\/\/(127\.0\.0\.1|localhost|\[::1\])/.test(baseUrl.trim())
 const canProbe=Boolean(current?.credential_configured)||isLoopbackBase
 return <div className="page runtime-center">
  <div className="page-title"><div><div className="eyebrow">UNIFIED MODEL GATEWAY · PERSONAL</div><h1>本地与云端模型统一接入中心</h1><p>统一管理本地 ComfyUI 与云端 Provider。API Key 保存在 Windows 凭据管理器，不返回前端。</p></div><button className="outline-button" onClick={()=>void load()} disabled={busy}><RefreshCw size={13}/>刷新状态</button></div>
  <div className="runtime-mode panel"><div><b><Settings2 size={15}/>默认执行策略</b><small>只设置新任务的默认策略；任务是否支持云端仍取决于适配器是否完成。</small></div><div className="runtime-mode-options">{[['local','本地优先',HardDrive],['cloud','云端优先',Cloud],['hybrid','混合调度',Zap]].map(([v,l,I]:any)=><button key={v} className={mode===v?'active':''} onClick={()=>void saveMode(v)} disabled={busy}><I size={14}/>{l}</button>)}</div></div>
  <div className="runtime-columns">
   <section className="runtime-left">
    <div className="panel runtime-card"><div className="runtime-heading"><div><HardDrive size={17}/><b>本地推理环境</b></div><span className="runtime-pill">Windows / Local</span></div>
     <div className="runtime-gpu"><div className="runtime-gpu-icon"><Cpu size={22}/></div><div><b>{gpu?.gpus?.[0]?.name||'GPU 尚未检测到'}</b><small>{gpu?.gpus?.[0]?`${(gpu.gpus[0].memory_total_mb/1024).toFixed(1)} GB 总显存 · ${(gpu.gpus[0].memory_free_mb/1024).toFixed(1)} GB 可用`:(gpu?.error||'请安装 NVIDIA 驱动及 nvidia-smi')}</small></div></div>
     <div className="runtime-service-row"><span>ComfyUI</span><b className={comfy?.available?'online':''}>{comfy?.available?'在线':'离线 / 未检测'}</b></div>
     <div className="runtime-service-row"><span>ComfyUI 地址</span><b>{comfy?.url||'http://127.0.0.1:8188'}</b></div>
     <div className="runtime-advice"><b>本地模型策略</b><p>Wan 2.2 14B Q4、LTX 等视频模型须按实际量化、工作流和显存占用逐项测试。模型登记不等于本地可运行。</p></div>
    </div>
    <div className="panel runtime-card"><div className="runtime-heading"><div><ShieldCheck size={17}/><b>安全与执行规则</b></div></div>
     <ul className="runtime-security-list"><li>密钥使用 Windows Credential Manager（keyring）保存。</li><li>数据库只保存 Provider 地址和默认模型，不保存 API Key 明文。</li><li>连接测试只请求服务商模型列表，不发起图片、视频或文本生成任务。</li><li>云端生成任务仍需独立的费用与素材传输确认。</li></ul>
    </div>
   </section>
   <section className="runtime-right">
    <div className="panel runtime-card"><div className="runtime-heading"><div><Cloud size={17}/><b>云端 Provider</b></div><span className="runtime-pill">API 配置</span></div>
     <div className="runtime-provider-list">{providerOptions.map(p=><button key={p.id} className={provider===p.id?'selected':''} onClick={()=>selectProvider(p.id)}><span><b>{p.name}</b><small>{p.hint}</small></span><em>{providers.find(x=>x.id===p.id)?.credential_configured?'已保存':'未配置'}</em></button>)}</div>
     <label className="video-field">API Base URL<input value={baseUrl} onChange={e=>setBaseUrl(e.target.value)} placeholder="https://api.example.com/v1"/></label>
     <label className="video-field">默认模型 ID<input value={defaultModel} onChange={e=>setDefaultModel(e.target.value)} placeholder="例如服务商控制台提供的模型 ID"/></label>
     <div className="runtime-loopback-hint">本机模型服务（如 Ollama <code>http://127.0.0.1:11434/v1</code>）无需填写 API Key；保存后即可在「故事分析」里直接使用，正文不出本机。</div>
     <label className="video-field">API Key<div className="runtime-key"><input type={showKey?'text':'password'} value={apiKey} onChange={e=>setApiKey(e.target.value)} placeholder={current?.credential_configured?'已保存；留空则保留现有密钥':'输入 API Key'}/><button onClick={()=>setShowKey(v=>!v)}>{showKey?<EyeOff size={14}/>:<Eye size={14}/>}</button></div></label>
     <div className="runtime-action-row"><button className="primary-button" onClick={()=>void save()} disabled={busy}><KeyRound size={13}/>安全保存</button><button className="outline-button" onClick={()=>void probe()} disabled={busy||!canProbe} title={isLoopbackBase&&!current?.credential_configured?'本机服务无需 API Key':''}><Plug size={13}/>真实连接测试</button><button className="outline-button danger" onClick={()=>void remove()} disabled={busy||!current?.credential_configured}><Trash2 size={13}/>删除密钥</button></div>
     {current&&<div className="runtime-service-row"><span>连接状态</span><b className={current.health_status==='connected'?'online':''}>{current.credential_configured?'已配置凭据':'未配置凭据'} · {current.health_status}</b></div>}
     {test&&<div className={`runtime-test-result ${test.reachable?'ok':'bad'}`}>{test.reachable?<CheckCircle2 size={14}/>:<AlertTriangle size={14}/>}<span>{test.message} {test.latency_ms!=null?`耗时 ${test.latency_ms} ms`:''}{test.models?.length?` · 检测到 ${test.models_count} 个模型`:''}</span></div>}
     {test?.models?.length>0&&<div className="provider-model-list"><b>服务端返回的模型（最多显示 80 个）</b>{test.models.slice(0,30).map((m:string)=><span key={m}>{m}</span>)}</div>}
    </div>
   </section>
  </div>
  {message&&<div className="analysis-message success"><CheckCircle2 size={14}/>{message}</div>}
  {error&&<div className="analysis-message warn"><AlertTriangle size={14}/>{error}</div>}
  <div className="runtime-footnote"><Server size={14}/>本阶段完成 Provider 凭据与连通性管理；图片/视频等云端生成适配器将按模型类型逐步实现，未实现的模型不会被标记为可生成。</div>
 </div>
}
