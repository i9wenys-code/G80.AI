import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useCurrentProject, setCurrentProject, reconcileCurrentProject, forgetCurrentProject } from './currentProject'
import {
  Activity, Rocket, PackageCheck, ClipboardCheck, Aperture, Archive, AudioLines, Bell, BookOpen, Boxes, CheckCircle2, ChevronDown, Clapperboard,
  Cloud, Command, Cpu, Database, Film, FolderKanban, FolderTree, Gauge, HardDrive, Image, Layers3, ListChecks,
  Menu, Monitor, Plus, Search, ScanFace, RefreshCw, Settings, ShieldCheck, Sparkles, Upload, Video, WandSparkles,
  Workflow, X, Zap, Users as UsersIcon, Mountain as MountainIcon, Package as PackageIcon
} from 'lucide-react'
import { api, apiPaths, ApiError, Project, RuntimeMode, Task } from './api'
import ProjectSpecEditor, { draftFromSpec, payloadFromDraft, type SpecDraft } from './ProjectSpecEditor'
const ProjectWorkspace = lazy(() => import('./ProjectWorkspace'))
const DirectorStudio = lazy(() => import('./DirectorStudio'))
const AgentStudio = lazy(() => import('./AgentStudio'))
import PersistentStoryWorkspace from './PersistentStoryWorkspace'
import ProjectLifecyclePanel from './ProjectLifecyclePanel'
import {ProjectTrashDialog,ProjectRecycleBin} from './ProjectRecycle'
import { statusLabel, statusGroup, type StatusFilter } from './projectStatus'
import FrontendUpdateNotice from './FrontendUpdateNotice'
import catalog from './workbenchCatalog.json'
import {WorkspaceCenter,CurrentWorkflow,UsageGuide,RetiredModule,centerInfo} from './WorkspaceCenters'
import FlowRail from './FlowRail'
import { useProjectFlow } from './flow'
import PageBoundary from './PageBoundary'
import { ThemeButton, ThemePanel } from './ThemePicker'
import {projectDate} from './projectDate'
import ProjectTypeFilter,{projectKind,type ProjectKind} from './ProjectTypeFilter'
const StoryboardStudio = lazy(() => import('./StoryboardStudio'))
const ProjectFiles = lazy(() => import('./ProjectFiles'))
const VisualAssetLibrary = lazy(() => import('./VisualAssetLibrary'))
const ImageAssetCenter = lazy(() => import('./ImageAssetCenter'))
const VoiceStudio = lazy(() => import('./VoiceStudio'))
const EditorStudio = lazy(() => import('./EditorStudio'))
const QualityStudio = lazy(() => import('./QualityStudio'))
const PublishStudio = lazy(() => import('./PublishStudio'))
const HandoffSheet = lazy(() => import('./HandoffSheet'))
const ProductionStudio = lazy(() => import('./ProductionStudio'))
const EpisodePipelineStudio = lazy(() => import('./EpisodePipelineStudio'))
const BatchProductionStudio = lazy(() => import('./BatchProductionStudio'))
const RuntimeCenter = lazy(() => import('./RuntimeCenter'))
const EngineTestCenter = lazy(() => import('./EngineTestCenter'))
const ContinuityStudio = lazy(() => import('./ContinuityStudio'))
const AssetVaultStudio = lazy(() => import('./AssetVaultStudio'))
const IntegrationTestCenter = lazy(() => import('./IntegrationTestCenter'))
const DeploymentStudio = lazy(() => import('./DeploymentStudio'))
const LocalAIEnvironment = lazy(() => import('./LocalAIEnvironment'))
const EpisodeAcceptance = lazy(() => import('./EpisodeAcceptance'))
const PerformanceRecovery = lazy(() => import('./PerformanceRecovery'))
const ReleaseReadiness = lazy(() => import('./ReleaseReadiness'))
const ModelOrchestration = lazy(() => import('./ModelOrchestration'))
const ModelCenter = lazy(() => import('./ModelCenter'))
const QuickTestStudio = lazy(() => import('./QuickTestStudio'))
const OrchestrationStudio = lazy(() => import('./OrchestrationStudio'))
const GPUSchedulerStudio = lazy(() => import('./GPUSchedulerStudio'))
const ConcurrencyStudio = lazy(() => import('./ConcurrencyStudio'))
const BackupCenter = lazy(() => import('./BackupCenter'))
const LauncherCenter = lazy(() => import('./LauncherCenter'))
const ArchiveCenter = lazy(() => import('./ArchiveCenter'))
const FullEpisodeStudio = lazy(() => import('./FullEpisodeStudio'))
const BatchQueueStudio = lazy(() => import('./BatchQueueStudio'))
const WorkstationManager = lazy(() => import('./WorkstationManager'))
const ProductionAcceptance = lazy(() => import('./ProductionAcceptance'))
const TrialProductionStudio = lazy(() => import('./TrialProductionStudio'))
const ReworkOrders = lazy(() => import('./ReworkOrders'))

