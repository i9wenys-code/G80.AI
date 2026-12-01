import { useEffect, useRef, useState } from 'react'
import {
  Activity, AlertTriangle, Check, Clapperboard, Film, FolderTree, Image as ImageIcon,
  LoaderCircle, Mic2, Play, RefreshCw, Sparkles,
} from 'lucide-react'
import {
  API_BASE, api, apiPaths, fetchProjectSpec, mediaFileUrl, type Project, type FullEpisodeCapabilities,
  type FullEpisodeJob, type FullEpisodeShot, type FullEpisodeStep,
  type FullEpisodeSummary, type FullEpisodeTemplate, type ProjectSpec,
} from './api'
import { getCurrentProject } from './currentProject'

const MOTIONS = ['zoom_in', 'zoom_out', 'pan_left', 'pan_right', 'static']
const MOTION_LABEL: Record<string, string> = {
  zoom_in: '缓慢推进', zoom_out: '缓慢拉远', pan_left: '左移', pan_right: '右移', static: '固定',
}
const STATUS_LABEL: Record<string, string> = {
  queued: '排队中', running: '运行中', succeeded: '已完成', failed: '失败', cancelled: '已取消',
}

function StepRow({ step }: { step: FullEpisodeStep }) {
  const ok = step.status === 'ok'
  const bad = step.status === 'failed'
  const skipped = step.status === 'skipped' || step.status === 'degraded'
  return (
    <div className={`fe-step ${ok ? 'ok' : bad ? 'bad' : skipped ? 'warn' : ''}`}>
      <span className="fe-step-dot">
        {step.status === 'running' ? <LoaderCircle size={12} className="fe-spin" />
          : bad ? <AlertTriangle size={12} /> : ok ? <Check size={12} /> : <Activity size={12} />}
      </span>
      <div className="fe-step-body">
        <b>{step.name}<em>{step.detail || step.status}</em></b>
        {step.url && <a href={API_BASE + mediaFileUrl(step.url)} target="_blank" rel="noreferrer">查看产物 →</a>}
      </div>
    </div>
  )
}

