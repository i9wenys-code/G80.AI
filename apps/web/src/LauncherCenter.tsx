import { useCallback, useEffect, useState } from 'react'
import {
  Activity, AlertTriangle, CheckCircle2, CircleSlash, Play, RefreshCw,
  Server, ShieldCheck, Square, Terminal, XCircle, Zap,
} from 'lucide-react'
import {
  api, apiPaths, type EnvCheck, type EnvReport, type LauncherLogs, type LauncherStatus,
} from './api'

const GROUPS: { key: string; title: string; desc: string; ids: string[] }[] = [
  { key: 'core', title: '核心运行时', desc: '决定 80era 能否启动并安全写入数据', ids: ['os', 'python', 'dependencies', 'api_port', 'data_dir', 'disk'] },
  { key: 'ai', title: '本地 AI 能力', desc: '决定文生图、配音与合成是否可用', ids: ['comfyui', 'gpu', 'ffmpeg'] },
  { key: 'desktop', title: 'Windows 桌面', desc: '决定 WebView2 桌面壳能否运行', ids: ['dotnet', 'webview2'] },
]

const STATUS_META: Record<string, { label: string; icon: typeof CheckCircle2 }> = {
  passed: { label: '正常', icon: CheckCircle2 },
  failed: { label: '异常', icon: XCircle },
  warning: { label: '需注意', icon: AlertTriangle },
  skipped: { label: '未检测', icon: CircleSlash },
}

const uptime = (seconds: number) => {
  if (seconds < 60) return `${seconds} 秒`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
  return `${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分`
}

function CheckRow({ item }: { item: EnvCheck }) {
  const meta = STATUS_META[item.status] || STATUS_META.skipped
  const Icon = meta.icon
  return (
    <div className={`lc-check ${item.status}`}>
      <div className="lc-check-icon"><Icon size={14} /></div>
      <div className="lc-check-body">
        <b>{item.name}<em>{meta.label}</em></b>
        <small>{item.detail}</small>
        {item.status !== 'passed' && item.fix_hint && <span className="lc-fix">建议：{item.fix_hint}</span>}
      </div>
    </div>
  )
}

