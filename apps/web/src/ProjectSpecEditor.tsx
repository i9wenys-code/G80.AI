import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Ruler, ShieldOff } from 'lucide-react'
import { ASPECT_RATIOS, type ProjectSpec } from './api'

/**
 * 项目参数表编辑器。
 *
 * 三个地方共用：新建项目、项目工作区、以及试生产/批量页「按项目规格」的提示。
 * 之所以抽出来，是因为这些值此前散在导演阐述的自由文本里，三处默认值各说各话——
 * 用户改了一处，另两处不会跟着变。这里只有一个入口。
 */
export type SpecDraft = {
  aspect_ratio: ProjectSpec['aspect_ratio']
  width: number
  height: number
  fps: number
  target_duration_sec: number
  avg_shot_duration_sec: number
  banned_elements: string
}

export function draftFromSpec(spec?: Partial<ProjectSpec> | null): SpecDraft {
  return {
    aspect_ratio: (spec?.aspect_ratio as SpecDraft['aspect_ratio']) || '9:16',
    width: Number(spec?.width) || 768,
    height: Number(spec?.height) || 1280,
    fps: Number(spec?.fps) || 24,
    target_duration_sec: Number(spec?.target_duration_sec) || 0,
    avg_shot_duration_sec: Number(spec?.avg_shot_duration_sec) || 0,
    banned_elements: (spec?.banned_elements || []).join('\n'),
  }
}

export function payloadFromDraft(draft: SpecDraft) {
  return {
    aspect_ratio: draft.aspect_ratio,
    width: Math.max(256, Math.min(2048, Math.round(draft.width) || 768)),
    height: Math.max(256, Math.min(2048, Math.round(draft.height) || 1280)),
    fps: Math.max(8, Math.min(60, Math.round(draft.fps) || 24)),
    target_duration_sec: Math.max(0, Number(draft.target_duration_sec) || 0),
    avg_shot_duration_sec: Math.max(0, Number(draft.avg_shot_duration_sec) || 0),
    banned_elements: draft.banned_elements
      .split(/[\n,，]/).map(x => x.trim()).filter(Boolean).slice(0, 40),
  }
}

/** 出片侧会对齐到 32 的倍数；提前算出来，免得用户填了 780 却拿到 768 还不知道为什么。 */
function snap32(value: number, minimum = 256) {
  return Math.max(minimum, Math.round(value / 32) * 32)
}

