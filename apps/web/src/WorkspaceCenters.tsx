import {useState} from 'react'
import {Link} from 'react-router-dom'
import {ArrowUpRight, CircleAlert} from 'lucide-react'
import catalog from './workbenchCatalog.json'
import {useCurrentProject} from './currentProject'
import ProjectWorkflow from './ProjectWorkflow'
import FlowRail from './FlowRail'
import {useProjectFlow, STATUS_LABEL} from './flow'

export const centerInfo:Record<string,{title:string;group:string;desc:string}>={
 '/creation-center':{title:'剧本与导演中心',group:'creation',desc:'原稿和草稿用于整理改编，独立分集作为定稿与版本来源，导演卡约束后续分镜。'},
 '/asset-center':{title:'资产与素材中心',group:'assets',desc:'设定资产与实际媒体分别管理，固定编号关联。两类版本不自动互相覆盖。'},
 '/production-center':{title:'镜头与生产中心',group:'production',desc:'分镜 → 代表试拍 → 核对结果 → 分批生产。专业任务须在对应模块查看，不把排队当作完成。'},
 '/delivery-center':{title:'后期与交付中心',group:'delivery',desc:'剪辑、人工审看、交付版本、长期归档和备份各有职责：交付版本是对外交付的那一版，长期归档是冷存快照。作品完成不等于已发布到外部平台。'},
 '/system-center':{title:'模型与连接中心',group:'system',desc:'先检查运行环境与本机服务，再配置模型、Provider和工作流；登记或连通不等于整条链路可执行。'},
 '/advanced':{title:'高级工具与兼容入口',group:'advanced',desc:'集中保留旧管线、诊断、验收和开发工具。旧数据底座不自动合并，进入后核对项目范围。'},
}

/** 状态小圆点：主线做正事，其余是辅助入口。颜色只表达"要不要先看"，不用来打分。 */
function tone(status:string){
 if(status==='主线') return 'main'
 if(status==='条件可用') return 'cond'
 if(status==='已移除') return 'gone'
 return 'aux'
}
// 主线排前面；同组内按目录顺序，不再造第二套层级。
const RANK:Record<string,number>={'主线':0,'条件可用':1,'专用':2,'测试':3,'诊断':3,'验收':3,'受限':4,'旧专用':4,'已移除':5}

