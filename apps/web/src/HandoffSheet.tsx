import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from './api'
import { useCurrentProject } from './currentProject'
import { AlertTriangle, Check, CheckCircle2, CircleDashed, Download, FileSignature, LoaderCircle, Printer, RefreshCw, Table2 } from 'lucide-react'

/**
 * 交接确认单（D6）：把交付前该核对的证据排成一张纸，末尾留三级签字。
 *
 * 它不是新的状态，也不改任何东西：台账、导演卡、分镜、质检清单、修改单、交付版本
 * 都还是各自那一份，这里只负责汇总、如实标「未完成」、并留出签字的空白。
 * 系统不代签——这一点写在单据正文里，避免导出后被当成验收结论。
 */
type Check = { key: string; label: string; status: 'ok' | 'warn' | 'missing'; label_text: string; detail: string; hint: string }
type QcBlock = { stage: string; total: number; decided: number; pass: number; fail: number; na: number; pending: string[]; fails: { code: string; shot_code: string; episode: string; note: string; task_id: string | null }[] }
type Order = { label: string; owner: string; item_code: string; shot_code: string; episode: string | number; status: string; timecode: string; note: string }
/** 交付清单的一行：每个资产用哪张图、审到哪一步。和导出的 CSV 同一份数据。 */
type AssetRow = {
  asset_id: string; name: string; type: string; code: string; status: string; version: number
  current_url: string; images: number; pending: number; approved: number; locked: number
  owner: string; shared: boolean
}
type Sheet = {
  project: { id: string; name: string; type: string; description: string }
  scope: { episode_no: number | null; episode_title: string; label: string; episode_count: number }
  spec: { aspect_ratio: string; width: number; height: number; fps: number; target_duration_sec: number; saved: boolean }
  release: { version: string; sha256: string; created_at: string; file_count: number; episode_numbers: number[] } | null
  checks: Check[]
  blockers: Check[]
  warnings: Check[]
  qc: Record<string, QcBlock>
  assets: { total: number; locked: number; characters: number; with_figure: number }
  asset_rows?: AssetRow[]
  rework: { total: number; unassigned: number; open: number; items: Order[] }
  signatures: { level: string; party: string; role: string; name: string; date: string; signature: string }[]
  generated_at: string
  notice: string
  filename: string
}

const ICON = { ok: CheckCircle2, warn: AlertTriangle, missing: CircleDashed }
const STATE_CLASS = { ok: 'ok', warn: 'warn', missing: 'missing' }

export default function HandoffSheet() {
  const [project] = useCurrentProject()
  const pid = project?.id || ''
  const [data, setData] = useState<Sheet | null>(null)
  const [releases, setReleases] = useState<{ id: string; version: string; status: string }[]>([])
  const [episode, setEpisode] = useState('')
  const [version, setVersion] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useMemo(() => async () => {
    if (!pid) { setData(null); return }
    setBusy(true); setError('')
    const query = new URLSearchParams()
    if (episode) query.set('episode_no', episode)
    if (version) query.set('version', version)
    const suffix = query.toString() ? '?' + query.toString() : ''
    try {
      setData(await api<Sheet>(`/api/v1/projects/${encodeURIComponent(pid)}/handoff${suffix}`))
    } catch (e) {
      setData(null)
      setError(e instanceof Error ? e.message : '确认单读取失败')
    } finally { setBusy(false) }
  }, [pid, episode, version])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!pid) { setReleases([]); return }
    api<{ releases: { id: string; version: string; status: string }[] }>(`/api/v1/projects/${encodeURIComponent(pid)}/files`)
      .then(r => setReleases((r.releases || []).filter(x => x.status === 'ready')))
      .catch(() => setReleases([]))
  }, [pid])

  const querySuffix = useMemo(() => {
    const query = new URLSearchParams()
    if (episode) query.set('episode_no', episode)
    if (version) query.set('version', version)
    return query.toString() ? '?' + query.toString() : ''
  }, [episode, version])

  const downloadUrl = useMemo(() => pid
    ? apiUrl(`/api/v1/projects/${encodeURIComponent(pid)}/handoff/sheet.md${querySuffix}`) : '',
    [pid, querySuffix])
  // 资产清单单独一发：确认单给签字的人看，清单给做表的人核，同一个范围和版本。
  const csvUrl = useMemo(() => pid
    ? apiUrl(`/api/v1/projects/${encodeURIComponent(pid)}/handoff/assets.csv${querySuffix}`) : '',
    [pid, querySuffix])

  if (!project) {
    return <section className="panel handoff-page">
      <div className="ho-empty"><FileSignature size={26}/><b>先选一个作品</b>
        <span>确认单按项目生成：选定作品后，这里汇总它的资产锁定、导演卡、分镜、质检与修改单状态。</span>
        <Link className="outline-button" to="/workflow">去流程页选作品</Link></div>
    </section>
  }

  return <div className="page handoff-page">
    <div className="page-title"><div><div className="eyebrow">HANDOFF SHEET</div><h1>交接确认单</h1>
      <p>{project.name} · 交付前该核对的证据排成一页，末尾留三级签字栏。未完成的项会如实列出，不会因为导出就变成通过。</p></div>
      <Link className="outline-button" to="/publish"><FileSignature size={14}/> 交付版本</Link></div>

    <div className="ho-bar panel">
      <label>范围
        <select value={episode} onChange={e => setEpisode(e.target.value)}>
          <option value="">全项目</option>
          {Array.from({ length: Math.max(data?.scope.episode_count || 0, 1) }, (_, i) => i + 1).map(n =>
            <option key={n} value={n}>第 {String(n).padStart(2, '0')} 集</option>)}
        </select>
      </label>
      <label>交付版本
        <select value={version} onChange={e => setVersion(e.target.value)}>
          <option value="">最新已完成版本</option>
          {releases.map(r => <option key={r.id} value={r.version}>{r.version}</option>)}
        </select>
      </label>
      <button className="outline-button" onClick={load} disabled={busy}>{busy ? <LoaderCircle size={13} className="spin"/> : <RefreshCw size={13}/>} 重新汇总</button>
      <span className="ho-spacer"/>
      {data
        ? <a className="primary-button" href={downloadUrl} download><Download size={14}/> 导出 Markdown</a>
        : <button className="primary-button" disabled><Download size={14}/> 导出 Markdown</button>}
      {data
        ? <a className="outline-button" href={csvUrl} download><Table2 size={14}/> 导出资产清单 CSV</a>
        : <button className="outline-button" disabled><Table2 size={14}/> 导出资产清单 CSV</button>}
      <button className="outline-button" onClick={() => window.print()} disabled={!data}><Printer size={14}/> 打印</button>
    </div>

    {error && <div className="analysis-message warn"><AlertTriangle size={14}/><span>{error}</span></div>}

    {!data ? (busy ? <section className="panel ho-empty"><LoaderCircle size={22} className="spin"/><b>正在汇总</b><span>读取资产、导演卡、分镜、质检与修改单记录。</span></section>
      : <section className="panel ho-empty"><FileSignature size={24}/><b>还没有可汇总的内容</b><span>先保存分集与资产，再回来生成确认单。</span></section>)
      : <SheetBody data={data}/>}
  </div>
}

