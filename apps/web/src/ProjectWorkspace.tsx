import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  ArrowLeft, BookOpen, Clapperboard, Boxes, Image as ImageIcon, Video, AudioLines,
  Film, ShieldCheck, Layers, ListChecks, Archive, Save,
  CheckCircle2, AlertTriangle, FolderKanban, RefreshCw, Pencil, Ruler
} from 'lucide-react'
import { api, fetchProjectSpec, projectSpecPath, type ProjectSpec } from './api'
import { useCurrentProject } from './currentProject'
import ProjectLifecyclePanel from './ProjectLifecyclePanel'
import { statusLabel } from './projectStatus'
import ProjectWorkflow from './ProjectWorkflow'
import ProjectSpecEditor, { SpecSummary, draftFromSpec, payloadFromDraft, type SpecDraft } from './ProjectSpecEditor'

type Project = {
  id: string
  name: string
  type?: string
  description?: string
  status?: string
  created_at?: string
  updated_at?: string
}

type Detail = {
  project: Project
  stats: Record<string, number>
  id_references: { table: string; column: string; rows: number }[]
  name_references: { table: string; column: string; rows: number }[]
  archive_folders: string[]
}

const STAT_LABELS: [string, string][] = [
  ['file_episodes', '分集文档'],
  ['file_releases', '已发布文件版本'],
  ['episodes', '分集管线'],
  ['trial_productions', '试生产'],
  ['production_runs', '生产运行'],
  ['batch_items', '批次任务'],
  ['acceptance_runs', '验收记录'],
  ['quality_reviews', '质量审核'],
  ['editor_timelines', '剪辑时间轴'],
  ['visual_assets', '视觉资产'],
  ['shot_bindings', '镜头绑定'],
  ['storyboards', '分镜清单'],
]

const CREATIVE_MODULES: [string, string, typeof BookOpen, string][] = [
 ['剧本与导演中心','原稿、独立分集与导演方案',BookOpen,'/creation-center'],
 ['资产与素材中心','设定基准与实际媒体分别管理',Boxes,'/asset-center'],
 ['分集与分镜','叙事目的、镜头与资产绑定',Clapperboard,'/storyboards'],
 ['镜头与生产中心','代表试拍、批次与实际任务',Film,'/production-center'],
 ['后期与交付中心','剪辑、人工审看、版本与备份',Archive,'/delivery-center'],
 ['模型与连接中心','先检查服务和工作流能力',Layers,'/system-center'],
 ['全程使用方案','阶段说明与全部功能对比',BookOpen,'/guide'],
]
const PRODUCTION_TOOLS: [string, string, typeof Layers, string][] = [
 ['代表镜头试拍','明确选镜，核对参数后手动运行',Clapperboard,'/trial-production'],
 ['批量生产队列','按已验证模板分批执行',ListChecks,'/batch-queue'],
 ['项目归档','检查并保留目录快照',Archive,'/archive'],
 ['备份与恢复','保留数据库与恢复用备份',Save,'/backup'],
]

