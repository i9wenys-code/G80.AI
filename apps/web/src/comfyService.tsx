import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, AlertTriangle, CheckCircle2, Cpu, LoaderCircle, Play, Square, RefreshCw } from 'lucide-react'
import { api, ApiError } from './api'

/**
 * ComfyUI 本地服务：状态、启动、停止、随工作台启动。
 *
 * 后端只允许启动「配置里那份启动脚本 / 那一对 python + main.py」，停止只认它自己拉起的 PID，
 * 所以这里的按钮不会误杀用户手动开着的 ComfyUI。状态如实显示：连不上就是连不上。
 */
export type ComfyStatus = {
  reachable: boolean
  starting: boolean
  base_url: string
  reason: string
  autostart: boolean
  launcher_kind: 'launcher' | 'python' | 'none'
  launcher_path: string
  launcher_found: boolean
  configured_launcher: string
  configured_missing: boolean
  checked: string[]
  pid: number
  started_at: string
  state_note: string
  message: string
}

export function useComfyService() {
  const [status, setStatus] = useState<ComfyStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  // 启动中的轮询：只在「正在启动」或用户刚点过启动时跑，起来后自动停。
  const timer = useRef<number | null>(null)

  const refresh = useCallback(async () => {
    try {
      const data = await api<ComfyStatus>('/api/v1/comfy/service')
      setStatus(data)
      // 旧后端没有这个接口：如实标出来，别假装「离线」。
      return data
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setError('当前后端还没有 ComfyUI 服务接口。在 80era-开始.cmd 里选 [a] 重建后端后就可用。')
      }
      return null
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  useEffect(() => {
    if (timer.current) { window.clearInterval(timer.current); timer.current = null }
    if (!status?.starting) return
    timer.current = window.setInterval(() => { void refresh() }, 3000)
    return () => { if (timer.current) { window.clearInterval(timer.current); timer.current = null } }
  }, [status?.starting, refresh])

  const start = useCallback(async (force = false) => {
    setBusy(true); setError(''); setNotice('')
    try {
      const res = await api<{ started: boolean; message: string; pid?: number; status?: ComfyStatus }>(
        `/api/v1/comfy/start${force ? '?force=true' : ''}`, { method: 'POST' },
      )
      setNotice(res.message)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : '启动 ComfyUI 失败')
      await refresh()
    } finally { setBusy(false) }
  }, [refresh])

  const stop = useCallback(async () => {
    setBusy(true); setError(''); setNotice('')
    try {
      const res = await api<{ message: string }>('/api/v1/comfy/stop', { method: 'POST' })
      setNotice(res.message)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : '停止 ComfyUI 失败')
    } finally { setBusy(false) }
  }, [refresh])

  const save = useCallback(async (body: { launcher?: string; autostart?: boolean; python?: string; main?: string }) => {
    setBusy(true); setError(''); setNotice('')
    try {
      const data = await api<ComfyStatus>('/api/v1/comfy/config', { method: 'PUT', body: JSON.stringify(body) })
      setStatus(data)
      setNotice('已保存。')
      return data
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存失败')
      return null
    } finally { setBusy(false) }
  }, [])

  return { status, busy, notice, error, refresh, start, stop, save }
}

