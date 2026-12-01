/**
 * 配色：一个主色 → 一整套色阶。
 *
 * 只在样式表里暴露两组成员：`--ac-*`（主色的明度阶梯）和 `--dark-*`（左侧图标栏与深色容器）。
 * styles.css 里所有紫色都已改为引用它们，所以换一个主色，按钮、选中态、流程条、图标栏
 * 会一起变，不会剩几个颜色没跟着走。
 *
 * 各档的亮度不是拍脑袋定的：每一档先定「和白色的对比度」，再反解出亮度。
 * 这样无论挑的是黄是蓝，深色档都保证白字可读，浅色档都保证还能当底色用。
 */

import { useEffect, useReducer } from 'react'

export type ThemeSeed = { id: string; name: string; color: string }

export const PRESETS: ThemeSeed[] = [
  { id: 'violet', name: '紫霞', color: '#7357f6' },
  { id: 'ocean', name: '海蓝', color: '#2f74e0' },
  { id: 'teal', name: '青碧', color: '#0f9c9c' },
  { id: 'forest', name: '林绿', color: '#2f9e5f' },
  { id: 'rose', name: '胭脂', color: '#dc4a72' },
  { id: 'graphite', name: '石墨', color: '#48506a' },
]

/** 深色档：与白色的目标对比度。先定对比度再反解亮度，换任何色相白字都还看得清。 */
const INK_STEPS: [string, number][] = [
  ['--ac-800', 8.6],
  ['--ac-700', 6.6],
  ['--ac-650', 5.6],
  ['--ac-600', 4.9],
  ['--ac-550', 4.5],
  ['--ac-500', 3.35],
  ['--ac-450', 2.85],
  ['--ac-400', 2.45],
]

/** 浅色档：同样是先定对比度，但通过向白色兑色来达到。
 *  青、黄这类色相如果直接压暗再当浅底，会变成荧光色；兑白则自然变粉。 */
const TINT_STEPS: [string, number][] = [
  ['--ac-350', 2.15],
  ['--ac-300', 1.93],
  ['--ac-250', 1.72],
  ['--ac-200', 1.42],
  ['--ac-150', 1.25],
  ['--ac-120', 1.19],
  ['--ac-100', 1.13],
  ['--ac-75', 1.10],
  ['--ac-50', 1.045],
]

const STORAGE_KEY = '80era.theme'

export function hexToRgb(hex: string): [number, number, number] {
  let h = hex.trim().replace('#', '')
  if (h.length === 3) h = h.split('').map(c => c + c).join('')
  if (!/^[0-9a-f]{6}$/i.test(h)) return [115, 87, 246]
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}

function rgbToHsl(r: number, g: number, b: number) {
  const [rr, gg, bb] = [r / 255, g / 255, b / 255]
  const max = Math.max(rr, gg, bb), min = Math.min(rr, gg, bb)
  const l = (max + min) / 2
  if (max === min) return [0, 0, l]
  const d = max - min
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  let h: number
  if (max === rr) h = ((gg - bb) / d + (gg < bb ? 6 : 0))
  else if (max === gg) h = (bb - rr) / d + 2
  else h = (rr - gg) / d + 4
  return [h * 60, s, l]
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  h = ((h % 360) + 360) % 360
  if (s === 0) { const v = Math.round(l * 255); return [v, v, v] }
  const c = (1 - Math.abs(2 * l - 1)) * s
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1))
  const m = l - c / 2
  const [r1, g1, b1] =
    h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x]
    : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x]
  return [Math.round((r1 + m) * 255), Math.round((g1 + m) * 255), Math.round((b1 + m) * 255)]
}

const toHex = (rgb: [number, number, number]) => '#' + rgb.map(v => v.toString(16).padStart(2, '0')).join('')

function luminance([r, g, b]: [number, number, number]) {
  const f = (v: number) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
}

/** 与白色的对比度（1～21）。 */
export function contrastOnWhite(hex: string) {
  return (1.0 + 0.05) / (luminance(hexToRgb(hex)) + 0.05)
}

function colorAtContrast(hue: number, sat: number, target: number) {
  // 亮度越高越接近白，对比度单调下降，所以直接二分。
  let lo = 0, hi = 0.995, l = 0.55
  for (let i = 0; i < 40; i++) {
    l = (lo + hi) / 2
    const c = contrastOnWhite(toHex(hslToRgb(hue, sat, l)))
    if (c > target) lo = l; else hi = l
  }
  return toHex(hslToRgb(hue, sat, l))
}

export type Palette = Record<string, string>

/** 默认紫。这几个值就是原设计稿手挑的颜色，不走生成：
 *  生成出来的色阶虽然更"规整"，但和原来那套手调色不是同一批值，默认主题会微微变样。
 *  所以种子色等于默认紫时直接返回原值，老用户看到的还是原来那一套。 */
