import { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import { Archive, FolderKanban, Image, Video, AudioLines, FileText, Plus, Upload, RefreshCw, Save, RotateCcw, Trash2, Search, Clock3, ShieldCheck, AlertTriangle, LoaderCircle, GitBranch } from 'lucide-react'

type Item={id:string;project_id:string;project_name:string;episode:string;kind:string;name:string;media_id:string;media_url?:string;description:string;version:number;updated_at?:string}
type Version={id:string;asset_id:string;version:number;name:string;media_id:string;description:string;created_at?:string;change_note?:string}
const kinds=[['all','全部素材'],['image','图片'],['video','视频'],['audio','音频'],['document','文档']] as const
export default function AssetVaultStudio(){
 const [items,setItems]=useState<Item[]>([])
 const [versions,setVersions]=useState<Version[]>([])
 const [selected,setSelected]=useState('')
 const [query,setQuery]=useState('')
 const [kind,setKind]=useState('all')
 const [project,setProject]=useState('')
 const [busy,setBusy]=useState(false)
 const [uploading,setUploading]=useState(false)
 const [message,setMessage]=useState('')
 const [changeNote,setChangeNote]=useState('更新素材')
 const current=items.find(x=>x.id===selected)||null
 const filtered=useMemo(()=>items.filter(x=>(kind==='all'||x.kind===kind)&&(!project||x.project_id===project)&&(`${x.name} ${x.project_name} ${x.episode} ${x.description}`.toLowerCase().includes(query.toLowerCase()))),[items,kind,project,query])
 const projects=useMemo(()=>Array.from(new Map(items.map(x=>[x.project_id,{id:x.project_id,name:x.project_name}])).values()).filter(x=>x.id),[items])
 useEffect(()=>{load()},[])
 async function load(){
  setBusy(true)
  try{const r=await api<any>('/api/v1/asset-vault/items?limit=500');const data=Array.isArray(r)?r:(r.items||[]);setItems(data);if(!selected&&data[0])setSelected(data[0].id);setMessage(`已读取 ${data.length} 项素材记录。`)}
  catch(e){setMessage(e instanceof Error?e.message:'资产库接口暂不可用。请部署资产库 API 后刷新。')}
  finally{setBusy(false)}
 }
 async function loadVersions(id:string){
  setSelected(id);setVersions([])
  try{const r=await api<any>(`/api/v1/asset-vault/items/${encodeURIComponent(id)}/versions`);setVersions(Array.isArray(r)?r:(r.items||[]))}
  catch(e){setMessage(e instanceof Error?e.message:'版本历史接口暂不可用。')}
 }
 async function upload(file?:File){
  if(!file)return
  setUploading(true);setMessage('')
  try{
   const fd=new FormData();fd.append('file',file);fd.append('purpose','asset_vault')
   const media=await api<any>('/api/v1/media/upload',{method:'POST',body:fd})
   const kind=file.type.startsWith('image/')?'image':file.type.startsWith('video/')?'video':file.type.startsWith('audio/')?'audio':'document'
   const created=await api<any>('/api/v1/asset-vault/items',{method:'POST',body:JSON.stringify({name:file.name,kind,media_id:media.media_id||media.id,media_url:media.url||media.preview_url,project_id:project||null,episode:'未分集',description:'',change_note:'首次导入'})})
   const item=created.item||created
   setItems(p=>[item,...p]);setSelected(item.id);setMessage('素材上传并登记成功。')
  }catch(e){setMessage(e instanceof Error?e.message:'素材上传失败；请检查媒体上传及资产登记接口。')}
  finally{setUploading(false)}
 }
 async function saveVersion(){
  if(!current)return
  setBusy(true)
  try{const r=await api<any>(`/api/v1/asset-vault/items/${encodeURIComponent(current.id)}/versions`,{method:'POST',body:JSON.stringify({name:current.name,description:current.description,media_id:current.media_id,change_note:changeNote})});setMessage(`已创建版本 v${r.version?.version||r.version||current.version+1}。`);await loadVersions(current.id);await load()}
  catch(e){setMessage(e instanceof Error?e.message:'版本保存接口暂不可用。')}
  finally{setBusy(false)}
 }
 async function restore(v:Version){
  if(!current)return
  setBusy(true)
  try{await api(`/api/v1/asset-vault/items/${encodeURIComponent(current.id)}/restore`,{method:'POST',body:JSON.stringify({version_id:v.id})});setMessage(`已提交恢复到版本 v${v.version}。`);await load();await loadVersions(current.id)}
  catch(e){setMessage(e instanceof Error?e.message:'版本恢复接口暂不可用。')}
  finally{setBusy(false)}
 }
 async function patchCurrent(p:Partial<Item>){
  if(!current)return
  const next={...current,...p};setItems(xs=>xs.map(x=>x.id===current.id?next:x))
 }
 async function saveMetadata(){
  if(!current)return
  setBusy(true)
  try{await api(`/api/v1/asset-vault/items/${encodeURIComponent(current.id)}`,{method:'PATCH',body:JSON.stringify({name:current.name,description:current.description,project_id:current.project_id,project_name:current.project_name,episode:current.episode})});setMessage('素材信息已保存。')}
  catch(e){setMessage(e instanceof Error?e.message:'素材信息保存接口暂不可用。')}
  finally{setBusy(false)}
 }
 async function remove(){
  if(!current)return
  setBusy(true)
  try{await api(`/api/v1/asset-vault/items/${encodeURIComponent(current.id)}`,{method:'DELETE'});setItems(xs=>xs.filter(x=>x.id!==current.id));setSelected('');setVersions([]);setMessage('素材记录已删除。')}
  catch(e){setMessage(e instanceof Error?e.message:'删除接口暂不可用。')}
  finally{setBusy(false)}
 }
 const icon=(k:string)=>k==='image'?<Image size={16}/>:k==='video'?<Video size={16}/>:k==='audio'?<AudioLines size={16}/>:<FileText size={16}/>
 return <div className="page asset-vault">
  <div className="page-title"><div><div className="eyebrow">PROJECT ASSET LIBRARY · VERSION CONTROL</div><h1>项目资产与版本管理中心</h1><p>将图片、视频、音频和文档关联到项目与集数，保留素材版本和修改记录。</p></div><button className="outline-button" onClick={load} disabled={busy}><RefreshCw size={13}/> 刷新资产</button></div>
  <div className="asset-vault-toolbar panel"><div className="asset-vault-search"><Search size={14}/><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索素材名称、项目、集数"/></div><select value={project} onChange={e=>setProject(e.target.value)}><option value="">全部项目</option>{projects.map(x=><option key={x.id} value={x.id}>{x.name}</option>)}</select><label className="outline-button"><Upload size={13}/>{uploading?'上传中':'导入素材'}<input type="file" onChange={e=>upload(e.target.files?.[0])}/></label></div>
  <div className="asset-vault-tabs">{kinds.map(([id,label])=><button key={id} className={kind===id?'active':''} onClick={()=>setKind(id)}>{label}</button>)}</div>
  <div className="asset-vault-layout">
   <section className="panel asset-vault-list"><div className="editor-panel-heading"><div><b><Archive size={14}/> 素材库</b><small>{filtered.length} 项素材</small></div></div><div className="asset-vault-items">{filtered.map(x=><button key={x.id} className={selected===x.id?'active':''} onClick={()=>loadVersions(x.id)}><span className="asset-vault-icon">{icon(x.kind)}</span><span><b>{x.name}</b><small>{x.project_name||'未关联项目'} · {x.episode||'未分集'}</small></span><em>v{x.version||1}</em></button>)}{!filtered.length&&<div className="quality-empty-small">{busy?'正在读取…':'没有匹配素材。请导入素材或检查后端资产库。'}</div>}</div></section>
   <section className="panel asset-vault-detail">{current?<><div className="editor-panel-heading"><div><b><FolderKanban size={14}/> 素材详情</b><small>资产 ID：{current.id}</small></div><button className="icon-button" onClick={remove} disabled={busy}><Trash2 size={13}/></button></div>{current.media_url&&(current.kind==='image'?<img className="asset-vault-preview" src={current.media_url} alt={current.name}/>:current.kind==='video'?<video className="asset-vault-preview" src={current.media_url} controls/>:null)}<label className="video-field">素材名称<input value={current.name} onChange={e=>patchCurrent({name:e.target.value})}/></label><label className="video-field">项目名称<input value={current.project_name||''} onChange={e=>patchCurrent({project_name:e.target.value})}/></label><label className="video-field">项目 ID<input value={current.project_id||''} onChange={e=>patchCurrent({project_id:e.target.value})}/></label><label className="video-field">集数<input value={current.episode||''} onChange={e=>patchCurrent({episode:e.target.value})}/></label><label className="video-field">素材说明<textarea rows={3} value={current.description||''} onChange={e=>patchCurrent({description:e.target.value})}/></label><div className="asset-vault-version-actions"><button className="outline-button" onClick={saveMetadata} disabled={busy}><Save size={12}/> 保存信息</button><input value={changeNote} onChange={e=>setChangeNote(e.target.value)} placeholder="版本修改说明"/><button className="primary-button" onClick={saveVersion} disabled={busy}><GitBranch size={12}/> 保存新版本</button></div></>:<div className="quality-empty-small">选择素材以查看详情和版本。</div>}</section>
   <aside className="panel asset-vault-versions"><div className="editor-panel-heading"><div><b><Clock3 size={14}/> 版本历史</b><small>{versions.length} 个版本</small></div></div>{versions.map(v=><div className="asset-vault-version" key={v.id}><div><b>版本 v{v.version}</b><small>{v.change_note||'无修改说明'} · {v.created_at||''}</small></div><button className="outline-button" onClick={()=>restore(v)} disabled={busy}><RotateCcw size={11}/> 恢复</button></div>)}{current&&!versions.length&&<div className="quality-empty-small">选择素材后读取版本历史；新建版本后可在此恢复。</div>}</aside>
  </div>
  {message&&<div className="analysis-message warn"><AlertTriangle size={14}/>{message}</div>}
  <div className="asset-vault-footnote"><ShieldCheck size={14}/> 文件内容通过媒体库管理；版本记录保存 media_id 和元数据快照。删除资产记录不应直接物理删除被其他镜头引用的媒体文件。</div>
 </div>
}
