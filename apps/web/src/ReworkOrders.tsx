import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from './api'
import { useCurrentProject } from './currentProject'
import { AlertTriangle, Check, ClipboardList, LoaderCircle, ListChecks, UserRound } from 'lucide-react'

/**
 * 修改单（D5）：把四个来源的返工单读成一张能核对、能指派、能标帧的表。
 *
 * 模板修改单 9 列里有 2 列完全没有：检查项编号、责任人；时间码只到秒。
 * 真正的返工单还是 `tasks` 里那条 `manual_rework`（状态交给任务中心），
 * 这里只补「谁负责、对哪条标准、改哪一帧」，不另立一套工单状态。
 */
type Criteria = { code: string; title: string; pass_criteria: string; dimension: string; stage: string } | null
type Order = {
  task_id: string; seq: number | null; label: string; status: string; owner: string
  item_code: string; source: string; episode: string | number; shot_code: string; severity: string
  note: string; suggestion: string
  start_sec: number | null; end_sec: number | null
  start_frame: number | null; end_frame: number | null
  timecode: string; timecode_end: string; fps: number
  created_at: string; criteria?: Criteria
}
type Payload = {
  items: Order[]; count: number; fps: number
  summary: { total: number; unassigned: number; open: number; by_owner: { name: string; count: number }[] }
  owners: { name: string; count: number }[]
  empty_note: string
}
const STATUS_LABEL: Record<string, string> = {
  planned: '待处理', running: '处理中', succeeded: '已完成', failed: '失败', cancelled: '已取消',
}
const SEV_LABEL: Record<string, string> = { critical: '严重', high: '高', medium: '中', low: '低' }

