import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle, Camera, CircleCheck, Clapperboard, Image as ImageIcon, Layers3,
  RefreshCw, Sparkles, Wand2,
} from 'lucide-react'
import { api, ApiError } from './api'
import AssetBatchPanel from './AssetBatchPanel'
import { useCurrentProject } from './currentProject'

/**
 * 图片资产中心：八类盘点 + 缺图清单。
 *
 * 这一页只回答两个问题：哪一类还没图、下一步该补哪一张。它不生成、不改状态，
 * 所以点进来永远安全；真正出图和审核仍然在资产详情里做。
 *
 * 「有图」的口径只认审核通过的图，或已确认 / 已锁定的资产——只有待审核的图仍然
 * 算缺图（原因写「有图未审核」），否则总览会报「齐了」，实际一张都不能拿来出片。
 */

type Bucket = {
  type: string; label: string; assets: number; with_image: number; images: number
  pending: number; approved: number; rejected: number; locked: number; missing: number
}
type Gap = {
  kind: 'asset' | 'shot' | 'candidate'
  asset_type: string
  asset_id?: string
  shot_id?: string
  name: string
  reason: string
  detail: string
  /** 引用的全局资产：图在原作品，本作品不补 */
  shared?: boolean
}
type Shared = {
  asset_id: string; asset_type: string; name: string; status: string
  images: number; approved: number; pending: number
  owner_project_id: string; owner_project_name: string
}
type Overview = {
  project: { id: string; name: string }
  types: Bucket[]
  extra_types: Bucket[]
  totals: Bucket
  shots: {
    board: { id: string; title: string; updated_at: string } | null
    total: number
    with_storyboard: number
    with_keyframe: number
  }
  missing: Gap[]
  shared: Shared[]
  notes: string[]
}

const TYPE_ICON: Record<string, typeof ImageIcon> = {
  character: Layers3, scene: Camera, prop: Sparkles, wardrobe: Sparkles, style: Sparkles,
  storyboard: Clapperboard, keyframe: ImageIcon, continuity: Layers3, promo: Camera, vfx: Wand2,
}

/**
 * 卡片点去哪里。没有独立图库的三类故意不做链接：
 * 点进去只会看到一张空表，不如直接说清楚「现在只在图片档案里登记」。
 */
const TYPE_TARGET: Record<string, string | null> = {
  character: '/assets?type=character', scene: '/assets?type=scene', prop: '/assets?type=prop',
  wardrobe: '/assets?type=wardrobe', style: '/assets?type=style',
  storyboard: '/storyboards', keyframe: '/storyboards',
  continuity: null, promo: null, vfx: null,
}
/** 分镜 / 关键帧的「项」其实是镜头数，标签跟着换，免得读成资产条数。 */
const TYPE_UNIT: Record<string, string> = { storyboard: '镜', keyframe: '镜' }

/** 缺图分三组：资产没图 / 镜头缺关键帧 / 剧本候选还没建。 */
const GAP_GROUPS: { kind: Gap['kind']; label: string; hint: string }[] = [
  { kind: 'asset', label: '资产缺图', hint: '资产已经建好，但还没有审核通过的图；点进资产去上传或生成。' },
  { kind: 'shot', label: '镜头缺关键帧', hint: '分镜里有这一镜，但还没有登记过关键帧；先做代表镜头试拍。' },
  { kind: 'candidate', label: '剧本候选未建资产', hint: '第 04 步提取到、还没建资产的候选；只提示，建不建由你决定。' },
]
const GAP_CAP = 30

