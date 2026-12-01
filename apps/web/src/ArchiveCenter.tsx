import { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, Archive, Check, ChevronDown, Download, FileText,
  FolderPlus, FolderTree, HardDrive, LoaderCircle, RefreshCw,
  ShieldCheck, Sparkles, X,
} from 'lucide-react'
import {
  API_BASE, api, apiPaths, type ArchiveFinalize, type ArchiveIngestResult,
  type ArchiveProject, type ArchiveRules, type ArchiveSource,
  type ArchiveTree, type ArchiveValidation,
} from './api'

const fmtSize = (bytes: number = 0) =>
  bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`

const folderLabel: Record<string, string> = {
  missing: '未建立', partial: '待完善', ready: '清单齐全',
}

export default function ArchiveCenter() {
  const [rules, setRules] = useState<ArchiveRules | null>(null)
  const [projects, setProjects] = useState<ArchiveProject[]>([])
  const [sources, setSources] = useState<ArchiveSource[]>([])
  const [scope, setScope] = useState('media_uploads')
  const [selected, setSelected] = useState('')
  const [tree, setTree] = useState<ArchiveTree | null>(null)
  const [validation, setValidation] = useState<ArchiveValidation | null>(null)
  const [sourcePath, setSourcePath] = useState('')
  const [category, setCategory] = useState('01_source')
  const [kind, setKind] = useState('')
  const [note, setNote] = useState('')
  const [allowDuplicate, setAllowDuplicate] = useState(false)
  const [showRules, setShowRules] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [lastIngest, setLastIngest] = useState<ArchiveIngestResult | null>(null)

  const loadSources = useCallback((value: string) => {
    api<{ files: ArchiveSource[]; scopes: string[] }>(`${apiPaths.archive}/sources?scope=${value}&limit=300`)
      .then(data => { setSources(data.files); setSourcePath(prev => data.files.some(f => f.path === prev) ? prev : (data.files[0]?.path || '')) })
      .catch(e => setError(e.message))
  }, [])

  const load = useCallback(() => {
    setError('')
    api<ArchiveRules>(`${apiPaths.archive}/rules`).then(setRules).catch(e => setError(e.message))
    api<{ items: ArchiveProject[] }>(`${apiPaths.archive}/projects`).then(data => {
      setProjects(data.items)
      setSelected(prev => prev && data.items.some(x => x.project_id === prev) ? prev : '')
    }).catch(e => setError(e.message))
  }, [])

  useEffect(load, [load])
  useEffect(() => { loadSources(scope) }, [scope, loadSources])

  const openProject = async (projectId: string) => {
    setSelected(projectId); setTree(null); setValidation(null); setLastIngest(null); setError('')
    try {
      setTree(await api<ArchiveTree>(`${apiPaths.archive}/projects/tree?project_id=${encodeURIComponent(projectId)}`))
    } catch (e) { setError((e as Error).message) }
  }

  const ensure = async (projectId: string) => {
    setBusy('ensure-' + projectId); setError(''); setNotice('')
    try {
      await api(`${apiPaths.archive}/projects/ensure`, { method: 'POST', body: JSON.stringify({ project_id: projectId }) })
      setNotice('项目目录骨架已就绪（已存在的目录与文件保持不变）')
      load()
      if (selected === projectId) openProject(projectId)
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const ingest = async () => {
    if (!selected || !sourcePath) { setError('请先选择项目和来源文件'); return }
    setBusy('ingest'); setError(''); setNotice(''); setLastIngest(null)
    try {
      const result = await api<ArchiveIngestResult>(
        `${apiPaths.archive}/projects/ingest?project_id=${encodeURIComponent(selected)}`,
        { method: 'POST', body: JSON.stringify({ source_path: sourcePath, category, kind, note, allow_duplicate: allowDuplicate }) },
      )
      setLastIngest(result)
      setNotice(result.status === 'duplicate' ? '同内容文件已存在，已跳过，未创建新副本' : `已归档：${result.path}`)
      await openProject(selected)
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const finalize = async () => {
    if (!selected) return
    setBusy('finalize'); setError(''); setNotice(''); setValidation(null)
    try {
      const result = await api<ArchiveFinalize>(`${apiPaths.archive}/projects/finalize?project_id=${encodeURIComponent(selected)}`)
      setNotice(`归档清单已按真实磁盘生成：${result.file_count} 个文件，${fmtSize(result.size_bytes)}`)
      load()
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const validate = async () => {
    if (!selected) return
    setBusy('validate'); setError(''); setNotice('')
    try {
      const result = await api<ArchiveValidation>(`${apiPaths.archive}/projects/validate?project_id=${encodeURIComponent(selected)}`, { method: 'POST' })
      setValidation(result)
      setNotice(result.ok ? `校验通过：${result.checked_files} 个文件哈希一致` : `校验未通过：${result.problems.length} 项问题`)
    } catch (e) { setError((e as Error).message) } finally { setBusy('') }
  }

  const active = projects.find(p => p.project_id === selected)
  const activeCategories = rules?.categories.filter(c => c.id !== '00_project' && c.id !== '99_cache') || []
  const downloadUrl = selected ? `${API_BASE}${apiPaths.archive}/projects/download?project_id=${encodeURIComponent(selected)}` : ''

  return (
    <div className="ac-page">
      <div className="ac-head">
        <div>
          <h2>长期归档与项目目录快照</h2>
          <p>一个项目一个真实目录；「长期归档」是冷存快照，与「交付版本」不同——规则由后端统一定义，结果以磁盘和 SHA256 校验为准</p>
        </div>
        <button className="icon-button" onClick={load} title="刷新"><RefreshCw size={16} /></button>
      </div>

      {error && <div className="ac-alert bad"><AlertTriangle size={15} /><span>{error}</span><button onClick={() => setError('')}><X size={13} /></button></div>}
      {notice && <div className="ac-alert ok"><Check size={15} /><span>{notice}</span><button onClick={() => setNotice('')}><X size={13} /></button></div>}

      <div className="ac-summary">
        <div className="ac-stat"><span><Archive size={17} /></span><div><small>归档项目</small><b>{projects.length}</b><em>以磁盘目录为准</em></div></div>
        <div className="ac-stat"><span><FolderTree size={17} /></span><div><small>目录齐全</small><b>{projects.filter(p => p.folder_status === 'ready').length}</b><em>含归档清单</em></div></div>
        <div className="ac-stat"><span><HardDrive size={17} /></span><div><small>归档体积</small><b>{fmtSize(projects.reduce((s, p) => s + p.size_bytes, 0))}</b><em>缓存不计入</em></div></div>
        <div className="ac-stat"><span><ShieldCheck size={17} /></span><div><small>规则版本</small><b>{rules?.rule_version || '—'}</b><em>单一数据源</em></div></div>
      </div>

      <div className="ac-rules">
        <button className="ac-rules-head" onClick={() => setShowRules(v => !v)}>
          <span><FileText size={15} /><b>归档规则</b><em>{rules?.categories.length || 0} 个固定目录 · {rules?.source_scopes.length || 0} 个来源白名单</em></span>
          <ChevronDown size={16} className={showRules ? 'ac-rot' : ''} />
        </button>
        {showRules && rules && (
          <div className="ac-rules-body">
            <div className="ac-rule-grid">
              <div><small>项目目录</small><code>{rules.folder_template}</code></div>
              <div><small>文件命名</small><code>{rules.naming_template}</code></div>
              <div><small>示例</small><code>{rules.naming_example}</code></div>
              <div><small>归档根目录</small><code>{rules.archive_root}</code></div>
            </div>
            <div className="ac-cats">
              {rules.categories.map(c => <div key={c.id} className="ac-cat"><b>{c.id} {c.name}</b><small>{c.purpose}</small></div>)}
            </div>
            <ul className="ac-ops">{rules.operations.map((op, i) => <li key={i}>{op}</li>)}</ul>
            <p className="ac-note">{rules.note}</p>
          </div>
        )}
      </div>

      <div className="ac-columns">
        <section className="ac-panel">
          <div className="ac-panel-head"><b>项目归档状态</b><small>点击项目查看详情</small></div>
          <div className="ac-project-list">
            {projects.length === 0 && <div className="ac-empty">还没有项目。请先在「项目管理」创建项目。</div>}
            {projects.map(p => (
              <div key={`${p.project_id || p.folder}`} className={`ac-project ${selected === p.project_id ? 'active' : ''}`}>
                <button className="ac-project-main" onClick={() => p.project_id && openProject(p.project_id)} disabled={!p.project_id}>
                  <b>{p.project_name}</b>
                  <small>{p.folder}</small>
                  <span className={`ac-badge ${p.folder_status}`}>{folderLabel[p.folder_status] || p.status}</span>
                </button>
                <div className="ac-project-foot">
                  <span>{p.file_count} 个文件 · {fmtSize(p.size_bytes)}</span>
                  <button onClick={() => ensure(p.project_id!)} disabled={!!busy || !p.project_id}>
                    {busy === 'ensure-' + p.project_id ? <LoaderCircle size={12} className="ac-spin" /> : <FolderPlus size={12} />}
                    {p.folder_status === 'missing' ? '建立目录' : '补全目录'}
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="ac-panel">
          <div className="ac-panel-head">
            <b>{active ? active.project_name : '项目详情'}</b>
            <small>{active ? active.folder : '选择一个项目开始归档'}</small>
          </div>
          {!selected ? <div className="ac-empty">请先在左侧选择项目</div> : (
            <div className="ac-detail">
              <div className="ac-toolbar">
                <button onClick={finalize} disabled={!!busy}><Sparkles size={13} />生成清单</button>
                <button onClick={validate} disabled={!!busy}><ShieldCheck size={13} />校验哈希</button>
                <a className={`ac-download ${!tree?.file_count ? 'disabled' : ''}`} href={downloadUrl}>
                  <Download size={13} />下载 ZIP
                </a>
              </div>

              <div className="ac-ingest">
                <div className="ac-ingest-title">归档素材 <small>复制而非移动，源文件保持原样</small></div>
                <div className="ac-form-grid">
                  <label>来源范围<select value={scope} onChange={e => setScope(e.target.value)} disabled={!!busy}>
                    {(rules?.source_scopes || ['media_uploads']).map(s => <option key={s} value={s}>{s}</option>)}
                  </select></label>
                  <label>来源文件<select value={sourcePath} onChange={e => setSourcePath(e.target.value)} disabled={!!busy}>
                    {sources.length === 0 && <option value="">（该范围暂无文件）</option>}
                    {sources.map(s => <option key={s.path} value={s.path}>{s.path.split('/').slice(-1)[0]} · {fmtSize(s.size_bytes)}</option>)}
                  </select></label>
                  <label>归档目录<select value={category} onChange={e => setCategory(e.target.value)} disabled={!!busy}>
                    {activeCategories.map(c => <option key={c.id} value={c.id}>{c.id} {c.name}</option>)}
                  </select></label>
                  <label>类型标记<input value={kind} onChange={e => setKind(e.target.value)} placeholder="留空则用目录编号" disabled={!!busy} /></label>
                </div>
                <label className="ac-note-input">备注<input value={note} onChange={e => setNote(e.target.value)} placeholder="可选：来源说明、用途" disabled={!!busy} /></label>
                <div className="ac-ingest-foot">
                  <label className="ac-check"><input type="checkbox" checked={allowDuplicate} onChange={e => setAllowDuplicate(e.target.checked)} />同内容也另存副本</label>
                  <button className="ac-primary" onClick={ingest} disabled={!!busy || !sourcePath}>
                    {busy === 'ingest' ? <LoaderCircle size={13} className="ac-spin" /> : <Archive size={13} />}归档到项目目录
                  </button>
                </div>
                {lastIngest && <div className={`ac-ingest-result ${lastIngest.status}`}>
                  {lastIngest.status} · {lastIngest.path} · SHA256 {lastIngest.sha256.slice(0, 16)}…
                </div>}
              </div>

              {validation && (
                <div className={`ac-validation ${validation.ok ? 'ok' : 'bad'}`}>
                  <b>{validation.ok ? '校验通过' : `校验发现 ${validation.problems.length} 项问题`}</b>
                  <small>已校验 {validation.checked_files} 个文件 · {validation.manifest_path}</small>
                  {validation.problems.map((p, i) => <div key={i} className="ac-issue">✕ {p}</div>)}
                  {validation.warnings.map((p, i) => <div key={i} className="ac-issue warn">! {p}</div>)}
                </div>
              )}

              {!tree ? <div className="ac-empty">正在读取目录…</div> : (
                <div className="ac-tree">
                  {tree.categories.filter(c => c.files.length > 0).map(c => (
                    <div key={c.id} className="ac-tree-group">
                      <div className="ac-tree-head"><b>{c.id} {activeCategories.find(x => x.id === c.id)?.name || ''}</b><small>{c.files.length} 个文件</small></div>
                      {c.files.map(f => <div key={f.path} className="ac-file">
                        <FileText size={12} />
                        <span className="ac-file-name" title={f.path}>{f.name}</span>
                        <small>{f.source ? f.source.split('/').slice(-1)[0] : '手动放置'}</small>
                        <em>{fmtSize(f.size_bytes)}</em>
                      </div>)}
                    </div>
                  ))}
                  {tree.file_count === 0 && <div className="ac-empty">目录已建立，还没有归档文件</div>}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
