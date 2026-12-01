import {useEffect,useState} from 'react'
import {useNavigate} from 'react-router-dom'
import {api,ApiError,type Project} from './api'
import {setCurrentProject} from './currentProject'
import ProjectPurge from './ProjectPurge'
type Preview={project:Project;counts:{label:string;count:number}[];blocking:string[];basis:string;notice:string}
type BinItem=Project&{deleted_at:string;backup_name:string}
type PurgeBackup={id:string;bytes:number;project_ids:string[];completed:boolean}
/** 请求卡住时给个上限，别让对话框永远停在「正在读取…」。老 WebView2 没有 AbortSignal.timeout，退回不带超时。 */
const timeout=(ms:number):AbortSignal|undefined=>{
 const signal=AbortSignal as unknown as {timeout?:((ms:number)=>AbortSignal)}|undefined
 return signal&&typeof signal.timeout==='function'?signal.timeout(ms):undefined
}
export function ProjectTrashDialog({project,onClose,onMoved,onMissing}:{project:Project;onClose:()=>void;onMoved:()=>void;onMissing:()=>void}){
 const [preview,setPreview]=useState<Preview|null>(null),[typed,setTyped]=useState(''),[ack,setAck]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const base=`/api/v1/project-recycle/${encodeURIComponent(project.id)}`
 async function load(){setError('');setAck(false);setPreview(null);try{setPreview(await api<Preview>(base+'/preview'))}catch(e){if(e instanceof ApiError&&e.status===404){onMissing();return}setError((e as Error).message)}}
 useEffect(()=>{void load()},[project.id])
 async function move(){if(!preview||busy)return;setBusy(true);setError('');try{await api(base+'/trash',{method:'POST',body:JSON.stringify({confirmed:ack,typed_name:typed,basis:preview.basis})});onMoved()}catch(e){setError((e as Error).message);setAck(false)}finally{setBusy(false)}}
 return <div className="modal-backdrop"><section className="modal lifecycle-modal" role="dialog" aria-modal="true" aria-label="安全删除项目"><h3>移入项目回收站</h3><p>{preview?.project.name??project.name}</p>{preview?<><p>{preview.notice}</p><p>确认时会先建立本机数据库备份，再记录回收操作。共享资产与其他项目保留。</p><ul>{preview.counts.map(c=><li key={c.label}>{c.label}：{c.count}</li>)}</ul>{preview.blocking.map(x=><p role="alert" key={x}>{x}</p>)}<label className="script-field">输入完整项目名称<input aria-label="确认删除项目名称" value={typed} onChange={e=>setTyped(e.target.value)} disabled={busy}/></label><label><input aria-label="确认保留关联内容" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)} disabled={busy}/> 我已核对关联清单，按可恢复方式移入回收站</label></>:<p role="status">{error||'正在检查关联内容与活动任务…'}</p>}{error&&preview&&<p role="alert">{error}</p>}<div className="modal-actions"><button className="outline-button" disabled={busy} onClick={onClose}>取消</button><button className="outline-button" disabled={busy} onClick={()=>void load()}>重新预览</button><button className="primary-button" disabled={busy||!preview||!ack||typed!==preview.project.name||!!preview.blocking.length} onClick={()=>void move()}>{busy?'备份并移入中…':'确认移入回收站'}</button></div></section></div>
}

