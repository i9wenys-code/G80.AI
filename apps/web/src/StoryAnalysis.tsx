import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, apiPaths, RuntimeMode, StoryAnalysisResult, StoryAnalyzeResponse, StoryEngine } from './api'
import { useCurrentProject } from './currentProject'
import { selectStoryEngine } from './storyEngine'
import { BrainCircuit, Users, GitBranch, Swords, Sparkles, LoaderCircle, ShieldCheck, AlertTriangle, BookOpen, Cpu, Cloud, PlugZap } from 'lucide-react'

type AnalysisResult = StoryAnalysisResult

// Keep one request across tab remounts; revisiting the page must not launch another inference.
let pendingAnalysis: Promise<StoryAnalyzeResponse> | null = null
let pendingAnalysisKey = ''

const common = new Set(['然后','因为','所以','但是','如果','这个','那个','他们','她们','我们','自己','什么','怎么','已经','没有','一个','不是','只是','时候','现在','之后','之前','说道','问道','回答','看着','听见','发现','觉得','知道','起来','过去','这里','那里','可以','不能','应该','突然','终于','仿佛','似乎','正在','于是','不过','而且','同时','虽然','然而','因此','可是'])

function localAnalyze(text: string): AnalysisResult {
  const counts = new Map<string, number>()
  for (const m of text.matchAll(/(?:^|[\s，。！？；：“”‘’（）《》])([\u4e00-\u9fa5]{2,3})(?=[，。！？；：“”‘’（）《》\s])/g)) {
    const n = m[1]; if (!common.has(n)) counts.set(n, (counts.get(n) || 0) + 1)
  }
  for (const m of text.matchAll(/(?:名叫|叫作|叫做|名字叫|称为)([\u4e00-\u9fa5]{2,3})/g)) counts.set(m[1], (counts.get(m[1]) || 0) + 2)
  const characters = [...counts].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1]).slice(0, 20)
    .map(([name, n]) => ({ name, identity: '待确认', traits: '规则候选，需人工核对', evidence: `近似出现 ${n} 次` }))
  const words = ['复仇','误会','背叛','争夺','秘密','危机','婚约','阴谋','对抗','追杀','失踪','死亡','救赎','真相','重生','穿越']
  const conflicts = words.filter(w => text.includes(w)).slice(0, 8).map(w => `检测到“${w}”相关情节线索，需结合上下文确认。`)
  return {
    summary: text.split(/\n\s*\n/).map(x => x.trim()).filter(Boolean).slice(0, 3).join(' ').slice(0, 500),
    characters,
    relationships: [],
    conflicts: conflicts.length ? conflicts : ['暂未识别出明显冲突关键词，请人工补充。'],
    storylines: [{ name: '主线候选', description: '当前仅依据文本片段和关键词生成线索，尚未进行语义推理。' }],
  }
}

