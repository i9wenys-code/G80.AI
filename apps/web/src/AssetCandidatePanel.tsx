import { useCallback, useEffect, useState } from 'react'
import { ChevronDown, ChevronRight, CircleCheck, Cloud, Cpu, FileSearch, Mic2, RefreshCw, ShieldAlert, Sparkles } from 'lucide-react'
import { api } from './api'
import { useCurrentProject } from './currentProject'

/**
 * 流程第 04 步：剧本资产信息提取 + 本地/云端分流建议。
 *
 * 只把「正文里真的出现了什么」摆出来，不替人决定要不要建资产：
 * 说话人与场次头来自剧本格式，道具与风格来自词表，音色按主要角色推导，每条都带一句正文依据。
 * 每条还打五类标签（重要级 / 复杂度 / 一致性 / 隐私 / 批量），并按流程图 Q1→Q2→Q3 给出
 * 「建议本地」还是「建议云端」——只是方向，真正在哪出图由人在生成面板里选。
 * 已经存在的同名资产会标出来，建立时自动跳过，不会堆副本。
 */

type Kind = 'character' | 'scene' | 'prop' | 'style' | 'audio'
type Route = 'local' | 'cloud'
type Candidate = {
  kind: Kind; name: string; mentions: number; episodes: number[]; evidence: string; detail: string
  importance: string; consistency: string; complexity: string; privacy: boolean; batch: string
  route: Route; route_reason: string
  source: string
  existing: { id: string; code: string; status: string; asset_type: string } | null
}
type Result = {
  episodes: { episode_no: number; title: string; chars: number }[]
  counts: { character: number; scene: number; prop: number; style: number; audio: number; matched: number; total: number }
  routes: { local: number; cloud: number }
  registry: { local_ready: string[]; cloud_ready: string[]; cloud_enabled: string[]; notes: string[] }
  items: Candidate[]
  audio_notes: { label: string; text: string; episodes: number[]; evidence: string }[]
  analysis: { model: string; created_at: string; characters: number } | null
  privacy: { term: string; count: number; evidence: string }[]
  notes: string[]
}

const GROUPS: { kind: Kind; label: string; hint: string }[] = [
  { kind: 'character', label: '角色', hint: '「名字：台词」的说话人，加上动作行里写到的已有角色' },
  { kind: 'scene', label: '场景', hint: '场次头 `1-1 日 内 公司会议室`，拆出地点与日夜内外' },
  { kind: 'prop', label: '道具', hint: '内置词表匹配，长词优先；宁缺勿滥，要人核' },
  { kind: 'style', label: '视听风格', hint: '只认明写的「风格：/影调：/色调：」与色温光线词，运镜不进资产' },
  { kind: 'audio', label: '音色 / 配乐', hint: '明写的「配乐：/音色：」，加上按主要角色推导的音色' },
]

