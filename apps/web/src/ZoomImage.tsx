import {useEffect, useState} from 'react'
import {X, ZoomIn} from 'lucide-react'

/**
 * 可放大的图片：缩略图照常排版，点一下铺满整个窗口看细节。
 *
 * 为什么单独做一个组件：定妆图、生成记录、资产封面在四处页面各写了一遍 <img>，
 * 每处再各自实现遮罩会漂。这里只做一件事——看图，不带任何写库动作。
 * Esc / 点遮罩 / 点右上角都能关；打开时锁住页面滚动，免得遮罩后面的表单跟着动。
 */
export default function ZoomImage({src, alt, className, title}: {
  src: string
  alt: string
  /** 包在按钮上的类名，保持原来的缩略图尺寸由外层决定 */
  className?: string
  /** 悬停提示，默认「点击放大」 */
  title?: string
}) {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', onKey)
    return () => { window.removeEventListener('keydown', onKey); document.body.style.overflow = prev }
  }, [open])
  if (!src) return null
  return <>
    <button type="button" className={`zoom-thumb${className ? ' ' + className : ''}`}
      title={title || '点击放大'} aria-label={`${alt}，点击放大`} onClick={() => setOpen(true)}>
      <img src={src} alt={alt}/>
      <span className="zoom-badge" aria-hidden="true"><ZoomIn size={11}/></span>
    </button>
    {open && <div className="zoom-backdrop" role="dialog" aria-modal="true" aria-label={`${alt}大图`}
      onClick={() => setOpen(false)}>
      <button type="button" className="zoom-close" aria-label="关闭大图" onClick={() => setOpen(false)}>
        <X size={18}/>
      </button>
      <img src={src} alt={alt} onClick={e => e.stopPropagation()}/>
      <small onClick={e => e.stopPropagation()}>{alt} · 按 Esc 关闭</small>
    </div>}
  </>
}