export default function StoryAnalysis({ text, mode, onModeChange, autoRun = 0 }:
  { text: string; mode: RuntimeMode; onModeChange: (m: RuntimeMode) => void; autoRun?: number }) {
  const [allowCloud, setAllowCloud] = useState(false)
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const [result, setResult] = useState<AnalysisResult | null>(null)
  const [message, setMessage] = useState('')
  const [modelResult, setModelResult] = useState(false)
  const [engine, setEngine] = useState<StoryEngine | null>(null)
  const [localConnection, setLocalConnection] = useState<'checking' | 'connected' | 'unavailable' | 'unconfigured'>('checking')
  const [engineInfo, setEngineInfo] = useState('')
  const [truncated, setTruncated] = useState(false)
  const [currentProject] = useCurrentProject()

  useEffect(() => {
    void refreshEngine()
  }, [])

  async function refreshEngine() {
    setLocalConnection('checking')
    try {
      const snapshot = await api<StoryEngine>(`${apiPaths.story}/engine`)
      setEngine(snapshot)
      const local = snapshot.candidates.find(candidate => candidate.loopback)
      if (!local) { setLocalConnection('unconfigured'); return }
      // Only probe the loopback candidate; catalog refresh never contacts a cloud model.
      const probe = await api<{reachable: boolean; models?: string[]}>(
        `/api/v1/providers/${encodeURIComponent(local.provider_id)}/test`, { method: 'POST' },
      )
      setLocalConnection(probe.reachable && (!local.model || probe.models?.includes(local.model)) ? 'connected' : 'unavailable')
    } catch {
      setLocalConnection('unavailable')
    }
  }

  async function run() {
    if (running.current) return
    if (!text.trim()) { setMessage('请先导入或粘贴正文。'); return }
    if (mode === 'local' && localConnection === 'unavailable') {
      setMessage('本机文本模型服务未启动，或配置的模型不可用。请启动服务后点击“刷新连接”；正文未发送到云端。')
      return
    }
    if (mode !== 'local' && !allowCloud) {
      const hasCloud = engine?.candidates?.some(c => !c.loopback) ?? true
      if (hasCloud) { setMessage('当前模式会把正文发送到云端模型。请先勾选本次授权，或切换到本地模式。'); return }
    }
    const body = JSON.stringify({
      content: text, execution_mode: mode, cloud_upload_authorized: mode !== 'local' && allowCloud,
      project_id: currentProject?.id ?? null,
      analysis_types: ['summary', 'characters', 'relationships', 'conflicts', 'storylines'],
      provider_id: selectedCandidate?.provider_id,
    })
    if (pendingAnalysis && pendingAnalysisKey !== body) {
      setMessage('上一项分析仍在进行，请等待完成后再提交新的正文。')
      return
    }
    running.current = true
    setBusy(true); setMessage(mode === 'local' ? '本机模型正在分析，较长正文可能需要数分钟，请勿重复提交。' : '正在等待模型返回分析结果…'); setEngineInfo(''); setTruncated(false)
    try {
      if (!pendingAnalysis) {
        pendingAnalysisKey = body
        pendingAnalysis = api<StoryAnalyzeResponse>(`${apiPaths.story}/analyze`, { method: 'POST', body })
        const request = pendingAnalysis
        void request.then(() => {
          if (pendingAnalysis === request) { pendingAnalysis = null; pendingAnalysisKey = '' }
        }, () => {
          if (pendingAnalysis === request) { pendingAnalysis = null; pendingAnalysisKey = '' }
        })
      }
      const r = await pendingAnalysis
      setTruncated(Boolean(r.truncated))
      if (r.status === 'ok' && r.result) {
        setResult(r.result); setModelResult(true)
        setEngineInfo(`${r.engine} · ${(r.latency_ms ?? 0) / 1000}s${r.truncated ? ` · 已截断至 ${r.input_chars} 字` : ''}`)
        setMessage(r.message)
      } else if (r.status === 'busy') {
        setMessage(r.message)
      } else {
        setResult(localAnalyze(text)); setModelResult(false)
        setEngineInfo('')
        setMessage(r.message || '模型未返回可用结果，已退回本地规则提取。')
      }
    } catch (e) {
      setResult(localAnalyze(text)); setModelResult(false); setEngineInfo('')
      setMessage(`${e instanceof Error ? e.message : '请求失败'}；已退回本地规则提取，该结果不是 AI 语义分析。`)
    } finally { running.current = false; setBusy(false) }
  }

  useEffect(() => { if (autoRun > 0) void run() /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [autoRun])

  const selectedCandidate = selectStoryEngine(engine?.candidates ?? [], mode)
  const engineLabel = engine === null ? '检测中…'
    : selectedCandidate?.loopback ? `${localConnection === 'connected' ? '本机已连接' : localConnection === 'checking' ? '正在检测本机连接' : '本机服务不可用'} · ${selectedCandidate.model || selectedCandidate.base_url}`
      : selectedCandidate ? `云端 ${selectedCandidate.name}${selectedCandidate.model ? ' · ' + selectedCandidate.model : ''}`
        : mode === 'local' ? '未配置本机文本模型' : mode === 'cloud' ? '未配置云端文本模型' : '未配置模型服务'
  const modeHint = mode === 'local'
    ? '本地模式不会使用云端模型。请配置并启动本机文本服务，例如 Ollama（11434）或 LM Studio / 兼容接口（1234），再刷新配置。'
    : mode === 'cloud' ? '当前没有已配置的云端文本模型。请先配置 Provider。' : engine?.hint

  return <div className="story-analysis">
    <div className="analysis-config panel">
      <div className="analysis-config-head"><div><h3><BrainCircuit size={16} /> 故事结构分析</h3><p>分析摘要、人物候选、关系、冲突线索和故事主线</p></div><span className="story-count">{text.replace(/\s/g, '').length.toLocaleString()} 字符</span></div>

      <div className="analysis-engine">
        <span className="analysis-engine-label">分析引擎</span>
        <span className={`analysis-engine-value ${selectedCandidate && (!selectedCandidate.loopback || localConnection === 'connected') ? 'ready' : 'empty'}`}>
          {selectedCandidate?.loopback ? <Cpu size={13} /> : selectedCandidate ? <Cloud size={13} /> : <PlugZap size={13} />}
          {engineLabel}
        </span>
        {engine && !selectedCandidate && <Link className="analysis-engine-link" to="/runtime">配置文本模型 →</Link>}
        <button className="outline-button" disabled={busy || localConnection === 'checking'} onClick={refreshEngine}>刷新连接</button>
      </div>

      <div className="analysis-mode-row"><span>执行模式</span><div className="analysis-mode-switch">{(['local', 'cloud', 'hybrid'] as RuntimeMode[]).map(m => <button key={m} disabled={busy} className={mode === m ? 'active' : ''} onClick={() => { onModeChange(m); setMessage(''); setResult(null); setModelResult(false); setEngineInfo('') }}>{m === 'local' ? '本地' : m === 'cloud' ? '云端' : '混合'}</button>)}</div></div>
      {mode !== 'local' && <label className="cloud-consent"><input type="checkbox" checked={allowCloud} onChange={e => setAllowCloud(e.target.checked)} /><span><b>允许本次分析将小说正文发送至云端模型</b><small>仅当选择云端或混合模式时需要；选择本机模型时正文不出本机。</small></span></label>}
      <button className="primary-button" onClick={run} disabled={busy || !text.trim() || (mode === 'local' && localConnection === 'checking')}>{busy ? <><LoaderCircle className="spin" size={15} /> 正在分析…</> : <><Sparkles size={15} /> 开始分析</>}</button>
      {engine && !selectedCandidate && <div className="analysis-engine-hint">{modeHint}</div>}
      {message && <div className={`analysis-message ${!modelResult ? 'warn' : ''}`}>{modelResult ? <ShieldCheck size={14} /> : <AlertTriangle size={14} />}<span>{message}</span></div>}
    </div>

    {result && <div className="analysis-results">
      <div className="analysis-result-banner"><b>{modelResult ? '模型分析结果' : '本地规则辅助结果'}</b><span>{modelResult ? (engineInfo || '后端模型返回') : '候选线索，必须人工复核'}</span></div>
      <div className="panel result-panel"><h3><BookOpen size={15} /> 故事概要</h3><p>{result.summary || '暂无摘要'}</p>{truncated && <small className="analysis-truncate-note">正文超出单次上限，本次仅分析开头部分；如需全书分析请分段导入。</small>}</div>
      <div className="analysis-result-grid">
        <div className="panel result-panel">
          <h3><Users size={15} /> 人物候选 <em>{result.characters?.length || 0}</em></h3>
          {result.characters?.length ? result.characters.map((c, i) => <div className="character-candidate" key={`${c.name}-${i}`}><b>{c.name}</b><span>{c.identity || '身份待确认'}</span><small>{c.traits || c.evidence}</small></div>) : <p>暂未提取到人物候选。</p>}
        </div>
        <div className="panel result-panel">
          <h3><Swords size={15} /> 冲突线索</h3>
          {result.conflicts?.map((c, i) => <div className="analysis-bullet" key={i}>{c}</div>) || <p>暂无冲突线索。</p>}
          <h3 className="sub-result-title"><GitBranch size={15} /> 故事线索</h3>
          {result.storylines?.map((s, i) => <div className="storyline-candidate" key={i}><b>{s.name}</b><span>{s.description}</span></div>)}
        </div>
      </div>
      {!!result.relationships?.length && <div className="panel result-panel relation-panel">
        <h3><GitBranch size={15} /> 人物关系 <em>{result.relationships.length}</em></h3>
        <div className="relation-list">{result.relationships.map((r, i) => <div className="relation-item" key={`${r.from}-${r.to}-${i}`}><b>{r.from}</b><span>→</span><b>{r.to}</b><small>{r.relation}{r.evidence ? `（${r.evidence}）` : ''}</small></div>)}</div>
      </div>}
      <div className="analysis-record-note">每次真实模型调用都会落一条审计记录，可在接口 <code>/api/v1/story/analyses</code> 回查模型、耗时与状态。</div>
    </div>}
  </div>
}