export default function ProjectWorkspace() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [current, setCurrent] = useCurrentProject()
  const [detail, setDetail] = useState<Detail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [editing, setEditing] = useState(false)
  const [lifecycle,setLifecycle]=useState<'complete'|'next'|null>(null)
  const [busy, setBusy] = useState(false)
  const [form, setForm] = useState({ name: '', type: '短剧', description: '', status: 'active' })
  const [spec, setSpec] = useState<ProjectSpec | null>(null)
  const [specDraft, setSpecDraft] = useState<SpecDraft>(draftFromSpec(null))
  const [specBusy, setSpecBusy] = useState(false)

  async function load(silent=false) {
    if(!silent)setLoading(true); setError('')
    try {
      const data = await api<Detail>(`/api/v1/projects/${encodeURIComponent(id)}`)
      setDetail(data)
      setForm({
        name: data.project.name,
        type: data.project.type || '短剧',
        description: data.project.description || '',
        status: data.project.status || 'active',
      })
      // 规格读失败不该让整个工作区打不开：退回默认值并照常展示。
      const loaded = await fetchProjectSpec(data.project.id).catch(() => null)
      setSpec(loaded)
      setSpecDraft(draftFromSpec(loaded))
    } catch (e) {
      setError(e instanceof Error ? e.message : '读取项目失败')
      setDetail(null)
    } finally { setLoading(false) }
  }

  useEffect(() => { void load() }, [id])

  async function saveSpec() {
    setSpecBusy(true); setNotice('')
    try {
      const saved = await api<ProjectSpec>(projectSpecPath(id), {
        method: 'PUT', body: JSON.stringify(payloadFromDraft(specDraft)),
      })
      setSpec(saved)
      setSpecDraft(draftFromSpec(saved))
      setNotice(`项目参数已保存：${saved.aspect_ratio} · ${saved.width}×${saved.height} · ${saved.fps}fps。试生产、批量队列、剪辑导出都会按这组执行。`)
    } catch (e) {
      setNotice(e instanceof Error ? e.message : '保存项目参数失败')
    } finally { setSpecBusy(false) }
  }

  async function save() {
    if (!form.name.trim()) { setNotice('项目名称不能为空'); return }
    setBusy(true); setNotice('')
    try {
      const result = await api<{ project: Project; renamed: { table: string; rows: number }[]; previous_name: string }>(
        `/api/v1/projects/${encodeURIComponent(id)}`,
        { method: 'PATCH', body: JSON.stringify({ name: form.name.trim(), type: form.type, description: form.description, status: form.status }) },
      )
      const renamedRows = result.renamed.reduce((n, x) => n + x.rows, 0)
      setNotice(result.previous_name !== result.project.name
        ? `已保存，项目名由「${result.previous_name}」改为「${result.project.name}」，同步 ${renamedRows} 条历史记录`
        : '项目信息已保存')
      setEditing(false)
      await load()
      if (current?.id === id) setCurrent({ id: result.project.id, name: result.project.name, type: result.project.type })
    } catch (e) {
      setNotice(e instanceof Error ? e.message : '保存失败')
    } finally { setBusy(false) }
  }

  function markCurrent() {
    if (!detail) return
    setCurrent({ id: detail.project.id, name: detail.project.name, type: detail.project.type })
    setNotice('已设为当前项目，进入其他模块时会自动带入')
  }

  if (loading) {
    return <div className="page"><div className="panel" style={{ padding: 28 }}><RefreshCw size={16} /> 正在读取项目…</div></div>
  }

  if (error || !detail) {
    return <div className="page">
      <div className="page-title"><div><div className="eyebrow">PROJECT WORKSPACE</div><h1>项目不可用</h1><p>{error || '项目不存在'}</p></div>
        <button className="outline-button" onClick={() => navigate('/projects')}><ArrowLeft size={14} /> 返回项目列表</button></div>
      <div className="panel" style={{ padding: 24 }}>
        <div className="pw-warn"><AlertTriangle size={16} /> 该项目可能已被删除，或后端未连接。删除是不可逆操作，请先在项目列表确认。</div>
      </div>
    </div>
  }

  const { project, stats } = detail
  const isCurrent = current?.id === project.id

  return <div className="page">
    <div className="page-title">
      <div>
        <div className="eyebrow">PROJECT WORKSPACE · {project.type || '项目'}</div>
        <h1>{project.name}</h1>
        <p>{project.description || '暂无项目简介。补充一句简介，方便日后在列表里快速认出它。'}</p>
      </div>
      <div className="pw-head-actions">
        <button className="outline-button" onClick={()=>setLifecycle('complete')}>完成并归档</button>
        <button className="outline-button" onClick={()=>setLifecycle('next')}>新建下一部</button>
        <button className="outline-button" onClick={() => navigate('/projects')}><ArrowLeft size={14} /> 返回列表</button>
        <button className="outline-button" onClick={() => setEditing(v => !v)}><Pencil size={14} /> {editing ? '收起编辑' : '编辑信息'}</button>
        <button className="primary-button" onClick={markCurrent} disabled={isCurrent}>
          <CheckCircle2 size={14} /> {isCurrent ? '当前项目' : '设为当前项目'}
        </button>
      </div>
    </div>

    {notice && <div className="pw-notice">{notice}</div>}
    <ProjectWorkflow key={project.id} projectId={project.id} onEnter={markCurrent}/>
    {lifecycle&&<ProjectLifecyclePanel project={project} mode={lifecycle} onClose={()=>setLifecycle(null)} onChanged={()=>{window.dispatchEvent(new Event('80era:projectsChanged'));void load(true)}}/>}

    <div className="pw-stats">
      {STAT_LABELS.map(([key, label]) => (
        <div className="pw-stat" key={key}>
          <small>{label}</small>
          <b>{stats?.[key] ?? 0}</b>
        </div>
      ))}
    </div>

    <section className="panel pw-panel">
      <div className="editor-panel-heading">
        <div><b><Ruler size={14} /> 出片规格</b><small>试生产、批量队列、剪辑导出三处都按这一组参数执行</small></div>
        <SpecSummary spec={spec} />
      </div>
      <ProjectSpecEditor value={specDraft} onChange={setSpecDraft} />
      <div className="pw-form-actions">
        <button className="secondary-button" onClick={() => setSpecDraft(draftFromSpec(spec))} disabled={specBusy}>还原</button>
        <button className="primary-button" onClick={() => void saveSpec()} disabled={specBusy}>
          <Save size={13} /> {specBusy ? '保存中…' : '保存规格'}
        </button>
      </div>
    </section>

    <div className="pw-columns">
      <section className="panel pw-panel">
        <div className="editor-panel-heading">
          <div><b><FolderKanban size={14} /> 创作入口</b><small>从这里进入各模块，当前项目会一并带过去</small></div>
        </div>
        <div className="pw-entry-grid">
          {CREATIVE_MODULES.map(([title, desc, Icon, path]) =>
            <Link className="pw-entry" to={path} key={path} onClick={markCurrent}>
              <Icon size={17} />
              <span><b>{title}</b><small>{desc}</small></span>
            </Link>)}
        </div>
      </section>

      <section className="panel pw-panel">
        <div className="editor-panel-heading">
          <div><b><Layers size={14} /> 生产工具</b><small>整集、试生产与批量队列</small></div>
        </div>
        <div className="pw-tool-list">
          {PRODUCTION_TOOLS.map(([title, desc, Icon, path]) =>
            <Link className="pw-tool" to={path} key={path} onClick={markCurrent}>
              <Icon size={15} />
              <span><b>{title}</b><small>{desc}</small></span>
            </Link>)}
        </div>
        <div className="pw-meta">
          <div><small>项目 ID</small><code>{project.id}</code></div>
          <div><small>创建时间</small><span>{project.created_at || '—'}</span></div>
          <div><small>最近更新</small><span>{project.updated_at || '—'}</span></div>
          <div><small>状态</small><span>{statusLabel(project.status)}</span></div>
        </div>
      </section>
    </div>

    {editing && <section className="panel pw-panel">
      <div className="editor-panel-heading">
        <div><b><Save size={14} /> 项目信息</b><small>改名会同步分集管线、质量审核、剪辑时间轴等按名称关联的历史记录</small></div>
      </div>
      <div className="pw-form">
        <label>项目名称<input className="form-input" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} /></label>
        <label>项目类型<select className="form-input" value={form.type} onChange={e => setForm({ ...form, type: e.target.value })}>
          <option>短剧</option><option>漫剧</option><option>视频</option>
        </select></label>
        <label>项目状态<select className="form-input" value={form.status} onChange={e => setForm({ ...form, status: e.target.value })}>
          <option value="planning">筹备中</option><option value="draft">筹备中（旧状态）</option><option value="active">制作中</option><option value="paused">已暂停</option><option value="done">已完成（旧状态）</option><option value="completed">已完成</option><option value="archived">已归档</option>
        </select></label>
        <label className="pw-form-wide">项目简介<textarea rows={3} value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} placeholder="一句话说明这个项目要做什么" /></label>
      </div>
      <div className="pw-form-actions">
        <button className="secondary-button" onClick={() => { setEditing(false); void load() }}>取消</button>
        <button className="primary-button" onClick={() => void save()} disabled={busy}><Save size={13} /> {busy ? '保存中…' : '保存'}</button>
      </div>
    </section>}

    {(detail.id_references.length > 0 || detail.archive_folders.length > 0) && <section className="panel pw-panel">
      <div className="editor-panel-heading">
        <div><b><AlertTriangle size={14} /> 关联与归档</b><small>删除项目前需要了解的引用情况（归档目录不会被自动删除）</small></div>
      </div>
      <div className="pw-refs">
        {detail.id_references.map(r => <span key={r.table + r.column}>{r.table}.{r.column}：<b>{r.rows}</b></span>)}
        {detail.archive_folders.map(f => <span key={f}>归档目录：<code>{f}</code></span>)}
      </div>
    </section>}
  </div>
}
