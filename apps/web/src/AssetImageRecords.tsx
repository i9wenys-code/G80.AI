import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Check, Columns2, GitCompare, Lock, LockOpen, RotateCcw, ShieldCheck, Sparkles, Trash2, X } from 'lucide-react'
import { api, ApiError, fetchAssetImages, mediaSrc, patchAssetImage, rollbackAssetImage, type AssetImage } from './api'
import ZoomImage from './ZoomImage'

/**
 * 图片档案（A7）。
 *
 * 资产卡回答「林知夏是谁」，这里回答「这一张图是哪来的」。同一张资产会有很多张图：
 * 三种角度、若干次重试、手动补的参考图。所以审核和锁定必须落在单张图上，否则
 * 「这版通过、那版还是候选」根本表达不出来。
 *
 * 规则（后端强制，这里只负责把原因说清楚）：
 * - 生成出来的图一律「待审核」，程序不替人判定；
 * - 只有审核通过的才能锁成正式资产；
 * - 锁定后不能改内容，只能解锁；一个资产只有一张当前图（即封面）。
 */

const REVIEW_LABEL: Record<string, string> = {
  pending: '待审核', approved: '已通过', rejected: '不通过',
}
const SOURCE_LABEL: Record<string, string> = {
  generate: 'AI 生成', upload: '上传', adopt: '从素材采用', import: '导入',
}
const TYPE_LABEL: Record<string, string> = {
  character: '人物', scene: '场景', prop: '道具', wardrobe: '服装', style: '风格',
  storyboard: '分镜', keyframe: '关键帧', promo: '宣传', vfx: '特效',
}
const ROLE_LABEL: Record<string, string> = {
  front: '正面', three_quarter: '45°', side: '侧面', back: '背面', detail: '细节',
  cover: '封面', ref: '参考图',
}

