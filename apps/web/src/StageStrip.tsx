import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from './api'
import { useCurrentProject } from './currentProject'
import { ChevronRight, CircleAlert, CircleCheck, CircleDot } from 'lucide-react'

/**
 * 功能页顶部的「当前阶段」细条（C1）。
 *
 * 流程页知道你在第几步，功能页原来完全不知道流程存在——用户从分镜页直接跳进来，
 * 既看不出上游有没有东西，也不知道做完该去哪。这里只读 `/workflow` 已有的
 * evidence/status，不新增任何判定：证据数量不等于质量验收。
 */
export type StageKey = 'create' | 'import' | 'script' | 'extract' | 'assets' | 'boards' | 'trial' | 'production' | 'edit' | 'release'

type Stage = {
  key: StageKey; label: string; path: string; status: 'todo' | 'doing' | 'done'
  notes: string; stale: boolean; evidence: string; revision: number
}
type Flow = { stages: Stage[]; current_stage: string; next_stage: string | null }

// 同一个项目在多个页面间来回切时不必反复请求；但保存进度后要能刷新，所以带 20 秒 TTL。
const cache = new Map<string, { at: number; data: Flow }>()
const TTL = 20_000

function load(projectId: string): Promise<Flow> {
  const hit = cache.get(projectId)
  if (hit && Date.now() - hit.at < TTL) return Promise.resolve(hit.data)
  return api<Flow>(`/api/v1/projects/${encodeURIComponent(projectId)}/workflow`).then(data => {
    cache.set(projectId, { at: Date.now(), data })
    return data
  })
}

const STATUS_LABEL: Record<string, string> = { todo: '未开始', doing: '进行中', done: '已完成' }

export default function StageStrip({ stage, hint }: { stage: StageKey; hint?: string }) {
  const [project] = useCurrentProject()
  const [flow, setFlow] = useState<Flow | null>(cache.get(project?.id || '')?.data ?? null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setFailed(false)
    if (!project?.id) { setFlow(null); return }
    setFlow(cache.get(project.id)?.data ?? null)
    load(project.id).then(d => { if (alive) setFlow(d) }).catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [project?.id])

  if (!project) {
    return <div className="stage-strip empty">
      <span>还没有选定作品：先在顶栏选「当前作品」，本页的保存都会挂到那个作品下。</span>
      <Link to="/projects">去选作品</Link>
    </div>
  }
  if (failed) return null // 后端没起来时不占地方，页面本身会提示连接状态
  if (!flow) return null

  const index = flow.stages.findIndex(s => s.key === stage)
  if (index < 0) return null
  const here = flow.stages[index]
  const prev = index > 0 ? flow.stages[index - 1] : null
  const next = index < flow.stages.length - 1 ? flow.stages[index + 1] : null
  const Icon = here.status === 'done' ? CircleCheck : here.status === 'doing' ? CircleDot : CircleAlert

  return <div className={`stage-strip ${here.status}${here.stale ? ' stale' : ''}`}>
    <div className="stage-strip-where">
      <Icon size={13} />
      <b>第 {index + 1}/{flow.stages.length} 步 · {here.label}</b>
      <span className="stage-strip-status">{here.stale ? '上游有变化，待复核' : STATUS_LABEL[here.status] ?? here.status}</span>
    </div>
    <div className="stage-strip-evidence" title={here.evidence}>本阶段已有：{here.evidence}</div>
    <div className="stage-strip-nav">
      {prev && <Link to={prev.path} title={prev.evidence}>← {prev.label}</Link>}
      {next && <Link className="next" to={next.path}>{next.label} <ChevronRight size={12} /></Link>}
      <Link to="/workflow" className="flow">流程页</Link>
    </div>
    {hint && <div className="stage-strip-hint">{hint}</div>}
  </div>
}
