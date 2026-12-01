import { useMemo, useState } from 'react'
import { Boxes, Image as ImageIcon, Link2, Link2Off, Plus, Search, X } from 'lucide-react'
import {
  api, apiPaths, mediaSrc,
  type VisualAsset, type VisualAssetBinding, type VisualAssetType,
} from './api'

/**
 * 镜头级资产绑定面板。
 *
 * 为什么绑在镜头上而不是项目上：一部剧里「温以宁」会出现在几十个镜头，
 * 但每个镜头用的是她某个确定造型。绑定记录里存了 asset_version_no，
 * 所以后面改定妆图只产生新版本，不会静默改掉已经生成的镜头。
 *
 * 数据由父级一次性加载后传入（assets / bindings），避免每个镜头各发一次请求。
 */

const TYPE_LABEL: Record<VisualAssetType, string> = {
  character: '角色', scene: '场景', prop: '道具', wardrobe: '服装', style: '风格', audio: '音频',
}
const TYPE_COLOR: Record<VisualAssetType, string> = {
  character: 'character', scene: 'scene', prop: 'prop', wardrobe: 'wardrobe', style: 'style', audio: 'audio',
}
// 音频排最后：它没有参考图，绑定到镜头只是「这场戏用这个音色 / 这首配乐」的备注。
const ROLE_ORDER: VisualAssetType[] = ['character', 'scene', 'prop', 'wardrobe', 'style', 'audio']

type Props = {
  projectId: string | null
  episode: string
  shotCode: string
  /** 镜头稳定 id：绑定以此为准，shotCode 只用于展示与旧记录兼容。 */
  shotUid: string
  assets: VisualAsset[]
  bindings: VisualAssetBinding[]
  onChanged: () => void
  onAppendPrompt?: (text: string) => void
}

