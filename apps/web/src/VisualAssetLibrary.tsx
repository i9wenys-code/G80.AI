import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import StageStrip from './StageStrip'
import AssetCandidatePanel from './AssetCandidatePanel'
import {
  Archive, CheckCircle2, ChevronRight, CircleDashed, Copy, Image as ImageIcon, Layers3,
  Lock, LockOpen, Mic2, Mountain, Package, Plus, RefreshCw, Save, Search, ShieldCheck, Shirt,
  Sparkles, Upload, Users, X,
} from 'lucide-react'
import {
  api, apiPaths, mediaSrc, type AssetReferenceImage, type VisualAsset, type VisualAssetDetail,
  type VisualAssetList, type VisualAssetScope, type VisualAssetStatus, type VisualAssetType,
} from './api'
import { useCurrentProject } from './currentProject'
import AssetPortraitPanel from './AssetPortraitPanel'
import AssetImageRecords from './AssetImageRecords'
import ZoomImage from './ZoomImage'

const TYPES: { id: VisualAssetType; label: string; short: string; icon: typeof Users }[] = [
  { id: 'character', label: '角色库', short: '角色', icon: Users },
  { id: 'scene', label: '场景库', short: '场景', icon: Mountain },
  { id: 'prop', label: '道具库', short: '道具', icon: Package },
  { id: 'wardrobe', label: '服装造型库', short: '造型', icon: Shirt },
  { id: 'style', label: '风格参考库', short: '风格', icon: Sparkles },
  { id: 'audio', label: '音频库（音色 / 配乐）', short: '音频', icon: Mic2 },
]

const STATUS_LABEL: Record<VisualAssetStatus, string> = {
  draft: '草稿', confirmed: '已确认', locked: '已锁定', archived: '已归档',
}

/** 角度顺序与后端一致：正面 > 45° > 侧面 > 背面 > 细节，取前三张进工作流。 */
const ANGLE_OPTIONS: { id: string; label: string; hint: string }[] = [
  { id: 'front', label: '正面', hint: '身份锚点，最稳定，必须有' },
  { id: 'three_quarter', label: '45°', hint: '带体积，补五官与发型' },
  { id: 'side', label: '侧面', hint: '补轮廓与鼻梁' },
  { id: 'back', label: '背面', hint: '补发型与服装背面' },
  { id: 'detail', label: '细节', hint: '痣、疤、配饰等局部' },
]
const MAX_REFERENCE_IMAGES = 3

/**
 * 一致性策略（D1）：一张定妆图管得住「脸像不像」，管不住「这一版别画成另一个人」。
 * lock 把外观描述压进正向提示词，auto 只靠参考图，off 连禁用词都不生效。
 */
type Consistency = 'lock' | 'auto' | 'off'
const CONSISTENCY_OPTIONS: { id: Consistency; label: string; hint: string }[] = [
  { id: 'lock', label: '强制一致', hint: '外观描述写进正向提示词，每镜最多锁两个资产（角色优先）' },
  { id: 'auto', label: '跟随参考图', hint: '只靠定妆图约束，不改提示词；没设置的资产按这个处理' },
  { id: 'off', label: '不干预', hint: '这张卡只做存档，正向和禁用提示都不参与生成' },
]

function consistencyOf(attributes?: Record<string, unknown>): Consistency {
  const value = attributes?.consistency
  if (value === true) return 'lock'
  if (value === false) return 'off'
  const text = String(value ?? '').trim().toLowerCase()
  if (['lock', 'strict', '强一致', '强制', '锁定'].includes(text)) return 'lock'
  if (['off', 'none', '关闭', '不干预', '不锁定'].includes(text)) return 'off'
  return 'auto'
}

/** 禁用词在界面里用顿号连成一行，写库时拆成数组，和后端的归一规则一致。 */
function avoidOf(attributes?: Record<string, unknown>): string {
  const raw = attributes?.avoid
  if (Array.isArray(raw)) return raw.map(x => String(x ?? '').trim()).filter(Boolean).join('、')
  return typeof raw === 'string' ? raw : ''
}

function splitAvoid(text: string): string[] {
  return [...new Set(text.split(/[、，,；;\n]/).map(s => s.trim()).filter(Boolean))]
}

/** 从 attributes.ref_images 读图组；脏数据丢掉，不让一张坏记录拖垮整个页面。 */
function refImagesOf(attributes?: Record<string, unknown>): AssetReferenceImage[] {
  const raw = attributes?.ref_images
  if (!Array.isArray(raw)) return []
  return raw.flatMap(entry => {
    const item = typeof entry === 'string' ? { url: entry } : entry
    if (!item || typeof item !== 'object') return []
    const url = String((item as { url?: unknown }).url ?? '').trim()
    if (!url) return []
    const angle = String((item as { angle?: unknown }).angle ?? 'front')
    const label = ANGLE_OPTIONS.find(a => a.id === angle)?.label ?? '正面'
    return [{ url, angle, angle_label: label, note: String((item as { note?: unknown }).note ?? '') }]
  })
}

type FieldDef = { key: string; label: string; placeholder: string; wide?: boolean; rows?: number }

