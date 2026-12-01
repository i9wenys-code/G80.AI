import { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import { useCurrentProject } from './currentProject'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, ClipboardCheck, LoaderCircle, Wrench } from 'lucide-react'

/**
 * 质检清单（D3）：24 个检查项逐项打勾。
 *
 * 为什么要有这一块：原来的审片结果是自由文本 + UUID，「镜头 3 有点糊」这种话
 * 对不上任何一条通过标准，修没修也只能靠人记。这里每一项都有固定编号、通过标准、
 * 常见翻车点；判「不通过」要写一句问题描述，写完可以直接建返工单，
 * 工单里带着编号和这条标准，改的人知道对什么改。
 */
type Stage = 'trial' | 'final'
type Verdict = 'pass' | 'fail' | 'na'
type Item = {
  code: string; stage: Stage; dimension: string; title: string; pass_criteria: string
  pitfalls: string[]; severity: string; applies_to: 'shot' | 'episode'
}
type Row = {
  id: string; item_code: string; episode: string; shot_uid: string; shot_code: string
  verdict: Verdict; note: string; task_id?: string | null; updated_at?: string
}
type Shot = { uid: string; code: string; label: string; episode: string }

const STAGE_TABS: { id: Stage; label: string; hint: string }[] = [
  { id: 'trial', label: '06 代表镜头试拍', hint: '十项：脸、服装、画风、光线、字幕、画幅、动作、运镜、表演、导演签字' },
  { id: 'final', label: '08 成片审看', hint: '十四项：跨镜连贯、细节穿帮、剪辑节奏、音画字幕' },
]
const VERDICT_LABEL: Record<Verdict, string> = { pass: '通过', fail: '不通过', na: '不适用' }
const SEVERITY_LABEL: Record<string, string> = { critical: '严重', high: '高', medium: '中', low: '低' }

