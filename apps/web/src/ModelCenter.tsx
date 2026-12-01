import { useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Activity, AlertTriangle, Box, Check, ChevronDown, CircleSlash, Cloud, Cpu, FileJson,
  Link2, Monitor, Plus, RefreshCw, Search, ShieldCheck, Trash2, X,
} from 'lucide-react'
import {
  api, apiPaths, type McCatalog, type McCatalogItem, type McFacets, type McModel, type McStats,
  type McWorkflow,
} from './api'

type Notice = { kind: 'ok' | 'err'; text: string }

// 关掉「有新模型」提示时记住清单版本；版本一变（升级带进新清单）提示重新出现。
const CATALOG_DISMISSED_KEY = '80era.mcCatalogDismissed'

const CATEGORY_LABEL: Record<string, string> = {
  image: '图片', video: '视频', audio: '音频', '3d': '3D', llm: '语言',
  vision: '视觉', edit: '编辑', enhance: '增强', image_video_audio: '多模态',
}

function StatusTag({ status }: { status: string }) {
  const ready = status.startsWith('READY_')
  const bad = status === 'ERROR' || status === 'DISABLED'
  return <em className={`mc-status ${ready ? 'ready' : bad ? 'bad' : 'pending'}`}>{status}</em>
}

function Empty({ children }: { children: ReactNode }) {
  return <div className="mc-empty">{children}</div>
}

const INTEGRATION_LABEL: Record<string, string> = {
  registry: '需登记', pipeline: '内置工作流', adapter: '本地适配器', planned: '仅候选',
}