function fmtTime(value: string) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export default function AssetImageRecords({ assetId, assetLocked }: { assetId: string; assetLocked: boolean }) {
  const [items, setItems] = useState<AssetImage[]>([])
  const [loaded, setLoaded] = useState(false)
  const [missing, setMissing] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [openMeta, setOpenMeta] = useState('')
  const [editing, setEditing] = useState<{ id: string; episode: string; scene: string; shot: string } | null>(null)
  // 同一角度的图按版本排队；对比最多选两张，选多了顶掉最早选的。
  const [compare, setCompare] = useState<string[]>([])

  const load = useCallback(async () => {
    try {
      setItems(await fetchAssetImages(assetId))
      setError('')
      setMissing(false)
    } catch (e) {
      // 老后端没有这个路由：说清楚要重打后端，不要报成「读取失败」。
      if (e instanceof ApiError && e.status === 404) setMissing(true)
      else setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setLoaded(true)
    }
  }, [assetId])

  useEffect(() => { void load() }, [load])

  async function run(id: string, label: string, fn: () => Promise<unknown>) {
    setBusy(`${id}:${label}`)
    setError('')
    try {
      await fn()
      await load()
    } catch (e) {
      // 后端拒绝的原因原样显示：审核没过就锁、锁了还想改，都是它说了算。
      setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setBusy('')
    }
  }

  async function remove(image: AssetImage) {
    if (!window.confirm('删除这条图片档案？只删记录，媒体文件不动。')) return
    await run(image.id, 'delete', () => api(`/api/v1/asset-images/${encodeURIComponent(image.id)}`, { method: 'DELETE' }))
  }

  async function saveLinks() {
    if (!editing) return
    const target = editing
    await run(target.id, 'links', async () => {
      await patchAssetImage(target.id, {
        episode: target.episode, scene_name: target.scene, shot_code: target.shot,
      })
      setEditing(null)
    })
  }

  function toggleCompare(id: string) {
    setCompare(prev => prev.includes(id)
      ? prev.filter(x => x !== id)
      : [...prev, id].slice(-2))
  }

  function rollback(image: AssetImage) {
    if (!window.confirm(`把 v${image.version_no} 设为当前图？这一版不会删，旧封面仍留在档案里。`)) return
    void run(image.id, 'rollback', () => rollbackAssetImage(image.id))
  }

  // 版本号按「资产 + 角度」递增，所以按角度分组就是版本链；当前图排在最前。
  const groups = useMemo(() => {
    const map = new Map<string, AssetImage[]>()
    for (const image of items) {
      const key = image.role || ''
      map.set(key, [...(map.get(key) || []), image])
    }
    return [...map.entries()]
  }, [items])

  const compareItems = compare.map(id => items.find(x => x.id === id)).filter(Boolean) as AssetImage[]

  const counts = items.reduce((acc, x) => {
    acc[x.review_status] = (acc[x.review_status] || 0) + 1
    if (x.locked) acc.locked = (acc.locked || 0) + 1
    return acc
  }, {} as Record<string, number>)

  if (missing) return <div className="asset-image-records">
    <div className="asset-subhead"><b>图片档案</b><span>后端未升级</span></div>
    <p className="asset-usage-note">
      当前运行的后端还没有图片档案接口。这是后端改动，需要重开工作台时用「[a] 重新打包后端」
      生成新的 <code>80era-api.exe</code> 才会生效；前端更新本身不会带出这张表。
    </p>
  </div>

  return <div className="asset-image-records">
    <div className="asset-subhead">
      <b>图片档案</b>
      <span>
        共 {items.length} 张
        {items.length > 0 && ` · 待审核 ${counts.pending || 0} · 已通过 ${counts.approved || 0} · 正式资产 ${counts.locked || 0}`}
      </span>
    </div>
    <p className="asset-usage-note">
      每张图单独一条记录：模型、提示词、参考图和版本都挂在图上。只有审核通过的图才能锁定为正式资产，
      锁定后不能直接覆盖；同一资产只有一张「当前图」，也就是资产封面。换封面用「回滚到这一版」，
      旧版不会被删掉，正式图也不用先解锁再锁回去。
    </p>

    {error && <div className="asset-image-error"><AlertTriangle size={14}/><span>{error}</span></div>}

    {loaded && items.length === 0 && <div className="asset-ref-empty">
      <Sparkles size={20}/>
      <span>还没有图片档案。上方生成或上传一张图后，这里会自动出现记录；以前生成过的图已经补录进来了。</span>
    </div>}

    <div className="asset-image-list">
      {groups.map(([role, list]) => <div className="asset-image-group" key={role || 'no-role'}>
        <div className="asset-image-group-head">
          <b>{ROLE_LABEL[role] || role || '未标角度'}</b>
          <span>{list.length} 版</span>
          {list.length > 1 && <small>按版本号递增；勾两张可以并排看</small>}
        </div>
        {list.map(image => {
        const pending = busy.split(':')[0] === image.id
        const meta = openMeta === image.id
        const roleLabel = ROLE_LABEL[image.role] || image.role
        const picked = compare.includes(image.id)
        return <div className={`asset-image-row${image.is_current ? ' current' : ''}${picked ? ' compare' : ''}`} key={image.id}>
          <div className="asset-image-thumb">
            <ZoomImage src={mediaSrc(image.url)} alt={roleLabel || image.note || '图片'} title="点击放大"/>
            {image.locked && <span className="asset-image-flag" title="已锁定为正式资产"><Lock size={11}/></span>}
            {list.length > 1 && <label className="asset-image-pick" title="加入对比（最多两张）">
              <input type="checkbox" checked={picked} onChange={() => toggleCompare(image.id)}/>
              <Columns2 size={11}/>
            </label>}
          </div>
          <div className="asset-image-body">
            <div className="asset-image-head">
              <b>v{image.version_no}</b>
              <span className={`asset-image-review ${image.review_status}`}>{REVIEW_LABEL[image.review_status] || image.review_status}</span>
              {image.is_current && <span className="asset-image-current"><ShieldCheck size={11}/> 当前图</span>}
              {image.locked && <span className="asset-image-locked">正式资产</span>}
            </div>
            <small className="asset-image-sub">
              {image.filename && <span className="asset-image-file" title="图片文件名">{image.filename}</span>}
              {SOURCE_LABEL[image.source] || image.source}
              {image.model_label ? ` · ${image.model_label}` : ''}
              {image.episode ? ` · ${image.episode}` : ''}
              {image.scene_name ? ` · ${image.scene_name}` : ''}
              {image.shot_code ? ` · ${image.shot_code}` : ''}
              {` · ${fmtTime(image.created_at)}`}
            </small>

            <div className="asset-image-actions">
              {(image.review_status === 'pending' || image.review_status === 'rejected') && !image.locked &&
                <button className="subtle-button" disabled={pending}
                  onClick={() => void run(image.id, 'approve', () => patchAssetImage(image.id, { review_status: 'approved' }))}>
                  <Check size={12}/> 审核通过
                </button>}
              {image.review_status === 'pending' && !image.locked && <button className="subtle-button" disabled={pending}
                onClick={() => void run(image.id, 'reject', () => patchAssetImage(image.id, { review_status: 'rejected' }))}>
                <X size={12}/> 不通过
              </button>}
              {image.review_status === 'approved' && !image.locked && <button className="subtle-button" disabled={pending}
                onClick={() => void run(image.id, 'lock', () => patchAssetImage(image.id, { locked: true }))}>
                <Lock size={12}/> 锁定为正式
              </button>}
              {image.locked && <button className="subtle-button" disabled={pending || assetLocked}
                title={assetLocked ? '资产本身还锁着：先在资产卡上解锁资产，再来解这张图' : ''}
                onClick={() => void run(image.id, 'unlock', () => patchAssetImage(image.id, { locked: false }))}>
                <LockOpen size={12}/> 解锁
              </button>}
              {!image.is_current && image.review_status === 'approved' && !image.locked && <button className="subtle-button" disabled={pending}
                onClick={() => void run(image.id, 'current', () => patchAssetImage(image.id, { is_current: true }))}>
                <RotateCcw size={12}/> 设为当前
              </button>}
              {!image.is_current && image.review_status === 'approved' && image.locked && <button className="subtle-button" disabled={pending}
                title="正式图也能换回来：回滚只改「谁是当前图」，不删不解锁旧版"
                onClick={() => rollback(image)}>
                <RotateCcw size={12}/> 回滚到这一版
              </button>}
              <button className="subtle-button" onClick={() => setOpenMeta(meta ? '' : image.id)}>{meta ? '收起' : '详情'}</button>
              {!image.locked && <button className="subtle-button danger" disabled={pending} onClick={() => void remove(image)}>
                <Trash2 size={12}/> 删除记录
              </button>}
            </div>

            {meta && <div className="asset-image-meta">
              <div className="asset-image-meta-grid">
                {([
                  ['资产 ID', image.asset_id || '—'],
                  ['图片名称', image.filename || '—'],
                  ['图片 ID', image.id],
                  ['资产类型', TYPE_LABEL[image.asset_type] || image.asset_type],
                  ['所属对象', image.subject_name || '—'],
                  ['所属集', image.episode || '—'],
                  ['所属场景', image.scene_name || '—'],
                  ['所属镜头', image.shot_code || image.shot_id || '—'],
                  ['生成模型', image.model_label || image.model_id || '—'],
                  ['图片地址', image.url],
                ] as const).map(([label, value]) => <span key={label} title={value}>
                  <em>{label}</em><i>{value}</i>
                </span>)}
              </div>
              <div className="asset-image-prompt">
                <span>生成提示词</span>
                <pre>{image.prompt || '（无。手动上传的图没有提示词。）'}</pre>
              </div>
              {image.negative && <div className="asset-image-prompt">
                <span>负面词</span>
                <pre>{image.negative}</pre>
              </div>}
              <div className="asset-image-refs">
                <span>参考图（{image.ref_images.length}）</span>
                <div>
                  {image.ref_images.length === 0 && <small>生成时没有喂参考图</small>}
                  {image.ref_images.map((ref, i) => <a key={`${ref.url}-${i}`} href={mediaSrc(ref.url)} target="_blank" rel="noreferrer"
                    title={ROLE_LABEL[ref.angle || ''] || ref.angle || `参考图 ${i + 1}`}>
                    <img src={mediaSrc(ref.url)} alt={ROLE_LABEL[ref.angle || ''] || `参考图${i + 1}`}/>
                  </a>)}
                </div>
              </div>

              {!image.locked && (editing?.id === image.id
                ? <div className="asset-image-links">
                  <label>集<input value={editing.episode} onChange={e => setEditing({ ...editing, episode: e.target.value })} placeholder="第 3 集"/></label>
                  <label>场景<input value={editing.scene} onChange={e => setEditing({ ...editing, scene: e.target.value })} placeholder="教室"/></label>
                  <label>镜头<input value={editing.shot} onChange={e => setEditing({ ...editing, shot: e.target.value })} placeholder="E03-S05"/></label>
                  <button className="outline-button" disabled={pending} onClick={() => void saveLinks()}>保存关联</button>
                  <button className="subtle-button" onClick={() => setEditing(null)}>取消</button>
                </div>
                : <div className="asset-image-linked">
                  <span>关联位置：{image.episode || '未指定集'} · {image.scene_name || '未指定场景'} · {image.shot_code || '未指定镜头'}</span>
                  <button className="subtle-button" onClick={() => setEditing({
                    id: image.id, episode: image.episode, scene: image.scene_name, shot: image.shot_code,
                  })}>修改关联</button>
                </div>)}
            </div>}
          </div>
        </div>
        })}
      </div>)}
    </div>

    {compareItems.length === 2 && (() => {
      const [a, b] = compareItems
      // 只比真正会影响「能不能用」的东西：版本、审核、模型、提示词、时间。
      const rows: [string, string, string][] = [
        ['版本', `v${a.version_no}`, `v${b.version_no}`],
        ['审核', REVIEW_LABEL[a.review_status] || a.review_status, REVIEW_LABEL[b.review_status] || b.review_status],
        ['当前图', a.is_current ? '是' : '—', b.is_current ? '是' : '—'],
        ['生成方式', SOURCE_LABEL[a.source] || a.source, SOURCE_LABEL[b.source] || b.source],
        ['模型', a.model_label || '—', b.model_label || '—'],
        ['提示词', a.prompt || '—', b.prompt || '—'],
        ['时间', fmtTime(a.created_at), fmtTime(b.created_at)],
      ]
      return <div className="asset-image-compare">
        <div className="asset-image-compare-head">
          <b><GitCompare size={13}/> 版本对比</b>
          <span>{ROLE_LABEL[a.role] || a.role || '未标角度'}</span>
          <button className="subtle-button" onClick={() => setCompare([])}>关闭对比</button>
        </div>
        <div className="asset-image-compare-grid">
          <div className="asset-image-compare-card">
            <ZoomImage src={mediaSrc(a.url)} alt={`v${a.version_no}`} title="点击放大"/>
            <b>v{a.version_no}</b>
            {!a.is_current && a.review_status === 'approved' && <button className="subtle-button"
              onClick={() => rollback(a)}>用这一版</button>}
          </div>
          <div className="asset-image-compare-card">
            <ZoomImage src={mediaSrc(b.url)} alt={`v${b.version_no}`} title="点击放大"/>
            <b>v{b.version_no}</b>
            {!b.is_current && b.review_status === 'approved' && <button className="subtle-button"
              onClick={() => rollback(b)}>用这一版</button>}
          </div>
        </div>
        <div className="asset-image-compare-table">
          {rows.map(([label, left, right]) => <div key={label} className={left !== right ? 'diff' : ''}>
            <em>{label}</em><span title={left}>{left}</span><span title={right}>{right}</span>
          </div>)}
        </div>
      </div>
    })()}
  </div>
}
