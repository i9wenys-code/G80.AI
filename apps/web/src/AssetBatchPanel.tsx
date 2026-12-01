import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Check, CircleCheck, CircleX, Cloud, Cpu, LoaderCircle, Play, RefreshCw, RotateCcw, Square, X } from 'lucide-react'
import { api, ApiError, mediaSrc } from './api'
import { useCurrentProject } from './currentProject'

/**
 * 缺图批量补图（A9）。
 *
 * 这里只做「挑资产 → 排成队 → 看进度」。真正的生成仍然走单张那条链路：
 * 产物一律 pending，锁定 / 待审核的资产后端直接跳过——批量不该成为绕过审核的口子。
 *
 * 界面特意先摊开候选和跳过原因，再让人点开始：看不见「为什么跳过」的批量，
 * 最后只会剩一句「怎么少了几张」。
 */

type Model = {
  id: string; label: string; available: boolean; reason: string; detail?: string
  kind?: string; engine?: string; workflow?: string
}
type ModelsResp = { local: Model[]; cloud: Model[]; default: string; comfy_note?: string }
type Candidate = {
  asset_id: string; name: string; asset_type: string; status: string
  images: number; pending: number; approved: number; eligible: boolean; reason: string
}
type Item = {
  id: string; seq: number; asset_id: string; asset_name: string; asset_type: string
  angle: string; status: string; attempts: number; image_id: string; url: string
  error: string; reason: string
}
type Batch = {
  id: string; project_id: string; name: string; mode: string; model_id: string; model_label: string
  angles: string[]; apply: string; include_pending: boolean; status: string; total: number
  note: string; error: string; created_at: string; finished_at: string | null
}
type BatchDetail = { batch: Batch; items: Item[]; summary: Record<string, number> }

const ANGLE_LABEL: Record<string, string> = { front: '正面', three_quarter: '45°', side: '侧面' }
const STATUS_LABEL: Record<string, string> = {
  queued: '排队中', running: '生成中', succeeded: '已生成', failed: '失败', skipped: '跳过', cancelled: '已取消',
}
const BATCH_LABEL: Record<string, string> = {
  queued: '排队中', running: '生成中', completed: '已完成', failed: '全部失败', cancelled: '已取消',
}