/** 工作台「环境管理」页用的整块卡片。 */
export function ComfyServiceCard({ service }: { service: ReturnType<typeof useComfyService> }) {
  const { status, busy, notice, error, refresh, start, stop, save } = service
  const [launcher, setLauncher] = useState('')
  const [dirty, setDirty] = useState(false)
  useEffect(() => {
    if (!dirty) setLauncher(status?.configured_launcher || status?.launcher_path || '')
  }, [status?.configured_launcher, status?.launcher_path, dirty])

  const chip = !status ? { cls: '', text: '读取中…' }
    : status.reachable ? { cls: 'env-ok', text: '在线' }
    : status.starting ? { cls: 'env-warn', text: '正在启动…' }
    : { cls: 'env-missing', text: '离线' }

  return <div className="panel settings-panel">
    <div className="panel-heading"><div><h3><Cpu size={17}/>ComfyUI 本地服务</h3>
      <p>本地出图、出片都走它。打开工作台时如果它没在跑，可以自动拉起来，不用另外找 bat 文件。</p></div>
      <span className="soft-icon"><Activity size={18}/></span></div>

    <div className="comfy-status-row">
      <span className={`env-check-row-inline ${chip.cls}`}>{chip.cls === 'env-ok' ? <CheckCircle2 size={14}/> : chip.cls === 'env-warn' ? <LoaderCircle size={14} className="spin"/> : <AlertTriangle size={14}/>} {chip.text}</span>
      <code>{status?.base_url || 'http://127.0.0.1:8188'}</code>
      {status && <small>{status.message}{status.pid ? `（PID ${status.pid}）` : ''}</small>}
      <button className="subtle-button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={13}/>重新检测</button>
    </div>

    {status && !status.reachable && !status.starting && <div className="comfy-actions">
      <button className="primary-button" disabled={busy || !status.launcher_found} onClick={() => void start()}>
        <Play size={13}/> 启动 ComfyUI
      </button>
      {status.pid > 0 && <button className="outline-button" disabled={busy} onClick={() => void stop()}><Square size={13}/> 停止</button>}
      {!status.launcher_found && <small>没找到启动器，先在下面填路径；也可以自己手动开一次。</small>}
    </div>}

    {status?.reachable && <div className="comfy-actions">
      {status.pid > 0 && <button className="outline-button" disabled={busy} onClick={() => void stop()}><Square size={13}/> 停止本工作台启动的 ComfyUI</button>}
      <small>{status.pid > 0 ? '只停这一份；你自己另开的 ComfyUI 不会被动。' : '这一个是你在工作台外启动的，这里不会去停它。'}</small>
    </div>}

    <label className="comfy-toggle">
      <input type="checkbox" checked={Boolean(status?.autostart)} disabled={busy || !status}
        onChange={e => void save({ autostart: e.target.checked })}/>
      <span>打开工作台时自动启动 ComfyUI（没在跑才启动，已经开着就不动）</span>
    </label>

    <label>ComfyUI 启动脚本
      <input value={launcher} onChange={e => { setLauncher(e.target.value); setDirty(true) }}
        placeholder="例如 D:\ComfyUI\启动ComfyUI.bat"/>
      <small>留空就按常见位置自动找。填了但文件不存在时，保存会提示，不会把自动启动弄坏。</small>
    </label>
    <div className="comfy-actions">
      <button className="outline-button" disabled={busy} onClick={() => { void save({ launcher: launcher.trim() }).then(() => setDirty(false)) }}>保存路径</button>
      {status?.configured_missing && <small className="warn-text">这个路径下没有文件，当前用的是自动找到的那个。</small>}
      {status?.checked?.length ? <small>自动找过：{status.checked.map(p => p.split(/[\\/]/).pop()).join(' · ')}</small> : null}
    </div>

    {error && <div className="analysis-message warn"><AlertTriangle size={14}/><span>{error}</span></div>}
    {notice && <div className="analysis-message success"><CheckCircle2 size={14}/><span>{notice}</span></div>}
  </div>
}

/** 生成面板里的紧凑引导：只在报「ComfyUI 不可达」时出现。 */
export function ComfyUnreachableHint({ onStarted }: { onStarted?: () => void }) {
  const { status, busy, notice, error, start } = useComfyService()
  return <div className="comfy-inline-hint">
    <div><AlertTriangle size={14}/>
      <span>本地出图需要 ComfyUI 在 {status?.base_url || '127.0.0.1:8188'} 上运行。
        {status?.starting ? '它正在启动，稍等 20–60 秒再点生成。' : '可以在这里直接拉起来。'}</span>
    </div>
    <div className="comfy-inline-actions">
      <button type="button" className="primary-button" disabled={busy || status?.starting || !status?.launcher_found}
        onClick={() => void start().then(() => onStarted?.())}>
        {busy || status?.starting ? <LoaderCircle size={13} className="spin"/> : <Play size={13}/>}
        {status?.starting ? '启动中…' : '启动 ComfyUI'}
      </button>
      {status && !status.launcher_found && <small>没找到启动器：去「环境管理」填一下启动脚本路径，或手动开一次。</small>}
      {notice && <small>{notice}</small>}
      {error && <small className="warn-text">{error}</small>}
    </div>
  </div>
}