/** 各类型专属字段：统一存在 attributes JSON 里，不额外建表。 */
const FIELDS: Record<VisualAssetType, FieldDef[]> = {
  character: [
    { key: 'identity', label: '身份 / 剧情定位', placeholder: '例如：女主，图书编辑，第 3 集登场' },
    { key: 'age', label: '年龄呈现', placeholder: '例如：28 岁 / 高中时期 17 岁' },
    { key: 'personality', label: '性格', placeholder: '例如：克制、记仇、外冷内热' },
    { key: 'appearance', label: '不可变视觉特征', placeholder: '脸型、身高、体态、痣/疤等必须保持一致的特征', wide: true, rows: 2 },
    { key: 'age_versions', label: '年龄版本', placeholder: '例如：高中版 / 成年版（不同版本用不同资产或版本记录）', wide: true },
    { key: 'notes', label: '连续性备注', placeholder: '不可变化的细节、镜头一致性要求', wide: true, rows: 2 },
  ],
  scene: [
    { key: 'interior', label: '内外景', placeholder: '内景 / 外景 / 内外结合' },
    { key: 'location', label: '地点', placeholder: '例如：市一中高三（2）班教室' },
    { key: 'space', label: '空间结构', placeholder: '门窗、家具、出入口等固定空间锚点', wide: true, rows: 2 },
    { key: 'lighting', label: '光线与色温', placeholder: '例如：下午斜阳，暖黄，主光来自左侧窗户' },
    { key: 'time_versions', label: '昼夜 / 天气版本', placeholder: '例如：DAY_V1 / SUNSET_V1 / NIGHT_V1', wide: true },
    { key: 'cameras', label: '可用机位', placeholder: '全景、反打、细节机位与朝向', wide: true, rows: 2 },
  ],
  prop: [
    { key: 'category', label: '道具分类', placeholder: '信物 / 武器 / 生活道具 / 关键线索' },
    { key: 'material', label: '材质', placeholder: '例如：牛皮纸、金属、木质' },
    { key: 'color', label: '颜色', placeholder: '主色与辅助色' },
    { key: 'size', label: '尺寸', placeholder: '例如：A5 大小，可单手握住' },
    { key: 'marks', label: '文字 / 图案 / 编号', placeholder: '需要保持一致的文字与标记（含错字风险提示）', wide: true, rows: 2 },
    { key: 'states', label: '状态版本', placeholder: '例如：SEALED_ENVELOPE / OPENED_LETTER / AGED_10Y', wide: true },
    { key: 'owner', label: '归属角色 / 场景', placeholder: '例如：温以宁的旧铁盒' },
  ],
  wardrobe: [
    { key: 'owner', label: '所属角色', placeholder: '例如：温以宁（成年版）' },
    { key: 'code', label: '造型编号', placeholder: '例如：WARDROBE_001' },
    { key: 'usage', label: '适用场次', placeholder: '例如：公司日常 / 重要会议 / 居家' },
    { key: 'pieces', label: '单品组合', placeholder: '上衣、下装、鞋、配饰、发型、妆容', wide: true, rows: 2 },
    { key: 'notes', label: '连续性备注', placeholder: '哪些单品不能换、哪些可随剧情变化', wide: true, rows: 2 },
  ],
  style: [
    { key: 'palette', label: '色彩规范', placeholder: '主色、辅色、饱和度范围' },
    { key: 'lighting', label: '光线规范', placeholder: '硬光/柔光、方向、对比度' },
    { key: 'camera', label: '摄影风格', placeholder: '焦段、景深、颗粒、镜头语言' },
    { key: 'reference', label: '参考来源', placeholder: '参考片、画册、风格关键词', wide: true, rows: 2 },
  ],
  // 音频没有定妆图：字段全部是文字设定，出片时按设定去挑音色 / 找配乐，不靠图像参考。
  audio: [
    { key: 'voice_owner', label: '归属角色 / 用途', placeholder: '例如：温以宁（成年版）／ 全剧主题配乐' },
    { key: 'voice_timbre', label: '音色特征', placeholder: '例如：偏低女中音，语速偏快，收尾轻' },
    { key: 'tempo', label: '语速 / 节奏', placeholder: '例如：每秒 4–5 字；配乐 72 BPM' },
    { key: 'emotion', label: '情绪范围', placeholder: '例如：克制 → 崩溃；配乐 温柔 → 压抑' },
    { key: 'usage', label: '使用场景', placeholder: '例如：第1集重逢、第3集争吵前' },
    { key: 'reference', label: '参考音色 / 曲目', placeholder: '听起来像谁、哪首曲子；只作说明，不内置音频文件', wide: true, rows: 2 },
    { key: 'notes', label: '配音 / 版权备注', placeholder: '是否音色复刻、版权与授权要求', wide: true, rows: 2 },
  ],
}

const blankAttrs = (type: VisualAssetType): Record<string, string> =>
  Object.fromEntries(FIELDS[type].map(f => [f.key, '']))