function apiUrl(path: string) {
  const base = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '')
  return base + path
}

function SheetBody({ data }: { data: Sheet }) {
  const release = data.release
  const spec = data.spec
  // 旧后端没有 asset_rows：整张资产表不显示，确认单其余部分照常可用。
  const rows = data.asset_rows ?? []
  return <div className="ho-sheet">
    <header className="ho-head">
      <div><div className="eyebrow">DELIVERY HANDOFF</div><h2>交付交接确认单 · {data.project.name}</h2>
        <p>{data.notice}</p></div>
      <div className="ho-meta">
        <span>生成时间<b>{data.generated_at.replace('T', ' ').slice(0, 19)}</b></span>
        <span>范围<b>{data.scope.label}</b></span>
        <span>版本<b>{release?.version || '未生成'}</b></span>
      </div>
    </header>

    <section className="ho-block">
      <h3>一、交付基础信息</h3>
      <dl className="ho-facts">
        <div><dt>项目编号</dt><dd className="code">{data.project.id}</dd></div>
        <div><dt>类型</dt><dd>{data.project.type || '未填写'}</dd></div>
        <div><dt>范围</dt><dd>{data.scope.label}{data.scope.episode_title && !data.scope.label.includes(data.scope.episode_title) ? ` · ${data.scope.episode_title}` : ''}（共 {data.scope.episode_count} 集）</dd></div>
        <div><dt>交付版本</dt><dd>{release ? <>{release.version} · {release.file_count} 个文件</> : '未生成'}</dd></div>
        <div className="wide"><dt>SHA256</dt><dd className="code">{release?.sha256 || '—'}</dd></div>
        <div className="wide"><dt>出片规格</dt><dd>{spec.aspect_ratio} · {spec.width}×{spec.height} · {spec.fps}fps
          {spec.target_duration_sec > 0 ? ` · 目标 ${Math.round(spec.target_duration_sec)} 秒` : ''}
          <em className="ho-muted">{spec.saved ? '（项目参数）' : '（默认值，未单独设置）'}</em></dd></div>
        <div><dt>资产</dt><dd>{data.assets.locked} / {data.assets.total} 已锁定</dd></div>
        <div><dt>定妆图</dt><dd>{data.assets.with_figure} / {data.assets.characters} 个角色</dd></div>
      </dl>
    </section>

    <section className="ho-block">
      <h3>二、交付前核对</h3>
      <p className="ho-hint">勾选状态来自系统记录。未勾选的项请人工补齐，或在第三节写明处理意见。</p>
      <ul className="ho-checks">
        {data.checks.map(c => {
          const Icon = ICON[c.status]
          return <li key={c.key} className={STATE_CLASS[c.status]}>
            <span className={`ho-box ${c.status === 'ok' ? 'checked' : ''}`}>{c.status === 'ok' ? <Check size={12}/> : null}</span>
            <Icon size={14} className="ho-icon"/>
            <div><b>{c.label}</b><small>{c.detail}</small></div>
            <em className={`ho-tag ${c.status}`}>{c.label_text}</em>
          </li>
        })}
      </ul>
    </section>

    <section className="ho-block">
      <h3>三、未完成项与待补项</h3>
      {!data.blockers.length && !data.warnings.length
        ? <p className="ho-none">无。所有核对项均已完成。</p>
        : <ul className="ho-issues">
            {data.blockers.map(c => <li key={'b-' + c.key} className="missing"><b>未完成</b> {c.label}：{c.detail}{c.hint && <em>（{c.hint}）</em>}</li>)}
            {data.warnings.map(c => <li key={'w-' + c.key} className="warn"><b>待补</b> {c.label}：{c.detail}{c.hint && <em>（{c.hint}）</em>}</li>)}
          </ul>}
      <p className="ho-hint">处理意见：</p>
      <div className="ho-lines"/><div className="ho-lines"/><div className="ho-lines"/>
    </section>

    <section className="ho-block">
      <h3>四、质检与修改单明细</h3>
      <div className="ho-qc">
        {(['trial', 'final'] as const).map(stage => {
          const block = data.qc[stage]
          if (!block) return null
          return <div key={stage} className="ho-qc-block">
            <p><b>{stage === 'trial' ? '06 代表镜头试拍' : '08 成片审看'}</b>：共 {block.total} 项，已判 {block.decided} 项，
              通过 {block.pass}、不通过 {block.fail}、不适用 {block.na}。</p>
            {block.fails.length > 0 && <table className="ho-table">
              <thead><tr><th>编号</th><th>镜头</th><th>分集</th><th>问题</th><th>返工单</th></tr></thead>
              <tbody>{block.fails.map((f, i) => <tr key={i}>
                <td className="code">{f.code}</td><td>{f.shot_code || '—'}</td><td>{f.episode || '—'}</td>
                <td>{f.note || '—'}</td><td className="code">{f.task_id ? String(f.task_id).slice(0, 8) : '未建单'}</td>
              </tr>)}</tbody></table>}
          </div>
        })}
      </div>

      {rows.length > 0 && <>
        <p><b>资产清单</b>：共 {rows.length} 个资产。当前图、审核数与导出的 CSV 同源。</p>
        <table className="ho-table ho-assets">
          <thead><tr><th>名称</th><th>类型</th><th>编号</th><th>状态</th><th>版本</th>
            <th>当前图</th><th>图片</th><th>待审核</th><th>已通过</th><th>已锁定</th></tr></thead>
          <tbody>{rows.map(row => <tr key={row.asset_id}>
            <td>
              {/* 核对时看到哪个资产不对，点名字直接进它的档案，不用再去资产库翻。 */}
              <Link className="ho-asset-link" to={`/assets?asset=${encodeURIComponent(row.asset_id)}`}>{row.name}</Link>
              {row.shared && <em className="ho-shared">共享 · {row.owner}</em>}
            </td>
            <td>{row.type}</td><td className="code">{row.code || '—'}</td>
            <td>{row.status}</td><td>v{row.version}</td>
            <td className="code ho-cover-cell" title={row.current_url}>{row.current_url || '—'}</td>
            <td className={row.images ? '' : 'ho-zero'}>{row.images}</td>
            <td className={row.pending ? 'ho-pending' : 'ho-zero'}>{row.pending}</td>
            <td>{row.approved}</td><td>{row.locked}</td>
          </tr>)}</tbody>
        </table>
      </>}

      {data.rework.total ? <>
        <p><b>修改单</b>：共 {data.rework.total} 张，未指派 {data.rework.unassigned} 张，待处理 {data.rework.open} 张。</p>
        <table className="ho-table">
          <thead><tr><th>编号</th><th>责任人</th><th>检查项</th><th>集</th><th>镜头</th><th>时间码</th><th>状态</th><th>问题</th></tr></thead>
          <tbody>{data.rework.items.map((o, i) => <tr key={i}>
            <td className="code">{o.label || '—'}</td><td>{o.owner || '未指派'}</td>
            <td className="code">{o.item_code || '—'}</td><td>{o.episode === '' ? '—' : o.episode}</td>
            <td>{o.shot_code || '—'}</td><td className="code">{o.timecode || '—'}</td>
            <td>{o.status}</td><td>{o.note || '—'}</td>
          </tr>)}</tbody></table>
      </> : <p className="ho-none">修改单：无。</p>}
    </section>

    <section className="ho-block">
      <h3>五、三级签字</h3>
      <table className="ho-table ho-sign">
        <thead><tr><th>级别</th><th>签署方</th><th>角色</th><th>姓名</th><th>日期</th><th>签字</th></tr></thead>
        <tbody>{data.signatures.map(s => <tr key={s.level}>
          <td>{s.level}</td><td>{s.party}</td><td>{s.role}</td><td/><td/><td/>
        </tr>)}</tbody>
      </table>
      <p className="ho-hint">签字前请逐项核对第二节；若有未完成项，请在第三节写明处理意见与放行条件。</p>
      <p className="ho-order">签字顺序：制作方确认内容与参数 → 质量审核确认清单与修改单 → 接收方确认版本与交付范围。</p>
    </section>
  </div>
}
