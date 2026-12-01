import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CheckCircle2, AlertTriangle, HelpCircle, LoaderCircle, RefreshCw, ScanFace } from 'lucide-react'
import { api } from './api'

/**
 * 口型能力卡：三条本地路线的真实状态。
 *
 * 以前这里只写「长片和云端修复未开放」，说不清到底能不能跑。现在状态来自后端
 * 对本机文件的探测：ready 只代表前置条件齐了，不代表口型质量合格。
 */
type Route = {
  id: string; name: string; mode: string; input: string; output: string
  status: 'ready' | 'blocked' | 'unverified'; ready: boolean | null
  blocking: string[]; present: string[]; pending_checks?: string[]; limits: string[]
  evidence: Record<string, unknown>
}
type Body = {
  checked_at: string; routes: Route[]; notice: string; cached: boolean
  dialogue: { per_shot: { registered_as: string; sources: { id: string; ready: boolean | null; detail: string }[] } }
  chain: { steps: string[]; gaps: string[] }
}

const MODE_LABEL: Record<string, string> = {
  repair_existing_clip: '修已有短片', generate_from_image_audio: '参考图＋音频生成', measure_only: '只测量',
}
const tone = (status: Route['status']) => status === 'ready' ? 'ok' : status === 'blocked' ? 'bad' : 'warn'

export default function LipsyncCapabilityPanel() {
  const [data, setData] = useState<Body | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [open, setOpen] = useState('')

  async function load(probe: boolean) {
    setBusy(true)
    try {
      const r = await api<Body>(`/api/v1/lipsync/capability${probe ? '?probe_comfy=true' : ''}`)
      setData(r)
      setMessage(probe ? '已连本机 ComfyUI 复查节点与权重。' : '')
    } catch (e) {
      setData(null)
      setMessage(e instanceof Error ? e.message : '口型能力接口暂不可用。')
    } finally { setBusy(false) }
  }
  useEffect(() => { void load(false) }, [])

  const ready = data?.routes.filter(r => r.status === 'ready').length || 0
  return <div className="panel lipsync-panel">
    <div className="lipsync-cap-head">
      <b><ScanFace size={14} /> 本机口型能力</b>
      <button className="text-link" onClick={() => void load(true)} disabled={busy}>
        {busy ? <LoaderCircle size={12} className="spin" /> : <RefreshCw size={12} />} 检查
      </button>
    </div>
    {!data && <p>{busy ? '正在读取本机依赖……' : '还没有读取到口型能力。'}</p>}
    {data && <>
      <p className="lipsync-cap-summary">
        {ready > 0
          ? `${ready} 条路线的前置条件已齐；产出仍是候选，要人工对照原片。`
          : '三条路线都还没就绪，缺什么见下。'}
      </p>
      {data.routes.map(route => {
        const expanded = open === route.id
        return <div key={route.id} className={`lipsync-route ${tone(route.status)}`}>
          <button className="lipsync-route-head" onClick={() => setOpen(expanded ? '' : route.id)}>
            {route.status === 'ready' ? <CheckCircle2 size={13} />
              : route.status === 'blocked' ? <AlertTriangle size={13} /> : <HelpCircle size={13} />}
            <b>{route.name}</b>
            <small>{MODE_LABEL[route.mode] || route.mode}</small>
          </button>
          {route.blocking.length > 0 && <small className="lipsync-route-block">{route.blocking[0]}</small>}
          {expanded && <div className="lipsync-route-body">
            <small><b>输入</b>{route.input}</small>
            <small><b>输出</b>{route.output}</small>
            {route.pending_checks?.length ? <small><b>还没核对</b>{route.pending_checks.join('、')}</small> : null}
            {route.limits.map(text => <small key={text}>· {text}</small>)}
            {route.evidence && Object.keys(route.evidence).length > 0 &&
              <small><b>证据</b>{Object.entries(route.evidence).map(([k, v]) => `${k}=${String(v)}`).join(' · ')}</small>}
          </div>}
        </div>
      })}
      <details className="lipsync-chain">
        <summary>每镜链路与已知缺口（{data.chain.gaps.length}）</summary>
        <ol>{data.chain.steps.map(step => <li key={step}>{step}</li>)}</ol>
        <ul>{data.chain.gaps.map(gap => <li key={gap}>{gap}</li>)}</ul>
        <small>每镜配音登记为 {data.dialogue.per_shot.registered_as}。
          {data.dialogue.per_shot.sources.map(s => `${s.id}：${s.ready === null ? '未核对' : s.ready ? '就绪' : '未就绪'}（${s.detail}）`).join('；')}</small>
      </details>
      <small className="lipsync-cap-note">{data.notice}</small>
    </>}
    {message && <small className="lipsync-route-block">{message}</small>}
    <div className="lipsync-cap-links">
      <Link className="text-link" to="/agents">Agent 数字人 / 短片试修</Link>
    </div>
  </div>
}
