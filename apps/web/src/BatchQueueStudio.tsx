import { useCallback, useEffect, useState } from 'react'
import {
  Activity, AlertTriangle, Check, CheckCircle2, Clapperboard, Cpu, Film,
  FolderKanban, Gauge, LoaderCircle, Pause, Play, Plus, RefreshCw, RotateCcw,
  Settings, ShieldCheck, Square, XCircle, Zap,
} from 'lucide-react'
import {
  API_BASE, api, apiPaths, fetchProjectSpec, mediaFileUrl, type Project, type FullEpisodeTemplate,
  type BatchCreateResult, type BatchItem, type BatchRun, type BatchSchedulerStatus,
  type ProjectSpec,
} from './api'

const PATH = apiPaths.batchProduction
const TERMINAL = ['completed', 'failed', 'cancelled']
const STATUS_LABEL: Record<string, string> = {
  queued: '排队中', running: '执行中', succeeded: '已完成', failed: '失败',
  cancelled: '已取消', skipped: '已跳过', completed: '批次完成',
}

type BatchSummary = Omit<BatchRun, 'items'>

function Chip({ status }: { status: string }) {
  const cls = ['succeeded', 'completed', 'ok'].includes(status) ? 'ok'
    : ['failed', 'cancelled'].includes(status) ? 'bad'
      : ['skipped', 'paused'].includes(status) ? 'warn' : 'run'
  return <span className={`bq-chip ${cls}`}>{STATUS_LABEL[status] || status}</span>
}