export default function FullEpisodeStudio() {
  const [caps, setCaps] = useState<FullEpisodeCapabilities | null>(null)
  const [templates, setTemplates] = useState<FullEpisodeTemplate[]>([])
  const [projects, setProjects] = useState<Project[]>([])
  const [templateId, setTemplateId] = useState('six_shot_30s')
  const [title, setTitle] = useState('')
  const [shots, setShots] = useState<FullEpisodeShot[]>([])
  // 默认跟随项目参数表：这一页以前自带一组 768×1280，和试生产/批量各写各的。
  const [overrideSize, setOverrideSize] = useState(false)
  const [width, setWidth] = useState(768)
  const [height, setHeight] = useState(1280)
  const [fps, setFps] = useState(24)
  const [spec, setSpec] = useState<ProjectSpec | null>(null)
  const [withVoice, setWithVoice] = useState(true)
  const [voiceMode, setVoiceMode] = useState('single')
  const [voiceInstruct, setVoiceInstruct] = useState('清晰自然的普通话旁白，节奏平稳')
  const [projectId, setProjectId] = useState('')
  const [archive, setArchive] = useState(false)
  const [job, setJob] = useState<FullEpisodeJob | null>(null)
  const [jobs, setJobs] = useState<FullEpisodeSummary[]>([])
  const [activeJobId, setActiveJobId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pollRef = useRef<number | null>(null)

  const loadMeta = () => {
    api<FullEpisodeCapabilities>(apiPaths.fullEpisode + '/capabilities').then(setCaps).catch(e => setError(e.message))
    api<{ templates: FullEpisodeTemplate[] }>(apiPaths.fullEpisode + '/templates')
      .then(d => { setTemplates(d.templates); applyTemplate(d.templates[0]) })
      .catch(e => setError(e.message))
    api<{ items: Project[] }>(apiPaths.projects)
      .then(d => {
        const list = d.items || []
        setProjects(list)
        // 顶栏已选「当前项目」时直接代入，避免每次手选（项目一多极易错配）。
        const seeded = getCurrentProject()
        if (seeded && list.some(p => p.id === seeded.id)) {
          setProjectId(prev => prev || seeded.id)
          setArchive(prev => prev || true)
        }
      })
      .catch(() => {})
    api<{ items: FullEpisodeSummary[] }>(apiPaths.fullEpisode + '/jobs')
      .then(d => setJobs(d.items)).catch(() => {})
  }
  useEffect(() => { loadMeta(); return () => { if (pollRef.current) window.clearInterval(pollRef.current) } }, [])

  function applyTemplate(template?: FullEpisodeTemplate) {
    if (!template) return
    setTemplateId(template.id)
    setShots(template.shots.map(s => ({ ...s })))
    // 模板自带的尺寸只作为"手动覆盖"时的初值，不再直接决定出片尺寸。
    setWidth(template.width); setHeight(template.height); setFps(template.fps)
    setTitle(t => t || template.name)
  }

  // 选中的项目决定出片尺寸；没选项目时后端走全站默认。
  useEffect(() => {
    if (!projectId) { setSpec(null); return }
    let alive = true
    fetchProjectSpec(projectId).then(s => { if (alive) setSpec(s) }).catch(() => { if (alive) setSpec(null) })
    return () => { alive = false }
  }, [projectId])

  useEffect(() => {
    if (!activeJobId) return
    if (pollRef.current) window.clearInterval(pollRef.current)
    pollRef.current = window.setInterval(() => {
      api<FullEpisodeJob>(apiPaths.fullEpisode + '/jobs/' + activeJobId)
        .then(j => {
          setJob(j)
          if (j.status === 'succeeded' || j.status === 'failed' || j.status === 'cancelled') {
            if (pollRef.current) window.clearInterval(pollRef.current)
            setActiveJobId('')
            api<{ items: FullEpisodeSummary[] }>(apiPaths.fullEpisode + '/jobs')
              .then(d => setJobs(d.items)).catch(() => {})
          }
        })
        .catch(e => { setError(e.message); if (pollRef.current) window.clearInterval(pollRef.current); setActiveJobId('') })
    }, 2000)
    return () => { if (pollRef.current) window.clearInterval(pollRef.current) }
  }, [activeJobId])

  async function submit() {
    setBusy(true); setError(''); setJob(null)
    try {
      const r = await api<{ job_id: string }>(apiPaths.fullEpisode + '/jobs', {
        method: 'POST',
        body: JSON.stringify({
          template_id: templateId, title, shots,
          // 不覆盖时传 null：后端按项目参数表解析，与试生产/批量队列同一套规则。
          width: overrideSize ? width : null, height: overrideSize ? height : null, fps: overrideSize ? fps : null,
          with_voice: withVoice, voice_mode: voiceMode, voice_instruct: voiceInstruct,
          project_id: projectId || null, archive,
        }),
      })
      setActiveJobId(r.job_id)
      setJob({ job_id: r.job_id, status: 'queued', progress: 0, phase: 'queued',
        created_at: '', updated_at: '', title, template_id: templateId, spec: {},
        steps: [], shots: [], render_mode: 'ken_burns', note: '' })
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  function updateShot(index: number, patch: Partial<FullEpisodeShot>) {
    setShots(prev => prev.map((s, i) => i === index ? { ...s, ...patch } : s))
  }

  const ready = !!caps?.comfyui.reachable && !!caps?.text_to_image.available && !!caps?.ffmpeg.available
  const totalSec = shots.reduce((sum, s) => sum + Number(s.duration_sec || 0), 0)
  const running = !!activeJobId

  return (
    <div className="fe-page">
      <div className="fe-head">
        <div><h2>6 镜运镜样片（测试）</h2><p>逐镜文生图 → Ken Burns 动态镜头 → 拼接混音 → 成片归档，异步任务真实出片</p></div>
        <button className="fe-btn ghost" onClick={loadMeta}><RefreshCw size={12} /> 刷新</button>
      </div>

      <div className="fe-panel">
        <div className="fe-panel-title"><Activity size={13} /> 本机真实能力 <small>任务提交前先确认，不用占位状态冒充可用</small></div>
        <div className="fe-caps">
          <span className={`fe-chip ${caps?.comfyui.reachable ? 'ok' : 'bad'}`}>ComfyUI {caps?.comfyui.reachable ? '在线' : '不可达'}</span>
          <span className={`fe-chip ${caps?.text_to_image.available ? 'ok' : 'bad'}`}>文生图 {caps?.text_to_image.available ? '就绪' : '缺失'}</span>
          <span className={`fe-chip ${caps?.tts.available ? 'ok' : 'bad'}`}>Qwen3-TTS {caps?.tts.available ? '可用' : '缺失（静音出片）'}</span>
          <span className={`fe-chip ${caps?.ffmpeg.available ? 'ok' : 'bad'}`}>FFmpeg {caps?.ffmpeg.available ? '可用' : '缺失'}</span>
          <span className={`fe-chip ${caps?.six_shot.wan_video_available ? 'ok' : 'warn'}`}>
            Wan 图生视频 {caps?.six_shot.wan_video_available ? '有节点' : '缺失 → Ken Burns'}
          </span>
        </div>
        {caps && !ready && <div className="fe-notice bad"><AlertTriangle size={12} /> 前置能力不齐，无法保证出片；请按红色项配置后刷新。</div>}
        {caps && <div className="fe-note">{caps.six_shot.note}</div>}
      </div>

      <div className="fe-grid">
        <div className="fe-panel">
          <div className="fe-panel-title"><Clapperboard size={13} /> 模板与参数</div>
          <label className="fe-label">模板
            <select value={templateId} onChange={e => {
              setTemplateId(e.target.value)
              applyTemplate(templates.find(t => t.id === e.target.value))
            }}>
              {templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </label>
          <label className="fe-label">整集标题
            <input value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：灵膳丹王·第01集试播" />
          </label>
          <div className="fe-row">
            <label className="fe-check">
              <input type="checkbox" checked={overrideSize} onChange={e => setOverrideSize(e.target.checked)} />
              覆盖项目参数
            </label>
            {overrideSize ? <>
              <label className="fe-label">宽<input type="number" value={width} onChange={e => setWidth(Number(e.target.value))} /></label>
              <label className="fe-label">高<input type="number" value={height} onChange={e => setHeight(Number(e.target.value))} /></label>
              <label className="fe-label">帧率
                <select value={fps} onChange={e => setFps(Number(e.target.value))}>
                  {[12, 16, 24, 30].map(f => <option key={f} value={f}>{f} fps</option>)}
                </select>
              </label>
            </> : <span className="fe-size-hint">
              {spec
                ? `按项目参数：${spec.aspect_ratio} · ${spec.width}×${spec.height} · ${spec.fps}fps`
                : projectId ? '读取项目参数…' : '未选项目：按全站默认 9:16 · 768×1280 · 24fps'}
            </span>}
          </div>
          <div className="fe-row fe-checks">
            <label className="fe-check"><input type="checkbox" checked={withVoice} onChange={e => setWithVoice(e.target.checked)} /> 生成旁白</label>
            <label className="fe-label small">旁白模式
              <select value={voiceMode} onChange={e => setVoiceMode(e.target.value)} disabled={!withVoice}>
                <option value="single">整段一次生成（省时）</option>
                <option value="per_shot">逐镜生成再拼接</option>
              </select>
            </label>
          </div>
          <label className="fe-label">声音描述<input value={voiceInstruct} onChange={e => setVoiceInstruct(e.target.value)} disabled={!withVoice} /></label>
          <div className="fe-row fe-checks">
            <label className="fe-check"><input type="checkbox" checked={archive} onChange={e => setArchive(e.target.checked)} /> 完成后归档到项目</label>
            <label className="fe-label small">项目
              <select value={projectId} onChange={e => setProjectId(e.target.value)} disabled={!archive}>
                <option value="">选择项目…</option>
                {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          </div>
          <div className="fe-actions">
            <button className="fe-btn primary" onClick={submit} disabled={busy || running || shots.length === 0}>
              {busy || running ? <LoaderCircle size={12} className="fe-spin" /> : <Play size={12} />}
              {running ? '任务运行中…' : `开始整集生成（${shots.length} 镜 / ${totalSec}s）`}
            </button>
            {running && <button className="fe-btn ghost" onClick={() => {
              api(apiPaths.fullEpisode + '/jobs/' + job?.job_id + '/cancel', { method: 'POST' })
                .then(() => setError('取消请求已发送，将在当前步骤后停止。')).catch(e => setError(e.message))
            }}>取消</button>}
          </div>
          {error && <div className="fe-notice bad"><AlertTriangle size={12} />{error}</div>}
        </div>

        <div className="fe-panel">
          <div className="fe-panel-title"><Film size={13} /> 六镜拍摄表 <small>提示词与旁白可逐镜修改</small></div>
          {shots.length === 0 && <div className="fe-muted">模板加载中…</div>}
          {shots.map((s, i) => (
            <div className="fe-shot" key={i}>
              <div className="fe-shot-head">
                <b>{s.id} · {s.title}</b>
                <select value={s.motion} onChange={e => updateShot(i, { motion: e.target.value })}>
                  {MOTIONS.map(m => <option key={m} value={m}>{MOTION_LABEL[m]}</option>)}
                </select>
                <input type="number" min={2} max={15} value={s.duration_sec}
                  onChange={e => updateShot(i, { duration_sec: Number(e.target.value) })} title="秒" />
              </div>
              <textarea rows={2} value={s.image_prompt} onChange={e => updateShot(i, { image_prompt: e.target.value })} placeholder="画面提示词" />
              <input value={s.voice_text} onChange={e => updateShot(i, { voice_text: e.target.value })} placeholder="本镜旁白（可留空）" />
            </div>
          ))}
        </div>
      </div>

      {job && <div className="fe-panel">
        <div className="fe-panel-title"><Sparkles size={13} /> 任务进度
          <small>{job.job_id} · {STATUS_LABEL[job.status] || job.status} · {job.progress}%</small>
        </div>
        <div className="fe-progress"><i style={{ width: `${job.progress}%` }} /></div>
        {job.error && <div className="fe-notice bad"><AlertTriangle size={12} />{job.error}</div>}
        {job.note && job.status === 'succeeded' && <div className="fe-notice ok"><Check size={12} />{job.note}</div>}
        {job.archive && <div className="fe-notice ok"><FolderTree size={12} />归档完成：{String(job.archive.valid)} · {String(job.archive.manifest_path || '')}</div>}
        <div className="fe-steps">{job.steps.slice(-14).map((s, i) => <StepRow key={i} step={s} />)}</div>
        {job.video_url && <div className="fe-result">
          <video controls src={API_BASE + mediaFileUrl(job.video_url)} />
          <div className="fe-result-meta">
            <b>整集成片已生成</b>
            <small>{job.duration_sec}s · {job.size_bytes ? (job.size_bytes / 1024 / 1024).toFixed(2) : '—'} MB · {job.render_mode}</small>
            <a className="fe-btn primary" href={API_BASE + mediaFileUrl(job.video_url)} target="_blank" rel="noreferrer">打开 / 下载 MP4</a>
          </div>
        </div>}
        {job.shots.some(s => s.image_media_id) && <div className="fe-shot-assets">
          {job.shots.map((s, i) => <div key={i} className="fe-asset">
            <b>{s.id}</b>
            {s.image_media_id && <a href={API_BASE + mediaFileUrl(`/api/v1/media/${s.image_media_id}`)} target="_blank" rel="noreferrer"><ImageIcon size={11} /> 关键帧</a>}
            {s.video_media_id && <a href={API_BASE + mediaFileUrl(`/api/v1/media/${s.video_media_id}`)} target="_blank" rel="noreferrer"><Film size={11} /> 镜头</a>}
            {s.voice_media_id && <a href={API_BASE + mediaFileUrl(`/api/v1/media/${s.voice_media_id}`)} target="_blank" rel="noreferrer"><Mic2 size={11} /> 旁白</a>}
          </div>)}
        </div>}
      </div>}

      <div className="fe-panel">
        <div className="fe-panel-title"><Activity size={13} /> 最近任务 <small>点击载入详情；中断任务不会被显示为运行中</small></div>
        {jobs.length === 0 && <div className="fe-muted">暂无任务</div>}
        {jobs.map(j => <button key={j.job_id} className="fe-job" onClick={() => {
          api<FullEpisodeJob>(apiPaths.fullEpisode + '/jobs/' + j.job_id).then(setJob).catch(e => setError(e.message))
        }}>
          <b>{j.title || j.job_id}</b>
          <small>{j.created_at} · {j.job_id}</small>
          <span className={`fe-chip ${j.status === 'succeeded' ? 'ok' : j.status === 'failed' ? 'bad' : 'warn'}`}>
            {STATUS_LABEL[j.status] || j.status} {j.progress}%
          </span>
        </button>)}
      </div>
    </div>
  )
}