export default function ReworkOrders() {
  const [project] = useCurrentProject()
  const pid = project?.id || ''
  const [data, setData] = useState<Payload | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [ownerFilter, setOwnerFilter] = useState('')
  const [onlyUnassigned, setOnlyUnassigned] = useState(false)
  const [checklist, setChecklist] = useState<{ code: string; title: string; stage: string }[]>([])
  // 每行的编辑缓冲：时间码与责任人都要能改一半再提交，不能一敲键就发请求。
  const [draft, setDraft] = useState<Record<string, { owner: string; start: string; end: string }>>({})

  const load = useCallback(() => {
    if (!pid) { setData(null); return }
    api<Payload>(`/api/v1/projects/${encodeURIComponent(pid)}/rework-orders`)
      .then(r => {
        setData(r)
        setDraft(prev => {
          const next: Record<string, { owner: string; start: string; end: string }> = {}
          for (const row of r.items) {
            next[row.task_id] = prev[row.task_id] || {
              owner: row.owner, start: row.timecode || '', end: row.timecode_end || '',
            }
          }
          return next
        })
        setError('')
      })
      .catch(e => setError(e instanceof Error ? e.message : '修改单读取失败'))
  }, [pid])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    api<{ items: any[] }>('/api/v1/quality/checklist')
      .then(r => setChecklist(r.items || [])).catch(() => { /* 清单不可用时只保留责任人编辑 */ })
  }, [])

  async function patch(order: Order, body: Record<string, unknown>, done: string) {
    setBusy(order.task_id); setError('')
    try {
      const r = await api<{ order: Order }>(
        `/api/v1/projects/${encodeURIComponent(pid)}/rework-orders/${encodeURIComponent(order.task_id)}`,
        { method: 'PATCH', body: JSON.stringify(body) })
      setData(prev => prev ? { ...prev, items: prev.items.map(x => x.task_id === r.order.task_id ? r.order : x) } : prev)
      setDraft(prev => ({ ...prev, [order.task_id]: {
        owner: r.order.owner, start: r.order.timecode || '', end: r.order.timecode_end || '' } }))
      setMessage(`${order.label || '修改单'}：${done}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '修改单没保存上')
    } finally { setBusy('') }
  }

  const rows = useMemo(() => {
    const all = data?.items || []
    return all.filter(r => !onlyUnassigned || !r.owner).filter(r => !ownerFilter || (r.owner || '未指派') === ownerFilter)
  }, [data, onlyUnassigned, ownerFilter])

  if (!project) {
    return <section className="panel rework-orders">
      <div className="rw-empty"><ClipboardList size={26}/><b>先选一个作品</b>
        <span>修改单按项目归集：选定作品后，这里会出现它的所有返工单（含质检清单、审片报告、连续性复核建的单）。</span>
        <Link className="outline-button" to="/workflow">去流程页选作品</Link>
      </div>
    </section>
  }

  const summary = data?.summary
  return <div className="page rework-orders-page">
    <div className="page-title"><div><div className="eyebrow">REWORK ORDERS</div><h1>修改单</h1>
      <p>{project.name} · 返工单从质检清单、审片报告、分段复核、连续性复核自动汇到这里；状态仍由任务中心推进。</p></div>
      <Link className="outline-button" to="/tasks"><ListChecks size={14}/> 任务中心</Link></div>

    <div className="stats-row">
      <div className="stat-card"><span>修改单</span><b>{summary?.total ?? 0}</b><small>本项目累计</small></div>
      <div className="stat-card"><span>待处理</span><b>{summary?.open ?? 0}</b><small>已建单未结</small></div>
      <div className="stat-card"><span>未指派</span><b>{summary?.unassigned ?? 0}</b><small>还没写责任人</small></div>
      <div className="stat-card"><span>帧率</span><b>{data?.fps ?? '—'}</b><small>时间码按项目规格换算</small></div>
    </div>

    <section className="panel rework-orders">
      <div className="rw-bar">
        <label>责任人
          <select value={ownerFilter} onChange={e => setOwnerFilter(e.target.value)}>
            <option value="">全部</option>
            {(data?.owners || []).map(o => <option key={o.name} value={o.name}>{o.name}（{o.count}）</option>)}
          </select>
        </label>
        <label className="rw-filter"><input type="checkbox" checked={onlyUnassigned} onChange={e => setOnlyUnassigned(e.target.checked)}/> 只看未指派</label>
        <span className="rw-count">{rows.length} / {data?.count ?? 0} 条</span>
      </div>

      {(error || message) && <div className={`analysis-message ${error ? 'warn' : 'ok'}`}>
        {error ? <AlertTriangle size={14}/> : <Check size={14}/>}<span>{error || message}</span></div>}

      {!data?.count
        ? <div className="rw-empty"><ClipboardList size={26}/><b>还没有修改单</b>
            <span>{data?.empty_note || '质检清单判「不通过」或审片报告里点「创建返工任务」时会自动建单。'}</span>
            <Link className="outline-button" to="/quality">去质检清单 →</Link></div>
        : <div className="rw-list">{rows.map(order => {
          const d = draft[order.task_id] || { owner: order.owner, start: order.timecode, end: order.timecode_end }
          const dirty = d.owner !== order.owner || d.start !== (order.timecode || '') || d.end !== (order.timecode_end || '')
          const full = checklist.find(c => c.code === order.item_code)
          return <article className={`rw-card ${order.status}`} key={order.task_id}>
            <div className="rw-card-head">
              <b className="rw-no">{order.label || 'RW'}</b>
              <span className={`rw-status ${order.status}`}>{STATUS_LABEL[order.status] || order.status}</span>
              {order.severity && <em className={`severity ${order.severity}`}>{SEV_LABEL[order.severity] || order.severity}</em>}
              <span className="rw-source">{order.source}</span>
              {order.episode !== '' && <span className="rw-meta">第 {order.episode} 集</span>}
              {order.shot_code && <span className="rw-meta">{order.shot_code}</span>}
              {order.timecode && <span className="rw-meta code">{order.timecode}{order.timecode_end ? ` → ${order.timecode_end}` : ''}</span>}
            </div>
            <p className="rw-note">{order.note || '（没有写问题描述）'}</p>
            {order.suggestion && order.suggestion !== order.note && <p className="rw-suggestion">修法：{order.suggestion}</p>}
            {full && <p className="rw-criteria"><span>对照标准</span><b>{full.code}</b> {full.title}</p>}
            {order.criteria?.pass_criteria && <p className="rw-criteria detail"><span>通过标准</span>{order.criteria.pass_criteria}</p>}

            <div className="rw-edit">
              <label><UserRound size={13}/> 责任人
                <input value={d.owner} maxLength={40} placeholder="填名字即算指派"
                  onChange={e => setDraft(prev => ({ ...prev, [order.task_id]: { ...d, owner: e.target.value } }))}/>
              </label>
              <label>检查项
                <select value={order.item_code} disabled={busy === order.task_id || !checklist.length}
                  onChange={e => patch(order, { item_code: e.target.value }, e.target.value ? `已挂到 ${e.target.value}` : '已取消编号')}>
                  {order.item_code ? <option value={order.item_code}>{order.item_code}</option> : <option value="">未挂编号</option>}
                  <optgroup label="06 代表镜头试拍">{checklist.filter(c => c.stage === 'trial').map(c => <option key={c.code} value={c.code}>{c.code} {c.title}</option>)}</optgroup>
                  <optgroup label="08 成片审看">{checklist.filter(c => c.stage === 'final').map(c => <option key={c.code} value={c.code}>{c.code} {c.title}</option>)}</optgroup>
                </select>
              </label>
              <label className="rw-tc">起点<input value={d.start} placeholder="00:00:42:07"
                onChange={e => setDraft(prev => ({ ...prev, [order.task_id]: { ...d, start: e.target.value } }))}/></label>
              <label className="rw-tc">终点<input value={d.end} placeholder="00:00:44:11"
                onChange={e => setDraft(prev => ({ ...prev, [order.task_id]: { ...d, end: e.target.value } }))}/></label>
              <button className="primary-button rw-save" disabled={!dirty || busy === order.task_id}
                onClick={() => patch(order, { owner: d.owner, start: d.start, end: d.end }, '责任人 / 时间码已更新')}>
                {busy === order.task_id ? <LoaderCircle size={13} className="spin"/> : null} 保存
              </button>
            </div>
            <p className="rw-foot">
              时间码按项目帧率 {order.fps || data?.fps} 换算，可写 <code>00:00:42:07</code> 或纯帧号 {order.start_frame ?? '—'}。
              这里只改指派与标注，状态请到<Link to="/tasks">任务中心</Link>推进。
            </p>
          </article>
        })}</div>}
    </section>
  </div>
}