export default function ImageAssetCenter() {
  const [project] = useCurrentProject()
  const [data, setData] = useState<Overview | null>(null)
  const [error, setError] = useState('')
  const [stale, setStale] = useState(false)
  const [busy, setBusy] = useState(false)
  const [gapKind, setGapKind] = useState<Gap['kind'] | 'all'>('all')
  // 清单里点「去补图」不是换页，而是就地选中那个资产排进批次——少一次跳转，也少一次找。
  const [focusAsset, setFocusAsset] = useState('')
  const batchRef = useRef<HTMLDivElement>(null)
  const focusBatch = (assetId: string) => {
    setFocusAsset(assetId)
    window.setTimeout(() => batchRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 30)
  }

  const load = useCallback(async () => {
    if (!project?.id) { setData(null); return }
    setBusy(true); setError('')
    try {
      const fresh = await api<Overview>(`/api/v1/asset-overview?project_id=${encodeURIComponent(project.id)}`)
      // 前端可以单独热更新、后端要等重打 exe，所以旧后端没有 shared 字段时按空数组算，
      // 不能让整页因为一个可选区块炸掉。共享资产区块届时就是不显示。
      setData({ ...fresh, shared: fresh.shared ?? [] })
      setStale(false)
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { setStale(true); setData(null); return }
      setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }, [project?.id])

  useEffect(() => { void load() }, [load])

  const gaps = useMemo(() => data?.missing ?? [], [data])
  const shown = useMemo(() => {
    const list = gapKind === 'all' ? gaps : gaps.filter(g => g.kind === gapKind)
    return list.slice(0, GAP_CAP)
  }, [gaps, gapKind])
  const countOf = (kind: Gap['kind']) => gaps.filter(g => g.kind === kind).length

  if (!project?.id) {
    return <div className="page">
      <PageHead/>
      <div className="empty-state">
        <Layers3 size={30}/>
        <b>先在顶栏选一个当前作品</b>
        <span>这一页盘点是按作品算的：选好作品后，八类各有多少张、缺哪些图都会读出来。</span>
      </div>
    </div>
  }

  return <div className="page img-center-page">
    <PageHead onRefresh={() => void load()} busy={busy}/>

    {error && <div className="analysis-message warn" onClick={() => setError('')}>{error}</div>}

    {stale && <div className="img-center-stale">
      <AlertTriangle size={16}/>
      <div>
        <b>后端未升级</b>
        <span>当前运行的后端还没有总览接口。这是后端改动，重开工作台时用「[a] 重新打包后端」生成新的 80era-api.exe 才会生效。</span>
      </div>
    </div>}

    {!stale && data && <>
      <div className="img-center-summary">
        <div><span>资产总数</span><b>{data.totals.assets}</b><small>五类资产条数 + 分镜镜头数</small></div>
        <div><span>已有可用图</span><b className="good">{data.totals.with_image}</b><small>审核通过或资产已锁定</small></div>
        <div><span>缺图</span><b className={data.totals.missing ? 'bad' : ''}>{data.totals.missing}</b><small>待审核的图也计在内</small></div>
        <div><span>待审核图片</span><b className={data.totals.pending ? 'warn' : ''}>{data.totals.pending}</b>
          <small>{data.shared.length ? `含共享资产 ${data.shared.length} 个` : '生成完还没人点通过'}</small></div>
      </div>

      <section className="panel img-center-types">
        <div className="img-center-section-head">
          <div><b>八类资产</b><span>左右两列是规范里的主线八类；服装造型与风格参考在资产库里另有入口，附在最后。</span></div>
        </div>
        <div className="img-type-grid">
          {[...data.types, ...data.extra_types].map(bucket => <TypeCard key={bucket.type} bucket={bucket}/>)}
        </div>
      </section>

      {data.shots.board && <section className="panel img-center-shots">
        <div className="img-center-section-head">
          <div>
            <b>镜头覆盖</b>
            <span>按最近保存的分镜「{data.shots.board.title}」算：共 {data.shots.total} 镜。</span>
          </div>
          <Link className="outline-button" to="/storyboards">去分镜页</Link>
        </div>
        <div className="img-shot-bars">
          <ShotBar label="分镜图" done={data.shots.with_storyboard} total={data.shots.total}/>
          <ShotBar label="关键帧" done={data.shots.with_keyframe} total={data.shots.total}/>
        </div>
        <p className="asset-usage-note">
          关键帧只认两类来源：项目素材里纳入交付的 keyframe，或图片档案里镜头号对得上的关键帧图。
          「以为生成过」但没登记的不算——那样盘点会虚高。
        </p>
      </section>}

      <section className="panel img-center-gaps">
        <div className="img-center-section-head">
          <div><b>缺图清单</b><span>按重要程度排序：资产缺图 → 镜头缺关键帧 → 剧本候选未建。</span></div>
          <div className="img-gap-filter">
            <button className={gapKind === 'all' ? 'active' : ''} onClick={() => setGapKind('all')}>全部 {gaps.length}</button>
            {GAP_GROUPS.map(group => <button key={group.kind} className={gapKind === group.kind ? 'active' : ''}
              onClick={() => setGapKind(group.kind)}>{group.label} {countOf(group.kind)}</button>)}
          </div>
        </div>

        {gaps.length === 0
          ? <div className="empty-state compact"><CircleCheck size={28}/><b>没有发现缺图</b><span>现有的资产都有审核通过的图，分镜里的镜头也都登记了关键帧。</span></div>
          : <div className="img-gap-list">
            {shown.map((gap, i) => <GapRow key={`${gap.kind}-${gap.asset_id || gap.shot_id || gap.name}-${i}`}
              gap={gap} onFocusAsset={focusBatch}/>)}
            {(gapKind === 'all' ? gaps.length : countOf(gapKind)) > GAP_CAP &&
              <p className="asset-usage-note">只列出前 {GAP_CAP} 条，先补这些；补完刷新会接着往下排。</p>}
          </div>}
      </section>

      {data.shared.length > 0 && <section className="panel img-shared">
        <div className="img-center-section-head">
          <div>
            <b>共享资产</b>
            <span>这些是本作品引用过来的全局资产：图只算一份，补图去原作品，批量补图会跳过它们。</span>
          </div>
          <Link className="outline-button" to="/assets?scope=global">全局资产库</Link>
        </div>
        <div className="img-shared-list">
          {data.shared.map(item => <div className="img-shared-row" key={item.asset_id}>
            <b>{item.name}</b>
            <span className="img-shared-owner">来自 {item.owner_project_name}</span>
            <span className={`img-shared-count${item.approved ? ' ok' : item.pending ? ' wait' : ' none'}`}>
              {item.approved ? `可用 ${item.approved} 张` : item.pending ? `待审核 ${item.pending} 张` : '还没有图'}
            </span>
            {!item.approved && <span className="img-shared-hint">要去原作品补图或审核，本作品不重抽</span>}
          </div>)}
        </div>
      </section>}

      {/* 缺图清单只是「缺什么」；真正把图补出来的是下面这块队列。放在清单后面，
          看完原因就能直接排单，不用再跳一次页面。 */}
      <div ref={batchRef}><AssetBatchPanel focusAsset={focusAsset}/></div>

      <div className="img-center-notes">
        {data.notes.map((note, i) => <p key={i}>{note}</p>)}
      </div>
    </>}
  </div>
}

function PageHead({ onRefresh, busy }: { onRefresh?: () => void; busy?: boolean }) {
  return <div className="page-title">
    <div>
      <div className="eyebrow">IMAGE ASSET CENTER</div>
      <h1>图片资产中心</h1>
      <p>八类资产各有多少张、哪一类缺图、镜头缺哪些关键帧。这一页只盘点，不改任何状态。</p>
    </div>
    {onRefresh && <button className="outline-button" onClick={onRefresh} disabled={busy}>
      <RefreshCw size={14}/> {busy ? '读取中' : '刷新'}
    </button>}
  </div>
}

function TypeCard({ bucket }: { bucket: Bucket }) {
  const Icon = TYPE_ICON[bucket.type] || ImageIcon
  const covered = bucket.assets > 0 && bucket.missing === 0
  const to = TYPE_TARGET[bucket.type] ?? null
  const unit = TYPE_UNIT[bucket.type] || '项'
  const body = <>
    <div className="img-type-head">
      <span className="img-type-icon"><Icon size={17}/></span>
      <b>{bucket.label}</b>
      {covered && <CircleCheck size={14} className="img-type-check"/>}
    </div>
    <div className="img-type-numbers">
      <span><b>{bucket.assets}</b> {unit}</span>
      <span><b>{bucket.with_image}</b> 有图</span>
      <span className={bucket.missing ? 'bad' : ''}><b>{bucket.missing}</b> 缺</span>
    </div>
    <small>
      图片 {bucket.images} 张 · 待审核 {bucket.pending} · 正式 {bucket.locked}
      {to === null && ' · 暂无独立图库，只统计已登记图片'}
    </small>
  </>
  if (to === null) return <div className="img-type-card inert">{body}</div>
  return <Link className={`img-type-card${covered ? ' covered' : ''}`} to={to}>{body}</Link>
}

function ShotBar({ label, done, total }: { label: string; done: number; total: number }) {
  const pct = total ? Math.round((done / total) * 100) : 0
  return <div className="img-shot-bar">
    <span>{label}</span>
    <div><i style={{ width: `${pct}%` }}/></div>
    <b>{done} / {total}</b>
  </div>
}

function GapRow({ gap, onFocusAsset }: { gap: Gap; onFocusAsset: (assetId: string) => void }) {
  const label = GAP_GROUPS.find(g => g.kind === gap.kind)?.label || ''
  const to = gap.kind === 'shot' ? '/storyboards' : '/assets'
  return <div className={`img-gap-row ${gap.kind}${gap.shared ? ' shared' : ''}`}>
    <span className={`img-gap-tag ${gap.kind}`}>{label}</span>
    <div className="img-gap-main">
      <b>{gap.name}{gap.shared && <em className="img-gap-shared">共享</em>}</b>
      <small>{gap.reason}{gap.detail ? ` · ${gap.detail}` : ''}</small>
    </div>
    {gap.kind === 'asset'
      // 引用的全局资产不能在本作品补图：排出去也会被后端跳过，不如直接指回全局资产库。
      ? (gap.shared
        ? <Link className="subtle-button" to="/assets?scope=global">去全局资产库 →</Link>
        : <button className="subtle-button" onClick={() => onFocusAsset(gap.asset_id || '')}>去补图 →</button>)
      : <Link className="subtle-button" to={to}>{gap.kind === 'shot' ? '去分镜' : '去建立'} →</Link>}
  </div>
}
