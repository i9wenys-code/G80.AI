import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Cloud, Cpu, ImagePlus, LoaderCircle, Sparkles, Wand2 } from 'lucide-react'
import { api, ApiError, mediaSrc } from './api'
import { ComfyUnreachableHint } from './comfyService'
import ZoomImage from './ZoomImage'

/**
 * 资产定妆图生成（A5）。
 *
 * 只做两件事：把资产卡里的文字设定画成一张图；用户看着满意再决定写不写入资产。
 * 默认「只生成」，不点「设为主参考图 / 加入参考图组」就不动资产——生成十张里挑一张
 * 才是正常的用法，自动覆盖封面会把之前的定妆图冲掉。
 *
 * 模型清单来自后端：管线 05 声明的本地文生图（Qwen-Image 等，排最前）→ ComfyUI 用户
 * 工作流 → 已配置的云端 Provider → 规划中的厂商（列出来但不可点）。这里不再自己拼名字。
 */

type PortraitModel = {
  id: string; mode: 'local' | 'cloud'; kind?: 'pipeline' | 'ui' | 'provider' | 'planned'
  label: string; available: boolean; reason: string; detail?: string
  workflow?: string; provider_id?: string; model?: string; needs_model?: boolean; engine?: string
  /** 后端预检：这份工作流的提示词有没有写入点。只在能连上 ComfyUI 且转换成功时才给值。 */
  prompt_ready?: boolean
}
type ModelsResp = {
  local: PortraitModel[]; cloud: PortraitModel[]; default: string; default_size: string
  sizes: string[]; angles: { id: string; label: string }[]; note: string
  pipeline?: { found: boolean; dir: string; note: string }
  comfy_note?: string
  routing?: { rule: string; local: string; cloud: string }
}
type Job = {
  id: string; asset_id: string; angle: string; angle_label: string; url: string; media_id: string
  model_label: string; mode: string; applied: string; created_at: string; prompt: string
  status: string; error?: string
}

const DEFAULT_ANGLES = [
  { id: 'front', label: '正面' },
  { id: 'three_quarter', label: '45°' },
  { id: 'side', label: '侧面' },
]

/** 下拉里的一行：可用与否都排进去，不可用的带「（不可用）」后缀，选中后下方说明缺什么。 */
function optionText(o: PortraitModel) {
  const tail = o.detail && o.kind !== 'planned' ? ` · ${o.detail}` : ''
  return `${o.label}${tail}${o.available ? '' : '（不可用）'}`
}

/** 常见的错填：把聊天模型当成图像模型（界面上真出现过 gpt-4o）。只提示，不拦。 */
function looksLikeChatModel(name: string) {
  return /^(gpt-4|gpt-3\.5|gpt-35|o1|o3|o4|chatgpt|claude|gemini)/i.test(name.trim())
    && !/image|dall/i.test(name)
}