export default function LauncherCenter() {
  const [report, setReport] = useState<EnvReport | null>(null)
  const [status, setStatus] = useState<LauncherStatus | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [logService, setLogService] = useState('backend')
  const [logs, setLogs] = useState<LauncherLogs | null>(null)

  const load = useCallback(() => {
    setError('')
    api<EnvReport>(apiPaths.environment + '/checks').then(setReport).catch(e => setError(e.message))
    api<LauncherStatus>(apiPaths.launcher + '/status').then(setStatus).catch(e => setError(e.message))
  }, [])

  const loadLogs = useCallback((service: string) => {
    api<LauncherLogs>(`${apiPaths.launcher}/logs?service=${service}&lines=200`)
      .then(setLogs).catch(e => setError(e.message))
  }, [])

  useEffect(() => { load(); loadLogs('backend') }, [load, loadLogs])

  const workerAction = async (action: 'start' | 'stop' | 'restart') => {
    setBusy(action); setError(''); setNotice('')
    try {
      await api(`${apiPaths.launcher}/worker/${action}`, { method: 'POST' })
      setNotice(action === 'start' ? 'Worker 已启动' : action === 'stop' ? 'Worker 已停止' : 'Worker 已重启')
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const summary = report?.summary
  const ready = !!summary && summary.failed === 0

  return (
    <div className="lc-page">
      <div className="lc-head">
        <div><h2>Windows 环境检测与启动器</h2><p>本机实时只读探测；服务启停只作用于预定义进程，不安装依赖、不下载模型</p></div>
        <button className="icon-button" onClick={load} disabled={!!busy} title="重新检测"><RefreshCw size={16} /></button>
      </div>

      {error && <div className="lc-alert bad"><AlertTriangle size={15} /><span>{error}</span><button onClick={() => setError('')}><XCircle size={13} /></button></div>}
      {notice && <div className="lc-alert ok"><CheckCircle2 size={15} /><span>{notice}</span></div>}

      <div className={`lc-hero ${ready ? 'ok' : 'bad'}`}>
        <div className="lc-hero-icon">{ready ? <ShieldCheck size={22} /> : <AlertTriangle size={22} />}</div>
        <div className="lc-hero-main">
          <b>{report ? (ready ? '环境检测通过，可启动使用' : `发现 ${summary?.failed} 项异常，请先按提示处理`) : '正在检测本机环境…'}</b>
          <small>{report ? `检测时间 ${new Date(report.checked_at).toLocaleString('zh-CN', { hour12: false })} · ${report.platform}` : '探测由本机后端实时执行'}</small>
        </div>
        <div className="lc-hero-counts">
          <span className="ok">{summary?.passed ?? 0}<em>正常</em></span>
          <span className="warn">{summary?.warning ?? 0}<em>注意</em></span>
          <span className="bad">{summary?.failed ?? 0}<em>异常</em></span>
        </div>
      </div>

      <div className="lc-services">
        <div className="lc-service">
          <div className="lc-service-head"><span className="lc-service-icon api"><Server size={16} /></span><div><b>本地 API</b><small>由外部启动脚本或桌面壳拉起</small></div><span className={`lc-dot ${status?.api.running ? 'on' : 'off'}`} /></div>
          <div className="lc-service-grid">
            <div><small>状态</small><b>{status?.api.running ? '运行中' : '未连接'}</b></div>
            <div><small>PID / 端口</small><b>{status ? `${status.api.pid} / ${status.api.port}` : '—'}</b></div>
            <div><small>版本</small><b>v{status?.api.version || '—'}</b></div>
            <div><small>运行时长</small><b>{status ? uptime(status.api.uptime_sec) : '—'}</b></div>
          </div>
          <small className="lc-service-note">{status?.api.note}</small>
        </div>
        <div className="lc-service">
          <div className="lc-service-head"><span className="lc-service-icon worker"><Activity size={16} /></span><div><b>生产 Worker</b><small>独立进程，执行 ComfyUI / FFmpeg 任务</small></div><span className={`lc-dot ${status?.worker.running ? 'on' : 'off'}`} /></div>
          <div className="lc-service-grid">
            <div><small>状态</small><b>{status?.worker.running ? `运行中 · PID ${status.worker.pid}` : '未运行'}</b></div>
            <div><small>启动时间</small><b>{status?.worker.started_at ? new Date(status.worker.started_at).toLocaleTimeString('zh-CN', { hour12: false }) : '—'}</b></div>
            <div><small>日志</small><b>{status?.worker.log_path ? 'worker.log' : '—'}</b></div>
            <div><small>说明</small><b>{status?.worker.note || '—'}</b></div>
          </div>
          <div className="lc-service-actions">
            <button onClick={() => workerAction('start')} disabled={!!busy || !!status?.worker.running}><Play size={13} />启动</button>
            <button onClick={() => workerAction('stop')} disabled={!!busy || !status?.worker.running}><Square size={13} />停止</button>
            <button onClick={() => workerAction('restart')} disabled={!!busy}><RefreshCw size={13} />重启</button>
          </div>
        </div>
      </div>

      <div className="lc-section-title"><b>环境检查明细</b><span>共 {summary?.total ?? 0} 项 · 全部只读</span></div>
      <div className="lc-groups">
        {GROUPS.map(group => {
          const items = (report?.checks || []).filter(c => group.ids.includes(c.id))
          return (
            <div className="lc-group" key={group.key}>
              <div className="lc-group-head"><b>{group.title}</b><small>{group.desc}</small></div>
              <div className="lc-group-body">
                {items.length ? items.map(item => <CheckRow key={item.id} item={item} />)
                  : <div className="lc-empty">等待检测结果…</div>}
              </div>
            </div>
          )
        })}
      </div>

      <div className="lc-bottom">
        <div className="lc-cmd">
          <div className="lc-section-title"><b>命令行启动器</b><span>解决"谁来启动 API"的问题</span></div>
          <pre>{`powershell -ExecutionPolicy Bypass -File scripts\\start-80era.ps1 -WithWorker
powershell -ExecutionPolicy Bypass -File scripts\\stop-80era.ps1`}</pre>
          <small>启动脚本只拉起本项目 API / Worker，等待健康检查通过后返回；不会安装依赖、下载模型或改动系统配置。</small>
        </div>
        <div className="lc-logs">
          <div className="lc-log-head">
            <b><Terminal size={14} /> 运行日志</b>
            <div>
              <select value={logService} onChange={e => { setLogService(e.target.value); loadLogs(e.target.value) }}>
                <option value="backend">backend.log</option>
                <option value="worker">worker.log</option>
                <option value="launcher">launcher.log</option>
              </select>
              <button onClick={() => loadLogs(logService)} title="刷新日志"><RefreshCw size={13} /></button>
            </div>
          </div>
          <div className="lc-log-body">
            {logs?.lines.length ? logs.lines.map((line, i) => <div key={i}>{line}</div>)
              : <div className="lc-empty">暂无日志内容（服务尚未启动或日志文件未生成）</div>}
          </div>
          <small className="lc-log-path">{logs?.path}</small>
        </div>
      </div>

      <div className="lc-foot"><Zap size={13} /> 环境检测为只读快照，不会自动修复。GPU 与显存数据来自 nvidia-smi；ComfyUI 状态来自真实 HTTP 探测。</div>
    </div>
  )
}