export default function QcChecklist() {
  const [project] = useCurrentProject()
  const pid = project?.id || ''
  const [stage, setStage] = useState<Stage>('final')
  const [items, setItems] = useState<Item[]>([])
  const [rows, setRows] = useState<Row[]>([])
  const [shots, setShots] = useState<Shot[]>([])
  const [shotUid, setShotUid] = useState('')
  const [shotCode, setShotCode] = useState('')
  const [episode, setEpisode] = useState('第一集')
  const [onlyPending, setOnlyPending] = useState(false)
  const [failing, setFailing] = useState('')
  const [noteDraft, setNoteDraft] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  // 清单本体与项目无关，只读一次。
  useEffect(() => {
    let alive = true
    api<{ items: Item[] }>('/api/v1/quality/checklist')
      .then(r => { if (alive) setItems(r.items || []) })
      .catch(e => { if (alive) setError(e instanceof Error ? e.message : '质检清单读取失败') })
    return () => { alive = false }
  }, [])

  // 分镜里的镜头：判「按镜头」的项要能选是哪一镜，不然结果挂不上。
  useEffect(() => {
    if (!pid) { setShots([]); return }
    let alive = true
    api<{ items: { id: string }[] }>(`/api/v1/storyboards?project_id=${encodeURIComponent(pid)}`)
      .then(r => {
        const board = (r.items || [])[0]
        return board
          ? api<{ board: { payload?: { episodes?: any[] } } }>(`/api/v1/storyboards/${encodeURIComponent(board.id)}`)
          : Promise.resolve(null)
      })
      .then(data => {
        if (!alive) return
        const list: Shot[] = []
        ;(data?.board?.payload?.episodes || []).forEach((ep: any, ei: number) => {
          ;(ep?.shots || []).forEach((s: any, si: number) => {
            const code = `E${ei + 1}-S${String(si + 1).padStart(3, '0')}`
            list.push({
              uid: String(s?.id || ''), code,
              label: `${code} ${String(s?.description || s?.scene || '').slice(0, 26)}`,
              episode: String(ep?.title || `第${ei + 1}集`),
            })
          })
        })
        setShots(list)
        if (list[0]) { setShotUid(list[0].uid); setShotCode(list[0].code); setEpisode(list[0].episode) }
      })
      .catch(() => { if (alive) setShots([]) })
    return () => { alive = false }
  }, [pid])

  // 判定结果：按项目 + 阶段取，切镜头时直接换出这一镜的判定。
  const reload = () => {
    if (!pid) { setRows([]); return }
    api<{ items: Row[] }>(`/api/v1/quality/checklist/results?project_id=${encodeURIComponent(pid)}&stage=${stage}`)
      .then(r => setRows(r.items || []))
      .catch(e => setError(e instanceof Error ? e.message : '判定记录读取失败'))
  }
  useEffect(() => { setRows([]); reload() }, [pid, stage])

  function resultFor(item: Item): Row | undefined {
    const own = rows.filter(r => r.item_code === item.code)
    if (item.applies_to === 'episode') return own.find(r => r.episode === episode) || own[0]
    if (shotUid) return own.find(r => r.shot_uid === shotUid)
    if (shotCode) return own.find(r => !r.shot_uid && r.shot_code === shotCode)
    return undefined
  }

  const needsShot = (item: Item) => item.applies_to === 'shot' && !shotUid && !shotCode

  async function save(item: Item, verdict: Verdict, note: string) {
    if (!pid) { setError('请先在上方选择作品。'); return }
    if (verdict === 'fail' && !note.trim()) { setError('判「不通过」需要写一句问题描述。'); return }
    setBusy(item.code); setError('')
    try {
      const r = await api<{ result: Row }>('/api/v1/quality/checklist/results', {
        method: 'PUT',
        body: JSON.stringify({
          project_id: pid, item_code: item.code, verdict, note,
          episode,
          shot_uid: item.applies_to === 'episode' ? '' : shotUid,
          shot_code: item.applies_to === 'episode' ? '' : shotCode,
        }),
      })
      setRows(prev => [r.result, ...prev.filter(x => x.id !== r.result.id)])
      setFailing('')
      setNoteDraft(prev => ({ ...prev, [item.code]: '' }))
      setMessage(`${item.code} ${item.title}：已记「${VERDICT_LABEL[verdict]}」${verdict === 'fail' ? '，下一步可以建返工单。' : '。'}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '判定没记上')
    } finally { setBusy('') }
  }

  async function rework(item: Item, row: Row) {
    setBusy(item.code + ':rework'); setError('')
    try {
      const r = await api<{ task_id: string; result: Row }>(
        `/api/v1/quality/checklist/results/${encodeURIComponent(row.id)}/rework`,
        { method: 'POST', body: '{}' })
      setRows(prev => prev.map(x => (x.id === row.id ? r.result : x)))
      setMessage(`已建返工单 ${r.task_id.slice(0, 8)}：${item.code} ${item.title}。任务中心里带着这条标准和问题描述。`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '返工单没建上')
    } finally { setBusy('') }
  }

  const stageItems = useMemo(() => items.filter(i => i.stage === stage), [items, stage])
  const decided = stageItems.filter(i => resultFor(i)).length
  const failCount = stageItems.filter(i => resultFor(i)?.verdict === 'fail').length
  const untasked = stageItems.filter(i => { const r = resultFor(i); return r?.verdict === 'fail' && !r.task_id }).length
  const visible = onlyPending ? stageItems.filter(i => !resultFor(i)) : stageItems
  const groups = useMemo(() => {
    const map: Record<string, Item[]> = {}
    for (const item of visible) (map[item.dimension] ||= []).push(item)
    return Object.entries(map)
  }, [visible])
  const tab = STAGE_TABS.find(t => t.id === stage)!

  if (!project) {
    return <section className="panel qc-checklist">
      <div className="qc-empty"><ClipboardCheck size={26}/><b>先选一个作品</b>
        <span>质检清单挂在具体作品上；选定后这里会列出 24 项标准和已经判过的结果。</span>
        <Link className="outline-button" to="/workflow">去流程页选作品</Link>
      </div>
    </section>
  }

  return <section className="panel qc-checklist">
    <div className="qc-head">
      <div className="image-section-title"><ClipboardCheck size={16}/><b>质检清单</b><span className="qc-count">24 项标准 · 编号可反查</span></div>
      <div className="qc-stage-tabs">
        {STAGE_TABS.map(t => <button key={t.id} className={stage === t.id ? 'on' : ''} onClick={() => setStage(t.id)}>{t.label}</button>)}
      </div>
    </div>
    <p className="qc-hint">{tab.hint}。判「不通过」必须写一句问题描述，它会成为返工单的指令；判完的项按「项目 + 分集 + 镜头 + 编号」只留最新一条。</p>

    <div className="qc-bar">
      <label>分集<input value={episode} onChange={e => setEpisode(e.target.value)} placeholder="第一集"/></label>
      <label>镜头
        {shots.length
          ? <select value={shotUid} onChange={e => {
              const next = e.target.value
              setShotUid(next)
              const s = shots.find(x => x.uid === next)
              if (s) { setShotCode(s.code); setEpisode(s.episode) }
            }}>
              <option value="">选择镜头</option>
              {shots.map(s => <option key={s.uid || s.code} value={s.uid}>{s.label}</option>)}
            </select>
          : <span className="qc-no-shots">还没有分镜，只能判整集项</span>}
      </label>
      <label>镜号<input value={shotCode} onChange={e => setShotCode(e.target.value)} placeholder="E1-S001"/></label>
      <div className="qc-progress">
        <div className="qc-progress-text">
          <b>{decided}/{stageItems.length}</b> 已判
          {failCount > 0 && <span className="bad">不通过 {failCount}</span>}
          {untasked > 0 && <span className="warn">待建单 {untasked}</span>}
        </div>
        <div className="qc-progress-bar"><i style={{ width: `${stageItems.length ? (decided / stageItems.length) * 100 : 0}%` }}/></div>
      </div>
      <label className="qc-filter"><input type="checkbox" checked={onlyPending} onChange={e => setOnlyPending(e.target.checked)}/> 只看未判</label>
    </div>

    {(message || error) && <div className={`analysis-message ${error ? 'warn' : 'ok'}`}>
      {error ? <AlertTriangle size={14}/> : <CheckCircle2 size={14}/>}<span>{error || message}</span>
    </div>}

    {groups.map(([dimension, list]) => <div className="qc-group" key={dimension}>
      <div className="qc-group-head">
        <b>{dimension}</b>
        <span>{list.filter(i => resultFor(i)).length}/{list.length} 已判</span>
      </div>
      {list.map(item => {
        const row = resultFor(item)
        const offline = needsShot(item)
        return <div className={`qc-row verdict-${row?.verdict || 'none'}`} key={item.code}>
          <div className="qc-row-main">
            <div className="qc-row-title">
              <span className="qc-code">{item.code}</span>
              <b>{item.title}</b>
              {item.severity === 'critical' && <em className="qc-tag critical">严重项</em>}
              {item.applies_to === 'episode' && <em className="qc-tag">按整集判定</em>}
              {row && <em className={`qc-tag verdict ${row.verdict}`}>{VERDICT_LABEL[row.verdict]}</em>}
            </div>
            <p className="qc-criteria"><span>通过标准</span>{item.pass_criteria}</p>
            {item.pitfalls.length > 0 && <p className="qc-pitfalls"><span>常见翻车</span>{item.pitfalls.join('；')}</p>}
            {offline && <p className="qc-need-shot">先在上方选一镜（或填镜号），这一项按镜头判定。</p>}
            {row?.verdict === 'fail' && <div className="qc-fail-note">
              <p><span>问题</span>{row.note}</p>
              {row.task_id
                ? <Link className="finding-task" to="/tasks" title={row.task_id}>返工单 {String(row.task_id).slice(0, 8)} → 任务中心</Link>
                : <button className="outline-button" disabled={busy === item.code + ':rework'} onClick={() => rework(item, row)}>
                    {busy === item.code + ':rework' ? <LoaderCircle size={12} className="spin"/> : <Wrench size={12}/>} 建返工单
                  </button>}
            </div>}
            {failing === item.code && <div className="qc-note-editor">
              <textarea rows={2} autoFocus
                value={noteDraft[item.code] || ''}
                onChange={e => setNoteDraft(prev => ({ ...prev, [item.code]: e.target.value }))}
                placeholder="哪儿不对？这句会直接成为返工指令，例如：右手六指，握杯子的手指穿过杯壁"/>
              <div className="qc-note-actions">
                <button className="primary-button" disabled={busy === item.code || !(noteDraft[item.code] || '').trim()}
                  onClick={() => save(item, 'fail', noteDraft[item.code] || '')}>
                  {busy === item.code ? <LoaderCircle size={13} className="spin"/> : null} 提交不通过
                </button>
                <button className="outline-button" onClick={() => { setFailing(''); setError('') }}>取消</button>
                <small>提交后可以就地建返工单，不用再手写一遍问题。</small>
              </div>
            </div>}
          </div>
          <div className="qc-actions">
            {(['pass', 'fail', 'na'] as Verdict[]).map(v => <button key={v}
              className={`qc-verdict ${v} ${row?.verdict === v ? 'on' : ''}`}
              disabled={offline || busy.startsWith(item.code)}
              onClick={() => v === 'fail' ? setFailing(item.code) : save(item, v, '')}>
              {VERDICT_LABEL[v]}
            </button>)}
          </div>
        </div>
      })}
    </div>)}

    {!groups.length && <div className="qc-empty"><ClipboardCheck size={26}/><b>
      {onlyPending ? '这一阶段的项都判完了' : '清单还在读'}</b>
      <span>{onlyPending ? '取消「只看未判」可以回看已判的项。' : '如果一直不出现，确认后端已重启到最新版本。'}</span>
    </div>}

    <p className="qc-foot">判定是证据，不是评分。清单由代码维护（当前 24 项：06 试拍 10 项 + 08 成片 14 项），改通过标准后重启即生效；已有的判定记录保留，不会因为改文案而丢。</p>
  </section>
}