export function WorkspaceCenter({path}:{path:string}){
 const info=centerInfo[path], [query,setQuery]=useState('')
 const [project]=useCurrentProject()
 const {flow}=useProjectFlow(project?.id)
 // 创作栏把「设定资产」并进来：侧栏只留一个创作入口，资产不再单开一层。
 // 分镜虽然登记在生产组，但它是从剧本直接长出来的，留在创作里才找得到。
 const groups=info.group==='advanced'?['advanced','retired']:info.group==='creation'?['creation','assets']:[info.group]
 const extra=info.group==='creation'?['/storyboards']:[]
 const all=catalog.modules.filter(m=>groups.includes(m.group)||extra.includes(m.path))
 const modules=all
   .filter(m=>`${m.name} ${m.purpose} ${m.output} ${m.decision}`.toLowerCase().includes(query.trim().toLowerCase()))
   .slice().sort((a,b)=>(RANK[a.status]??9)-(RANK[b.status]??9))
 const here=flow?.stages.find(s=>s.key===flow.current_stage)
 const hereIndex=flow?flow.stages.findIndex(s=>s.key===flow.current_stage):-1
 // 待办只列「没做完或上游变了」的，最多三条：长列表等于没有重点。
 const behind=(flow?.stages||[]).filter(s=>s.status!=='done'||s.stale)
   .sort((a,b)=>(b.stale?1:0)-(a.stale?1:0))
   .slice(0,3)
 return <div className="page ws-page">
  <div className="ws-head">
   <div><div className="eyebrow">WORKSPACE</div><h1>{info.title}</h1><p>{info.desc}</p></div>
   <Link className="outline-button" to="/guide">全程使用方案</Link>
  </div>

  <FlowRail/>

  <div className="ws-cols">
   <section className="panel ws-now">
    <h3>本步要做的</h3>
    {!project?<p className="ws-muted">先在右上角选一个当前作品，这里会跟着它的进度走。</p>
     :!flow?<p className="ws-muted">正在读取项目进度…</p>
     :!here?<p className="ws-muted">这份流程里没有当前阶段，去<Link to="/workflow">流程页</Link>核对。</p>
     :<>
      <div className="ws-now-head">
       <b>第 {hereIndex+1} 步 · {here.label}</b>
       <span className={`ws-badge ${here.stale?'warn':here.status}`}>{here.stale?'待复核':STATUS_LABEL[here.status]??here.status}</span>
      </div>
      <p className="ws-evidence">{here.evidence||'还没有记录产物'}</p>
      {here.stale&&<p className="ws-warn"><CircleAlert size={13}/> 上游或本阶段内容改过，已有产物保留；核对后重新确认本阶段。</p>}
      <div className="ws-actions">
       <Link className="primary-button" to={thatPath(project.id,here)}>进入本阶段</Link>
       <Link className="outline-button" to="/workflow">记录进度</Link>
      </div>
     </>}
   </section>
   <section className="panel">
    <h3>卡在哪</h3>
    {!flow?<p className="ws-muted">选好作品后显示上游依赖。</p>
     :behind.length===0?<p className="ws-muted">这十个阶段都已确认完成；改动上游会让下游自动变成「待复核」。</p>
     :<div className="ws-behind">{behind.map(s=><Link key={s.key} className="ws-behind-row" to={thatPath(project!.id,s)}>
       <span className={`dot ${s.stale?'warn':s.status}`}/>
       <b>{s.label}</b>
       <small>{s.stale?'上游有变化，待复核':STATUS_LABEL[s.status]??s.status}</small>
       <em>{s.evidence}</em>
      </Link>)}</div>}
   </section>
  </div>

  <div className="ws-sec">
   <h2>全部功能</h2><small>{all.length} 项 · 点名字直接进，不再有中间页</small>
   <label className="ws-search">查找<input aria-label="查找本区功能" value={query} onChange={e=>setQuery(e.target.value)} placeholder="名称、用途或限制"/></label>
  </div>
  <div className="ws-grid">
   {modules.map(m=><Link className="ws-fn" key={m.path} to={m.path} title={m.decision||m.purpose}>
    <span className={`dot ${tone(m.status)}`}/>
    <b>{m.name}</b>
    <small>{m.purpose}</small>
    <span className="ws-fn-foot"><em>{m.status}</em><ArrowUpRight size={12}/></span>
   </Link>)}
  </div>
  {!modules.length&&<p className="ws-muted">没有匹配的功能。</p>}
 </div>
}

/** 第 1 步没有独立页面，落在项目工作区里。 */
function thatPath(projectId:string,s:{key:string;path:string}){
 return s.key==='create'?`/projects/${projectId}`:s.path
}