/** 回收站空了以后，这里是唯一的出口：把本机的清理备份列出来，并写清找回步骤。 */
function PurgeBackupList(){
 const [items,setItems]=useState<PurgeBackup[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false)
 async function load(){setBusy(true);try{const r=await api<{items:PurgeBackup[]}>('/api/v1/project-recycle/purge-backups',{signal:timeout(15000)});setItems(Array.isArray(r?.items)?r.items:[]);setError('')}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 useEffect(()=>{void load()},[])
 if(error)return <p><small>读不到清理备份列表（{error}）。不影响上面的步骤——`[r]` 用的是同一批文件，直接在项目目录里跑就行。</small></p>
 if(busy&&!items.length)return <p role="status">正在读取清理备份…</p>
 if(!items.length)return <p><small>本机也没有清理备份——说明这个工作台没做过「永久删除」，项目应该还在项目列表里。</small></p>
 return <><p><small>本机有 {items.length} 份清理备份（永久删除前自动生成）：</small></p><ul>{items.map(x=><li key={x.id}>{x.id.slice(0,18)}… · {Math.max(1,Math.ceil(x.bytes/1024))} KB · {x.project_ids.length} 个项目 · {x.completed?'清理已完成':'未完成'}</li>)}</ul><button className="outline-button" disabled={busy} onClick={()=>void load()}>刷新清理备份</button></>
}

export function ProjectRecycleBin({onClose,onChanged}:{onClose:()=>void;onChanged:()=>void}){
 const navigate=useNavigate()
 const [items,setItems]=useState<BinItem[]>([]),[error,setError]=useState(''),[loading,setLoading]=useState(true),[busy,setBusy]=useState('')
 const [purge,setPurge]=useState<{projectId?:string}|null>(null),[notice,setNotice]=useState('')
 // 点了「刷新回收站」要看得见动静：列表内容不变时，至少让时间戳变一下。
 const [checkedAt,setCheckedAt]=useState('')
 async function load(){
  setLoading(true)
  try{const r=await api<{items:BinItem[]}>('/api/v1/project-recycle',{signal:timeout(15000)});setItems(r.items);setError('')}
  catch(e){setError((e as Error).message)}
  finally{setLoading(false);setCheckedAt(new Date().toLocaleTimeString())}
 }
 useEffect(()=>{void load()},[])
 async function restore(p:Project,open:boolean){
  if(busy)return;setBusy(p.id);setError('')
  try{
   const r=await api<{project:Project}>(`/api/v1/project-recycle/${encodeURIComponent(p.id)}/restore`,{method:'POST',body:JSON.stringify({confirmed:true})})
   onChanged()
   if(open){setCurrentProject(r.project);onClose();navigate(`/projects/${p.id}`)}else await load()
  }catch(e){setError((e as Error).message)}finally{setBusy('')}
 }
 if(purge)return <ProjectPurge {...purge} onClose={()=>setPurge(null)} onCompleted={message=>{setNotice(message);setPurge(null);onChanged();void load()}}/>
 return <div className="modal-backdrop"><section className="modal lifecycle-modal" role="dialog" aria-modal="true" aria-label="项目回收站">
  <div className="modal-head"><h3>项目回收站</h3><button className="outline-button" onClick={onClose}>关闭</button></div>
  <p>恢复保留原状态及编号。永久清理需要再次预览、备份与确认；关联整集任务可在预览中的「整集任务清理」区域确认纳入。备份和通用媒体保留，不保证磁盘占用下降。</p>
  <p><small>永久清理前会自动生成整库快照（project_purge_backups）。列表空了就不显示「清空回收站」——没有可清的东西，留着灰按钮只会让人以为坏了。</small></p>
  {notice&&<p role="status">{notice}</p>}
  {error&&<p role="alert">{error}</p>}
  {loading?<p role="status">正在读取…</p>:!items.length
   ?<div className="pf-preview">
     <p role="status">回收站里现在没有项目。</p>
     <p><small>界面上的「永久删除」没有撤销，但删除前会自动留一份整库快照。找回来只有一条路：</small></p>
     <ol>
      <li>关掉工作台窗口（不是最小化，是任务栏里那个一起关）。</li>
      <li>双击项目目录里的 <b>80era-开始.cmd</b>，选 <b>[r] 从清理备份恢复</b>，确认。</li>
      <li>重新打开工作台 → 项目管理 → 项目回收站 →「恢复项目」。</li>
     </ol>
     <p><small>第 2 步会把数据库退回清理前那一刻（替换前先把现在的库另存一份）。</small></p>
     <PurgeBackupList/>
    </div>
   :items.map(p=><div className="pf-preview" key={p.id}><b>{p.name}</b><p>移入时间：{new Date(p.deleted_at).toLocaleString()}；本机备份：{p.backup_name}</p><div className="pf-row"><button className="outline-button" disabled={!!busy} onClick={()=>void restore(p,false)}>恢复项目</button><button className="primary-button" disabled={!!busy} onClick={()=>void restore(p,true)}>恢复并加载</button><button className="outline-button" disabled={!!busy} onClick={()=>setPurge({projectId:p.id})}>永久删除</button></div></div>)}
  <div className="pf-row">
   <button className="outline-button" disabled={!!busy||loading} onClick={()=>void load()}>{loading?'正在刷新…':'刷新回收站'}</button>
   {!!items.length&&<button className="outline-button" disabled={!!busy||loading} onClick={()=>setPurge({})}>清空回收站</button>}
   {!!checkedAt&&!loading&&<span className="muted-label">上次检查：{checkedAt}</span>}
  </div>
 </section></div>
}
