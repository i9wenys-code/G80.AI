import { useEffect, useState } from 'react'
import {
  Activity, AlertTriangle, Check, CircleSlash, Clapperboard, Cpu, Film,
  LoaderCircle, Mic2, Play, RefreshCw, ShieldCheck, Sparkles,
} from 'lucide-react'
import {
  API_BASE, api, apiPaths, mediaFileUrl, type QuickTestCapabilities, type QuickTestRequest, type QuickTestResult,
  type QuickTestStep,
} from './api'

const STEP_META: Record<string, { label: string; icon: typeof Sparkles }> = {
  text_to_image: { label: '文生图', icon: Sparkles },
  tts: { label: '配音', icon: Mic2 },
  ffmpeg_render: { label: '视频合成', icon: Film },
}

function CapItem({ ok, label, detail }: { ok: boolean; label: string; detail: string }) {
  return (
    <div className="qt-cap">
      <span className={`qt-cap-dot ${ok ? 'ok' : 'bad'}`} />
      <div><b>{label}</b><small>{detail}</small></div>
      {ok ? <Check size={12} color="#319875" /> : <AlertTriangle size={12} color="#c96b70" />}
    </div>
  )
}

function StepRow({ step }: { step: QuickTestStep }) {
  const meta = STEP_META[step.name] || { label: step.name, icon: Activity }
  const Icon = meta.icon
  const ok = step.status === 'ok'
  const failed = step.status === 'failed'
  const skipped = step.status === 'skipped'
  return (
    <div className={`qt-step ${ok ? 'ok' : failed ? 'bad' : skipped ? 'skip' : ''}`}>
      <div className="qt-step-icon"><Icon size={13} /></div>
      <div className="qt-step-body">
        <b>{meta.label}<em>{ok ? '完成' : failed ? '失败' : skipped ? '跳过' : step.status}</em></b>
        {step.error && <small className="qt-err">{step.error}</small>}
        {step.reason && <small>{step.reason}</small>}
        {step.degraded_to_silence && <small className="qt-warn">已降级为静音，未伪造配音</small>}
        {step.url && <a href={API_BASE + mediaFileUrl(step.url)} target="_blank" rel="noreferrer">查看产物 →</a>}
      </div>
    </div>
  )
}

