import {useEffect,useState} from 'react'
import {api,API_BASE} from './api'
type Ref={id:string;episode_no:number;shot_id:string;media_id:string;kind:string;included:boolean;filename:string;size_bytes:number}
const kindNames:Record<string,string>={keyframe:'关键帧',video:'镜头视频',voice:'声音',final:'本集成片'}
export default function ProjectMediaPanel({projectId,episodes}:{projectId:string;episodes:{episode_no:number;title:string}[]}){
 const [items,setItems]=useState<Ref[]>([]),[episode,setEpisode]=useState(episodes[0]?.episode_no||1),[shot,setShot]=useState(''),[mid,setMid]=useState(''),[kind,setKind]=useState('keyframe'),[busy,setBusy]=useState(false),[message,setMessage]=useState('')
 const base=`/api/v1/projects/${projectId}/media`
 async function load(){const r=await api<{items:Ref[]}>(base);setItems(r.items||[])}
 useEffect(()=>{void load().catch(e=>setMessage((e as Error).message))},[projectId])
 useEffect(()=>{if(!episodes.some(e=>e.episode_no===episode))setEpisode(episodes[0]?.episode_no||1)},[episodes])
 async function act(fn:()=>Promise<void>){setBusy(true);try{await fn()}catch(e){setMessage((e as Error).message)}finally{setBusy(false)}}
 async function save(body:unknown){const r=await api<{items:Ref[]}>(base,{method:'POST',body:JSON.stringify(body)});setItems(r.items||[])}
 async function upload(file:File){await act(async()=>{const data=new FormData();data.append('file',file);data.append('purpose','project-production');const r=await api<{media_id:string;mime_type:string}>('/api/v1/media/upload',{method:'POST',body:data});setMid(r.media_id);setKind(r.mime_type.startsWith('audio/')?'voice':r.mime_type.startsWith('video/')?(kind==='final'?'final':'video'):'keyframe');setMessage('文件已保存在本机。核对分集和用途后点「关联到本集」，不会自动发布。')})}
 const missing=items.filter(r=>!r.included).length
 // 没有素材时直接把表单摊开（不然人不知道从哪开始）；有素材时收进折叠，页面清爽。
  const form=<div>
    <div className="pf-form-grid">
      <label>分集<select aria-label="素材所属分集" value={episode} onChange={e=>setEpisode(Number(e.target.value))}>{episodes.map(e=><option key={e.episode_no} value={e.episode_no}>第{e.episode_no}集 · {e.title}</option>)}</select></label>
      <label>用途<select value={kind} onChange={e=>setKind(e.target.value)}><option value="keyframe">关键帧／制作图片</option><option value="video">镜头视频</option><option value="voice">声音素材</option><option value="final">本集成片（仍需验收）</option></select></label>
      <label>镜头编号<input aria-label="镜头编号" placeholder="可留空" value={shot} onChange={e=>setShot(e.target.value)}/></label>
      <label>素材ID<input aria-label="项目素材ID" placeholder="导入文件后自动填入" value={mid} onChange={e=>setMid(e.target.value)}/></label>
    </div>
    <div className="pf-row">
      <label className="pf-file-label">导入本机文件<input type="file" accept="image/*,video/*,audio/*" disabled={busy||!episodes.length} onChange={e=>{const f=e.target.files?.[0];if(f)void upload(f);e.target.value=''}}/></label>
      <button className="primary-button" disabled={busy||!mid||!episodes.length} onClick={()=>void act(async()=>{await save({episode_no:episode,shot_id:shot,media_id:mid,kind,included:true});setMid('');setMessage('素材已关联到本集；发布时可选择是否包含实际文件。')})}>关联到本集</button>
      <button className="outline-button" disabled={busy} onClick={()=>void act(load)}>刷新</button>
      <button className="outline-button" disabled={busy} onClick={()=>void act(async()=>{const r=await api<{items:unknown[];total_bytes:number;blocking:string[]}>(base+'/preview');setMessage(`归集预览：${r.items.length}个独立文件，约${(r.total_bytes/1024/1024).toFixed(1)}MB。${r.blocking.join('；')||'未发现缺失文件。包含素材不等于验收通过。'}`)})}>检查归集文件</button>
    </div>
  </div>
 return <section className="panel pf-section">
  <div className="pf-head"><h3>本集制作素材与成片</h3><span className="pf-chip">{items.length} 条</span></div>
  <p className="pf-lead">明确关联后才会归集进项目；取消「纳入交付」只影响后续版本包，不删源文件。</p>
  {!episodes.length?<p>还没有分集。先在第 1 步导入分集，素材才能挂到某一集上。</p>
   :items.length?<details className="pf-source"><summary>关联新的素材 / 成片</summary>{form}</details>:form}
  {items.length>0&&<div className="catalog-table"><table><thead><tr><th>纳入交付</th><th>分集／用途</th><th>实际文件</th></tr></thead><tbody>{items.map(r=><tr key={r.id}><td><input aria-label={'纳入交付 '+r.media_id+' '+r.shot_id} type="checkbox" checked={!!r.included} disabled={busy} onChange={e=>{const included=e.target.checked;void act(async()=>{await save({...r,included});setMessage('交付选择已保存，源文件未删除。')})}}/></td><td>第{r.episode_no}集 · {kindNames[r.kind]??r.kind}<br/>{r.shot_id||'未分配镜头'}</td><td><a href={API_BASE+'/api/v1/media/'+r.media_id+'/file'} target="_blank" rel="noreferrer">{r.filename}</a><br/><small>{r.media_id} · {(r.size_bytes/1024/1024).toFixed(1)}MB</small></td></tr>)}</tbody></table></div>}
  {missing>0&&<p className="pf-inline-note">{missing} 条未纳入交付，发布时不会打进版本包。</p>}
  {message&&<p role="status" className="pf-inline-note">{message}</p>}
 </section>
}