export default function AssetBatchPanel({ focusAsset = '' }: { focusAsset?: string }) {
  const [project] = useCurrentProject()
  const [models, setModels] = useState<ModelsResp | null>(null)
  const [candidates, setCandidates] = useState<Candidate[] | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [angles, setAngles] = useState<string[]>(['front'])
  const [mode, setMode] = useState<'local' | 'cloud'>('local')
  const [modelId, setModelId] = useState('')
  const [includePending, setIncludePending] = useState(false)
  const [confirmCloud, setConfirmCloud] = useState(false)
  const [detail, setDetail] = useState<BatchDetail | null>(null)
  const [stale, setStale] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [showItems, setShowItems] = useState(false)
  const timer = useRef<number | null>(null)

  const loadModels = useCallback(async () => {
    try {
      const data = await api<ModelsResp>('/api/v1/asset-portraits/models')
      setModels(data)
      const pick = data.default || ''
      if (pick) {
        setModelId(prev => prev || pick)
        if (pick.startsWith('cloud:')) setMode('cloud')
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { setStale(true); return }
      setError(e instanceof Error ? e.message : '生成模型清单读取失败')
    }
  }, [])

  const loadCandidates = useCallback(async () => {
    if (!project?.id) { setCandidates(null); return }
    try {
      const data = await api<{ items: Candidate[]; eligible: number }>(
        `/api/v1/asset-image-batches/eligible?project_id=${encodeURIComponent(project.id)}&include_pending=${includePending}`)
      setCandidates(data.items || [])
      // 默认勾上所有可补的：从总览点进来多半就是想「把缺的都补了」，但仍可以逐个取消。
      // 从缺图清单点某一条过来时只勾那一个——那是明确的「就补这张」，不该顺手排满一队。
      setPicked(prev => {
        const next: Record<string, boolean> = {}
        for (const item of data.items) {
          if (!item.eligible) continue
          next[item.asset_id] = focusAsset ? item.asset_id === focusAsset : (prev[item.asset_id] ?? true)
        }
        return next
      })
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { setStale(true); return }
      setCandidates([])
      setError(e instanceof Error ? e.message : '候选读取失败')
    }
  }, [project?.id, includePending, focusAsset])

  useEffect(() => { void loadModels() }, [loadModels])
  useEffect(() => { void loadCandidates() }, [loadCandidates, focusAsset])

  // 有批次在跑就轮询；跑完立刻停，不在后台空转。
  useEffect(() => {
    if (timer.current) window.clearInterval(timer.current)
    if (!detail || !['queued', 'running'].includes(detail.batch.status)) return
    timer.current = window.setInterval(() => { void refresh(detail.batch.id) }, 2500)
    return () => { if (timer.current) window.clearInterval(timer.current) }
  }, [detail?.batch.id, detail?.batch.status])

  const refresh = useCallback(async (id: string) => {
    try {
      const data = await api<BatchDetail>(`/api/v1/asset-image-batches/${encodeURIComponent(id)}`)
      setDetail(data)
    } catch { /* 轮询失败不刷屏，下一轮再试 */ }
  }, [])

  const options = useMemo(() => {
    if (!models) return [] as Model[]
    return (mode === 'local' ? models.local : models.cloud).filter(x => x.available)
  }, [models, mode])

  const chosen = options.find(x => x.id === modelId) || options[0]
  const eligibleList = (candidates || []).filter(x => x.eligible)
  const skipped = (candidates || []).filter(x => !x.eligible)
  const pickedCount = eligibleList.filter(x => picked[x.asset_id]).length
  const totalImages = pickedCount * angles.length

  async function start() {
    if (!project?.id || !pickedCount) return
    setBusy(true); setError(''); setMessage('')
    try {
      const data = await api<BatchDetail & { skipped: Candidate[] }>('/api/v1/asset-image-batches', {
        method: 'POST',
        body: JSON.stringify({
          project_id: project.id,
          asset_ids: eligibleList.filter(x => picked[x.asset_id]).map(x => x.asset_id),
          angles, mode, model_id: chosen?.id || modelId,
          apply: 'none', include_pending: includePending, confirm_cloud: confirmCloud || mode === 'local',
        }),
      })
      setDetail({ batch: data.batch, items: data.items, summary: data.summary })
      setShowItems(true)
      setMessage(`已排 ${data.summary.total} 张；生成完一律待审核，需要你逐张过。`)
      void loadCandidates()
    } catch (e) {
      setError(e instanceof Error ? e.message : '建单失败')
    } finally { setBusy(false) }
  }

  async function act(id: string, action: 'cancel' | 'retry-failed') {
    setBusy(true); setError('')
    try {
      const data = await api<BatchDetail>(`/api/v1/asset-image-batches/${encodeURIComponent(id)}/${action}`,
        { method: 'POST' })
      setDetail(data)
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    } finally { setBusy(false) }
  }

  if (stale) return <section className="panel batch-panel">
    <div className="batch-stale"><AlertTriangle size={15}/>
      <span>后端未升级：批量补图用的是后端新接口，需重开工作台时用「[a] 重新打包后端」生成新的 80era-api.exe 才会生效。</span>
    </div>
  </section>

  if (!project?.id) return null

  const running = detail && ['queued', 'running'].includes(detail.batch.status)
  const done = detail?.summary?.done ?? 0
  const total = detail?.summary?.total ?? 0
  const pct = total ? Math.round((done / total) * 100) : 0

  return <section className="panel batch-panel">
    <div className="batch-head">
      <div>
        <b>批量补图</b>
        <span>把缺图的资产排成队列，一张一张生成。生成结果一律待审核，锁定和已有待审核图的资产会被跳过。</span>
      </div>
      <button className="subtle-button" onClick={() => { void loadCandidates(); void loadModels() }} disabled={busy}>
        <RefreshCw size={12}/> 重新盘点
      </button>
    </div>

    {error && <div className="analysis-message warn batch-error" onClick={() => setError('')}>{error}</div>}
    {message && <div className="batch-note"><CircleCheck size={13}/> {message}</div>}

    {!detail && <>
      {candidates === null
        ? <div className="batch-loading"><LoaderCircle size={14} className="spin"/> 正在盘点缺图资产…</div>
        : <>
          <div className="batch-pick">
            <div className="batch-pick-head">
              <span>可补 {eligibleList.length} 个</span>
              <label className="batch-inline">
                <input type="checkbox" checked={includePending}
                  onChange={e => setIncludePending(e.target.checked)}/>
                连有图未审核的也重抽
              </label>
            </div>
            {eligibleList.length === 0
              ? <p className="asset-usage-note">没有可补的资产。要么都已经有可用图，要么都锁定了——去上面的缺图清单看看具体原因。</p>
              : <div className="batch-cands">
                {eligibleList.map(item => <label key={item.asset_id} className={`batch-cand${picked[item.asset_id] ? ' on' : ''}`}>
                  <input type="checkbox" checked={!!picked[item.asset_id]}
                    onChange={e => setPicked(prev => ({ ...prev, [item.asset_id]: e.target.checked }))}/>
                  <span>
                    <b>{item.name}</b>
                    <small>{item.asset_type === 'character' ? '人物' : item.asset_type === 'scene' ? '场景' : item.asset_type === 'prop' ? '道具' : item.asset_type === 'wardrobe' ? '服装造型' : item.asset_type === 'style' ? '风格参考' : item.asset_type}
                      {' · '}图 {item.images} 张{item.approved ? ` · 通过 ${item.approved}` : ''}</small>
                  </span>
                </label>)}
              </div>}
            {focusAsset && !eligibleList.some(x => x.asset_id === focusAsset) && (() => {
              const target = skipped.find(x => x.asset_id === focusAsset)
              return <div className="batch-focus-warn">
                <AlertTriangle size={13}/>
                <span>{target ? `「${target.name}」这次没进队列：${target.reason}。` : '这一条已经不是缺图状态了，刷新后再看。'}
                  {target?.reason.includes('待审核') && ' 确实要重抽就勾上右上角「连有图未审核的也重抽」。'}</span>
              </div>
            })()}
            {skipped.length > 0 && <div className="batch-skipped">
              <span>跳过 {skipped.length} 个：</span>
              {skipped.slice(0, 6).map(item => <em key={item.asset_id}>{item.name}（{item.reason}）</em>)}
              {skipped.length > 6 && <em>等 {skipped.length} 个</em>}
            </div>}
          </div>

          <div className="batch-config">
            <div className="batch-config-row">
              <span>角度</span>
              <div className="batch-chips">
                {Object.entries(ANGLE_LABEL).map(([id, label]) => <button key={id}
                  className={angles.includes(id) ? 'on' : ''}
                  onClick={() => setAngles(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id])}>
                  {angles.includes(id) && <Check size={11}/>}{label}
                </button>)}
              </div>
            </div>
            <div className="batch-config-row">
              <span>模型</span>
              <div className="batch-chips">
                <button className={mode === 'local' ? 'on' : ''} onClick={() => { setMode('local'); setModelId('') }}>
                  <Cpu size={11}/> 本地
                </button>
                <button className={mode === 'cloud' ? 'on' : ''} onClick={() => { setMode('cloud'); setModelId('') }}>
                  <Cloud size={11}/> 云端
                </button>
              </div>
              <select value={chosen?.id || ''} onChange={e => setModelId(e.target.value)}
                className="batch-select" disabled={options.length === 0}>
                {options.length === 0
                  ? <option value="">{mode === 'local' ? '没有可用的本地模型' : '没有可用的云端 Provider'}</option>
                  : options.map(o => <option key={o.id} value={o.id}>{o.label}{o.detail ? ` · ${o.detail}` : ''}</option>)}
              </select>
            </div>
            {mode === 'cloud' && <div className="batch-config-row">
              <span/>
              <label className="batch-inline warn">
                <input type="checkbox" checked={confirmCloud} onChange={e => setConfirmCloud(e.target.checked)}/>
                云端按张计费，确认后再生成
              </label>
            </div>}
            {mode === 'local' && models?.comfy_note && <div className="batch-config-row">
              <span/>
              <small className="batch-hint">{models.comfy_note}</small>
            </div>}
          </div>

          <div className="batch-start">
            <span>已选 <b>{pickedCount}</b> 个资产 × <b>{angles.length}</b> 个角度 = <b>{totalImages}</b> 张</span>
            <button className="primary-button" disabled={busy || !pickedCount || angles.length === 0 || !chosen
              || (mode === 'cloud' && !confirmCloud)} onClick={() => void start()}>
              <Play size={13}/> 开始补图
            </button>
          </div>
        </>}
    </>}

    {detail && <>
      <div className="batch-progress">
        <div className="batch-progress-head">
          <span className={`batch-status ${detail.batch.status}`}>{BATCH_LABEL[detail.batch.status] || detail.batch.status}</span>
          <b>{done} / {total}</b>
          <span className="batch-legend">
            成功 {detail.summary.succeeded ?? 0} · 失败 {detail.summary.failed ?? 0}
            {detail.summary.cancelled ? ` · 取消 ${detail.summary.cancelled}` : ''}
          </span>
          <div className="batch-progress-actions">
            {running && <button className="subtle-button danger" disabled={busy}
              onClick={() => void act(detail.batch.id, 'cancel')}><Square size={11}/> 停止</button>}
            {!running && (detail.summary.failed ?? 0) > 0 && <button className="subtle-button" disabled={busy}
              onClick={() => void act(detail.batch.id, 'retry-failed')}><RotateCcw size={11}/> 重跑失败项</button>}
            <button className="subtle-button" onClick={() => { setDetail(null); setMessage('') }}>
              <X size={11}/> 回到候选
            </button>
          </div>
        </div>
        <div className="batch-bar"><i style={{ width: `${pct}%` }}/></div>
        <div className="batch-meta">
          {detail.batch.model_label} · {detail.batch.angles.map(a => ANGLE_LABEL[a] || a).join(' / ')}
          {' · '}只生成不写入{detail.batch.note ? ` · ${detail.batch.note}` : ''}
          {detail.batch.error ? ` · ${detail.batch.error}` : ''}
        </div>
      </div>

      {running && <p className="asset-usage-note">
        进度每 2.5 秒刷新一次。本地生成单张通常几十秒；中途关掉工作台，正在跑的那张会标成「结果未知」，不会假装成功。
      </p>}

      <button className="subtle-button batch-toggle" onClick={() => setShowItems(v => !v)}>
        {showItems ? '收起明细' : `查看 ${detail.items.length} 张明细`}
      </button>
      {showItems && <div className="batch-items">
        {detail.items.map(item => <div key={item.id} className={`batch-item ${item.status}`}>
          <span className="batch-item-status">
            {item.status === 'succeeded' ? <CircleCheck size={13}/>
              : item.status === 'failed' ? <CircleX size={13}/>
              : item.status === 'running' ? <LoaderCircle size={13} className="spin"/>
              : <span className="dot"/>}
            {STATUS_LABEL[item.status] || item.status}
          </span>
          <span className="batch-item-name">{item.asset_name} · {ANGLE_LABEL[item.angle] || item.angle}</span>
          {item.status === 'succeeded' && item.url
            ? <a className="batch-thumb" href={mediaSrc(item.url)} target="_blank" rel="noreferrer">
              <img src={mediaSrc(item.url)} alt=""/></a>
            : <span className="batch-item-msg">{item.error || item.reason || (item.status === 'queued' ? '等待本机 GPU 空闲' : '')}</span>}
        </div>)}
      </div>}
    </>}
  </section>
}