export default function QuickTestStudio() {
  const [caps, setCaps] = useState<QuickTestCapabilities | null>(null)
  const [capsLoading, setCapsLoading] = useState(true)
  const [prompt, setPrompt] = useState('一只橘猫坐在窗台上，阳光洒下，写实摄影风格，高清照片')
  const [voiceText, setVoiceText] = useState('你好，欢迎使用八零时代AI，这是五秒测试片。')
  const [withVoice, setWithVoice] = useState(true)
  const [duration, setDuration] = useState(5)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<QuickTestResult | null>(null)
  const [error, setError] = useState('')

  const loadCaps = () => {
    setCapsLoading(true)
    api<QuickTestCapabilities>(apiPaths.quickTest + '/capabilities')
      .then(setCaps)
      .catch(e => setError(e.message))
      .finally(() => setCapsLoading(false))
  }
  useEffect(loadCaps, [])

  const run = async () => {
    setRunning(true); setError(''); setResult(null)
    const body: QuickTestRequest = {
      prompt, duration_sec: duration, with_voice: withVoice,
      voice_text: withVoice ? voiceText : undefined,
    }
    try {
      const r = await api<QuickTestResult>(apiPaths.quickTest + '/run', {
        method: 'POST', body: JSON.stringify(body),
      })
      setResult(r)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setRunning(false)
    }
  }

  const ready = !!caps?.comfyui.reachable && !!caps?.text_to_image.available && !!caps?.ffmpeg.available

  return (
    <div className="qt-page">
      <div className="qt-head">
        <div><h2>5 秒测试片闭环</h2><p>文生图 → 配音 → FFmpeg 合成，一键验证本机是否真能出片</p></div>
        <button className="qt-btn ghost" onClick={loadCaps} disabled={capsLoading}>
          <RefreshCw size={12} className={capsLoading ? 'qt-spin' : ''} /> 检测能力
        </button>
      </div>

      <div className="qt-panel">
        <div className="qt-panel-title"><Cpu size={13} /> 本机真实能力 <small>失败即如实报告，不虚构可用</small></div>
        {capsLoading && <div className="qt-muted">检测中…</div>}
        {caps && <div className="qt-caps">
          <CapItem ok={caps.comfyui.reachable} label="ComfyUI"
            detail={caps.comfyui.reachable ? `${caps.comfyui.url} · ${caps.comfyui.version || '版本未知'}` : caps.comfyui.url} />
          <CapItem ok={caps.text_to_image.available} label="文生图工作流"
            detail={caps.text_to_image.workflow} />
          <CapItem ok={caps.tts.available} label="配音（Qwen3-TTS）"
            detail={caps.tts.available ? 'ComfyUI 1.7B VoiceDesign' : '本机不可用，将跳过配音'} />
          <CapItem ok={caps.ffmpeg.available} label="FFmpeg"
            detail={caps.ffmpeg.available ? '已探测到可执行文件' : '未找到 FFmpeg'} />
        </div>}
        {caps && !ready && <div className="qt-notice err"><AlertTriangle size={12} />
          前置能力不齐，无法出片。请按上表红色项配置后重新检测。</div>}
      </div>

      <div className="qt-panel">
        <div className="qt-panel-title"><Clapperboard size={13} /> 测试片参数</div>
        <label className="qt-label">画面提示词
          <textarea value={prompt} onChange={e => setPrompt(e.target.value)} rows={3} />
        </label>
        <div className="qt-row">
          <label className="qt-label">时长（秒）
            <select value={duration} onChange={e => setDuration(Number(e.target.value))}>
              {[3, 5, 8, 10].map(n => <option key={n} value={n}>{n} 秒</option>)}
            </select>
          </label>
          <label className="qt-check">
            <input type="checkbox" checked={withVoice} onChange={e => setWithVoice(e.target.checked)} />
            生成配音
          </label>
        </div>
        {withVoice && <label className="qt-label">配音文本
          <input value={voiceText} onChange={e => setVoiceText(e.target.value)} />
        </label>}
        <div className="qt-actions">
          <button className="qt-btn primary" onClick={run} disabled={running || !ready || !prompt.trim()}>
            {running ? <><LoaderCircle size={13} className="qt-spin" /> 正在生成…</> : <><Play size={13} /> 生成 5 秒测试片</>}
          </button>
          <span className="qt-muted">首次运行需加载模型，约 30–90 秒</span>
        </div>
      </div>

      {error && <div className="qt-notice err"><AlertTriangle size={12} /> {error}</div>}

      {result && <div className="qt-panel">
        <div className="qt-panel-title">
          {result.status === 'succeeded' ? <Check size={13} color="#319875" /> : <CircleSlash size={13} color="#c96b70" />}
          生成结果 <small>{result.status === 'succeeded' ? '成功' : '失败'} · 耗时 {result.elapsed_sec}s · {result.run_id}</small>
        </div>
        <div className="qt-steps">
          {(result.steps || []).map((s, i) => <StepRow key={i} step={s} />)}
        </div>
        {result.status === 'succeeded' && result.video_url && <div className="qt-result">
          <video src={API_BASE + mediaFileUrl(result.video_url)} controls preload="metadata" />
          <div className="qt-result-meta">
            <b>测试片已生成并保存</b>
            <small>{result.duration_sec} 秒 · 可通过素材库复用</small>
            <a className="qt-btn" href={API_BASE + mediaFileUrl(result.video_url)} target="_blank" rel="noreferrer">打开视频</a>
          </div>
        </div>}
        {result.note && <div className="qt-notice info"><ShieldCheck size={12} /> {result.note}</div>}
        {result.error && <div className="qt-notice err"><AlertTriangle size={12} /> {result.error}</div>}
      </div>}
    </div>
  )
}