export default function VisualAssetLibrary() {
  const [currentProject] = useCurrentProject()
  const location = useLocation()
  const initial = new URLSearchParams(location.search)
  const initialType = initial.get('type') as VisualAssetType | null
  const [scope, setScope] = useState<VisualAssetScope>(initial.get('scope') === 'global' ? 'global' : currentProject ? 'project' : 'global')
  const [type, setType] = useState<VisualAssetType>(initialType && TYPES.some(t => t.id === initialType) ? initialType : 'character')
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | VisualAssetStatus>('all')
  const [items, setItems] = useState<VisualAsset[]>([])
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [selectedId, setSelectedId] = useState('')
  const [detail, setDetail] = useState<VisualAssetDetail | null>(null)
  // ?asset=<id> 深链的目标：列表按类型/范围过滤，目标不一定在里面，
  // 所以先记住它，等详情读回来再按它自己的类型和范围切过去。
  const pinnedAsset = useRef(initial.get('asset') || '')
  const [draft, setDraft] = useState<{ name: string; code: string; summary: string; attrs: Record<string, string>; cover: string; refImages: AssetReferenceImage[]; consistency: Consistency; avoid: string }>({ name: '', code: '', summary: '', attrs: {}, cover: '', refImages: [], consistency: 'auto', avoid: '' })
  const [tick, setTick] = useState(0)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [newScope, setNewScope] = useState<VisualAssetScope>('project')
  const fileRef = useRef<HTMLInputElement>(null)

  const projectId = currentProject?.id ?? ''
  const activeType = TYPES.find(t => t.id === type)!

  const load = useCallback(async () => {
    if (scope === 'project' && !projectId) { setItems([]); setCounts({}); return }
    setBusy(true); setError('')
    try {
      const params = new URLSearchParams({ scope, asset_type: type, limit: '300' })
      if (scope === 'project' && projectId) params.set('project_id', projectId)
      if (statusFilter !== 'all') params.set('status', statusFilter)
      if (query.trim()) params.set('q', query.trim())
      const data = await api<VisualAssetList>(`${apiPaths.visualAssets}?${params.toString()}`)
      setItems(data.items || [])
      setCounts(data.counts || {})
      setSelectedId(prev => (prev && (data.items.some(i => i.id === prev) || prev === pinnedAsset.current)
        ? prev : data.items[0]?.id ?? ''))
    } catch (e) {
      setError(e instanceof Error ? e.message : '资产列表读取失败')
      setItems([])
    } finally { setBusy(false) }
  }, [scope, type, projectId, statusFilter, query, tick])

  useEffect(() => { void load() }, [load])

  // 深链落地：只跑一次。读到资产后按它自己的类型/范围切过去，再选中它。
  useEffect(() => {
    const id = pinnedAsset.current
    if (!id) return
    api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(id)}`)
      .then(d => {
        const wanted = d.asset.asset_type as VisualAssetType
        if (TYPES.some(t => t.id === wanted)) setType(wanted)
        setScope(d.asset.scope === 'global' ? 'global' : 'project')
        setSelectedId(id)
      })
      .catch(() => {
        // 目标不存在/已归档：不拦路，照常看列表，只把原因说清楚。
        pinnedAsset.current = ''
        setMessage('深链指向的资产不存在或已归档，已回到资产列表。')
      })
  }, [])

  // 首页快捷入口用 ?type=scene 深链进来时，已经在资产页的情况下也要跟着切标签。
  useEffect(() => {
    const wanted = new URLSearchParams(location.search).get('type') as VisualAssetType | null
    if (wanted && TYPES.some(t => t.id === wanted) && wanted !== type) {
      setType(wanted); setSelectedId(''); setDetail(null)
    }
  }, [location.search, type])

  useEffect(() => {
    if (!selectedId) { setDetail(null); return }
    let alive = true
    api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(selectedId)}`)
      .then(d => {
        if (!alive) return
        setDetail(d)
        setDraft({
          name: d.asset.name, code: d.asset.code, summary: d.asset.summary,
          attrs: { ...blankAttrs(d.asset.asset_type), ...toStringMap(d.asset.attributes) },
          cover: d.asset.cover_url,
          refImages: refImagesOf(d.asset.attributes),
          consistency: consistencyOf(d.asset.attributes),
          avoid: avoidOf(d.asset.attributes),
        })
      })
      .catch(e => { if (alive) setError(e instanceof Error ? e.message : '资产详情读取失败') })
    return () => { alive = false }
  }, [selectedId])

  const filterChanged = useMemo(() => {
    if (!detail) return false
    const base = { ...blankAttrs(detail.asset.asset_type), ...toStringMap(detail.asset.attributes) }
    const baseRefs = refImagesOf(detail.asset.attributes)
    return detail.asset.name !== draft.name || detail.asset.code !== draft.code
      || detail.asset.summary !== draft.summary || detail.asset.cover_url !== draft.cover
      || baseRefs.length !== draft.refImages.length
      || baseRefs.some((r, i) => r.url !== draft.refImages[i]?.url || r.angle !== draft.refImages[i]?.angle)
      || FIELDS[detail.asset.asset_type].some(f => (base[f.key] || '') !== (draft.attrs[f.key] || ''))
      || consistencyOf(detail.asset.attributes) !== draft.consistency
      || splitAvoid(avoidOf(detail.asset.attributes)).join('|') !== splitAvoid(draft.avoid).join('|')
  }, [detail, draft])

  async function create() {
    const name = newName.trim()
    if (!name) return
    if (newScope === 'project' && !projectId) { setError('请先在顶栏选择当前项目，或改为创建全局资产。'); return }
    setBusy(true); setError('')
    try {
      const created = await api<{ asset: VisualAsset }>(apiPaths.visualAssets, {
        method: 'POST',
        body: JSON.stringify({
          name, asset_type: type, scope: newScope,
          project_id: newScope === 'project' ? projectId : null,
          attributes: blankAttrs(type),
        }),
      })
      setCreating(false); setNewName('')
      setScope(newScope)
      setSelectedId(created.asset.id)
      setMessage(`已创建${TYPES.find(t => t.id === type)?.short}资产「${name}」，初始版本 v1。`)
      setTick(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : '创建资产失败') }
    finally { setBusy(false) }
  }

  async function save() {
    if (!detail) return
    setBusy(true); setError(''); setMessage('')
    try {
      const attrs: Record<string, unknown> = {}
      for (const f of FIELDS[detail.asset.asset_type]) attrs[f.key] = draft.attrs[f.key] || ''
      // 参考图组按角度存进 attributes：后端会再归一一次角度并按「正面 > 45° > 侧面」排序。
      attrs.ref_images = draft.refImages.map(r => ({ url: r.url, angle: r.angle, note: r.note || '' }))
      attrs.consistency = draft.consistency
      attrs.avoid = splitAvoid(draft.avoid)
      // PATCH 会整份替换 attributes：第 04 步存的分流建议不在表单字段里，
      // 不显式带过去，改一次设定就把它抹掉了。
      const routeHint = detail.asset.attributes?.route_hint
      if (routeHint) attrs.route_hint = routeHint
      const res = await api<{ version_no: number; content_changed: boolean }>(
        `${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`,
        {
          method: 'PATCH',
          body: JSON.stringify({
            name: draft.name.trim() || detail.asset.name,
            code: draft.code, summary: draft.summary,
            attributes: attrs, cover_url: draft.cover,
            version_note: '编辑资产档案',
          }),
        },
      )
      setMessage(res.content_changed ? `已保存，生成版本 v${res.version_no}（旧版本仍可回溯）。` : '内容没有变化，未产生新版本。')
      const fresh = await api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`)
      setDetail(fresh)
      setTick(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : '保存失败') }
    finally { setBusy(false) }
  }

  async function setStatus(status: VisualAssetStatus) {
    if (!detail) return
    setBusy(true); setError('')
    try {
      await api(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`, {
        method: 'PATCH', body: JSON.stringify({ status }),
      })
      const fresh = await api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`)
      setDetail(fresh)
      setMessage(status === 'locked' ? '已锁定：后续内容修改会被拒绝，避免定妆图被静默覆盖。' : `状态已更新为「${STATUS_LABEL[status]}」。`)
      setTick(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : '状态更新失败') }
    finally { setBusy(false) }
  }

  async function uploadCover(file?: File) {
    if (!file || !detail) return
    if (!file.type.startsWith('image/')) { setError('封面只支持图片文件。'); return }
    setBusy(true); setError('')
    try {
      const fd = new FormData()
      fd.append('file', file)
      fd.append('purpose', 'visual_asset')
      const media = await api<{ url: string }>('/api/v1/media/upload', { method: 'POST', body: fd })
      setDraft(prev => ({ ...prev, cover: media.url }))
      setMessage('图片已上传到本机媒体库，点击“保存”后才会写入新版本。')
    } catch (e) { setError(e instanceof Error ? e.message : '封面上传失败') }
    finally { setBusy(false) }
  }

  /** 上传一张参考图并挂到指定角度；按后端同一顺序插好，界面所见即工作流所取。 */
  async function uploadReference(file: File | undefined, angle: string) {
    if (!file || !detail) return
    if (!file.type.startsWith('image/')) { setError('参考图只支持图片文件。'); return }
    setBusy(true); setError('')
    try {
      const fd = new FormData()
      fd.append('file', file)
      fd.append('purpose', 'visual_asset')
      const media = await api<{ url: string }>('/api/v1/media/upload', { method: 'POST', body: fd })
      const label = ANGLE_OPTIONS.find(a => a.id === angle)?.label ?? '正面'
      setDraft(prev => {
        if (prev.refImages.some(r => r.url === media.url)) return prev
        const next = [...prev.refImages, { url: media.url, angle, angle_label: label, note: '' }]
        next.sort((a, b) => ANGLE_OPTIONS.findIndex(o => o.id === a.angle) - ANGLE_OPTIONS.findIndex(o => o.id === b.angle))
        return { ...prev, refImages: next }
      })
      setMessage(`已上传「${label}」参考图，点击「保存」后才会写入新版本。`)
    } catch (e) { setError(e instanceof Error ? e.message : '参考图上传失败') }
    finally { setBusy(false) }
  }

  async function promote() {
    if (!detail) return
    setBusy(true); setError('')
    try {
      const res = await api<{ asset: VisualAsset }>(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}/promote`, {
        method: 'POST', body: JSON.stringify({ note: '从项目资产保存到全局库' }),
      })
      setMessage(`已另存为全局资产「${res.asset.name}」，可在其他项目直接引用。`)
      setScope('global'); setType(res.asset.asset_type); setSelectedId(res.asset.id)
      setTick(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : '保存到全局库失败') }
    finally { setBusy(false) }
  }

  async function refToProject() {
    if (!detail || !projectId) { setError('请先在顶栏选择当前项目。'); return }
    setBusy(true); setError('')
    try {
      await api(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}/refs`, {
        method: 'POST', body: JSON.stringify({ project_id: projectId }),
      })
      setMessage(`已引用到项目「${currentProject?.name}」。`)
      const fresh = await api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`)
      setDetail(fresh)
    } catch (e) { setError(e instanceof Error ? e.message : '引用失败') }
    finally { setBusy(false) }
  }

  async function archive() {
    if (!detail) return
    if (!window.confirm(`归档资产「${detail.asset.name}」？\n\n归档后不再出现在列表中，已绑定镜头的版本记录会保留。`)) return
    setBusy(true); setError('')
    try {
      await api(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`, { method: 'DELETE' })
      setMessage('资产已归档。若需彻底删除，需先解除所有镜头绑定。')
      setSelectedId(''); setDetail(null)
      setTick(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : '归档失败') }
    finally { setBusy(false) }
  }

  /**
   * 生成图写入资产后只刷新封面与图组，保留其它未保存的编辑：
   * 整份 draft 重置会把用户刚改的设定字段一起丢掉。
   */
  async function refreshAfterPortrait() {
    if (!detail) return
    try {
      const fresh = await api<VisualAssetDetail>(`${apiPaths.visualAssets}/${encodeURIComponent(detail.asset.id)}`)
      setDetail(fresh)
      setDraft(prev => ({ ...prev, cover: fresh.asset.cover_url, refImages: refImagesOf(fresh.asset.attributes) }))
      setTick(v => v + 1)
    } catch { /* 刷新失败不影响已经写入的结果，下次进页面会读到 */ }
  }

  function switchScope(next: VisualAssetScope) {
    setScope(next); setSelectedId(''); setDetail(null); setMessage('')
  }

  // 第 04 步建卡时把「建议走本地 / 云端」存进 attributes.route_hint，
  // 这里原样取出来交给配图面板做提示——只是参考，不改生成时选哪边。
  const routeHint = (() => {
    const raw = detail?.asset.attributes?.route_hint
    if (!raw || typeof raw !== 'object') return null
    const hint = raw as { route?: string; reason?: string }
    if (hint.route !== 'local' && hint.route !== 'cloud') return null
    const route: 'local' | 'cloud' = hint.route
    return { route, reason: hint.reason || '' }
  })()

  return <div className="page asset-library-page">
    <StageStrip stage="assets" hint="角色至少放一张正面定妆图；多角度参考图按正面 > 45° > 侧面取前三张参与生成。"/>
    <div className="page-title">
      <div>
        <div className="eyebrow">VISUAL ASSET LIBRARY</div>
        <h1>视觉资产库</h1>
        <p>角色、场景、道具、服装、风格与音色/配乐统一沉淀为可复用资产；项目可引用全局资产，内容修改只追加版本，不覆盖历史。
          音频资产只存文字设定，没有定妆图。</p>
      </div>
      <button className="primary-button" onClick={() => { setCreating(true); setNewScope(scope) }}><Plus size={15}/> 新建资产</button>
    </div>

    {scope === 'project' && <AssetCandidatePanel onCreated={() => setTick(v => v + 1)}/>}

    <div className="asset-scope-row">
      <button className={scope === 'project' ? 'active' : ''} onClick={() => switchScope('project')}>
        <Layers3 size={15}/> 当前项目
        <em>{currentProject ? currentProject.name : '未选择项目'}</em>
        <span>{counts.project ?? 0}</span>
      </button>
      <button className={scope === 'global' ? 'active' : ''} onClick={() => switchScope('global')}>
        <ShieldCheck size={15}/> 全局资产库
        <em>可跨项目复用</em>
        <span>{counts.global ?? 0}</span>
      </button>
      <span className="muted-label push-right">当前范围 {counts.in_scope ?? 0} 项 · 全部 {counts.total ?? 0} 项 · 已归档 {counts.archived ?? 0} 项</span>
    </div>

    <div className="asset-type-tabs">
      {TYPES.map(t => <button key={t.id} className={type === t.id ? 'active' : ''} onClick={() => { setType(t.id); setSelectedId('') }}>
        <t.icon size={15}/>{t.label}<em>{counts[t.id] ?? 0}</em>
      </button>)}
    </div>

    <div className="toolbar-row">
      <div className="search-box"><Search size={16}/><input value={query} onChange={e => setQuery(e.target.value)} placeholder={`搜索${activeType.short}名称、编号或描述`}/></div>
      <div className="filter-chip-group">
        {([['all', '全部'], ['draft', '草稿'], ['confirmed', '已确认'], ['locked', '已锁定'], ['archived', '已归档']] as const).map(([v, label]) =>
          <button key={v} className={`filter-chip ${statusFilter === v ? 'active' : ''}`} onClick={() => setStatusFilter(v)}>{label}</button>)}
      </div>
      <button className="outline-button push-right" onClick={() => void load()} disabled={busy}><RefreshCw size={14}/> {busy ? '读取中' : '刷新'}</button>
    </div>

    {(error || message) && <div className={`analysis-message ${error ? 'warn' : ''}`} onClick={() => { setError(''); setMessage('') }}>
      {error || message}
    </div>}

    {scope === 'project' && !projectId
      ? <div className="empty-state"><Layers3 size={30}/><b>还没有选择当前项目</b><span>请在顶栏选择项目后查看该项目的专属资产；也可以先切换到全局资产库。</span></div>
      : <div className="asset-library-body">
        <div className="asset-card-grid">
          {items.length === 0 && !busy && <div className="empty-state compact"><ImageIcon size={28}/><b>这个分类还没有资产</b><span>先新建资产、把设定填进卡片；定妆图可以上传，也可以让系统按设定直接生成。</span></div>}
          {items.map(item => <button key={item.id} className={`asset-card ${selectedId === item.id ? 'selected' : ''}`} onClick={() => setSelectedId(item.id)}>
            <div className="asset-card-cover">
              {item.cover_url ? <img src={mediaSrc(item.cover_url)} alt={item.name}/> : <ImageIcon size={26}/>}
              <span className={`asset-scope-badge ${item.scope}`}>{item.is_global ? '全局' : '项目'}</span>
              <span className={`asset-status-badge ${item.status}`}>{STATUS_LABEL[item.status]}</span>
            </div>
            <div className="asset-card-meta">
              <b>{item.name}</b>
              <span>{item.code || item.summary || '尚未填写档案'}</span>
              <small>v{item.version_no} · {item.updated_at ? new Date(item.updated_at).toLocaleDateString() : '—'}</small>
            </div>
          </button>)}
        </div>

        <section className="asset-detail panel">
          {!detail ? <div className="empty-state compact"><ChevronRight size={26}/><b>选择左侧资产查看档案</b><span>档案、版本记录与使用情况都会在这里集中管理。</span></div> : <>
            <div className="asset-detail-head">
              <div>
                <span className="eyebrow">{activeType.label.toUpperCase()} · v{detail.asset.version_no}</span>
                <h2>{detail.asset.name}</h2>
                <div className="asset-detail-badges">
                  <span className={`asset-scope-badge ${detail.asset.scope}`}>{detail.asset.is_global ? '全局资产' : '项目资产'}</span>
                  <span className={`asset-status-badge ${detail.asset.status}`}>{STATUS_LABEL[detail.asset.status]}</span>
                  {detail.asset.project_id && <span className="asset-id-chip">项目 {detail.asset.project_id.slice(0, 8)}</span>}
                </div>
              </div>
              <div className="asset-detail-actions">
                {detail.asset.status === 'locked'
                  ? <button className="outline-button" onClick={() => void setStatus('confirmed')} disabled={busy}><LockOpen size={14}/> 解锁</button>
                  : <button className="outline-button" onClick={() => void setStatus('locked')} disabled={busy}><Lock size={14}/> 锁定</button>}
                <button className="outline-button danger" onClick={() => void archive()} disabled={busy}><Archive size={14}/> 归档</button>
              </div>
            </div>

            {detail.asset.asset_type === 'audio' ? <div className="asset-audio-note">
              <Mic2 size={15}/>
              <span>音频资产没有定妆图：音色与配乐只按下面的文字设定去选，不进镜头参考图注入，也不参与画面一致性判定。</span>
            </div> : <>
              <div className="asset-cover-row">
                <div className="asset-cover-preview">
                  {draft.cover ? <ZoomImage src={mediaSrc(draft.cover)} alt={draft.name} title="点击放大看细节"/> : <ImageIcon size={30}/>}
                </div>
                <div>
                  <b>主参考图 / 定妆图</b>
                  <span>上传后需点击「保存」才会生成新版本；旧版本封面仍保留在历史记录里。参考图组里没有标「正面」时，这张会自动当正面排在第一位。</span>
                  <div className="asset-cover-buttons">
                    <button className="outline-button" onClick={() => fileRef.current?.click()} disabled={busy || detail.asset.status === 'locked'} title={detail.asset.status === 'locked' ? '已锁定资产不能换图，请先解锁' : ''}><Upload size={13}/> 选择图片</button>
                    {draft.cover && detail.asset.status !== 'locked' && <button className="subtle-button" onClick={() => setDraft(prev => ({ ...prev, cover: '' }))}>移除</button>}
                  </div>
                  <input ref={fileRef} hidden type="file" accept="image/*" onChange={e => void uploadCover(e.target.files?.[0])}/>
                </div>
              </div>

              <AssetPortraitPanel
                assetId={detail.asset.id}
                locked={detail.asset.status === 'locked'}
                hint={routeHint}
                onApplied={() => void refreshAfterPortrait()}
              />

              {/* 档案表是这轮才加的：老后端没有 /asset-images，组件自己识别 404 并提示要重打后端。 */}
              <AssetImageRecords assetId={detail.asset.id} assetLocked={detail.asset.status === 'locked'}/>
            </>}

            {detail.asset.asset_type !== 'audio' && <div className="asset-ref-block">
              <div className="asset-subhead">
                <b>多角度参考图组</b>
                <span>生成时按「正面 &gt; 45° &gt; 侧面」取前 {MAX_REFERENCE_IMAGES} 张</span>
              </div>
              <p className="asset-usage-note">
                一张定妆图要同时撑住身份、服装、光线三个锚点，脸很容易漂。按角度补图后，
                绑定解析会自动按顺序把它们喂给图生图工作流；没有标正面的资产才拿「主参考图」兜底。
              </p>
              <div className="asset-ref-grid">
                {draft.refImages.length === 0 && <div className="asset-ref-empty">
                  <ImageIcon size={22}/>
                  <span>还没有角度图。可在上方按设定生成，或至少补一张「正面」，其余角度按需要添加。</span>
                </div>}
                {draft.refImages.map((ref, i) => <div className="asset-ref-card" key={`${ref.url}-${i}`}>
                  <div className="asset-ref-thumb"><img src={mediaSrc(ref.url)} alt={ref.angle_label}/></div>
                  <div className="asset-ref-meta">
                    <select
                      value={ref.angle}
                      disabled={detail.asset.status === 'locked'}
                      onChange={e => {
                        const angle = e.target.value
                        const label = ANGLE_OPTIONS.find(a => a.id === angle)?.label ?? '正面'
                        setDraft(prev => {
                          const next = prev.refImages.map((r, idx) => idx === i ? { ...r, angle, angle_label: label } : r)
                          next.sort((a, b) => ANGLE_OPTIONS.findIndex(o => o.id === a.angle) - ANGLE_OPTIONS.findIndex(o => o.id === b.angle))
                          return { ...prev, refImages: next }
                        })
                      }}
                    >
                      {ANGLE_OPTIONS.map(a => <option key={a.id} value={a.id}>{a.label}</option>)}
                    </select>
                    <small>{i < MAX_REFERENCE_IMAGES ? `第 ${i + 1} 张进工作流` : '超出前三张，仅存档'}</small>
                  </div>
                  {detail.asset.status !== 'locked' && <button
                    className="icon-button" title="移除这张参考图"
                    onClick={() => setDraft(prev => ({ ...prev, refImages: prev.refImages.filter((_, idx) => idx !== i) }))}
                  ><X size={14}/></button>}
                </div>)}
              </div>
              <div className="asset-cover-buttons">
                {ANGLE_OPTIONS.slice(0, MAX_REFERENCE_IMAGES).map(a => <label key={a.id} className="outline-button" title={a.hint}>
                  <Upload size={13}/> 加{a.label}图
                  <input
                    hidden type="file" accept="image/*" disabled={busy || detail.asset.status === 'locked'}
                    onChange={e => { void uploadReference(e.target.files?.[0], a.id); e.currentTarget.value = '' }}
                  />
                </label>)}
                <details className="asset-ref-more">
                  <summary>更多角度</summary>
                  {ANGLE_OPTIONS.slice(MAX_REFERENCE_IMAGES).map(a => <label key={a.id} className="subtle-button" title={a.hint}>
                    {a.label}
                    <input
                      hidden type="file" accept="image/*" disabled={busy || detail.asset.status === 'locked'}
                      onChange={e => { void uploadReference(e.target.files?.[0], a.id); e.currentTarget.value = '' }}
                    />
                  </label>)}
                </details>
              </div>
            </div>}

            <div className="asset-form-grid">
              <label>资产名称<input value={draft.name} onChange={e => setDraft(p => ({ ...p, name: e.target.value }))}/></label>
              <label>资产编号<input value={draft.code} onChange={e => setDraft(p => ({ ...p, code: e.target.value }))} placeholder="例如：CHAR_001 / S01_CLASSROOM"/></label>
              <label className="asset-wide">一句话描述<textarea rows={2} value={draft.summary} onChange={e => setDraft(p => ({ ...p, summary: e.target.value }))} placeholder="这个资产在剧中承担什么作用"/></label>
              {FIELDS[detail.asset.asset_type].map(f => <label key={f.key} className={f.wide ? 'asset-wide' : ''}>
                {f.label}
                {f.rows
                  ? <textarea rows={f.rows} value={draft.attrs[f.key] || ''} onChange={e => setDraft(p => ({ ...p, attrs: { ...p.attrs, [f.key]: e.target.value } }))} placeholder={f.placeholder}/>
                  : <input value={draft.attrs[f.key] || ''} onChange={e => setDraft(p => ({ ...p, attrs: { ...p.attrs, [f.key]: e.target.value } }))} placeholder={f.placeholder}/>}
              </label>)}
            </div>

            <div className="asset-policy-block">
              <div className="asset-subhead">
                <b>生成一致性策略</b>
                <span>决定这张卡在出片时怎么用，不只是存档</span>
              </div>
              <p className="asset-usage-note">
                参考图管「像不像」，策略管「别画成另一个人」。选「强制一致」时，下方禁用提示会连同外观描述一起进入该镜头的提示词与负面词；
                已绑定的镜头按绑定时那一版策略执行，改卡不影响旧镜头。
              </p>
              <div className="asset-policy-grid">
                <label>一致性
                  <select
                    value={draft.consistency}
                    disabled={detail.asset.status === 'locked'}
                    onChange={e => setDraft(p => ({ ...p, consistency: e.target.value as Consistency }))}
                  >
                    {CONSISTENCY_OPTIONS.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}
                  </select>
                  <small>{CONSISTENCY_OPTIONS.find(o => o.id === draft.consistency)?.hint}</small>
                </label>
                <label className="asset-wide">禁用提示
                  <textarea
                    rows={2}
                    value={draft.avoid}
                    placeholder="例如：不戴眼镜、不要换发型、不要浓妆（顿号或逗号分隔）"
                    onChange={e => setDraft(p => ({ ...p, avoid: e.target.value }))}
                  />
                  <small>{draft.avoid.trim() ? `将作为 ${splitAvoid(draft.avoid).length} 条负面词注入每个绑定镜头。` : '留空表示不额外禁用任何元素。'}</small>
                </label>
              </div>
            </div>

            <div className="asset-save-row">
              <button className="primary-button" onClick={() => void save()} disabled={busy || !filterChanged || detail.asset.status === 'locked'}><Save size={14}/> {detail.asset.status === 'locked' ? '已锁定，先解锁才能保存' : filterChanged ? '保存并生成新版本' : '暂无修改'}</button>
              {detail.asset.status === 'locked' && <span className="asset-lock-hint"><Lock size={13}/> 已锁定：内容修改会被拒绝，避免定妆图被静默覆盖。要换图请先点右上角「解锁」。</span>}
              {detail.asset.scope === 'project' && <button className="outline-button" onClick={() => void promote()} disabled={busy}><Copy size={14}/> 保存到全局库</button>}
              {detail.asset.is_global && <button className="outline-button" onClick={() => void refToProject()} disabled={busy || !projectId}><Plus size={14}/> 引用到当前项目</button>}
            </div>

            <div className="asset-detail-columns">
              <div className="asset-subpanel">
                <div className="asset-subhead"><b>版本记录</b><span>{detail.versions.length} 个版本 · 不可覆盖</span></div>
                <ul className="asset-version-list">
                  {detail.versions.map(v => <li key={v.id}>
                    <span className="asset-version-no">v{v.version_no}</span>
                    <div><b>{v.note || '版本记录'}</b><small>{v.created_at ? new Date(v.created_at).toLocaleString() : '—'}</small></div>
                    {v.version_no === detail.asset.version_no && <em>当前</em>}
                  </li>)}
                </ul>
              </div>
              <div className="asset-subpanel">
                <div className="asset-subhead"><b>使用情况</b><span>被哪些项目与镜头引用</span></div>
                {detail.usage.projects.length === 0 && detail.usage.binding_count === 0
                  ? <div className="asset-usage-empty"><CircleDashed size={16}/> 尚未被任何项目或镜头使用。</div>
                  : <>
                    {detail.usage.projects.map(p => <div className="asset-usage-row" key={p.project_id}><Layers3 size={14}/><b>{p.project_name}</b><span>项目引用</span></div>)}
                    {detail.usage.bindings.map(b => <div className="asset-usage-row" key={b.id}><ClapperIcon/><b>{b.shot_code || b.episode || '未命名镜头'}</b><span>绑定 v{b.asset_version_no}{b.role ? ` · ${b.role}` : ''}</span></div>)}
                  </>}
                <p className="asset-usage-note">镜头绑定记录会保存当时的资产版本快照；后续升级资产不会改变历史镜头。</p>
              </div>
            </div>
          </>}
        </section>
      </div>}

    {creating && <div className="modal-backdrop"><div className="modal">
      <div className="modal-head"><div><h3>新建{activeType.short}资产</h3><p>{type === 'audio' ? '先建立档案，音色 / 配乐的文字设定保存后再补充。' : '先建立档案，定妆图与参考图保存后再补充。'}</p></div><button className="icon-button" onClick={() => setCreating(false)}><X size={18}/></button></div>
      <label>资产名称<input className="form-input" value={newName} onChange={e => setNewName(e.target.value)} placeholder={type === 'character' ? '例如：温以宁' : type === 'scene' ? '例如：高三（2）班教室' : type === 'audio' ? '例如：温以宁·音色 / 重逢主题' : '例如：旧铁盒'} autoFocus/></label>
      <label>资产范围<select className="form-input" value={newScope} onChange={e => setNewScope(e.target.value as VisualAssetScope)}>
        <option value="project" disabled={!projectId}>当前项目{currentProject ? `：${currentProject.name}` : '（未选择）'}</option>
        <option value="global">全局资产库（可跨项目复用）</option>
      </select></label>
      <p className="merge-note">项目资产只属于当前项目；需要跨剧集复用时，可在详情里「保存到全局库」。</p>
      <div className="modal-actions"><button className="secondary-button" onClick={() => setCreating(false)}>取消</button><button className="primary-button" onClick={() => void create()} disabled={!newName.trim() || busy}>创建资产</button></div>
    </div></div>}
  </div>
}

function ClapperIcon() {
  return <span className="asset-usage-clapper"><CheckCircle2 size={13}/></span>
}

function toStringMap(value: Record<string, unknown> | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  if (!value) return out
  for (const [k, v] of Object.entries(value)) out[k] = typeof v === 'string' ? v : v == null ? '' : String(v)
  return out
}
