import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { Check, Palette, RotateCcw, X } from 'lucide-react'
import { PRESETS, buildPalette, getTheme, setTheme, resetTheme, themeName, useThemeState, contrastOnWhite } from './theme'

/**
 * 配色切换。
 *
 * 顶栏一个图标，点开就是一排色卡；设置页里用同一份组件摊开显示。两处读写同一个状态，
 * 所以从哪边换都一样，换完立即生效、下次打开还记得。
 */

/** 一张色卡：主色 + 三档深浅，能看出选中态和浅底长什么样。 */
function Swatch({ color, name, active, onClick }: { color: string; name: string; active: boolean; onClick: () => void }) {
  const p = buildPalette(color)
  return <button
    type="button"
    className={`theme-swatch${active ? ' active' : ''}`}
    aria-pressed={active}
    title={name}
    onClick={onClick}
  >
    <span className="theme-swatch-chip" style={{ background: p['--ac-550'], color: '#fff' }}>
      {active ? <Check size={13}/> : null}
    </span>
    <span className="theme-swatch-tint" style={{ background: p['--ac-75'], borderColor: p['--ac-150'] }}/>
    <small>{name}</small>
  </button>
}

function Picker({ onDone }: { onDone?: () => void }) {
  const theme = useThemeState()
  const [custom, setCustom] = useState(theme.color)
  const [draft, setDraft] = useState(theme.color)
  const isPreset = PRESETS.some(p => p.id === theme.id && p.color.toLowerCase() === theme.color.toLowerCase())

  useEffect(() => { setCustom(theme.color); setDraft(theme.color) }, [theme.color, theme.id])

  function commit(value: string) {
    const v = value.trim()
    if (!/^#?[0-9a-f]{6}$/i.test(v)) return
    const hex = (v.startsWith('#') ? v : '#' + v).toLowerCase()
    setTheme('custom', hex)
    onDone?.()
  }

  const preview = buildPalette(draft)
  const ratio = contrastOnWhite(preview['--ac-550'])
  // 向下取整再显示：4.4999 打印成 4.50 却标「大字可用」会自相矛盾。
  const shown = Math.floor(ratio * 100) / 100

  return <div className="theme-picker">
    <div className="theme-row">
      {PRESETS.map(p => <Swatch
        key={p.id}
        color={p.color}
        name={p.name}
        active={theme.id === p.id && theme.color.toLowerCase() === p.color.toLowerCase()}
        onClick={() => { setTheme(p.id, p.color); onDone?.() }}
      />)}
    </div>

    <div className="theme-custom">
      <label className="theme-color">
        <input
          type="color"
          aria-label="自定义主色"
          value={draft}
          onChange={e => { setDraft(e.target.value); setCustom(e.target.value) }}
          onBlur={() => commit(draft)}
        />
        <span>自定义</span>
      </label>
      <input
        className="theme-hex"
        aria-label="主色十六进制值"
        value={draft}
        spellCheck={false}
        onChange={e => setDraft(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') commit(draft) }}
        onBlur={() => commit(draft)}
        placeholder="#7357F6"
      />
      <button type="button" className="outline-button theme-apply" onClick={() => commit(draft)}>应用</button>
    </div>

    <div className="theme-preview" style={{ background: preview['--ac-50'], borderColor: preview['--ac-100'] }}>
      <span className="theme-preview-btn" style={{ background: preview['--ac-550'] }}>主按钮</span>
      <span className="theme-preview-chip" style={{ background: preview['--ac-75'], color: preview['--ac-700'] }}>选中态</span>
      <span className="theme-preview-text" style={{ color: preview['--ac-650'] }}>正文强调</span>
      <small>白字对比度 {shown.toFixed(2)}:1 {ratio >= 4.5 ? '（达标）' : ratio >= 3 ? '（大字可用）' : '（偏浅，建议加深）'}</small>
    </div>

    <div className="theme-foot">
      <span>当前：<b>{themeName(theme)}</b>{!isPreset && ' · 自定义色会保留到下次更换'}</span>
      <button type="button" className="theme-reset" onClick={() => { resetTheme(); onDone?.() }}><RotateCcw size={12}/> 恢复默认</button>
    </div>
    {custom !== theme.color && <span className="theme-note">以上色卡和预览会立即生效；点「应用」或回车确认手输的色值。</span>}
  </div>
}

/** 顶栏按钮 + 浮层。点空白处或 Esc 关闭。 */
export function ThemeButton() {
  const [open, setOpen] = useState(false)
  const theme = useThemeState()
  const box = useRef<HTMLDivElement>(null)
  const { pathname } = useLocation()

  // 换了页面就把浮层收起：否则顶栏那块会一直盖在新页面上。
  useEffect(() => { setOpen(false) }, [pathname])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])

  return <div className="theme-anchor" ref={box}>
    <button
      type="button"
      className={`theme-trigger${open ? ' open' : ''}`}
      aria-label="切换配色"
      aria-expanded={open}
      title={`配色：${themeName(theme)}`}
      onClick={() => setOpen(v => !v)}
    >
      <Palette size={15}/>
      <i style={{ background: theme.color }}/>
    </button>
    {open && <div className="theme-pop" role="dialog" aria-label="配色方案">
      <div className="theme-pop-head"><b>配色方案</b><button type="button" aria-label="关闭" onClick={() => setOpen(false)}><X size={13}/></button></div>
      <Picker onDone={() => {}}/>
    </div>}
  </div>
}

/** 设置页里的完整版：常驻显示，不折叠。 */
export function ThemePanel() {
  const theme = useThemeState()
  const p = buildPalette(theme.color)
  return <div className="panel settings-panel theme-panel">
    <h3>配色方案</h3>
    <p>选一个主色，按钮、选中态、流程条和左侧图标栏会一起换；其他颜色（成功绿、警示橙、错误红）保持不变，因为它们表示状态，不表示品牌。</p>
    <div className="theme-current">
      <span className="theme-chip" style={{ background: p['--ac-550'] }}/>
      <span>当前：<b>{themeName(theme)}</b></span>
      <span className="theme-mini-rail" style={{ background: p['--dark-bg'] }}>侧栏</span>
      <span className="theme-mini-tint" style={{ background: p['--ac-75'], color: p['--ac-700'] }}>浅底</span>
    </div>
    <Picker/>
  </div>
}

/** 供启动时同步用：读一次当前主色，不算副作用。 */
export function currentSeed() { return getTheme() }