/**
 * 左侧只留一排图标：它回答「去哪个工作区」，不回答「有哪些功能」。
 *
 * 以前这里嵌套了两层——分组 → 中心页 → 卡片 → 真正的页面，找一件事要点四次。
 * 现在点图标进工作区，工作区里直接平铺全部功能；第几步由页面顶部流程条表达。
 */
const railAreas:{key:string;label:string;path:string;icon:typeof Gauge;groups:string[]}[]=[
 {key:'home',label:'首页',path:'/',icon:Gauge,groups:[]},
 {key:'works',label:'作品',path:'/projects',icon:FolderKanban,groups:['projects']},
 {key:'creation',label:'创作',path:'/creation-center',icon:BookOpen,groups:['creation','assets']},
 {key:'production',label:'生产',path:'/production-center',icon:Film,groups:['production']},
 {key:'delivery',label:'交付',path:'/delivery-center',icon:Archive,groups:['delivery']},
 {key:'system',label:'设置',path:'/system-center',icon:Settings,groups:['system']},
 {key:'advanced',label:'高级',path:'/advanced',icon:Cpu,groups:['advanced','retired']},
]
const navGroups = railAreas.map(a=>({key:a.key,label:a.label,icon:a.icon,items:[{label:a.label,path:a.path,icon:a.icon}]}))
function App() {
  const [mode, setMode] = useState<RuntimeMode>('local')
  const [modeSaved, setModeSaved] = useState(false)
  const [apiState, setApiState] = useState<'checking'|'online'|'offline'>('checking')
  const [projects, setProjects] = useState<Project[]>([])
  const [projectSource, setProjectSource] = useState<'demo'|'api'>('api')
  const projectRequest=useRef(0)
  const [notice, setNotice] = useState('')
  const [currentProject, setCurrentProject] = useCurrentProject()
  const navigate = useNavigate()
  const location = useLocation()

  const moduleGroup=catalog.modules.find(m=>m.path===location.pathname)?.group
  // 当前位置属于哪个工作区：先看显式路径，再看模块目录登记的分组（分镜页不在任何中心路径下）。
  const activeArea = location.pathname==='/'?'home'
    :location.pathname.startsWith('/workflow')?'works'
    :railAreas.find(a=>a.path!=='/'&&(location.pathname===a.path||location.pathname.startsWith(a.path+'/')))?.key
    ?? railAreas.find(a=>moduleGroup&&a.groups.includes(moduleGroup as string))?.key

  const reloadProjects=useCallback(async()=>{
    const request=++projectRequest.current
    try {
      const data = await api<{ items: Project[] }>(apiPaths.projects,{cache:'no-store'})
      if(request!==projectRequest.current)return
      setProjects(data.items || [])
      setProjectSource('api')
      reconcileCurrentProject(data.items||[])
    } catch { /* A transient outage must not erase the last known project selection. */ }
  },[])

  useEffect(()=>{void reloadProjects()},[location.pathname,reloadProjects])
  useEffect(()=>{
    const refresh=()=>{if(document.visibilityState!=='hidden')void reloadProjects()}
    const timer=window.setInterval(refresh,15000)
    window.addEventListener('focus',refresh);window.addEventListener('80era:projectsChanged',refresh);document.addEventListener('visibilitychange',refresh)
    return()=>{window.clearInterval(timer);window.removeEventListener('focus',refresh);window.removeEventListener('80era:projectsChanged',refresh);document.removeEventListener('visibilitychange',refresh)}
  },[reloadProjects])

  useEffect(() => {
    api(apiPaths.health).then(() => setApiState('online')).catch(() => setApiState('offline'))
    api<{mode: RuntimeMode}>(apiPaths.runtime).then(data => {
      if (data.mode) setMode(data.mode)
    }).catch(() => {})
  }, [])

  async function changeMode(next: RuntimeMode) {
    const previous = mode
    setMode(next); setModeSaved(false)
    try {
      await api(apiPaths.runtime, { method: 'PUT', body: JSON.stringify({ mode: next }) })
      setApiState('online')
      setModeSaved(true); setNotice('运行模式已保存')
    } catch (error) {
      setMode(previous); setNotice(`运行模式未保存：${error instanceof Error ? error.message : '请求失败，请重试。'}`)
    }
  }

  const currentTitle = useMemo(() => {
    if (location.pathname === '/') return '工作台首页'
    if (location.pathname.startsWith('/projects/')) return '项目工作区'
    if (location.pathname==='/workflow') return '当前作品流程'
    if (location.pathname==='/guide') return '全程使用方案'
    return catalog.modules.find(m=>m.path===location.pathname)?.name || centerInfo[location.pathname]?.title || '80era 工作台'
  }, [location.pathname])

  return <div className="app-shell">
    <aside className="sidebar rail" aria-label="工作区">
      <Link to="/" className="rail-logo" title="80era 工作台首页" aria-label="工作台首页"><Aperture size={23}/></Link>
      <nav className="rail-nav">
        {railAreas.map(area => <NavLink
          key={area.key}
          to={area.path}
          end={area.path === '/'}
          className={`rail-item ${activeArea === area.key ? 'active' : ''}`}
          title={area.label}
        >
          <area.icon size={21}/>
          <small>{area.label}</small>
        </NavLink>)}
      </nav>
      <Link className="rail-bottom" to="/guide" title="全程使用方案">?</Link>
    </aside>

    <main className="main-shell">
      <header className="topbar">
        <div className="topbar-left"><span className="breadcrumb-muted">80era</span><span className="crumb-sep">/</span><b>{currentTitle}</b></div>
        <div className="topbar-right">
          <div className="project-switcher" title="当前项目：各创作模块会默认使用它">
            <FolderKanban size={14}/>
            <select value={currentProject?.id ?? ''} onChange={e => {
              const picked = projects.find(x => x.id === e.target.value)
              setCurrentProject(picked ? { id: picked.id, name: picked.name, type: picked.type } : null)
              // 已经在某个项目工作区里切换时，直接跟着跳到新项目，避免"顶栏显示 A、页面还是 B"。
              if (location.pathname.startsWith('/projects/')) navigate(picked ? `/projects/${picked.id}` : '/projects')
            }}>
              <option value="">未选择项目</option>
              {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </div>
          <div className="mode-switch" role="group" aria-label="运行模式">
            <button className={mode==='local'?'selected':''} onClick={() => changeMode('local')}><Monitor size={14}/>本地</button>
            <button className={mode==='cloud'?'selected':''} onClick={() => changeMode('cloud')}><Cloud size={14}/>云端</button>
            <button className={mode==='hybrid'?'selected':''} onClick={() => changeMode('hybrid')}><Layers3 size={14}/>混合</button>
          </div>
          <span className={`save-state ${modeSaved?'saved':''}`}>{modeSaved?'已保存':'模式设置'}</span>
          <ThemeButton/>
          <div className="avatar small-avatar">80</div>
        </div>
      </header>
      <div className="content-area">
        <Suspense fallback={<div className="page" role="status">正在加载工作区…</div>}>
        {/* 换页时重建兜底，否则某一页报错后会一直卡在那块错误信息上。 */}
        <PageBoundary key={`${currentProject?.id??'_'}:${location.pathname}`}>
        <Routes key={currentProject?.id??'_unassigned'}>
          {Object.keys(centerInfo).map(path=><Route key={path} path={path} element={<WorkspaceCenter path={path}/>}/>)}
          <Route path="/workflow" element={<CurrentWorkflow/>}/>
          <Route path="/guide" element={<UsageGuide/>}/>
          <Route path="/" element={<Dashboard projects={projects} source={projectSource} apiState={apiState}/>}/>
          <Route path="/storyboards" element={<StoryboardStudio/>}/>
          <Route path="/project-files" element={<ProjectFiles/>}/>
          <Route path="/assets" element={<VisualAssetLibrary/>}/>
          <Route path="/image-assets" element={<ImageAssetCenter/>}/>
          <Route path="/asset-vault" element={<AssetVaultStudio/>}/>
          <Route path="/integration-tests" element={<IntegrationTestCenter/>}/>
          <Route path="/deployment" element={<DeploymentStudio/>}/>
          <Route path="/local-ai" element={<LocalAIEnvironment/>}/>
          <Route path="/acceptance" element={<EpisodeAcceptance/>}/>
          <Route path="/performance" element={<PerformanceRecovery/>}/>
          <Route path="/release-readiness" element={<ReleaseReadiness/>}/>
          <Route path="/model-orchestration" element={<ModelOrchestration/>}/>
          <Route path="/orchestration" element={<OrchestrationStudio/>}/>
          <Route path="/gpu-scheduler" element={<GPUSchedulerStudio/>}/>
          <Route path="/concurrency" element={<ConcurrencyStudio/>}/>
          <Route path="/continuity" element={<ContinuityStudio/>}/>
          <Route path="/image" element={<RetiredModule path="/image"/>}/>
          <Route path="/video" element={<RetiredModule path="/video"/>}/>
          <Route path="/voice" element={<VoiceStudio/>}/>
          <Route path="/editor" element={<EditorStudio/>}/>
          <Route path="/quality" element={<QualityStudio/>}/>
          <Route path="/publish" element={<PublishStudio/>}/>
          <Route path="/handoff" element={<HandoffSheet/>}/>
          <Route path="/production" element={<ProductionStudio/>}/>
          <Route path="/episode-pipeline" element={<EpisodePipelineStudio/>}/>
          <Route path="/batch-production" element={<BatchProductionStudio/>}/>
          <Route path="/runtime" element={<RuntimeCenter/>}/>
          <Route path="/engine-test" element={<EngineTestCenter/>}/>
          <Route path="/comfyui" element={<RetiredModule path="/comfyui"/>}/>
          <Route path="/video-engine" element={<RetiredModule path="/video-engine"/>}/>
          <Route path="/projects" element={<Projects projects={projects} setProjects={setProjects} setNotice={setNotice} source={projectSource} reload={reloadProjects}/>}/>
          <Route path="/projects/:id" element={<ProjectWorkspace/>}/>
          <Route path="/agents" element={<AgentStudio key={currentProject?.id??'none'}/>} />
          <Route path="/director" element={<DirectorStudio/>}/>
          <Route path="/models" element={<ModelCenter/>}/>
          <Route path="/quick-test" element={<QuickTestStudio/>}/>
          <Route path="/full-episode" element={<FullEpisodeStudio/>}/>
          <Route path="/batch-queue" element={<BatchQueueStudio/>}/>
          <Route path="/archive" element={<ArchiveCenter/>}/>
          <Route path="/backup" element={<BackupCenter/>}/>
          <Route path="/launcher" element={<LauncherCenter/>}/>
          <Route path="/workstation" element={<WorkstationManager/>}/>
          <Route path="/production-acceptance" element={<ProductionAcceptance/>}/>
          <Route path="/trial-production" element={<TrialProductionStudio/>}/>
          <Route path="/tasks" element={<Tasks apiState={apiState}/>}/>
          <Route path="/rework-orders" element={<ReworkOrders/>}/>
          <Route path="/settings" element={<SettingsPage mode={mode} apiState={apiState}/>}/>
          <Route path="/story" element={null}/>
          <Route path="*" element={<Dashboard projects={projects} source={projectSource} apiState={apiState}/>}/>
        </Routes>
        </PageBoundary>
        <PersistentStoryWorkspace projectId={currentProject?.id??'_unassigned'}/>
        </Suspense>
      </div>
      <footer className="statusbar"><span><i className={`status-dot ${apiState==='online'?'online':apiState==='offline'?'offline':''}`}/>{apiState==='online'?'后端已连接':apiState==='offline'?'后端未连接':'正在检查后端'}</span><span>80era · {import.meta.env.VITE_RELEASE_TAG || '开发版'}</span><span>本地优先 · 用户控制云端数据</span></footer>
    </main>
    {notice && <div className="toast"><span>{notice}</span><button onClick={() => setNotice('')}><X size={14}/></button></div>}
    <FrontendUpdateNotice/>
  </div>
}

function PageTitle({eyebrow, title, desc, action}: {eyebrow?: string; title:string; desc?:string; action?:React.ReactNode}) {
  return <div className="page-title"><div>{eyebrow && <div className="eyebrow">{eyebrow}</div>}<h1>{title}</h1>{desc && <p>{desc}</p>}</div>{action}</div>
}
function Dashboard({projects, source, apiState}:{projects:Project[];source:string;apiState:string}) {
  const navigate = useNavigate()
  const [currentProject] = useCurrentProject()
  const [stats, setStats] = useState<Record<string, ProjectStat>>({})
  const [taskSummary, setTaskSummary] = useState<{running:number;queued:number}|null>(null)
  const recent = projects.slice(0,3)

  useEffect(() => {
    let alive = true
    void Promise.all(recent.map(p => api<{stats:ProjectStat}>(`${apiPaths.projects}/${encodeURIComponent(p.id)}`)
      .then(d => [p.id, d.stats] as const).catch(() => null)))
      .then(rows => {
        if (!alive) return
        const next: Record<string, ProjectStat> = {}
        rows.forEach(r => { if (r) next[r[0]] = r[1] })
        setStats(next)
      })
    return () => { alive = false }
  }, [projects.length])

  useEffect(() => {
    api<Task[]|{items:Task[]}>('/api/v1/tasks').then(data => {
      const items = Array.isArray(data) ? data : data.items || []
      setTaskSummary({
        running: items.filter(t => t.status === 'running').length,
        queued: items.filter(t => t.status === 'queued').length,
      })
    }).catch(() => setTaskSummary(null))
  }, [])

  const hero = currentProject ? projects.find(p => p.id === currentProject.id) ?? null : null
  const target = hero ?? recent[0] ?? null
  const targetStat = target ? stats[target.id] : undefined
  // 顶栏那张卡以前只按「有没有集数/有没有跑过生产」推断阶段，和下面的流程条对不上；
  // 有流程记录时以流程为准，没有记录才退回估算并明说是估算。
  const { flow: dashboardFlow } = useProjectFlow(target?.id)
  const dashboardHere = dashboardFlow?.stages.find(s => s.key === dashboardFlow.current_stage)

  return <div className="page">
    <PageTitle eyebrow="创作总览 · WORKSPACE" title="让创意，一步步成为作品" desc="从剧本、视觉资产、分镜到视频与成片，在一个项目中完成短剧制作。" action={<button className="primary-button" onClick={() => navigate('/projects')}><Plus size={16}/> 新建项目</button>}/>

    <div className="continue-card">
      <div className="continue-main">
        <div className="banner-tag"><Sparkles size={13}/> {target ? '继续上次的创作' : '从一个新项目开始'}</div>
        <h2>{target ? target.name : '还没有项目'}</h2>
        <p>{target
          ? `${dashboardHere?.label ?? stageLabel(targetStat)} · ${targetStat ? `${targetStat.episodes || 0} 集 · 生产 ${targetStat.production_runs || 0} 次 · 质检 ${targetStat.quality_reviews || 0} 次` : '读取进度中…'}`
          : '建立项目空间后，剧本、资产、分镜和成片都会归到这个项目下。'}</p>
        <div className="banner-actions">
          {target
            ? <button className="banner-button" onClick={() => navigate(`/projects/${target.id}`)}>继续制作 <ChevronDown size={14} className="rotate-90"/></button>
            : <button className="banner-button" onClick={() => navigate('/projects')}>新建项目 <ChevronDown size={14} className="rotate-90"/></button>}
          <button className="banner-ghost" onClick={() => navigate('/projects')}>全部项目</button>
          <span><ShieldCheck size={14}/> 本地素材默认不上传云端</span>
        </div>
      </div>
      <div className="continue-side">
        <div className="continue-stage"><span>{dashboardFlow ? '当前阶段（按流程记录）' : '当前阶段（按产出估算）'}</span><b>{dashboardFlow ? (dashboardHere?.label ?? '进度未记录') : stageLabel(targetStat)}</b></div>
        <div className="continue-mini">
          <div><b>{targetStat?.episodes ?? 0}</b><span>集</span></div>
          <div><b>{targetStat?.production_runs ?? 0}</b><span>生产</span></div>
          <div><b>{targetStat?.editor_timelines ?? 0}</b><span>时间线</span></div>
        </div>
        <Link className="continue-assets" to="/assets">打开视觉资产库 <span>→</span></Link>
      </div>
    </div>

    {/* 原来这里有「9 个主阶段」卡片和「快捷入口」两组，和侧栏表达的是同一批页面。
        现在合成一条带真实进度的流程条：它读的是这份作品自己的 /workflow。 */}
    <div className="section-heading"><div><h2>制作流程</h2><p>按顺序推进，也可以从任意阶段继续</p></div><Link to="/workflow" className="text-link">记录进度 <span>→</span></Link></div>
    <FlowRail note="每一格的完成态来自流程页的人工记录；证据数量不等于质量验收。"/>

    <div className="section-heading lower-heading"><div><h2>最近项目</h2><p>当前阶段与产出进度</p></div><Link to="/projects" className="text-link">全部项目 <span>→</span></Link></div>
    <div className="project-grid">{recent.map((p,i)=><ProjectCard key={p.id} project={p} index={i} stat={stats[p.id]} onOpen={()=>navigate(`/projects/${p.id}`)}/>)}</div>
    {recent.length === 0 && <div className="empty-state"><FolderKanban size={28}/><b>还没有项目</b><span>创建第一个项目后，这里会显示制作阶段和进度。</span></div>}
    {source==='demo' && <div className="demo-note"><Zap size={14}/> 当前展示的是 UI 演示项目；连接后端后将自动读取真实项目数据。</div>}

    <div className="connection-strip">
      <div>
        <span className={`status-dot ${apiState==='online'?'online':apiState==='offline'?'offline':''}`}/>
        <b>{apiState==='online'?'后端服务已连接':'后端服务尚未连接'}</b>
        <small>{apiState==='online'
          ? (taskSummary ? `生成任务：运行中 ${taskSummary.running} · 排队 ${taskSummary.queued}` : '可读取已接入的项目和系统数据')
          : '启动 FastAPI 后端后，可启用真实项目和模型数据'}</small>
      </div>
      <Link to="/tasks">任务中心 →</Link>
    </div>
  </div>
}
type ProjectStat = {
  episodes?: number; trial_productions?: number; production_runs?: number; batch_items?: number
  acceptance_runs?: number; quality_reviews?: number; editor_timelines?: number
}
function stageLabel(stat?: ProjectStat): string {
  if (!stat) return '项目筹备'
  if ((stat.acceptance_runs || 0) > 0) return '质检与交付'
  if ((stat.editor_timelines || 0) > 0) return '剪辑与成片'
  if ((stat.production_runs || 0) > 0 || (stat.trial_productions || 0) > 0) return '镜头生成'
  if ((stat.episodes || 0) > 0) return '剧本与分集'
  return '项目筹备'
}

function ProjectCard({project,index,actions,onOpen,stat}:{project:Project;index:number;actions?:ReactNode;onOpen?:()=>void;stat?:ProjectStat}) {
  const palettes=['cover-purple','cover-blue','cover-peach']
  return <div className="project-card" onClick={onOpen} style={onOpen?{cursor:'pointer'}:undefined}><div className={`project-cover ${palettes[index%3]}`}><div className="cover-orb"/><span>{project.type || '项目'}</span><div className="cover-title">{project.name}</div><small>80ERA CREATIVE PROJECT</small></div><div className="project-meta"><div><b>{project.name}</b><span>{project.description || '暂无项目简介'}</span>{stat && <small className="project-stage">{stageLabel(stat)} · {stat.episodes || 0} 集 · 生产 {stat.production_runs || 0} 次</small>}</div><span className="project-status">{statusLabel(project.status)}</span></div><div className="project-foot"><span className="project-updated" title={project.updated_at||''}>最近更新：<time dateTime={project.updated_at}>{projectDate(project.updated_at)}</time></span>{actions ?? <button className="subtle-button" onClick={e=>{e.stopPropagation();onOpen?.()}}>打开项目 ↗</button>}</div></div>
}
function Projects({projects,setProjects,setNotice,source,reload}:{projects:Project[];setProjects:(p:Project[])=>void;setNotice:(s:string)=>void;source:string;reload:()=>Promise<void>}) {
  const [statusFilter,setStatusFilter]=useState<StatusFilter>('ongoing')
  const [lifecycle,setLifecycle]=useState<{project:Project;mode:'complete'|'next'}|null>(null)
  const [recycling,setRecycling]=useState<Project|null>(null),[showRecycle,setShowRecycle]=useState(false)
  const [typeFilter,setTypeFilter]=useState<ProjectKind>('all')
  const [query,setQuery]=useState(''); const [name,setName]=useState(''); const [kind,setKind]=useState('短剧'); const [show,setShow]=useState(false)
  // 新建时就把画幅/帧率/目标时长定下来，否则用户要到导演卡里手写约束才知道有这回事。
  const [spec,setSpec]=useState<SpecDraft>(draftFromSpec(null))
  const [mergeSource,setMergeSource]=useState<Project|null>(null); const [targetId,setTargetId]=useState(''); const [busyProject,setBusyProject]=useState('')
  const navigate=useNavigate()
  const filtered=projects.filter(p=>(statusFilter==='all'||statusGroup(p.status)===statusFilter)&&(typeFilter==='all'||projectKind(p.type)===typeFilter)&&p.name.toLowerCase().includes(query.trim().toLowerCase()))
  const mergeTargets=projects.filter(p=>p.id!==mergeSource?.id)
  async function create() {
    if(!name.trim()) return
    try {
      const p=await api<Project>(apiPaths.projects,{method:'POST',body:JSON.stringify({name:name.trim(),type:kind,spec:payloadFromDraft(spec)})})
      setShow(false); setName(''); setSpec(draftFromSpec(null)); setNotice(`项目创建成功：${p.name}`)
      await reload()
      setCurrentProject(p);navigate(`/projects/${p.id}`)
    } catch(e) {
      // 失败时保留弹窗与已填名称，并把真实原因摊开给用户，不再统一显示“后端未连接”。
      setNotice(`创建失败：${(e as Error).message}`)
    }
  }
  async function remove(p:Project) { setRecycling(p) }
  async function merge() {
    if(!mergeSource || !targetId) return
    setBusyProject(mergeSource.id)
    try {
      const result=await api<{status:string;target:Project;sources:Project[];reassigned:{table:string;rows:number}[]}>(`${apiPaths.projects}/merge`,{
        method:'POST',body:JSON.stringify({source_ids:[mergeSource.id],target_id:targetId}),
      })
      setNotice(`已合并到「${result.target.name}」，来源 ${result.sources.length} 个，重映射 ${result.reassigned.reduce((n,x)=>n+x.rows,0)} 条记录`)
      setMergeSource(null);setTargetId('')
      await reload()
    } catch(e) { setNotice((e as Error).message) }
    finally { setBusyProject('') }
  }
  return <div className="page"><PageTitle eyebrow="PROJECT LIBRARY" title="项目管理" desc="集中管理你的短剧、漫剧和视频创作项目。" action={<button className="primary-button" onClick={()=>setShow(true)}><Plus size={16}/> 新建项目</button>}/>
    <div className="toolbar-row project-toolbar" style={{flexWrap:'wrap'}}><div className="search-box"><Search size={16}/><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索项目名称"/></div><ProjectTypeFilter value={typeFilter} onChange={setTypeFilter}/><button className="outline-button" onClick={()=>void reload()}>刷新项目</button><button className="outline-button" onClick={()=>setShowRecycle(true)}>项目回收站</button><span className="muted-label push-right">{source==='api'?'真实数据':'演示数据'} · {filtered.length} 个项目</span></div>
    <div className="toolbar-row" role="group" aria-label="项目状态" style={{flexWrap:'wrap'}}>{([['ongoing','进行中'],['completed','已完成'],['archived','已归档'],['all','全部状态']] as const).map(([value,label])=><button key={value} className={statusFilter===value?'primary-button':'outline-button'} aria-pressed={statusFilter===value} onClick={()=>setStatusFilter(value)}>{label}（{projects.filter(p=>value==='all'||statusGroup(p.status)===value).length}）</button>)}</div>
    <div className="project-grid project-grid-large">{filtered.map((p,i)=><ProjectCard key={p.id} project={p} index={i} onOpen={()=>navigate(`/projects/${p.id}`)} actions={<div className="project-admin-actions" onClick={e=>e.stopPropagation()}><button onClick={()=>{setCurrentProject(p);navigate(`/projects/${p.id}`)}}>加载</button><button onClick={()=>setLifecycle({project:p,mode:'complete'})}>完成并归档</button><button onClick={()=>setLifecycle({project:p,mode:'next'})}>新建下一部</button><button disabled={!!busyProject} onClick={()=>{setMergeSource(p);setTargetId('')}}>合并</button><button disabled={!!busyProject} onClick={()=>void remove(p)}>删除</button></div>}/>)}</div>
    {recycling&&<ProjectTrashDialog project={recycling} onClose={()=>setRecycling(null)} onMoved={()=>{setProjects(projects.filter(p=>p.id!==recycling.id));forgetCurrentProject(recycling.id);setNotice('项目已移入回收站，关联内容保留，可恢复后加载。');setRecycling(null);void reload()}} onMissing={()=>{setProjects(projects.filter(p=>p.id!==recycling.id));forgetCurrentProject(recycling.id);setRecycling(null);setNotice('该项目已不存在，已刷新项目列表。');void reload()}}/>}
    {showRecycle&&<ProjectRecycleBin onClose={()=>setShowRecycle(false)} onChanged={()=>void reload()}/>}
    {lifecycle&&<ProjectLifecyclePanel {...lifecycle} onClose={()=>setLifecycle(null)} onChanged={()=>void reload()}/>}
    {filtered.length===0 && <div className="empty-state"><FolderKanban size={28}/><b>没有找到项目</b><span>试试其他关键词，或创建一个新项目。</span></div>}
    {show && <div className="modal-backdrop"><div className="modal"><div className="modal-head"><div><h3>创建新项目</h3><p>先建立项目空间，后续可继续添加剧本和素材。</p></div><button className="icon-button" onClick={()=>setShow(false)}><X size={18}/></button></div><label>项目名称<input className="form-input" value={name} onChange={e=>setName(e.target.value)} placeholder="例如：都市重生"/></label><label>项目类型<select className="form-input" value={kind} onChange={e=>setKind(e.target.value)}><option>短剧</option><option>漫剧</option><option>视频</option></select></label>
      <div className="spec-block"><div className="spec-block-head"><b>出片规格</b><small>试生产、批量队列、剪辑导出都按这一组执行；以后可在项目工作区里改</small></div>
        <ProjectSpecEditor value={spec} onChange={setSpec} />
      </div><div className="modal-actions"><button className="secondary-button" onClick={()=>setShow(false)}>取消</button><button className="primary-button" onClick={()=>void create()} disabled={!name.trim()}>创建项目</button></div></div></div>}
    {mergeSource && <div className="modal-backdrop"><div className="modal"><div className="modal-head"><div><h3>合并项目</h3><p>来源「{mergeSource.name}」将被删除，其生产记录、视觉资产与镜头绑定会一起改挂到目标项目。</p></div><button className="icon-button" onClick={()=>setMergeSource(null)}><X size={18}/></button></div>
      <label>目标项目<select className="form-input" value={targetId} onChange={e=>setTargetId(e.target.value)}><option value="">请选择目标项目…</option>{mergeTargets.map(p=><option key={p.id} value={p.id}>{p.name}（{p.id.slice(0,8)}）</option>)}</select></label>
      <p className="merge-note">合并只重写数据库字段；项目归档目录会保留在原路径，不会自动删除或搬移素材。</p>
      <div className="modal-actions"><button className="secondary-button" onClick={()=>setMergeSource(null)}>取消</button><button className="primary-button" onClick={()=>void merge()} disabled={!targetId || !!busyProject}>确认合并</button></div>
    </div></div>}
  </div>
}
function Tasks({apiState}:{apiState:string}) {
  const [items,setItems]=useState<Task[]>([])
  const [loading,setLoading]=useState(false)
  const [error,setError]=useState('')
  const [filter,setFilter]=useState('all')
  const [busyId,setBusyId]=useState('')
  const [autoRefresh,setAutoRefresh]=useState(true)
  const load=async()=>{
    setLoading(true)
    try{const data=await api<Task[]|{items:Task[]}>('/api/v1/tasks');setItems(Array.isArray(data)?data:data.items||[]);setError('')}
    catch(e){setError(e instanceof Error?e.message:'任务列表读取失败')}
    finally{setLoading(false)}
  }
  useEffect(()=>{load()},[])
  useEffect(()=>{if(!autoRefresh)return;const timer=window.setInterval(load,5000);return()=>window.clearInterval(timer)},[autoRefresh])
  async function action(id:string,verb:'cancel'|'retry'){
    setBusyId(id);setError('')
    try{await api(`/api/v1/tasks/${encodeURIComponent(id)}/${verb}`,{method:'POST'});await load()}
    catch(e){setError(e instanceof Error?e.message:`${verb} 操作失败`)}
    finally{setBusyId('')}
  }
  const filtered=items.filter(t=>filter==='all'||t.status===filter)
  const counts={running:items.filter(t=>t.status==='running').length,queued:items.filter(t=>t.status==='queued').length,done:items.filter(t=>t.status==='succeeded'||t.status==='completed').length,failed:items.filter(t=>t.status==='failed').length}
  const label=(v:string)=>({queued:'排队中',running:'运行中',succeeded:'已完成',completed:'已完成',failed:'失败',cancelled:'已取消'}[v]||v)
  return <div className="page">
    <PageTitle eyebrow="UNIFIED TASK ORCHESTRATOR" title="统一任务调度中心" desc="集中监控图片、视频、配音与口型同步任务，支持状态刷新、取消和失败重试。" action={<><Link className="outline-button" to="/rework-orders">修改单</Link><button className="outline-button" onClick={load} disabled={loading}><RefreshCw size={14}/> {loading?'刷新中':'立即刷新'}</button></>}/>
    <div className="stats-row"><div className="stat-card"><span>运行中</span><b>{counts.running}</b><small>正在执行的任务</small></div><div className="stat-card"><span>排队中</span><b>{counts.queued}</b><small>等待资源调度</small></div><div className="stat-card"><span>今日完成 / 已完成</span><b>{counts.done}</b><small>后端返回的完成任务</small></div><div className="stat-card"><span>失败</span><b>{counts.failed}</b><small>可按需重试</small></div></div>
    <div className="panel task-panel">
      <div className="panel-heading"><div><h3>任务列表</h3><p>每 5 秒自动刷新；操作结果以服务器响应为准</p></div><label className="task-auto-refresh"><input type="checkbox" checked={autoRefresh} onChange={e=>setAutoRefresh(e.target.checked)}/> 自动刷新</label></div>
      <div className="task-filters">{[['all','全部'],['queued','排队中'],['running','运行中'],['succeeded','已完成'],['failed','失败'],['cancelled','已取消']].map(([v,l])=><button key={v} className={filter===v?'active':''} onClick={()=>setFilter(v)}>{l}</button>)}</div>
      {error&&<div className="analysis-message warn">{error}</div>}
      {apiState!=='online'?<div className="empty-state compact"><ListChecks size={30}/><b>后端尚未连接</b><span>启动 FastAPI 服务后，任务中心将读取真实任务数据。</span></div>:filtered.length===0?<div className="empty-state compact"><ListChecks size={30}/><b>{loading?'正在读取任务…':'暂无任务记录'}</b><span>图片、视频、配音和口型同步任务提交后会显示在这里。</span></div>:
      <div className="task-table-wrap"><table className="task-table"><thead><tr><th>任务</th><th>类型</th><th>模式</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>{filtered.map(t=><tr key={t.id}><td><b>{t.id}</b></td><td>{t.task_type}</td><td>{t.execution_mode||'—'}</td><td><span className={`task-state ${t.status}`}>{label(t.status)}</span></td><td>{t.created_at?new Date(t.created_at).toLocaleString():'—'}</td><td><div className="task-row-actions">{['queued','running'].includes(t.status)&&<button disabled={busyId===t.id} onClick={()=>action(t.id,'cancel')}>取消</button>}{['failed','cancelled'].includes(t.status)&&<button disabled={busyId===t.id} onClick={()=>action(t.id,'retry')}>重试</button>}</div></td></tr>)}</tbody></table></div>}
    </div>
    <div className="task-infra-note"><ShieldCheck size={15}/> GPU 显存预检、并发队列、任务日志和文件归档需要后端调度服务配合；前端不会虚构 GPU 占用或任务进度。</div>
  </div>
}
function SettingsPage({mode,apiState}:{mode:RuntimeMode;apiState:string}) {
  return <div className="page"><PageTitle eyebrow="PREFERENCES" title="系统设置" desc="管理工作台运行偏好、连接信息和数据安全策略。"/>
    <div className="panel settings-panel"><h3>默认运行模式</h3><p>当前默认模式：<b>{mode==='local'?'本地模式':mode==='cloud'?'云端模式':'混合模式'}</b></p><div className="setting-info"><ShieldCheck size={18}/><span>运行模式保存需要后端服务支持；具体任务还可能被项目级或任务级设置覆盖。</span></div><div className="setting-info"><Monitor size={18}/><span>后端连接状态：{apiState==='online'?'已连接':apiState==='offline'?'未连接':'检查中'}</span></div></div>
    <ThemePanel/>
    <div className="panel settings-panel"><h3>数据与隐私</h3><div className="setting-info"><HardDrive size={18}/><span>本地素材默认保存在本机工作空间。</span></div><div className="setting-info"><Cloud size={18}/><span>未经授权，不允许将项目素材发送至云端模型服务。</span></div></div>
  </div>
}

export default App
