import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, API_BASE, type Project } from './api'
import { setCurrentProject } from './currentProject'

type Check={blocking:string[];warnings:string[];can_complete:boolean;release:{id:string;version:string;download_url:string}|null}
export default function ProjectLifecyclePanel({project,mode,onClose,onChanged}:{project:Project;mode:'complete'|'next';onClose:()=>void;onChanged:()=>void}) {
  const navigate=useNavigate()
  const [step,setStep]=useState(mode),[check,setCheck]=useState<Check|null>(null)
  const [backup,setBackup]=useState(false),[reviewed,setReviewed]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [name,setName]=useState(''),[kind,setKind]=useState(project.type||'短剧'),[description,setDescription]=useState('')
  const base=`/api/v1/projects/${encodeURIComponent(project.id)}/lifecycle`
  async function refresh(){setCheck(null);setBackup(false);setReviewed(false);setError('');try{setCheck(await api<Check>(base+'/check'))}catch(e){setError((e as Error).message)}}
  useEffect(()=>{if(step==='complete')void refresh()},[step,project.id])
  async function complete(){
    if(!check?.release||!backup||busy)return
    setBusy(true);setError('')
    try{const r=await api<{message:string}>(base+'/complete',{method:'POST',body:JSON.stringify({release_id:check.release.id,confirmed:true,backup_acknowledged:backup,warnings_acknowledged:reviewed})});setNotice(r.message);setStep('next');onChanged()}
    catch(e){setError((e as Error).message);setBackup(false)}finally{setBusy(false)}
  }
  async function next(){
    if(!name.trim()||busy)return
    setBusy(true);setError('')
    try{const r=await api<{project:Project}>(base+'/next',{method:'POST',body:JSON.stringify({name:name.trim(),type:kind,description})});setCurrentProject(r.project);window.dispatchEvent(new Event('80era:projectsChanged'));onChanged();onClose();navigate(`/projects/${r.project.id}`)}
    catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  return <div className="modal-backdrop"><section className="modal lifecycle-modal" role="dialog" aria-modal="true" aria-label={step==='complete'?'完成并归档':'新建下一部作品'}>
    <div className="modal-head"><div><h3>{step==='complete'?'完成并归档':'新建下一部作品'}</h3><p>原作品：{project.name}。原有内容与已发布版本保留。</p></div><button className="outline-button" disabled={busy} onClick={onClose}>关闭</button></div>
    {notice&&<p role="status">{notice}</p>}{error&&<p role="alert" className="analysis-message warn">{error}</p>}
    {step==='complete'?<>
      {!check&&!error&&<p role="status">正在检查分集、分镜与最终版本…</p>}
      {check&&<><p>归档保留工作区和版本包；不代表平台已经发布成片。</p>
        {check.blocking.length>0&&<><b>请先完成以下事项</b><ul>{check.blocking.map(x=><li key={x}>{x}</li>)}</ul><Link to="/project-files" onClick={()=>{setCurrentProject(project);onClose()}}>打开分集文件与版本</Link></>}
        {check.warnings.length>0&&<><b>需要人工复核</b><ul>{check.warnings.map(x=><li key={x}>{x}</li>)}</ul><label><input type="checkbox" checked={reviewed} onChange={e=>setReviewed(e.target.checked)}/> 我已核对上述待复核项</label></>}
        {check.release&&<p><a className="outline-button" href={API_BASE+check.release.download_url} download>下载最终版本 {check.release.version}</a></p>}
        <label><input type="checkbox" checked={backup} onChange={e=>setBackup(e.target.checked)}/> 我已下载最终版本并妥善备份</label>
        <p className="muted-label">下载由浏览器完成，请核实文件已保存后勾选。</p></>}
      <div className="modal-actions"><button className="outline-button" disabled={busy} onClick={()=>void refresh()}>重新检查</button><button className="primary-button" disabled={busy||!check?.can_complete||!backup||!!check?.warnings.length&&!reviewed} onClick={()=>void complete()}>{busy?'正在归档…':'确认完成并归档'}</button></div>
    </>:<><p>新作品独立保存，不复制原作品的剧情、草稿、分镜或资产引用。</p><label>新作品名称<input className="form-input" value={name} onChange={e=>setName(e.target.value)} maxLength={160}/></label><label>类型<select className="form-input" value={kind} onChange={e=>setKind(e.target.value)}><option>短剧</option><option>漫剧</option><option>视频</option></select></label><label>简介<textarea className="form-input" value={description} onChange={e=>setDescription(e.target.value)} maxLength={2000}/></label><div className="modal-actions"><button className="primary-button" disabled={busy||!name.trim()} onClick={()=>void next()}>{busy?'创建中…':'创建并进入新作品'}</button></div></>}
  </section></div>
}