export default function ProjectSpecEditor({ value, onChange, showBanned = true, compact = false }: {
  value: SpecDraft
  onChange: (next: SpecDraft) => void
  showBanned?: boolean
  compact?: boolean
}) {
  const [bannedOpen, setBannedOpen] = useState(false)
  const set = (patch: Partial<SpecDraft>) => onChange({ ...value, ...patch })

  const genW = snap32(value.width)
  const genH = snap32(value.height)
  const snapped = genW !== value.width || genH !== value.height
  const bannedCount = value.banned_elements.split(/[\n,，]/).map(x => x.trim()).filter(Boolean).length

  const estimate = useMemo(() => {
    const target = Number(value.target_duration_sec) || 0
    const avg = Number(value.avg_shot_duration_sec) || 0
    if (target <= 0 || avg <= 0) return null
    return Math.round(target / avg)
  }, [value.target_duration_sec, value.avg_shot_duration_sec])

  const orientationBad =
    (value.aspect_ratio === '9:16' || value.aspect_ratio === '4:5') ? value.width >= value.height
      : value.aspect_ratio === '16:9' ? value.height >= value.width
        : value.width !== value.height

  function pickRatio(next: SpecDraft['aspect_ratio']) {
    const preset = ASPECT_RATIOS.find(x => x.value === next)
    set({ aspect_ratio: next, width: preset?.width || value.width, height: preset?.height || value.height })
  }

  return <div className={`spec-editor${compact ? ' compact' : ''}`}>
    <div className="spec-row">
      <label>画幅
        <select className="form-input" value={value.aspect_ratio}
          onChange={e => pickRatio(e.target.value as SpecDraft['aspect_ratio'])}>
          {ASPECT_RATIOS.map(x => <option key={x.value} value={x.value}>{x.label}</option>)}
        </select>
      </label>
      <label>宽
        <input className="form-input" type="number" min={256} max={2048} step={8} value={value.width}
          onChange={e => set({ width: Number(e.target.value) || 0 })} />
      </label>
      <label>高
        <input className="form-input" type="number" min={256} max={2048} step={8} value={value.height}
          onChange={e => set({ height: Number(e.target.value) || 0 })} />
      </label>
      <label>帧率
        <select className="form-input" value={value.fps} onChange={e => set({ fps: Number(e.target.value) })}>
          <option value={24}>24 fps</option><option value={25}>25 fps</option><option value={30}>30 fps</option>
        </select>
      </label>
      <label>目标总时长（秒）
        <input className="form-input" type="number" min={0} max={600} step={1} value={value.target_duration_sec}
          onChange={e => set({ target_duration_sec: Number(e.target.value) || 0 })} />
      </label>
      <label>单镜平均（秒）
        <input className="form-input" type="number" min={0} max={30} step={0.5} value={value.avg_shot_duration_sec}
          onChange={e => set({ avg_shot_duration_sec: Number(e.target.value) || 0 })} />
      </label>
    </div>

    <div className="spec-hints">
      <span><Ruler size={13} /> 实际出片 {value.width}×{value.height}
        {snapped && <>，生成时对齐到 <b>{genW}×{genH}</b></>}</span>
      {estimate !== null && <span>按目标时长与单镜均长预计 <b>{estimate}</b> 镜</span>}
      <span className="muted">试生产、批量队列、剪辑导出都按这一组参数执行</span>
    </div>

    {orientationBad && <div className="spec-warn"><AlertTriangle size={13} />
      画幅 {value.aspect_ratio} 与 {value.width}×{value.height} 的方向不一致，保存时会被后端拒绝。
    </div>}

    {showBanned && <div className="spec-banned">
      <button type="button" className="subtle-button" onClick={() => setBannedOpen(v => !v)}>
        <ShieldOff size={13} /> 禁用元素{bannedCount > 0 ? `（${bannedCount} 条）` : ''} {bannedOpen ? '收起' : '展开'}
      </button>
      {bannedOpen && <>
        <textarea rows={4} className="form-input" value={value.banned_elements}
          placeholder={'每行一条，例如：\n浓妆\n卡通大眼\n画面出现字幕水印'}
          onChange={e => set({ banned_elements: e.target.value })} />
        <small className="muted">会拼进每一镜的负面提示词；留空则只用系统全局负面词。</small>
      </>}
    </div>}
  </div>
}

/** 只读的一行摘要，给页面顶部展示"这个项目按什么规格出片"。 */
export function SpecSummary({ spec }: { spec: ProjectSpec | null | undefined }) {
  if (!spec) return null
  const extra: string[] = []
  if (spec.target_duration_sec > 0) extra.push(`目标 ${spec.target_duration_sec}s`)
  if (spec.avg_shot_duration_sec > 0) extra.push(`单镜 ${spec.avg_shot_duration_sec}s`)
  if (spec.estimated_shot_count) extra.push(`约 ${spec.estimated_shot_count} 镜`)
  if (spec.banned_elements.length) extra.push(`禁用 ${spec.banned_elements.length} 条`)
  return <div className="spec-summary">
    <b>{spec.aspect_ratio} · {spec.width}×{spec.height} · {spec.fps}fps</b>
    {extra.length > 0 && <span>{extra.join(' · ')}</span>}
    {!spec.saved && <span className="muted">（未设置项目参数，用的是默认值）</span>}
  </div>
}