export default function ShotAssetBinding({
  projectId, episode, shotCode, shotUid, assets, bindings, onChanged, onAppendPrompt,
}: Props) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [typeFilter, setTypeFilter] = useState<VisualAssetType | 'all'>('all')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const byId = useMemo(() => new Map(assets.map(a => [a.id, a])), [assets])
  // 优先按镜头 id 匹配；shot_uid 为空的是迁移前的旧记录，退回镜号匹配
  const mine = useMemo(
    () => bindings.filter(b => (b.shot_uid ? b.shot_uid === shotUid : b.shot_code === shotCode)),
    [bindings, shotUid, shotCode],
  )
  const boundIds = useMemo(() => new Set(mine.map(b => b.asset_id)), [mine])

  const options = useMemo(() => {
    const q = query.trim().toLowerCase()
    return assets
      .filter(a => a.status !== 'archived' && !boundIds.has(a.id))
      .filter(a => typeFilter === 'all' || a.asset_type === typeFilter)
      .filter(a => !q || a.name.toLowerCase().includes(q) || a.code.toLowerCase().includes(q))
      .sort((a, b) => ROLE_ORDER.indexOf(a.asset_type) - ROLE_ORDER.indexOf(b.asset_type))
      .slice(0, 40)
  }, [assets, boundIds, typeFilter, query])

  async function bind(asset: VisualAsset) {
    if (!projectId) return
    setBusy(true); setError('')
    try {
      await api(`${apiPaths.visualAssets}/bindings`, {
        method: 'POST',
        body: JSON.stringify({
          asset_id: asset.id,
          project_id: projectId,
          episode,
          shot_code: shotCode,
          shot_uid: shotUid,
          role: TYPE_LABEL[asset.asset_type],
        }),
      })
      setOpen(false); setQuery('')
      onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : '绑定失败')
    } finally { setBusy(false) }
  }

  async function unbind(binding: VisualAssetBinding) {
    setBusy(true); setError('')
    try {
      await api(`${apiPaths.visualAssets}/bindings/${binding.id}`, { method: 'DELETE' })
      onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : '解除绑定失败')
    } finally { setBusy(false) }
  }

  function appendPrompt() {
    if (!onAppendPrompt) return
    const lines = mine
      .map(b => {
        const asset = byId.get(b.asset_id)
        if (!asset) return ''
        const detail = asset.summary || asset.code || ''
        return detail ? `${TYPE_LABEL[asset.asset_type]}「${asset.name}」：${detail}` : `${TYPE_LABEL[asset.asset_type]}「${asset.name}」`
      })
      .filter(Boolean)
    if (!lines.length) return
    onAppendPrompt(lines.join('；'))
  }

  if (!projectId) {
    return (
      <div className="shot-assets-shot-hint">
        <Boxes size={13}/> 先在顶栏选择项目，才能把镜头绑定到资产版本
      </div>
    )
  }

  return (
    <div className="shot-assets">
      <div className="shot-assets-head">
        <span className="shot-assets-title"><Link2 size={12}/> 资产绑定 <em>{shotCode}</em></span>
        <div className="shot-assets-actions">
          {mine.length > 0 && onAppendPrompt && (
            <button type="button" className="shot-assets-link" onClick={appendPrompt}>并入提示词</button>
          )}
          <button type="button" className="shot-assets-add" onClick={() => setOpen(v => !v)} disabled={busy}>
            {open ? <X size={12}/> : <Plus size={12}/>} {open ? '收起' : '绑定资产'}
          </button>
        </div>
      </div>

      {mine.length > 0 && (
        <div className="shot-asset-chips">
          {mine.map(b => {
            const asset = byId.get(b.asset_id)
            return (
              <span className={`shot-asset-chip ${asset ? TYPE_COLOR[asset.asset_type] : ''}`} key={b.id}>
                <span className="shot-asset-thumb">
                  {asset?.cover_url ? <img src={mediaSrc(asset.cover_url)} alt=""/> : <ImageIcon size={11}/>}
                </span>
                <span className="shot-asset-name">
                  <b>{asset?.name ?? '资产已删除'}</b>
                  <small>{b.role || '未标注'} · v{b.asset_version_no}</small>
                </span>
                <button type="button" title="解除绑定" onClick={() => void unbind(b)} disabled={busy}>
                  <Link2Off size={11}/>
                </button>
              </span>
            )
          })}
        </div>
      )}
      {mine.length === 0 && !open && (
        <p className="shot-assets-empty">还没有绑定资产：本镜头的人物、场景、道具先在这里挂上版本，后续生成才有一致的参考。</p>
      )}

      {open && (
        <div className="shot-asset-picker">
          <div className="shot-asset-search">
            <Search size={12}/>
            <input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索资产名称或编号"/>
          </div>
          <div className="shot-asset-types">
            <button type="button" className={typeFilter === 'all' ? 'active' : ''} onClick={() => setTypeFilter('all')}>全部</button>
            {ROLE_ORDER.map(t => (
              <button key={t} type="button" className={typeFilter === t ? 'active' : ''} onClick={() => setTypeFilter(t)}>
                {TYPE_LABEL[t]}
              </button>
            ))}
          </div>
          <div className="shot-asset-options">
            {options.map(a => (
              <button type="button" key={a.id} className="shot-asset-option" onClick={() => void bind(a)} disabled={busy}>
                <span className="shot-asset-thumb">
                  {a.cover_url ? <img src={mediaSrc(a.cover_url)} alt=""/> : <ImageIcon size={11}/>}
                </span>
                <span>
                  <b>{a.name}</b>
                  <small>{TYPE_LABEL[a.asset_type]} · v{a.version_no} · {a.is_global ? '全局库' : '本项目'}</small>
                </span>
                <em>{a.code || '—'}</em>
              </button>
            ))}
            {options.length === 0 && (
              <p className="shot-assets-empty">
                {assets.length === 0 ? '资产库还是空的，先去「视觉资产库」建角色和场景。' : '没有可绑定的资产（已绑定的不再列出）。'}
              </p>
            )}
          </div>
        </div>
      )}

      {error && <div className="shot-assets-error">{error}</div>}
    </div>
  )
}