export function CurrentWorkflow(){const [project]=useCurrentProject();return <div className="page"><h1>当前作品流程</h1>{project?<><p>{project.name} · 进度按项目保存，实际产物在对应模块执行并核对。</p><ProjectWorkflow key={project.id} projectId={project.id} onEnter={()=>{}}/><Link className="outline-button" to={`/projects/${project.id}`}>打开作品工作区 / 完成归档</Link></>:<p>请先在顶栏选择作品，或<Link to="/projects">新建作品</Link>。</p>}</div>}
export function RetiredModule({path}:{path:string}){const m=catalog.modules.find(m=>m.path===path)!;return <div className="page"><h1>{m.name}已归并</h1><section className="panel pf-section"><p>{m.purpose}。当前工程未注册其提交接口，已移除失效表单。</p><p>{m.decision}。已有项目、上传媒体和历史记录保留。</p><div className="pf-row"><Link className="primary-button" to="/trial-production">镜头试生产 / 实际生成</Link><Link className="outline-button" to="/quick-test">环境短片测试</Link><Link className="outline-button" to="/guide">查看正确流程</Link></div></section></div>}
export function UsageGuide(){
 const [query,setQuery]=useState('')
 const modules=catalog.modules.filter(m=>`${m.name} ${m.purpose} ${m.output} ${m.decision}`.includes(query))
 return <div className="page"><div className="page-title"><div><div className="eyebrow">FULL WORKFLOW · MODULE AUDIT</div><h1>全程使用方案与功能对比</h1><p>按作品组织数据，按导演思路推进；先确认基准、少量试拍，再扩展生产。</p></div><Link className="primary-button" to="/workflow">继续当前作品</Link></div>
 <section className="panel pf-section"><h2>对话中确定的制作原则</h2><p><Link to="/agents">Agent制作中心</Link>：从已保存分集开始，逐步生成并确认编剧、美术、导演、制片提案，再交接试生产、视频技术扫描与抽帧审阅。数字人已提供本机参考图＋短音频驱动生成，出片后须人工核对嘴型；已提供全片分段视觉复核、时间码证据和人工返工；声音、口型与帧间动作不由该模块自动验收。已有短视频已接通局部嘴部编辑候选与原片对照；不是整部作品自动修复。全维度自动质检与剪辑增强仍未完成。</p><ul><li>短剧、漫剧、视频各自新建独立项目；集数由实际内容决定，测试故事不成为系统规则。</li><li>每集独立剧本，角色/场景/道具独立管理，通过固定编号关联，整套发布使用统一版本号。</li><li>导演方案先提出再定稿；已确认方案改动先预览差异，锁定资产不自动解锁。</li><li>一镜成立即可一镜完成；先试难度和风格代表镜头，按实际能力决定稳定画面或模型动态。</li><li>人工阶段进度、通用任务、专用生产记录和实际成片是不同证据，不能互相冒充完成。</li></ul></section>
 <div className="center-grid">{catalog.stages.map((s,i)=><section className="panel center-card" key={s.title}><h2>{i+1}．{s.title}</h2><p>{s.action}</p><p><b>本阶段结果：</b>{s.result}</p><Link className="outline-button" to={s.path}>进入本阶段</Link></section>)}</div>
 <section className="panel pf-section"><h2>保存、返工和交付</h2><p>原稿导入通常只在本次会话保留；退出前保存草稿和独立分集。项目流程备注记录下次继续位置，不代替专用生产任务恢复。上游修改会提示阶段、导演卡或旧分镜复核，逐镜影响分析与全自动恢复仍未完整实现。</p><p>标准文档包采用00项目管理、01分集剧本、02角色、03场景、04道具、05分镜、06制作产物、07成片与交付及版本清单。06/07可在发布时明确选择包含已关联的实际制作素材与成片；旧版按名称登记的素材不自动猜测归属。合并审阅版为可选只读汇总，不能作为第二份正文来源。</p><p>完成一部作品后下载并检查版本包、保存实际成片、执行工作台备份，再从作品工作区完成并归档。下一部直接新建空白项目，保留旧作品。旧剪辑、媒体库、连续性和管线模块需核对其手选项目/项目名，不能假设它们已接入统一项目隔离。</p><p>本地文本服务与ComfyUI是不同进程；本地模式使用回环地址。云端任务需明确授权，当前云端音频与口型接口不具备完整生成适配。模型注册、工作流文件存在或服务在线，都不代替一次实际小样验证。</p></section>
 <section className="panel pf-section"><h2>全部功能清单与对比（{catalog.modules.length}项）</h2><label className="script-field">搜索名称、用途和限制<input aria-label="搜索功能清单" value={query} onChange={e=>setQuery(e.target.value)}/></label><div className="catalog-table"><table><thead><tr><th>功能</th><th>职责 / 产出</th><th>状态与整合决定</th></tr></thead><tbody>{modules.map(m=><tr key={m.path}><td><Link to={m.path}>{m.name}</Link><small>{m.path}</small></td><td>{m.purpose}<p>{m.output}</p></td><td><b>{m.status}</b><p>{m.decision}</p></td></tr>)}</tbody></table></div></section>
 <section className="panel pf-section"><h2>本次结构整理</h2><ul>{catalog.decisions.map(d=><li key={d}>{d}</li>)}</ul></section></div>
}