export default function AssetPortraitPanel({ assetId, locked, hint, onApplied }: {
  assetId: string
  locked: boolean
  /** 第 04 步留下的分流建议：只做提示，选本地还是云端仍由这里决定。 */
  hint?: { route: 'local' | 'cloud'; reason: string } | null
  onApplied: () => void
}) {
  const [models, setModels] = useState<ModelsResp | null>(null)
  const [mode, setMode] = useState<'local' | 'cloud'>('local')
  const [modelId, setModelId] = useState('')
  const [cloudModel, setCloudModel] = useState('')
  const [size, setSize] = useState('')
  const [angles, setAngles] = useState<string[]>(['front'])
  const [extra, setExtra] = useState('')
  const [confirmCloud, setConfirmCloud] = useState(false)
  const [jobs, setJobs] = useState<Job[]>([])
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  // 本地生成失败且原因是 8188 连不上时，就地给一个「启动 ComfyUI」按钮，不用去别的页面。
  const [comfyDown, setComfyDown] = useState(false)
  const [preview, setPreview] = useState<{ angle: string; prompt: string; negative: string } | null>(null)
  const [previewOpen, setPreviewOpen] = useState(false)
  // 前端是热部署、后端要重编 EXE：两者不同步时这里会 404，如实提示而不是报"失败"。
  const [stale, setStale] = useState(false)

  const loadModels = useCallback(async () => {
    try {
      const data = await api<ModelsResp>('/api/v1/asset-portraits/models')
      setModels(data)
      setSize(prev => prev || data.default_size)
      const pick = data.default || ''
      setModelId(prev => prev || pick)
      if (pick.startsWith('cloud:')) setMode('cloud')
      const chosen = pick.startsWith('cloud:')
        ? data.cloud.find(x => x.id === pick)
        : data.local.find(x => x.id === pick)
      if (chosen?.model) setCloudModel(chosen.model)
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { setStale(true); return }
      setError(e instanceof Error ? e.message : '生成模型清单读取失败')
    }
  }, [])

  const loadHistory = useCallback(async () => {
    try {
      const data = await api<{ items: Job[] }>(`/api/v1/asset-portraits/${encodeURIComponent(assetId)}/history?limit=9`)
      setJobs(data.items || [])
    } catch {
      setJobs([])
    }
  }, [assetId])

  useEffect(() => { void loadModels() }, [loadModels])
  useEffect(() => { void loadHistory() }, [loadHistory])
  useEffect(() => { setPreview(null); setExtra('') }, [assetId])

  const options = useMemo(() => {
    if (!models) return [] as PortraitModel[]
    return mode === 'local' ? models.local : models.cloud
  }, [models, mode])

  const chosen = options.find(x => x.id === modelId) || options[0]
  const usable = options.filter(x => x.available)
  const angleList = models?.angles?.length ? models.angles : DEFAULT_ANGLES

  useEffect(() => {
    if (chosen && chosen.id !== modelId) setModelId(chosen.id)
    if (chosen?.model && !cloudModel) setCloudModel(chosen.model)
  }, [chosen, modelId, cloudModel])

  const ready = Boolean(
    chosen?.available
    && chosen.kind !== 'planned'
    && angles.length > 0
    && (mode === 'local' || (confirmCloud && (cloudModel.trim() || chosen?.model))),
  )

  function toggleAngle(id: string) {
    setAngles(prev => prev.includes(id) ? prev.filter(a => a !== id) : [...prev, id])
    setPreview(null)
  }

  async function showPreview() {
    if (!angles.length) { setError('先选一个角度再预览提示词。'); return }
    const angle = angles[0]
    setError('')
    try {
      const q = new URLSearchParams({ angle })
      if (extra.trim()) q.set('extra', extra.trim())
      const data = await api<{ angle: string; prompt: string; negative: string }>(
        `/api/v1/asset-portraits/${encodeURIComponent(assetId)}/prompt?${q.toString()}`,
      )
      setPreview(data)
      setPreviewOpen(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : '提示词预览失败')
    }
  }

  async function generate() {
    if (!ready) return
    setBusy(true); setError(''); setMessage(''); setPreview(null); setComfyDown(false)
    const made: Job[] = []
    try {
      for (let i = 0; i < angles.length; i++) {
        const angle = angles[i]
        const label = angleList.find(a => a.id === angle)?.label ?? angle
        setProgress(`正在生成 ${i + 1}/${angles.length}：${label}…`)
        // 提示词按角度单独取：三个角度的正文只有最后一句不同，交给后端算比前端拼更稳。
        const q = new URLSearchParams({ angle })
        if (extra.trim()) q.set('extra', extra.trim())
        const text = await api<{ prompt: string; negative: string }>(
          `/api/v1/asset-portraits/${encodeURIComponent(assetId)}/prompt?${q.toString()}`,
        )
        const res = await api<{ job: Job }>(
          `/api/v1/asset-portraits/${encodeURIComponent(assetId)}/generate`,
          {
            method: 'POST',
            body: JSON.stringify({
              mode, model_id: chosen?.id || modelId, angle,
              prompt: text.prompt, negative: text.negative,
              size, cloud_model: cloudModel.trim(), confirm_cloud: confirmCloud,
              apply: 'none',
            }),
          },
        )
        made.push(res.job)
        setJobs(prev => [res.job, ...prev])
      }
      setMessage(made.length > 1 ? `已生成 ${made.length} 张，挑一张点「设为主参考图」或「加入参考图组」。` : '已生成。满意再点「设为主参考图」。')
    } catch (e) {
      const text = e instanceof Error ? e.message : '生成失败'
      setError(text)
      // 后端报的是「ComfyUI 不可达」时，把「启动它」这条路直接摆在眼前，而不是让人自己去找 bat。
      setComfyDown(mode === 'local' && /ComfyUI/.test(text) && /8188|不可达|URLError|拒绝/.test(text))
    } finally {
      setBusy(false); setProgress('')
    }
  }

  async function applyJob(job: Job, apply: 'cover' | 'ref') {
    setBusy(true); setError(''); setMessage('')
    try {
      const res = await api<{ version_no: number }>(
        `/api/v1/asset-portraits/jobs/${encodeURIComponent(job.id)}/apply`,
        { method: 'POST', body: JSON.stringify({ apply, angle: job.angle }) },
      )
      setJobs(prev => prev.map(j => j.id === job.id ? { ...j, applied: apply } : j))
      setMessage(apply === 'cover'
        ? `已设为主参考图，资产升到 v${res.version_no}。`
        : `已加入参考图组（${job.angle_label}），资产升到 v${res.version_no}。`)
      onApplied()
    } catch (e) {
      setError(e instanceof Error ? e.message : '写入资产失败')
    } finally { setBusy(false) }
  }

  if (stale) {
    return <div className="asset-portrait-block">
      <div className="asset-subhead">
        <b><Wand2 size={14}/> AI 生成定妆图</b>
        <span>用资产卡里的设定直接出图，满意再写入</span>
      </div>
      <div className="analysis-message warn"><AlertTriangle size={14}/>
        <span>当前后端还没有「定妆图生成」接口。请在 80era-开始.cmd 里选 [a] 重建 80era-api.exe；重建前仍可按老办法选择图片上传。</span>
      </div>
    </div>
  }

  const plannedSelected = chosen?.kind === 'planned'
  return <div className="asset-portrait-block">
    <div className="asset-subhead">
      <b><Wand2 size={14}/> AI 生成定妆图</b>
      <span>用资产卡里的设定直接出图，满意再写入</span>
    </div>
    <p className="asset-usage-note">
      没有定妆图时，分镜与试生产只能退回文生图，脸必然漂。这里按这张卡的身份、外观、禁用提示拼提示词，
      本地走 ComfyUI 文生图工作流（不花钱），云端走已配置的 OpenAI 兼容接口（按次计费）。
      生成结果默认只预览，点「设为主参考图 / 加入参考图组」才写入资产并产生新版本。
    </p>

    {hint && <div className={`asset-route-hint ${hint.route}`}>
      {hint.route === 'cloud' ? <Cloud size={13}/> : <Cpu size={13}/>}
      <span>第 04 步的建议：走{hint.route === 'cloud' ? '云端' : '本地'}。
        {hint.reason ? ` ${hint.reason}` : ''}</span>
      <button type="button" className="subtle-button" onClick={() => { setMode(hint.route); setModelId(''); setPreview(null) }}>
        按建议切换
      </button>
    </div>}

    <div className="ap-form">
      <label>生成方式
        <select value={mode} onChange={e => { setMode(e.target.value as 'local' | 'cloud'); setModelId(''); setPreview(null) }}>
          <option value="local">本地（ComfyUI 工作流）</option>
          <option value="cloud">云端（OpenAI 兼容接口）</option>
        </select>
        <small>{mode === 'local' ? <><Cpu size={11}/> 不产生费用，出图速度取决于本机显卡</> : <><Cloud size={11}/> 每次调用都计费，勾选确认后才发起</>}</small>
      </label>

      <label>模型
        <select value={modelId} onChange={e => {
          setModelId(e.target.value)
          const next = options.find(x => x.id === e.target.value)
          if (next?.model) setCloudModel(next.model)
        }}>
          {options.length === 0 && <option value="">未配置</option>}
          {options.map(o => <option key={o.id} value={o.id} disabled={!o.available}>
            {optionText(o)}
          </option>)}
        </select>
        <small>{chosen && !chosen.available ? chosen.reason
          : chosen?.prompt_ready === false ? <><AlertTriangle size={11}/> 这份工作流里提示词没有写入点，点生成会被拒；换一个，或在 ComfyUI 里把文本节点接到采样器上再另存。</>
          : chosen?.kind === 'pipeline' ? '管线 05 声明的本地文生图；尺寸与步数由工作流参数决定'
          : mode === 'local' ? '工作流决定画风与模型版本' : '接口地址与密钥在「本地 / 云端引擎」里配置'}</small>
      </label>

      {mode === 'cloud' && <>
        <label>云端模型名
          <input value={cloudModel} onChange={e => setCloudModel(e.target.value)} placeholder="例如 gpt-image-1"
            disabled={plannedSelected}/>
          <small>{plannedSelected ? '这条还没接入，填了也不会调用。'
            : looksLikeChatModel(cloudModel) ? `${cloudModel.trim()} 是文本模型，出不了图；图像模型通常叫 gpt-image-1 / dall-e-3。`
            : chosen?.needs_model ? '这项还没有默认值，必须填供应商给你的图像模型 ID。'
            : '留空则用 Provider 里保存的默认模型。'}</small>
        </label>
        <label>出图尺寸
          <select value={size} onChange={e => setSize(e.target.value)}>
            {(models?.sizes || ['1024x1024']).map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <small>云端按它出图；本地用项目参数表里的宽高。</small>
        </label>
      </>}
    </div>

    {models?.comfy_note && mode === 'local' && <p className="ap-note"><AlertTriangle size={12}/>{models.comfy_note}</p>}
    {models?.pipeline && !models.pipeline.found && mode === 'local' && <p className="ap-note"><AlertTriangle size={12}/>{models.pipeline.note}</p>}

    <div className="ap-angles">
      <span>生成角度</span>
      {angleList.map(a => <button
        key={a.id} type="button"
        className={`ap-angle ${angles.includes(a.id) ? 'active' : ''}`}
        onClick={() => toggleAngle(a.id)}
      >{a.label}</button>)}
      <small>前三张进工作流；背面与细节请手动补图</small>
    </div>

    <label className="ap-extra">补充描述（可选）
      <textarea rows={2} value={extra} onChange={e => { setExtra(e.target.value); setPreview(null) }}
        placeholder="例如：穿白衬衫，窗边自然光，半身构图"/>
      <small>会接在资产卡描述之后；不改卡里已有的内容。</small>
    </label>

    <div className="ap-preview">
      <button type="button" className="subtle-button" onClick={() => void showPreview()} disabled={busy}>
        {previewOpen ? '刷新提示词预览' : '查看将发送的提示词'}
      </button>
      {preview && previewOpen && <div className="ap-preview-body">
        <p><b>{preview.angle === 'front' ? '正面' : preview.angle === 'three_quarter' ? '45°' : '侧面'} 正向提示词</b>{preview.prompt}</p>
        <p><b>负面词</b>{preview.negative}</p>
        <small>三个角度的正文只有最后一句不同，生成时各自计算。</small>
      </div>}
    </div>

    {mode === 'cloud' && <label className="ap-confirm">
      <input type="checkbox" checked={confirmCloud} onChange={e => setConfirmCloud(e.target.checked)}/>
      <span>我确认这次会调用云端接口 {angles.length} 次，产生调用费用</span>
    </label>}

    {models?.routing && <details className="ap-routing">
      <summary>第 05 步怎么分流：本地还是云端？</summary>
      <p>{models.routing.rule}</p>
      <p><b>本地池</b>{models.routing.local}</p>
      <p><b>云端池</b>{models.routing.cloud}</p>
    </details>}

    {locked && <div className="analysis-message warn"><AlertTriangle size={14}/>
      <span>资产已锁定：可以生成预览，但不能写入。要换定妆图请先点右上角「解锁」。</span></div>}
    {error && <div className="analysis-message warn"><AlertTriangle size={14}/><span>{error}</span></div>}
    {comfyDown && <ComfyUnreachableHint onStarted={() => setComfyDown(false)}/>}
    {message && <div className="analysis-message"><Sparkles size={14}/><span>{message}</span></div>}

    <div className="ap-actions">
      <button type="button" className="primary-button" onClick={() => void generate()} disabled={busy || !ready}>
        {busy ? <LoaderCircle size={14} className="spin"/> : <Sparkles size={14}/>}
        {busy ? progress || '生成中…' : `生成 ${angles.length || 0} 张`}
      </button>
      {!ready && !busy && plannedSelected && <small>这条还没接入；要现在用，先把「本地 / 云端引擎 → 自定义兼容接口」指向该厂商。</small>}
      {!ready && !busy && !plannedSelected && chosen && !chosen.available && <small>先让所选模型可用（{chosen.reason}）</small>}
      {!ready && !busy && chosen?.available && mode === 'cloud' && !confirmCloud && <small>勾选费用确认后才能生成</small>}
    </div>

    {jobs.length > 0 && <div className="ap-results">
      <div className="asset-subhead"><b>生成记录</b><span>最近 {jobs.length} 张 · 每张都能回填</span></div>
      <div className="ap-grid-cards">
        {jobs.map(job => <div className={`ap-card ${job.applied !== 'none' ? 'applied' : ''}`} key={job.id}>
          <div className="ap-thumb"><ZoomImage src={mediaSrc(job.url)} alt={`${job.angle_label}生成图`} title="点击放大比较细节"/></div>
          <div className="ap-card-meta">
            <b>{job.angle_label}</b>
            <small>{job.model_label || job.mode} · {job.created_at ? new Date(job.created_at).toLocaleString() : '—'}</small>
          </div>
          <div className="ap-card-actions">
            <button type="button" className="subtle-button" disabled={busy || locked || job.applied === 'cover'}
              title={locked ? '资产已锁定，先解锁' : '作为主参考图 / 封面'}
              onClick={() => void applyJob(job, 'cover')}><ImagePlus size={12}/> 设为主参考图</button>
            <button type="button" className="subtle-button" disabled={busy || locked || job.applied === 'ref'}
              title={locked ? '资产已锁定，先解锁' : '按角度加进参考图组'}
              onClick={() => void applyJob(job, 'ref')}>加入参考图组</button>
          </div>
          {job.applied !== 'none' && <em className="ap-applied">{job.applied === 'cover' ? '已作主参考图' : '已在图组中'}</em>}
        </div>)}
      </div>
    </div>}
  </div>
}
