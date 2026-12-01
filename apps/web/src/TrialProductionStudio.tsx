import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, apiPaths, fetchProjectSpec, mediaFileUrl, mediaSrc, type ProjectSpec, type StoryboardBoard } from './api'
import { useCurrentProject } from './currentProject'
import StageStrip from './StageStrip'
import { Activity, AlertTriangle, CheckCircle2, Clapperboard, Film, Image as ImageIcon, Layers, Link2, Play, RefreshCw, Square, Subtitles, Wand2 } from 'lucide-react'

type ShotRef = {
  asset_id: string; asset_version_no: number; role: string; asset_type: string
  name: string; code: string; cover_url: string; cover_path: string | null
  // 角度图组：references 是排好序的全部参考图，reference_paths 只含本机存在的文件。
  references?: { url: string; angle: string; angle_label: string; note?: string; path?: string | null }[]
  reference_paths?: string[]
}
type I2IDryRun = {
  ready: boolean
  executed: boolean
  workflow_exists?: boolean
  object_info_available?: boolean
  api_saved?: string | null
  blockers?: string[]
  reference?: { exists?: boolean; bytes?: number; format?: string | null; width?: number | null; height?: number | null }
  injected?: { load_image_node?: string | null; image?: string; denoise?: number | null; node_count?: number } | null
}
type KeyframeGenerated = {
  source?: string; media_id?: string; error?: string
  reference?: { applied?: boolean; reason?: string; name?: string; asset_version_no?: number }
  i2i_dry_run?: I2IDryRun
}
type I2VDryRun = {
  ready: boolean
  executed: boolean
  workflow_exists?: boolean
  object_info_available?: boolean
  api_saved?: string | null
  blockers?: string[]
  first_frame?: { exists?: boolean; bytes?: number; format?: string | null; width?: number | null; height?: number | null }
  injected?: { load_image_node?: string | null; image?: string; node_count?: number } | null
}
type VideoGenerated = {
  source?: string; media_id?: string; path?: string; reason?: string
  first_frame?: string | null
  i2v_dry_run?: I2VDryRun
}
type Shot = {
  id: string
  title: string
  image_prompt: string
  voice_text?: string
  duration_sec: number
  status: string
  shot_uid?: string
  shot_code?: string
  episode?: string
  motion?: string
  revision?: number
  last_regenerated_at?: string
  references?: ShotRef[]
  reference_ready?: number
  reference_applied?: boolean
  bindings: { keyframe_media_id?: string | null; video_media_id?: string | null; voice_media_id?: string | null }
  generated: { keyframe?: KeyframeGenerated; video?: VideoGenerated; voice?: KeyframeGenerated }
}
type Trial = {
  id: string
  title: string
  project_id: string | null
  status: string
  phase: string
  progress: number
  source_mode: string
  spec?: { reference_policy?: string; reference_preflight?: { i2i_available?: boolean; i2i_workflow?: string; shots_with_cover?: number } }
  shots: Shot[]
  shot_count?: number
  report: any
  validation: any
  final_url: string | null
  renders_name: string | null
  stale_final?: boolean
  error: string | null
}
type Template = { id: string; name: string; shot_count: number }

const sourceLabel: Record<string, string> = {
  comfyui: 'AI · ComfyUI 文生图', comfyui_i2i: 'AI · 参考图图生图',
  wan_i2v: 'AI · 首帧图生视频', wan_ltx: 'AI · Wan 文生视频',
  h3_t2v: 'AI · MiniMax H3 文生视频', h3_i2v: 'AI · MiniMax H3 首帧图生视频',
  piper: 'AI · Piper', qwen3_tts: 'AI · Qwen3-TTS', synthetic: '合成占位',
  ken_burns: 'FFmpeg 运镜', bound: '已绑定素材', none: '未生成', failed: '失败',
  silence: '静音轨', shot_voice: '镜头配音',
}
const POLICY_LABEL: Record<string, string> = {
  auto: 'auto · 有图生图工作流就用参考图，否则退回文生图并记录原因',
  strict: 'strict · 有参考图但无图生图工作流时直接失败',
  off: 'off · 本次不使用资产参考图',
  dry_run: 'dry_run · 图生图空跑：只准备参考图与工作流，不生成画面',
}
const VIDEO_POLICY_LABEL: Record<string, string> = {
  auto: 'auto · 有首帧图生视频工作流就用关键帧，否则退回文生视频/运镜',
  i2v: 'i2v · 必须首帧图生视频，缺工作流直接失败',
  t2v: 't2v · 只做 Wan 文生视频（不吃关键帧）',
  h3_t2v: 'h3_t2v · MiniMax H3 文生视频（无首帧、自带音频）',
  h3_i2v: 'h3_i2v · MiniMax H3 首帧图生视频（关键帧当首帧、自带音频）',
  ken_burns: 'ken_burns · 只用 FFmpeg 运镜',
  dry_run: 'dry_run · 图生视频空跑：只验首帧注入，成片仍用运镜',
}
type DryRunShotResult = {
  shot_uid: string; shot_code: string; bound_count: number; prompt_chars: number
  ready?: boolean; executed?: boolean; blockers?: string[]
  reference?: I2IDryRun['reference']; injected?: I2IDryRun['injected']
  api_saved?: string | null; workflow_path?: string; workflow_exists?: boolean
}
type DryRunResult = {
  job_id: string; workflow: string; denoise: number; shot_count: number; ready_count: number
  object_info_available: boolean; object_info_error: string | null
  executed: boolean; report_path: string; shots: DryRunShotResult[]
}
type I2vDryShot = {
  shot_id: string; shot_uid?: string; keyframe_source?: string | null
  keyframe_path?: string | null; ready?: boolean; executed?: boolean
  blockers?: string[]; injected?: I2VDryRun['injected']
  first_frame?: I2VDryRun['first_frame']; api_saved?: string | null
  workflow_path?: string; workflow_exists?: boolean
}
type I2vDryResult = {
  job_id: string; workflow: string; shot_count: number; ready_count: number
  object_info_available: boolean; object_info_error: string | null
  executed: boolean; report_path: string; shots: I2vDryShot[]
}
const MOTIONS = ['zoom_in', 'zoom_out', 'pan_left', 'pan_right', 'static'] as const
const MOTION_LABEL: Record<string, string> = {
  zoom_in: '缓慢推进', zoom_out: '缓慢拉远', pan_left: '左摇/手持',
  pan_right: '右移/跟拍', static: '固定镜头',
}
type ShotDraft = { image_prompt: string; voice_text: string; motion: string; duration_sec: number }