export default function AssetCandidatePanel({ onCreated }: { onCreated?: () => void }) {
  const [project] = useCurrentProject()
  const [open, setOpen] = useState(false)
  const [data, setData] = useState<Result | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [routeFilter, setRouteFilter] = useState<'all' | Route>('all')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  const keyOf = (item: Candidate) => `${item.kind}:${item.name}`

  const load = useCallback(() => {
    if (!project?.id) { setData(null); return }
    setBusy(true); setError('')
    api<Result>(`/api/v1/projects/${encodeURIComponent(project.id)}/asset-candidates`)
      .then(d => { setData(d); setPicked(p => new Set([...p].filter(k => d.items.some(i => keyOf(i) === k && !i.existing)))) })
      .catch(e => setError(e instanceof Error ? e.message : '读取提取结果失败'))
      .finally(() => setBusy(false))
  }, [project?.id])

  useEffect(() => { setData(null); setPicked(new Set()); setMessage(''); if (open) load() }, [project?.id, open, load])

  async function create() {
    if (!project?.id || !data) return
    const items = data.items.filter(i => picked.has(keyOf(i)) && !i.existing)
    if (!items.length) { setMessage('先勾选要建立的候选。'); return }
    setBusy(true); setError(''); setMessage('')
    try {
      const r = await api<{ created: { name: string; code: string }[]; skipped: { name: string; reason: string }[]; message: string }>(
        `/api/v1/projects/${encodeURIComponent(project.id)}/asset-candidates/create`,
        {
          method: 'POST',
          body: JSON.stringify({
            items: items.map(i => ({ kind: i.kind, name: i.name, route: i.route, reason: i.route_reason })),
          }),
        },
      )
      setMessage(`${r.message} 编号：${r.created.map(c => `${c.code} ${c.name}`).join('、') || '无'}` +
        (r.skipped.length ? ` 跳过 ${r.skipped.length} 条：${r.skipped.map(s => s.name).join('、')}` : ''))
      setPicked(new Set())
      load()
      onCreated?.()
    } catch (e) { setError(e instanceof Error ? e.message : '建立资产失败') }
    finally { setBusy(false) }
  }

  if (!project) return null
  const pickable = data ? data.items.filter(i => !i.existing) : []

  if (!open) {
    return <div className="panel pf-section candidate-fold">
      <button className="outline-button" onClick={() => setOpen(true)}>
        <ChevronRight size={14}/> 第 04 步 · 从剧本提取资产信息
      </button>
      <span className="muted">剧本定稿后跑一遍：角色、场景、道具、风格、音色各有多少，各该走本地还是云端；只读，选中的才建。</span>
    </div>
  }

  return <section className="panel pf-section candidate-panel">
    <div className="panel-heading">
      <div>
        <h3><FileSearch size={16}/> 第 04 步 · 剧本资产信息提取</h3>
        <p>从已保存的分集正文里抽候选，并给每条打重要级 / 复杂度 / 一致性 / 隐私 / 批量五类标签。
          分流建议按流程图 Q1 隐私 → Q2 重要级 → Q3 复杂度逐层判断，只是方向；不调用模型，不写库，建立资产要你勾选。</p>
      </div>
      <div className="toolbar-row">
        <button className="outline-button" onClick={() => load()} disabled={busy}><RefreshCw size={14}/> {busy ? '读取中' : '重新提取'}</button>
        <button className="outline-button" onClick={() => setOpen(false)}>收起 <ChevronDown size={14}/></button>
      </div>
    </div>

    {(error || message) && <div className={`analysis-message ${error ? 'warn' : ''}`} onClick={() => { setError(''); setMessage('') }}>{error || message}</div>}

    {!data ? <p role="status">{busy ? '正在读分集正文…' : '还没有读取。'}</p> : <>
      <div className="candidate-summary">
        {data.episodes.length
          ? <span>{data.episodes.map(e => `第${e.episode_no}集 ${e.chars} 字`).join(' · ')}</span>
          : <span>还没有分集正文</span>}
        <span>角色 {data.counts.character} · 场景 {data.counts.scene} · 道具 {data.counts.prop} · 风格 {data.counts.style} · 音频 {data.counts.audio}</span>
        {data.counts.matched > 0 && <span><CircleCheck size={13}/> 已有同名资产 {data.counts.matched}</span>}
        {data.analysis && <span><Sparkles size={13}/> 已用 AI 分析补 {data.analysis.characters} 个角色的身份</span>}
      </div>

      <div className="candidate-route-bar">
        <button className={routeFilter === 'all' ? 'active' : ''} onClick={() => setRouteFilter('all')}>全部 {data.counts.total}</button>
        <button className={routeFilter === 'cloud' ? 'active' : ''} onClick={() => setRouteFilter('cloud')}><Cloud size={13}/> 建议云端 {data.routes.cloud}</button>
        <button className={routeFilter === 'local' ? 'active' : ''} onClick={() => setRouteFilter('local')}><Cpu size={13}/> 建议本地 {data.routes.local}</button>
        <span className="muted">按流程图 Q1→Q2→Q3 算出的方向，不改模型配置</span>
      </div>

      {data.registry.notes.length > 0 && <div className="analysis-message candidate-registry">
        <b>生成池现状</b>{data.registry.notes.map(n => <span key={n}>{n}</span>)}
      </div>}

      {data.items.length === 0
        ? <div className="empty-state compact"><FileSearch size={26}/><b>正文里还没提到可建资产的条目</b><span>先在「导入与整理」里把剧本写进分集正文，再回来提取。</span></div>
        : GROUPS.map(g => {
          const rows = data.items.filter(i => i.kind === g.kind && (routeFilter === 'all' || i.route === routeFilter))
          if (!rows.length) return null
          return <div className="candidate-group" key={g.kind}>
            <div className="candidate-group-head"><b>{g.label} <em>{rows.length}</em></b><small>{g.hint}</small></div>
            {rows.map(item => {
              const key = keyOf(item)
              const on = picked.has(key)
              return <label key={key} className={`candidate-row ${item.existing ? 'exists' : ''} ${on ? 'picked' : ''}`}>
                <input type="checkbox" checked={on} disabled={!!item.existing || busy}
                  onChange={e => setPicked(prev => { const next = new Set(prev); if (e.target.checked) next.add(key); else next.delete(key); return next })} />
                <b>{item.name}</b>
                <span className={`candidate-route ${item.route}`} title={item.route_reason}>
                  {item.route === 'cloud' ? <Cloud size={12}/> : <Cpu size={12}/>} {item.route === 'cloud' ? '云端' : '本地'}
                </span>
                <span className="candidate-tags">
                  <i>{item.importance}</i>
                  <i>复杂度 {item.complexity}</i>
                  <i>一致性 {item.consistency}</i>
                  <i>{item.batch}</i>
                  {item.privacy && <i className="warn"><ShieldAlert size={11}/> 敏感</i>}
                </span>
                <span className="candidate-meta">出现 {item.mentions} 次 · 第 {item.episodes.join('、')} 集</span>
                {item.detail && <span className="candidate-detail">{item.detail}</span>}
                {item.existing
                  ? <em className="candidate-badge">已有：{item.existing.code || '无编号'} · {item.existing.status === 'locked' ? '已锁定' : item.existing.status === 'draft' ? '草稿' : '已确认'}</em>
                  : <small className="candidate-evidence" title={`${item.route_reason}｜来源：${item.source}`}>“{item.evidence || item.source}”</small>}
              </label>
            })}
          </div>
        })}

      {routeFilter !== 'all' && !data.items.some(i => i.route === routeFilter) && <p className="muted">这一档没有条目，切回「全部」看看。</p>}

      {data.audio_notes.length > 0 && <div className="candidate-group candidate-audio-notes">
        <div className="candidate-group-head"><b><Mic2 size={13}/> 声音设计提示 <em>{data.audio_notes.length}</em></b><small>「（声音设计）」这类现场提示不是资产，写配乐时参考</small></div>
        {data.audio_notes.map(note => <p key={note.text}><b>{note.label}</b> {note.text} <small>第 {note.episodes.join('、')} 集</small></p>)}
      </div>}

      {data.privacy.length > 0 && <div className="analysis-message warn">
        <b>隐私与合规自查</b>：正文里出现了 {data.privacy.map(p => `${p.term}（${p.count} 处）`).join('、')}。
        这些素材要不要上云，按流程图的 Q1 先判断；标「敏感」的条目会被建议强制本地，但本地/云端最终在生成时才决定。
      </div>}

      <div className="pf-row">
        <button className="primary-button" disabled={busy || !picked.size} onClick={() => void create()}>
          建立选中资产（{picked.size}）
        </button>
        <button className="outline-button" disabled={busy || !pickable.length} onClick={() => setPicked(new Set(pickable.filter(i => routeFilter === 'all' || i.route === routeFilter).map(keyOf)))}>全选当前列表</button>
        <button className="outline-button" disabled={busy || !picked.size} onClick={() => setPicked(new Set())}>清空选择</button>
        <span className="muted">建立的只是空壳卡（名称/类型/一句来源），设定与定妆图仍要在下面补；音频资产没有定妆图。</span>
      </div>
      {data.notes.map(note => <p className="muted" key={note}>{note}</p>)}
    </>}
  </section>
}
