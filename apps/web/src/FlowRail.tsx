import { Link, useNavigate } from 'react-router-dom'
import { Check } from 'lucide-react'
import { useCurrentProject } from './currentProject'
import { useProjectFlow, type Stage } from './flow'

/**
 * 主流程横向条（方案 C 的核心）：全站唯一一处表达「我在第几步」的地方。
 *
 * 以前「第几步」分散在侧栏、首页九个阶段卡、流程页卡片和功能页细条四处，各说各的；
 * 这里合并成一条，放在工作区页和首页顶部，任何页面看同一份 /workflow 数据。
 *
 * 只读：不写进度、不推断证据。没有选项目时退化成一句提示，不占满一屏。
 */
export default function FlowRail({ note }: { note?: string }) {
  const [project] = useCurrentProject()
  const navigate = useNavigate()
  const { flow, failed } = useProjectFlow(project?.id)

  if (!project) {
    return <div className="flowrail-empty">
      <span>还没有选定作品：在右上角选一个「当前作品」，这里会显示它走到第几步。</span>
      <Link to="/projects">去选作品 →</Link>
    </div>
  }
  if (failed) return null
  if (!flow) return <div className="flowrail-empty loading">正在读取「{project.name}」的进度…</div>

  const current = flow.stages.find(s => s.key === flow.current_stage)
  const index = flow.stages.findIndex(s => s.key === flow.current_stage)

  function go(s: Stage) {
    if (s.key === 'create') { navigate(`/projects/${project!.id}`); return }
    navigate(s.path)
  }

  return <section className="flowrail" aria-label="作品主流程">
    <div className="flowrail-head">
      <b>{project.name}</b>
      <span>{current ? `第 ${index + 1}/${flow.stages.length} 步 · ${current.label}` : '进度未记录'}</span>
      <Link className="flowrail-more" to="/workflow">流程与进度备注 →</Link>
    </div>
    <div className="flowrail-steps">
      {flow.stages.map((s, i) => {
        const here = s.key === flow.current_stage
        const tag = s.stale ? '待复核' : s.key === flow.next_stage ? '下一个' : ''
        return <button
          key={s.key}
          type="button"
          className={`flowrail-step ${s.status}${here ? ' here' : ''}${s.stale ? ' stale' : ''}`}
          title={s.evidence || s.label}
          aria-current={here ? 'step' : undefined}
          onClick={() => go(s)}
        >
          <span className="line" aria-hidden="true" />
          <span className="dot">{s.status === 'done' ? <Check size={11}/> : i + 1}</span>
          <span className="lb">{s.label}{tag && <em>{tag}</em>}</span>
        </button>
      })}
    </div>
    {note && <p className="flowrail-note">{note}</p>}
  </section>
}