const DEFAULT_PALETTE: Palette = {
  '--ac-800': '#55428c', '--ac-700': '#5c46c9', '--ac-650': '#6b53cf', '--ac-600': '#6a56e8',
  '--ac-550': '#7357f6', '--ac-500': '#8068ee', '--ac-450': '#8a77e9', '--ac-400': '#8e78ff',
  '--ac-350': '#9c86ff', '--ac-300': '#a99bff', '--ac-250': '#b6a5ff', '--ac-200': '#c9bdf5',
  '--ac-150': '#d8d3f5', '--ac-120': '#ddd6ff', '--ac-100': '#f0eef7', '--ac-75': '#f0edff',
  '--ac-50': '#fbfaff',
  '--dark-bg': '#171622', '--dark-bg2': '#27263a', '--dark-surface': '#2f2b46', '--dark-line': '#3b3466',
  '--dark-text-muted': '#9d94c6', '--dark-text-soft': '#b7a4ff', '--dark-text': '#e1ddf5',
  '--ac-rgb': '115,87,246',
}

/** 把主色往白色里兑，直到与白色的对比度降到 target。 */
function mixToContrast(base: [number, number, number], target: number) {
  let lo = 0, hi = 1, m = 0.5
  for (let i = 0; i < 30; i++) {
    m = (lo + hi) / 2
    const c = contrastOnWhite(toHex(base.map(v => Math.round(v * m + 255 * (1 - m))) as [number, number, number]))
    if (c > target) hi = m; else lo = m
  }
  return toHex(base.map(v => Math.round(v * m + 255 * (1 - m))) as [number, number, number])
}

export function buildPalette(seedColor: string): Palette {
  const [r, g, b] = hexToRgb(seedColor)
  if (r === 115 && g === 87 && b === 246) return { ...DEFAULT_PALETTE }
  const [hue, rawSat] = rgbToHsl(r, g, b)
  // 主色保留自己的色相；饱和度收在中间区间，太灰的种子色给出灰调主题，太艳的也不会刺眼。
  const sat = Math.min(0.96, Math.max(0.10, rawSat))
  const palette: Palette = {}
  for (const [name, target] of INK_STEPS) palette[name] = colorAtContrast(hue, sat, target)

  // 浅色档从主色向白色兑，兑到目标对比度为止。
  const base = hexToRgb(palette['--ac-550'])
  for (const [name, target] of TINT_STEPS) palette[name] = mixToContrast(base, target)

  const mid = hexToRgb(palette['--ac-550'])
  palette['--ac-rgb'] = `${mid[0]},${mid[1]},${mid[2]}`

  // 图标栏和深色容器跟着主色走，但压暗、降饱和：深色面上的饱和色看着会脏。
  const darkHue = sat < 0.16 ? 248 : hue
  const dark = (l: number, s = Math.min(0.34, sat * 0.42 + 0.12)) => toHex(hslToRgb(darkHue, s, l))
  palette['--dark-bg'] = dark(0.105)
  palette['--dark-bg2'] = dark(0.165)
  palette['--dark-surface'] = dark(0.225, Math.min(0.40, sat * 0.46 + 0.14))
  palette['--dark-line'] = dark(0.30, Math.min(0.36, sat * 0.40 + 0.10))
  palette['--dark-text-muted'] = toHex(hslToRgb(darkHue, Math.min(0.30, sat * 0.30), 0.68))
  palette['--dark-text-soft'] = toHex(hslToRgb(darkHue, Math.min(0.85, sat * 0.85 + 0.05), 0.82))
  palette['--dark-text'] = toHex(hslToRgb(darkHue, 0.55, 0.94))
  return palette
}

export function applyPalette(palette: Palette) {
  const root = document.documentElement
  for (const [k, v] of Object.entries(palette)) root.style.setProperty(k, v)
}

// ---------------- 状态 ----------------

type State = { id: string; color: string }

function read(): State {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null')
    if (raw && typeof raw.color === 'string' && /^#[0-9a-f]{6}$/i.test(raw.color)) {
      return { id: typeof raw.id === 'string' ? raw.id : 'custom', color: raw.color }
    }
  } catch { /* 存的值坏了就回默认，不拦启动 */ }
  return { id: 'violet', color: PRESETS[0].color }
}

let state: State = { id: 'violet', color: PRESETS[0].color }
const listeners = new Set<() => void>()

function emit() { for (const fn of listeners) fn() }

/** 启动时调用一次：把上次的配色先落到 <html> 上，避免首帧闪一下紫色。 */
export function initTheme() {
  state = read()
  applyPalette(buildPalette(state.color))
}

export function setTheme(id: string, color: string) {
  state = { id, color }
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)) } catch { /* 隐私模式下写不进去也无妨 */ }
  applyPalette(buildPalette(color))
  emit()
}

export function resetTheme() { setTheme(PRESETS[0].id, PRESETS[0].color) }

export function getTheme(): State { return state }
export function subscribeTheme(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn) } }

/** 当前主题名：预设用预设名，自定义色则显示色值。 */
export function themeName(s: State = state) {
  return PRESETS.find(p => p.id === s.id && p.color.toLowerCase() === s.color.toLowerCase())?.name ?? `自定义 ${s.color.toUpperCase()}`
}

/** React 侧订阅：换色后顶栏和设置页同时更新，不用整页刷新。 */
export function useThemeState() {
  const [, force] = useReducer((n: number) => n + 1, 0)
  useEffect(() => subscribeTheme(() => force()), [])
  return getTheme()
}