function CatalogHint({ catalog, open, onToggle, onDismiss, onRegister }: {
  catalog: McCatalog
  open: boolean
  onToggle: () => void
  onDismiss: () => void
  onRegister: (item: McCatalogItem) => void
}) {
  const actionable = catalog.missing.filter((i) => i.integration === 'registry')
  const planned = catalog.missing.filter((i) => i.integration === 'planned')
  // 只有「该登记却没登记」才算需要动手；仅候选的只是记录，用中性色，免得天天亮黄条。
  const warn = actionable.length > 0
  const title = actionable.length
    ? `清单里有 ${actionable.length} 个模型，本机还没登记`
    : planned.length
      ? `清单里有 ${planned.length} 个候选模型，本机没有工作流也没适配器`
      : `模型清单 ${catalog.version}：没有新增条目`
  // 三档配色：需登记=暖色提醒，只有候选=灰白（只是记录，不该看着像好消息），全对上=绿色。
  const tone = warn ? '' : planned.length ? ' neutral' : ' quiet'
  return (
    <div className={`mc-catalog${tone}`}>
      <div className="mc-catalog-head">
        {warn ? <AlertTriangle size={13}/> : planned.length ? <Box size={13}/> : <Check size={13}/>}
        <div className="mc-catalog-title">
          <b>{title}</b>
          <small>
            {catalog.counts.matched} 项已登记 · {catalog.counts.built_in} 项由工作流或本地适配器直接驱动
            {planned.length ? ` · ${planned.length} 项仅候选` : ''}
          </small>
        </div>
        <div className="mc-catalog-tools">
          <button className="mc-btn tiny" onClick={onToggle}>{open ? '收起' : '看清单'}</button>
          <button className="mc-icon" title="关闭提示" onClick={onDismiss}><X size={12}/></button>
        </div>
      </div>
      <p className="mc-catalog-note">{catalog.note}</p>
      {open && <div className="mc-catalog-body">
        {[...actionable, ...planned].length === 0
          ? <Empty>清单里的每一条本机都认得了。新增模型会在工作台升级后出现在这里。</Empty>
          : (
            <table className="mc-table">
              <thead><tr><th>模型</th><th>类别</th><th>清单版本</th><th>显存</th><th>说明</th><th>操作</th></tr></thead>
              <tbody>{[...actionable, ...planned].map((item) => (
                <tr key={item.id}>
                  <td><b>{item.name}</b><small>{item.id}{item.family ? ` · ${item.family}` : ''}</small></td>
                  <td>{CATEGORY_LABEL[item.category] || item.category}
                    <small>{[item.direction, INTEGRATION_LABEL[item.integration]].filter(Boolean).join(' · ')}</small></td>
                  <td>{item.latest || '—'}</td>
                  <td>{item.vram || '—'}</td>
                  <td className="mc-catalog-note-cell">{item.note || '—'}</td>
                  <td>{item.integration === 'registry'
                    ? <button className="mc-btn tiny" onClick={() => onRegister(item)}>登记</button>
                    : <span className="mc-muted">未接入</span>}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
      </div>}
    </div>
  )
}

export default function ModelCenter() {
  const [models, setModels] = useState<McModel[]>([])
  const [workflows, setWorkflows] = useState<McWorkflow[]>([])
  const [stats, setStats] = useState<McStats | null>(null)
  const [facets, setFacets] = useState<McFacets | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [cat, setCat] = useState('')
  const [provider, setProvider] = useState('')
  const [runtime, setRuntime] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const [showCreate, setShowCreate] = useState(false)
  const [showWorkflow, setShowWorkflow] = useState(false)
  // 离线清单对比：/catalog 是新增接口，旧后端没有，所以单独取、单独失败，不能拖垮整页。
  const [catalog, setCatalog] = useState<McCatalog | null>(null)
  const [catalogOpen, setCatalogOpen] = useState(false)
  // 关掉的提示按清单版本记：升级带进新清单后版本变了，提示会再出现一次。
  const [catalogOff, setCatalogOff] = useState(false)

  // 新建模型表单
  const [form, setForm] = useState({
    id: '', name: '', provider_id: 'comfyui', category: 'image',
    modality: 'image', execution_mode: 'local', adapter: 'comfyui', description: '',
  })
  // 新建工作流表单
  const [wfForm, setWfForm] = useState({ name: '', api_format: '' })
  const [bindTarget, setBindTarget] = useState('')
  const [detectResult, setDetectResult] = useState<{ missing: string[]; message: string } | null>(null)

  function flash(kind: 'ok' | 'err', text: string) {
    setNotice({ kind, text })
    window.setTimeout(() => setNotice(null), 5000)
  }

  async function load() {
    setLoading(true)
    try {
      const P = apiPaths.modelCenter
      const [m, w, s, f] = await Promise.all([
        api<{ items: McModel[] }>(P + '/models'),
        api<{ items: McWorkflow[] }>(P + '/workflows'),
        api<McStats>(P + '/stats'),
        api<McFacets>(P + '/facets'),
      ])
      setModels(m.items); setWorkflows(w.items); setStats(s); setFacets(f)
    } catch (e) {
      flash('err', e instanceof Error ? e.message : '加载模型中心失败')
    } finally {
      setLoading(false)
    }
  }

  async function loadCatalog() {
    try {
      const c = await api<McCatalog>(apiPaths.modelCenter + '/catalog')
      setCatalog(c)
      try {
        setCatalogOff(localStorage.getItem(CATALOG_DISMISSED_KEY) === c.version)
      } catch { /* 存储不可用时每次都显示，不丢功能。 */ }
    } catch {
      // 旧后端没有 /catalog（重建后端前就是这样）。这不是错误，静默跳过。
      setCatalog(null)
    }
  }

  function dismissCatalog() {
    setCatalogOff(true)
    if (catalog) {
      try { localStorage.setItem(CATALOG_DISMISSED_KEY, catalog.version) } catch { /* 同上 */ }
    }
  }

  useEffect(() => { load(); loadCatalog() }, [])

  const filtered = useMemo(() => models.filter((m) => {
    if (cat && m.category !== cat) return false
    if (provider && m.provider_id !== provider) return false
    if (runtime && m.execution_mode !== runtime) return false
    if (statusFilter && m.status !== statusFilter) return false
    if (query) {
      const q = query.toLowerCase()
      if (!`${m.id} ${m.name} ${m.description || ''} ${m.provider_id}`.toLowerCase().includes(q)) return false
    }
    return true
  }), [models, cat, provider, runtime, statusFilter, query])

  const active = models.find((m) => m.id === selected) || null

  // 红灯自检：本机 ComfyUI 探不通、或工作流库还空着时给一段人话。
  // 全绿时不占地方——提示只在真有可能被误读成「坏了」的时候出现。
  const hint = useMemo(() => {
    if (!models.length) return ''
    const unreachable = models.filter(
      (m) => m.status === 'ERROR' && /不可达|WinError 10061/.test(m.last_test_message || ''),
    )
    if (!unreachable.length && stats?.workflows) return ''
    const bits: string[] = []
    if (unreachable.length) {
      bits.push(`有 ${unreachable.length} 个本地模型探测失败（${unreachable.map((m) => m.id).join('、')}）。`
        + '其中「WinError 10061」就是 8188 端口没人监听，也就是 ComfyUI 没开。')
    }
    if (!stats?.workflows) {
      bits.push('工作流库还是空的：没绑工作流的本地模型，就算 ComfyUI 起来也只能测到「/system_stats 可达」，测不到节点和权重。')
    }
    bits.push('这些红绿不影响出片——出片是直接去 ComfyUI 的工作流目录按文件名找文件，不看这一页的状态。')
    return bits.join(' ')
  }, [models, stats])

  async function createModel() {
    if (!form.id.trim() || !form.name.trim()) { flash('err', '请填写模型 ID 和显示名称'); return }
    try {
      await api(apiPaths.modelCenter + '/models', {
        method: 'POST', body: JSON.stringify(form),
      })
      setShowCreate(false)
      setForm({ id: '', name: '', provider_id: 'comfyui', category: 'image', modality: 'image', execution_mode: 'local', adapter: 'comfyui', description: '' })
      flash('ok', '模型已登记（状态 PENDING，需连接测试才能标记就绪）')
      await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '创建失败') }
  }

  async function toggleEnabled(m: McModel) {
    try {
      await api(`${apiPaths.modelCenter}/models/${encodeURIComponent(m.id)}/enabled`, {
        method: 'POST', body: JSON.stringify({ enabled: !m.enabled }),
      })
      await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '启停失败') }
  }

  async function deleteModel(m: McModel) {
    if (!window.confirm(`确认删除模型「${m.name}」？此操作不可撤销。`)) return
    try {
      await api(`${apiPaths.modelCenter}/models/${encodeURIComponent(m.id)}`, { method: 'DELETE' })
      if (selected === m.id) setSelected(null)
      flash('ok', '已删除模型'); await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '删除失败') }
  }

  async function testModel(m: McModel) {
    try {
      const r = await api<McModel>(`${apiPaths.modelCenter}/models/${encodeURIComponent(m.id)}/test`, { method: 'POST' })
      setModels((prev) => prev.map((x) => x.id === r.id ? r : x))
      flash(r.status.startsWith('READY_') ? 'ok' : 'err',
        r.last_test_message || `连接测试完成：${r.status}`)
    } catch (e) { flash('err', e instanceof Error ? e.message : '连接测试失败') }
  }

  async function createWorkflow() {
    let parsed: Record<string, unknown>
    try { parsed = JSON.parse(wfForm.api_format) } catch { flash('err', '工作流内容不是合法 JSON'); return }
    if (!parsed || Array.isArray(parsed)) { flash('err', '工作流必须是 ComfyUI API-format JSON 对象'); return }
    try {
      await api(apiPaths.modelCenter + '/workflows', {
        method: 'POST', body: JSON.stringify({ name: wfForm.name, api_format: parsed, source: 'imported' }),
      })
      setWfForm({ name: '', api_format: '' })
      flash('ok', '工作流已导入'); await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '导入工作流失败') }
  }

  async function bindWorkflow(mid: string, wid: string, makeDefault: boolean) {
    try {
      const r = await api<{ workflow_path?: string }>(`${apiPaths.modelCenter}/models/${encodeURIComponent(mid)}/workflows/${encodeURIComponent(wid)}`, {
        method: 'POST', body: JSON.stringify({ default: makeDefault }),
      })
      flash('ok', r.workflow_path ? '已绑定并设为默认工作流' : '已绑定工作流')
      await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '绑定失败') }
  }

  async function unbindWorkflow(mid: string, wid: string) {
    try {
      await api(`${apiPaths.modelCenter}/models/${encodeURIComponent(mid)}/workflows/${encodeURIComponent(wid)}`, { method: 'DELETE' })
      flash('ok', '已解除绑定'); await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '解绑失败') }
  }

  async function detectNodes(w: McWorkflow) {
    try {
      const r = await api<{ detected: boolean; missing_nodes?: string[]; message?: string; reason?: string }>(
        `${apiPaths.modelCenter}/workflows/${encodeURIComponent(w.id)}/detect-nodes`, { method: 'POST' })
      setDetectResult({ missing: r.missing_nodes || [], message: r.message || r.reason || '' })
      flash(r.detected ? 'ok' : 'err', r.message || r.reason || '检测完成')
      await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '节点检测失败') }
  }

  async function deleteWorkflow(w: McWorkflow) {
    if (!window.confirm(`确认删除工作流「${w.name}」？相关绑定也会解除。`)) return
    try {
      await api(`${apiPaths.modelCenter}/workflows/${encodeURIComponent(w.id)}`, { method: 'DELETE' })
      flash('ok', '已删除工作流'); await load()
    } catch (e) { flash('err', e instanceof Error ? e.message : '删除工作流失败') }
  }

  return (
    <div className="mc-page">
      <div className="page-title">
        <div><h1>模型中心</h1><p>统一登记本地与云端模型，绑定 ComfyUI 工作流；登记不等于已接入。</p></div>
        <button className="mc-btn primary" onClick={() => setShowCreate(!showCreate)}><Plus size={13}/> 登记模型</button>
      </div>

      {notice && <div className={`mc-notice ${notice.kind}`}>{notice.kind === 'ok' ? <Check size={13}/> : <AlertTriangle size={13}/>}<span>{notice.text}</span><button onClick={() => setNotice(null)}><X size={12}/></button></div>}

      {hint && <div className="mc-hint">
        <AlertTriangle size={13}/>
        <div>
          <b>红色多半是 ComfyUI 没启动，不是配置错</b>
          <p>{hint}</p>
          <details>
            <summary>怎么把它变绿</summary>
            <ol>
              <li>启动 ComfyUI，浏览器打开 <code>http://127.0.0.1:8188</code> 确认能进。</li>
              <li>本地模型要先有工作流：关掉工作台窗口 → 双击 <code>80era-开始.cmd</code> → 选 <code>[m] 配模型工作流</code>。</li>
              <li>回这一页点该行的「连接测试」（闪电图标）。READY 只会由真实探测写入，登记和绑定都不会自己变绿。</li>
            </ol>
          </details>
        </div>
      </div>}

      {catalog && !catalogOff && <CatalogHint
        catalog={catalog}
        open={catalogOpen}
        onToggle={() => setCatalogOpen(!catalogOpen)}
        onDismiss={dismissCatalog}
        onRegister={(item) => {
          setForm({
            id: item.id, name: item.name, provider_id: 'comfyui',
            category: item.category || 'image', modality: item.modality || item.category || 'image',
            execution_mode: 'local', adapter: 'comfyui',
            description: item.note || '',
          })
          setShowCreate(true)
          setCatalogOpen(false)
        }}
      />}

      {showCreate && <div className="mc-panel mc-create">
        <div className="editor-panel-heading"><b><Plus size={13}/> 登记新模型</b><small>仅登记元数据；状态固定为 PENDING，连接测试通过后才可标记就绪。</small></div>
        <div className="mc-form-grid">
          <label>模型 ID<input value={form.id} onChange={(e) => setForm({ ...form, id: e.target.value })} placeholder="如 wan22-local-custom"/></label>
          <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如 Wan 2.2 本地工作流"/></label>
          <label>Provider<input value={form.provider_id} onChange={(e) => setForm({ ...form, provider_id: e.target.value })}/></label>
          <label>分类<select value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })}>
            {Object.entries(CATEGORY_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
          <label>运行方式<select value={form.execution_mode} onChange={(e) => setForm({ ...form, execution_mode: e.target.value })}>
            <option value="local">LOCAL 本地</option><option value="cloud">API 云端</option><option value="hybrid">HYBRID 混合</option>
          </select></label>
          <label>适配器<input value={form.adapter} onChange={(e) => setForm({ ...form, adapter: e.target.value })} placeholder="comfyui"/></label>
        </div>
        <div className="mc-form-actions"><button className="mc-btn primary" onClick={createModel}>保存登记</button><button className="mc-btn" onClick={() => setShowCreate(false)}>取消</button></div>
      </div>}

      <div className="mc-stats">
        <div><span>登记模型</span><strong>{stats?.total ?? '—'}</strong><small>全部条目</small></div>
        <div><span>已验证</span><strong className="ok">{stats?.ready ?? '—'}</strong><small>仅连接测试通过</small></div>
        <div><span>待验证</span><strong className="pending">{stats?.pending ?? '—'}</strong><small>PENDING</small></div>
        <div><span>工作流</span><strong>{stats?.workflows ?? '—'}</strong><small>绑定 {stats?.bindings ?? 0} 条</small></div>
      </div>

      <div className="mc-toolbar">
        <div className="mc-search"><Search size={13}/><input aria-label="搜索模型" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索名称 / ID / 描述"/></div>
        <select aria-label="按分类筛选" value={cat} onChange={(e) => setCat(e.target.value)}><option value="">全部分类</option>{(facets?.categories || []).map((x) => <option key={x} value={x}>{CATEGORY_LABEL[x] || x}</option>)}</select>
        <select aria-label="按厂商筛选" value={provider} onChange={(e) => setProvider(e.target.value)}><option value="">全部厂商</option>{(facets?.providers || []).map((x) => <option key={x} value={x}>{x}</option>)}</select>
        <select aria-label="按运行方式筛选" value={runtime} onChange={(e) => setRuntime(e.target.value)}><option value="">全部运行方式</option>{(facets?.runtimes || []).map((x) => <option key={x} value={x}>{x.toUpperCase()}</option>)}</select>
        <select aria-label="按状态筛选" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}><option value="">全部状态</option>{(facets?.statuses || []).map((x) => <option key={x} value={x}>{x}</option>)}</select>
        <button className="mc-btn" onClick={load} title="刷新"><RefreshCw size={12}/></button>
      </div>

      <div className="mc-panel">
        <div className="editor-panel-heading"><b><Box size={13}/> 模型注册表</b><small>显示 {filtered.length} / {models.length} 条；READY_* 只能由连接测试写入。</small></div>
        {loading ? <Empty>加载中…</Empty> : filtered.length === 0 ? <Empty>没有符合条件的模型。可以点右上角「登记模型」新增。</Empty> : (
          <table className="mc-table">
            <thead><tr><th>模型</th><th>厂商 / 分类</th><th>运行方式</th><th>状态</th><th>工作流</th><th>操作</th></tr></thead>
            <tbody>{filtered.map((m) => (
              <tr key={m.id} className={selected === m.id ? 'selected' : ''} onClick={() => setSelected(m.id)}>
                <td><b>{m.name}</b><small>{m.id}</small></td>
                <td>{m.provider_id}<small>{CATEGORY_LABEL[m.category] || m.category}</small></td>
                <td><span className="mc-runtime">{m.execution_mode === 'local' ? <Monitor size={11}/> : m.execution_mode === 'cloud' ? <Cloud size={11}/> : <Cpu size={11}/>}{m.execution_mode.toUpperCase()}</span></td>
                <td><StatusTag status={m.status}/>{!m.enabled && <em className="mc-status bad">DISABLED</em>}</td>
                <td>{m.workflow_count > 0 ? <span className="mc-bound"><Link2 size={11}/> {m.workflow_count} 个</span> : <span className="mc-muted">未绑定</span>}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <button className="mc-icon" title="连接测试" onClick={() => testModel(m)}><Activity size={12}/></button>
                  <button className="mc-icon" title={m.enabled ? '停用' : '启用'} onClick={() => toggleEnabled(m)}>{m.enabled ? <CircleSlash size={12}/> : <Check size={12}/>}</button>
                  <button className="mc-icon danger" title="删除" onClick={() => deleteModel(m)}><Trash2 size={12}/></button>
                </td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>

      {active && <div className="mc-panel mc-detail">
        <div className="editor-panel-heading"><b><ChevronDown size={13}/> 模型详情：{active.name}</b><small>{active.id} · {active.adapter}</small></div>
        <div className="mc-detail-grid">
          <div><span>状态</span><StatusTag status={active.status}/></div>
          <div><span>能力标签</span><b>{active.capabilities.length ? active.capabilities.join(' / ') : '—'}</b></div>
          <div><span>版本 / 家族</span><b>{active.version || '—'} / {active.family || '—'}</b></div>
          <div><span>最近验证</span><b>{active.last_verified_at ? new Date(active.last_verified_at).toLocaleString() : '未验证'}</b></div>
        </div>
        <p className="mc-detail-message">{active.last_test_message || '尚未执行连接测试；不显示任何虚构的验证结果。'}</p>
        <div className="mc-detail-actions"><button className="mc-btn" onClick={() => testModel(active)}><Activity size={12}/> 连接测试</button><button className="mc-btn" onClick={() => setShowWorkflow(!showWorkflow)}><FileJson size={12}/> 管理工作流</button></div>
        {showWorkflow && <div className="mc-workflow-area">
          <div className="editor-panel-heading"><b><FileJson size={13}/> 工作流库</b><small>API-format JSON；一模型可绑多个工作流，默认工作流会同步给 Worker。</small></div>
          <div className="mc-form-grid">
            <label>工作流名称<input value={wfForm.name} onChange={(e) => setWfForm({ ...wfForm, name: e.target.value })} placeholder="如 文生图基础工作流"/></label>
            <label>绑定到模型<select value={bindTarget} onChange={(e) => setBindTarget(e.target.value)}><option value="">不自动绑定</option>{models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>
          </div>
          <label className="mc-json-label">ComfyUI API-format JSON<textarea rows={5} value={wfForm.api_format} onChange={(e) => setWfForm({ ...wfForm, api_format: e.target.value })} placeholder={'{"1": {"class_type": "KSampler", "inputs": {}}}'}/></label>
          <button className="mc-btn primary" onClick={async () => { await createWorkflow(); if (bindTarget) flash('ok', '工作流已导入；请在下方列表绑定到模型') }}>导入工作流</button>
          {detectResult && <div className={`mc-notice ${detectResult.missing.length ? 'err' : 'ok'}`}><span>{detectResult.message}{detectResult.missing.length ? ` · 缺失：${detectResult.missing.join(', ')}` : ''}</span></div>}
          <div className="mc-wf-list">
            {workflows.length === 0 ? <Empty>还没有工作流。导入 JSON 后可绑定到模型。</Empty> : workflows.map((w) => (
              <div className="mc-wf-row" key={w.id}>
                <div><b>{w.name}</b><small>{w.node_count} 类节点 · {w.source}</small></div>
                <div className="mc-wf-actions">
                  <button className="mc-btn tiny" onClick={() => detectNodes(w)} title="用 ComfyUI /object_info 检测节点">检测节点</button>
                  <select aria-label={`绑定 ${w.name} 到模型`} defaultValue="" onChange={(e) => { if (e.target.value) bindWorkflow(e.target.value, w.id, true) }}>
                    <option value="">绑定到模型…</option>{models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                  </select>
                  <button className="mc-icon danger" title="删除工作流" onClick={() => deleteWorkflow(w)}><Trash2 size={12}/></button>
                </div>
              </div>
            ))}
          </div>
          {active.workflows.length > 0 && <div className="mc-bindings">
            <b>「{active.name}」已绑定：</b>
            {active.workflows.map((w) => <span key={w.id} className="mc-binding">{w.name}{w.is_default && <em>默认</em>}<button onClick={() => unbindWorkflow(active.id, w.id)} title="解绑"><X size={10}/></button></span>)}
          </div>}
        </div>}
      </div>}

      <div className="mc-note"><ShieldCheck size={13}/><span>安全约束：API Key 不进入模型注册表；云端连接测试只检查环境变量存在性，不发起计费请求；ComfyUI 探测仅访问本机 /system_stats 与 /object_info。</span></div>
    </div>
  )
}
