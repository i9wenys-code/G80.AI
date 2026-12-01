import CleanupBackups from './CleanupBackups'
import { Fragment, useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, Check, ChevronDown, Database, Download, FileArchive,
  HardDrive, History, LoaderCircle, RefreshCw, RotateCcw, ShieldCheck,
  Trash2, X,
} from 'lucide-react'
import {
  API_BASE, api, apiPaths, type BackupList, type BackupManifest,
  type BackupStatus, type BackupSummary, type BackupVerify, type RestoreResult,
} from './api'

const fmtSize = (bytes: number = 0) =>
  bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`

const fmtTime = (value?: string | null) =>
  value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'

export default function BackupCenter() {
  const [status, setStatus] = useState<BackupStatus | null>(null)
  const [list, setList] = useState<BackupList | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [openId, setOpenId] = useState('')
  const [detail, setDetail] = useState<BackupManifest | null>(null)
  const [verifies, setVerifies] = useState<Record<string, BackupVerify>>({})
  const [restoreTarget, setRestoreTarget] = useState<BackupSummary | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const [restoreResult, setRestoreResult] = useState<RestoreResult | null>(null)

  const load = useCallback(() => {
    setError('')
    api<BackupStatus>(apiPaths.backup + '/status').then(setStatus).catch(e => setError(e.message))
    api<BackupList>(apiPaths.backup).then(setList).catch(e => setError(e.message))
  }, [])

  useEffect(load, [load])

  const create = async () => {
    setBusy('create'); setError(''); setNotice('')
    try {
      const created = await api<BackupSummary>(apiPaths.backup, {
        method: 'POST', body: JSON.stringify({ note, label: 'manual' }),
      })
      setNotice(`备份完成：${created.id}，共 ${created.file_count} 个文件`)
      setNote('')
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const toggleDetail = async (id: string) => {
    if (openId === id) { setOpenId(''); setDetail(null); return }
    setOpenId(id); setDetail(null); setError('')
    try {
      setDetail(await api<BackupManifest>(`${apiPaths.backup}/${id}`))
    } catch (e) { setError((e as Error).message) }
  }

  const verify = async (id: string) => {
    setBusy('verify-' + id); setError(''); setNotice('')
    try {
      const result = await api<BackupVerify>(`${apiPaths.backup}/${id}/verify`, { method: 'POST' })
      setVerifies(prev => ({ ...prev, [id]: result }))
      setNotice(result.ok ? `备份 ${id} 校验通过（${result.checked_files} 个文件）` : `备份 ${id} 校验失败，请勿恢复`)
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const remove = async (id: string) => {
    if (!window.confirm(`确定删除备份 ${id}？此操作不可撤销。`)) return
    setBusy('delete-' + id); setError(''); setNotice('')
    try {
      await api(`${apiPaths.backup}/${id}`, { method: 'DELETE' })
      setNotice(`备份 ${id} 已删除`)
      if (openId === id) { setOpenId(''); setDetail(null) }
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const doRestore = async () => {
    if (!restoreTarget || confirmText !== restoreTarget.id) return
    const id = restoreTarget.id
    setBusy('restore'); setError(''); setNotice(''); setRestoreResult(null)
    try {
      const result = await api<RestoreResult>(`${apiPaths.backup}/${id}/restore`, {
        method: 'POST', body: JSON.stringify({ confirm: true }),
      })
      setRestoreResult(result)
      setNotice(`恢复完成：已还原 ${result.restored_files} 个文件，${result.quarantined_files} 个现存文件被隔离`)
      setRestoreTarget(null); setConfirmText('')
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const canRestore = !!status?.database.exists

  return (
    <div className="bc-page">
      <div className="bc-head">
        <div><h2>一键备份与恢复</h2><p>为项目数据建立可校验的快照；恢复前自动隔离现场，失败可回滚</p></div>
        <button className="icon-button" onClick={load} title="刷新"><RefreshCw size={16} /></button>
      </div>

      {error && <div className="bc-alert bad"><AlertTriangle size={15} /><span>{error}</span><button onClick={() => setError('')}><X size={13} /></button></div>}
      {notice && <div className="bc-alert ok"><Check size={15} /><span>{notice}</span><button onClick={() => setNotice('')}><X size={13} /></button></div>}

      <div className="bc-overview">
        <div className="bc-stat"><span className="bc-stat-icon"><Database size={17} /></span><div><small>数据库</small><b>{status?.database.exists ? fmtSize(status.database.size_bytes) : '未初始化'}</b><em>{status?.database.path || '—'}</em></div></div>
        <div className="bc-stat"><span className="bc-stat-icon"><HardDrive size={17} /></span><div><small>受管文件</small><b>{Object.values(status?.scopes || {}).reduce((sum, s) => sum + s.files, 0)} 个</b><em>{fmtSize(Object.values(status?.scopes || {}).reduce((sum, s) => sum + s.size_bytes, 0))}</em></div></div>
        <div className="bc-stat"><span className="bc-stat-icon"><FileArchive size={17} /></span><div><small>已有备份</small><b>{status?.backup_count ?? 0} 份</b><em>{fmtSize(list?.total_size_bytes || 0)}</em></div></div>
        <div className="bc-stat"><span className="bc-stat-icon"><History size={17} /></span><div><small>最近备份</small><b className="bc-small-value">{fmtTime(status?.last_backup_at)}</b><em>SQLite 一致性快照</em></div></div>
      </div>

      <div className="bc-scopes">
        {status && Object.entries(status.scopes).map(([name, info]) => (
          <span key={name} className="bc-scope">{name}<b>{info.files}</b><em>{fmtSize(info.size_bytes)}</em></span>
        ))}
      </div>

      <div className="bc-create">
        <div className="bc-create-main">
          <b>创建新备份</b>
          <small>数据库使用 SQLite 在线备份 API 生成一致性快照；素材、音频、工作流与生成产物逐文件记录 SHA256。</small>
          <input value={note} onChange={e => setNote(e.target.value)} placeholder="备份备注（可选），例如：交付前快照" maxLength={300} />
        </div>
        <button className="bc-primary" onClick={create} disabled={!!busy}>
          {busy === 'create' ? <LoaderCircle size={15} className="spin" /> : <FileArchive size={15} />}
          {busy === 'create' ? '正在备份…' : '一键备份'}
        </button>
      </div>

      <div className="bc-notice"><ShieldCheck size={14} />
        <span>{status?.note || '仅备份应用数据，不包含源码、模型权重与 API Key。'}</span>
      </div>

      <div className="bc-section-title"><b>备份列表</b><span>{list?.count ?? 0} 份</span></div>
      <div className="bc-table-wrap">
        <table className="bc-table">
          <thead><tr><th>创建时间</th><th>备份 ID</th><th>备注</th><th>文件 / 大小</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>
            {(list?.backups || []).map(item => {
              const check = verifies[item.id]
              const expanded = openId === item.id
              return (
                <Fragment key={item.id}>
                  <tr className={expanded ? 'expanded' : ''}>
                    <td>{fmtTime(item.created_at)}</td>
                    <td><code>{item.id}</code>{item.label === 'pre-restore' && <span className="bc-tag">恢复前快照</span>}</td>
                    <td>{item.note || <em className="bc-muted">无备注</em>}</td>
                    <td>{item.file_count ?? '—'} 个 · {fmtSize(item.size_bytes)}</td>
                    <td>
                      {item.status !== 'ok' ? <span className="bc-pill bad">清单异常</span>
                        : check ? <span className={`bc-pill ${check.ok ? 'ok' : 'bad'}`}>{check.ok ? '校验通过' : '校验失败'}</span>
                          : <span className="bc-pill">未校验</span>}
                    </td>
                    <td>
                      <div className="bc-actions">
                        <button onClick={() => toggleDetail(item.id)} title="详情">{expanded ? <ChevronDown size={14} /> : <FileArchive size={14} />}详情</button>
                        <button onClick={() => verify(item.id)} disabled={!!busy} title="校验"><ShieldCheck size={14} />校验</button>
                        <a href={`${API_BASE}${apiPaths.backup}/${item.id}/download`} title="下载 ZIP"><Download size={14} />下载</a>
                        <button className="restore" disabled={!canRestore || !!busy} onClick={() => { setRestoreTarget(item); setConfirmText(''); setError('') }} title="恢复"><RotateCcw size={14} />恢复</button>
                        <button className="danger" onClick={() => remove(item.id)} disabled={!!busy} title="删除"><Trash2 size={14} /></button>
                      </div>
                    </td>
                  </tr>
                  {expanded && <tr className="bc-detail-row"><td colSpan={6}>
                    {!detail ? <div className="bc-detail-loading"><LoaderCircle size={14} className="spin" />读取备份清单…</div>
                      : <div className="bc-detail">
                        <div className="bc-detail-grid">
                          <div><small>格式 / 版本</small><b>{detail.format} · v{detail.version}</b></div>
                          <div><small>快照方式</small><b>{detail.snapshot_mode === 'sqlite' ? 'SQLite 一致性快照' : '文件级原样复制'}</b></div>
                          <div><small>数据库完整性</small><b>{detail.database.integrity_check}</b></div>
                          <div><small>合计</small><b>{detail.totals.file_count} 文件 · {fmtSize(detail.totals.size_bytes)}</b></div>
                        </div>
                        <div className="bc-detail-tables">
                          {Object.entries(detail.database.table_counts || {}).map(([table, count]) => <span key={table}>{table}<b>{count}</b></span>)}
                        </div>
                        <div className="bc-detail-files">
                          {detail.files.slice(0, 12).map(file => <div key={file.path}><span>{file.path}</span><em>{fmtSize(file.size_bytes)}</em></div>)}
                          {detail.files.length > 12 && <small>另有 {detail.files.length - 12} 个文件，完整清单见下载的 manifest.json</small>}
                        </div>
                        {check && !check.ok && <div className="bc-problems">{check.problems.map((p, i) => <div key={i}>{p}</div>)}</div>}
                      </div>}
                  </td></tr>}
                </Fragment>
              )
            })}
            {!list?.backups.length && <tr><td colSpan={6} className="bc-empty">还没有备份。点击右上角「一键备份」创建第一份可恢复快照。</td></tr>}
          </tbody>
        </table>
      </div>

      <CleanupBackups/>
      {restoreResult && <div className="bc-result">
        <b><Check size={15} /> 恢复完成</b>
        <div className="bc-result-grid">
          <div><small>还原文件</small><b>{restoreResult.restored_files}</b></div>
          <div><small>隔离文件</small><b>{restoreResult.quarantined_files}</b></div>
          <div><small>数据库校验</small><b>{restoreResult.db_integrity}</b></div>
          <div><small>恢复前快照</small><b>{restoreResult.pre_restore_backup_id}</b></div>
        </div>
        {restoreResult.quarantined_extra_files.length > 0 && <p>备份中不存在的新增文件已隔离：{restoreResult.quarantined_extra_files.join('、')}</p>}
        <small>{restoreResult.note}</small>
      </div>}

      {restoreTarget && <div className="bc-modal-backdrop" onMouseDown={() => { setRestoreTarget(null); setConfirmText('') }}>
        <div className="bc-modal" onMouseDown={e => e.stopPropagation()}>
          <div className="bc-modal-title"><AlertTriangle size={18} color="#c9793e" /><h3>确认恢复备份</h3></div>
          <div className="bc-modal-warn">
            恢复会覆盖当前数据库与全部受管素材。系统会先自动生成「恢复前快照」，并把被替换的现存文件移入隔离区，而不是直接删除。
            恢复期间请勿运行生成任务。
          </div>
          <div className="bc-modal-target"><span>目标备份</span><code>{restoreTarget.id}</code></div>
          <label className="bc-modal-label">请输入上方备份 ID 以确认：
            <input value={confirmText} onChange={e => setConfirmText(e.target.value)} placeholder={restoreTarget.id} autoFocus />
          </label>
          <div className="bc-modal-actions">
            <button onClick={() => { setRestoreTarget(null); setConfirmText('') }}>取消</button>
            <button className="bc-danger-btn" disabled={confirmText !== restoreTarget.id || !!busy} onClick={doRestore}>
              {busy === 'restore' ? <LoaderCircle size={14} className="spin" /> : <RotateCcw size={14} />}
              {busy === 'restore' ? '正在恢复…' : '确认恢复'}
            </button>
          </div>
        </div>
      </div>}
    </div>
  )
}