export default function TrialProductionStudio() {
  const [currentProject] = useCurrentProject()
  // 试生产不再自己带尺寸：创建时留空，后端按项目参数表解析，这里只负责把结果说清楚。
  const [spec, setSpec] = useState<ProjectSpec | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [items, setItems] = useState<Trial[]>([])
  const [boards, setBoards] = useState<StoryboardBoard[]>([])
  const [boardId, setBoardId] = useState('')
  const [episodeIndex, setEpisodeIndex] = useState(0)
  const [episodeTitles, setEpisodeTitles] = useState<string[]>([])
  const [boardShots, setBoardShots] = useState<Record<string, { id: string; title: string; bound: number; prompt: string }[]>>({})
  const [templateId, setTemplateId] = useState('lingshan_ep01:5')
  const [title, setTitle] = useState('5–10 镜头真实短剧试生产')
  const [sourceMode, setSourceMode] = useState<'synthetic' | 'ai'>('synthetic')
  const [policy, setPolicy] = useState<'auto' | 'strict' | 'off' | 'dry_run'>('auto')
  const [videoPolicy, setVideoPolicy] = useState<'auto' | 'i2v' | 't2v' | 'h3_t2v' | 'h3_i2v' | 'ken_burns' | 'dry_run'>('auto')
  const [dryRun, setDryRun] = useState<DryRunResult | null>(null)
  const [i2vDry, setI2vDry] = useState<I2vDryResult | null>(null)
  const [withVoice, setWithVoice] = useState(false)
  const [withSubtitles, setWithSubtitles] = useState(true)
  const [searchParams] = useSearchParams()
  const [selected, setSelected] = useState<string | null>(()=>searchParams.get('trial'))
  const [detail, setDetail] = useState<Trial | null>(null)
  const [bindings, setBindings] = useState<Record<string, string>>({})
  const [drafts, setDrafts] = useState<Record<string, ShotDraft>>({})
  const [openShot, setOpenShot] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function refreshList() {
    const [t, list] = await Promise.all([
      api<{ items: Template[] }>('/api/v1/trial-productions/templates'),
      api<{ items: Trial[] }>('/api/v1/trial-productions'),
    ])
    setTemplates(t.items || [])
    setItems(list.items || [])
    if (!selected && list.items?.length) setSelected(list.items[0].id)
  }

  // 分镜列表：只有选了当前项目才有意义，试生产要靠它把 shot_uid 带过来
  async function refreshBoards() {
    if (!currentProject) { setBoards([]); setBoardId(''); return }
    try {
      const r = await api<{ items: StoryboardBoard[] }>(
        `${apiPaths.storyboards}?project_id=${encodeURIComponent(currentProject.id)}`)
      const list = r.items || []
      setBoards(list)
      // 下拉框自动选中第一个分镜时必须同时把镜头读出来，否则「0 镜」且预演拿不到镜头。
      if (!boardId && list[0]) await loadBoard(list[0].id)
      else setBoardId(prev => prev || list[0]?.id || '')
    } catch { setBoards([]) }
  }

  async function loadBoard(board: string) {
    setBoardId(board)
    setEpisodeIndex(0)
    if (!board) { setEpisodeTitles([]); setBoardShots({}); return }
    try {
      const [detailData, bound] = await Promise.all([
        api<{ board: StoryboardBoard }>(`${apiPaths.storyboards}/${board}`),
        currentProject
          ? api<{ items: { shot_uid: string }[] }>(
            `${apiPaths.visualAssets}/bindings/list?project_id=${encodeURIComponent(currentProject.id)}`)
          : Promise.resolve({ items: [] as { shot_uid: string }[] }),
      ])
      const episodes = detailData.board.payload?.episodes ?? []
      setEpisodeTitles(episodes.map(e => e.title))
      const boundIds = new Set((bound.items || []).map(b => b.shot_uid).filter(Boolean))
      const map: Record<string, { id: string; title: string; bound: number; prompt: string }[]> = {}
      episodes.forEach(e => {
        map[e.title] = e.shots.map(s => ({
          id: s.id, title: s.scene || s.description.slice(0, 16) || s.id,
          bound: boundIds.has(s.id) ? 1 : 0, prompt: s.prompt || s.description || '',
        }))
      })
      setBoardShots(map)
    } catch { setEpisodeTitles([]); setBoardShots({}) }
  }

  async function loadDetail(id: string) {
    const data = await api<Trial>(`/api/v1/trial-productions/${id}`)
    setDetail(data)
    const next: Record<string, string> = {}
    for (const shot of data.shots || []) {
      next[`${shot.id}:keyframe_media_id`] = shot.bindings?.keyframe_media_id || ''
      next[`${shot.id}:video_media_id`] = shot.bindings?.video_media_id || ''
      next[`${shot.id}:voice_media_id`] = shot.bindings?.voice_media_id || ''
    }
    setBindings(next)
    // 运行中每 2 秒回读一次：已有草稿不覆盖，否则用户正在改的提示词会被冲掉。
    setDrafts(prev => {
      const merged: Record<string, ShotDraft> = {}
      for (const shot of data.shots || []) {
        merged[shot.id] = prev[shot.id] ?? {
          image_prompt: shot.image_prompt || '',
          voice_text: shot.voice_text || '',
          motion: shot.motion || 'zoom_in',
          duration_sec: Number(shot.duration_sec) || 5,
        }
      }
      return merged
    })
  }

  useEffect(() => { void refreshList().catch(e => setError(String(e instanceof Error ? e.message : e))) }, [])
  useEffect(() => { void refreshBoards() }, [currentProject?.id])
  useEffect(() => {
    let alive = true
    if (!currentProject?.id) { setSpec(null); return }
    fetchProjectSpec(currentProject.id).then(s => { if (alive) setSpec(s) }).catch(() => { if (alive) setSpec(null) })
    return () => { alive = false }
  }, [currentProject?.id])
  useEffect(() => {
    setI2vDry(null)
    if (!selected) { setDetail(null); return }
    void loadDetail(selected).catch(e => setError(String(e instanceof Error ? e.message : e)))
  }, [selected])
  useEffect(() => {
    if (!selected || !detail || !['running', 'queued', 'draft'].includes(detail.status)) return
    const timer = window.setInterval(() => {
      void loadDetail(selected).catch(() => undefined)
    }, 2000)
    return () => window.clearInterval(timer)
  }, [selected, detail?.status])

  // 任务跑完后刷新左侧列表，否则列表里还停留在 draft 0% 的旧状态。
  useEffect(() => {
    if (detail && ['succeeded', 'failed', 'cancelled'].includes(detail.status)) {
      void refreshList().catch(() => undefined)
    }
  }, [detail?.status, detail?.id])

  async function create() {
    setBusy(true); setError('')
    try {
      const created = await api<Trial>('/api/v1/trial-productions', {
        method: 'POST',
        body: JSON.stringify({
          title, template_id: templateId, source_mode: sourceMode,
          with_voice: withVoice, with_subtitles: withSubtitles,
          reference_policy: policy, video_policy: videoPolicy,
          // 绑定顶栏「当前项目」：绑定后成片验收完成会把产物归档到该项目目录，
          // 不绑定则后端只能跳过归档（历史行为）。
          project_id: currentProject?.id ?? null,
        }),
      })
      setSelected(created.id)
      await refreshList()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function createFromBoard() {
    if (!boardId) { setError('先选择一个已保存的分镜。'); return }
    setBusy(true); setError('')
    try {
      const created = await api<Trial>('/api/v1/trial-productions/from-storyboard', {
        method: 'POST',
        body: JSON.stringify({
          board_id: boardId, episode_index: episodeIndex, source_mode: sourceMode,
          reference_policy: policy, video_policy: videoPolicy,
          with_voice: withVoice, with_subtitles: withSubtitles,
          project_id: currentProject?.id ?? null,
        }),
      })
      setSelected(created.id)
      await refreshList()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  // 图生图空跑：不建任务、不生成画面，只验参考图 → 工作流注入这条链路通不通
  async function runDryRun() {
    if (!currentProject) { setError('先在顶栏选择当前项目：预演要按项目解析镜头资产绑定。'); return }
    if (!boardId) { setError('先选择一个已保存的分镜。'); return }
    setBusy(true); setError(''); setDryRun(null)
    try {
      // 直接读分镜：下拉框刚自动选中时 boardShots 可能还没填，不能靠它判断有没有镜头
      const detailData = await api<{ board: StoryboardBoard }>(`${apiPaths.storyboards}/${boardId}`)
      const episodes = detailData.board.payload?.episodes ?? []
      const index = Math.min(episodeIndex, Math.max(0, episodes.length - 1))
      const shots = episodes[index]?.shots || []
      if (!shots.length) throw new Error('这个分镜没有镜头，先去「分集与分镜」生成。')
      const data = await api<DryRunResult>('/api/v1/trial-productions/i2i/dry-run', {
        method: 'POST',
        body: JSON.stringify({
          project_id: currentProject.id,
          shots: shots.map((s, i) => ({
            shot_uid: s.id,
            shot_code: `E${index + 1}-S${String(i + 1).padStart(3, '0')}`,
            image_prompt: s.prompt || s.description || '',
          })),
        }),
      })
      setDryRun(data)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  // 图生视频空跑：用已完成试生产的镜头关键帧验「首帧 → LoadImage → 提交」这条链
  async function runI2vDryRun(id: string) {
    setBusy(true); setError(''); setI2vDry(null)
    try {
      const data = await api<I2vDryResult>('/api/v1/trial-productions/i2v/dry-run', {
        method: 'POST',
        body: JSON.stringify({ trial_id: id }),
      })
      setI2vDry(data)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function run(id: string) {
    setBusy(true); setError('')
    try {
      await api(`/api/v1/trial-productions/${id}/run`, { method: 'POST', body: '{}' })
      await loadDetail(id)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function cancel(id: string) {
    try {
      await api(`/api/v1/trial-productions/${id}/cancel`, { method: 'POST', body: '{}' })
      await loadDetail(id)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  async function bind(shotId: string, kind: string) {
    const field = `${shotId}:${kind}`
    const value = (bindings[field] || '').trim()
    if (!value) { setError('请填写 media_id'); return }
    setBusy(true); setError('')
    try {
      await api(`/api/v1/trial-productions/${selected}/shots/${shotId}/bind`, {
        method: 'POST', body: JSON.stringify({ [kind]: value }),
      })
      await loadDetail(selected as string)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function regenerate(shotId: string) {
    const draft = drafts[shotId]
    if (!selected || !draft) return
    setBusy(true); setError('')
    try {
      await api(`/api/v1/trial-productions/${selected}/shots/${shotId}/regenerate`, {
        method: 'POST',
        body: JSON.stringify({
          image_prompt: draft.image_prompt,
          voice_text: draft.voice_text,
          motion: draft.motion,
          duration_sec: Number(draft.duration_sec),
        }),
      })
      setOpenShot(null)
      await loadDetail(selected)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const report = detail?.report
  return <div className="page">
    <StageStrip stage="trial" hint="先试 1–3 个有代表性的镜头，确认脸和风格稳定后再扩大批量。"/>
    <div className="page-title"><div>
      <div className="eyebrow">STAGE 54 · SHOT-LEVEL TRIAL PRODUCTION</div>
      <h1>镜头试生产与代表试拍</h1>
      <p>镜头级素材绑定、真实 SRT 字幕烧录、FFmpeg 成片与 ffprobe 验收。AI 模式只在真实 ComfyUI/Wan/Piper 可用时生成。</p>
    </div><button className="outline-button" onClick={() => void refreshList()}><RefreshCw size={13}/>刷新列表</button></div>

    <section className="panel settings-panel">
      <div className="panel-heading"><div><h3><Clapperboard size={17}/>新建试生产</h3>
        <p>从已保存的分镜创建时，镜头 id 原样带过来，视觉资产绑定会直接作为图生图参考图；synthetic 模式只做 FFmpeg 合成占位并如实标注。</p></div></div>
      <div className="editor-grid">
        <label className="video-field">任务标题<input value={title} onChange={e => setTitle(e.target.value)} /></label>
        <label className="video-field">镜头模板<select value={templateId} onChange={e => setTemplateId(e.target.value)}>
          {templates.map(t => <option key={t.id} value={t.id}>{t.name}（{t.shot_count} 镜）</option>)}
        </select></label>
        <label className="video-field">素材来源<select value={sourceMode} onChange={e => setSourceMode(e.target.value as 'ai' | 'synthetic')}>
          <option value="synthetic">synthetic · FFmpeg 合成占位（可离线验收）</option>
          <option value="ai">ai · 真实 ComfyUI / Wan / Piper</option>
        </select></label>
        <label className="video-field">参考图策略<select value={policy} onChange={e => setPolicy(e.target.value as 'auto' | 'strict' | 'off' | 'dry_run')}>
          {(['auto', 'strict', 'dry_run', 'off'] as const).map(p => <option key={p} value={p}>{POLICY_LABEL[p]}</option>)}
        </select></label>
        <label className="video-field">镜头视频策略<select value={videoPolicy} onChange={e => setVideoPolicy(e.target.value as typeof videoPolicy)}>
          {(['auto', 'i2v', 't2v', 'h3_t2v', 'h3_i2v', 'dry_run', 'ken_burns'] as const).map(p => <option key={p} value={p}>{VIDEO_POLICY_LABEL[p]}</option>)}
        </select></label>
        <label className="video-field">选项<div className="trial-options">
          <label><input type="checkbox" checked={withVoice} onChange={e => setWithVoice(e.target.checked)}/>配音</label>
          <label><input type="checkbox" checked={withSubtitles} onChange={e => setWithSubtitles(e.target.checked)}/>烧录字幕</label>
        </div></label>
      </div>
      <div className="trial-create-row">
        <button className="primary-button" disabled={busy} onClick={() => void create()}><Play size={14}/>按模板创建</button>
        <span className="muted">
          {currentProject && spec
            ? `出片规格：${spec.aspect_ratio} ${spec.width}×${spec.height} ${spec.fps}fps（来自项目参数表，到项目工作区可改）`
            : '未选项目：将按默认 9:16 768×1280 24fps 出片'}
        </span>
      </div>

      <div className="trial-from-board">
        <div className="trial-from-board-head">
          <b><Layers size={14}/> 从分镜创建（带镜头 id 与资产绑定）</b>
          <span>{currentProject ? `项目：${currentProject.name}` : '未选择项目：无法读取分镜与绑定'}</span>
        </div>
        {currentProject ? (boards.length > 0 ? <>
          <div className="trial-from-board-controls">
            <label className="video-field">分镜<select value={boardId} onChange={e => void loadBoard(e.target.value)}>
              <option value="">选择分镜…</option>
              {boards.map(b => <option key={b.id} value={b.id}>{b.title} · {b.shot_count} 镜</option>)}
            </select></label>
            <label className="video-field">集数<select value={episodeIndex} onChange={e => setEpisodeIndex(Number(e.target.value))}>
              {episodeTitles.length === 0 && <option value={0}>—</option>}
              {episodeTitles.map((t, i) => <option key={i} value={i}>{t}</option>)}
            </select></label>
            <button className="primary-button" disabled={busy || !boardId} onClick={() => void createFromBoard()}><Play size={14}/>从分镜创建</button>
          </div>
          <p className="trial-board-hint">
            {(boardShots[episodeTitles[episodeIndex]] || []).length} 镜 ·
            已绑定资产 {(boardShots[episodeTitles[episodeIndex]] || []).filter(s => s.bound).length} 镜。
            常规试生产接受5～10镜；可到分镜页明确勾选1～10个代表镜头，按不同制作方式分批验证，不必删减正式分镜。
          </p>
          <div className="trial-dryrun-bar">
            <button className="outline-button" disabled={busy} onClick={() => void runDryRun()}>
              <Wand2 size={13}/>图生图预演（不生成）
            </button>
            <small>按本集镜头的资产绑定走一遍「参考图 → LoadImage → denoise」并落盘留证，不提交 ComfyUI；装好 ComfyUI 后同一按钮会给出就绪/缺口。</small>
          </div>
        </> : <p className="trial-board-hint">当前项目还没有已保存的分镜，先到「分集与分镜」生成并保存。</p>) : null}
      </div>

      {dryRun && <div className="trial-dryrun">
        <div className="trial-dryrun-head">
          <b>图生图空跑 · {dryRun.workflow}</b>
          <span className={dryRun.ready_count > 0 ? 'on' : 'warn'}>
            {dryRun.ready_count}/{dryRun.shot_count} 镜就绪 · 未执行生成
          </span>
        </div>
        <p className="trial-dryrun-meta">
          ComfyUI object_info：{dryRun.object_info_available ? '可用' : `不可用（${dryRun.object_info_error || '未连接'}）`}
          {` · denoise ${dryRun.denoise}`}
          {dryRun.report_path ? ` · 留证 ${dryRun.report_path.split(/[\\/]/).slice(-2).join('/')}` : ''}
        </p>
        {dryRun.shots[0]?.workflow_path && <p className="trial-dryrun-path">
          期望工作流路径：<code>{dryRun.shots[0].workflow_path}</code>
          {dryRun.shots[0].workflow_exists ? '（已存在）' : '（缺失：先在 ComfyUI 里保存这张图生图工作流）'}
        </p>}
        <div className="trial-dryrun-rows">{dryRun.shots.map((row, i) => <div className="trial-dryrun-row" key={row.shot_uid || i}>
          <span className={`trial-dryrun-tag ${row.ready ? 'on' : ''}`}>{row.ready ? '就绪' : '有缺口'}</span>
          <b>{row.shot_code || row.shot_uid || `第 ${i + 1} 镜`}</b>
          <span className="trial-dryrun-facts">
            {`绑定 ${row.bound_count} 个资产`}
            {row.reference?.exists
              ? ` · 参考图 ${row.reference.format || '?'} ${row.reference.width ?? '?'}×${row.reference.height ?? '?'} ${Math.round((row.reference.bytes || 0) / 1024)}KB`
              : ' · 无可用参考图'}
            {row.injected ? ` · LoadImage #${row.injected.load_image_node ?? '?'} · denoise ${row.injected.denoise ?? '—'}` : ''}
          </span>
          {(row.blockers || []).length > 0 && <ul className="trial-dryrun-blockers">
            {(row.blockers || []).map((b, k) => <li key={k}>{b}</li>)}
          </ul>}
        </div>)}</div>
      </div>}

      <small className="trial-project-hint">
        {currentProject ? `成片将归档到当前项目：${currentProject.name}` : '未选择当前项目：可在顶栏选择，否则成片不会自动归档'}
      </small>
    </section>

    {items.length > 0 && <section className="panel settings-panel">
      <div className="panel-heading"><div><h3><Activity size={17}/>任务列表</h3><p>点击任务查看镜头级来源、验收结果与成片。</p></div></div>
      <div className="trial-list">{items.map(item => <button key={item.id}
        className={`trial-list-row ${selected === item.id ? 'active' : ''}`}
        onClick={() => setSelected(item.id)}>
        <span><b>{item.title}</b><small>{item.id} · {item.shot_count ?? item.shots?.length ?? '—'} 镜 · {item.source_mode}</small></span>
        <span className={item.status === 'succeeded' ? 'trial-ok' : item.status === 'failed' ? 'trial-bad' : ''}>
          {item.status} · {item.progress}%</span>
      </button>)}</div>
    </section>}

    {detail && <section className="panel settings-panel">
      <div className="panel-heading"><div><h3><Film size={17}/>镜头级明细 · {detail.title}</h3>
        <p>阶段：{detail.phase} · 状态：{detail.status} · 进度：{detail.progress}%</p></div>
        <div className="trial-actions">
          {detail.status === 'succeeded' && <button className="outline-button" disabled={busy}
            onClick={() => void runI2vDryRun(detail.id)}><Wand2 size={13}/>图生视频预演（不生成）</button>}
          {['draft', 'failed', 'cancelled'].includes(detail.status) && <button className="primary-button" disabled={busy} onClick={() => void run(detail.id)}><Play size={14}/>开始生产</button>}
          {detail.status === 'running' && <button className="outline-button" onClick={() => void cancel(detail.id)}><Square size={13}/>请求取消</button>}
        </div>
      </div>
      {Boolean(detail.stale_final) && <p className="analysis-message warn">
        <AlertTriangle size={14}/>当前成片是上一次成功版本：本次重跑或生产失败，新镜头没有合入成片。
      </p>}
      {i2vDry && <div className="trial-dryrun">
        <div className="trial-dryrun-head">
          <b>图生视频空跑 · {i2vDry.workflow}</b>
          <span className={i2vDry.ready_count > 0 ? 'on' : 'warn'}>
            {i2vDry.ready_count}/{i2vDry.shot_count} 镜就绪 · 未执行生成
          </span>
        </div>
        <p className="trial-dryrun-meta">
          ComfyUI object_info：{i2vDry.object_info_available ? '可用' : `不可用（${i2vDry.object_info_error || '未连接'}）`}
          {i2vDry.report_path ? ` · 留证 ${i2vDry.report_path.split(/[\\/]/).slice(-2).join('/')}` : ''}
        </p>
        {i2vDry.shots[0]?.workflow_path && <p className="trial-dryrun-path">
          期望工作流路径：<code>{i2vDry.shots[0].workflow_path}</code>
          {i2vDry.shots[0].workflow_exists ? '（已存在）' : '（缺失：先在 ComfyUI 里保存图生视频工作流）'}
        </p>}
        <div className="trial-dryrun-rows">{i2vDry.shots.map((row, i) => <div className="trial-dryrun-row" key={row.shot_id || i}>
          <span className={`trial-dryrun-tag ${row.ready ? 'on' : ''}`}>{row.ready ? '就绪' : '有缺口'}</span>
          <b>{row.shot_id || `第 ${i + 1} 镜`}</b>
          <span className="trial-dryrun-facts">
            {row.first_frame?.exists
              ? `首帧 ${row.first_frame.format || '?'} ${row.first_frame.width ?? '?'}×${row.first_frame.height ?? '?'} ${Math.round((row.first_frame.bytes || 0) / 1024)}KB`
              : '首帧缺失'}
            {row.keyframe_source ? ` · 关键帧来源 ${sourceLabel[row.keyframe_source] || row.keyframe_source}` : ''}
            {row.injected ? ` · LoadImage #${row.injected.load_image_node ?? '?'}` : ''}
          </span>
          {(row.blockers || []).length > 0 && <ul className="trial-dryrun-blockers">
            {(row.blockers || []).map((b, k) => <li key={k}>{b}</li>)}
          </ul>}
        </div>)}</div>
      </div>}
      <div className="trial-shots">{(detail.shots || []).map((shot, index) => <div className="trial-shot" key={shot.id}>
        <div className="trial-shot-head"><b>{String(index + 1).padStart(2, '0')} · {shot.title || shot.id}</b>
          <span>{shot.duration_sec}s · {shot.status}{shot.revision ? ` · 已重跑 ${shot.revision} 次` : ''}</span></div>
        {(shot.shot_uid || shot.shot_code) && <div className="trial-shot-meta">
          {shot.shot_code && <em>{shot.shot_code}</em>}
          {shot.shot_uid && <code>{shot.shot_uid}</code>}
          <span className={`trial-ref-badge ${shot.reference_applied ? 'on' : (shot.references?.length ? 'pending' : '')}`}>
            {shot.reference_applied ? '参考图已生效'
              : shot.references?.length ? `已绑定 ${shot.references.length} 个资产 · 未生效`
              : '无资产参考'}
          </span>
        </div>}
        {(shot.references?.length ?? 0) > 0 && <div className="trial-ref-row">
          {(shot.references || []).map(ref => <span className={`trial-ref-chip ${ref.cover_path ? '' : 'missing'}`} key={`${ref.asset_id}-${ref.asset_version_no}`}>
            <span className="trial-ref-thumb">
              {ref.cover_url ? <img src={mediaSrc(ref.cover_url)} alt=""/> : <ImageIcon size={11}/>}
            </span>
            <span>
              <b>{ref.name}</b>
              <small>
                {ref.role || '资产'} · v{ref.asset_version_no}
                {refDetail(ref)}
              </small>
            </span>
          </span>)}
        </div>}
        <p>{shot.image_prompt}</p>
        <div className="trial-sources"><span>关键帧：{sourceLabel[shot.generated?.keyframe?.source || 'none'] || '—'}</span>
          <span>镜头：{sourceLabel[shot.generated?.video?.source || 'none'] || '—'}</span>
          <span>配音：{sourceLabel[shot.generated?.voice?.source || 'none'] || '—'}</span></div>
        {shot.generated?.keyframe?.reference?.reason && <p className="trial-ref-reason">
          <AlertTriangle size={12}/>{shot.generated.keyframe.reference.reason}
        </p>}
        {shot.generated?.keyframe?.i2i_dry_run && <div className="trial-dryrun-inline">
          <span className={`trial-dryrun-tag ${shot.generated.keyframe.i2i_dry_run.ready ? 'on' : ''}`}>
            {shot.generated.keyframe.i2i_dry_run.ready ? '图生图预演就绪' : '图生图预演有缺口'}
          </span>
          <span>{shot.generated.keyframe.i2i_dry_run.injected
            ? `LoadImage #${shot.generated.keyframe.i2i_dry_run.injected.load_image_node ?? '?'} · denoise ${shot.generated.keyframe.i2i_dry_run.injected.denoise ?? '—'}`
            : '未生成工作流快照（缺工作流或 ComfyUI）'}</span>
          {(shot.generated.keyframe.i2i_dry_run.blockers || []).map((b, i) => <em key={i}>{b}</em>)}
        </div>}
        {shot.generated?.video?.reason && <p className="trial-ref-reason">
          <AlertTriangle size={12}/>{shot.generated.video.reason}
          {shot.generated.video.first_frame ? ` · 首帧 ${shot.generated.video.first_frame}` : ''}
        </p>}
        {shot.generated?.video?.i2v_dry_run && <div className="trial-dryrun-inline">
          <span className={`trial-dryrun-tag ${shot.generated.video.i2v_dry_run.ready ? 'on' : ''}`}>
            {shot.generated.video.i2v_dry_run.ready ? '图生视频预演就绪' : '图生视频预演有缺口'}
          </span>
          <span>{shot.generated.video.i2v_dry_run.injected
            ? `首帧 → LoadImage #${shot.generated.video.i2v_dry_run.injected.load_image_node ?? '?'}（${shot.generated.video.i2v_dry_run.injected.image || '—'}）`
            : '未生成工作流快照（缺工作流或 ComfyUI）'}</span>
          {(shot.generated.video.i2v_dry_run.blockers || []).map((b, i) => <em key={i}>{b}</em>)}
        </div>}
        <div className="trial-shot-foot">
          <button className="outline-button" disabled={busy || ['running', 'queued'].includes(detail.status)}
            onClick={() => setOpenShot(openShot === shot.id ? null : shot.id)}>
            <Wand2 size={12}/>{openShot === shot.id ? '收起重拍' : '重拍此镜'}
          </button>
          <small>只重跑这一镜，完成后按新时长重新拼接整片；其他镜头不动</small>
        </div>
        {openShot === shot.id && drafts[shot.id] && <div className="trial-shot-editor">
          <label className="video-field">画面提示词
            <textarea rows={3} value={drafts[shot.id].image_prompt}
              onChange={e => setDrafts({ ...drafts, [shot.id]: { ...drafts[shot.id], image_prompt: e.target.value } })} />
          </label>
          <div className="trial-editor-row">
            <label className="video-field">运镜
              <select value={drafts[shot.id].motion}
                onChange={e => setDrafts({ ...drafts, [shot.id]: { ...drafts[shot.id], motion: e.target.value } })}>
                {MOTIONS.map(m => <option key={m} value={m}>{MOTION_LABEL[m]}</option>)}
              </select>
            </label>
            <label className="video-field">时长（秒）
              <input type="number" min={2} max={15} value={drafts[shot.id].duration_sec}
                onChange={e => setDrafts({
                  ...drafts,
                  [shot.id]: { ...drafts[shot.id], duration_sec: Number(e.target.value) },
                })} />
            </label>
          </div>
          <label className="video-field">配音文本
            <input value={drafts[shot.id].voice_text}
              onChange={e => setDrafts({ ...drafts, [shot.id]: { ...drafts[shot.id], voice_text: e.target.value } })} />
          </label>
          <div className="trial-editor-actions">
            <button className="primary-button" disabled={busy} onClick={() => void regenerate(shot.id)}>
              <RefreshCw size={13}/>保存并重拍
            </button>
            <small>{shot.reference_ready ? `本镜有 ${shot.reference_ready} 张参考图可交给工作流（按「正面 > 45° > 侧面」取前三张）`
              : '本镜没有可用资产参考图，重跑后仍是当前素材来源'}</small>
          </div>
        </div>}
        {['keyframe_media_id', 'video_media_id', 'voice_media_id'].map(kind => <div className="trial-bind" key={kind}>
          <input value={bindings[`${shot.id}:${kind}`] || ''} placeholder={`${kind}（media_id）`}
            onChange={e => setBindings({ ...bindings, [`${shot.id}:${kind}`]: e.target.value })} />
          <button className="outline-button" disabled={busy || detail.status === 'running'} onClick={() => void bind(shot.id, kind)}><Link2 size={12}/>绑定</button>
        </div>)}
      </div>)}</div>
    </section>}

    {report && <section className="panel settings-panel">
      <div className="panel-heading"><div><h3><Subtitles size={17}/>验收报告</h3>
        <p>source 字段来自真实执行分支：wan_i2v / h3_i2v 是关键帧当首帧的图生视频，wan_ltx 是 Wan 纯文生视频，h3_t2v 是 MiniMax H3 纯文生视频；两张 H3 视频链都自带音频。synthetic / ken_burns 不代表 AI 生成。</p></div></div>
      <div className="stats-row trial-report-stats">
        <div className="stat-card"><span>镜头数 / 时长</span><b>{report.shot_count} / {report.duration_sec}s</b><small>试生产范围</small></div>
        <div className="stat-card"><span>AI 生成镜头</span><b>{report.ai_generated_shots ?? 0}</b><small>其中图生图 {report.img2img_shots ?? 0}</small></div>
        <div className="stat-card"><span>合成占位镜头</span><b>{report.synthetic_shots ?? 0}</b><small>非 AI 生成</small></div>
        <div className="stat-card"><span>参考图生效</span><b>{report.reference_applied_shots ?? 0} / {report.reference_bound_shots ?? 0}</b><small>已绑定镜头</small></div>
        <div className="stat-card"><span>ffprobe 验收</span><b>{report.validation?.valid ? '通过' : '未通过'}</b><small>{report.validation?.duration_sec ?? '—'} 秒</small></div>
      </div>
      <div className="trial-report-rows">
        <div><b>关键帧来源</b><span>{(report.keyframe_sources || []).join(' · ')}</span></div>
        <div><b>镜头来源</b><span>{(report.video_sources || []).join(' · ')}</span></div>
        <div><b>镜头视频链路</b><span>
          首帧图生视频 {report.i2v_shots ?? 0} 镜 · Wan 文生视频 {report.t2v_shots ?? 0} 镜 · H3 文生视频 {report.h3_t2v_shots ?? 0} 镜 · H3 首帧图生视频 {report.h3_i2v_shots ?? 0} 镜 · FFmpeg 运镜 {report.ken_burns_shots ?? 0} 镜
          {report.video_preflight ? ` · ${VIDEO_POLICY_LABEL[report.video_policy || ''] || report.video_policy || '—'}` : ''}
          {report.video_preflight ? ` · 图生视频工作流${report.video_preflight.workflow_exists ? '存在' : '缺失'}${report.video_preflight.i2v_capable ? '（可接首帧）' : '（无首帧入口）'}` : ''}
          {report.video_preflight ? ` · 文生视频工作流${report.video_preflight.t2v_workflow_exists ? '存在' : '缺失'}${report.video_preflight.t2v_capable ? '（无首帧入口）' : '（含首帧入口，不可当 t2v）'}` : ''}
          {report.video_preflight ? ` · H3 文生视频${report.video_preflight.h3_t2v_workflow_exists ? '工作流存在' : '工作流缺失'}${report.video_preflight.h3_t2v_capable ? '（无首帧，可执行）' : ''}` : ''}
          {report.video_preflight ? ` · H3 图生视频${report.video_preflight.h3_i2v_workflow_exists ? '工作流存在' : '工作流缺失'}${report.video_preflight.h3_i2v_capable ? '（有首帧，可执行）' : ''}` : ''}</span></div>
        {(report.i2v_dry_run_shots ?? 0) > 0 && <div><b>图生视频预演</b><span>
          {report.i2v_dry_run_shots} 镜空跑 · 就绪 {report.i2v_dry_run_ready ?? 0} 镜 · 已执行生成 0 镜</span></div>}
        <div><b>配音来源</b><span>{(report.voice_sources || []).join(' · ')} / 音频轨：{report.audio_source}</span></div>
        <div><b>参考图策略</b><span>{POLICY_LABEL[report.reference_policy] || report.reference_policy || '—'}
          {detail.spec?.reference_preflight ? ` · 图生图${detail.spec.reference_preflight.i2i_available ? '可用' : '不可用'}（${detail.spec.reference_preflight.i2i_workflow || '—'}）` : ''}</span></div>
        {(report.img2img_dry_run_shots ?? 0) > 0 && <div><b>图生图预演</b><span>
          {report.img2img_dry_run_shots} 镜空跑 · 就绪 {report.img2img_dry_run_ready ?? 0} 镜 · 已执行生成 0 镜
          {report.i2i_preflight?.workflow ? ` · 工作流${report.i2i_preflight.workflow_exists ? '存在' : '缺失'}` : ''}
          {report.i2i_preflight ? ` · object_info ${report.i2i_preflight.object_info_available ? '可用' : '不可用'}` : ''}</span></div>}
        {(report.reference_details || []).some((r: any) => r.reason) && <div><b>未生效原因</b><span>
          {(report.reference_details || []).filter((r: any) => r.reason)
            .map((r: any) => `${r.shot_code || r.shot_id}：${r.reason}`).join('；')}</span></div>}
        <div><b>字幕</b><span>{report.subtitle_burned ? '已烧录 SRT' : '未烧录'}</span></div>
        {report.last_regenerated_shot && <div><b>最近单镜重拍</b><span>{report.last_regenerated_shot}
          {report.revisions?.[report.last_regenerated_shot] ? ` · 第 ${report.revisions[report.last_regenerated_shot]} 次` : ''}
          {report.last_regenerate_elapsed_sec ? ` · 用时 ${report.last_regenerate_elapsed_sec}s` : ''}</span></div>}
        <div><b>归档</b><span>{typeof report.archive === 'object' ? report.archive.status : String(report.archive || '—')}</span></div>
        {report.validation?.sha256 && <div><b>SHA-256</b><span className="trial-hash">{report.validation.sha256}</span></div>}
      </div>
      {detail.final_url && <a className="primary-button" href={mediaFileUrl(detail.final_url)} target="_blank" rel="noreferrer"><Film size={14}/>下载/预览成片</a>}
      {detail.error && <p className="analysis-message warn"><AlertTriangle size={14}/>{detail.error}</p>}
      {report.validation?.valid && <p className="analysis-message"><CheckCircle2 size={14}/>{report.note}</p>}
    </section>}

    {error && <div className="analysis-message warn"><AlertTriangle size={14}/>{error}</div>}
  </div>
}

/** 参考图组摘要：只把本机真实存在的图算进“会参与生成”的张数，丢了的图单独说。 */
function refDetail(ref: ShotRef): string {
  const usable = (ref.references || []).filter(r => r.path)
  if (usable.length > 1) {
    const lost = (ref.references || []).length - usable.length
    return ` · ${usable.length} 张角度图（${usable.map(r => r.angle_label).join('/')}）${lost ? ` · ${lost} 张缺文件` : ''}`
  }
  return ref.cover_path || usable.length ? '' : ' · 参考图缺失'
}
