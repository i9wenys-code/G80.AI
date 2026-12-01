import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from './api'
import StageStrip from './StageStrip'
import { ShieldCheck, Copyright, FileCheck2, Upload, Plus, Trash2, Package, CheckCircle2, AlertTriangle, LoaderCircle, Download, Sparkles, ClipboardList, Link2 } from 'lucide-react'

type RecordItem={id:string;name:string;kind:string;source:string;license:string;owner:string;proof:string;aiGenerated:boolean;model:string}
type Checklist={id:string;label:string;detail:string;done:boolean}
const blank=():RecordItem=>({id:crypto.randomUUID(),name:'新素材',kind:'image',source:'',license:'待确认',owner:'',proof:'',aiGenerated:true,model:''})
const baseChecks:Checklist[]=[
{id:'rights',label:'素材版权与使用许可已核验',detail:'图片、视频、音乐、字体、音效均有来源和使用依据',done:false},
{id:'portrait',label:'人物肖像与声音授权已确认',detail:'涉及真人肖像、声音克隆或表演素材时，留存有效授权',done:false},
{id:'ai-label',label:'AI 生成内容标识已检查',detail:'按目标平台及适用规则添加必要标识和元数据',done:false},
{id:'privacy',label:'隐私与个人信息已检查',detail:'排除未授权个人信息、敏感资料及不必要的个人数据',done:false},
{id:'content',label:'内容安全与平台规则已审核',detail:'完成目标平台内容规范、广告及未成年人相关检查',done:false},
{id:'filing',label:'备案 / 申报资料已整理',detail:'按作品类型、地区和平台要求核实是否需要备案或申报',done:false},
{id:'final',label:'最终成片与发布信息已复核',detail:'核对成片版本、封面、标题、简介、字幕和音轨',done:false}
]
export default function PublishStudio(){
 const [project,setProject]=useState('80era 短剧项目')
 const [platform,setPlatform]=useState('通用发布包')
 const [title,setTitle]=useState('')
 const [description,setDescription]=useState('')
 const [tags,setTags]=useState('AI短剧,漫剧')
 const [records,setRecords]=useState<RecordItem[]>([])
 const [checks,setChecks]=useState(baseChecks)
 const [busy,setBusy]=useState(false)
 const [message,setMessage]=useState('')
 const [result,setResult]=useState<any>(null)
 const [reviewId,setReviewId]=useState('')
 const [cover,setCover]=useState<File|null>(null)
 const completed=checks.filter(x=>x.done).length
 const ready=completed===checks.length
 const aiCount=records.filter(x=>x.aiGenerated).length
 const add=()=>setRecords(p=>[...p,blank()])
 const patch=(id:string,v:Partial<RecordItem>)=>setRecords(p=>p.map(x=>x.id===id?{...x,...v}:x))
 const remove=(id:string)=>setRecords(p=>p.filter(x=>x.id!==id))
 const toggle=(id:string)=>setChecks(p=>p.map(x=>x.id===id?{...x,done:!x.done}:x))
 async function audit(){
  setBusy(true);setMessage('')
  try{const r=await api<any>('/api/v1/compliance/reviews',{method:'POST',body:JSON.stringify({project_name:project,target_platform:platform,asset_records:records,checklist:checks,release_metadata:{title,description,tags}})});setReviewId(r.review_id||r.id||'');setResult(r);setMessage('合规预审任务已提交；请根据后端返回的风险项复核。')}
  catch{setMessage('合规预审 API 暂不可用。当前清单是人工自查工具，不代表已完成法律或平台合规审核。')}
  finally{setBusy(false)}
 }
 async function buildPackage(){
  if(!title.trim()){setMessage('请填写作品标题后再生成发布包。');return}
  if(!ready){setMessage('发布检查清单尚未全部确认。请完成核验，或保留未完成状态并先执行内部预审。');return}
  setBusy(true);setMessage('')
  try{
   const body=new FormData();body.append('project_name',project);body.append('target_platform',platform);body.append('title',title);body.append('description',description);body.append('tags',tags);body.append('asset_records',JSON.stringify(records));body.append('checklist',JSON.stringify(checks));if(cover)body.append('cover',cover)
   const r=await api<any>('/api/v1/publishing/packages',{method:'POST',body});setResult(r);setMessage(r.package_url?'发布包已生成。':'发布包任务已提交，请到任务中心查看状态。')
  }catch{setMessage('发布包 API 暂不可用。请先配置后端打包服务；本页面不会伪造备案文件或发布包。')}
  finally{setBusy(false)}
 }
 return <div className="page publish-studio">
  <StageStrip stage="release" hint="发布归档记在本机；发布到外部平台仍需人工操作。"/>
  <div className="page-title"><div><div className="eyebrow">COMPLIANCE & PUBLISHING</div><h1>交付版本与合规清单</h1><p>确定这一版对外交付的成片与版本号，记录素材授权、AI 生成来源和审核清单；与「长期归档」的冷存快照不同。</p></div><span className="video-status-tag"><ShieldCheck size={14}/> 发布前检查</span></div>
  <section className="panel pf-section"><p>这一版要交给谁、谁签的字，用「交接确认单」把资产锁定、导演卡、分镜、质检进度和修改单汇总成一页。</p><Link className="outline-button" to="/handoff">打开交接确认单 →</Link></section>
  <div className="publish-stats"><div className="panel"><b>{records.length}</b><span>素材授权记录</span></div><div className="panel"><b>{aiCount}</b><span>AI 生成素材</span></div><div className="panel"><b>{completed}/{checks.length}</b><span>发布检查完成</span></div><div className="panel"><b>{ready?'待生成':'未就绪'}</b><span>发布包状态</span></div></div>
  <div className="publish-grid">
   <section className="publish-left">
    <div className="panel publish-card"><div className="editor-panel-heading"><div><b><Copyright size={14}/> 素材版权与来源台账</b><small>记录每项素材的来源、许可、权利人和证明文件索引</small></div><button className="outline-button" onClick={add}><Plus size={13}/> 添加记录</button></div>
     {!records.length&&<div className="quality-empty-small">尚无素材记录。建议为图片、视频、音乐、字体、配音和参考素材逐项登记。</div>}
     {records.map((r,i)=><div className="publish-record" key={r.id}><div className="quality-media-title"><b>素材 {String(i+1).padStart(2,'0')}</b><button className="icon-button" onClick={()=>remove(r.id)}><Trash2 size={13}/></button></div><div className="quality-fields"><label>素材名称<input value={r.name} onChange={e=>patch(r.id,{name:e.target.value})}/></label><label>类型<select value={r.kind} onChange={e=>patch(r.id,{kind:e.target.value})}><option value="image">图片</option><option value="video">视频</option><option value="audio">音频 / 音乐</option><option value="font">字体</option><option value="voice">配音 / 声音</option><option value="other">其他</option></select></label><label>来源 / URL<input value={r.source} onChange={e=>patch(r.id,{source:e.target.value})} placeholder="来源链接或内部素材 ID"/></label><label>许可类型<input value={r.license} onChange={e=>patch(r.id,{license:e.target.value})} placeholder="自有 / 商用授权 / CC 等"/></label><label>权利人<input value={r.owner} onChange={e=>patch(r.id,{owner:e.target.value})}/></label><label>授权证明索引<input value={r.proof} onChange={e=>patch(r.id,{proof:e.target.value})} placeholder="合同编号 / 文件 ID"/></label><label>AI 生成素材<input type="checkbox" checked={r.aiGenerated} onChange={e=>patch(r.id,{aiGenerated:e.target.checked})}/></label><label>模型 / 工具<input value={r.model} onChange={e=>patch(r.id,{model:e.target.value})} placeholder="模型名称及版本"/></label></div></div>)}
    </div>
    <div className="panel publish-card"><div className="editor-panel-heading"><div><b><ClipboardList size={14}/> 发布前合规检查清单</b><small>逐项确认，未完成项不会被自动标记为通过</small></div><span>{completed}/{checks.length}</span></div><div className="publish-progress"><i style={{width:`${completed/checks.length*100}%`}}/></div>{checks.map(c=><label className="publish-check" key={c.id}><input type="checkbox" checked={c.done} onChange={()=>toggle(c.id)}/><span><b>{c.label}</b><small>{c.detail}</small></span></label>)}</div>
   </section>
   <aside className="publish-right">
    <div className="panel publish-card"><div className="image-section-title"><Package size={16}/><b>发布包信息</b></div><label className="video-field">项目名称<input value={project} onChange={e=>setProject(e.target.value)}/></label><label className="video-field">目标平台<select value={platform} onChange={e=>setPlatform(e.target.value)}><option>通用发布包</option><option>抖音</option><option>快手</option><option>B站</option><option>小红书</option><option>YouTube</option><option>其他平台</option></select></label><label className="video-field">作品标题<input value={title} onChange={e=>setTitle(e.target.value)} placeholder="填写短剧 / 漫剧标题"/></label><label className="video-field">作品简介<textarea rows={4} value={description} onChange={e=>setDescription(e.target.value)} placeholder="作品简介、剧情梗概、创作说明…"/></label><label className="video-field">标签<input value={tags} onChange={e=>setTags(e.target.value)}/></label><label className="quality-file-button"><Upload size={14}/>{cover?cover.name:'选择封面图片'}<input type="file" accept="image/*" onChange={e=>setCover(e.target.files?.[0]||null)}/></label><button className="outline-button publish-action" onClick={audit} disabled={busy}><ShieldCheck size={13}/> {busy?'处理中…':'提交合规预审'}</button><button className="primary-button publish-action" onClick={buildPackage} disabled={busy||!ready}>{busy?<LoaderCircle size={14} className="spin"/>:<Package size={14}/>} 生成发布交付包</button>{message&&<div className="analysis-message warn"><AlertTriangle size={14}/><span>{message}</span></div>}</div>
    <div className="panel publish-card"><b><FileCheck2 size={14}/> 预审与交付结果</b>{result?<div className="publish-result"><span>状态：{result.status||'已返回'}</span>{reviewId&&<code>审核编号：{reviewId}</code>}{result.package_url&&<a href={result.package_url} download><Download size={13}/> 下载发布包</a>}{result.risks?.length>0&&result.risks.map((r:any,i:number)=><p key={i}>{r.title||r}</p>)}</div>:<div className="quality-empty-small">尚无预审或发布包结果。请先提交后端任务。</div>}</div>
   </aside>
  </div>
  <div className="publish-disclaimer"><AlertTriangle size={14}/> 本工具用于资料整理与流程检查，不构成法律意见、版权确权或监管备案结论。具体 AI 标识、备案及平台要求应按发布地区、作品类型和平台当期规则核实。</div>
 </div>
}