export default function BatchQueueStudio() {
  const [projects, setProjects] = useState<Project[]>([])
  const [templates, setTemplates] = useState<FullEpisodeTemplate[]>([])
  const [scheduler, setScheduler] = useState<BatchSchedulerStatus | null>(null)
  const [batches, setBatches] = useState<BatchSummary[]>([])
  const [batch, setBatch] = useState<BatchRun | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [templateId, setTemplateId] = useState('lingshan_ep01')
  const [startEpisode, setStartEpisode] = useState(1)
  const [count, setCount] = useState(2)
  const [source, setSource] = useState('')
  const [voice, setVoice] = useState('')
  // 默认跟随各项目的参数表：跨项目批量时每个项目规格可能不同，写死一组尺寸会把它们统统覆盖掉。
  const [overrideSize, setOverrideSize] = useState(false)
  const [width, setWidth] = useState(768)
  const [height, setHeight] = useState(1280)
  const [fps, setFps] = useState(24)
  const [specs, setSpecs] = useState<Record<string, ProjectSpec>>({})
  const [withVoice, setWithVoice] = useState(true)
  const [archive, setArchive] = useState(true)
  const [autoQuality, setAutoQuality] = useState(true)
  const [autoBackup, setAutoBackup] = useState(true)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  const loadMeta = useCallback(async () => {
    try {
      const [p, t, s, b] = await Promise.all([
        api<{ items: Project[] }>(apiPaths.projects),
        api<{ templates: FullEpisodeTemplate[] }>(apiPaths.fullEpisode + '/templates'),
        api<BatchSchedulerStatus>(PATH + '/scheduler'),
        api<{ items: BatchSummary[] }>(PATH + '/batches?limit=30'),
      ])
      setProjects(p.items || [])
      setTemplates(t.templates || [])
      setScheduler(s)
      setBatches(b.items || [])
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '读取队列状态失败，请确认后端已启动。')
    }
  }, [])

  const refreshBatch = useCallback(async (id: string, quiet = false) => {
    try {
      const next = await api<BatchRun>(`${PATH}/batches/${encodeURIComponent(id)}`)
      setBatch(next)
      if (!quiet) setBatches(prev => [next, ...prev.filter(x => x.batch_id !== next.batch_id)])
    } catch (e) {
      if (!quiet) setMessage(e instanceof Error ? e.message : '读取批次详情失败。')
    }
  }, [])

  useEffect(() => { void loadMeta() }, [loadMeta])
  // 预取已选项目的规格，让"按项目参数出片"这句话变成看得见的数字。
  useEffect(() => {
    const missing = selected
      .map(name => projects.find(p => p.name === name)?.id)
      .filter((id): id is string => !!id && !specs[id])
    if (!missing.length) return
    let alive = true
    void Promise.all(missing.map(id => fetchProjectSpec(id).then(s => [id, s] as const).catch(() => null)))
      .then(pairs => {
        if (!alive) return
        const next: Record<string, ProjectSpec> = {}
        for (const item of pairs) if (item) next[item[0]] = item[1]
        if (Object.keys(next).length) setSpecs(prev => ({ ...prev, ...next }))
      })
    return () => { alive = false }
  }, [selected, projects, specs])
  useEffect(() => {
    if (!batch || TERMINAL.includes(batch.status)) return
    const timer = window.setInterval(() => void refreshBatch(batch.batch_id, true), 3000)
    return () => window.clearInterval(timer)
  }, [batch?.batch_id, batch?.status, refreshBatch])

  const saveScheduler = async (patch: Record<string, unknown>) => {
    setBusy(true)
    try {
      const r = await api<{ config: BatchSchedulerStatus['config'] }>(PATH + '/scheduler', {
        method: 'PUT', body: JSON.stringify(patch),
      })
      setScheduler(prev => prev ? { ...prev, config: r.config } : prev)
      setMessage('队列配置已保存。')
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '队列配置保存失败。')
    } finally { setBusy(false) }
  }

  const submit = async () => {
    if (!selected.length) { setMessage('请至少选择一个项目。'); return }
    if (!source.trim()) { setMessage('请填写本批次共用的原文/剧本；没有原文时流水线剧本阶段会标为 skipped。'); return }
    setBusy(true); setMessage('')
    try {
      const created = await api<BatchCreateResult>(PATH + '/batches', {
        method: 'POST',
        body: JSON.stringify({
          name: `批量 ${selected.join('、')} · ${count} 集`,
          template_id: templateId, start_episode: startEpisode, count,
          projects: selected.map(name => ({
            project_name: name,
            project_id: projects.find(p => p.name === name)?.id || null,
          })),
          source_text: source,
          voice_text: voice,
          // 不覆盖时传 null：后端按每个项目的参数表各自解析，跨项目批量才不会互相串尺寸。
          width: overrideSize ? width : null,
          height: overrideSize ? height : null,
          fps: overrideSize ? fps : null,
          with_voice: withVoice, archive,
          auto_quality: autoQuality, auto_backup: autoBackup,
        }),
      })
      setMessage(`已建立 ${created.created_count} 个真实生成任务，队列将按并发上限依次放行。`)
      await refreshBatch(created.batch_id)
      await loadMeta()
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '批次创建失败。')
    } finally { setBusy(false) }
  }

  const control = async (action: 'pause' | 'resume' | 'cancel') => {
    if (!batch) return
    setBusy(true)
    try {
      await api(`${PATH}/batches/${encodeURIComponent(batch.batch_id)}/${action}`, { method: 'POST' })
      await refreshBatch(batch.batch_id)
      await loadMeta()
      setMessage({ pause: '已暂停放行新任务；运行中的任务会继续执行到当前步骤结束。',
        resume: '队列已恢复。', cancel: '批次已取消，运行中的任务将在步骤边界停止。' }[action])
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '操作失败。')
    } finally { setBusy(false) }
  }

  const retry = async (item: BatchItem) => {
    if (!batch) return
    setBusy(true)
    try {
      await api(`${PATH}/batches/${encodeURIComponent(batch.batch_id)}/items/${encodeURIComponent(item.item_id)}/retry`,
        { method: 'POST' })
      await refreshBatch(batch.batch_id)
      setMessage(`${item.episode_name} 已重新排队。`)
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '重试提交失败。')
    } finally { setBusy(false) }
  }

  const cfg = scheduler?.config
  const summary = batch?.summary || {}
  const done = Number(summary.succeeded || 0)
  const total = Number(summary.total || 0)

  return <div className="bq-page">
    <div className="bq-head">
      <div>
        <h2>批量生产队列</h2>
        <p>把 6 镜整集任务按项目 × 集数展开为真实生成队列：并发放行、失败重试、自动质检与归档，全部由后端调度。</p>
      </div>
      <button className="bq-btn" onClick={() => void loadMeta()}><RefreshCw size={12} /> 刷新</button>
    </div>

    {message && <div className={`bq-notice ${/失败|错误|请/.test(message) ? 'bad' : 'ok'}`}>{message}</div>}

    <div className="bq-grid">
      <section className="bq-panel">
        <h3><Settings size={13} /> 队列配置</h3>
        {cfg ? <>
          <div className="bq-caps">
            <span className={`bq-chip ${cfg.enabled ? 'ok' : 'warn'}`}>{cfg.enabled ? '调度已启用' : '调度已停用'}</span>
            <span className="bq-chip run">并发 {cfg.max_concurrent}</span>
            <span className="bq-chip run">重试上限 {cfg.max_retries}</span>
            <span className="bq-chip run">本机线程 {scheduler?.thread_alive ? '运行中' : '未运行'}</span>
          </div>
          <div className="bq-form-row">
            <label>并发上限（1–4）<input type="number" min={1} max={4} value={cfg.max_concurrent}
              onChange={e => setScheduler(p => p ? { ...p, config: { ...p.config, max_concurrent: Number(e.target.value) } } : p)} /></label>
            <label>失败重试（0–3）<input type="number" min={0} max={3} value={cfg.max_retries}
              onChange={e => setScheduler(p => p ? { ...p, config: { ...p.config, max_retries: Number(e.target.value) } } : p)} /></label>
          </div>
          <div className="bq-checks">
            {([['enabled', '启用调度'], ['auto_quality', '自动 ffprobe 质检'], ['auto_backup', '批次结束自动备份']] as const).map(([key, label]) =>
              <label key={key}><input type="checkbox" checked={cfg[key]}
                onChange={e => setScheduler(p => p ? { ...p, config: { ...p.config, [key]: e.target.checked } } : p)} />{label}</label>)}
          </div>
          <button className="bq-btn primary" disabled={busy} onClick={() => void saveScheduler(cfg)}>保存队列配置</button>
          <p className="bq-note">并发只控制整集任务的放行数量。每个任务内部都调用同一台 ComfyUI；并发大于 1 时请自行确认显存与队列承受力。</p>
        </> : <p className="bq-muted">正在读取队列配置…</p>}
      </section>

      <section className="bq-panel">
        <h3><Plus size={13} /> 提交多项目批次</h3>
        <div className="bq-label">选择项目（可多选）</div>
        <div className="bq-projects">
          {projects.length ? projects.map(p =>
            <label key={p.id} className={selected.includes(p.name) ? 'checked' : ''}>
              <input type="checkbox" checked={selected.includes(p.name)}
                onChange={e => setSelected(prev => e.target.checked ? [...prev, p.name] : prev.filter(x => x !== p.name))} />
              <FolderKanban size={11} /> {p.name}
            </label>) : <span className="bq-muted">暂无项目，请先到项目管理创建。</span>}
        </div>
        <div className="bq-form-row">
          <label>整集模板<select value={templateId} onChange={e => setTemplateId(e.target.value)}>
            {templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select></label>
          <label>起始集数<input type="number" min={1} value={startEpisode}
            onChange={e => setStartEpisode(Math.max(1, Number(e.target.value) || 1))} /></label>
          <label>每项目集数<input type="number" min={1} max={50} value={count}
            onChange={e => setCount(Math.min(50, Math.max(1, Number(e.target.value) || 1)))} /></label>
        </div>
        <div className="bq-form-row">
          <label className="bq-inline-check">
            <input type="checkbox" checked={overrideSize} onChange={e => setOverrideSize(e.target.checked)} />
            覆盖项目参数（默认按各项目参数表出片）
          </label>
          {overrideSize && <>
            <label>宽<input type="number" value={width} onChange={e => setWidth(Number(e.target.value) || 768)} /></label>
            <label>高<input type="number" value={height} onChange={e => setHeight(Number(e.target.value) || 1280)} /></label>
            <label>帧率<input type="number" value={fps} onChange={e => setFps(Number(e.target.value) || 24)} /></label>
          </>}
        </div>
        {!overrideSize && <div className="bq-spec-line">
          {selected.length === 0
            ? '选定项目后会显示各自的实际出片尺寸。'
            : selected.map(name => {
                const p = projects.find(x => x.name === name)
                const s = p ? specs[p.id] : undefined
                return <span key={name}>{name}：{s ? `${s.aspect_ratio} ${s.width}×${s.height} ${s.fps}fps` : '读取中…'}</span>
              })}
        </div>}
        <label className="bq-field">本批次原文 / 剧本<textarea rows={3} value={source} onChange={e => setSource(e.target.value)}
          placeholder="每集共用同一段原文；流水线 story 阶段会引用批次原文。" /></label>
        <label className="bq-field">整批旁白（可留空）<textarea rows={2} value={voice} onChange={e => setVoice(e.target.value)}
          placeholder="留空则只有第一集沿用模板旁白；用 | 分隔可逐镜分配。" /></label>
        <div className="bq-checks">
          {([['withVoice', '生成配音', withVoice, setWithVoice], ['archive', '归档产物', archive, setArchive],
             ['autoQuality', '自动质检', autoQuality, setAutoQuality], ['autoBackup', '批次备份', autoBackup, setAutoBackup]]
            ) .map(([key, label, val, setter]) =>
              <label key={key as string}><input type="checkbox" checked={val as boolean}
                onChange={e => (setter as (v: boolean) => void)(e.target.checked)} />{label as string}</label>)}
        </div>
        <button className="bq-btn primary" disabled={busy || !selected.length}
          onClick={() => void submit()}><Zap size={12} /> 建立 {selected.length * count} 个生成任务</button>
      </section>
    </div>

    <section className="bq-panel">
      <h3><Gauge size={13} /> 批次进度</h3>
      {batch ? <>
        <div className="bq-batch-head">
          <div><b>{batch.name}</b><small>{batch.batch_id} · {batch.episode_count} 集 · {batch.status}</small></div>
          <div className="bq-actions">
            <button className="bq-btn" disabled={busy || TERMINAL.includes(batch.status)} onClick={() => void control('pause')}><Pause size={11} /> 暂停</button>
            <button className="bq-btn" disabled={busy || batch.status !== 'paused'} onClick={() => void control('resume')}><Play size={11} /> 恢复</button>
            <button className="bq-btn danger" disabled={busy || TERMINAL.includes(batch.status)} onClick={() => void control('cancel')}><Square size={11} /> 取消</button>
          </div>
        </div>
        <div className="bq-progress"><i style={{ width: `${total ? (done / total) * 100 : 0}%` }} /></div>
        <div className="bq-caps">
          <span className="bq-chip ok">成功 {done}</span>
          <span className="bq-chip bad">失败 {Number(summary.failed || 0)}</span>
          <span className="bq-chip run">运行中 {Number(summary.running || 0)}</span>
          <span className="bq-chip warn">排队 {Number(summary.queued || 0)} / 跳过 {Number(summary.skipped || 0)}</span>
          {summary.backup_id && <span className="bq-chip ok"><ShieldCheck size={10} /> 已备份</span>}
        </div>
        <div className="bq-items">
          {batch.items.map(item => <div className="bq-item" key={item.item_id}>
            <div className="bq-item-title"><b>{item.project_name} · {item.episode_name}</b><Chip status={item.status} /></div>
            <div className="bq-item-meta">
              <span><Cpu size={10} /> 任务 {item.attempts}/{batch.config.max_retries + 1}</span>
              <span><Activity size={10} /> {item.job_id}</span>
              <span><CheckCircle2 size={10} /> 流水线 {item.pipeline_id.slice(0, 14)}</span>
              {item.archive_ok && <span><FolderKanban size={10} /> 已归档</span>}
              {item.quality_review_id && <span><ShieldCheck size={10} /> 已质检</span>}
            </div>
            {item.error && <div className="bq-error"><AlertTriangle size={10} /> {item.error}</div>}
            {item.result?.video_url && <div className="bq-item-links">
              <a href={API_BASE + mediaFileUrl(item.result.video_url)} target="_blank" rel="noreferrer">
                <Film size={10} /> 成片 {item.result.duration_sec}s
              </a>
              <a href={`${API_BASE}/api/v1/full-episode/jobs/${item.job_id}`} target="_blank" rel="noreferrer">
                <Clapperboard size={10} /> 逐镜步骤
              </a>
            </div>}
            {['failed', 'cancelled', 'skipped'].includes(item.status) &&
              <button className="bq-btn" disabled={busy} onClick={() => void retry(item)}><RotateCcw size={10} /> 重试本集</button>}
          </div>)}
        </div>
      </> : <div className="bq-muted">还没有选中批次。提交任务或从下方历史记录中选择。</div>}
    </section>

    <section className="bq-panel">
      <h3><FolderKanban size={13} /> 历史批次</h3>
      {batches.length ? batches.map(b => <button key={b.batch_id}
        className={`bq-history ${batch?.batch_id === b.batch_id ? 'active' : ''}`}
        onClick={() => void refreshBatch(b.batch_id)}>
        <span><b>{b.name}</b><small>{b.batch_id} · {b.episode_count} 集</small></span>
        <Chip status={b.status} />
      </button>) : <div className="bq-muted">暂无批次记录。</div>}
    </section>

    <div className="bq-note">
      诚实边界：队列只保证"任务被放行"；成片是否成功以每个任务项的 `succeeded` 状态与可播放文件为准。
      没有真实素材的阶段标 `skipped`，不会显示为已完成；质检只做 ffprobe 技术探测，不做人物身份/连续性判定。
    </div>
  </div>
}
